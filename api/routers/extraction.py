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


def _dedup_pdf_words_by_pos(
    words: list,
    target_marks: set[str],
    normalize_fn=None,
    tol_pt: float = 8.0,
) -> list[tuple[str, float, float]]:
    """Return deduplicated `(token, xc, yc)` entries for matching marks.

    AutoCAD PDF exporters frequently emit underlined (`%%U`) or bold-stroked
    footing/column tags twice at nearly identical `(x, y)` coordinates (<= 5 pt
    apart), which would otherwise double vector layout counts. Real adjacent
    footings/columns on A1/A3 villa sheets are always > 20 pt apart.
    """
    seen_pos: dict[str, list[tuple[float, float]]] = {}
    out: list[tuple[str, float, float]] = []
    tol_sq = tol_pt * tol_pt
    _has_starred_targets = any("*" in str(m) for m in target_marks)
    for w in words:
        raw_keep_star = str(w[4] or "").strip().rstrip("#,:;")
        raw_no_star = raw_keep_star.rstrip("*")
        # Preserve trailing '*' when starred marks (e.g. C3*, F1*) exist in target_marks
        # so C3* is NEVER collapsed into C3 and double-counted!
        if raw_keep_star.upper() in target_marks:
            tok = raw_keep_star.upper()
        elif _has_starred_targets and raw_keep_star.endswith("*"):
            tok = normalize_fn(raw_keep_star) if normalize_fn else raw_keep_star.upper()
            if tok not in target_marks:
                continue
        else:
            tok = normalize_fn(raw_no_star) if normalize_fn else raw_no_star.upper()
        if tok not in target_marks:
            continue
        xc = (float(w[0]) + float(w[2])) / 2.0
        yc = (float(w[1]) + float(w[3])) / 2.0
        prev_pts = seen_pos.setdefault(tok, [])
        if any((xc - px) ** 2 + (yc - py) ** 2 <= tol_sq for px, py in prev_pts):
            continue
        prev_pts.append((xc, yc))
        out.append((tok, xc, yc))
    return out


