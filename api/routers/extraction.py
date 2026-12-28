import os
import json
import re
import asyncio
from typing import List, Dict, Any
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
import numpy as np
from PIL import Image

from api.auth import get_current_user
from utils.db import safe_query, safe_execute
from workflow.step3_extract import extract_page, merge_schedule_json_to_results
from engine.sanity_checker import sanity_check
from api.routers.data_review import reconstruct_project_inputs
from utils.garbage_collection import background_cleanup_project
from _pdf_utils import normalize_mark

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "user_settings.json")
def get_user_settings():
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            pass
    return {}

router = APIRouter()

CACHE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "_qto_cache")
os.makedirs(CACHE_ROOT, exist_ok=True)
_CLEANUP_TASKS: Dict[int, asyncio.Task] = {}

class RunExtractionReq(BaseModel):
    project_id: int
    force_reextract: bool = False

from concurrent.futures import ThreadPoolExecutor
from fastapi.responses import StreamingResponse
import asyncio
import concurrent.futures
import gc
import threading

# Serialize RAM-heavy local ops (OpenCV + PyMuPDF vector parsing) while allowing
# multiple pages to perform Gemini Vision HTTP I/O concurrently! Keeps peak RAM
# well within 512MB while cutting 24-page extraction from >15 min down to ~2-4 min.
from pdf_engine.pdf_loader import PDF_RENDER_LOCK as _HEAVY_MEM_LOCK, release_memory as _release_memory


def _find_page_image(project_cache: str, pdf_type: str, page_idx: int) -> str | None:
    prefix = "str" if pdf_type == "structural" else "arch"
    for ext in ("jpg", "jpeg", "png"):
        p = os.path.join(project_cache, f"{prefix}_page_{page_idx}.{ext}")
        if os.path.exists(p):
            return p
    return None


def _count_available_page_images(project_cache: str, ready: List[Dict[str, Any]]) -> int:
    return sum(
        1 for p in ready
        if _find_page_image(project_cache, p.get("pdf", ""), int(p.get("page_index", 0))) is not None
    )


def _extraction_page_workers() -> int:
    """Decouple RAM-heavy PDF/OpenCV steps (serialized via _HEAVY_MEM_LOCK RLock) from
    I/O-bound Gemini HTTP calls (~200-400KB JPEG each). Running 3 concurrent I/O workers
    on Render cuts 19-page extraction from ~20 min down to ~4-6 min while keeping peak RSS <350MB."""
    env_override = os.environ.get("EXTRACTION_MAX_WORKERS")
    if env_override:
        try:
            return max(1, min(6, int(env_override)))
        except ValueError:
            pass
    from utils.key_manager import get_key_manager
    kc = get_key_manager().key_count()
    if os.environ.get("RENDER") in ("true", "1"):
        return min(3, kc) if kc >= 3 else (2 if kc >= 2 else 1)
    # Keep 4 concurrent I/O workers on Railway 1024MB (peak RSS stays safely < 750MB)
    return min(4, kc) if kc >= 3 else max(1, kc)


