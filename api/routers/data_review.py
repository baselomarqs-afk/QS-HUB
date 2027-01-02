import os
import json
import re
from typing import Dict, Any
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel

from api.auth import get_current_user
from utils.db import safe_query, safe_execute
from _pdf_utils import normalize_mark

router = APIRouter()

class ConfirmDataReq(BaseModel):
    project_id: int
    confirmed_data: Dict[str, Any]

def reconstruct_project_inputs(state_data: dict):
    confirmed = state_data.get("confirmed_auto_data") or {}
    ext_res = state_data.get("extraction_results") or {}
    
    # Reconstruct schedules if missing or empty
    schedules = confirmed.get("schedules") or {}
    for page_key, page in ext_res.items():
        if not isinstance(page, dict) or not page.get("_ok"):
            continue
        dtype = page.get("detected_type") or page.get("drawing_type")
        if not dtype:
            continue
            
        if dtype == "foundations":
            # Merge footings across ALL foundation sheets (e.g. Isolated Footings + Combined/Strip
            # Footing schedules) by mark so multi-sheet foundation sets never drop half the footings!
            new_footings = page.get("footings") or []
            existing = (schedules.get("foundation") or {}).get("footings") or []
            if new_footings or "foundation" not in schedules:
                f_map = {}
                extra_f = []
                for ef in existing:
                    emk = str(ef.get("mark") or ef.get("type") or "").strip().upper()
                    if emk:
                        f_map[emk] = dict(ef)
                    else:
                        extra_f.append(dict(ef))
                for nf in new_footings:
                    nmk = str(nf.get("mark") or nf.get("type") or "").strip().upper()
                    if not nmk:
                        extra_f.append(dict(nf))
                    elif nmk not in f_map:
                        f_map[nmk] = dict(nf)
                    else:
                        prev_f = f_map[nmk]
                        # Prefer higher non-zero count and preserve real dimensions
                        prev_cnt = int(prev_f.get("count") or 0)
                        new_cnt = int(nf.get("count") or 0)
                        merged_f = dict(prev_f)
                        for dk in ("length", "width", "depth", "length_m", "width_m", "depth_m", "long_mm", "short_mm", "depth_mm"):
                            if not merged_f.get(dk) and nf.get(dk):
                                merged_f[dk] = nf[dk]
                        if new_cnt > prev_cnt:
                            merged_f["count"] = new_cnt
                        f_map[nmk] = merged_f
                schedules["foundation"] = {"footings": list(f_map.values()) + extra_f}
        elif dtype in ("column_schedule", "upper_columns", "neck_columns", "ground_columns", "column_layout") or dtype.startswith("columns"):
            # Merge per-floor column pages cleanly by mark into ONE unified schedule
            # carrying explicit count_neck / count_gf / count_1f / count_2f / count_roof
            # so each structural floor keeps its own true count (and G+1 villas do NOT
            # duplicate columns onto a non-existent roof floor).
            new_cols = page.get("columns") or []
            if new_cols:
                _floor_field_map = {
                    "neck_columns": ("count_neck",),
                    "ground_columns": ("count_gf",),
                    "columns_1f": ("count_1f",),
                    "columns_2f": ("count_2f",),
                    "columns_roof": ("count_roof",),
                    "column_layout": ("count_gf", "count_1f"),
                }
                target_fields = _floor_field_map.get(dtype)
                merged_map = {}
                for ec in ((schedules.get("column_schedule") or {}).get("columns") or []):
                    emk = str(ec.get("mark") or "").strip().upper()
                    if emk:
                        merged_map[emk] = dict(ec)
                for nc in new_cols:
                    mk = str(nc.get("mark") or "").strip().upper()
                    if not mk:
                        continue
                    cur = merged_map.get(mk, {"mark": mk})
                    # Preserve/update cross-section dimensions
                    for dk in ("width_m", "length_m", "width", "length", "width_mm", "depth_mm"):
                        if nc.get(dk) and not cur.get(dk):
                            cur[dk] = nc[dk]
                    if target_fields:
                        cnt_val = int(nc.get("count") or 0)
                        for tf in target_fields:
                            # Dedicated per-floor sheets override combined column_layout counts
                            if dtype != "column_layout" or not cur.get(tf):
                                if cnt_val > 0:
                                    cur[tf] = cnt_val
                    else:
                        # Combined column_schedule / upper_columns table (normalize roof-count aliases too)
                        _roof_alias = (
                            nc.get("count_roof") or nc.get("roof_count")
                            or nc.get("top_roof_count") or nc.get("penthouse_count")
                        )
                        if _roof_alias is not None and int(_roof_alias or 0) > 0 and not cur.get("count_roof"):
                            cur["count_roof"] = int(_roof_alias or 0)
                        for fk_c in ("count_neck", "count_gf", "count_1f", "count_2f", "count_roof", "count"):
                            if nc.get(fk_c) is not None and int(nc.get(fk_c) or 0) > 0:
                                if not cur.get(fk_c):
                                    cur[fk_c] = int(nc.get(fk_c) or 0)
                    merged_map[mk] = cur
                if merged_map:
                    schedules["column_schedule"] = {"columns": list(merged_map.values())}
        elif dtype == "tie_beam":
            # Tie beam extraction → pick up tb dimensions into schedule
            tb_entry = schedules.get("tie_beam", {})
            if not tb_entry.get("tie_beams"):
                # Build a single tie-beam entry from the flat extraction values
                tb_w = page.get("tb_width")
                tb_d = page.get("tb_depth")
                tb_len = page.get("tb_total_length")
                if tb_w or tb_d:
                    tb_entry["tie_beams"] = [{
                        "type": "TB1",
                        "width_mm": round(float(tb_w or 0.30) * 1000),
                        "depth_mm": round(float(tb_d or 0.60) * 1000),
                        "length_m": float(tb_len or 0),
                        "count_segments": 1,
                    }]
                # Also store flat values for direct access by the bridge
                if tb_w: tb_entry["tb_width"] = float(tb_w)
                if tb_d: tb_entry["tb_depth"] = float(tb_d)
                if tb_len: tb_entry["tb_total_length"] = float(tb_len)
                schedules["tie_beam"] = tb_entry
        elif dtype in ["slab_1st", "slab_2nd", "roof_slab"]:
            new_beams = page.get("beams") or []
            existing_entry = schedules.get(dtype) or {}
            existing = existing_entry.get("beams") or []
            slab_area_val = float(page.get("slab_area") or page.get("total_floor_area") or existing_entry.get("slab_area") or 0.0)
            # Merge beams strictly by (floor, normalized_mark) across sheets, excluding tie beams (TB/GB/PB)
            from engine.project_boq_bridge import is_tie_beam_mark
            merged_b_map = {}
            extra_b = []
            for eb in existing:
                raw_mk = str(eb.get("mark") or eb.get("type") or "").strip()
                if is_tie_beam_mark(raw_mk):
                    continue
                bmk = normalize_mark(raw_mk) if raw_mk else ""
                if bmk:
                    merged_b_map[bmk] = dict(eb)
                else:
                    extra_b.append(dict(eb))
            for nb in new_beams:
                raw_mk = str(nb.get("mark") or nb.get("type") or "").strip()
                if is_tie_beam_mark(raw_mk):
                    continue
                bmk = normalize_mark(raw_mk) if raw_mk else ""
                if not bmk:
                    extra_b.append(dict(nb))
                elif bmk not in merged_b_map:
                    merged_b_map[bmk] = dict(nb)
                else:
                    cur_b = dict(merged_b_map[bmk])
                    _prev_bl = float(cur_b.get("length") or cur_b.get("length_m") or 0)
                    _new_bl = float(nb.get("length") or nb.get("length_m") or 0)
                    _new_occ = int(nb.get("_vector_occurrences") or 0)
                    # Do not let a single-bay _vector_measured segment crush an existing multi-span total
                    if nb.get("_vector_measured") and _new_bl > 0 and (
                        _prev_bl <= 0 or _new_occ >= 2 or _new_bl >= _prev_bl * 0.65
                    ):
                        cur_b["length"] = nb.get("length") or nb.get("length_m")
                        cur_b["_vector_measured"] = True
                        if _new_occ:
                            cur_b["_vector_occurrences"] = _new_occ
                    for dk in ("width", "width_m", "width_mm", "depth", "depth_m", "depth_mm", "length", "length_m", "count"):
                        if not cur_b.get(dk) and nb.get(dk):
                            cur_b[dk] = nb[dk]
                    merged_b_map[bmk] = cur_b
            final_beams = list(merged_b_map.values()) + extra_b
            thk_mm = ((page.get("slab_thickness") or 0.25) * 1000) if page.get("slab_thickness") else existing_entry.get("slab_thickness_mm", 250.0)
            schedules[dtype] = {
                "beams": final_beams,
                "slab_thickness_mm": thk_mm,
            }
            if slab_area_val > 0:
                schedules[dtype]["slab_area"] = round(slab_area_val, 2)
            # Fix #8: Ingest roof-level columns shown on roof_slab framing plans (roof_columns OR columns) into column_schedule.count_roof
            _roof_cols_raw = (page.get("roof_columns") or []) + (page.get("columns") or [])
            if dtype == "roof_slab" and _roof_cols_raw:
                merged_map = {}
                for ec in ((schedules.get("column_schedule") or {}).get("columns") or []):
                    emk = str(ec.get("mark") or "").strip().upper()
                    if emk:
                        merged_map[emk] = dict(ec)
                for rc in _roof_cols_raw:
                    mk = str(rc.get("mark") or "").strip().upper()
                    cnt_r = int(rc.get("count") or rc.get("count_roof") or 0)
                    if not mk or cnt_r <= 0:
                        continue
                    cur = merged_map.get(mk, {"mark": mk})
                    for dk in ("width_m", "length_m", "width", "length", "width_mm", "depth_mm"):
                        if rc.get(dk) and not cur.get(dk):
                            cur[dk] = rc[dk]
                    if not cur.get("count_roof"):
                        cur["count_roof"] = cnt_r
                    merged_map[mk] = cur
                if merged_map:
                    schedules["column_schedule"] = {"columns": list(merged_map.values())}
        elif dtype == "beam_slab_schedule":
            from engine.project_boq_bridge import is_tie_beam_mark
            new_beams = [b for b in (page.get("beams") or []) if not is_tie_beam_mark(str(b.get("mark") or b.get("type") or ""))]
            existing_bs = [b for b in ((schedules.get("beam_slab_schedule") or {}).get("beams") or []) if not is_tie_beam_mark(str(b.get("mark") or b.get("type") or ""))]
            merged_bs = list(existing_bs)
            seen_marks = {normalize_mark(str(b.get("mark") or "").strip()) for b in merged_bs if b.get("mark")}
            for b in new_beams:
                mk = normalize_mark(str(b.get("mark") or "").strip())
                if not mk or mk not in seen_marks:
                    merged_bs.append(b)
                    if mk:
                        seen_marks.add(mk)
            slab_thk_mm = ((page.get("slab_thickness") or 0.25) * 1000)
            schedules["beam_slab_schedule"] = {"beams": merged_bs, "slab_thickness_mm": slab_thk_mm}
            # Backfill OR enrich cross-section dimensions on roof_slab / slab_1st / slab_2nd by normalized mark!
            if merged_bs:
                bs_by_mark = {
                    normalize_mark(str(b.get("mark") or "").strip()): b
                    for b in merged_bs
                    if b.get("mark")
                }
                for _sl_key in ("slab_1st", "slab_2nd", "roof_slab"):
                    _existing_sl_beams = (schedules.get(_sl_key) or {}).get("beams") or []
                    if _existing_sl_beams:
                        _seen_sl_mks = set()
                        for _sb in _existing_sl_beams:
                            _smk = normalize_mark(str(_sb.get("mark") or "").strip())
                            if _smk:
                                _seen_sl_mks.add(_smk)
                            if _smk in bs_by_mark:
                                _src_b = bs_by_mark[_smk]
                                for _dk in ("width", "width_m", "width_mm", "depth", "depth_m", "depth_mm"):
                                    if not _sb.get(_dk) and _src_b.get(_dk):
                                        _sb[_dk] = _src_b[_dk]
                        # Also merge missing beam marks (e.g. inverted beams `B3 INV`, `CB INV`) extracted
                        # with explicit lengths from a companion beam_slab_schedule on the EXACT SAME page!
                        _m_pg_bs = re.search(r"_p(\d+)_", str(page_key))
                        if _m_pg_bs and any(
                            f"_p{_m_pg_bs.group(1)}_{_sl_key}" in str(_ek)
                            for _ek in ext_res.keys()
                        ):
                            for _nb_s in new_beams:
                                _nmk = normalize_mark(str(_nb_s.get("mark") or "").strip())
                                _nlen = float(_nb_s.get("length") or _nb_s.get("length_m") or 0)
                                if _nmk and _nmk not in _seen_sl_mks and _nlen > 0:
                                    _existing_sl_beams.append(dict(_nb_s))
                                    _seen_sl_mks.add(_nmk)
                roof_bs = [
                    b for b in merged_bs
                    if str(b.get("level") or "").lower() in ("roof", "top_roof")
                    or str(b.get("mark") or "").upper().startswith(("RB", "RFB"))
                ]
                second_bs = [
                    b for b in merged_bs
                    if str(b.get("level") or "").lower() in ("2nd", "second", "2f")
                    or str(b.get("mark") or "").upper().startswith(("SB", "B2F"))
                ]
                floor_bs = [b for b in merged_bs if b not in roof_bs and b not in second_bs]
                if roof_bs and not ((schedules.get("roof_slab") or {}).get("beams")):
                    schedules.setdefault("roof_slab", {})["beams"] = roof_bs
                if floor_bs and not ((schedules.get("slab_1st") or {}).get("beams")):
                    schedules.setdefault("slab_1st", {})["beams"] = floor_bs
                if second_bs and not ((schedules.get("slab_2nd") or {}).get("beams")):
                    schedules.setdefault("slab_2nd", {})["beams"] = second_bs
        elif dtype == "staircase":
            sv = float(page.get("staircase_volume_per_level") or page.get("staircase_volume_m3") or 0.0)
            if 1.0 <= sv <= 35.0:
                confirmed["staircase_volume_per_level"] = round(sv, 2)
                schedules["staircase"] = {
                    "volume_per_level_m3": round(sv, 2),
                    "flights": page.get("flights"),
                    "width_m": page.get("width_m"),
                    "waist_thickness_m": page.get("waist_thickness_m"),
                }
                
    confirmed["schedules"] = schedules

    # Reconstruct openings if missing or empty
    sources_existing = confirmed.get("sources") or {}
    openings = confirmed.get("openings") or {}
    prev_totals = dict(openings.get("totals") or {})
    openings["totals"] = {"door_count": 0, "window_area": 0.0}
    
    # First pass: MERGE arrays across ALL schedule pages (many villas split windows/doors
    # across 2-3 schedule sheets — never drop pages 2 & 3!).
    sched_doors_map: dict[str, dict] = {}
    sched_windows_map: dict[str, dict] = {}
    extra_doors: list[dict] = []
    extra_windows: list[dict] = []
    for page_key, page in ext_res.items():
        if not isinstance(page, dict) or not page.get("_ok"):
            continue
        dtype = page.get("detected_type") or page.get("drawing_type")
        if dtype in ["schedules", "door_schedule", "window_schedule", "arch_doors", "arch_windows"]:
            for d in (page.get("doors") or []):
                mk = normalize_mark(str(d.get("mark") or d.get("type") or "").strip())
                if not mk:
                    extra_doors.append(d)
                elif mk not in sched_doors_map or int(d.get("count") or 0) > int(sched_doors_map[mk].get("count") or 0):
                    sched_doors_map[mk] = dict(d)
            for w in (page.get("windows") or []):
                mk = normalize_mark(str(w.get("mark") or w.get("type") or "").strip())
                if not mk:
                    extra_windows.append(w)
                else:
                    prev_w = sched_windows_map.get(mk)
                    if not prev_w:
                        sched_windows_map[mk] = dict(w)
                    else:
                        # Prefer the record that carries dimensions & higher count
                        prev_c = int(prev_w.get("count_in_plans") or prev_w.get("count") or 0)
                        new_c = int(w.get("count_in_plans") or w.get("count") or 0)
                        merged_w = dict(prev_w)
                        for k_dim in ("width_m", "height_m", "width_mm", "height_mm", "width", "height"):
                            if not merged_w.get(k_dim) and w.get(k_dim):
                                merged_w[k_dim] = w[k_dim]
                        if new_c > prev_c:
                            merged_w["count"] = new_c
                        sched_windows_map[mk] = merged_w

    if sched_doors_map or extra_doors:
        openings["doors"] = list(sched_doors_map.values()) + extra_doors
    if sched_windows_map or extra_windows:
        openings["windows"] = list(sched_windows_map.values()) + extra_windows

    # Canonical normalizer for opening dimensions (metres) & counts so UI table rows and BOQ totals NEVER disagree!
    def _norm_open_m(v) -> float:
        try:
            f = float(v or 0.0)
        except (TypeError, ValueError):
            return 0.0
        if f > 25.0:
            return round(f / 1000.0, 4)
        return round(f, 4)

    def _extract_dim_m(item: dict, m_keys: tuple, mm_keys: tuple) -> float:
        for k in m_keys:
            if item.get(k) not in (None, ""):
                val = _norm_open_m(item.get(k))
                if val > 0:
                    return val
        for k in mm_keys:
            if item.get(k) not in (None, ""):
                try:
                    raw = float(item.get(k) or 0)
                    if raw > 0:
                        return round(raw / 1000.0, 4) if raw > 25.0 else round(raw, 4)
                except (TypeError, ValueError):
                    pass
        return 0.0

    def _normalize_opening_row(item: dict, is_window: bool) -> dict:
        r = dict(item)
        _raw_cnt = int(r.get("count") or r.get("qty") or r.get("quantity") or 0)
        _plan_cnt = int(r.get("count_in_plans") or 0)
        # Never let a partial PDF text count (`floor_plans_fitz`) shrink an explicit printed
        # schedule quantity (>= 2); use `count_in_plans` when the schedule is type-only (<= 1).
        qty = _raw_cnt if _raw_cnt >= 2 else (_plan_cnt or _raw_cnt or 1)
        w_m = _extract_dim_m(r, ("width_m", "width"), ("width_mm",))
        h_m = _extract_dim_m(r, ("height_m", "height"), ("height_mm",))
        mk_u = str(r.get("mark") or r.get("type") or "").strip().upper()
        if is_window:
            # Guard against F.F.L. level tags (e.g. 7.77m) leaking onto repeated window marks (qty >= 3),
            # while preserving genuine double-height staircase/foyer feature glass (qty <= 2)!
            is_curtain_panel = mk_u.startswith(("CW", "P", "ST", "CURTAIN", "STAIR")) and qty <= 2
            is_double_height_feature = (qty <= 2) and (4.2 < h_m <= 6.8)
            is_tall_single_glazing = (qty == 1) and (w_m <= 3.0) and (6.8 < h_m <= 9.8)
            if h_m > 4.2:
                if is_double_height_feature:
                    pass  # Keep real double-height atrium/stair glass height (qty <= 2)
                elif is_tall_single_glazing:
                    # Single/paired full-height staircase feature window whose vision height included parapet/slab
                    h_m = 6.2
                    r["size_source"] = "clamped_elevation_tag"
                    r["_clamped"] = True
                else:
                    h_m = min(h_m, 6.0) if is_curtain_panel else 2.8
                    r["size_source"] = "clamped_elevation_tag"
                    r["_clamped"] = True
        else:
            # Fix #6: Physical guard against bogus door heights (e.g. Train 10 1.92 x 7.97 m door!)
            if h_m > 4.2:
                h_m = 2.4
                r["size_source"] = "clamped_elevation_tag"
                r["_clamped"] = True
            if w_m > 5.0:
                w_m = 2.0
                r["_clamped"] = True
        r["count"] = qty
        r["width_m"] = round(w_m, 2)
        r["height_m"] = round(h_m, 2)
        if "height_mm" in r and h_m > 0:
            r["height_mm"] = int(round(h_m * 1000))
        if "width_mm" in r and w_m > 0:
            r["width_mm"] = int(round(w_m * 1000))
        return r

    # Calculate totals from the authoritative normalized schedule arrays (UI table == totals == BOQ!)
    if openings.get("doors"):
        norm_doors = [_normalize_opening_row(d, is_window=False) for d in openings["doors"]]
        openings["doors"] = norm_doors
        openings["totals"]["door_count"] = sum(int(d["count"]) for d in norm_doors)

    ai_sched_window_area = 0.0
    if openings.get("windows"):
        norm_wins = [_normalize_opening_row(w, is_window=True) for w in openings["windows"]]
        openings["windows"] = norm_wins
        for w in norm_wins:
            ai_sched_window_area += int(w["count"]) * float(w["width_m"]) * float(w["height_m"])
        openings["totals"]["window_area"] = round(ai_sched_window_area, 2)
        openings["totals"]["window_count"] = sum(int(w["count"]) for w in norm_wins)

    # Second pass: Fallback to floor plan estimates if authoritative arrays are missing
    for page_key, page in ext_res.items():
        if not isinstance(page, dict) or not page.get("_ok"):
            continue
        dtype = page.get("detected_type") or page.get("drawing_type")
        if dtype in ["ground_floor_plan", "first_floor_plan", "second_floor_plan", "roof_floor_plan"]:
            if not openings.get("doors"):
                doors = page.get("total_doors_count")
                if doors is not None:
                    try: openings["totals"]["door_count"] += int(doors)
                    except: pass
            
            if not openings.get("windows"):
                windows = page.get("total_windows_area")
                if windows is not None:
                    try: openings["totals"]["window_area"] += float(windows)
                    except: pass
                
    # ── Deterministic vector take-off OVERRIDE (merged with AI schedule sizes) ─
    vec = state_data.get("_vector_openings")
    if vec and vec.get("_ok"):
        ai_win_sizes = {}
        for aw in (openings.get("windows") or []):
            mk = normalize_mark(str(aw.get("mark") or aw.get("type") or "").strip())
            w_m = float(aw.get("width_m") or 0)
            h_m = float(aw.get("height_m") or 0)
            if mk and 0.2 <= w_m <= 12.0 and 0.2 <= h_m <= 12.0:
                ai_win_sizes[mk] = (round(w_m, 2), round(h_m, 2))
        ai_door_sizes = {}
        for ad in (openings.get("doors") or []):
            mk = normalize_mark(str(ad.get("mark") or ad.get("type") or "").strip())
            w_m = float(ad.get("width_m") or 0)
            h_m = float(ad.get("height_m") or 0)
            if mk and 0.2 <= w_m <= 5.0 and 0.2 <= h_m <= 4.2:
                ai_door_sizes[mk] = (round(w_m, 2), round(h_m, 2))

        merged_windows = []
        for rec in (vec.get("windows") or []):
            r = dict(rec)
            rmk = normalize_mark(str(r.get("mark") or "").strip())
            if rmk in ai_win_sizes:
                # Prefer explicit printed schedule WxH over missing or rough elevation-vision sizes
                if (not r.get("width_m") or not r.get("height_m")) or r.get("size_source") in (None, "missing", "vision"):
                    r["width_m"], r["height_m"] = ai_win_sizes[rmk]
                    r["size_source"] = "ai_schedule"
            merged_windows.append(_normalize_opening_row(r, is_window=True))

        merged_doors = []
        for rec in (vec.get("doors") or []):
            r = dict(rec)
            rmk = normalize_mark(str(r.get("mark") or "").strip())
            if (not r.get("width_m") or not r.get("height_m")) and rmk in ai_door_sizes:
                r["width_m"], r["height_m"] = ai_door_sizes[rmk]
                r["size_source"] = "ai_schedule"
            merged_doors.append(_normalize_opening_row(r, is_window=False))

        # Preserve any AI-schedule Aluminum Sliding Glass Doors (bare SD, SD1, SGD, SLD) that vector
        # regex counting missed (since numbered plan regexes skip unnumbered marks like bare "SD")!
        _vec_door_marks = {normalize_mark(str(r.get("mark") or "").strip()) for r in merged_doors}
        _vec_win_marks = {normalize_mark(str(r.get("mark") or "").strip()) for r in merged_windows}
        for _ad_sg in (openings.get("doors") or []):
            _ad_mk = str(_ad_sg.get("mark") or _ad_sg.get("type") or "").strip().upper()
            _ad_nm = normalize_mark(_ad_mk)
            if re.match(r"^(?:SD|SGD|SLD)(?:\s*[-]?\s*\d+)?$", _ad_mk):
                if _ad_nm not in _vec_door_marks and _ad_nm not in _vec_win_marks:
                    _sg_copy = _normalize_opening_row(dict(_ad_sg), is_window=True)
                    if float(_sg_copy.get("width_m") or 0) >= 1.50 or float(_sg_copy.get("height_m") or 0) >= 2.50:
                        merged_windows.append(_sg_copy)
                        _vec_win_marks.add(_ad_nm)

        v_area = round(sum(float(r["width_m"]) * float(r["height_m"]) * int(r["count"]) for r in merged_windows), 2)
        v_win_cnt = sum(int(r["count"]) for r in merged_windows)
        ai_win_cnt = sum(int(w.get("count") or 0) for w in (openings.get("windows") or []))
        v_doors = sum(int(r["count"]) for r in merged_doors)

        # Protect rich AI schedule totals from BOTH sparse vector under-counts (scanned PDFs)
        # AND vector double-counting across duplicated/legend sheets, while NEVER rejecting
        # real floor-plan counts that found substantially more windows than a partial schedule!
        _vec_win_doubled = (
            v_area > ai_sched_window_area * 1.65
            and not (v_win_cnt > ai_win_cnt * 1.25 and v_area <= ai_sched_window_area * 2.10)
        )
        keep_ai_windows = (
            ai_sched_window_area > 0
            and len(sched_windows_map) >= 2
            and (v_area <= 0 or v_area < ai_sched_window_area * 0.45 or _vec_win_doubled)
        )
        if not keep_ai_windows:
            if merged_windows:
                openings["windows"] = merged_windows
            if v_area > 0:
                openings["totals"]["window_area"] = v_area
                openings["totals"]["window_count"] = sum(int(r["count"]) for r in merged_windows)

        ai_door_total = openings["totals"].get("door_count", 0)
        # Fix #6 + P0 Retest 6:
        # 1. If AI schedule defaulted every door mark to count=1 (no Qty column in table!)
        #    while vector plan counting found real counts >= ai_door_total, ALWAYS prefer real vector counts!
        # 2. Only treat vector counts as double-counted when AI schedule ALREADY has a realistic
        #    villa door total (>= 12) AND vector is > 1.85x higher (never discard 25 real plan doors
        #    in favor of an under-read 10-door schedule!).
        _ai_doors_all_ones = bool(openings.get("doors")) and all(int(d.get("count") or 0) <= 1 for d in openings["doors"])
        _vec_looks_doubled = ai_door_total >= 12 and v_doors > ai_door_total * 1.85
        keep_ai_doors = (
            not _ai_doors_all_ones
            and ai_door_total > 0
            and len(sched_doors_map) >= 2
            and (v_doors <= 0 or v_doors < ai_door_total * 0.45 or _vec_looks_doubled)
        )
        if not keep_ai_doors:
            if merged_doors:
                openings["doors"] = merged_doors
            if v_doors > 0:
                openings["totals"]["door_count"] = v_doors

        openings["_source"] = "ai_schedule_merged" if keep_ai_windows else "vector_text"

    # Re-sync totals strictly to the final table rows (so UI box and table can NEVER disagree),
    # EXCEPT when a type-only / unverified schedule (no vector plan count_source) has fewer rows
    # than the enclosed-room door count extracted directly from floor plans (scanned/outlined PDFs)!
    _plan_non_corr_doors = 0
    _seen_door_flrs = set()
    _non_door_room_kw = (
        "corridor", "hall", "lobby", "foyer", "passage", "living",
        "dining", "stair", "balcony", "terrace", "dress", "wash", "open", "void",
    )
    _enclosed_door_kw = (
        "bed", "bath", "toilet", "toil", "w.c", "wc", "maid", "laund",
        "iron", "store", "kitch", "majlis", "guest", "powder", "study",
        "office", "prayer", "pantry",
    )
    for _pk_d, _pg_d in ext_res.items():
        if not isinstance(_pg_d, dict) or not _pg_d.get("_ok"):
            continue
        _dt_d = _pg_d.get("detected_type") or _pg_d.get("drawing_type")
        if _dt_d in ("ground_floor_plan", "first_floor_plan", "second_floor_plan") and _dt_d not in _seen_door_flrs and _pg_d.get("rooms"):
            _seen_door_flrs.add(_dt_d)
            for _rm_d in (_pg_d.get("rooms") or []):
                if not isinstance(_rm_d, dict):
                    continue
                _rnm = str(_rm_d.get("name") or "").lower()
                if any(_xk in _rnm for _xk in _non_door_room_kw):
                    continue
                _dc_raw = _rm_d.get("doors_count")
                if _dc_raw is not None:
                    _plan_non_corr_doors += int(_dc_raw or 0)
                elif any(_ek in _rnm for _ek in _enclosed_door_kw):
                    _plan_non_corr_doors += 1
    # UAE BOQ Package Classification: Aluminum Sliding Glass Doors (SD#, SGD#, SLD#) belong to
    # Aluminum & Glazing (`windows`), NOT Wooden Doors (`doors`), and must be deducted from external blockwork.
    if openings.get("doors"):
        _wood_doors = []
        _sliding_glass = []
        _existing_win_marks = {
            normalize_mark(str(w.get("mark") or w.get("type") or "").strip())
            for w in (openings.get("windows") or [])
        }
        for _dr in openings["doors"]:
            _dmk = str(_dr.get("mark") or _dr.get("type") or "").strip().upper()
            _dw = float(_dr.get("width_m") or 0.0)
            _dh = float(_dr.get("height_m") or 0.0)
            if re.match(r"^(?:SD|SGD|SLD)(?:\s*[-]?\s*\d+)?$", _dmk) and (_dw >= 1.50 or _dh >= 2.50):
                _sliding_glass.append(_dr)
            else:
                _wood_doors.append(_dr)
        if _sliding_glass:
            openings["doors"] = _wood_doors
            _wins_list = list(openings.get("windows") or [])
            for _sg in _sliding_glass:
                _sg_mk = normalize_mark(str(_sg.get("mark") or _sg.get("type") or "").strip())
                if _sg_mk not in _existing_win_marks:
                    _wins_list.append(_sg)
                    _existing_win_marks.add(_sg_mk)
            openings["windows"] = _wins_list

    if openings.get("doors"):
        _sched_d_sum = sum(int(d.get("count") or 0) for d in openings["doors"])
        _all_vec_door_src = all(bool(d.get("count_source")) for d in openings["doors"])
        _all_ones_d = all(int(d.get("count") or 0) <= 1 for d in openings["doors"])
        if not _all_vec_door_src and (_all_ones_d or _sched_d_sum < 12) and _plan_non_corr_doors > _sched_d_sum:
            openings["totals"]["door_count"] = _plan_non_corr_doors
        else:
            openings["totals"]["door_count"] = _sched_d_sum
    if openings.get("windows"):
        openings["totals"]["window_area"] = round(
            sum(float(w.get("width_m") or 0) * float(w.get("height_m") or 0) * int(w.get("count") or 0) for w in openings["windows"]),
            2,
        )
        openings["totals"]["window_count"] = sum(int(w.get("count") or 0) for w in openings["windows"])
    _zero_win_marks = [
        str(w.get("mark") or "W?") for w in (openings.get("windows") or [])
        if float(w.get("width_m") or 0) <= 0 or float(w.get("height_m") or 0) <= 0
    ]
    openings["_zero_size_marks"] = _zero_win_marks
    openings["_needs_size_review"] = bool(_zero_win_marks) or any(
        bool(r.get("_clamped")) for r in (openings.get("windows") or []) + (openings.get("doors") or [])
    )

    # Preserve explicit user overrides in openings.totals so confirm/reload never wipes them
    door_user_edited = (
        bool(prev_totals.get("user_edited_door_count"))
        or openings.get("user_override_door_count") is not None
        or (sources_existing.get("door_count") == "User Verified" and prev_totals.get("door_count") is not None)
    )
    if door_user_edited and prev_totals.get("door_count") is not None:
        door_val = int(float(prev_totals.get("door_count") or 0))
        openings["totals"]["door_count"] = door_val
        openings["totals"]["door_count_is_estimated"] = False
        if bool(prev_totals.get("user_edited_door_count")) or openings.get("user_override_door_count") is not None:
            openings["totals"]["user_edited_door_count"] = True
            openings["user_override_door_count"] = door_val
            confirmed["total_doors_count"] = door_val

    win_user_edited = (
        bool(prev_totals.get("user_edited_window_area"))
        or openings.get("user_override_window_area") is not None
        or (sources_existing.get("window_area") == "User Verified" and prev_totals.get("window_area") is not None)
    )
    if win_user_edited and prev_totals.get("window_area") is not None:
        win_val = float(prev_totals.get("window_area") or 0.0)
        openings["totals"]["window_area"] = win_val
        openings["totals"]["window_area_is_estimated"] = False
        if bool(prev_totals.get("user_edited_window_area")) or openings.get("user_override_window_area") is not None:
            openings["totals"]["user_edited_window_area"] = True
            openings["user_override_window_area"] = win_val
            confirmed["total_windows_area"] = win_val

    confirmed["openings"] = openings

    # Reconstruct floors and walls
    floors = confirmed.get("floors") or {}
    walls = confirmed.get("walls") or {}
    
    floor_map = {
        "ground_floor_plan": "gf",
        "first_floor_plan": "1f",
        "second_floor_plan": "2f",
        "roof_floor_plan": "roof"
    }
    
    _WET_ROOM_KW = (
        "bath", "m.bath", "toilet", "powder", "kitchen", "pantry",
        "laundry", "wash", "ensuite", "en-suite", "shower", "ablution",
        "dirty kitchen", "utility", "حمام", "دورة", "مطبخ", "مغسلة", "تواليت",
    )
    _WET_ABBR_RE = re.compile(r"\b(?:w\.?c\.?|p\.?r\.?|toil\.?|kitch\.?|laund\.?|m\.?\s*bath|util\.?)\b", re.IGNORECASE)
    _BALCONY_KW = ("balcony", "terrace", "open terrace", "veranda", "verandah", "loggia", "open deck", "بلكونة", "تراس", "شرفة")
    _BALCONY_ABBR_RE = re.compile(r"\b(?:balc\.?|terr\.?)\b", re.IGNORECASE)
    _OUTDOOR_ROOM_KW = (
        "swimming pool", "pool", "outside sitting", "outdoor sitting", "car parking",
        "parking", "car shade", "carport", "driveway", "garden", "landscape", "lawn",
        "setback", "courtyard", "open yard", "ramp", "مسبح", "موقف", "حديقة",
    )

    # Identify main-villa floor plan areas per floor type so tiny accessory-building plans
    # (e.g. a 14 m² Guard Room misclassified as ground_floor_plan) never overwrite or pollute
    # the Main Villa floor/wall totals when a real >= 80 m² main floor plan exists.
    _main_floor_max_by_dt: dict[str, float] = {}
    for _pk_m, _pg_m in ext_res.items():
        if not isinstance(_pg_m, dict) or not _pg_m.get("_ok"):
            continue
        _dt_m = _pg_m.get("drawing_type") or _pg_m.get("detected_type")
        if _dt_m in floor_map:
            _a_m = float(_pg_m.get("total_floor_area") or _pg_m.get("floor_area") or 0.0)
            if _a_m > _main_floor_max_by_dt.get(_dt_m, 0.0):
                _main_floor_max_by_dt[_dt_m] = _a_m

    for page_key, page in ext_res.items():
        if not isinstance(page, dict) or not page.get("_ok"):
            continue
        dtype = page.get("detected_type") or page.get("drawing_type")
        if dtype in floor_map:
            fk = floor_map[dtype]
            _raw_chk_a = float(page.get("total_floor_area") or page.get("floor_area") or 0.0)
            if dtype in ("ground_floor_plan", "first_floor_plan") and _main_floor_max_by_dt.get(dtype, 0.0) >= 80.0 and 0 < _raw_chk_a < 55.0:
                continue
            # Deterministically compute wet rooms, balconies, and outdoor exclusions from extracted rooms list
            # so small bathrooms/laundries/pantries/balconies are never dropped and outdoor pools/terraces
            # never inflate enclosed indoor floor area!
            rm_wet_area = 0.0
            rm_wet_perim = 0.0
            rm_non_skirt_perim = 0.0
            rm_balc_area = 0.0
            rm_outdoor_area = 0.0
            rm_indoor_area = 0.0
            _NON_SKIRT_RE = re.compile(r"\b(?:porch|spiral\s*stair|ramp|veranda|verandah|open\s+to\s+below|void)\b", re.IGNORECASE)
            for rm in (page.get("rooms") or []):
                if not isinstance(rm, dict):
                    continue
                rname = str(rm.get("name") or "").lower()
                rl = float(rm.get("length_m") or 0.0)
                rw = float(rm.get("width_m") or 0.0)
                ra = float(rm.get("area_m2") or 0.0) or (rl * rw if (rl > 0 and rw > 0) else 0.0)
                if ra <= 0:
                    continue
                if any(k in rname for k in _OUTDOOR_ROOM_KW):
                    rm_outdoor_area += ra
                    continue
                if any(k in rname for k in _BALCONY_KW) or _BALCONY_ABBR_RE.search(rname):
                    rm_balc_area += ra
                elif any(k in rname for k in _WET_ROOM_KW) or _WET_ABBR_RE.search(rname):
                    rm_wet_area += ra
                    rm_indoor_area += ra
                    if rl > 0 and rw > 0:
                        rm_wet_perim += 2.0 * (rl + rw)
                    else:
                        rm_wet_perim += 4.0 * (ra ** 0.5)
                else:
                    rm_indoor_area += ra
                    if _NON_SKIRT_RE.search(rname) and rl > 0 and rw > 0:
                        rm_non_skirt_perim += 2.0 * (rl + rw)

            page_wet_area = max(float(page.get("wet_area") or 0.0), round(rm_wet_area, 2))
            page_wet_perim = max(float(page.get("wet_perimeter") or 0.0), round(rm_wet_perim, 2))
            _raw_dp = float(page.get("dry_perimeter") or 0.0)
            page_dry_perim = round(max(_raw_dp - rm_non_skirt_perim, 0.0), 2) if _raw_dp > 0.0 else 0.0
            # Prefer deterministic sum of itemized balcony/terrace rooms when the room list is populated
            # so a noisy scalar balcony_area hallucination (e.g. an indoor double-height void) cannot inflate Wet WP.
            _has_rich_rooms = len(page.get("rooms") or []) >= 4
            page_balc_area = (
                round(rm_balc_area, 2)
                if (rm_balc_area > 0.0 or _has_rich_rooms)
                else float(page.get("balcony_area") or page.get("balcony_terrace_area_m2") or 0.0)
            )
            raw_page_area = float(page.get("total_floor_area") or page.get("floor_area") or 0.0)
            # If AI's total_floor_area clearly summed outdoor/terrace rooms (e.g. pool + outside sitting
            # or a large 1F open terrace) without an explicit printed floor area, deduct those exterior areas!
            _non_indoor = rm_outdoor_area + (rm_balc_area if rm_balc_area >= 20.0 else 0.0)
            if (
                raw_page_area > 0
                and _non_indoor >= 15.0
                and rm_indoor_area >= 40.0
                and not page.get("printed_floor_area_m2")
                and raw_page_area > (rm_indoor_area * 1.15)
            ):
                raw_page_area = round(max(rm_indoor_area, raw_page_area - _non_indoor), 2)

            if fk not in floors or not floors[fk].get("area"):
                floors[fk] = {
                    "area": raw_page_area,
                    "ext_perimeter": page.get("ext_perimeter") or 0.0,
                    "wet_area": page_wet_area,
                    "wet_perimeter": page_wet_perim,
                    "dry_perimeter": page_dry_perim,
                    "balcony_area": page_balc_area,
                    "height": page.get("floor_height") or page.get("floor_height_m") or 4.0,
                    "rooms_area_sum": round(rm_indoor_area, 2),
                }
            else:
                if rm_indoor_area > float(floors[fk].get("rooms_area_sum") or 0.0):
                    floors[fk]["rooms_area_sum"] = round(rm_indoor_area, 2)
                # Never overwrite a real wet_area / wet_perimeter / balcony_area with a smaller/zero value!
                if page_wet_area > float(floors[fk].get("wet_area") or 0.0):
                    floors[fk]["wet_area"] = page_wet_area
                if page_wet_perim > float(floors[fk].get("wet_perimeter") or 0.0):
                    floors[fk]["wet_perimeter"] = page_wet_perim
                if page_balc_area > float(floors[fk].get("balcony_area") or 0.0):
                    floors[fk]["balcony_area"] = page_balc_area
            p_tot = float(page.get("int_walls_total_m") or page.get("int_walls_length") or 0.0)
            p_10 = float(page.get("int_walls_10cm_m") or 0.0)
            p_20 = float(page.get("int_walls_20cm_m") or 0.0)
            if fk not in walls or not walls[fk].get("internal_total_m"):
                walls[fk] = {
                    "internal_total_m": max(p_tot, round(p_10 + p_20, 2)),
                    "internal_10cm_m": p_10,
                    "internal_20cm_m": p_20,
                }
            else:
                # Lossless per-floor merge: ALWAYS take the maximum extracted 10cm/20cm length across
                # multiple pages of the same floor (never keep a smaller/stale value!).
                if p_10 > float(walls[fk].get("internal_10cm_m") or 0.0):
                    walls[fk]["internal_10cm_m"] = p_10
                if p_20 > float(walls[fk].get("internal_20cm_m") or 0.0):
                    walls[fk]["internal_20cm_m"] = p_20
                if p_tot > float(walls[fk].get("internal_total_m") or 0.0):
                    walls[fk]["internal_total_m"] = p_tot
            # Lossless residual rule: if internal_total_m > internal_20cm_m + internal_10cm_m,
            # the excess thin-partition length belongs to internal_10cm_m!
            _wt_now = float(walls[fk].get("internal_total_m") or 0.0)
            _w20_now = float(walls[fk].get("internal_20cm_m") or 0.0)
            _w10_now = float(walls[fk].get("internal_10cm_m") or 0.0)
            if _w20_now > 0 and _wt_now > (_w20_now + _w10_now + 0.5):
                walls[fk]["internal_10cm_m"] = round(_wt_now - _w20_now, 2)
                
    # ── Official Printed UAE Municipality Area Table Override (0 AI hallucination!) ──
    # When the architectural PDF prints official DM/Municipality Area Calculation values
    # (Plot Area, GF Area, 1F Area, 2F/Penthouse Area, Interlock Area, Green Area),
    # prefer those exact printed values over noisy AI floor-area estimates (never overriding User Verified!).
    _area_tbl = state_data.get("_area_table") or {}
    if isinstance(_area_tbl, dict) and _area_tbl:
        _at_src_map = confirmed.setdefault("sources", {})
        _at_sources = _area_tbl.get("sources") or {}
        if _area_tbl.get("plot_area") and _at_src_map.get("plot_area") != "User Verified":
            confirmed["plot_area"] = float(_area_tbl["plot_area"])
            _at_src_map["plot_area"] = f"Printed Area Table ({_at_sources.get('plot_area', 'PDF')})"
        if _area_tbl.get("gf_area") and _at_src_map.get("gf_area") != "User Verified":
            _at_gf = float(_area_tbl["gf_area"])
            confirmed["gf_area"] = _at_gf
            floors.setdefault("gf", {})["area"] = _at_gf
            _at_src_map["gf_area"] = f"Printed Area Table ({_at_sources.get('gf_area', 'PDF')})"
        if _area_tbl.get("f1_area") and _at_src_map.get("1f_area") != "User Verified":
            _at_f1 = float(_area_tbl["f1_area"])
            if "1f" in floors:
                floors["1f"]["area"] = _at_f1
                _at_src_map["1f_area"] = f"Printed Area Table ({_at_sources.get('f1_area', 'PDF')})"
        if _area_tbl.get("f2_area") and _at_src_map.get("2f_area") != "User Verified":
            _at_f2 = float(_area_tbl["f2_area"])
            if "2f" in floors:
                floors["2f"]["area"] = _at_f2
                _at_src_map["2f_area"] = f"Printed Area Table ({_at_sources.get('f2_area', 'PDF')})"
                if _area_tbl.get("f2_is_stair_room"):
                    floors["2f"]["is_stair_room"] = True
        if _area_tbl.get("interlock_area_m2") and _at_src_map.get("interlock_area_m2") != "User Verified":
            # Check Physical Site Conservation against plot_area (either from area_table or setting_out)
            _pa_pre = float(confirmed.get("plot_area") or 0.0)
            if _pa_pre < 120.0:
                for _pg_pa in ext_res.values():
                    if isinstance(_pg_pa, dict) and (_pg_pa.get("drawing_type") or _pg_pa.get("detected_type")) == "setting_out":
                        _pa_c = float(_pg_pa.get("plot_area") or 0.0)
                        if _pa_c >= 120.0:
                            _pa_pre = _pa_c
                            break
            _gf_pre = float(confirmed.get("gf_area") or (floors.get("gf") or {}).get("area") or 0.0)
            _il_at = float(_area_tbl["interlock_area_m2"])
            _ls_at = float(_area_tbl.get("landscape_pool_area_m2") or 0.0)
            _at_site_bad = bool(
                _pa_pre >= 120.0 and (
                    (_ls_at > 0 and (_il_at + _ls_at + _gf_pre) > (_pa_pre * 1.12))
                    or (_gf_pre >= 60.0 and _il_at > (_pa_pre - _gf_pre) * 1.05)
                )
            )
            if not _at_site_bad:
                confirmed["interlock_area_m2"] = _il_at
                _at_src_map["interlock_area_m2"] = f"Printed Area Table ({_at_sources.get('interlock_area_m2', 'PDF')})"
                if _ls_at > 0 and not confirmed.get("landscape_pool_area_m2"):
                    confirmed["landscape_pool_area_m2"] = _ls_at
        elif _area_tbl.get("landscape_pool_area_m2") and not confirmed.get("landscape_pool_area_m2"):
            confirmed["landscape_pool_area_m2"] = float(_area_tbl["landscape_pool_area_m2"])
        if _area_tbl.get("parapet_arch_hint") and not confirmed.get("parapet_type"):
            confirmed["parapet_type"] = str(_area_tbl["parapet_arch_hint"])

    confirmed["floors"] = floors
    confirmed["walls"] = walls

    # ── Roof stair-room correction (Fix #4) ───────────────────────────────────
    # NEVER auto-enable stair_room on 1F of a G+1/G+2 villa or on any floor whose
    # extracted rooms include bedrooms/bathrooms/living/kitchen OR area >= 45% of GF!
    import math as _math
    _sources = confirmed.get("sources") or {}
    floor_types = dict(state_data.get("floor_types") or {})
    user_choice = confirmed.get("top_floor_is_stair_room")
    top_finishes_floor = "2f" if "2f" in floors else ("1f" if "1f" in floors else None)
    gf_area_ref = float((floors.get("gf") or {}).get("area") or confirmed.get("gf_area") or 0.0)

    # Check AI-extracted room names per floor to prevent false stair-room detection
    _living_or_wet_kw = (
        "bed", "majlis", "living", "dining", "kitchen", "bath", "toilet", "wc", "w.c",
        "ensuite", "laundry", "dressing", "master", "guest", "family", "hall",
    )
    _floor_has_living_rooms = {}
    for _pk, _pg in ext_res.items():
        if not isinstance(_pg, dict) or not _pg.get("_ok"):
            continue
        _dt = _pg.get("drawing_type") or _pg.get("detected_type")
        _fk_p = floor_map.get(_dt)
        if _fk_p and _pg.get("rooms"):
            if any(
                any(kw in str(rm.get("name", "")).lower() for kw in _living_or_wet_kw)
                for rm in (_pg.get("rooms") or [])
            ):
                _floor_has_living_rooms[_fk_p] = True

    for fk in ("1f", "2f"):
        if fk not in floors:
            continue
        f = floors[fk]
        extracted_area = float(f.get("area") or 0.0)
        # Auto-detect ONLY allowed on 2F (never 1F!), and ONLY when explicitly flagged by printed
        # Municipality roof-ratio table OR when no living/wet rooms exist and area < 45% of GF.
        _at_2f_stair = bool(fk == "2f" and (_area_tbl or {}).get("f2_is_stair_room"))
        auto_is_stair = _at_2f_stair or (
            fk == "2f"
            and floor_types.get(fk) == "stair_room"
            and not _floor_has_living_rooms.get(fk)
            and float(f.get("wet_area") or 0.0) <= 0.0
            and (gf_area_ref <= 0 or extracted_area <= 0 or extracted_area < gf_area_ref * 0.45)
        )
        if fk == "1f" and floor_types.get("1f") == "stair_room":
            floor_types["1f"] = "full"
        is_stair = auto_is_stair
        if user_choice is not None and fk == top_finishes_floor:
            is_stair = bool(user_choice)
        if not is_stair:
            f["is_stair_room"] = False
            # Consistency invariant (Fix #4): if wet_area > 0 but wet_perimeter == 0, derive wet_perimeter
            # so Wall Tiles & Wet Flooring NEVER contradict Wet WP!
            _wa = float(f.get("wet_area") or 0.0)
            if _wa > 0 and float(f.get("wet_perimeter") or 0.0) <= 0.0:
                f["wet_perimeter"] = round(4.0 * _math.sqrt(_wa), 2)
            floors[fk] = f
            continue
        default_area = min(max(gf_area_ref * 0.12, 14.0), 35.0) if gf_area_ref else 20.0
        stair_area = float(confirmed.get("stair_room_area") or 0.0)
        if stair_area <= 0:
            stair_area = extracted_area if 0 < extracted_area < gf_area_ref * 0.45 else round(default_area, 2)
        stair_perim = float(confirmed.get("stair_room_perimeter") or 0.0)
        if stair_perim <= 0:
            stair_perim = round(4.2 * _math.sqrt(stair_area), 1) if stair_area > 0 else 18.0
        f["area"] = round(stair_area, 2)
        f["ext_perimeter"] = round(stair_perim, 2)
        f["wet_area"] = 0.0
        f["wet_perimeter"] = 0.0
        f["balcony_area"] = 0.0
        f["is_stair_room"] = True
        floors[fk] = f
        walls[fk] = {"internal_total_m": 0.0, "internal_10cm_m": 0.0, "internal_20cm_m": 0.0}
        _sources[f"floor_{fk}_type"] = f"Roof stair-room ({stair_area:.0f} m²) — verify"
    # Ensure GF wet_perimeter consistency too
    if "gf" in floors:
        _gwa = float(floors["gf"].get("wet_area") or 0.0)
        if _gwa > 0 and float(floors["gf"].get("wet_perimeter") or 0.0) <= 0.0:
            floors["gf"]["wet_perimeter"] = round(4.0 * _math.sqrt(_gwa), 2)
    confirmed["floors"] = floors
    confirmed["walls"] = walls
    confirmed["floor_types"] = floor_types
    confirmed["sources"] = _sources

    # Heal and sanitize flat fields if empty or overwritten
    sources = confirmed.get("sources") or {}
    _field_origin: dict[str, dict] = {}
    _low_conf_sheets: list[dict] = []
    _wall_sum_10 = 0.0
    _wall_sum_20 = 0.0
    _wall_any_missing = False
    _wall_split_unverified = False
    _seen_wall_floors = set()

    def _record_origin(fld: str, pk: str, pg: dict):
        if fld not in _field_origin:
            _field_origin[fld] = {
                "source_sheet": pk,
                "model_used": pg.get("model_used") or pg.get("_model_used"),
                "low_confidence_model": bool(pg.get("low_confidence_model")),
            }

    # Collect all raw roof_slab / roof_floor_plan area candidates so bounded main-roof
    # selection runs AFTER plot_area, gf_area, and 1F/slab_1st settle.
    _roof_area_cands: list[tuple[float, str, dict]] = []

    for page_key, page in ext_res.items():
        if not isinstance(page, dict) or not page.get("_ok"):
            continue
        if page.get("low_confidence_model"):
            _low_conf_sheets.append({
                "sheet": page_key,
                "drawing_type": page.get("drawing_type") or page.get("detected_type"),
                "model_used": page.get("model_used") or page.get("_model_used"),
            })
        dtype = page.get("detected_type") or page.get("drawing_type")
        if dtype == "ground_floor_plan":
            if not confirmed.get("gf_area") or confirmed.get("gf_area") < 30.0:
                confirmed["gf_area"] = page.get("total_floor_area") or page.get("floor_area") or 0.0
                sources["gf_area"] = "AI OCR"
                _record_origin("gf_area", page_key, page)
            elif "gf_area" not in sources:
                sources["gf_area"] = "AI OCR"
                _record_origin("gf_area", page_key, page)
                
            if not confirmed.get("ext_perimeter") or confirmed.get("ext_perimeter") < 15.0:
                confirmed["ext_perimeter"] = page.get("ext_perimeter") or 0.0
                sources["ext_perimeter"] = "AI OCR"
                _record_origin("ext_perimeter", page_key, page)
            elif "ext_perimeter" not in sources:
                sources["ext_perimeter"] = "AI OCR"
                _record_origin("ext_perimeter", page_key, page)
            if (not confirmed.get("compound_length") or confirmed.get("compound_length") == 0.0) and float(page.get("compound_length") or 0.0) > 0:
                confirmed["compound_length"] = round(float(page["compound_length"]), 2)
                confirmed["compound_length_is_estimated"] = False
                sources["compound_length"] = "AI OCR (GF Site Plan)"
                _record_origin("compound_length", page_key, page)
        elif dtype == "roof_floor_plan" or dtype == "roof_slab":
            _cand_rp = float(page.get("roof_perimeter") or page.get("ext_perimeter") or 0.0)
            _cur_rp = float(confirmed.get("roof_perimeter") or 0.0)
            # Take the larger realistic main-roof perimeter across roof_slab and roof_floor_plan
            # so a small stairhead room perimeter never beats the full roof parapet perimeter!
            if _cand_rp > _cur_rp and sources.get("roof_perimeter") != "User Verified":
                confirmed["roof_perimeter"] = _cand_rp
                sources["roof_perimeter"] = "AI OCR"
                _record_origin("roof_perimeter", page_key, page)
            elif "roof_perimeter" not in sources and _cur_rp > 0:
                sources["roof_perimeter"] = "AI OCR"
                _record_origin("roof_perimeter", page_key, page)
                
            # Collect ALL roof slab candidates across roof_slab & roof_floor_plan;
            # bounded selection (<= plot_area & <= 1.25 * main_floor, rejecting stairhead stubs)
            # runs below once plot_area, gf_area, and 1F are settled!
            _cand_ra = float(page.get("slab_area") or page.get("total_floor_area") or 0.0)
            if _cand_ra > 0:
                _roof_area_cands.append((round(_cand_ra, 2), page_key, page))
            # Propagate explicit localized partial RC parapet wall / balcony curb lengths from roof_slab
            # (reject bogus full-perimeter copy unless parapet_type is explicitly rc_parapet_wall!)
            _rc_pl = float(page.get("parapet_rc_wall_length_m") or 0.0)
            _rp_chk_rc = float(page.get("roof_perimeter") or confirmed.get("roof_perimeter") or 0.0)
            _rc_is_full_perim_misread = (_rp_chk_rc > 20.0 and _rc_pl >= _rp_chk_rc * 0.85 and confirmed.get("parapet_type") != "rc_parapet_wall")
            if _rc_pl > 0.0 and not _rc_is_full_perim_misread and _rc_pl > float(confirmed.get("parapet_rc_wall_length_m") or 0.0):
                confirmed["parapet_rc_wall_length_m"] = round(_rc_pl, 2)
                _rc_ph = float(page.get("parapet_rc_wall_height_m") or 0.0)
                if 0.6 <= _rc_ph <= 1.80:
                    confirmed["parapet_rc_wall_height_m"] = round(_rc_ph, 2)
                _rc_sa = float(page.get("parapet_rc_wall_section_area_m2") or 0.0)
                _rc_h_ref = float(confirmed.get("parapet_rc_wall_height_m") or confirmed.get("parapet_height") or 1.4)
                if 0.15 <= _rc_sa <= min(0.75, _rc_h_ref * 0.42):
                    confirmed["parapet_rc_wall_section_area_m2"] = round(_rc_sa, 3)
            _pc_l = float(page.get("parapet_curb_length_m") or 0.0)
            if _pc_l > 0.0 and _pc_l > float(confirmed.get("parapet_curb_length_m") or 0.0):
                confirmed["parapet_curb_length_m"] = round(_pc_l, 2)
        elif dtype == "tie_beam":
            _tb_ep = float(page.get("ext_perimeter") or 0.0)
            if 25.0 <= _tb_ep <= 200.0:
                confirmed["tb_sheet_ext_perimeter"] = round(_tb_ep, 2)
            _swf_l = float(page.get("strip_wall_footing_length_m") or 0.0)
            if 0.0 < _swf_l <= 80.0:
                confirmed["strip_wall_footing_length_m"] = round(_swf_l, 2)
        elif dtype in ("sections", "elevations"):
            _fch = float(page.get("false_ceiling_height_m") or 0.0)
            if 2.20 <= _fch <= 3.80 and not confirmed.get("false_ceiling_height_m"):
                confirmed["false_ceiling_height_m"] = round(_fch, 2)
        elif dtype == "setting_out":
            _so_pl = float(page.get("plot_length_m") or page.get("plot_length") or 0.0)
            _so_pw = float(page.get("plot_width_m") or page.get("plot_width") or 0.0)
            _so_pa = float(page.get("plot_area") or 0.0)
            if _so_pa <= 0.0 and _so_pl > 5.0 and _so_pw > 5.0:
                _so_pa = round(_so_pl * _so_pw, 2)
            if (not confirmed.get("plot_area") or confirmed.get("plot_area") == 0.0) and _so_pa > 0:
                confirmed["plot_area"] = _so_pa
                sources["plot_area"] = "AI OCR"
                _record_origin("plot_area", page_key, page)
            elif "plot_area" not in sources and confirmed.get("plot_area"):
                sources["plot_area"] = "AI OCR"
                _record_origin("plot_area", page_key, page)

            _so_il = float(page.get("interlock_area_m2") or page.get("interlock_area") or page.get("paved_area") or 0.0)
            if _so_il > 0 and not confirmed.get("interlock_area_m2"):
                confirmed["interlock_area_m2"] = round(_so_il, 2)
                sources["interlock_area_m2"] = "AI OCR (Site Plan)"
                _record_origin("interlock_area_m2", page_key, page)
            _so_land = float(page.get("landscape_pool_area_m2") or page.get("landscape_area") or 0.0)
            if _so_land > 0 and not confirmed.get("landscape_pool_area_m2"):
                confirmed["landscape_pool_area_m2"] = round(_so_land, 2)
                
            if not confirmed.get("compound_length") or confirmed.get("compound_length") == 0.0:
                # Use ONLY actual extracted compound wall length (NEVER fabricate 2*(plot L+W) as "AI OCR"!)
                _so_cl = float(page.get("compound_length") or 0.0)
                if _so_cl > 0:
                    confirmed["compound_length"] = _so_cl
                    sources["compound_length"] = "AI OCR"
                    _record_origin("compound_length", page_key, page)
            elif "compound_length" not in sources and confirmed.get("compound_length"):
                sources["compound_length"] = "AI OCR"
                _record_origin("compound_length", page_key, page)
                
        # Copy internal walls to flat keys cleanly — deduplicated per floor.
        # NEVER silently split a combined wall length 75/25 without flagging needs_confirmation!
        if dtype in ["ground_floor_plan", "first_floor_plan", "second_floor_plan", "roof_floor_plan"]:
            fk = floor_map.get(dtype)
            if not fk or (floors.get(fk) or {}).get("is_stair_room") or fk in _seen_wall_floors:
                continue
            # If itemized room-to-room wall_segments were extracted, recompute deterministic 20cm/10cm split
            if page.get("wall_segments"):
                from workflow.wall_extractor import sum_wall_segments
                _sw = sum_wall_segments(page)
                val_10 = float(_sw.get("int_walls_10cm_m") or 0.0)
                val_20 = float(_sw.get("int_walls_20cm_m") or 0.0)
            else:
                val_10 = float(page.get("int_walls_10cm_m") or 0.0)
                val_20 = float(page.get("int_walls_20cm_m") or 0.0)

            # Prevent double-counting the same wall in both 10cm and 20cm (for scalar extractions ONLY;
            # NEVER let arch_extractor's legacy int_walls_length crush itemized wall_segments!).
            tot_iw_raw = float(page.get("int_walls_total_m") or page.get("int_walls_length") or 0.0)
            if not page.get("wall_segments") and val_10 > 0 and val_20 > 0 and tot_iw_raw > 0 and (val_10 + val_20) > tot_iw_raw * 1.15:
                _scale_w = tot_iw_raw / (val_10 + val_20)
                val_10 = round(val_10 * _scale_w, 2)
                val_20 = round(val_20 * _scale_w, 2)
                if not confirmed.get("walls_user_verified"):
                    w_fk = walls.setdefault(fk, {"internal_total_m": 0.0, "internal_10cm_m": 0.0, "internal_20cm_m": 0.0})
                    w_fk["internal_10cm_m"] = val_10
                    w_fk["internal_20cm_m"] = val_20
                    w_fk["internal_total_m"] = round(val_10 + val_20, 2)
            if val_10 > 0 and val_20 > 0 and val_10 > val_20 * 1.10 and not page.get("wall_thickness_printed"):
                _wall_split_unverified = True

            if val_10 == 0 and val_20 == 0:
                tot_iw = tot_iw_raw
                if tot_iw > 0:
                    # Keep combined wall length under 20cm (standard primary partition) and flag split for QS confirmation!
                    val_20 = round(tot_iw, 2)
                    val_10 = 0.0
                    _wall_split_unverified = True
                    if not confirmed.get("walls_user_verified"):
                        w_fk = walls.setdefault(fk, {"internal_total_m": 0.0, "internal_10cm_m": 0.0, "internal_20cm_m": 0.0})
                        if float(w_fk.get("internal_10cm_m") or 0.0) == 0.0 and float(w_fk.get("internal_20cm_m") or 0.0) == 0.0:
                            w_fk["internal_20cm_m"] = val_20
                            w_fk["internal_10cm_m"] = 0.0
                            w_fk["internal_total_m"] = round(tot_iw, 2)
                else:
                    _wall_any_missing = True
            elif not confirmed.get("walls_user_verified"):
                # Fix #2 lossless plumbing: when itemized wall_segments were recomputed cleanly via
                # sum_wall_segments(), write them authoritatively; otherwise take max per floor!
                w_fk = walls.setdefault(fk, {"internal_total_m": 0.0, "internal_10cm_m": 0.0, "internal_20cm_m": 0.0})
                if page.get("wall_segments"):
                    w_fk["internal_10cm_m"] = round(val_10, 2)
                    w_fk["internal_20cm_m"] = round(val_20, 2)
                    w_fk["internal_total_m"] = round(val_10 + val_20, 2)
                else:
                    if val_10 > float(w_fk.get("internal_10cm_m") or 0.0):
                        w_fk["internal_10cm_m"] = round(val_10, 2)
                    if val_20 > float(w_fk.get("internal_20cm_m") or 0.0):
                        w_fk["internal_20cm_m"] = round(val_20, 2)
                    _wt = float(w_fk.get("internal_total_m") or 0.0)
                    _w20 = float(w_fk.get("internal_20cm_m") or 0.0)
                    _w10 = float(w_fk.get("internal_10cm_m") or 0.0)
                    if _w20 > 0 and _wt > (_w20 + _w10 + 0.5):
                        _res10 = round(_wt - _w20, 2)
                        w_fk["internal_10cm_m"] = _res10
                        val_10 = max(val_10, _res10)
                    w_fk["internal_total_m"] = round(max(_wt, float(w_fk.get("internal_10cm_m") or 0.0) + float(w_fk.get("internal_20cm_m") or 0.0)), 2)
            _record_origin("int_walls_20cm_m", page_key, page)
            _record_origin("int_walls_10cm_m", page_key, page)

            _seen_wall_floors.add(fk)
            _wall_sum_10 += max(val_10, float((walls.get(fk) or {}).get("internal_10cm_m") or 0.0))
            _wall_sum_20 += max(val_20, float((walls.get(fk) or {}).get("internal_20cm_m") or 0.0))

    if not confirmed.get("walls_user_verified"):
        if sources.get("int_walls_10cm_m") != "User Verified":
            if _wall_sum_10 > 0:
                confirmed["int_walls_10cm_m"] = round(max(_wall_sum_10, float(confirmed.get("int_walls_10cm_m") or 0.0)), 2)
                sources["int_walls_10cm_m"] = "AI OCR"
            elif _wall_split_unverified:
                confirmed["int_walls_10cm_m"] = 0.0
                sources["int_walls_10cm_m"] = "Unverified Split (Confirm)"
            elif confirmed.get("int_walls_10cm_m") is None:
                confirmed["int_walls_10cm_m"] = 0.0
                sources["int_walls_10cm_m"] = "missing"
        # Distribute any top-level int_walls_10cm_m surplus to floors whose internal_total_m > 20cm + 10cm
        _top_10 = float(confirmed.get("int_walls_10cm_m") or 0.0)
        _flr_10_sum = sum(float((walls.get(_fk_w) or {}).get("internal_10cm_m") or 0.0) for _fk_w in ("gf", "1f", "2f"))
        if _top_10 > _flr_10_sum + 0.5:
            _missing_10 = round(_top_10 - _flr_10_sum, 2)
            _gap_floors = []
            for _fk_w in ("gf", "1f", "2f"):
                _wf = walls.get(_fk_w)
                if isinstance(_wf, dict):
                    _gap = float(_wf.get("internal_total_m") or 0.0) - float(_wf.get("internal_20cm_m") or 0.0) - float(_wf.get("internal_10cm_m") or 0.0)
                    if _gap > 0.5:
                        _gap_floors.append((_fk_w, _gap))
            if _gap_floors:
                _tot_gap = sum(g for _, g in _gap_floors)
                for _fk_w, _gap in _gap_floors:
                    _add = round(_missing_10 * (_gap / _tot_gap), 2)
                    walls[_fk_w]["internal_10cm_m"] = round(float(walls[_fk_w].get("internal_10cm_m") or 0.0) + _add, 2)
            elif "gf" in walls and isinstance(walls["gf"], dict):
                walls["gf"]["internal_10cm_m"] = round(float(walls["gf"].get("internal_10cm_m") or 0.0) + _missing_10, 2)
        confirmed["walls"] = walls
        if sources.get("int_walls_20cm_m") != "User Verified":
            if _wall_sum_20 > 0:
                confirmed["int_walls_20cm_m"] = round(_wall_sum_20, 2)
                sources["int_walls_20cm_m"] = "Unverified Split (Confirm)" if _wall_split_unverified else "AI OCR"
            elif confirmed.get("int_walls_20cm_m") is None:
                confirmed["int_walls_20cm_m"] = 0.0
                sources["int_walls_20cm_m"] = "missing"


    # Heal building dimensions from ANY page that carries them —
    # the foundation page reports longest_length/width, the tie_beam page
    # reports gf_area and ext_perimeter, etc.  Pick up real AI-extracted
    # values from wherever they exist instead of leaving them as 0.
    _ANY_PAGE_FIELDS = (
        "longest_length", "longest_width", "total_villa_height", "plot_area",
        "gf_area", "ext_perimeter", "gf_height", "f1_height", "f2_height",
        "parapet_height", "excavation_depth", "neck_column_height", "solid_block_height",
    )
    # Map: some pages use different key names for the same concept
    _FIELD_ALIASES = {
        "longest_length": ("overall_length_m", "longest_length"),
        "longest_width": ("overall_width_m", "longest_width"),
        "gf_height": ("gf_height_m", "floor_height_m"),
        "f1_height": ("f1_height_m",),
        "f2_height": ("f2_height_m",),
        "total_villa_height": ("total_villa_height_m",),
        "parapet_height": ("parapet_height_m",),
        "neck_column_height": ("neck_column_height", "neck_column_height_m"),
        "solid_block_height": ("solid_block_height", "solid_block_subgrade_height", "solid_block_height_m"),
        "gf_area": ("gf_area", "total_floor_area", "floor_area"),
        "ext_perimeter": ("ext_perimeter", "external_perimeter"),
    }
    # Prefer structural layout pages (foundations, tie_beam, slabs) before architectural
    # when reading overall building bounding box (longest_length / longest_width) so a single
    # misread room dimension (e.g. 6.28 x 6.18m) never beats the real structural footprint!
    _ordered_pages = sorted(
        (
            (pk, pg) for pk, pg in ext_res.items()
            if isinstance(pg, dict) and pg.get("_ok")
        ),
        key=lambda kv: (
            0 if (kv[1].get("drawing_type") or kv[1].get("detected_type")) in ("foundations", "tie_beam", "slab_1st", "roof_slab") else 1,
            kv[0],
        ),
    )
    _has_ftg_populated_sheet = any(
        isinstance(pg, dict) and pg.get("_ok")
        and (pg.get("drawing_type") or pg.get("detected_type")) == "foundations"
        and bool(pg.get("footings"))
        for pg in ext_res.values()
    )
    for page_key, page in _ordered_pages:
        _pg_dt_any = page.get("drawing_type") or page.get("detected_type")
        _is_empty_dup_ftg = (_pg_dt_any == "foundations" and _has_ftg_populated_sheet and not page.get("footings"))
        for field in _ANY_PAGE_FIELDS:
            if _is_empty_dup_ftg and field in ("longest_length", "longest_width"):
                continue
            cur_v = float(confirmed.get(field) or 0)
            # For longest_length / longest_width, ignore single-room reads (< 7.5m) if a real outer dimension exists
            if cur_v > 0 and not (field in ("longest_length", "longest_width") and cur_v < 7.5 and sources.get(field) != "User Verified"):
                continue  # already have a real value
            # Try field name and aliases
            aliases = _FIELD_ALIASES.get(field, (field,))
            for alias in aliases:
                val = page.get(alias)
                try:
                    fval = float(val or 0)
                except (TypeError, ValueError):
                    fval = 0.0
                if field in ("longest_length", "longest_width") and 0 < fval < 7.5:
                    continue
                if field == "excavation_depth" and 0 < fval < 0.60:
                    continue
                if fval > 0:
                    confirmed[field] = fval
                    _record_origin(field, page_key, page)
                    break

    # Propagate elevation-extracted floor heights into floors[fk]["height"] when floors still carry default 4.0
    for _fk, _hf in (("gf", "gf_height"), ("1f", "f1_height"), ("2f", "f2_height")):
        _hv = float(confirmed.get(_hf) or 0.0)
        if 2.5 <= _hv <= 6.5 and _fk in confirmed.get("floors", {}):
            _cur_h = float(confirmed["floors"][_fk].get("height") or 0.0)
            if _cur_h <= 0 or abs(_cur_h - 4.0) < 0.01:
                confirmed["floors"][_fk]["height"] = _hv

    for field in _ANY_PAGE_FIELDS:
        if confirmed.get(field) and field not in sources:
            sources[field] = "AI OCR"

    # ── CROSS-FIELD: ext_perimeter = 2(L+W) — this IS correct rectangle geometry ─
    import math

    _ll = float(confirmed.get("longest_length") or 0)
    _lw = float(confirmed.get("longest_width") or 0)
    _bbox = (_ll * _lw) if (_ll > 0 and _lw > 0) else 0.0
    field_warnings: dict[str, str] = {}

    # Normalize Plot Area from sq.ft -> m² FIRST so plot_area serves as a reliable physical upper bound
    # for gf_area & bbox cross-checks! (UAE site plans often print 3,000-10,000 sq.ft = 280-930 m².)
    _pa_pre = float(confirmed.get("plot_area") or 0.0)
    _ga_pre = float(confirmed.get("gf_area") or 0.0)
    if _pa_pre > 2200.0 and _ga_pre > 0 and (_pa_pre / _ga_pre) > 9.0 and sources.get("plot_area") != "User Verified":
        confirmed["plot_area"] = round(_pa_pre / 10.7639, 2)
        sources["plot_area"] = "AI OCR (Converted sq.ft → m²)"
    _plot_cap = float(confirmed.get("plot_area") or 0.0)
    _max_sane_floor = min(_plot_cap, 1500.0) if _plot_cap >= 120.0 else 1500.0

    # Fix #5c: Reject plot-boundary dimensions accidentally read as building longest_length/width
    # (e.g. 34.18 × 49.15 = 1680 m² when plot_area ≈ 1680 m² and villa has setbacks / gf_area ≈ 320 m²!).
    _bbox_is_plot = bool(
        (_plot_cap >= 120.0 and _bbox >= _plot_cap * 0.88 and (_ga_pre <= 0 or _ga_pre < _plot_cap * 0.72))
        or (_ga_pre >= 100.0 and _bbox > max(_ga_pre * 2.4, 700.0))
    )
    if _bbox_is_plot and sources.get("longest_length") != "User Verified":
        # Prefer structural foundation/slab dimensions if any non-plot bbox was extracted; else clear broken plot bbox
        _alt_ll, _alt_lw = 0.0, 0.0
        _alt_max_b = (_plot_cap * 0.82) if _plot_cap >= 120.0 else min(_bbox * 0.75, 650.0)
        for _pk_b, _pg_b in _ordered_pages:
            _dt_b = _pg_b.get("drawing_type") or _pg_b.get("detected_type")
            if _dt_b == "foundations" and _has_ftg_populated_sheet and not _pg_b.get("footings"):
                continue
            _cll = float(_pg_b.get("longest_length") or _pg_b.get("overall_length_m") or 0)
            _clw = float(_pg_b.get("longest_width") or _pg_b.get("overall_width_m") or 0)
            _cb = _cll * _clw
            if _cll >= 7.5 and _clw >= 7.5 and _cb < _alt_max_b:
                _alt_ll, _alt_lw = _cll, _clw
                break
        if _alt_ll > 0 and _alt_lw > 0:
            confirmed["longest_length"] = round(_alt_ll, 2)
            confirmed["longest_width"] = round(_alt_lw, 2)
            _ll, _lw, _bbox = _alt_ll, _alt_lw, _alt_ll * _alt_lw
            sources["longest_length"] = "Cross-Checked (Rejected Plot Boundary)"
            sources["longest_width"] = "Cross-Checked (Rejected Plot Boundary)"
        else:
            field_warnings["longest_length"] = (
                f"Extracted footprint ({_ll:.1f}×{_lw:.1f} m = {_bbox:.0f} m²) matched the outer plot boundary "
                f"rather than the villa building walls — please verify."
            )
            _bbox = 0.0  # Do not let a plot-sized bbox distort gf_area or roof checks!

    # General Ground-Floor Area (gf_area) Cross-Check Guard:
    # 1. A villa's gf_area can NEVER exceed its plot_area (when plot_area > 0).
    # 2. NEVER let an over-read bbox (e.g. plot/setback chain 32×31m = 1000m²) inflate a valid
    #    extracted gf_area (e.g. 235m²) upward above plot_area or away from real 1F/slab peers!
    # 3. Only replace an under-read gf_area when independent floor/slab peers agree AND stay <= plot_area.
    _cur_gf = float(confirmed.get("gf_area") or 0)
    _main_floor_peers = []
    for _fk_p in ("1f", "2f"):
        _fp = (confirmed.get("floors") or {}).get(_fk_p) or {}
        if not _fp.get("is_stair_room"):
            _pa_f = float(_fp.get("area") or 0)
            if 95.0 <= _pa_f <= _max_sane_floor:
                _main_floor_peers.append(_pa_f)
    for _sk_p in ("slab_1st", "slab_2nd"):
        _sa_p = float((confirmed.get("schedules") or {}).get(_sk_p, {}).get("slab_area") or 0)
        if 95.0 <= _sa_p <= _max_sane_floor:
            _main_floor_peers.append(_sa_p)
    _roof_peer = float(
        (confirmed.get("schedules") or {}).get("roof_slab", {}).get("slab_area")
        or confirmed.get("roof_slab_area")
        or 0
    )
    _slab_floor_peers = list(_main_floor_peers)
    # Accept roof_slab as a peer ONLY when it is physically compatible with the building footprint
    # (rejects plot-sized over-reads like 852 m² when bbox is ~255 m², while preserving full GF-covering
    # roof slabs on villas with recessed smaller upper floors!).
    _main_max = max(_main_floor_peers) if _main_floor_peers else 0.0
    _roof_fits_bbox = bool(_bbox >= 120.0 and _roof_peer <= _bbox * 1.15)
    _roof_fits_main = bool(_main_max > 0.0 and _roof_peer <= _main_max * 1.50)
    if 95.0 <= _roof_peer <= _max_sane_floor and (_roof_fits_bbox or _roof_fits_main or (_main_max <= 0.0 and _bbox <= 0.0)):
        _slab_floor_peers.append(_roof_peer)

    _gf_is_official_printed = str(sources.get("gf_area") or "").startswith("Printed Area Table")
    if _gf_is_official_printed and _cur_gf >= 80.0:
        # Official Municipality printed GF area is authoritative! If the extracted footprint bbox
        # (longest_length × longest_width) is smaller than the official GF area, heal the under-read
        # bounding box cleanly preserving its aspect ratio (a bounding box can never be < floor area!).
        if (_bbox <= 0 or _bbox < _cur_gf) and sources.get("longest_length") != "User Verified":
            _aspect = (_ll / _lw) if (_ll > 0 and _lw > 0 and 0.5 <= (_ll / _lw) <= 2.2) else 1.15
            _target_bbox = _cur_gf / 0.85
            _new_lw = round(math.sqrt(_target_bbox / _aspect), 2)
            _new_ll = round(_new_lw * _aspect, 2)
            confirmed["longest_length"] = _new_ll
            confirmed["longest_width"] = _new_lw
            _ll, _lw, _bbox = _new_ll, _new_lw, _new_ll * _new_lw
            sources["longest_length"] = "Scaled to Official Printed GF Area"
            sources["longest_width"] = "Scaled to Official Printed GF Area"

    _gf_exceeds_plot = bool(_plot_cap >= 120.0 and _cur_gf > _plot_cap)
    _gf_exceeds_bbox = bool(_bbox > 0 and _bbox <= _max_sane_floor * 1.25 and _cur_gf > (_bbox * 1.15))

    if (_gf_exceeds_plot or _gf_exceeds_bbox) and sources.get("gf_area") != "User Verified" and not _gf_is_official_printed:
        # Over-read gf_area (e.g. plot area or multi-floor BUA read as GF area) -> cross-check DOWN
        # Prefer full upper-floor/1st-slab peers first so a smaller recessed roof slab never under-heals GF!
        _upper = min(_bbox * 1.15, _max_sane_floor) if (_bbox > 0 and _bbox <= _max_sane_floor * 1.25) else _max_sane_floor
        _lower = (0.40 * _bbox) if (_bbox > 0 and _bbox <= _max_sane_floor * 1.25) else 95.0
        _cands = [a for a in _main_floor_peers if _lower <= a <= _upper]
        if not _cands:
            _cands = [a for a in _slab_floor_peers if _lower <= a <= _upper]
        if _cands:
            _cands.sort()
            _healed_gf = round(_cands[len(_cands) // 2], 2)
        elif _bbox > 0 and (_bbox * 0.85) <= _max_sane_floor:
            _healed_gf = round(_bbox * 0.85, 2)
        elif _plot_cap >= 120.0:
            _healed_gf = round(_plot_cap * 0.70, 2)
        else:
            _healed_gf = _cur_gf
        confirmed["gf_area"] = _healed_gf
        if "gf" in confirmed.get("floors", {}):
            confirmed["floors"]["gf"]["area"] = _healed_gf
        sources["gf_area"] = "Cross-Checked vs Footprint (Verify)"
        field_warnings["gf_area"] = (
            f"Raw GF area ({_cur_gf:.1f} m²) exceeded plot/footprint limits — "
            f"cross-checked to {_healed_gf:.1f} m²; please verify."
        )
    elif sources.get("gf_area") != "User Verified" and not _gf_is_official_printed:
        # Under-read gf_area check (Fix #5a — NEVER substitute silent bbox×0.85 over valid extracted
        # floor/slab areas! Always prioritize real extracted structural slabs / peer floors first;
        # when healing UP, only consider peers strictly larger than _cur_gf so a smaller recessed
        # upper floor never blocks a full roof_slab / footprint peer!):
        _bbox_valid_vs_plot = bool(_bbox >= 120.0 and _bbox <= 900.0 and (_plot_cap <= 0 or _bbox <= _plot_cap * 0.88))
        _gf_half_bbox = bool(_cur_gf > 0 and _bbox_valid_vs_plot and (_cur_gf / _bbox) < 0.55)
        _up_main_peers = [p for p in _main_floor_peers if p > _cur_gf * 1.15]
        _up_all_peers = [p for p in _slab_floor_peers if p > _cur_gf * 1.15]
        _peers_for_heal = _up_main_peers if _up_main_peers else _up_all_peers
        # Only use bbox×0.70 (courtyard/L-shaped fill) when NO real floor/slab peers exist AND gf_area is severely broken (<100 or <0.55×bbox)
        if (_cur_gf < 100.0 or _gf_half_bbox) and not _peers_for_heal and _bbox_valid_vs_plot and 100.0 <= (_bbox * 0.70) <= _max_sane_floor:
            _peers_for_heal = [round(_bbox * 0.70, 2)]
        if _peers_for_heal:
            _peers_for_heal.sort()
            _peer_ref = round(_peers_for_heal[(len(_peers_for_heal) - 1) // 2], 2)
            _allow_heal = (
                (_cur_gf < 100.0 and _peer_ref >= 100.0)
                or (_gf_half_bbox and _peer_ref > _cur_gf * 1.18)
                or (_cur_gf >= 100.0 and len(_slab_floor_peers) >= 1 and _peer_ref >= 130.0 and _cur_gf < _peer_ref * 0.65)
            )
            if _allow_heal and (_plot_cap <= 0 or _peer_ref <= _plot_cap):
                confirmed["gf_area"] = _peer_ref
                if "gf" not in confirmed.get("floors", {}):
                    confirmed.setdefault("floors", {})["gf"] = {}
                confirmed["floors"]["gf"]["area"] = _peer_ref
                sources["gf_area"] = "Cross-Checked vs Structural Slabs (Verify)"
                field_warnings["gf_area"] = (
                    f"Raw GF area ({_cur_gf:.1f} m²) conflicted with extracted structural slabs/footprint "
                    f"(~{_peer_ref:.1f} m²) — cross-checked to {_peer_ref:.1f} m²; please verify."
                )
                if (_bbox <= 0 or _bbox < _peer_ref * 0.85) and sources.get("longest_length") != "User Verified":
                    _aspect = (_ll / _lw) if (_ll > 0 and _lw > 0 and 0.5 <= (_ll / _lw) <= 2.2) else 1.15
                    _target_bbox = _peer_ref / 0.85
                    _new_lw = round(math.sqrt(_target_bbox / _aspect), 2)
                    _new_ll = round(_new_lw * _aspect, 2)
                    confirmed["longest_length"] = _new_ll
                    confirmed["longest_width"] = _new_lw
                    _ll, _lw, _bbox = _new_ll, _new_lw, _new_ll * _new_lw
                    sources["longest_length"] = "Cross-Checked vs Structural Slabs (Verify)"
                    sources["longest_width"] = "Cross-Checked vs Structural Slabs (Verify)"
                    field_warnings["longest_length"] = f"Footprint box healed to {_new_ll}×{_new_lw} m from extracted slab area ({_peer_ref:.0f} m²); please verify."
                _cur_ep = float(confirmed.get("ext_perimeter") or 0)
                _min_sane_ep = round(3.4 * math.sqrt(_peer_ref), 1)
                if (_cur_ep <= 0 or _cur_ep < _min_sane_ep) and sources.get("ext_perimeter") != "User Verified":
                    _new_ep = round(2.0 * (_ll + _lw), 2) if (_ll > 0 and _lw > 0) else round(4.2 * math.sqrt(_peer_ref), 2)
                    confirmed["ext_perimeter"] = _new_ep
                    confirmed["floors"]["gf"]["ext_perimeter"] = _new_ep
                    sources["ext_perimeter"] = "Cross-Checked vs Footprint (Verify)"
                    field_warnings["ext_perimeter"] = f"Perimeter healed from {_cur_ep:.1f} m to {_new_ep:.1f} m; please verify."

    # Fix #5: Independent 1F area guard — if 1F area is missing or partial (< 50% of gf_area,
    # e.g. partial room/stairhead read), replace with real structural `slab_1st` area (NEVER copy gf_area!).
    _f1_obj = (confirmed.get("floors") or {}).get("1f")
    _gf_now = float(confirmed.get("gf_area") or 0.0)
    _s1_real = float((confirmed.get("schedules") or {}).get("slab_1st", {}).get("slab_area") or 0.0)
    if isinstance(_f1_obj, dict) and not _f1_obj.get("is_stair_room") and _gf_now >= 100.0:
        _f1_raw = float(_f1_obj.get("area") or 0.0)
        if _f1_raw < (_gf_now * 0.50) and _s1_real >= (_gf_now * 0.50) and (_plot_cap <= 0 or _s1_real <= _plot_cap):
            _f1_obj["area"] = round(_s1_real, 2)
            sources["1f_area"] = "Cross-Checked vs Slab 1st (Verify)"
            field_warnings["1f_area"] = (
                f"1F plan area ({_f1_raw:.1f} m²) was < 50% of GF ({_gf_now:.1f} m²) — "
                f"replaced with structural slab_1st area ({_s1_real:.1f} m²); please verify."
            )

    # If official Printed Area Table updated 1F area (e.g. 203 m²) while 1F ext_perimeter was severely
    # under-read (e.g. 39.8 m < 3.6 * sqrt(203) = 51.3 m), scale 1F ext_perimeter proportionally from GF!
    if isinstance(_f1_obj, dict) and not _f1_obj.get("is_stair_room"):
        _f1_a_now = float(_f1_obj.get("area") or 0.0)
        _f1_ep_now = float(_f1_obj.get("ext_perimeter") or 0.0)
        _gf_ep_now = float(confirmed.get("ext_perimeter") or (confirmed.get("floors") or {}).get("gf", {}).get("ext_perimeter") or 0.0)
        if _f1_a_now >= 90.0 and _gf_now >= 90.0 and _gf_ep_now >= 25.0 and _f1_ep_now < (3.4 * math.sqrt(_f1_a_now)):
            _f1_obj["ext_perimeter"] = round(_gf_ep_now * math.sqrt(_f1_a_now / _gf_now), 2)

    # Deterministic cross-sheet sub-grade solver (runs in reconstruct_project_inputs so thread order
    # or re-zoom overwrites can NEVER drop neck_column_height / solid_block_height / excavation_depth!):
    try:
        from workflow.structural_extractors import compute_subgrade_depths_from_levels
        _dr_lvl: dict[str, Any] = {}
        _dr_ftg_depths: list[float] = []
        for _pk_s, _pg_s in ext_res.items():
            if not isinstance(_pg_s, dict) or not _pg_s.get("_ok"):
                continue
            _dt_s = _pg_s.get("drawing_type") or _pg_s.get("detected_type") or ""
            for _lk_s in (
                "ffl_m", "ngl_m", "plinth_height_m", "top_of_tie_beam_m", "bottom_of_tie_beam_m", "tb_depth",
                "top_of_footing_m", "bottom_of_footing_m", "top_of_pcc_m", "bottom_of_pcc_m",
                "pcc_thickness_m", "excavation_depth", "neck_column_height", "solid_block_height",
            ):
                _v_s = _pg_s.get(_lk_s)
                if _v_s is None or _v_s == "":
                    continue
                if _lk_s == "ngl_m":
                    try:
                        if abs(float(_v_s)) > 0.60:
                            continue
                    except (TypeError, ValueError):
                        continue
                if _lk_s == "ffl_m":
                    try:
                        if not (0.10 <= float(_v_s) <= 1.80):
                            continue
                    except (TypeError, ValueError):
                        continue
                    # Architectural sections & elevations are the authoritative source of Finished Floor Level
                    # (structural tie-beam typical details sometimes carry a reused plinth note).
                    if _dt_s in ("sections", "elevations"):
                        _dr_lvl[_lk_s] = _v_s
                        continue
                if _lk_s in ("top_of_tie_beam_m", "bottom_of_tie_beam_m") and _dt_s == "tie_beam":
                    # Tie-beam layout/schedule sheet is the authoritative source of tie-beam datum levels
                    _dr_lvl[_lk_s] = _v_s
                    continue
                if _lk_s not in _dr_lvl:
                    _dr_lvl[_lk_s] = _v_s
                elif _lk_s in ("bottom_of_pcc_m", "top_of_pcc_m", "bottom_of_footing_m"):
                    try:
                        if float(_v_s) < float(_dr_lvl[_lk_s]):
                            _dr_lvl[_lk_s] = _v_s
                    except (TypeError, ValueError):
                        pass
                elif _lk_s == "excavation_depth":
                    try:
                        if 0.60 <= float(_v_s) <= 5.5 and float(_v_s) > float(_dr_lvl[_lk_s]):
                            _dr_lvl[_lk_s] = _v_s
                    except (TypeError, ValueError):
                        pass
            for _f_s in (_pg_s.get("footings") or []):
                if not isinstance(_f_s, dict):
                    continue
                try:
                    _fd = float(_f_s.get("depth") or _f_s.get("depth_m") or 0)
                    if _fd > 150:
                        _fd /= 1000.0
                    elif _fd >= 15:
                        _fd /= 100.0
                    if 0.20 <= _fd <= 1.50:
                        _dr_ftg_depths.extend([round(_fd, 3)] * max(1, int(_f_s.get("count") or 1)))
                except (TypeError, ValueError):
                    pass
        if _dr_ftg_depths and "footing_thickness_m" not in _dr_lvl:
            _dr_lvl["footing_thickness_m"] = round(sum(_dr_ftg_depths) / len(_dr_ftg_depths), 3)
        # Merge deterministic structural PDF text-layer specs (e.g. General Notes "75mm CONCRETE BLINDING",
        # "200mm COMPACTED ROAD BASE") — explicit printed spec beats unprinted default 0.10m!
        _str_sg = state_data.get("_str_subgrade") or {}
        if isinstance(_str_sg, dict):
            if _str_sg.get("pcc_thickness_m") is not None:
                try:
                    _sg_pcc = float(_str_sg["pcc_thickness_m"])
                    if 0.04 <= _sg_pcc <= 0.25:
                        _dr_lvl["pcc_thickness_m"] = _sg_pcc
                except (TypeError, ValueError):
                    pass
            if _str_sg.get("road_base_thickness_m") is not None and "road_base_thickness_m" not in _dr_lvl:
                _dr_lvl["road_base_thickness_m"] = _str_sg["road_base_thickness_m"]
            if _str_sg.get("road_base_under_sog") is not None and "road_base_under_sog" not in _dr_lvl:
                _dr_lvl["road_base_under_sog"] = _str_sg["road_base_under_sog"]
            for _sg_k in ("excavation_depth", "ngl_m", "ffl_m", "top_of_tie_beam_m", "bottom_of_tie_beam_m", "top_of_footing_m", "bottom_of_footing_m", "bottom_of_pcc_m"):
                if _str_sg.get(_sg_k) is not None and _sg_k not in _dr_lvl:
                    _dr_lvl[_sg_k] = _str_sg[_sg_k]
        # Also pull road_base_thickness_m / road_base_under_sog from ext_res into _dr_lvl BEFORE solving sub-grade levels
        for _pk_rb, _pg_rb in ext_res.items():
            if not isinstance(_pg_rb, dict) or not _pg_rb.get("_ok"):
                continue
            _rbt = _pg_rb.get("road_base_thickness_m") or _pg_rb.get("road_base_thickness")
            if _rbt is not None and _rbt != "":
                try:
                    _rf = float(_rbt)
                    if _rf > 50:
                        _rf /= 1000.0
                    elif _rf >= 5:
                        _rf /= 100.0
                    if 0.10 <= _rf <= 0.60:
                        _dr_lvl["road_base_thickness_m"] = round(_rf, 3)
                        _dt_rb = _pg_rb.get("drawing_type") or _pg_rb.get("detected_type") or ""
                        if _pg_rb.get("road_base_under_sog") is not None:
                            _dr_lvl["road_base_under_sog"] = bool(_pg_rb["road_base_under_sog"])
                        elif _dt_rb in ("tie_beam", "sections"):
                            _dr_lvl["road_base_under_sog"] = True
                        elif _dt_rb == "foundations":
                            _dr_lvl["road_base_under_sog"] = False
                        break
                except (TypeError, ValueError):
                    pass
        if confirmed.get("excavation_depth") and float(confirmed["excavation_depth"]) >= 0.60 and "excavation_depth" not in _dr_lvl:
            _dr_lvl["excavation_depth"] = confirmed["excavation_depth"]
        _dr_sub = compute_subgrade_depths_from_levels(_dr_lvl)
        _dr_derived_keys = set(_dr_sub.get("_derived_from_levels") or [])
        for _sk_s in ("excavation_depth", "neck_column_height", "solid_block_height"):
            if _dr_sub.get(_sk_s) is not None and sources.get(_sk_s) != "User Verified":
                _cur_sv = float(confirmed.get(_sk_s) or 0.0)
                _min_ok = 0.60 if _sk_s == "excavation_depth" else 0.25
                if _cur_sv < _min_ok or _sk_s in _dr_derived_keys:
                    confirmed[_sk_s] = _dr_sub[_sk_s]
                    sources[_sk_s] = "Derived from Drawing Levels"
                    field_warnings.pop(_sk_s, None)
        # Propagate real extracted plinth_rise_m, pcc_thickness, and road_base_thickness into confirmed
        _ffl_s = _dr_sub.get("ffl_m")
        _ngl_s = _dr_sub.get("ngl_m")
        if _ffl_s is not None and 0.10 <= float(_ffl_s) <= 1.80:
            _pr = round(float(_ffl_s) - (float(_ngl_s) if _ngl_s is not None else 0.0), 3)
            if 0.05 <= _pr <= 1.80:
                confirmed["plinth_rise_m"] = _pr
        _pcc_s = _dr_lvl.get("pcc_thickness_m")
        if _pcc_s is not None:
            try:
                _pf = float(_pcc_s)
                if _pf > 10:
                    _pf /= 1000.0
                if 0.04 <= _pf <= 0.25:
                    confirmed["pcc_thickness"] = round(_pf, 3)
            except (TypeError, ValueError):
                pass
        if _dr_lvl.get("road_base_thickness_m") is not None:
            try:
                _rf = float(_dr_lvl["road_base_thickness_m"])
                if 0.10 <= _rf <= 0.60:
                    confirmed["road_base_thickness"] = round(_rf, 3)
                    if _dr_lvl.get("road_base_under_sog") is not None:
                        confirmed["road_base_under_sog"] = bool(_dr_lvl["road_base_under_sog"])
            except (TypeError, ValueError):
                pass
    except Exception:
        pass

    # Fix #5b: Physical Floor-Stack Check for 2F / Penthouse (never let an open-terrace 2F sheet
    # exceed 1.15 × max(gf_area, 1f_area) and blow up dry flooring, external blockwork, and slabs!):
    _f2_obj = (confirmed.get("floors") or {}).get("2f")
    _gf_f1_max = max(
        float(confirmed.get("gf_area") or 0),
        float((confirmed.get("floors") or {}).get("1f", {}).get("area") or 0),
        float((confirmed.get("schedules") or {}).get("slab_1st", {}).get("slab_area") or 0),
    )
    if isinstance(_f2_obj, dict) and not _f2_obj.get("is_stair_room") and _gf_f1_max >= 100.0:
        _f2_raw = float(_f2_obj.get("area") or 0)
        if _f2_raw > _gf_f1_max * 1.15:
            _s2_real = float((confirmed.get("schedules") or {}).get("slab_2nd", {}).get("slab_area") or 0)
            if 20.0 <= _s2_real <= _gf_f1_max * 1.15:
                _f2_obj["area"] = round(_s2_real, 2)
                sources["2f_area"] = "Cross-Checked vs Slab 2F (Verify)"
            else:
                _f2_obj["area"] = round(_gf_f1_max, 2)
                sources["2f_area"] = "Floor-Stack Cap vs GF/1F (Verify)"
            field_warnings["2f_area"] = (
                f"2F/Penthouse area ({_f2_raw:.1f} m²) exceeded 1.15× main floor ({_gf_f1_max:.1f} m² — likely included open roof terrace) — "
                f"adjusted to {_f2_obj['area']:.1f} m²; please verify."
            )

    # General Roof Slab Area Plot-Cap & Main-Roof Selection (Fix #5a — NEVER overwrite a valid
    # extracted structural roof slab with a fabricated 1.25×gf_area cap!):
    _main_floor_ref = max(
        float(confirmed.get("gf_area") or 0),
        float((confirmed.get("floors") or {}).get("1f", {}).get("area") or 0),
        float((confirmed.get("schedules") or {}).get("slab_1st", {}).get("slab_area") or 0),
    )
    _roof_bounds = [1500.0]
    if _plot_cap >= 120.0:
        _roof_bounds.append(_plot_cap)
    if _main_floor_ref >= 100.0:
        _roof_bounds.append(round(_main_floor_ref * 1.65, 2))
    _roof_upper_cap = min(_roof_bounds)

    # Uppermost full floor directly beneath the main roof (1F for G+1 villas, GF for G-only villas)
    _f1_roof_ref = float((confirmed.get("floors") or {}).get("1f", {}).get("area") or 0)
    if _f1_roof_ref < 60.0:
        _f1_roof_ref = float((confirmed.get("schedules") or {}).get("slab_1st", {}).get("slab_area") or 0)
    _upper_floor_ref = _f1_roof_ref if _f1_roof_ref >= 60.0 else _main_floor_ref

    if sources.get("roof_slab_area") != "User Verified":
        # Preserve any previously saved positive roof_slab_area as a fallback candidate
        _prev_ra = float(confirmed.get("roof_slab_area") or 0.0)
        _all_rc = list(_roof_area_cands)
        if _prev_ra > 0 and not any(abs(c[0] - _prev_ra) < 0.01 for c in _all_rc):
            _all_rc.append((round(_prev_ra, 2), "", {}))
        _realistic_rc = [c for c in _all_rc if 0 < c[0] <= _roof_upper_cap]
        _has_over_cap_rc = any(c[0] > _roof_upper_cap for c in _all_rc)
        _stair_floor = max(45.0, (_upper_floor_ref * 0.62) if _upper_floor_ref >= 120.0 else (_main_floor_ref * 0.35)) if _main_floor_ref >= 100.0 else 45.0
        _main_rc = [c for c in _realistic_rc if c[0] >= _stair_floor]
        _picked_rc = max(_main_rc, key=lambda c: c[0]) if _main_rc else None
        if (
            _picked_rc is not None
            and _has_over_cap_rc
            and _upper_floor_ref >= 100.0
            and _picked_rc[0] < (_upper_floor_ref * 0.62)
        ):
            # Structural roof slab was over-read above cap while the only fallback candidate is a
            # partial/uncalibrated sub-area (< 72% of uppermost full floor) -> use uppermost full floor.
            _picked_rc = None
        if _picked_rc is not None:
            confirmed["roof_slab_area"] = round(_picked_rc[0], 2)
            if _picked_rc[1]:
                sources["roof_slab_area"] = "AI OCR"
                _record_origin("roof_slab_area", _picked_rc[1], _picked_rc[2])
            elif "roof_slab_area" not in sources:
                sources["roof_slab_area"] = "AI OCR"
        elif (_realistic_rc or _has_over_cap_rc) and _upper_floor_ref >= 80.0:
            # Only a stairhead/upper-roof stub (< 45 m² or < 35% of main floor) was extracted;
            # fall back to the uppermost full floor directly beneath the main roof and flag for review.
            _stub_val = max(c[0] for c in _realistic_rc) if _realistic_rc else (max(c[0] for c in _all_rc) if _all_rc else 0.0)
            confirmed["roof_slab_area"] = round(_upper_floor_ref, 2)
            sources["roof_slab_area"] = "Uppermost Floor Fallback (Verify)"
            field_warnings["roof_slab_area"] = (
                f"Extracted roof slab ({_stub_val:.1f} m²) appears to be a stair-room/partial roof (< 35% of main floor) — "
                f"set to uppermost floor area ({_upper_floor_ref:.1f} m²); please verify main roof slab."
            )
        elif _realistic_rc:
            _picked_fb = max(_realistic_rc, key=lambda c: c[0])
            confirmed["roof_slab_area"] = round(_picked_fb[0], 2)
            if _picked_fb[1]:
                sources["roof_slab_area"] = "AI OCR"
                _record_origin("roof_slab_area", _picked_fb[1], _picked_fb[2])
        elif _all_rc and _prev_ra <= 0:
            # Every roof candidate exceeded plot/footprint cap -> fall back to uppermost full floor
            # beneath the roof (1F on G+1, GF on G-only) rather than max(GF, 1F).
            _over_val = min(c[0] for c in _all_rc)
            _safe_cap = round(min(_plot_cap, _upper_floor_ref) if (_plot_cap >= 120.0 and _upper_floor_ref >= 60.0) else _roof_upper_cap, 2)
            confirmed["roof_slab_area"] = _safe_cap
            sources["roof_slab_area"] = "Capped vs Plot/Footprint (Verify)"
            field_warnings["roof_slab_area"] = (
                f"Extracted roof slab area ({_over_val:.1f} m²) exceeded plot/footprint limit ({_roof_upper_cap:.1f} m²) — "
                f"adjusted to {_safe_cap:.1f} m²; please verify."
            )

    _rs_now = float(confirmed.get("roof_slab_area") or 0)
    if _main_floor_ref >= 100.0 and 0 < _rs_now < (_main_floor_ref * 0.40) and sources.get("roof_slab_area") != "User Verified":
        field_warnings["roof_slab_area"] = (
            f"Extracted roof slab area ({_rs_now:.1f} m²) is < 40% of main floor ({_main_floor_ref:.1f} m²) — "
            f"likely read the small stair-room / upper-roof slab instead of the main roof slab; please verify."
        )

    # Roof Perimeter Geometric Consistency Check:
    # Main roof parapet perimeter tracks the uppermost full floor outer perimeter.
    # Reject double-counted inner+outer parapet sums (> 1.25x upper perimeter) and truncated
    # partial-edge reads (< 0.88x upper perimeter when roof slab covers >= 90% of upper floor).
    if sources.get("roof_perimeter") != "User Verified":
        _rp_now = float(confirmed.get("roof_perimeter") or 0.0)
        _f1_ep_ref = float((confirmed.get("floors") or {}).get("1f", {}).get("ext_perimeter") or 0.0)
        _gf_ep_ref = float(confirmed.get("ext_perimeter") or (confirmed.get("floors") or {}).get("gf", {}).get("ext_perimeter") or 0.0)
        _ep_ref = max(_f1_ep_ref, _gf_ep_ref)
        if _ep_ref >= 25.0 and _rp_now > 0.0:
            if _rp_now > (_ep_ref * 1.25):
                confirmed["roof_perimeter"] = round(_ep_ref, 2)
                sources["roof_perimeter"] = "Cross-Checked vs Building Perimeter"
                field_warnings["roof_perimeter"] = (
                    f"Extracted roof perimeter ({_rp_now:.1f} m) exceeded 1.25× building perimeter ({_ep_ref:.1f} m) — "
                    f"matched to {_ep_ref:.1f} m; please verify."
                )
            elif _rp_now < (_ep_ref * 0.90) and _upper_floor_ref >= 80.0 and _rs_now >= (_upper_floor_ref * 0.90):
                confirmed["roof_perimeter"] = round(_ep_ref, 2)
                sources["roof_perimeter"] = "Cross-Checked vs Building Perimeter"

    # Physical Site Conservation Invariant (post-merge, when plot_area from setting_out is known):
    # Reject printed interlock/landscape legends that violate interlock + landscape + gf_area <= plot_area * 1.12.
    _pa_site = float(confirmed.get("plot_area") or 0.0)
    _gf_site = float(confirmed.get("gf_area") or 0.0)
    _il_site = float(confirmed.get("interlock_area_m2") or 0.0)
    _ls_site = float(confirmed.get("landscape_pool_area_m2") or 0.0)
    if _pa_site >= 120.0 and _gf_site >= 60.0:
        if _il_site > 0 and _ls_site > 0 and (_il_site + _ls_site + _gf_site) > (_pa_site * 1.12):
            if sources.get("interlock_area_m2") != "User Verified":
                # If interlock + landscape ≈ plot_area (within ±8%), AI split the WHOLE plot without
                # subtracting gf_area — preserve the real landscape_pool_area_m2 and compute interlock = plot - gf - landscape!
                if abs((_il_site + _ls_site) - _pa_site) / _pa_site <= 0.08 and _ls_site < (_pa_site - _gf_site) * 0.85:
                    confirmed.pop("interlock_area_m2", None)
                else:
                    confirmed.pop("interlock_area_m2", None)
                    confirmed.pop("landscape_pool_area_m2", None)
                field_warnings["interlock_area_m2"] = (
                    f"Printed interlock ({_il_site:.0f} m²) + green ({_ls_site:.0f} m²) + GF ({_gf_site:.0f} m²) "
                    f"exceeds plot area ({_pa_site:.0f} m²) — cross-checked against site conservation; please verify."
                )
        elif _il_site > (_pa_site - _gf_site) * 1.05 and sources.get("interlock_area_m2") != "User Verified":
            confirmed.pop("interlock_area_m2", None)
        elif (
            _il_site > 0 and _ls_site > 0
            and (_pa_site - _gf_site) > 60.0
            and (_il_site + _ls_site) < ((_pa_site - _gf_site) * 0.75)
            and sources.get("interlock_area_m2") != "User Verified"
        ):
            # Site conservation under-read guard: when >25% of open plot yard is unaccounted for
            # (AI measured only one small driveway strip instead of all paved walkways/courtyards),
            # preserve extracted landscape_pool_area_m2 and compute interlock = plot - gf - landscape!
            confirmed.pop("interlock_area_m2", None)
            field_warnings["interlock_area_m2"] = (
                f"Extracted interlock ({_il_site:.0f} m²) + green ({_ls_site:.0f} m²) left >25% of open yard "
                f"unaccounted on {_pa_site:.0f} m² plot — derived from plot - GF - green; please verify."
            )

    # gf_area fallback from foundation dimensions
    if (not confirmed.get("gf_area") or float(confirmed.get("gf_area") or 0) < 30) and _ll and _lw:
        confirmed["gf_area"] = round(_ll * _lw * 0.75, 2)
        sources["gf_area"] = "Geometry L×W×0.75"
        field_warnings["gf_area"] = "Not found in drawings — estimated from footprint L×W×0.75; please verify."
    if (not confirmed.get("ext_perimeter") or float(confirmed.get("ext_perimeter") or 0) < 10) and _ll and _lw:
        confirmed["ext_perimeter"] = round(2 * (_ll + _lw), 2)
        if "ext_perimeter" not in sources or sources["ext_perimeter"] == "AI OCR":
            sources["ext_perimeter"] = "Geometry 2(L+W)"
            field_warnings["ext_perimeter"] = "Not found in drawings — estimated as 2(L+W); please verify."

    # Mathematical Lower Bound (Orthogonal Polygon Perimeter Theorem):
    # For ANY connected rectilinear villa footprint whose verified non-plot outer bounding box
    # is L × W, its outer wall perimeter P MUST satisfy P >= 2*(L + W) (equality for a rectangle
    # or L-shape; strictly greater for U-shapes/courtyards). Never allow an under-read ext_perimeter
    # (e.g. 64 m inside a 19.4×19.7 m = 78.2 m bounding box) to distort external blockwork, plaster,
    # tie beams, or sub-grade solid block!
    _gf_chk_p = float(confirmed.get("gf_area") or 0.0)
    # Check whether RAW GF & 1F architectural plans independently agree on ext_perimeter (within ±5%)
    # BEFORE any GF->1F perimeter copying, and satisfy the isoperimetric inequality (P/4)^2 >= gf_area * 0.98.
    # If they genuinely agree independently (e.g. both 56.2m), do NOT overwrite with a single foundations bbox!
    _raw_gf_ep_vals = [
        float(pg.get("ext_perimeter") or 0.0)
        for pg in ext_res.values()
        if isinstance(pg, dict) and pg.get("_ok")
        and (pg.get("detected_type") or pg.get("drawing_type")) == "ground_floor_plan"
        and float(pg.get("ext_perimeter") or 0.0) >= 25.0
    ]
    _raw_1f_ep_vals = [
        float(pg.get("ext_perimeter") or 0.0)
        for pg in ext_res.values()
        if isinstance(pg, dict) and pg.get("_ok")
        and (pg.get("detected_type") or pg.get("drawing_type")) == "first_floor_plan"
        and float(pg.get("ext_perimeter") or 0.0) >= 25.0
    ]
    _arch_gf_ep = _raw_gf_ep_vals[0] if _raw_gf_ep_vals else 0.0
    _arch_1f_ep = _raw_1f_ep_vals[0] if _raw_1f_ep_vals else 0.0
    _arch_plans_agree_ep = (
        _arch_gf_ep >= 25.0 and _arch_1f_ep >= 25.0
        and abs(_arch_gf_ep - _arch_1f_ep) <= max(_arch_gf_ep, _arch_1f_ep) * 0.05
    )
    _arch_ep_agreed = (
        _arch_plans_agree_ep
        and (_gf_chk_p <= 0.0 or ((_arch_gf_ep / 4.0) ** 2) >= _gf_chk_p * 0.98)
    )
    if (
        _ll >= 7.5 and _lw >= 7.5 and _bbox >= 100.0
        and not _bbox_is_plot
        and _bbox <= 650.0
        and (_plot_cap <= 0 or _bbox <= _plot_cap * 0.85)
        and (_gf_chk_p <= 0 or _bbox <= _gf_chk_p * 1.95)
        and sources.get("ext_perimeter") != "User Verified"
    ):
        _min_ortho_perim = round(2.0 * (_ll + _lw), 2)
        _cur_ep_chk = float(confirmed.get("ext_perimeter") or 0.0)
        if _arch_ep_agreed and _cur_ep_chk >= 25.0 and _min_ortho_perim > _cur_ep_chk * 1.08:
            # Foundations bbox over-read relative to agreeing GF/1F architectural perimeter & GF area:
            # preserve the agreeing architectural ext_perimeter (do NOT overwrite it with 2*(LL+LW)
            # and do NOT shrink longest_length/width which drive foundation excavation footprint!).
            pass
        elif _arch_plans_agree_ep and _gf_chk_p >= 90.0 and _min_ortho_perim > _cur_ep_chk * 1.08:
            # GF & 1F architectural plans agree on the main grid perimeter, while official gf_area
            # is modestly larger than the main grid box (e.g. small facade projections) AND LL x LW
            # comes from the wider spread-footing footprint. Scale the agreeing architectural perimeter
            # proportionally by sqrt(gf_area / arch_box_area) instead of adopting footing overhang!
            _arch_box_a = 0.0
            for _pg in ext_res.values():
                if isinstance(_pg, dict) and _pg.get("_ok") and (_pg.get("detected_type") or _pg.get("drawing_type")) == "ground_floor_plan":
                    _ol = float(_pg.get("overall_length_m") or 0.0)
                    _ow = float(_pg.get("overall_width_m") or 0.0)
                    if _ol >= 6.0 and _ow >= 6.0:
                        _arch_box_a = _ol * _ow
                        break
            if _arch_box_a <= 0.0:
                _arch_box_a = (_arch_gf_ep / 4.0) ** 2
            _scaled_ep = round(min(_min_ortho_perim, _arch_gf_ep * math.sqrt(_gf_chk_p / _arch_box_a)), 2)
            if _scaled_ep > _cur_ep_chk:
                confirmed["ext_perimeter"] = _scaled_ep
                if "gf" in confirmed.get("floors", {}):
                    confirmed["floors"]["gf"]["ext_perimeter"] = _scaled_ep
                sources["ext_perimeter"] = "Architectural Perimeter (Area-Scaled)"
            _f1_chk = (confirmed.get("floors") or {}).get("1f")
            if isinstance(_f1_chk, dict) and not _f1_chk.get("is_stair_room"):
                _f1_a_p = float(_f1_chk.get("area") or 0.0)
                if _f1_a_p >= 90.0:
                    _f1_chk["ext_perimeter"] = round(min(_min_ortho_perim * 1.05, _arch_1f_ep * math.sqrt(_f1_a_p / _arch_box_a)), 2)
        elif 0 < _cur_ep_chk < _min_ortho_perim * 0.96:
            confirmed["ext_perimeter"] = _min_ortho_perim
            if "gf" in confirmed.get("floors", {}):
                confirmed["floors"]["gf"]["ext_perimeter"] = _min_ortho_perim
            sources["ext_perimeter"] = "Orthogonal Perimeter Lower Bound 2(L+W)"
            # Also heal 1F ext_perimeter if it is similarly below its own floor-area orthogonal minimum
            _f1_chk = (confirmed.get("floors") or {}).get("1f")
            if isinstance(_f1_chk, dict) and not _f1_chk.get("is_stair_room"):
                _f1_a_p = float(_f1_chk.get("area") or 0.0)
                _f1_ep_p = float(_f1_chk.get("ext_perimeter") or 0.0)
                if _f1_a_p >= 90.0 and _gf_chk_p >= 90.0 and _f1_ep_p < (_min_ortho_perim * math.sqrt(_f1_a_p / _gf_chk_p) * 0.92):
                    _f1_chk["ext_perimeter"] = round(_min_ortho_perim * math.sqrt(_f1_a_p / _gf_chk_p), 2)

    # ── HEAL MISSING FLOOR MAPPING ──
    # If ground_floor_plan extraction completely failed, floors["gf"] will be missing,
    # causing all ground floor items to be skipped. If the user manually provided gf_area,
    # we MUST initialize floors["gf"] to ensure execution.
    if confirmed.get("gf_area") and float(confirmed.get("gf_area")) > 0:
        if "gf" not in confirmed["floors"]:
            confirmed["floors"]["gf"] = {}
        if not confirmed["floors"]["gf"].get("area"):
            confirmed["floors"]["gf"]["area"] = float(confirmed["gf_area"])
    
    if confirmed.get("ext_perimeter") and float(confirmed.get("ext_perimeter")) > 0:
        if "gf" in confirmed["floors"] and not confirmed["floors"]["gf"].get("ext_perimeter"):
            confirmed["floors"]["gf"]["ext_perimeter"] = float(confirmed["ext_perimeter"])

    # Prevent upper floors (1F/2F) from exceeding the measured building bbox (stops +458% Dry Flooring over-reads!),
    # while NEVER clamping an authoritative Municipality Printed Area Table value!
    if _bbox >= 100.0:
        for _fk_cap in ("1f", "2f"):
            if str(sources.get(f"{_fk_cap}_area") or "").startswith("Printed Area Table"):
                continue
            _fobj = (confirmed.get("floors") or {}).get(_fk_cap)
            if isinstance(_fobj, dict) and not _fobj.get("is_stair_room"):
                _fa_val = float(_fobj.get("area") or 0.0)
                if _fa_val > _bbox * 1.15:
                    _clamped_fa = round(_bbox * 0.90, 2)
                    _fobj["area"] = _clamped_fa
                    field_warnings[f"{_fk_cap}_area"] = (
                        f"{_fk_cap.upper()} area ({_fa_val:.1f} m²) exceeded building footprint ({_bbox:.0f} m²) — "
                        f"clamped to {_clamped_fa:.1f} m²; please verify."
                    )

    # Physical guard for Plot Area: UAE site plans often print SQ.FT (e.g. 3,000-10,000 sq.ft = 280-930 m²).
    # Trigger whenever plot_area > 2200 and exceeds 9× gf_area (impossible in m² for a villa, exact signature of sq.ft!).
    _pa = float(confirmed.get("plot_area") or 0.0)
    _ga_ref = float(confirmed.get("gf_area") or 0.0)
    if _pa > 2200.0 and _ga_ref > 0 and (_pa / _ga_ref) > 9.0 and sources.get("plot_area") != "User Verified":
        confirmed["plot_area"] = round(_pa / 10.7639, 2)
        sources["plot_area"] = "AI OCR (Converted sq.ft → m²)"

    # Physical guard for Roof Perimeter (Parapet):
    # 1. Reject stairhead-only stubs (< 42 m and < 58% of outer perimeter).
    # 2. Reject doubled/over-counted roof perimeters (> 1.65 × outer building perimeter, e.g. summing inner + outer faces!).
    _rp_cur = float(confirmed.get("roof_perimeter") or 0.0)
    _ep_cur = float(confirmed.get("ext_perimeter") or 0.0)
    _f1_ep_cur = float((confirmed.get("floors") or {}).get("1f", {}).get("ext_perimeter") or 0.0)
    _bbox_perim = (2.0 * (_ll + _lw)) if (_ll > 5.0 and _lw > 5.0 and _bbox > 0) else 0.0
    _roof_anchor_perim = max(_ep_cur, _f1_ep_cur, _bbox_perim)
    _rs_final = float(confirmed.get("roof_slab_area") or 0.0)
    if _roof_anchor_perim > 15.0 and sources.get("roof_perimeter") != "User Verified":
        _looks_like_stairhead_stub = (_rp_cur > 0.0 and _rp_cur < 42.0 and _rp_cur < (_roof_anchor_perim * 0.58))
        _looks_doubled_roof_perim = (_rp_cur > (_roof_anchor_perim * 1.35))
        _looks_truncated_roof_perim = (
            _rp_cur > 0.0
            and _rp_cur < (_roof_anchor_perim * 0.90)
            and _upper_floor_ref >= 80.0
            and _rs_final >= (_upper_floor_ref * 0.85)
        )
        if _rp_cur <= 0.0 or _looks_like_stairhead_stub or _looks_doubled_roof_perim or _looks_truncated_roof_perim:
            confirmed["roof_perimeter"] = round(_roof_anchor_perim, 2)
            sources["roof_perimeter"] = (
                "Outer Roof Guard (Rejected Doubled Perimeter)" if _looks_doubled_roof_perim
                else ("Outer Roof Guard (Rejected Stairhead Stub)" if _looks_like_stairhead_stub else "Outer Roof Guard (Matched Building Perimeter)")
            )
            field_warnings["roof_perimeter"] = (
                f"Extracted roof perimeter ({_rp_cur:.1f} m) exceeded 1.65× building perimeter ({_roof_anchor_perim:.1f} m — likely double-counted) — matched to {_roof_anchor_perim:.1f} m; please verify."
                if _looks_doubled_roof_perim
                else (
                    f"Extracted roof perimeter ({_rp_cur:.1f} m) looked like a stairhead stub — matched to outer building perimeter ({_roof_anchor_perim:.1f} m); please verify."
                    if _looks_like_stairhead_stub
                    else f"Roof parapet perimeter not extracted — matched to outer building perimeter ({_roof_anchor_perim:.1f} m); please verify."
                )
            )

    # Physical guard for Total Villa Height: a G+1 or G+2 villa can NEVER have total_villa_height = 3.45m
    # (that's ONE floor height misread as the entire building height!).
    _fl_dict = confirmed.get("floors") or {}
    _floor_cnt = max(
        len([k for k in ("gf", "1f", "2f") if k in _fl_dict and not (_fl_dict.get(k) or {}).get("is_stair_room")]),
        int(state_data.get("num_floors") or 1),
    )
    _cur_vh = float(confirmed.get("total_villa_height") or 0.0)
    _vh_too_low = (_floor_cnt >= 2 and _cur_vh > 0 and _cur_vh < (_floor_cnt * 2.7))
    if (_cur_vh <= 0.0 or _vh_too_low) and sources.get("total_villa_height") != "User Verified":
        total_h = 0.0
        if "gf" in _fl_dict or float(confirmed.get("gf_area") or 0) > 0:
            total_h += float(confirmed.get("gf_height") or 4.0)
        if "1f" in _fl_dict or _floor_cnt >= 2:
            total_h += float(confirmed.get("f1_height") or 4.0)
        if "2f" in _fl_dict or _floor_cnt >= 3:
            total_h += float(confirmed.get("f2_height") or 4.0)
        if total_h > 0:
            confirmed["total_villa_height"] = round(total_h, 2)
            sources["total_villa_height"] = (
                "Floor-Sum Guard (Fixed Single-Floor Read)" if _vh_too_low else "Math Fallback (Sum of Floors)"
            )
    elif _cur_vh > 0.0 and sources.get("total_villa_height") != "User Verified":
        # Upper vertical consistency guard: when NO upper roof/stair-room/penthouse floor exists
        # above the main roof, continuous facade height to main parapet top must be consistent with
        # (roof_ffl - ngl + parapet_height) or (plinth_rise + sum(floor_heights) + parapet_height).
        # Prevents stale CAD top-of-parapet typos or localized architectural feature peaks from
        # inflating external plaster across the entire perimeter.
        _has_roof_struct = (
            float((_fl_dict.get("roof") or {}).get("area") or 0.0) > 12.0
            or bool(confirmed.get("columns_roof"))
            or any(
                bool((_fl_dict.get(k) or {}).get("is_stair_room"))
                for k in ("1f", "2f", "roof")
            )
        )
        if not _has_roof_struct:
            _exp_roof_ffl = 0.0
            _exp_ngl = 0.0
            for _pg in ext_res.values():
                if not isinstance(_pg, dict) or not _pg.get("_ok"):
                    continue
                if (_pg.get("detected_type") or _pg.get("drawing_type")) in ("sections", "elevations"):
                    _rffl = float(_pg.get("roof_ffl_m") or 0.0)
                    if 5.0 <= _rffl <= 20.0 and _exp_roof_ffl <= 0.0:
                        _exp_roof_ffl = _rffl
                        _exp_ngl = float(_pg.get("ngl_level") or _pg.get("ngl_m") or 0.0)
            _par_h_chk = float(confirmed.get("parapet_height") or 0.0)
            if _exp_roof_ffl > 0.0 and 0.5 <= _par_h_chk <= 2.2:
                _expected_top = (_exp_roof_ffl - _exp_ngl) + _par_h_chk
                if _cur_vh > (_expected_top + 0.55):
                    confirmed["total_villa_height"] = round(_expected_top, 2)
                    sources["total_villa_height"] = "Vertical Consistency Guard (Roof FFL + Parapet)"
                    field_warnings["total_villa_height"] = (
                        f"Extracted total height ({_cur_vh:.2f} m) exceeded Roof FFL + Parapet "
                        f"({_expected_top:.2f} m) with no roof stair-room — reconciled to {_expected_top:.2f} m."
                    )

    # Roof screed/waterproofing buildup (Roof FFL - Structural Roof SSL):
    # Parapet blockwork sits directly on the structural roof slab (SSL), while architectural
    # sections print parapet height above finished roof level (FFL). When both printed levels
    # exist and differ by 50–300 mm, propagate the exact buildup so parapet blockwork covers SSL->coping.
    _str_sg_meta = state_data.get("_str_subgrade") or {}
    _roof_ssl_cands = list(_str_sg_meta.get("roof_ssl_candidates_m") or [])
    _roof_ffl_ref = 0.0
    for _pg in ext_res.values():
        if not isinstance(_pg, dict) or not _pg.get("_ok"):
            continue
        _dt = _pg.get("detected_type") or _pg.get("drawing_type")
        if _dt in ("sections", "elevations") and _roof_ffl_ref <= 0.0:
            _rf = float(_pg.get("roof_ffl_m") or 0.0)
            if 5.0 <= _rf <= 20.0:
                _roof_ffl_ref = _rf
        elif _dt == "roof_slab" and _pg.get("roof_ssl_candidates_m"):
            _roof_ssl_cands.extend(_pg["roof_ssl_candidates_m"])
    if _roof_ffl_ref > 0.0 and _roof_ssl_cands:
        _valid_buildups = [
            round(_roof_ffl_ref - float(_ssl), 3)
            for _ssl in _roof_ssl_cands
            if 0.05 <= (_roof_ffl_ref - float(_ssl)) <= 0.30
        ]
        if _valid_buildups:
            confirmed["roof_screed_buildup_m"] = min(_valid_buildups)

    # Physical guard for Total Window Area vs Gross Facade Area:
    # A residential villa's glazing cannot exceed 55% of its total gross external facade;
    # prevents a misread 7.77m level tag from dragging External Plaster to 0.
    if not win_user_edited and _ep_cur > 0 and float(confirmed.get("total_villa_height") or 0) > 0:
        _gross_facade = _ep_cur * (float(confirmed["total_villa_height"]) + 1.2)
        _cur_win_a = float((confirmed.get("openings") or {}).get("totals", {}).get("window_area") or 0.0)
        if _gross_facade > 0 and _cur_win_a > (_gross_facade * 0.55):
            _capped_win = round(_gross_facade * 0.40, 2)
            confirmed["openings"]["totals"]["window_area"] = _capped_win
            confirmed["openings"]["totals"]["window_area_is_estimated"] = True
            confirmed["total_windows_area"] = _capped_win
            sources["window_area"] = "Facade-Ratio Guard (Capped Over-Read)"

    # Advanced CV Extractor & QS Heuristics Fallbacks
    
    # 1. Plot area & validated compound wall (Fix #3):
    # - Deduplicate across sheets (setting_out authoritative over ground_floor_plan — never sum!).
    # - Validate AI-read compound_length against plot perimeter 2*(L+W): a boundary wall around a
    #   plot cannot exceed 2*(L+W) (rejects double-counting across setting-out sheets or faces!).
    # - If missing, derive 2*(L+W) - gate_w ONLY when plot dimensions are real and no existing
    #   neighbor walls are marked, flagged clearly for Step 4 verification!
    _so_has_neighbor_excl = False
    _so_from_bw_sheet = False
    _so_gate_w = 0.0
    _so_pl_best, _so_pw_best = 0.0, 0.0
    for page_key, page in ext_res.items():
        if page.get("drawing_type") == "setting_out" or page.get("detected_type") == "setting_out":
            pl = float(page.get("plot_length") or page.get("plot_length_m") or 0.0)
            pw = float(page.get("plot_width") or page.get("plot_width_m") or 0.0)
            gate_w = float(page.get("gate_opening_width_m") or 0.0)
            if 0.0 < gate_w <= 12.0 and gate_w > _so_gate_w:
                _so_gate_w = gate_w
            if page.get("has_existing_neighbor_walls"):
                _so_has_neighbor_excl = True
            if page.get("_from_boundary_wall_sheet"):
                _so_from_bw_sheet = True
            if pl > 5.0 and pw > 5.0 and (pl * pw) > (_so_pl_best * _so_pw_best):
                _so_pl_best, _so_pw_best = pl, pw

    if (not confirmed.get("plot_area") or confirmed.get("plot_area") == 0.0) and _so_pl_best > 5.0 and _so_pw_best > 5.0:
        confirmed["plot_area"] = round(_so_pl_best * _so_pw_best, 2)
        sources["plot_area"] = "Setting Out Plot Dimensions"

    if _so_pl_best > 5.0 and _so_pw_best > 5.0:
        plot_perim = round(2.0 * (_so_pl_best + _so_pw_best), 2)
        cur_cl = float(confirmed.get("compound_length") or 0.0)
        # In UAE villa BOQs, compound wall is measured overall along the plot boundary perimeter
        # (unless an explicit EXISTING BOUNDARY WALL excludes sides, or a dedicated Boundary Wall
        # Layout sheet explicitly measured the exact new wall sides!).
        if cur_cl > plot_perim * 1.05 and sources.get("compound_length") != "User Verified":
            confirmed["compound_length"] = plot_perim
            confirmed["compound_length_is_estimated"] = True
            sources["compound_length"] = "Capped vs Plot Perimeter (Verify)"
            field_warnings["compound_length"] = (
                f"Extracted compound wall ({cur_cl:.1f} m) exceeded plot perimeter 2×({_so_pl_best:.1f}+{_so_pw_best:.1f}) = {plot_perim:.1f} m "
                f"(likely double-counted) — capped to {plot_perim:.1f} m; please verify."
            )
        elif (cur_cl <= 0.0 or (cur_cl < plot_perim * 0.88 and not _so_has_neighbor_excl and not _so_from_bw_sheet)) and not _so_has_neighbor_excl and not _so_from_bw_sheet and sources.get("compound_length") != "User Verified":
            if plot_perim > 10.0:
                confirmed["compound_length"] = plot_perim
                confirmed["compound_length_is_estimated"] = True
                sources["compound_length"] = "Plot Boundary Perimeter (Verify)"
                field_warnings["compound_length"] = (
                    f"Compound wall length derived from drawn plot boundary 2×({_so_pl_best:.1f}+{_so_pw_best:.1f}) = {plot_perim:.1f} m "
                    f"— verify if any side is an existing neighbor wall."
                )
    else:
        # Even when plot_length/width were not split out separately, validate compound_length against
        # plot_area geometry (a rectangular plot perimeter is ~4.0-4.3 * sqrt(plot_area)) so doubled reads
        # like 197 m on a 768 m² plot are caught cleanly!
        _pa_cw = float(confirmed.get("plot_area") or 0.0)
        cur_cl = float(confirmed.get("compound_length") or 0.0)
        if _pa_cw >= 150.0 and cur_cl > (4.65 * math.sqrt(_pa_cw)) and sources.get("compound_length") != "User Verified":
            _est_p = round(max(0.0, 4.05 * math.sqrt(_pa_cw) - _so_gate_w), 2)
            confirmed["compound_length"] = _est_p
            confirmed["compound_length_is_estimated"] = True
            sources["compound_length"] = "Capped vs Plot Area Geometry (Verify)"
            field_warnings["compound_length"] = (
                f"Extracted compound wall ({cur_cl:.1f} m) far exceeded plot perimeter for {_pa_cw:.0f} m² plot — "
                f"capped to {_est_p:.1f} m; please verify."
            )
    if not confirmed.get("compound_length") or confirmed.get("compound_length") == 0.0:
        confirmed["compound_length"] = 0.0
        confirmed["compound_length_is_estimated"] = True
        sources["compound_length"] = "missing"
        field_warnings["compound_length"] = "Compound / boundary wall length was not explicitly printed on the setting-out sheet — please enter actual length (m)."

    # 1.5 Auto-Scale Suspicious Floor Areas using CV
    gf_cv_area = 0
    gf_cv_perim = 0
    for page_key, page in ext_res.items():
        if page.get("drawing_type") == "ground_floor_plan" or page.get("detected_type") == "ground_floor_plan":
            gf_cv_area = page.get("cv_area_px", 0)
            gf_cv_perim = page.get("cv_perimeter_px", 0)
            break
            
    if gf_cv_area > 0 and confirmed.get("gf_area") and float(confirmed["gf_area"]) > 0:
        # Calculate sqm per pixel from the Ground Floor
        area_scale = float(confirmed["gf_area"]) / gf_cv_area
        perim_val = float(confirmed.get("ext_perimeter") or 0)
        perim_scale = perim_val / gf_cv_perim if gf_cv_perim > 0 and perim_val > 0 else math.sqrt(area_scale)
        
        for fk, dtype in [("1f", "first_floor_plan"), ("2f", "second_floor_plan"), ("roof", "roof_floor_plan")]:
            target_page = None
            for page_key, page in ext_res.items():
                if page.get("drawing_type") == dtype or page.get("detected_type") == dtype:
                    target_page = page
                    break
            
            if target_page and target_page.get("cv_area_px", 0) > 0:
                cv_area = target_page.get("cv_area_px")
                cv_perim = target_page.get("cv_perimeter_px", 0)
                
                # If CV area is significantly smaller than GF (< 75%), it's a partial floor / annex
                if cv_area < 0.75 * gf_cv_area:
                    if fk in confirmed.get("floors", {}):
                        f_area = float(confirmed["floors"][fk].get("area") or 0)
                        # If OCR hallucinated an area close to GF area
                        if f_area >= 0.75 * float(confirmed["gf_area"]):
                            confirmed["floors"][fk]["area"] = round(cv_area * area_scale, 2)
                            confirmed["floors"][fk]["ext_perimeter"] = round(cv_perim * perim_scale, 2)
                            confirmed["floors"][fk]["is_cv_scaled"] = True
                            sources[f"{fk}_area"] = "CV Auto-Scaled (Fixed OCR Hallucination)"

    # Ensure gf_area syncs back to floors["gf"]
    if confirmed.get("gf_area") and float(confirmed.get("gf_area")) > 0:
        if "gf" not in confirmed["floors"]:
            confirmed["floors"]["gf"] = {}
        if not confirmed["floors"]["gf"].get("area") or confirmed["floors"]["gf"].get("area") < 30.0:
            confirmed["floors"]["gf"]["area"] = confirmed["gf_area"]
            
    if confirmed.get("ext_perimeter") and float(confirmed.get("ext_perimeter")) > 0:
        if "gf" not in confirmed["floors"]:
            confirmed["floors"]["gf"] = {}
        if not confirmed["floors"]["gf"].get("ext_perimeter") or confirmed["floors"]["gf"].get("ext_perimeter") < 15.0:
            confirmed["floors"]["gf"]["ext_perimeter"] = confirmed["ext_perimeter"]

    if not confirmed.get("openings"):
        confirmed["openings"] = {"totals": {"door_count": 0, "window_area": 0.0}}
    
    # 2. Flag missing Doors instead of silently fabricating GF/25 counts
    if confirmed["openings"]["totals"].get("door_count", 0) == 0:
        confirmed["openings"]["totals"]["door_count_is_estimated"] = True
        sources["door_count"] = "Missing (Verify)"

    # 3. Flag missing Windows instead of silently fabricating 8% of GF area
    if confirmed["openings"]["totals"].get("window_area", 0.0) == 0.0:
        confirmed["openings"]["totals"]["window_area_is_estimated"] = True
        sources["window_area"] = "Missing (Verify)"

    # 4. Brutally honest sub-grade depths: NEVER silently inject 1.25m or 1.0m when missing from drawings!
    # Leave as None with source="missing" so Step 4 explicitly asks the QS to confirm them.
    for _sub_k in ("excavation_depth", "neck_column_height", "solid_block_height"):
        _sv = confirmed.get(_sub_k)
        if _sv is None or _sv == "" or (isinstance(_sv, (int, float)) and float(_sv) <= 0):
            if sources.get(_sub_k) != "User Verified":
                confirmed[_sub_k] = None
                sources[_sub_k] = "missing"
        elif _sub_k not in sources:
            sources[_sub_k] = "AI OCR"

    if "staircase_volume_per_level" not in confirmed or confirmed.get("staircase_volume_per_level") in (None, ""):
        confirmed["staircase_volume_per_level"] = 5.2
        sources["staircase_volume_per_level"] = "Eng. Standard (Default)"
    elif "staircase_volume_per_level" not in sources:
        sources["staircase_volume_per_level"] = "Eng. Standard (Default)"

    for _def_key, _def_val in (
        ("sog_thickness", 0.10),
        ("default_col_length", 0.60),
        ("default_col_width", 0.20),
    ):
        if _def_key not in confirmed or confirmed.get(_def_key) in (None, ""):
            confirmed[_def_key] = _def_val
            sources[_def_key] = "Eng. Standard (Default)"
        elif _def_key not in sources:
            sources[_def_key] = "Eng. Standard (Default)"
            
    # Flag missing Column Schedule instead of silently fabricating synthetic C1 rows
    if "column_schedule" not in confirmed.get("schedules", {}) or not confirmed["schedules"]["column_schedule"].get("columns"):
        sources["column_schedule"] = "Missing (Verify)"
            
    # ── Cross-floor wall correction ───────────────────────────────────────────
    # An upper floor can never carry materially more internal wall than the
    # ground floor of the same villa. When the AI over-reads a floor (the classic
    # "2nd floor = 3× ground" bug) we cap it to a sane multiple of GF and flag it.
    _walls = confirmed.get("walls") or {}
    _gf_wall = float((_walls.get("gf") or {}).get("internal_total_m") or 0.0)
    if _gf_wall > 0 and not confirmed.get("walls_user_verified"):
        _cap = _gf_wall * 1.5
        for _fk in ("1f", "2f"):
            _w = _walls.get(_fk) or {}
            _v = float(_w.get("internal_total_m") or 0.0)
            if _v > _cap:
                _scale = _cap / _v
                _w["internal_total_m"] = round(_cap, 2)
                for _k in ("internal_10cm_m", "internal_20cm_m"):
                    if _w.get(_k):
                        _w[_k] = round(float(_w[_k]) * _scale, 2)
                _walls[_fk] = _w
                sources[f"walls_{_fk}"] = f"Corrected (capped from {_v:.0f}m to {_cap:.0f}m vs GF)"
        confirmed["walls"] = _walls

    # ── Roof beams estimate ───────────────────────────────────────────────────
    # A roof slab always needs framing beams. If none were read, reuse the floor
    # below's beams as an estimate (flagged) so the BOQ isn't silently missing
    # roof beam concrete.
    _scheds = confirmed.get("schedules") or {}
    _roof = _scheds.get("roof_slab") or {}
    if float(_roof.get("slab_thickness_mm", 0) or 0) > 0 and not _roof.get("beams"):
        _src_beams = (_scheds.get("slab_2nd") or {}).get("beams") \
            or (_scheds.get("slab_1st") or {}).get("beams")
        if _src_beams:
            _roof["beams"] = [dict(b) for b in _src_beams]
            _roof["_beams_estimated"] = True
            _scheds["roof_slab"] = _roof
            confirmed["schedules"] = _scheds
            sources["roof_beams"] = "Estimated (copied from floor below — verify)"

    # ── Fix #7: Optional DXF CAD exact layer-based takeoff override ───────────
    dxf_data = state_data.get("dxf_takeoff") or {}
    if dxf_data.get("_ok"):
        if float(dxf_data.get("walls_20cm_m") or 0) > 0 and not confirmed.get("walls_user_verified"):
            confirmed["int_walls_20cm_m"] = float(dxf_data["walls_20cm_m"])
            sources["int_walls_20cm_m"] = "DXF CAD Layer (Exact)"
            if "gf" in (confirmed.get("walls") or {}):
                confirmed["walls"]["gf"]["internal_20cm_m"] = float(dxf_data["walls_20cm_m"])
        if float(dxf_data.get("walls_10cm_m") or 0) > 0 and not confirmed.get("walls_user_verified"):
            confirmed["int_walls_10cm_m"] = float(dxf_data["walls_10cm_m"])
            sources["int_walls_10cm_m"] = "DXF CAD Layer (Exact)"
            if "gf" in (confirmed.get("walls") or {}):
                confirmed["walls"]["gf"]["internal_10cm_m"] = float(dxf_data["walls_10cm_m"])
        if float(dxf_data.get("ext_perimeter_m") or 0) > 15.0 and sources.get("ext_perimeter") != "User Verified":
            confirmed["ext_perimeter"] = float(dxf_data["ext_perimeter_m"])
            sources["ext_perimeter"] = "DXF CAD Layer (Exact)"
        if float(dxf_data.get("tb_total_length_m") or 0) > 15.0:
            confirmed.setdefault("schedules", {}).setdefault("tie_beam", {})["tb_total_length"] = float(dxf_data["tb_total_length_m"])
            sources["tb_total_length"] = "DXF CAD Layer (Exact)"
        if float(dxf_data.get("compound_length_m") or 0) > 20.0 and sources.get("compound_length") != "User Verified":
            confirmed["compound_length"] = float(dxf_data["compound_length_m"])
            confirmed["compound_length_is_estimated"] = False
            sources["compound_length"] = "DXF CAD Layer (Exact)"
            field_warnings.pop("compound_length", None)

    # ── Fix #9 & Step 4 "95% Accuracy Gate": Transparency Policy + structured field_meta ──
    if confirmed.get("excavation_depth") is None or sources.get("excavation_depth") == "missing":
        field_warnings["excavation_depth"] = "Founding / excavation depth not printed in foundation sections — enter actual depth below NGL (m)."
    if confirmed.get("neck_column_height") is None or sources.get("neck_column_height") == "missing":
        field_warnings["neck_column_height"] = "Neck column height not printed in foundation sections — enter top-of-footing to bottom-of-tie-beam height (m)."
    if confirmed.get("solid_block_height") is None or sources.get("solid_block_height") == "missing":
        field_warnings["solid_block_height"] = "Sub-grade solid block height below tie beams not printed — please enter height (m)."
    if not float(confirmed.get("parapet_height") or 0):
        field_warnings["parapet_height"] = "Roof parapet height not printed on elevations/sections — enter actual parapet height (m) for parapet blockwork."
    if _wall_any_missing or sources.get("int_walls_20cm_m") in ("Missing (Verify)", "missing"):
        field_warnings["int_walls_20cm_m"] = "Internal 20cm wall length not readable on one or more floor plans — please verify."
        field_warnings["int_walls_10cm_m"] = "Internal 10cm wall length not readable on one or more floor plans — please verify."
    elif _wall_split_unverified and not confirmed.get("walls_user_verified"):
        field_warnings["int_walls_10cm_m"] = "Wall thickness (20cm vs 10cm) was not labelled on plans; all internal walls placed under 20cm — please confirm split."
        field_warnings["int_walls_20cm_m"] = "Wall thickness (20cm vs 10cm) was not labelled on plans — please confirm 20cm vs 10cm split."
    elif float(confirmed.get("int_walls_20cm_m") or 0) > 0 and float(confirmed.get("int_walls_10cm_m") or 0) == 0 and not confirmed.get("walls_user_verified"):
        field_warnings["int_walls_10cm_m"] = "No 10cm (100mm) partitions were labelled/detected on floor plans — verify if thin 10cm partitions exist."
    if not float(confirmed.get("plot_area") or 0):
        field_warnings["plot_area"] = "Plot area not found in Setting Out / Site Plan — please enter exact plot area (m²)."
    if confirmed.get("compound_length_is_estimated") or not float(confirmed.get("compound_length") or 0):
        field_warnings["compound_length"] = "Compound wall length not found in Setting Out plan — please verify."
    if (confirmed.get("openings") or {}).get("totals", {}).get("door_count_is_estimated"):
        field_warnings["door_count"] = "Door schedule missing/incomplete — please verify door counts."
    _win_tot_obj = (confirmed.get("openings") or {}).get("totals") or {}
    _win_cnt_final = int(_win_tot_obj.get("window_count") or len((confirmed.get("openings") or {}).get("windows") or []))
    _win_area_final = float(_win_tot_obj.get("window_area") or 0.0)
    if _win_cnt_final > 0 and _win_area_final <= 0.0:
        _win_tot_obj["window_area_is_estimated"] = True
        sources["window_area"] = "missing"
        field_warnings["window_area"] = f"{_win_cnt_final} windows were counted on the plans, but their W×H sizes were missing in the schedule — please enter total window area (m²)."
    elif _win_tot_obj.get("window_area_is_estimated"):
        field_warnings["window_area"] = "Window schedule missing/incomplete — please verify window area."
    elif (confirmed.get("openings") or {}).get("_zero_size_marks"):
        zmarks = ", ".join((confirmed.get("openings") or {}).get("_zero_size_marks")[:6])
        field_warnings["window_area"] = f"Zero dimension in schedule ({zmarks}) — please verify."
    if sources.get("column_schedule") == "Missing (Verify)":
        field_warnings["column_schedule"] = "Column schedule not extracted from drawings — please add columns in Schedules Editor."
    else:
        _c_rows = ((confirmed.get("schedules") or {}).get("column_schedule") or {}).get("columns") or []
        if len(_c_rows) >= 2 and all(
            max(int(c.get("count_gf") or 0), int(c.get("count_1f") or 0), int(c.get("count") or 0)) <= 1
            for c in _c_rows
        ) and float(confirmed.get("gf_area") or 0) >= 120:
            field_warnings["column_schedule"] = "Every column type shows count = 1 (Qty column may be missing in schedule) — please verify in Schedules Editor."
    if not float((confirmed.get("schedules") or {}).get("tie_beam", {}).get("tb_total_length") or 0):
        field_warnings["tb_total_length"] = "Tie-beam total length not directly measured from layout — will estimate from perimeter; please verify."
    if _low_conf_sheets:
        _lc_names = ", ".join(sorted({str(x.get("drawing_type") or x.get("sheet")) for x in _low_conf_sheets})[:4])
        field_warnings["low_confidence_model"] = (
            f"Some quantity sheets ({_lc_names}) fell back to a lite vision model due to API rate limits — please double-check their numbers."
        )

    # Structured per-field metadata for Step 4 "95% Accuracy Gate"
    _META_FIELDS = (
        "longest_length", "longest_width", "plot_area", "gf_area", "ext_perimeter",
        "roof_perimeter", "roof_slab_area", "compound_length", "total_villa_height",
        "parapet_height", "excavation_depth", "neck_column_height", "solid_block_height",
        "int_walls_20cm_m", "int_walls_10cm_m", "door_count", "window_area",
    )
    field_meta: dict[str, dict] = {}
    for _mk in _META_FIELDS:
        if _mk == "door_count":
            _mval = (confirmed.get("openings") or {}).get("totals", {}).get("door_count")
        elif _mk == "window_area":
            _mval = (confirmed.get("openings") or {}).get("totals", {}).get("window_area")
        else:
            _mval = confirmed.get(_mk)
        _msrc = str(sources.get(_mk) or "")
        _morig = _field_origin.get(_mk) or {}
        _mwarn = field_warnings.get(_mk)
        _is_user = (_msrc == "User Verified")
        _is_missing = (_mval is None) or (_msrc.lower() in ("missing", "missing (verify)", "missing (confirm)"))
        _is_low_model = bool(_morig.get("low_confidence_model"))
        _needs_conf = (not _is_user) and (_is_missing or bool(_mwarn) or _is_low_model or "Verify" in _msrc or "Confirm" in _msrc or "Estimated" in _msrc)
        if _is_user or "DXF" in _msrc:
            _mconf = "high"
        elif _is_missing:
            _mconf = "missing"
        elif _is_low_model or _mwarn or "Fallback" in _msrc or "Estimated" in _msrc:
            _mconf = "low"
        else:
            _mconf = "high"
        field_meta[_mk] = {
            "value": _mval,
            "confidence": _mconf,
            "source_sheet": _morig.get("source_sheet"),
            "model_used": _morig.get("model_used"),
            "needs_confirmation": bool(_needs_conf),
            "reason": _mwarn,
        }

    confirmed["field_meta"] = field_meta
    confirmed["low_confidence_sheets"] = _low_conf_sheets
    confirmed["field_warnings"] = field_warnings
    confirmed["sources"] = sources
    state_data["confirmed_auto_data"] = confirmed

@router.get("/review")
async def get_review_data(project_id: int, current_user: dict = Depends(get_current_user)):
    """Return Step 4 review state, structured field_meta, needs_confirmation list, and warnings."""
    df_state = safe_query(
        "SELECT current_step, state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s",
        (current_user["id"], project_id),
    )
    current_step = 4
    state_data = None
    if not df_state.empty and df_state.iloc[0]["state_data"]:
        state_data = json.loads(df_state.iloc[0]["state_data"])
        current_step = int(df_state.iloc[0]["current_step"] or 4)
    else:
        df_saved = safe_query(
            "SELECT current_step, state_data FROM qto_projects WHERE user_id=%s AND id=%s",
            (current_user["id"], project_id),
        )
        if not df_saved.empty and df_saved.iloc[0]["state_data"]:
            state_data = json.loads(df_saved.iloc[0]["state_data"])
            current_step = int(df_saved.iloc[0]["current_step"] or 4)

    if state_data is None:
        raise HTTPException(status_code=404, detail="Project review state not found.")

    if not state_data.get("confirmed_auto_data") or not (state_data.get("confirmed_auto_data") or {}).get("field_meta"):
        reconstruct_project_inputs(state_data)

    confirmed = state_data.get("confirmed_auto_data") or {}
    field_meta = confirmed.get("field_meta") or {}
    needs_confirmation = [
        k for k, meta in field_meta.items()
        if isinstance(meta, dict) and meta.get("needs_confirmation")
    ]
    return {
        "project_id": int(project_id),
        "current_step": current_step,
        "confirmed_auto_data": confirmed,
        "field_meta": field_meta,
        "needs_confirmation": needs_confirmation,
        "field_warnings": confirmed.get("field_warnings") or {},
        "sanity_warnings": state_data.get("sanity_warnings") or [],
    }


@router.post("/confirm")
async def confirm_data(req: ConfirmDataReq, current_user: dict = Depends(get_current_user)):
    df_state = safe_query("SELECT state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s", (current_user["id"], req.project_id))
    if df_state.empty:
        raise HTTPException(status_code=400, detail="No active project.")
        
    state_data = json.loads(df_state.iloc[0]["state_data"])
    old_confirmed = state_data.get("confirmed_auto_data") or {}
    old_sources = old_confirmed.get("sources") or {}
    old_openings = old_confirmed.get("openings") or {}
    old_totals = old_openings.get("totals") or {}
    
    confirmed = req.confirmed_data
    req_sources = dict(confirmed.get("sources") or {})
    # Clear is_estimated flags since they are confirmed/verified
    confirmed["compound_length_is_estimated"] = False
    if "openings" in confirmed and "totals" in confirmed["openings"]:
        req_totals = confirmed["openings"]["totals"]
        req_totals["door_count_is_estimated"] = False
        req_totals["window_area_is_estimated"] = False

        door_edited = (
            bool(req_totals.get("user_edited_door_count"))
            or old_openings.get("user_override_door_count") is not None
            or (req_sources.get("door_count") == "User Verified" and old_sources.get("door_count") != "User Verified")
            or (old_totals.get("door_count") is not None and req_totals.get("door_count") is not None and float(req_totals.get("door_count") or 0) != float(old_totals.get("door_count") or 0))
        )
        if door_edited and req_totals.get("door_count") is not None:
            door_val = int(float(req_totals.get("door_count") or 0))
            req_totals["user_edited_door_count"] = True
            confirmed["openings"]["user_override_door_count"] = door_val
            confirmed["total_doors_count"] = door_val

        win_edited = (
            bool(req_totals.get("user_edited_window_area"))
            or old_openings.get("user_override_window_area") is not None
            or (req_sources.get("window_area") == "User Verified" and old_sources.get("window_area") != "User Verified")
            or (old_totals.get("window_area") is not None and req_totals.get("window_area") is not None and abs(float(req_totals.get("window_area") or 0.0) - float(old_totals.get("window_area") or 0.0)) > 0.01)
        )
        if win_edited and req_totals.get("window_area") is not None:
            win_val = float(req_totals.get("window_area") or 0.0)
            req_totals["user_edited_window_area"] = True
            confirmed["openings"]["user_override_window_area"] = win_val
            confirmed["total_windows_area"] = win_val

    # Propagate user edits on flat internal wall lengths proportionally to per-floor confirmed["walls"]
    walls_edited_10 = (
        (req_sources.get("int_walls_10cm_m") == "User Verified" and old_sources.get("int_walls_10cm_m") != "User Verified")
        or (confirmed.get("int_walls_10cm_m") is not None and old_confirmed.get("int_walls_10cm_m") is not None and abs(float(confirmed.get("int_walls_10cm_m") or 0.0) - float(old_confirmed.get("int_walls_10cm_m") or 0.0)) > 0.01)
    )
    walls_edited_20 = (
        (req_sources.get("int_walls_20cm_m") == "User Verified" and old_sources.get("int_walls_20cm_m") != "User Verified")
        or (confirmed.get("int_walls_20cm_m") is not None and old_confirmed.get("int_walls_20cm_m") is not None and abs(float(confirmed.get("int_walls_20cm_m") or 0.0) - float(old_confirmed.get("int_walls_20cm_m") or 0.0)) > 0.01)
    )
    if walls_edited_10 or walls_edited_20 or old_confirmed.get("walls_user_verified"):
        confirmed["walls_user_verified"] = True
        _w_map = dict(confirmed.get("walls") or old_confirmed.get("walls") or {})
        _f_map = confirmed.get("floors") or old_confirmed.get("floors") or {}
        if not _w_map:
            _w_map = {"gf": {"internal_total_m": 0.0, "internal_10cm_m": 0.0, "internal_20cm_m": 0.0}}
        _active_fks = [fk for fk in _w_map if not (_f_map.get(fk) or {}).get("is_stair_room")] or list(_w_map.keys())
        if _active_fks:
            def _distribute(target_total: float, field_name: str):
                cur_vals = {fk: float((_w_map.get(fk) or {}).get(field_name) or 0.0) for fk in _active_fks}
                cur_sum = sum(cur_vals.values())
                if cur_sum > 0:
                    weights = {fk: cur_vals[fk] / cur_sum for fk in _active_fks}
                else:
                    area_vals = {fk: float((_f_map.get(fk) or {}).get("area") or 0.0) for fk in _active_fks}
                    area_sum = sum(area_vals.values())
                    if area_sum > 0:
                        weights = {fk: area_vals[fk] / area_sum for fk in _active_fks}
                    else:
                        weights = {fk: (1.0 if fk == _active_fks[0] else 0.0) for fk in _active_fks}
                for fk in _active_fks:
                    _w_map[fk] = dict(_w_map.get(fk) or {})
                    _w_map[fk][field_name] = round(target_total * weights[fk], 2)

            if walls_edited_10 and confirmed.get("int_walls_10cm_m") is not None:
                _distribute(float(confirmed.get("int_walls_10cm_m") or 0.0), "internal_10cm_m")
            if walls_edited_20 and confirmed.get("int_walls_20cm_m") is not None:
                _distribute(float(confirmed.get("int_walls_20cm_m") or 0.0), "internal_20cm_m")
            for fk in _active_fks:
                _w_map[fk] = dict(_w_map.get(fk) or {})
                _w_map[fk]["internal_total_m"] = round(
                    float(_w_map[fk].get("internal_10cm_m") or 0.0) + float(_w_map[fk].get("internal_20cm_m") or 0.0),
                    2,
                )
        confirmed["walls"] = _w_map
        
    # Mark ONLY fields actually edited by the user as "User Verified" (NEVER stamp untouched AI/default fields!)
    sources = dict(old_sources)
    sources.update({k: v for k, v in req_sources.items() if v != "User Verified" or old_sources.get(k) == "User Verified"})
    for k in ["longest_length", "longest_width", "plot_area", "gf_area", "ext_perimeter", "total_villa_height", "roof_perimeter", "roof_slab_area", "compound_length", "excavation_depth", "neck_column_height", "solid_block_height", "staircase_volume_per_level", "sog_thickness", "default_col_length", "default_col_width", "int_walls_10cm_m", "int_walls_20cm_m"]:
        if k in confirmed:
            old_v = old_confirmed.get(k)
            new_v = confirmed.get(k)
            if old_v is None:
                # NEVER stamp "User Verified" on an untouched None/empty field!
                # Only mark changed if the user explicitly supplied a real non-empty value.
                try:
                    changed = (new_v not in (None, "")) and float(new_v) > 0.0
                except (TypeError, ValueError):
                    changed = new_v not in (None, "")
            elif new_v in (None, ""):
                changed = False
            else:
                try:
                    changed = abs(float(new_v) - float(old_v)) > 1e-4
                except (TypeError, ValueError):
                    changed = new_v != old_v
            if changed or old_sources.get(k) == "User Verified":
                sources[k] = "User Verified"
            elif k not in sources:
                sources[k] = old_sources.get(k) or ("missing" if new_v in (None, "") else "AI OCR")
    if "openings" in confirmed and "totals" in confirmed["openings"]:
        if door_edited or old_sources.get("door_count") == "User Verified":
            sources["door_count"] = "User Verified"
        if win_edited or old_sources.get("window_area") == "User Verified":
            sources["window_area"] = "User Verified"
    confirmed["sources"] = sources
    
    state_data["project_id"] = int(req.project_id)
    if not state_data.get("project_name") or state_data.get("project_name") == "Villa Project":
        try:
            df_p = safe_query("SELECT name FROM qto_projects WHERE id=%s AND user_id=%s", (req.project_id, current_user["id"]))
            if not df_p.empty and df_p.iloc[0]["name"]:
                state_data["project_name"] = str(df_p.iloc[0]["name"])
        except Exception:
            pass
    state_data["confirmed_auto_data"] = confirmed
    
    # Heal and reconstruct missing fields from extraction_results
    reconstruct_project_inputs(state_data)
    
    state_data["current_step"] = 5
    state_json = json.dumps(state_data, ensure_ascii=False, default=str)
    safe_execute(
        "UPDATE qto_active_projects SET current_step=5, state_data=%s WHERE user_id=%s AND project_id=%s",
        (state_json, current_user["id"], req.project_id)
    )
    return {"message": "Data confirmation saved."}