def _exclude_schedule_column(
    pts: list[tuple[str, float, float]],
    x_tol: float = 14.0,
) -> list[tuple[str, float, float]]:
    """Remove tokens belonging to a vertical Schedule Table `MARK / TYPE` column.

    On virtually every structural CAD sheet (left, right, or bottom schedule),
    the schedule table lists distinct marks (`F0, F1, F2, F3...` or `C1, C2, C3...`)
    aligned vertically at nearly the exact same `x` coordinate (within ±14 pt).
    Removing that aligned column prevents +1 schedule-row over-counting per mark
    without relying on fragile fixed page-margin cutoffs.
    """
    if len(pts) < 4:
        return pts
    # Group points by x-coordinate clusters within x_tol
    xs = sorted(set(round(p[1], 1) for p in pts))
    sched_x_bands: list[tuple[float, float]] = []
    for x0 in xs:
        in_band = [p for p in pts if abs(p[1] - x0) <= x_tol]
        distinct_marks = {p[0] for p in in_band}
        # A vertical column with >= 3 distinct marks (where each mark appears at most twice in that column)
        # is a schedule table MARK column (on a plan grid, marks are spread across different columns/rows,
        # OR repeated many times rather than listing 3-8 distinct marks once each in a single vertical strip).
        if len(distinct_marks) >= 3 and len(in_band) <= len(distinct_marks) * 2:
            # Verify compact vertical table spacing (not randomly scattered across full 800pt sheet height
            # unless >= 4 distinct marks align tightly within <= 8 pt!)
            ys = sorted(p[2] for p in in_band)
            y_span = ys[-1] - ys[0]
            max_gap = max((ys[i + 1] - ys[i] for i in range(len(ys) - 1)), default=0.0)
            x_spread = max(p[1] for p in in_band) - min(p[1] for p in in_band)
            if (x_spread <= 8.0 and max_gap <= 95.0) or (len(distinct_marks) >= 4 and x_spread <= 14.0 and y_span <= 380.0 and max_gap <= 75.0):
                sched_x_bands.append((min(p[1] for p in in_band) - 6.0, max(p[1] for p in in_band) + 6.0))
    if not sched_x_bands:
        return pts
    filtered = [
        p for p in pts
        if not any(lo <= p[1] <= hi for lo, hi in sched_x_bands)
    ]
    return filtered if filtered else pts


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
        if isinstance(prev_val, dict) and prev_val.get("_ok") is True and (prev_val.get("detected_type") or prev_val.get("drawing_type")) == p["detected_type"]:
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
                _col_pts = _exclude_schedule_column(
                    _dedup_pdf_words_by_pos(_pg.get_text("words"), set(known_marks.keys()))
                )
                for tok, _xc, yc in _col_pts:
                    total_counts[tok] = total_counts.get(tok, 0) + 1
                    if yc < _ph * 0.78:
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

    # Also cross-count column schedule marks (when AI returned count=1 for every column type
    # or omitted Qty!) across ALL column layout / foundation pages using normalized marks (`C-01` == `C1`).
    col_layout_pages = [
        p for p in ready
        if p["pdf"] == "structural" and p["detected_type"] in ("column_layout", "neck_columns", "ground_columns", "columns_1f", "columns_2f", "columns_roof", "foundations")
    ]
    if col_layout_pages:
        import fitz as _fitz_col
        for k, data in results.items():
            if data.get("drawing_type") in ("upper_columns", "column_schedule"):
                cols = data.get("columns") or []
                norm_cols = {normalize_mark(str(c.get("mark", "")).strip()): c for c in cols if c.get("mark")}
                if not norm_cols:
                    continue
                all_unit_counts = all(
                    max(int(c.get("count_gf") or 0), int(c.get("count_1f") or 0), int(c.get("count") or 0)) <= 1
                    for c in cols
                )
                for lp in col_layout_pages:
                    pdf_idx = lp["page_index"]
                    str_pdf_path, internal_idx = _resolve_pdf_page("str", int(pdf_idx))
                    if not (str_pdf_path and os.path.exists(str_pdf_path)):
                        continue
                    try:
                        with _fitz_col.open(str_pdf_path) as _cdoc:
                            if internal_idx >= len(_cdoc):
                                continue
                            _cpg = _cdoc[internal_idx]
                            _cph, _cpw = _cpg.rect.height, _cpg.rect.width
                            plan_c: dict[str, int] = {}
                            tot_c: dict[str, int] = {}
                            _c_pts = _exclude_schedule_column(
                                _dedup_pdf_words_by_pos(_cpg.get_text("words"), set(norm_cols.keys()), normalize_fn=normalize_mark)
                            )
                            for ntok, xc, yc in _c_pts:
                                tot_c[ntok] = tot_c.get(ntok, 0) + 1
                                if yc < _cph * 0.80 and xc < _cpw * 0.84:
                                    plan_c[ntok] = plan_c.get(ntok, 0) + 1
                        counts = plan_c if sum(plan_c.values()) >= max(3, len(norm_cols)) else {
                            mk: max(1, cnt - 1) if cnt > 1 else cnt for mk, cnt in tot_c.items()
                        }
                        if sum(counts.values()) >= max(3, len(norm_cols)):
                            ltype = lp["detected_type"]
                            for nmk, c in norm_cols.items():
                                cnt_v = int(counts.get(nmk) or 0)
                                if cnt_v <= 0:
                                    continue
                                if ltype == "neck_columns" and (all_unit_counts or int(c.get("count_neck") or 0) <= 1):
                                    c["count_neck"] = cnt_v
                                elif ltype in ("ground_columns", "column_layout", "foundations") and (all_unit_counts or int(c.get("count_gf") or 0) <= 1):
                                    c["count_gf"] = cnt_v
                                    if ltype in ("column_layout", "foundations") and (all_unit_counts or int(c.get("count_1f") or 0) <= 1):
                                        c["count_1f"] = cnt_v
                                elif ltype == "columns_1f" and (all_unit_counts or int(c.get("count_1f") or 0) <= 1):
                                    c["count_1f"] = cnt_v
                                elif ltype == "columns_2f" and (all_unit_counts or int(c.get("count_2f") or 0) <= 1):
                                    c["count_2f"] = cnt_v
                                elif ltype == "columns_roof" and (all_unit_counts or int(c.get("count_roof") or 0) <= 1):
                                    c["count_roof"] = cnt_v
                                c["count_source"] = "column_layout_fitz"
                    except Exception as ex:
                        print(f"Error counting columns with PyMuPDF: {ex}")
                    finally:
                        _release_memory()

    # Cross-check footing mark counts (F1, F2, CF1...) on foundations layout PDF pages using
    # normalized marks (so F-01 == F1). Runs whenever ANY footing mark has count <= 1 OR
    # vector plan counts clearly find more occurrences than AI counted on the layout!
    try:
        import fitz as _fitz_f
        for k, data in results.items():
            if (data.get("drawing_type") or data.get("detected_type")) != "foundations":
                continue
            foots = data.get("footings") or []
            if not foots:
                continue
            f_marks = {}
            for f in foots:
                raw_mk = str(f.get("mark") or f.get("type") or "").strip()
                if raw_mk:
                    f_marks[normalize_mark(raw_mk)] = f
            if not f_marks:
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
                _fpw = _fpg.rect.width
                plan_f_counts = {}
                tot_f_counts = {}
                _f_raw_pts = _dedup_pdf_words_by_pos(_fpg.get_text("words"), set(f_marks.keys()), normalize_fn=normalize_mark)
                _f_clean_pts = _exclude_schedule_column(_f_raw_pts)
                _sched_removed = len(_f_clean_pts) < len(_f_raw_pts)
                for tok, xc, yc in _f_clean_pts:
                    tot_f_counts[tok] = tot_f_counts.get(tok, 0) + 1
                    # When schedule column was dynamically identified & removed, count ALL remaining layout marks!
                    if _sched_removed or (yc < _fph * 0.76 and xc < _fpw * 0.80):
                        plan_f_counts[tok] = plan_f_counts.get(tok, 0) + 1
                use_f = plan_f_counts if sum(plan_f_counts.values()) >= len(f_marks) else {
                    mk: max(1, cnt - 1) if cnt > 1 else cnt for mk, cnt in tot_f_counts.items()
                }
                if _sched_removed and sum(use_f.values()) >= len(f_marks):
                    # Authoritative layout count after removing schedule column — fixes BOTH AI under-counts AND +1 schedule-row over-counts!
                    for mk, f_obj in f_marks.items():
                        vec_c = int(use_f.get(mk) or 0)
                        if vec_c > 0:
                            f_obj["count"] = vec_c
                            f_obj["count_source"] = "footing_layout_fitz_clean"
                elif sum(use_f.values()) > sum(int(f.get("count") or 0) for f in foots):
                    for mk, f_obj in f_marks.items():
                        ai_c = int(f_obj.get("count") or 0)
                        vec_c = int(use_f.get(mk) or 0)
                        # Reconcile when AI missed count (<=1) OR under-counted by >=2 vs vector layout
                        if vec_c > ai_c and (ai_c <= 1 or vec_c >= ai_c + 2):
                            f_obj["count"] = vec_c
                            f_obj["count_source"] = "footing_layout_fitz"
            _release_memory()
    except Exception as _fe:
        print(f"Error counting footings with PyMuPDF: {_fe}")

    # Deterministic founding / excavation depth, neck-column height, solid-block height, and parapet height
    # computed from printed elevation levels & structural dimensions across ALL section/foundation/tie-beam sheets.
    from workflow.structural_extractors import (
        compute_subgrade_depths_from_levels,
        extract_subgrade_from_pdf_text,
    )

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
    _has_para_h = any(
        isinstance(v, dict) and float(v.get("parapet_height_m") or v.get("parapet_height") or 0) > 0
        for v in results.values()
    )

    # First, combine any printed elevation levels & structural thicknesses extracted across separate sheets
    _combined_levels: dict[str, Any] = {}
    _level_source_sheets: dict[str, str] = {}
    _footing_depths_seen: list[float] = []
    for _rk_l, _rv in results.items():
        if not isinstance(_rv, dict) or not _rv.get("_ok"):
            continue
        for _lk in (
            "ffl_m", "ngl_m", "plinth_height_m", "top_of_tie_beam_m", "bottom_of_tie_beam_m", "tb_depth",
            "top_of_footing_m", "bottom_of_footing_m", "top_of_pcc_m", "bottom_of_pcc_m",
            "pcc_thickness_m", "pcc_thickness",
            "excavation_depth", "neck_column_height", "solid_block_height", "solid_block_subgrade_height",
        ):
            if _rv.get(_lk) is not None and _lk not in _combined_levels:
                _combined_levels[_lk] = _rv[_lk]
                _level_source_sheets[_lk] = _rk_l
        for _ftg in (_rv.get("footings") or []):
            try:
                _fd = float(_ftg.get("depth") or _ftg.get("depth_m") or 0)
                if 0.20 <= _fd <= 1.50:
                    _footing_depths_seen.extend([round(_fd, 3)] * max(1, int(_ftg.get("count") or 1)))
            except (TypeError, ValueError):
                pass
    if _footing_depths_seen and "footing_thickness_m" not in _combined_levels:
        _footing_depths_seen.sort()
        _combined_levels["footing_thickness_m"] = _footing_depths_seen[len(_footing_depths_seen) // 2]
        _level_source_sheets["footing_thickness_m"] = "footing_schedule_median"

    # Deterministic official UAE Municipality Area Table scan (0 API calls, <5MB RAM) +
    # full-PDF structural General-Notes excavation/founding depth scan.
    try:
        from workflow.area_table_extractor import (
            extract_areas_from_arch_pdfs,
            extract_subgrade_from_all_structural_pages,
        )
        _arch_pdf_paths = []
        for _b in (state_data.get("arch_boundaries") or []):
            _p = os.path.join(project_cache, _b.get("pdf_path") or "")
            if os.path.exists(_p) and _p not in _arch_pdf_paths:
                _arch_pdf_paths.append(_p)
        if not _arch_pdf_paths and os.path.exists(os.path.join(project_cache, "arch_0.pdf")):
            _arch_pdf_paths.append(os.path.join(project_cache, "arch_0.pdf"))
        if _arch_pdf_paths:
            state_data["_area_table"] = extract_areas_from_arch_pdfs(_arch_pdf_paths)
            if state_data["_area_table"] and len(state_data["_area_table"]) > 1:
                print(f"[AreaTable] Printed official areas: { {k: v for k, v in state_data['_area_table'].items() if k != 'sources'} }")

        _str_pdf_paths = []
        for _b in (state_data.get("str_boundaries") or []):
            _p = os.path.join(project_cache, _b.get("pdf_path") or "")
            if os.path.exists(_p) and _p not in _str_pdf_paths:
                _str_pdf_paths.append(_p)
        if not _str_pdf_paths and os.path.exists(os.path.join(project_cache, "str_0.pdf")):
            _str_pdf_paths.append(os.path.join(project_cache, "str_0.pdf"))
        if _str_pdf_paths:
            _gen_sub = extract_subgrade_from_all_structural_pages(_str_pdf_paths)
            state_data["_str_subgrade"] = dict(_gen_sub)
            for _lk, _lv in _gen_sub.items():
                if _lv is not None and _lk not in _combined_levels:
                    _combined_levels[_lk] = _lv
                    _level_source_sheets[_lk] = "str_all_pages_regex"
    except Exception as _at_err:
        print(f"[AreaTable/Subgrade] non-fatal error: {_at_err}")

    if not (_has_exc_depth and _has_neck_h and _has_solid_h and _has_para_h):
        # Scan classified section/substructure/elevation sheets AND any unclassified typical-section/detail sheets
        _scan_pages = list(ready) + [
            p for p in classified
            if p.get("detected_type") == "unknown"
            and any(kw in str(p.get("text_preview") or "").upper() for kw in ("FOOTING", "FOUNDING", "EXCAVATION", "TIE BEAM", "N.G.L", "NGL", "F.F.L", "FFL", "PLINTH", "T.O.F", "B.O.F", "PARAPET", "SECTION", "P.C.C", "PCC", "BLINDING"))
        ]
        _target_rk = next(
            (k for k, v in results.items() if isinstance(v, dict) and v.get("_ok") and (v.get("drawing_type") or v.get("detected_type")) in ("foundations", "tie_beam", "sections", "elevations")),
            None,
        )
        _para_target_rk = next(
            (k for k, v in results.items() if isinstance(v, dict) and v.get("_ok") and (v.get("drawing_type") or v.get("detected_type")) in ("sections", "elevations")),
            _target_rk,
        )
        for p in _scan_pages:
            dt_p = p.get("detected_type")
            if dt_p not in ("foundations", "neck_columns", "tie_beam", "elevations", "sections", "ground_floor_plan", "setting_out", "unknown"):
                continue
            pfx = "str" if p.get("pdf") == "structural" else "arch"
            p_path, p_iidx = _resolve_pdf_page(pfx, int(p.get("page_index", 0)))
            ptxt = _read_full_pdf_page_text(p_path, p_iidx, "")
            if ptxt:
                _rx_vals = extract_subgrade_from_pdf_text(ptxt)
                for _lk, _lv in _rx_vals.items():
                    if dt_p in ("ground_floor_plan", "setting_out") and _lk not in ("ffl_m", "ngl_m"):
                        continue
                    if _lk == "parapet_height_m":
                        if not _has_para_h and _para_target_rk and _para_target_rk in results and isinstance(results[_para_target_rk], dict):
                            if not results[_para_target_rk].get("parapet_height_m"):
                                results[_para_target_rk]["parapet_height_m"] = _lv
                                _has_para_h = True
                    elif _lk not in _combined_levels:
                        _combined_levels[_lk] = _lv
                        _level_source_sheets[_lk] = f"{p['pdf']}_p{p['page_num']}_regex"
                # Deterministic compound/boundary wall length regex on setting_out / ground_floor_plan
                if dt_p in ("setting_out", "ground_floor_plan"):
                    _cw_m = re.search(
                        r"(?:COMPOUND|BOUNDARY|FENCE)\s+WALL\s*(?:TOTAL\s*)?(?:LENGTH|PERIMETER|RUN)?"
                        r"[^\n\d]{0,18}(\d{2,3}(?:\.\d{1,2})?)\s*(?:m|lm|r\.?m\.?)\b",
                        ptxt,
                        re.IGNORECASE,
                    )
                    if _cw_m:
                        try:
                            _cw_v = float(_cw_m.group(1))
                            if 12.0 <= _cw_v <= 300.0:
                                _cw_rk = f"{p['pdf']}_p{p['page_num']}_{dt_p}"
                                if _cw_rk in results and isinstance(results[_cw_rk], dict) and not float(results[_cw_rk].get("compound_length") or 0):
                                    results[_cw_rk]["compound_length"] = round(_cw_v, 2)
                        except (TypeError, ValueError):
                            pass
            _release_memory()

        _computed_sub = compute_subgrade_depths_from_levels(_combined_levels)
        # High-DPI Quadrant Vision fallback ONLY when excavation_depth is STILL missing after all
        # classified sheets + full-PDF General Notes regex!
        # Pass A: High-DPI (220 DPI) crop of the Notes / Soil-Report box on the `foundations` sheet
        #         (reads pasted Soil Report screenshots like "Excavate the ground up to 1.25 m").
        # Pass B: High-DPI (220 DPI) top-half crop of concise `unknown` typical-footing / standard-detail
        #         sheets (reads tiny vertical callouts like "NOT LESS THAN 1200mm + 100mm BLINDING" or "1.2m (4'-0") MIN.").
        if not _has_exc_depth and _computed_sub.get("excavation_depth") is None:
            def _render_highdpi_crop(pdf_p: str, i_idx: int, clip_fracs: tuple[float, float, float, float]) -> bytes | None:
                if not (pdf_p and os.path.exists(pdf_p)):
                    return None
                try:
                    import fitz as _fitz_hd
                    with _HEAVY_MEM_LOCK:
                        with _fitz_hd.open(pdf_p) as _hdoc:
                            if not (0 <= i_idx < len(_hdoc)):
                                return None
                            _hpg = _hdoc[i_idx]
                            _hr = _hpg.rect
                            _clip = _fitz_hd.Rect(
                                _hr.x0 + _hr.width * clip_fracs[0],
                                _hr.y0 + _hr.height * clip_fracs[1],
                                _hr.x0 + _hr.width * clip_fracs[2],
                                _hr.y0 + _hr.height * clip_fracs[3],
                            )
                            _sc = min(1800.0 / max(_clip.width, _clip.height, 1.0), 3.0)
                            _hpix = _hpg.get_pixmap(matrix=_fitz_hd.Matrix(_sc, _sc), clip=_clip, colorspace=_fitz_hd.csRGB, alpha=False)
                            _out_b = _hpix.tobytes("jpeg", jpg_quality=90)
                            del _hpix
                            return _out_b
                except Exception:
                    return None

            _sub_hd_prompt = (
                "This is a high-resolution zoomed crop of a UAE structural foundation notes box / soil report recommendation / typical footing section detail.\n"
                "Read EVERY printed note, table, and vertical dimension callout VERY CAREFULLY — including BOTH metric (`1.25m`, `1200mm`, `1500mm`, `100mm PCC`) AND imperial (`4'-0\"` = 1.22m, `3'-0\"` = 0.91m, `6\" PCC` = 0.15m, `4\" PCC` = 0.10m)!\n"
                "Extract ONLY explicitly printed sub-grade depths and datum levels in METRES (never invent defaults; use null if truly absent):\n"
                "- excavation_depth: founding/excavation depth below N.G.L / Existing Ground Level down to bottom of PCC blinding (e.g. if it says 'Excavate up to 1.25 m below EGL' -> 1.25; if it says 'NOT LESS THAN 1200mm' from NGL to footing bottom + '100mm THK BLINDING' -> 1.30; if '1.2m (4'-0\") MIN.' + 0.10m PCC -> 1.30; ignore placeholder '-0.00M')\n"
                "- ngl_m: Natural Ground Level (usually 0.00)\n"
                "- ffl_m: Ground Floor Finished Floor Level above NGL (e.g. 0.45, 0.60, 0.90)\n"
                "- top_of_footing_m: Top of Footing level (negative below NGL if shown)\n"
                "- bottom_of_footing_m: Bottom of Footing / Foundation level below EGL (e.g. -1.00 or -1.20)\n"
                "- bottom_of_pcc_m: Bottom of PCC blinding / Excavation level (e.g. -1.25 or -1.30)\n"
                "- bottom_of_tie_beam_m: Bottom of Tie Beam / Ground Beam level\n"
                "- pcc_thickness_m: PCC / blinding thickness in metres (e.g. 0.10 for 100mm/4\", 0.15 for 150mm/6\")\n"
                "- neck_column_height: explicit vertical height of neck column if printed\n"
                "- solid_block_height: explicit vertical height of solid blockwork below tie beam if printed\n"
                'Return ONLY JSON: {"excavation_depth":null,"ngl_m":null,"ffl_m":null,"top_of_footing_m":null,"bottom_of_footing_m":null,"bottom_of_pcc_m":null,"bottom_of_tie_beam_m":null,"pcc_thickness_m":null,"neck_column_height":null,"solid_block_height":null}'
            )

            _hd_targets: list[tuple[str, bytes, str]] = []
            # Pass A: Foundations sheet Notes / Soil Report right-top crop (x: 0.48..0.88, y: 0.0..0.60)
            for _fp in ready:
                if _fp.get("pdf") == "structural" and _fp.get("detected_type") == "foundations":
                    _f_idx = int(_fp.get("page_index", 0))
                    _f_pdf, _f_iidx = _resolve_pdf_page("str", _f_idx)
                    _nb = _render_highdpi_crop(_f_pdf, _f_iidx, (0.48, 0.0, 0.88, 0.62))
                    if _nb:
                        _hd_targets.append((f"str_p{_fp.get('page_num')}_notes_hd", _nb, ""))
                    break

            # Pass B: Concise unknown typical-footing / standard-detail sheets (top 62% at 220 DPI!)
            _typ_ftg_cands = []
            for _cp in classified:
                if _cp.get("pdf") != "structural" or _cp.get("detected_type") != "unknown":
                    continue
                _cp_idx = int(_cp.get("page_index", 0))
                _cp_pdf, _cp_iidx = _resolve_pdf_page("str", _cp_idx)
                _cp_txt = _read_full_pdf_page_text(_cp_pdf, _cp_iidx, str(_cp.get("text_preview") or "")).upper()
                if "BOUNDARY WALL" in _cp_txt or "COMPOUNDWALL" in _cp_txt or "SWIMMING POOL" in _cp_txt:
                    continue
                _is_explicit_ftg_sec = (
                    ("TYPICAL SECTION" in _cp_txt or "FOOTING" in _cp_txt or "FOUNDING" in _cp_txt or "NECK COLUMN" in _cp_txt)
                    and len(_cp_txt) < 5500
                )
                _is_early_std_sheet = (_cp_idx <= 3 and len(_cp_txt) < 2500)
                if _is_explicit_ftg_sec:
                    _typ_ftg_cands.append((0 if "TYPICAL SECTION" in _cp_txt else 1, _cp_idx, _cp, _cp_pdf, _cp_iidx, _cp_txt))
                elif _is_early_std_sheet:
                    _typ_ftg_cands.append((2, _cp_idx, _cp, _cp_pdf, _cp_iidx, _cp_txt))
            _typ_ftg_cands.sort(key=lambda x: (x[0], x[1]))
            for _prio, _cp_idx, _cp, _cp_pdf, _cp_iidx, _cp_txt in _typ_ftg_cands[:4]:
                _tb = _render_highdpi_crop(_cp_pdf, _cp_iidx, (0.0, 0.0, 0.88, 0.62))
                if _tb:
                    _hd_targets.append((f"str_p{_cp.get('page_num')}_typ_hd", _tb, _cp_txt))

            for _tag, _crop_b, _ctx_txt in _hd_targets:
                if _computed_sub.get("excavation_depth") is not None:
                    break
                def _read_hd_sub(_ib=_crop_b, _txt=_ctx_txt):
                    from workflow.step3_extract import _ask_ai_with_retry, parse_json
                    from utils.key_manager import get_key_manager
                    _pr = _sub_hd_prompt
                    if _txt.strip():
                        _pr += f"\n--- TEXT ---\n{_txt[:2000]}\n---"
                    _raw = asyncio.run(_ask_ai_with_retry(_ib, _pr, get_key_manager(), force_reextract=bool(force_reextract)))
                    return parse_json(_raw)
                _ts_res = _run_bounded(f"subgrade_hd_{_tag}", _read_hd_sub, timeout_s=45.0)
                if isinstance(_ts_res, dict) and "_error" not in _ts_res:
                    for _lk, _lv in _ts_res.items():
                        if _lv is not None and _lk not in _combined_levels:
                            _combined_levels[_lk] = _lv
                            _level_source_sheets[_lk] = _tag
                    _computed_sub = compute_subgrade_depths_from_levels(_combined_levels)
                _release_memory()

        if _computed_sub.get("_subgrade_derivation_log"):
            print(f"[Sub-Grade Derived] sources={_level_source_sheets} | {_computed_sub['_subgrade_derivation_log']}")
        _sub_targets = []
        if _target_rk and _target_rk in results and isinstance(results[_target_rk], dict):
            _sub_targets.append(results[_target_rk])
        for _rv in results.values():
            if isinstance(_rv, dict) and _rv.get("_ok") and (_rv.get("drawing_type") or _rv.get("detected_type")) == "foundations":
                if _rv not in _sub_targets:
                    _sub_targets.append(_rv)
                break
        for _tgt_d in _sub_targets:
            for _sk in (
                "excavation_depth", "neck_column_height", "solid_block_height",
                "top_of_footing_m", "bottom_of_footing_m", "top_of_pcc_m", "bottom_of_pcc_m",
                "pcc_thickness_m", "top_of_tie_beam_m", "bottom_of_tie_beam_m",
            ):
                _cur_sv = _tgt_d.get(_sk)
                # Fill ONLY when missing/zero — NEVER overwrite a genuinely printed value!
                if _computed_sub.get(_sk) is not None and _cur_sv is None:
                    _tgt_d[_sk] = _computed_sub[_sk]
                elif _sk in ("excavation_depth", "neck_column_height", "solid_block_height") and _computed_sub.get(_sk) is not None and not _cur_sv:
                    _tgt_d[_sk] = _computed_sub[_sk]
            if _computed_sub.get("_subgrade_derivation_log"):
                _tgt_d["_subgrade_derivation_log"] = _computed_sub["_subgrade_derivation_log"]
    else:
        _computed_sub = compute_subgrade_depths_from_levels(_combined_levels)
        if _computed_sub.get("_subgrade_derivation_log"):
            print(f"[Sub-Grade Derived] sources={_level_source_sheets} | {_computed_sub['_subgrade_derivation_log']}")
        for _rv in results.values():
            if isinstance(_rv, dict) and _rv.get("_ok") and (_rv.get("drawing_type") or _rv.get("detected_type")) == "foundations":
                for _sk in ("excavation_depth", "neck_column_height", "solid_block_height"):
                    _cur_sv = _rv.get(_sk)
                    if _computed_sub.get(_sk) is not None and not _cur_sv:
                        _rv[_sk] = _computed_sub[_sk]
                if _computed_sub.get("_subgrade_derivation_log"):
                    _rv["_subgrade_derivation_log"] = _computed_sub["_subgrade_derivation_log"]
                break

    # Dedicated lightweight Boundary / Compound Wall Layout Vision pass (at most 1 architectural sheet!):
    # Sheets titled "BOUNDARY WALL PLAN / LAYOUT" or "COMPOUND WALL PLAN / LAYOUT" are kept as
    # `unknown` so they never pollute villa room/footing totals, so we read ONLY the new compound wall
    # linear length & gate deduction from that dedicated boundary-wall sheet when present!
    try:
        _bw_cand = None
        for _cp in classified:
            if _cp.get("pdf") != "architectural" or _cp.get("detected_type") != "unknown":
                continue
            _cp_idx = int(_cp.get("page_index", 0))
            _cp_pdf, _cp_iidx = _resolve_pdf_page("arch", _cp_idx)
            _cp_txt = _read_full_pdf_page_text(_cp_pdf, _cp_iidx, str(_cp.get("text_preview") or "")).upper()
            if (
                re.search(r"\b(?:BOUNDARY|COMPOUND|FENCE)\s*WALL\b", _cp_txt)
                and any(k in _cp_txt for k in ("LAYOUT", "PLAN", "SITE"))
                and "FOOTING SCHEDULE" not in _cp_txt
            ):
                _bw_cand = (_cp, _cp_txt)
                break
        if _bw_cand is not None:
            _cp, _cp_txt = _bw_cand
            _cp_idx = int(_cp.get("page_index", 0))
            _cp_img = _find_page_image(project_cache, "architectural", _cp_idx)
            if not _cp_img:
                _cp_pdf, _cp_iidx = _resolve_pdf_page("arch", _cp_idx)
                if _cp_pdf and os.path.exists(_cp_pdf):
                    try:
                        import fitz as _fitz_bw
                        with _HEAVY_MEM_LOCK:
                            with _fitz_bw.open(_cp_pdf) as _bdoc:
                                if 0 <= _cp_iidx < len(_bdoc):
                                    _bpg = _bdoc[_cp_iidx]
                                    _bscale = min(1400.0 / max(_bpg.rect.width, _bpg.rect.height, 1.0), 1.8)
                                    _bpix = _bpg.get_pixmap(matrix=_fitz_bw.Matrix(_bscale, _bscale), colorspace=_fitz_bw.csRGB, alpha=False)
                                    _cp_img = os.path.join(project_cache, f"arch_page_{_cp_idx}.jpg")
                                    with open(_cp_img, "wb") as _jf:
                                        _jf.write(_bpix.tobytes("jpeg", jpg_quality=88))
                                    del _bpix
                    except Exception:
                        _cp_img = None
            if _cp_img and os.path.exists(_cp_img):
                def _read_boundary_wall():
                    from workflow.step3_extract import _ask_ai_with_retry, parse_json
                    from utils.key_manager import get_key_manager
                    with open(_cp_img, "rb") as _f:
                        _ib = _f.read()
                    _prompt = (
                        "This architectural drawing is a UAE villa BOUNDARY WALL / COMPOUND WALL LAYOUT.\n"
                        "Measure the TOTAL OVERALL length of NEW compound/boundary wall to be built (in METRES):\n"
                        "1. Identify each plot boundary side (Front, Rear, Left, Right) from printed plot dimensions.\n"
                        "2. EXCLUDE a side ONLY if it is explicitly written as 'EXISTING WALL' / 'EXISTING BOUNDARY WALL' / 'EXISTING COMPOUND WALL' (NOTE: generic parcel labels like 'NEIGHBOR PLOT 12345' or 'ADJACENT PLOT' do NOT mean an existing wall is built — include those sides!).\n"
                        "3. Measure overall length along the new boundary sides (do NOT double-count the same side across elevations/sections on this sheet).\n"
                        'Return ONLY JSON: {"compound_length": 0.0, "plot_length_m": null, "plot_width_m": null, '
                        '"gate_opening_width_m": 0.0, "has_existing_neighbor_walls": false, "notes": ""}'
                    )
                    if _cp_txt.strip():
                        _prompt += f"\n--- TEXT ---\n{_cp_txt[:2500]}\n---"
                    _raw = asyncio.run(_ask_ai_with_retry(_ib, _prompt, get_key_manager(), force_reextract=bool(force_reextract)))
                    return parse_json(_raw)
                _bw_res = _run_bounded("boundary_wall_layout", _read_boundary_wall, timeout_s=45.0)
                if isinstance(_bw_res, dict) and float(_bw_res.get("compound_length") or 0) >= 10.0:
                    _bw_cl = round(float(_bw_res["compound_length"]), 2)
                    # Store on a dedicated lightweight record so data_review picks it up cleanly
                    _bw_target = next(
                        (v for v in results.values() if isinstance(v, dict) and v.get("_ok") and (v.get("drawing_type") or v.get("detected_type")) == "setting_out"),
                        None,
                    )
                    if _bw_target is not None:
                        _bw_target["compound_length"] = _bw_cl
                        _bw_target["_from_boundary_wall_sheet"] = True
                        if _bw_res.get("has_existing_neighbor_walls"):
                            _bw_target["has_existing_neighbor_walls"] = True
                        if _bw_res.get("has_existing_neighbor_walls"):
                            _bw_target["has_existing_neighbor_walls"] = True
                        if _bw_res.get("gate_opening_width_m"):
                            _bw_target["gate_opening_width_m"] = float(_bw_res["gate_opening_width_m"])
                    else:
                        results[f"architectural_p{_cp.get('page_num')}_setting_out"] = {
                            "_ok": True,
                            "drawing_type": "setting_out",
                            "detected_type": "setting_out",
                            "pdf": "architectural",
                            "page_num": _cp.get("page_num"),
                            "page_index": _cp_idx,
                            "compound_length": _bw_cl,
                            "plot_length_m": _bw_res.get("plot_length_m"),
                            "plot_width_m": _bw_res.get("plot_width_m"),
                            "gate_opening_width_m": _bw_res.get("gate_opening_width_m"),
                            "has_existing_neighbor_walls": bool(_bw_res.get("has_existing_neighbor_walls")),
                            "notes": f"Dedicated Boundary Wall Layout read: {_bw_res.get('notes', '')}",
                        }
                    print(f"[BoundaryWall] Extracted compound_length={_bw_cl}m from arch p{_cp.get('page_num')}")
                _release_memory()
    except Exception as _bw_err:
        print(f"[BoundaryWall] non-fatal error: {_bw_err}")

    state_data["extraction_results"] = results
    state_data["current_step"] = 4

    _release_memory()
    _emit(83, "Reconciling door & window schedule counts...")
    # Only skip openings_counter's Vision pass when Step 3 ALREADY extracted real non-zero
    # window dimensions from schedule sheets (prevents T3 0.0 m² window area when doors were
    # extracted but window sizes were missing/zero!).
    _has_ai_window_sizes = any(
        isinstance(v, dict)
        and v.get("_ok")
        and (v.get("drawing_type") or v.get("detected_type")) in ("schedules", "door_schedule", "window_schedule", "arch_doors", "arch_windows")
        and any(
            float(w.get("width_m") or w.get("width_mm") or w.get("width") or 0) > 0
            and float(w.get("height_m") or w.get("height_mm") or w.get("height") or 0) > 0
            for w in (v.get("windows") or [])
        )
        for v in results.values()
    )
    from workflow.openings_counter import extract_openings_for_project
    vec_openings = _run_bounded(
        "openings_counter",
        lambda: extract_openings_for_project(
            project_cache,
            use_vision=not _has_ai_window_sizes,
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
    # General Window Size Recovery Pass: whenever window marks were counted (> 0) on floor
    # plans but window_area is still 0.0 m² (missing W × H), run a bounded high-res crop pass
    # over schedules -> elevations -> GF/1F plans to recover real printed dimensions!
    _op_tot = (confirmed.get("openings") or {}).get("totals") or {}
    _cur_wins_list = (confirmed.get("openings") or {}).get("windows") or []
    _win_cnt_chk = int(_op_tot.get("window_count") or len(_cur_wins_list))
    _win_area_chk = float(_op_tot.get("window_area") or 0.0)
    if _win_cnt_chk > 0 and _win_area_chk <= 0.0:
        import time as _t_win
        from workflow.step3_extract import extract_window_sizes_targeted, parse_window_sizes_from_text

        _missing_win_marks = [
            normalize_mark(str(w.get("mark") or "").strip())
            for w in _cur_wins_list
            if (w.get("mark") and (float(w.get("width_m") or 0) <= 0 or float(w.get("height_m") or 0) <= 0))
        ]
        # Include ANY architectural sheet (schedules -> elevations -> sections -> unknown window detail sheets -> floor plans)
        # NEVER let `unknown` pages crowd out schedules/elevations/sections!
        _win_token_re = re.compile(r"\b(?:W[\-\s]?0*[1-9]\d?|CW[\-\s]?0*[1-9]\d?|DW[\-\s]?0*[1-9]\d?|SW[\-\s]?0*[1-9]\d?|WINDOW|ALUMINI?UM|GLAZING)\b", re.IGNORECASE)
        _primary_win_prio = ("schedules", "window_schedule", "arch_windows", "elevations", "sections", "ground_floor_plan", "first_floor_plan", "second_floor_plan")
        _primary_cands = []
        _unknown_cands = []
        _seen_w_idx = set()
        for p in list(ready) + [cp for cp in classified if cp.get("pdf") == "architectural" and cp.get("detected_type") == "unknown"]:
            if p.get("pdf") != "architectural":
                continue
            dt_w = p.get("detected_type") or "unknown"
            w_idx_c = int(p.get("page_index", 0))
            if w_idx_c in _seen_w_idx:
                continue
            if dt_w in _primary_win_prio:
                _seen_w_idx.add(w_idx_c)
                _primary_cands.append(p)
            elif dt_w == "unknown":
                w_pdf_u, w_ii_u = _resolve_pdf_page("arch", w_idx_c)
                txt_u = _read_full_pdf_page_text(w_pdf_u, w_ii_u, arch_texts[w_idx_c] if w_idx_c < len(arch_texts) else "")
                if txt_u and _win_token_re.search(txt_u):
                    _seen_w_idx.add(w_idx_c)
                    _unknown_cands.append(p)
        _primary_cands.sort(key=lambda p: (_primary_win_prio.index(p.get("detected_type")), int(p.get("page_index", 0))))
        _unknown_cands.sort(key=lambda p: int(p.get("page_index", 0)))
        # Interleave: schedules first, then up to 2 unknown window-detail sheets, then elevations/sections/plans (up to 5 total!)
        _sched_only = [p for p in _primary_cands if p.get("detected_type") in ("schedules", "window_schedule", "arch_windows")]
        _non_sched = [p for p in _primary_cands if p not in _sched_only]
        _win_cands = _sched_only + _unknown_cands[:2] + _non_sched
        _recovered_sizes: dict[str, tuple[float, float]] = {}
        _cand_texts: dict[int, str] = {}

        # Step A: Zero-latency deterministic PDF text/vector scan across ALL candidate sheets FIRST!
        _emit(86, "Scanning schedules, details, elevations & sections for printed window sizes...")
        for wp in _win_cands:
            w_idx = int(wp.get("page_index", 0))
            w_pdf, w_iidx = _resolve_pdf_page("arch", w_idx)
            w_txt = _read_full_pdf_page_text(w_pdf, w_iidx, arch_texts[w_idx] if w_idx < len(arch_texts) else "")
            _cand_texts[w_idx] = w_txt or ""
            for mk_r, sz_r in parse_window_sizes_from_text(w_txt or "").items():
                if mk_r not in _recovered_sizes:
                    _recovered_sizes[mk_r] = sz_r
            _release_memory()

        # Step B: Vision recovery over up to 5 sheets (NEVER stops after `unknown` before checking elevations/sections!)
        _still_missing = [m for m in _missing_win_marks if m not in _recovered_sizes] if _missing_win_marks else ([] if _recovered_sizes else _missing_win_marks)
        if _still_missing or not _recovered_sizes:
            _win_deadline = _t_win.monotonic() + 120.0
            _max_vis_sheets = min(5, len(_win_cands))
            for wi, wp in enumerate(_win_cands[:_max_vis_sheets], start=1):
                if _t_win.monotonic() >= _win_deadline:
                    break
                w_idx = int(wp.get("page_index", 0))
                w_img = os.path.join(project_cache, f"arch_page_{w_idx}.jpg")
                w_pdf, w_iidx = _resolve_pdf_page("arch", w_idx)
                w_txt = _cand_texts.get(w_idx, "")
                per_sheet_budget = min(40.0, max(12.0, _win_deadline - _t_win.monotonic()))
                _emit(87, f"Recovering window W×H dimensions ({wi}/{_max_vis_sheets}: {wp.get('detected_type')})...")
                got_w = _run_bounded(
                    f"win_size_recovery_{wp.get('detected_type')}",
                    lambda _img=w_img, _pdf=w_pdf, _ii=w_iidx, _dt=wp.get("detected_type") or "unknown", _tx=w_txt: extract_window_sizes_targeted(
                        _img, _pdf, _ii, _dt, _still_missing or _missing_win_marks, _tx
                    ),
                    timeout_s=per_sheet_budget,
                ) or {}
                for mk_r, sz_r in got_w.items():
                    if mk_r not in _recovered_sizes:
                        _recovered_sizes[mk_r] = sz_r
                _release_memory()
                _still_missing = [m for m in _missing_win_marks if m not in _recovered_sizes]
                if _missing_win_marks and not _still_missing:
                    break

        if _recovered_sizes:
            # Attach recovered real dimensions onto _vector_openings and/or schedule results
            _vo = state_data.get("_vector_openings")
            if isinstance(_vo, dict) and _vo.get("windows"):
                for vw in _vo["windows"]:
                    nmk = normalize_mark(str(vw.get("mark") or "").strip())
                    if nmk in _recovered_sizes and (float(vw.get("width_m") or 0) <= 0 or float(vw.get("height_m") or 0) <= 0):
                        vw["width_m"], vw["height_m"] = _recovered_sizes[nmk]
                        vw["size_source"] = "targeted_crop_recovery"
            # Also update or attach schedule window records so reconstruct_project_inputs sees them
            _sched_target = next(
                (v for v in results.values() if isinstance(v, dict) and v.get("_ok") and (v.get("drawing_type") or v.get("detected_type")) in ("schedules", "window_schedule", "arch_windows")),
                None,
            )
            if _sched_target is not None:
                _existing_sw = list(_sched_target.get("windows") or [])
                _sw_by_mk = {normalize_mark(str(x.get("mark") or "").strip()): x for x in _existing_sw if x.get("mark")}
                for mk_r, (wm_r, hm_r) in _recovered_sizes.items():
                    if mk_r in _sw_by_mk:
                        if float(_sw_by_mk[mk_r].get("width_m") or 0) <= 0:
                            _sw_by_mk[mk_r]["width_m"] = wm_r
                        if float(_sw_by_mk[mk_r].get("height_m") or 0) <= 0:
                            _sw_by_mk[mk_r]["height_m"] = hm_r
                    else:
                        _existing_sw.append({"mark": mk_r, "width_m": wm_r, "height_m": hm_r, "count": 1})
                _sched_target["windows"] = _existing_sw
            state_data["extraction_results"] = results
            reconstruct_project_inputs(state_data)
            confirmed = state_data.get("confirmed_auto_data") or {}
            warnings = sanity_check(confirmed, custom_settings)
            _op_tot = (confirmed.get("openings") or {}).get("totals") or {}
            _win_area_chk = float(_op_tot.get("window_area") or 0.0)

        if _win_area_chk <= 0.0:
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

    # Fix #1: If excavation_depth is still null/missing after initial extraction + regex,
    # enqueue a focused re-read of the foundations/sections sheet before returning null!
    if confirmed.get("excavation_depth") is None or float(confirmed.get("excavation_depth") or 0) <= 0:
        _sub_retry_msg = (
            "excavation_depth was not extracted on the first pass — inspect the typical footing / "
            "foundation section detail & notes carefully for founding level, B.O.PCC, B.O.F, T.O.F, NGL, and FFL."
        )
        for _sdt in ("foundations", "sections"):
            if any(p.get("detected_type") == _sdt for p in ready):
                retry_map.setdefault(_sdt, []).append(_sub_retry_msg)
                break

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
                if len(retry_args) >= 3:
                    break

        if retry_args:
            retry_count = 0
            total_retries = len(retry_args)
            t_rezoom_deadline = _t_mod.monotonic() + 120.0
            for r_arg in retry_args:
                if _t_mod.monotonic() >= t_rezoom_deadline:
                    break
                try:
                    rem = max(8.0, t_rezoom_deadline - _t_mod.monotonic())
                    item = _run_bounded(f"rezoom_{r_arg[0].get('detected_type')}", lambda a=r_arg: extract_single_page(a), timeout_s=rem)
                    if item:
                        key, val = item
                        if isinstance(val, dict) and val.get("_ok"):
                            _old_val = results.get(key)
                            if isinstance(_old_val, dict):
                                # Preserve derived sub-grade depths/levels (from Pass A/B typical footing
                                # detail crops) so a targeted re-zoom NEVER wipes excavation_depth / neck_h!
                                for _sk_p in (
                                    "excavation_depth", "neck_column_height", "solid_block_height",
                                    "top_of_footing_m", "bottom_of_footing_m", "top_of_pcc_m",
                                    "bottom_of_pcc_m", "pcc_thickness_m", "top_of_tie_beam_m",
                                    "bottom_of_tie_beam_m", "_subgrade_derivation_log",
                                ):
                                    if not val.get(_sk_p) and _old_val.get(_sk_p) is not None:
                                        val[_sk_p] = _old_val[_sk_p]
                                if _old_val.get("_from_boundary_wall_sheet") and _old_val.get("compound_length"):
                                    val["compound_length"] = _old_val["compound_length"]
                                    val["_from_boundary_wall_sheet"] = True
                                    if _old_val.get("has_existing_neighbor_walls"):
                                        val["has_existing_neighbor_walls"] = True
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