def execute_project_extraction(project_id: int, user_id: int, progress_cb=None, force_reextract: bool = False) -> Dict[str, Any]:
    """Run the complete Step 3 AI + OpenCV + vector extraction pipeline synchronously
    inside a worker thread (NEVER on the FastAPI asyncio event loop).

    `progress_cb(progress: int, status_text: str)` is called at each milestone so both
    background-job polling (`worker.py`) and SSE streaming get live updates.
    """
    def _emit(prog: int, msg: str) -> None:
        if progress_cb:
            try:
                progress_cb(int(prog), str(msg))
            except Exception:
                pass

    df_state = safe_query(
        "SELECT state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s",
        (user_id, project_id),
    )
    if df_state.empty:
        raise ValueError("No active project.")

    state_data = json.loads(df_state.iloc[0]["state_data"])
    classified = state_data.get("classified_pages") or []

    ready = [p for p in classified if p.get("detected_type") and p["detected_type"] != "unknown"]
    if not ready:
        raise ValueError("No pages classified for extraction. Please classify drawings first.")

    project_cache = os.path.join(CACHE_ROOT, str(project_id))

    def _has_cached_pdf_on_disk() -> bool:
        if not os.path.isdir(project_cache):
            return False
        for bkey in ("str_boundaries", "arch_boundaries"):
            for b in (state_data.get(bkey) or []):
                p_rel = b.get("pdf_path") or ""
                if p_rel and os.path.exists(os.path.join(project_cache, p_rel)):
                    return True
        return any(
            os.path.exists(os.path.join(project_cache, fn))
            for fn in ("str_0.pdf", "arch_0.pdf")
        )

    # Guard against Render ephemeral disk wipe after restart/sleep: NEVER silently skip
    # every page and advance to Step 4 with all zeros!
    if _count_available_page_images(project_cache, ready) == 0 and not _has_cached_pdf_on_disk():
        raise ValueError(
            "CACHE_EXPIRED: Temporary drawing files were cleared after a server restart. "
            "Please go back to Step 1 and re-upload your PDF drawings to run extraction."
        )

    str_texts = state_data.get("str_texts") or []
    arch_texts = state_data.get("arch_texts") or []
    custom_settings = get_user_settings()

    from engine.advanced_cv_extractor import process_floor_plan_image

    def get_pages_to_retry_from_warnings(warns: List[str]) -> Dict[str, List[str]]:
        retry_map = {}
        for w in warns:
            lw = w.lower()
            if "plot_area" in lw: retry_map.setdefault("setting_out", []).append(w)
            if "gf_area" in lw or "external_perimeter" in lw or "total_villa_height" in lw or "bbox" in lw:
                retry_map.setdefault("ground_floor_plan", []).append(w)
                retry_map.setdefault("foundations", []).append(w)
            if "footing" in lw or "foundation" in lw: retry_map.setdefault("foundations", []).append(w)
            if "tb " in lw or "tie beam" in lw or "tie_beam" in lw: retry_map.setdefault("tie_beam", []).append(w)
            if "column" in lw:
                retry_map.setdefault("column_schedule", []).append(w)
                retry_map.setdefault("upper_columns", []).append(w)
                retry_map.setdefault("ground_columns", []).append(w)
            if "slab_1st" in lw: retry_map.setdefault("slab_1st", []).append(w)
            if "slab_2nd" in lw: retry_map.setdefault("slab_2nd", []).append(w)
            if "roof_slab" in lw or "beam" in lw:
                retry_map.setdefault("roof_slab", []).append(w)
                retry_map.setdefault("beam_slab_schedule", []).append(w)
            if "stair" in lw:
                retry_map.setdefault("staircase", []).append(w)
            if "door" in lw or "window" in lw:
                retry_map.setdefault("door_schedule", []).append(w)
                retry_map.setdefault("window_schedule", []).append(w)
                retry_map.setdefault("schedules", []).append(w)
                retry_map.setdefault("arch_windows", []).append(w)
                retry_map.setdefault("arch_doors", []).append(w)
        return retry_map

    def _resolve_pdf_page(prefix: str, p_idx: int):
        boundaries = state_data.get(f"{prefix}_boundaries", [])
        for b in boundaries:
            if b["start"] <= p_idx <= b["end"]:
                return os.path.join(project_cache, b["pdf_path"]), p_idx - b["start"]
        return None, p_idx

    def _read_full_pdf_page_text(pdf_path: str, internal_idx: int, fallback_text: str = "") -> str:
        if pdf_path and os.path.exists(pdf_path):
            try:
                import fitz
                with fitz.open(pdf_path) as doc:
                    if 0 <= internal_idx < len(doc):
                        txt = doc[internal_idx].get_text("text")
                        if txt and txt.strip():
                            return txt
            except Exception:
                pass
        return fallback_text

    def extract_single_page(args):
        page_info, previous_warnings = args
        dtype = page_info["detected_type"]
        pdf_type = page_info["pdf"]
        page_idx = page_info["page_index"]
        page_num = page_info["page_num"]

        prefix = "str" if pdf_type == "structural" else "arch"
        original_pdf_path, internal_page_idx = _resolve_pdf_page(prefix, page_idx)
        if not original_pdf_path:
            fallback_pdf = os.path.join(project_cache, f"{prefix}_0.pdf")
            if os.path.exists(fallback_pdf):
                original_pdf_path = fallback_pdf

        img_path = os.path.join(project_cache, f"{prefix}_page_{page_idx}.jpg")
        if not os.path.exists(img_path):
            img_path = os.path.join(project_cache, f"{prefix}_page_{page_idx}.jpeg")
        if not os.path.exists(img_path):
            img_path = os.path.join(project_cache, f"{prefix}_page_{page_idx}.png")

        # On-the-fly render fallback if /upload's background JPG renderer hasn't written this page yet
        if not os.path.exists(img_path) and original_pdf_path and os.path.exists(original_pdf_path):
            try:
                import fitz
                with _HEAVY_MEM_LOCK:
                    with fitz.open(original_pdf_path) as doc:
                        if 0 <= internal_page_idx < len(doc):
                            pg = doc[internal_page_idx]
                            max_dim = max(pg.rect.width, pg.rect.height)
                            scale = min(1200.0 / max_dim, 1.5) if max_dim > 0 else 1.0
                            pix = pg.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
                            out_jpg = os.path.join(project_cache, f"{prefix}_page_{page_idx}.jpg")
                            os.makedirs(project_cache, exist_ok=True)
                            with open(out_jpg, "wb") as jf:
                                jf.write(pix.tobytes("jpeg", jpg_quality=88))
                            del pix
                            img_path = out_jpg
            except Exception as render_err:
                print(f"[extraction] On-the-fly JPG render failed for {prefix}_page_{page_idx}: {render_err}")

        if not os.path.exists(img_path):
            return None

        texts_src = str_texts if pdf_type == "structural" else arch_texts
        fallback_text = texts_src[page_idx] if page_idx < len(texts_src) else ""
        page_text = _read_full_pdf_page_text(original_pdf_path, internal_page_idx, fallback_text)

        try:
            extracted = extract_page(
                None,
                dtype,
                page_text,
                user_id,
                previous_warnings,
                image_path=img_path,
                pdf_path=original_pdf_path,
                internal_page_idx=internal_page_idx,
                force_reextract=bool(previous_warnings) or bool(force_reextract),
            )

            if dtype in ["ground_floor_plan", "first_floor_plan", "second_floor_plan", "roof_floor_plan", "setting_out"]:
                with _HEAVY_MEM_LOCK:
                    cv_data = process_floor_plan_image(img_path)
                perim_m = extracted.get("ext_perimeter")
                if not perim_m:
                    l = extracted.get("overall_length_m", 0) or 0
                    w = extracted.get("overall_width_m", 0) or 0
                    perim_m = (l + w) * 2

                cv_perim_px = cv_data.get("cv_perimeter_px", 0)
                if perim_m and cv_perim_px > 0:
                    scale = perim_m / cv_perim_px
                    cv_data["cv_perimeter_m"] = cv_perim_px * scale
                    cv_data["cv_area_m2"] = cv_data.get("cv_area_px", 0) * (scale ** 2)

                    if not extracted.get("total_floor_area") or extracted.get("total_floor_area", 0) == 0:
                        extracted["total_floor_area"] = round(cv_data["cv_area_m2"], 2)
                        extracted["notes"] = extracted.get("notes", "") + f" [OPENCV FALLBACK: Area calculated geometrically as {extracted['total_floor_area']}m2]"

                extracted.update(cv_data)

            if dtype in ["elevations", "ground_floor_plan", "first_floor_plan", "second_floor_plan", "roof_floor_plan"]:
                if not extracted.get("floor_height") and not extracted.get("floor_to_floor_heights_m") and not extracted.get("gf_height_m"):
                    raw_matches = re.findall(
                        r'(?:F\.?F\.?L\.?|S\.?S\.?L\.?|T\.?O\.?S\.?|LVL|LEVEL|PARAPET\s+LEV\w*)[\s.:=]*\+?\s*(\d+\.\d{1,2})',
                        page_text,
                        re.IGNORECASE,
                    )
                    if raw_matches:
                        heights = sorted({round(float(m), 2) for m in raw_matches})
                        if len(heights) > 1:
                            floor_lvls = [h for h in heights if h >= 0.15]
                            diffs = []
                            for a, b in zip(floor_lvls, floor_lvls[1:]):
                                d = round(b - a, 2)
                                if 2.5 <= d <= 6.0:
                                    diffs.append(d)
                            if diffs:
                                mode_h = max(set(diffs), key=diffs.count)
                                extracted["floor_height"] = mode_h
                                extracted["notes"] = extracted.get("notes", "") + f" [LEVEL MARKER FALLBACK: Floor height derived as {mode_h}m]"
                                if dtype == "elevations":
                                    extracted["floor_to_floor_heights_m"] = diffs
                                    extracted["gf_height_m"] = diffs[0]
                                    if len(diffs) >= 2:
                                        extracted["f1_height_m"] = diffs[1]
                                    if len(diffs) >= 3:
                                        extracted["f2_height_m"] = diffs[2]
                                    last_diff = round(floor_lvls[-1] - floor_lvls[-2], 2)
                                    if 0.6 <= last_diff <= 2.2 and not extracted.get("parapet_height_m"):
                                        extracted["parapet_height_m"] = last_diff
                                    if not extracted.get("total_villa_height_m"):
                                        extracted["total_villa_height_m"] = round(sum(diffs), 2)

            key = f"{pdf_type}_p{page_num}_{dtype}"
            return key, {**extracted, **page_info}
        except Exception as e:
            key = f"{pdf_type}_p{page_num}_{dtype}"
            return key, {
                "_ok": False,
                "_error": str(e),
                "drawing_type": dtype,
                **page_info,
            }
        finally:
            _release_memory()

    # Incremental resume: reuse already-succeeded (_ok == True) pages UNLESS force_reextract=True
    prev_results = {} if force_reextract else (state_data.get("extraction_results") or {})
    results = {}
    initial_args = []
    for p in ready:
        k = f"{p['pdf']}_p{p['page_num']}_{p['detected_type']}"
        prev_val = prev_results.get(k)
        if isinstance(prev_val, dict) and prev_val.get("_ok") is True and prev_val.get("detected_type") == p["detected_type"]:
            results[k] = prev_val
        else:
            initial_args.append((p, None))

    total_pages = len(ready)
    completed_count = len(results)
    if completed_count > 0:
        _emit(
            5 + int(70 * (completed_count / total_pages)),
            f"Resuming extraction ({completed_count}/{total_pages} pages already saved)...",
        )
    else:
        _emit(5, f"Starting extraction for {total_pages} pages...")

    _page_workers = _extraction_page_workers()
    newly_done_since_ckpt = 0
    if initial_args:
        with ThreadPoolExecutor(max_workers=_page_workers) as executor:
            future_to_args = {executor.submit(extract_single_page, arg): arg for arg in initial_args}
            while future_to_args:
                done, _ = concurrent.futures.wait(
                    future_to_args.keys(),
                    timeout=15.0,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                if not done:
                    progress = 5 + int(70 * (completed_count / total_pages))
                    _emit(progress, f"Extracting AI Data ({completed_count}/{total_pages}) - Please wait...")
                    continue

                for future in done:
                    future_to_args.pop(future)
                    completed_count += 1
                    newly_done_since_ckpt += 1
                    try:
                        item = future.result()
                        if item:
                            key, val = item
                            results[key] = val
                    except Exception as exc:
                        print(f"Extraction generated an exception: {exc}")

                    progress = 5 + int(70 * (completed_count / total_pages))
                    _emit(progress, f"Extracting AI Data ({completed_count}/{total_pages})...")

                # Incremental per-page checkpoint so progress is NEVER lost on interruption
                if newly_done_since_ckpt >= 2 or not future_to_args:
                    newly_done_since_ckpt = 0
                    try:
                        state_data["extraction_results"] = results
                        safe_execute(
                            "UPDATE qto_active_projects SET state_data=%s WHERE user_id=%s AND project_id=%s",
                            (json.dumps(state_data, ensure_ascii=False, default=str), user_id, project_id),
                        )
                    except Exception:
                        pass

    # Never silently mark job Completed (100%) when pages failed widely due to API key / Vision errors!
    ok_pages = sum(1 for v in results.values() if isinstance(v, dict) and v.get("_ok"))
    failed_entries = [v for v in results.values() if isinstance(v, dict) and v.get("_ok") is False]
    failed_count = len(failed_entries)
    if len(results) == 0 or ok_pages == 0:
        raise ValueError(
            "EXTRACTION_INCOMPLETE: Extraction could not read any pages (0 successful pages). "
            "Please retry extraction (or re-upload your PDF drawings in Step 1)."
        )
    if failed_count >= max(2, int(len(results) * 0.40)):
        sample_err = str(failed_entries[0].get("_error") or "Vision API error")[:160]
        raise ValueError(
            f"EXTRACTION_INCOMPLETE: {failed_count}/{len(results)} pages failed during AI Vision extraction "
            f"({sample_err}). Click 'Run AI Takeoff Extraction' to resume — the {ok_pages} succeeded pages are already saved."
        )

    def _run_bounded(step_name: str, fn, timeout_s: float = 45.0):
        """Run a secondary post-AI cross-check with a hard wall-clock budget so it can NEVER hang the job."""
        ex_b = ThreadPoolExecutor(max_workers=1)
        fut = ex_b.submit(fn)
        try:
            return fut.result(timeout=timeout_s)
        except concurrent.futures.TimeoutError:
            print(f"[extraction] {step_name} exceeded {timeout_s}s budget — skipped cleanly.")
            return None
        except Exception as exc:
            print(f"[extraction] {step_name} skipped: {exc}")
            return None
        finally:
            ex_b.shutdown(wait=False, cancel_futures=True)

    _emit(80, "Cross-checking doors and windows...")
    _release_memory()

    _emit(81, "Counting door and window marks on floor plans...")
    plan_texts = []
    for p in ready:
        if p["pdf"] == "architectural" and p["detected_type"] in {"ground_floor_plan", "first_floor_plan", "second_floor_plan", "roof_floor_plan"}:
            idx = p["page_index"]
            fallback_t = arch_texts[idx] if idx < len(arch_texts) else ""
            arch_pdf_path, arch_internal_idx = _resolve_pdf_page("arch", idx)
            full_page_t = _read_full_pdf_page_text(arch_pdf_path, arch_internal_idx, fallback_t)
            if full_page_t:
                plan_texts.append(full_page_t.upper())
            _release_memory()

    if plan_texts:
        full_text = " \n ".join(plan_texts)
        for k, data in results.items():
            if data.get("drawing_type") in {"schedules", "door_schedule", "window_schedule"}:
                for lst_type in ["doors", "windows"]:
                    for item in data.get(lst_type, []):
                        mark = str(item.get("mark", "")).strip().upper()
                        if mark and len(mark) > 1:
                            m_clean = normalize_mark(mark)
                            match_pattern = "".join(c + r"[\s\-_./]*" if c.isalpha() else c for c in m_clean).rstrip(r"[\s\-_./]*")
                            n = len(re.findall(rf"\b{match_pattern}\b", full_text))
                            if n > 0:
                                item["count_in_plans"] = n
                                item["count_source"] = "floor_plans_fitz"
        del full_text
    del plan_texts
    _release_memory()

    _emit(82, "Cross-checking column counts on structural layouts...")
    _PERFLOOR_COL_DTYPES = {
        "neck_columns", "ground_columns", "columns_1f",
        "columns_2f", "columns_roof", "column_layout",
    }
    try:
        import fitz as _fitz
        for k, data in results.items():
            dtype = data.get("drawing_type") or data.get("detected_type")
            if dtype not in _PERFLOOR_COL_DTYPES:
                continue
            cols = data.get("columns") or []
            if not cols:
                continue
            pdf_idx = data.get("page_index")
            if pdf_idx is None:
                continue
            str_pdf_path, internal_idx = _resolve_pdf_page("str", int(pdf_idx))
            if not (str_pdf_path and os.path.exists(str_pdf_path)):
                continue
            known_marks = {str(c.get("mark", "")).strip().upper(): c for c in cols if c.get("mark")}
            if not known_marks:
                continue
            with _fitz.open(str_pdf_path) as _doc:
                if internal_idx >= len(_doc):
                    continue
                _pg = _doc[internal_idx]
                _ph = _pg.rect.height
                plan_counts = {}
                total_counts = {}
                for _w in _pg.get_text("words"):
                    tok = _w[4].strip().rstrip("*#").upper()
                    if tok in known_marks:
                        total_counts[tok] = total_counts.get(tok, 0) + 1
                        yc = (_w[1] + _w[3]) / 2.0
                        if yc < _ph * 0.74:
                            plan_counts[tok] = plan_counts.get(tok, 0) + 1
                use_counts = plan_counts if sum(plan_counts.values()) >= 3 else {
                    mk: max(1, cnt - 1) if cnt > 1 else cnt for mk, cnt in total_counts.items()
                }
                if sum(use_counts.values()) >= 3:
                    for mk, c_obj in known_marks.items():
                        if mk in use_counts and use_counts[mk] > 0:
                            c_obj["count"] = use_counts[mk]
                            c_obj["count_source"] = "column_layout_fitz"
            _release_memory()
    except Exception as _ce:
        print(f"Error counting per-floor columns with PyMuPDF: {_ce}")

    # Also cross-count column schedule marks (when AI returned count=1 for every column type!)
    # against ANY column layout / foundation / slab layout pages in the structural PDF.
    col_layout_pages = [
        p for p in ready
        if p["pdf"] == "structural" and p["detected_type"] in ("column_layout", "ground_columns", "columns_1f", "columns_2f", "columns_roof", "foundations")
    ]
    if col_layout_pages:
        from _pdf_utils import count_token_in_page
        for k, data in results.items():
            if data.get("drawing_type") in ("upper_columns", "column_schedule"):
                cols = data.get("columns") or []
                all_marks = [str(c.get("mark", "")).strip().upper() for c in cols if c.get("mark")]
                if not all_marks:
                    continue
                all_unit_counts = all(
                    max(int(c.get("count_gf") or 0), int(c.get("count_1f") or 0), int(c.get("count") or 0)) <= 1
                    for c in cols
                )
                layout_targets = [p for p in col_layout_pages if p["detected_type"] == "column_layout"] or col_layout_pages[:2]
                for lp in layout_targets:
                    pdf_idx = lp["page_index"]
                    str_pdf_path, internal_idx = _resolve_pdf_page("str", pdf_idx)
                    if str_pdf_path and os.path.exists(str_pdf_path):
                        try:
                            counts = count_token_in_page(str_pdf_path, internal_idx, all_marks)
                            if sum(counts.values()) >= max(3, len(all_marks)):
                                for c in cols:
                                    m = str(c.get("mark", "")).strip().upper()
                                    if m in counts and counts[m] > 0:
                                        if all_unit_counts or int(c.get("count_gf") or 0) <= 1:
                                            c["count_gf"] = counts[m]
                                        if all_unit_counts or int(c.get("count_1f") or 0) <= 1:
                                            c["count_1f"] = counts[m]
                                        if lp["detected_type"] == "columns_2f":
                                            c["count_2f"] = counts[m]
                                        if lp["detected_type"] == "columns_roof":
                                            c["count_roof"] = counts[m]
                                        c["count_source"] = "column_layout_fitz"
                        except Exception as ex:
                            print(f"Error counting columns with PyMuPDF: {ex}")
                        finally:
                            _release_memory()

    # Cross-check footing mark counts (F1, F2, CF1...) on foundations layout PDF pages when
    # AI schedule omitted counts or defaulted to count=1 for every footing mark!
    try:
        import fitz as _fitz_f
        for k, data in results.items():
            if (data.get("drawing_type") or data.get("detected_type")) != "foundations":
                continue
            foots = data.get("footings") or []
            if not foots:
                continue
            f_marks = {str(f.get("mark") or f.get("type") or "").strip().upper(): f for f in foots if (f.get("mark") or f.get("type"))}
            if not f_marks:
                continue
            all_low_counts = all(int(f.get("count") or 0) <= 1 for f in foots)
            if not all_low_counts:
                continue
            pdf_idx = data.get("page_index")
            if pdf_idx is None:
                continue
            str_pdf_path, internal_idx = _resolve_pdf_page("str", int(pdf_idx))
            if not (str_pdf_path and os.path.exists(str_pdf_path)):
                continue
            with _fitz_f.open(str_pdf_path) as _fdoc:
                if internal_idx >= len(_fdoc):
                    continue
                _fpg = _fdoc[internal_idx]
                _fph = _fpg.rect.height
                plan_f_counts = {}
                tot_f_counts = {}
                for _w in _fpg.get_text("words"):
                    tok = _w[4].strip().rstrip("*#,:;").upper()
                    if tok in f_marks:
                        tot_f_counts[tok] = tot_f_counts.get(tok, 0) + 1
                        if ((_w[1] + _w[3]) / 2.0) < _fph * 0.74:
                            plan_f_counts[tok] = plan_f_counts.get(tok, 0) + 1
                use_f = plan_f_counts if sum(plan_f_counts.values()) >= len(f_marks) + 2 else {
                    mk: max(1, cnt - 1) if cnt > 1 else cnt for mk, cnt in tot_f_counts.items()
                }
                if sum(use_f.values()) > sum(int(f.get("count") or 0) for f in foots):
                    for mk, f_obj in f_marks.items():
                        if mk in use_f and use_f[mk] > int(f_obj.get("count") or 0):
                            f_obj["count"] = use_f[mk]
                            f_obj["count_source"] = "footing_layout_fitz"
            _release_memory()
    except Exception as _fe:
        print(f"Error counting footings with PyMuPDF: {_fe}")

    # Deterministic founding / excavation depth, neck-column height, and solid-block height
    # computed from printed elevation levels (FFL / NGL / Top & Bottom of Tie Beam / Footing / PCC)
    # across ALL structural & architectural section/detail pages (including typical foundation detail sheets).
    from workflow.structural_extractors import compute_subgrade_depths_from_levels

    _has_exc_depth = any(
        isinstance(v, dict) and float(v.get("excavation_depth") or 0) > 0
        for v in results.values()
    )
    _has_neck_h = any(
        isinstance(v, dict) and float(v.get("neck_column_height") or 0) > 0
        for v in results.values()
    )
    _has_solid_h = any(
        isinstance(v, dict) and float(v.get("solid_block_height") or 0) > 0
        for v in results.values()
    )

    # First, combine any printed elevation levels extracted across separate sheets (e.g. NGL on elevation + Bottom of PCC on foundation + tb_depth on tie_beam)
    _combined_levels: dict[str, Any] = {}
    _level_source_sheets: dict[str, str] = {}
    for _rk_l, _rv in results.items():
        if not isinstance(_rv, dict) or not _rv.get("_ok"):
            continue
        for _lk in (
            "ffl_m", "ngl_m", "top_of_tie_beam_m", "bottom_of_tie_beam_m", "tb_depth",
            "top_of_footing_m", "bottom_of_footing_m", "top_of_pcc_m", "bottom_of_pcc_m",
            "excavation_depth", "neck_column_height", "solid_block_height", "solid_block_subgrade_height",
        ):
            if _rv.get(_lk) is not None and _lk not in _combined_levels:
                _combined_levels[_lk] = _rv[_lk]
                _level_source_sheets[_lk] = _rk_l

    if not (_has_exc_depth and _has_neck_h and _has_solid_h):
        _lvl_patterns = {
            "ngl_m": re.compile(r"(?:N\.?G\.?L\.?|NATURAL\s+GROUND\s+LEVEL|ROAD\s+LEVEL|GATE\s+LEVEL)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)", re.I),
            "ffl_m": re.compile(r"(?:G\.?F\.?\s*F\.?F\.?L\.?|GROUND\s+FLOOR\s+F\.?F\.?L\.?)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)", re.I),
            "top_of_tie_beam_m": re.compile(r"(?:TOP\s+OF\s+(?:TIE|GROUND)\s+BEAM|T\.?O\.?T\.?B\.?)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)", re.I),
            "bottom_of_tie_beam_m": re.compile(r"(?:(?:BOTTOM|SOFFIT)\s+OF\s+(?:TIE|GROUND)\s+BEAM|B\.?O\.?T\.?B\.?)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)", re.I),
            "top_of_footing_m": re.compile(r"(?:TOP\s+OF\s+FOOTING|T\.?O\.?F\.?)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)", re.I),
            "bottom_of_footing_m": re.compile(r"(?:BOTTOM\s+OF\s+(?:RC\s+)?FOOTING|B\.?O\.?F\.?)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)", re.I),
            "bottom_of_pcc_m": re.compile(r"(?:BOTTOM\s+OF\s+(?:PCC|BLINDING)|FOUNDING\s+LEVEL|EXCAVATION\s+LEVEL)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)", re.I),
        }
        _exc_re = re.compile(
            r"(?:FOUNDING\s+(?:LEVEL|DEPTH)|EXCAVATION\s+(?:LEVEL|DEPTH)|BOTTOM\s+OF\s+(?:PCC|BLINDING|FOOTING)|"
            r"FOOTING\s+(?:BASE|BOTTOM)\s+LEVEL|BELOW\s+(?:N\.?G\.?L\.?|F\.?G\.?L\.?|G\.?L\.?|GATE\s+LEVEL))"
            r"[^\n\d\-]{0,30}[\-\u2212]?\s*(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?",
            re.IGNORECASE,
        )
        _neck_re = re.compile(
            r"(?:NECK\s+COL(?:UMN)?\s+HEIGHT|TOP\s+OF\s+FOOTING\s+TO\s+(?:SOFFIT|BOTTOM)\s+OF\s+TIE\s+BEAM|"
            r"PEDESTAL\s+HEIGHT)"
            r"[^\n\d]{0,25}(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?",
            re.IGNORECASE,
        )
        _solid_re = re.compile(
            r"(?:SOLID\s+BLOCK\s*(?:WORK)?\s*(?:HEIGHT|BELOW\s+TIE\s+BEAM)|SUB[\s\-]*GRADE\s+BLOCK\s+HEIGHT)"
            r"[^\n\d]{0,25}(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?",
            re.IGNORECASE,
        )
        # Scan classified section/substructure sheets AND any unclassified typical-section/detail sheets
        _scan_pages = list(ready) + [
            p for p in classified
            if p.get("detected_type") == "unknown"
            and any(kw in str(p.get("text_preview") or "").upper() for kw in ("FOOTING", "FOUNDING", "EXCAVATION", "TIE BEAM", "N.G.L", "NGL", "PARAPET", "SECTION"))
        ]
        _target_rk = next(
            (k for k, v in results.items() if isinstance(v, dict) and v.get("_ok") and (v.get("drawing_type") or v.get("detected_type")) in ("foundations", "tie_beam", "sections", "elevations")),
            None,
        )
        for p in _scan_pages:
            dt_p = p.get("detected_type")
            if dt_p not in ("foundations", "neck_columns", "tie_beam", "elevations", "sections", "unknown"):
                continue
            pfx = "str" if p.get("pdf") == "structural" else "arch"
            p_path, p_iidx = _resolve_pdf_page(pfx, int(p.get("page_index", 0)))
            ptxt = _read_full_pdf_page_text(p_path, p_iidx, "")
            rk = f"{p['pdf']}_p{p['page_num']}_{dt_p}"
            dest_rk = rk if (rk in results and isinstance(results[rk], dict)) else _target_rk
            if ptxt:
                for _lk, _lre in _lvl_patterns.items():
                    if _lk not in _combined_levels:
                        _lm = _lre.search(ptxt)
                        if _lm:
                            _combined_levels[_lk] = _lm.group(1)
                if not _has_exc_depth:
                    _em = _exc_re.search(ptxt)
                    if _em:
                        try:
                            _ev = float(_em.group(1))
                            _eu = (_em.group(2) or "").lower()
                            if _eu == "mm" or _ev > 50:
                                _ev /= 1000.0
                            elif _eu == "cm" or _ev > 10:
                                _ev /= 100.0
                            if 0.6 <= _ev <= 5.5:
                                _combined_levels.setdefault("excavation_depth", round(_ev, 2))
                        except Exception:
                            pass
                if not _has_neck_h:
                    _nm = _neck_re.search(ptxt)
                    if _nm:
                        try:
                            _nv = float(_nm.group(1))
                            _nu = (_nm.group(2) or "").lower()
                            if _nu == "mm" or _nv > 50:
                                _nv /= 1000.0
                            elif _nu == "cm" or _nv > 10:
                                _nv /= 100.0
                            if 0.3 <= _nv <= 4.0:
                                _combined_levels.setdefault("neck_column_height", round(_nv, 2))
                        except Exception:
                            pass
                if not _has_solid_h:
                    _sm = _solid_re.search(ptxt)
                    if _sm:
                        try:
                            _sv = float(_sm.group(1))
                            _su = (_sm.group(2) or "").lower()
                            if _su == "mm" or _sv > 50:
                                _sv /= 1000.0
                            elif _su == "cm" or _sv > 10:
                                _sv /= 100.0
                            if 0.25 <= _sv <= 3.5:
                                _combined_levels.setdefault("solid_block_height", round(_sv, 2))
                        except Exception:
                            pass
            _release_memory()

        _computed_sub = compute_subgrade_depths_from_levels(_combined_levels)
        _derived_sub_keys = set(_computed_sub.get("_derived_from_levels") or ())
        if _computed_sub.get("_subgrade_derivation_log"):
            print(f"[Sub-Grade Derived] sources={_level_source_sheets} | {_computed_sub['_subgrade_derivation_log']}")
        if _target_rk and _target_rk in results and isinstance(results[_target_rk], dict):
            for _sk in ("excavation_depth", "neck_column_height", "solid_block_height"):
                _cur_sv = results[_target_rk].get(_sk)
                # Always let real level-derived depths override missing OR weak generic 1.0 values (Project 3 bug!)
                if _computed_sub.get(_sk) is not None and (not _cur_sv or (_sk in _derived_sub_keys and abs(float(_cur_sv) - 1.0) < 0.01)):
                    results[_target_rk][_sk] = _computed_sub[_sk]
            if _computed_sub.get("_subgrade_derivation_log"):
                results[_target_rk]["_subgrade_derivation_log"] = _computed_sub["_subgrade_derivation_log"]
    else:
        _computed_sub = compute_subgrade_depths_from_levels(_combined_levels)
        _derived_sub_keys = set(_computed_sub.get("_derived_from_levels") or ())
        if _computed_sub.get("_subgrade_derivation_log"):
            print(f"[Sub-Grade Derived] sources={_level_source_sheets} | {_computed_sub['_subgrade_derivation_log']}")
        for _rv in results.values():
            if isinstance(_rv, dict) and _rv.get("_ok") and (_rv.get("drawing_type") or _rv.get("detected_type")) == "foundations":
                for _sk in ("excavation_depth", "neck_column_height", "solid_block_height"):
                    _cur_sv = _rv.get(_sk)
                    if _computed_sub.get(_sk) is not None and (not _cur_sv or (_sk in _derived_sub_keys and abs(float(_cur_sv) - 1.0) < 0.01)):
                        _rv[_sk] = _computed_sub[_sk]
                if _computed_sub.get("_subgrade_derivation_log"):
                    _rv["_subgrade_derivation_log"] = _computed_sub["_subgrade_derivation_log"]
                break

    state_data["extraction_results"] = results
    state_data["current_step"] = 4

    _release_memory()
    _emit(83, "Reconciling door & window schedule counts...")
    # Skip redundant second Vision pass inside openings_counter when Step 3 ALREADY extracted schedule sheets
    _has_ai_schedules = any(
        isinstance(v, dict)
        and v.get("_ok")
        and (v.get("drawing_type") or v.get("detected_type")) in ("schedules", "door_schedule", "window_schedule", "arch_doors", "arch_windows")
        and (v.get("windows") or v.get("doors"))
        for v in results.values()
    )
    from workflow.openings_counter import extract_openings_for_project
    vec_openings = _run_bounded(
        "openings_counter",
        lambda: extract_openings_for_project(
            project_cache,
            use_vision=not _has_ai_schedules,
            classified_pages=ready,
            arch_boundaries=state_data.get("arch_boundaries") or [],
        ),
        timeout_s=45.0,
    )
    if vec_openings and vec_openings.get("_ok"):
        state_data["_vector_openings"] = vec_openings
    _release_memory()

    _emit(84, "Checking villa floor levels & roof stair-room...")
    from workflow.floor_classifier import classify_for_project
    ftypes = _run_bounded(
        "floor_classifier",
        lambda: classify_for_project(project_cache),
        timeout_s=30.0,
    )
    if ftypes:
        state_data["floor_types"] = {fk: v["type"] for fk, v in ftypes.items()}
    _release_memory()

    _emit(85, "Running engineering sanity checks & Cross-Sheet AI Auditor...")

    reconstruct_project_inputs(state_data)
    confirmed = state_data.get("confirmed_auto_data") or {}
    warnings = sanity_check(confirmed, custom_settings)

    # Part 2: Cross-Sheet AI Auditor (<2MB RAM, 1 text-only Thinking call, strictly NO silent guessing!)
    # Only flags real contradictions for Targeted Re-Zoom Retry (95s budget) & yellow Confirm warnings.
    audit_flags = []
    try:
        from workflow.cross_sheet_auditor import run_cross_sheet_audit
        audit_res = _run_bounded(
            "cross_sheet_auditor",
            lambda: run_cross_sheet_audit(confirmed, results, max_seconds=55.0),
            timeout_s=60.0,
        )
        if audit_res and audit_res.get("_ok"):
            audit_flags = audit_res.get("audit_flags") or []
    except Exception as _ae:
        print(f"[cross_sheet_auditor] skipped: {_ae}")

    # Build targeted re-zoom retry queue (max 2 sheets, max 1 retry per sheet, 95s budget with live heartbeats)
    retry_map = get_pages_to_retry_from_warnings(warnings) if warnings else {}
    # Hard Window Invariant: if windows were counted (> 0) but window_area == 0.0, ALWAYS force
    # targeted re-zoom on schedule & elevation sheets before ever flagging missing dimensions!
    _op_tot = (confirmed.get("openings") or {}).get("totals") or {}
    _win_cnt_chk = int(_op_tot.get("window_count") or len((confirmed.get("openings") or {}).get("windows") or []))
    _win_area_chk = float(_op_tot.get("window_area") or 0.0)
    if _win_cnt_chk > 0 and _win_area_chk <= 0.0:
        _win_retry_msg = (
            f"Hard Window Invariant: {_win_cnt_chk} windows were counted on the plans, "
            "but extracted window_area is 0.0 m². Zoom into every row of the Window Schedule / "
            "Elevations and extract exact width_mm x height_mm for every window mark."
        )
        for _wdt in ("schedules", "window_schedule", "arch_windows", "elevations"):
            if any(p.get("detected_type") == _wdt for p in ready):
                retry_map.setdefault(_wdt, []).append(_win_retry_msg)
    for afl in audit_flags:
        if afl.get("should_rezoom") and afl.get("drawing_type"):
            retry_map.setdefault(afl["drawing_type"], []).append(afl["reason"])

    if retry_map:
        import time as _t_mod
        _emit(88, "Running Targeted Re-Zoom Retry on flagged sheets...")
        retry_args = []
        seen_retry_types = set()
        for p in ready:
            dtype = p["detected_type"]
            if dtype in retry_map and dtype not in seen_retry_types:
                seen_retry_types.add(dtype)
                retry_args.append((p, retry_map[dtype]))
                if len(retry_args) >= 2:
                    break

        if retry_args:
            retry_count = 0
            total_retries = len(retry_args)
            t_rezoom_deadline = _t_mod.monotonic() + 95.0
            for r_arg in retry_args:
                if _t_mod.monotonic() >= t_rezoom_deadline:
                    break
                try:
                    rem = max(8.0, t_rezoom_deadline - _t_mod.monotonic())
                    item = _run_bounded(f"rezoom_{r_arg[0].get('detected_type')}", lambda a=r_arg: extract_single_page(a), timeout_s=rem)
                    if item:
                        key, val = item
                        if isinstance(val, dict) and val.get("_ok"):
                            results[key] = val
                except Exception:
                    pass
                retry_count += 1
                prog = 88 + int(7 * (retry_count / total_retries))
                _emit(prog, f"Targeted Re-Zoom Retry ({retry_count}/{total_retries})...")

            state_data["extraction_results"] = results
            reconstruct_project_inputs(state_data)
            confirmed = state_data.get("confirmed_auto_data") or {}
            warnings = sanity_check(confirmed, custom_settings)

    # Surface ALL Cross-Sheet Auditor findings as yellow Confirm transparency flags (zero silent guessing!)
    if audit_flags:
        fw = dict(confirmed.get("field_warnings") or {})
        for afl in audit_flags:
            fld = str(afl.get("field") or "").strip()
            rsn = str(afl.get("reason") or "").strip()
            if fld and rsn and fld not in fw:
                fw[fld] = f"Cross-Sheet Audit: {rsn}"
        confirmed["field_warnings"] = fw
        state_data["confirmed_auto_data"] = confirmed

    _emit(95, "Finalizing takeoff data...")

    _emit(99, "Saving extraction results...")

    state_data["sanity_warnings"] = warnings
    state_json = json.dumps(state_data, ensure_ascii=False, default=str)
    safe_execute(
        "UPDATE qto_active_projects SET current_step=4, state_data=%s WHERE user_id=%s AND project_id=%s",
        (state_json, user_id, project_id),
    )

    return {
        "done": True,
        "extraction_results": results,
        "confirmed_auto_data": state_data.get("confirmed_auto_data") or {},
        "sanity_warnings": warnings,
        "next_step": 4,
    }


def _schedule_cache_cleanup(project_id: int) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    old_task = _CLEANUP_TASKS.pop(project_id, None)
    if old_task and not old_task.done():
        old_task.cancel()
    _cleanup_task = loop.create_task(
        background_cleanup_project(os.path.join(CACHE_ROOT, str(project_id)), delay_seconds=6 * 3600)
    )
    _CLEANUP_TASKS[project_id] = _cleanup_task
    _cleanup_task.add_done_callback(
        lambda t, pid=project_id: _CLEANUP_TASKS.pop(pid, None)
        if _CLEANUP_TASKS.get(pid) is t else None
    )


@router.post("/extract/start")
async def start_extraction_job(req: RunExtractionReq, current_user: dict = Depends(get_current_user)):
    """Enqueue extraction in qto_background_jobs and execute asynchronously via worker.py.
    Returns immediately (<50ms) so the API server NEVER freezes on large PDFs."""
    df_state = safe_query(
        "SELECT state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s",
        (current_user["id"], req.project_id),
    )
    if df_state.empty:
        raise HTTPException(status_code=400, detail="No active project.")

    state_data = json.loads(df_state.iloc[0]["state_data"])
    classified = state_data.get("classified_pages") or []
    ready = [p for p in classified if p.get("detected_type") and p["detected_type"] != "unknown"]
    if not ready:
        raise HTTPException(status_code=400, detail="No pages classified for extraction. Please classify drawings first.")

    from utils.jobs import enqueue_job
    import worker as bg_worker

    # Deduplicate: if an extraction job for this project is ALREADY active in this worker,
    # reuse its job_id instead of stacking duplicate heavy jobs on 512MB Render!
    try:
        df_active = safe_query(
            "SELECT id, status FROM qto_background_jobs "
            "WHERE user_id=%s AND project_id=%s AND job_type='project_extraction' "
            "AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
            (current_user["id"], req.project_id),
        )
        if not df_active.empty:
            existing_id = int(df_active.iloc[0]["id"])
            with bg_worker._PROGRESS_LOCK:
                is_live = existing_id in bg_worker._ACTIVE_JOB_IDS
            if is_live:
                return {"job_id": existing_id, "status": str(df_active.iloc[0]["status"]), "progress": 5}
    except Exception:
        pass

    job_id = enqueue_job(
        "project_extraction",
        {"project_id": req.project_id, "user_id": current_user["id"], "force_reextract": bool(req.force_reextract)},
        user_id=current_user["id"],
        project_id=req.project_id,
    )
    if not job_id:
        raise HTTPException(status_code=500, detail="Failed to queue background extraction job.")

    bg_worker.submit_background_job(job_id)
    _schedule_cache_cleanup(req.project_id)
    return {"job_id": job_id, "status": "queued", "progress": 2}


@router.get("/extract/status/{job_id}")
async def get_extraction_job_status(job_id: int, current_user: dict = Depends(get_current_user)):
    """Poll status and live progress of an extraction job started via /extract/start."""
    import worker as bg_worker

    info = bg_worker.get_job_status(job_id, current_user["id"], current_user.get("role", "user"))
    if info is None:
        raise HTTPException(status_code=404, detail="Extraction job not found.")
    if info.get("_forbidden"):
        raise HTTPException(status_code=403, detail="Access denied.")
    return info


@router.post("/extract")
async def run_extraction(req: RunExtractionReq, current_user: dict = Depends(get_current_user)):
    """Legacy SSE extraction endpoint — now runs off the asyncio event loop via worker thread."""
    df_state = safe_query(
        "SELECT state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s",
        (current_user["id"], req.project_id),
    )
    if df_state.empty:
        raise HTTPException(status_code=400, detail="No active project.")

    state_data = json.loads(df_state.iloc[0]["state_data"])
    classified = state_data.get("classified_pages") or []
    ready = [p for p in classified if p.get("detected_type") and p["detected_type"] != "unknown"]
    if not ready:
        raise HTTPException(status_code=400, detail="No pages classified for extraction. Please classify drawings first.")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def _progress_cb(prog: int, msg: str) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, {"progress": prog, "status": msg})

    def _run_in_worker() -> None:
        try:
            payload = execute_project_extraction(req.project_id, current_user["id"], progress_cb=_progress_cb)
            loop.call_soon_threadsafe(queue.put_nowait, payload)
        except Exception as exc:
            loop.call_soon_threadsafe(queue.put_nowait, {"error": str(exc)})
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    import worker as bg_worker
    bg_worker._EXECUTOR.submit(_run_in_worker)
    _schedule_cache_cleanup(req.project_id)

    async def event_generator():
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=15.0)
            except asyncio.TimeoutError:
                yield f'data: {json.dumps({"status": "Working in background..."})}\n\n'
                continue
            if item is None:
                break
            yield f'data: {json.dumps(item)}\n\n'

    return StreamingResponse(event_generator(), media_type="text/event-stream")
