"""
THE bridge — _project_data.json  →  final BOQ DataFrame.

This is the single connection that ties the whole pipeline together:

    _master_extractor.py  →  _project_data.json
        →  (reviewed & APPROVED by the user in Schedule Review)
        →  THIS MODULE  →  calculate_item()  →  BOQ DataFrame  →  Excel

Before this module existed, the BOQ tab built its table from a *different*
in-session source (`confirmed_auto_data`) and never read the JSON the user
actually approved — so a CLI-extracted, JSON-approved project produced an
all-zero BOQ silently.

Design rules
------------
1. SINGLE SOURCE OF TRUTH:   everything is computed from _project_data.json.
2. CORRECT KEYS:             emits the EXACT input keys calculate_item() reads
                             (verified against engine/item_calculator.py).
3. NO SILENT ZEROS:          any item whose required input is missing from the
                             drawings is reported in `needs_input` instead of
                             quietly returning 0 — that becomes the user's
                             "confirm only what's needed" list.
"""
import os, json
from typing import Optional
import pandas as pd

from engine.item_calculator    import calculate_item
from engine.item_detection_map import DRAWING_ITEMS_MAP

def safe_float(v):
    try: return float(str(v).strip() or 0.0)
    except Exception: return 0.0

def safe_int(v):
    try: return int(float(str(v).strip() or 0))
    except Exception: return 0

PROJECT_JSON = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                            "_project_data.json")


# ══════════════════════════════════════════════════════════════════════════════
# 1.  Schedule converters — produce EXACTLY the keys calculate_item() reads
# ══════════════════════════════════════════════════════════════════════════════

def _footings(project: dict) -> list[dict]:
    """Footings → engine keys: length_m, width_m, depth_m, count."""
    foots = (project.get("schedules", {})
                    .get("foundation", {})
                    .get("footings", []))
    out = []
    for f in foots:
        # Support both meters-based keys (length/width/depth) and legacy millimeter keys (long_mm/short_mm/depth_mm)
        length_val = f.get("length") or f.get("length_m")
        if length_val is None:
            length_val = (f.get("long_mm") or f.get("length_mm") or 0) / 1000
            
        width_val = f.get("width") or f.get("width_m")
        if width_val is None:
            width_val = (f.get("short_mm") or f.get("width_mm") or 0) / 1000
            
        depth_val = f.get("depth") or f.get("depth_m")
        if depth_val is None:
            depth_val = (f.get("depth_mm") or 0) / 1000
            
        out.append({
            "mark":     str(f.get("mark") or f.get("type") or "").strip(),
            "length_m": _norm_footing_plan_m(length_val),
            "width_m":  _norm_footing_plan_m(width_val),
            "depth_m":  _norm_footing_depth_m(depth_val),
            "count":    safe_int(f.get("count")),
            "_count_source": f.get("count_source"),
        })

    # Structural Equilibrium Guard (every isolated/combined footing supports >= 1 column):
    # On outlined-vector sheets where PyMuPDF could NOT count marks (pure Vision OCR count),
    # Gemini sometimes adds +1 per schedule-table row, making total_footing_count >> total_columns.
    # When NO footing came from PyMuPDF text counting AND total_footing_count > base_cols * 1.15
    # (with >= 12 verified base columns), scale counts proportionally down to base_cols.
    _has_text_ftg = any(bool(f.get("_count_source")) for f in out)
    _ftg_tot = sum(f["count"] for f in out)
    if not _has_text_ftg and _ftg_tot > 0:
        _col_list = (project.get("schedules", {}).get("column_schedule", {}) or {}).get("columns") or []
        _base_cols = (
            sum(safe_int(c.get("count_neck")) for c in _col_list)
            or sum(safe_int(c.get("count_gf")) for c in _col_list)
            or sum(safe_int(c.get("count")) for c in _col_list)
        )
        if _base_cols >= 12 and _ftg_tot > (_base_cols * 1.15):
            _f_scale = _base_cols / float(_ftg_tot)
            for f in out:
                f["count"] = max(1, int(round(f["count"] * _f_scale)))
    for f in out:
        f.pop("_count_source", None)
    return out


_NECK_TYPICAL_W = 0.30   # m — typical neck-column plan size when no neck schedule
_NECK_TYPICAL_L = 0.40   # m
_TYPICAL_BEAM_SPAN_M = 4.5   # m — typical villa structural bay (column-to-column)


def _norm_struct_section_m(val: float, default: float = 0.0) -> float:
    """Normalize a concrete column/beam cross-section side to metres.
    Handles m (0.20..2.5), cm (15..150 -> /100), mm (>150 -> /1000),
    and AI-mis-divided cm/1000 (0.01..0.119 -> *10)."""
    v = safe_float(val)
    if v <= 0:
        return default
    if 0.01 <= v < 0.12:
        return round(v * 10.0, 4)
    if v > 150.0:
        return round(v / 1000.0, 4)
    if v >= 10.0:
        return round(v / 100.0, 4)
    return round(v, 4)


def _norm_footing_plan_m(val: float) -> float:
    """Normalize footing plan dimension (width/length) to metres (handles cm/mm/m & cm/1000)."""
    v = safe_float(val)
    if v <= 0:
        return 0.0
    if 0.05 <= v < 0.55:
        return round(v * 10.0, 4)
    if v > 600.0:
        return round(v / 1000.0, 4)
    if v >= 60.0:
        return round(v / 100.0, 4)
    return round(v, 4)


def _norm_footing_depth_m(val: float) -> float:
    """Normalize footing depth (thickness) to metres (handles cm/mm/m & cm/1000)."""
    v = safe_float(val)
    if v <= 0:
        return 0.0
    if 0.015 <= v < 0.15:
        return round(v * 10.0, 4)
    if v > 150.0:
        return round(v / 1000.0, 4)
    if v >= 15.0:
        return round(v / 100.0, 4)
    return round(v, 4)


def _neck_columns(project: dict) -> tuple[list[dict], bool]:
    """
    Neck columns sit between footing and tie beam.
    1. Prefer dedicated neck-column schedule (`count_neck` from UPTO TIE BEAM sheet).
    2. If only neck-only stub marks (NC/CN) returned from "neck" while main columns only
       carried `count_gf`, combine main `gf` columns + `neck`-only stubs (every villa
       column stands on a footing below the tie beam!).
    3. Else fall back to footing count × typical section.
    """
    import re as _re_nc
    neck_cols = _columns_for_floor(project, "neck")
    gf_cols = _columns_for_floor(project, "gf")
    if neck_cols:
        has_main_neck = any(
            not bool(_re_nc.match(r"^(?:NC|CN|NECK|C0)\d*[A-Z]?$", _re_nc.sub(r"[\s\-_./*#]+", "", str(c.get("mark") or "").upper())))
            for c in neck_cols
        )
        if has_main_neck or not gf_cols:
            return neck_cols, False
        # Merge main GF columns with neck-only stubs (avoid duplicating any mark)
        seen_mk = {str(c.get("mark") or "").upper() for c in gf_cols}
        merged = list(gf_cols) + [c for c in neck_cols if str(c.get("mark") or "").upper() not in seen_mk]
        return merged, False

    if gf_cols:
        return gf_cols, False
        
    out = []
    for f in _footings(project):
        out.append({
            "length_m": _NECK_TYPICAL_L,
            "width_m":  _NECK_TYPICAL_W,
            "count":    f["count"],
        })
    return out, True


def _tie_beam_dims(project: dict) -> tuple[float, float, float, bool]:
    """
    Returns (tb_width_m, tb_depth_m, tb_total_length_m, length_was_estimated).

    Tie-beam schedules carry width/depth/segment-count but almost never a
    total length, so length is taken from an explicit project field if the
    reviewer entered one, else estimated from the building geometry
    (external perimeter + internal walls of the ground floor).
    """
    tbs = (project.get("schedules", {})
                  .get("tie_beam", {})
                  .get("tie_beams", []))
    estimated = False

    # explicit reviewer value always wins
    explicit_len = project.get("tb_total_length") or 0.0
    
    # Try fetching flat top-level parameters or schedule parameters directly
    w = project.get("tb_width")
    d = project.get("tb_depth")
    total_len = explicit_len
    
    if w is None:
        w = project.get("schedules", {}).get("tie_beam", {}).get("tb_width")
    if d is None:
        d = project.get("schedules", {}).get("tie_beam", {}).get("tb_depth")
    if not total_len:
        total_len = project.get("schedules", {}).get("tie_beam", {}).get("tb_total_length") or 0.0

    if tbs:
        widths = [(t.get("width_mm") or 0) / 1000 for t in tbs]
        depths = [(t.get("depth_mm") or 0) / 1000 for t in tbs]
        measured_lens = [t.get("length_m") or 0.0 for t in tbs]
        have_measured = any(measured_lens)

        if have_measured and not explicit_len:
            tot_len = sum(measured_lens) or 1.0
            w = sum(wi * Li for wi, Li in zip(widths, measured_lens)) / tot_len
            d = sum(di * Li for di, Li in zip(depths, measured_lens)) / tot_len
            total_len = round(sum(measured_lens), 2)
            if not all(measured_lens):
                estimated = True
        else:
            counts = [t.get("count_segments") or 1 for t in tbs]
            tot_c  = sum(counts) or 1
            w = sum(x * c for x, c in zip(widths, counts)) / tot_c
            d = sum(x * c for x, c in zip(depths, counts)) / tot_c
            if not total_len:
                ext  = project.get("external_perimeter") or project.get("ext_perimeter") or 0.0
                intl = (project.get("walls", {}).get("gf", {}) or {}).get("internal_total_m") or 0.0
                total_len = round(ext + intl, 2)
                estimated = True
    else:
        if w is None: w = 0.20  # UAE standard residential villa tie beam sits under 200mm block wall
        if d is None: d = 0.60
        if not total_len:
            ext  = project.get("external_perimeter") or project.get("ext_perimeter") or 0.0
            intl = (project.get("walls", {}).get("gf", {}) or {}).get("internal_total_m") or 0.0
            total_len = round(ext + intl, 2)
            estimated = True

    return _norm_struct_section_m(w, 0.20), _norm_struct_section_m(d, 0.60), safe_float(total_len), estimated


def is_tie_beam_mark(mark: str) -> bool:
    """Return True for ground/tie/plinth beams (TB, GB, PB, T.B, G.B) that MUST be excluded
    from suspended slab beam schedules so they are never double-counted with Tie Beam concrete."""
    import re as _re_tb
    raw = str(mark or "").strip().upper()
    if not raw:
        return False
    compact = _re_tb.sub(r"[\s\-_./]+", "", raw)
    if any(tok in raw for tok in ("TIE BEAM", "GROUND BEAM", "PLINTH BEAM", "GRADE BEAM")):
        return True
    return bool(_re_tb.match(r"^(?:TB|GB|PB)\d*[A-Z]?$", compact))


def is_hidden_beam_mark(mark: str, beam_obj: dict | None = None) -> bool:
    """Return True for concealed/flat/hidden beams (HB, FB, RFB, HFB) whose concrete sits
    inside the slab thickness (already counted in slab_concrete = slab_area * slab_thickness).
    NOTE: NEVER classify `CB` (Cantilever Beam / Concrete Beam in UAE drawings) as hidden
    by prefix alone — only if its extracted total depth <= slab thickness!"""
    import re as _re_hb
    if isinstance(beam_obj, dict) and beam_obj.get("is_hidden") is True:
        return True
    raw = str(mark or "").strip().upper()
    if not raw:
        return False
    compact = _re_hb.sub(r"[\s\-_./]+", "", raw)
    if any(tok in raw for tok in ("HIDDEN", "CONCEALED", "FLAT BEAM")):
        return True
    return bool(_re_hb.match(r"^(?:HB|FB|RFB|HFB)\d+[A-Z]?$", compact))


def _slab_beams(project: dict, slab_key: str, floor_area: float, slab_thk_m: float = 0.25) -> tuple[list[dict], bool]:
    """
    Slab beams → engine keys: length_m, width_m, depth_m, count.
    - Strictly excludes ground/tie beams (TB/GB/PB).
    - Deduplicates by normalized mark within the floor.
    - Uses DROP depth below the slab (`total_depth - slab_thk_m`) because `item_calculator.py`
      calculates `slab_concrete = slab_area * slab_thickness` over the full floor area (avoiding
      double-counting the beam-slab intersection and concealed/hidden beams!).
    """
    alt_keys = {
        "slab_1f": ["slab_1st", "slab_1f"],
        "slab_2f": ["slab_2nd", "slab_2f"],
        "slab_roof": ["roof_slab", "slab_roof"]
    }
    keys_to_try = alt_keys.get(slab_key, [slab_key])
    
    beams = []
    for k in keys_to_try:
        beams = (project.get("schedules", {})
                        .get(k, {})
                        .get("beams", []))
        if beams:
            break

    if not beams:
        combined = (project.get("schedules", {}).get("beam_slab_schedule") or {}).get("beams") or []
        if combined:
            is_roof = slab_key == "slab_roof"
            roof_beams = [
                b for b in combined
                if str(b.get("level") or "").lower() in ("roof", "top_roof")
                or str(b.get("mark") or "").upper().startswith(("RB", "RFB"))
            ]
            floor_beams = [b for b in combined if b not in roof_beams]
            beams = (roof_beams or combined) if is_roof else (floor_beams or combined)

    # Strict tie-beam exclusion + deduplication by normalized mark within this floor
    from _pdf_utils import normalize_mark as _norm_beam_mk
    dedup_map: dict[str, dict] = {}
    unnamed_beams: list[dict] = []
    for b in beams:
        raw_mk = str(b.get("mark") or b.get("type") or "").strip()
        if is_tie_beam_mark(raw_mk):
            continue
        nmk = _norm_beam_mk(raw_mk) if raw_mk else ""
        if not nmk:
            unnamed_beams.append(dict(b))
            continue
        if nmk not in dedup_map:
            dedup_map[nmk] = dict(b)
        else:
            prev = dedup_map[nmk]
            prev_len = safe_float(prev.get("length") or prev.get("length_m"))
            new_len = safe_float(b.get("length") or b.get("length_m"))
            new_occ = safe_int(b.get("_vector_occurrences"))
            # Only let _vector_measured overwrite an existing multi-span length when it actually
            # measured >=2 spans OR the existing length is missing/smaller (prevents single-bay crush!).
            if b.get("_vector_measured") and new_len > 0 and (
                prev_len <= 0 or new_occ >= 2 or new_len >= prev_len * 0.65
            ):
                prev["length"] = b.get("length") or b.get("length_m")
                prev["_vector_measured"] = True
                if new_occ:
                    prev["_vector_occurrences"] = new_occ
            elif prev_len <= 0 and new_len > 0:
                prev["length"] = b.get("length") or b.get("length_m")
            for dk in ("width", "width_m", "width_mm", "depth", "depth_m", "depth_mm"):
                if not prev.get(dk) and b.get(dk):
                    prev[dk] = b[dk]
            dedup_map[nmk] = prev
    beams = list(dedup_map.values()) + unnamed_beams

    eff_slab_thk = max(0.15, safe_float(slab_thk_m) or 0.25)
    estimated = False
    out = []
    for b in beams:
        # Derive beam lengths from real printed/vector spans; NEVER double-multiply a total run length!
        raw_len = safe_float(b.get("length") or b.get("length_m") or 0.0)
        raw_cnt = safe_int(b.get("count"))
        if raw_len > 0:
            # A vector measurement that already summed >=2 occurrences has count implicit in total_len.
            # If a mark had only 1 vector-matched bay (or was AI-measured) with explicit count > 1,
            # multiply by raw_cnt so repeated single-bay marks aren't under-counted!
            _vec_multi = bool(b.get("_vector_measured")) and (safe_int(b.get("_vector_occurrences")) != 1)
            if raw_cnt > 1 and raw_len <= 7.0 and not _vec_multi:
                total_len = raw_len
                eff_count = raw_cnt
            else:
                total_len = raw_len
                eff_count = 1
        else:
            # Missing beam length — flag as estimated instead of silently multiplying assumed spans
            total_len = 0.0
            eff_count = 1
            estimated = True
                
        width_val = b.get("width") or b.get("width_m")
        if width_val is None:
            width_val = (b.get("width_mm") or 0) / 1000
            
        depth_val = b.get("depth") or b.get("depth_m")
        if depth_val is None:
            depth_val = (b.get("depth_mm") or 0) / 1000

        mk_str = str(b.get("mark") or b.get("type") or "").strip()
        w_m = _norm_struct_section_m(width_val)
        d_m = _norm_struct_section_m(depth_val)

        # Avoid double-counting slab-beam intersection with `slab_concrete = slab_area * slab_thickness`:
        # - Explicitly hidden/flat beams (HB/FB/RFB/HFB) OR any beam whose total depth <= slab_thk
        #   sit fully inside the slab -> skip (never skip dropped CB Cantilever/Concrete Beams!).
        # - Drop beams whose printed total depth > slab_thk -> use net drop depth below slab (`d_m - slab_thk`).
        if not b.get("depth_is_drop"):
            if is_hidden_beam_mark(mk_str, b) and (d_m <= eff_slab_thk + 0.02):
                continue
            if 0 < d_m <= eff_slab_thk + 0.005:
                continue
            if d_m > eff_slab_thk + 0.02:
                d_m = round(d_m - eff_slab_thk, 4)

        out.append({
            "mark":     mk_str,
            "length_m": safe_float(total_len),
            "width_m":  w_m,
            "depth_m":  d_m,
            "count":    eff_count,
        })
    return out, estimated


def _columns_for_floor(project: dict, floor_key: str) -> list[dict]:
    """
    Column schedule → engine keys: length_m, width_m, count (height inside engine).
    """
    scheds = project.get("schedules", {})
    cols = scheds.get("column_schedule", {}).get("columns", [])
    if not cols:
        cols = scheds.get("superstructure", {}).get("columns", [])
                   
    # Check if schedule uses explicit per-floor column counts vs a single generic 'count'
    has_per_floor = any(
        c.get(k) is not None
        for c in cols
        for k in ("count_neck", "count_gf", "count_1f", "count_2f", "count_roof")
    )
    total_counts_in_schedule = 0
    for c in cols:
        total_counts_in_schedule += (
            safe_int(c.get("count_neck")) + safe_int(c.get("count_gf"))
            + safe_int(c.get("count_1f")) + safe_int(c.get("count_2f"))
            + safe_int(c.get("count_roof")) + safe_int(c.get("count"))
        )
        
    fallback_count_per_col = 0
    if total_counts_in_schedule == 0 and len(cols) > 0:
        gf_area = safe_float(project.get("gf_area")) or 250.0
        total_needed = max(1, int(gf_area / 16)) # 1 col per 16 sqm
        fallback_count_per_col = max(1, total_needed // len(cols))
        
    default_len = safe_float(project.get("default_col_length")) or 0.60
    default_wid = safe_float(project.get("default_col_width")) or 0.20
    
    if len(cols) == 0:
        # Never invent synthetic columns when column_schedule is missing (flagged in needs_input!)
        return []

    out = []
    _struct_lvls = int(project.get("structural_levels") or project.get("num_floors") or 1)
    _has_any_2f = any(safe_int(x.get("count_2f")) > 0 for x in cols)
    _has_any_1f = any(safe_int(x.get("count_1f")) > 0 for x in cols)
    _has_any_gf = any(safe_int(x.get("count_gf")) > 0 for x in cols)
    import re as _re_col
    for c in cols:
        _mk_raw = str(c.get("mark") or c.get("type") or "").strip().upper()
        _mk_compact = _re_col.sub(r"[\s\-_./*#]+", "", _mk_raw)
        # Neck-only / porch / boundary stub columns (NC, CN, NECK, C0) sit below tie beams or
        # on external porch/compound walls — never include them in main villa superstructure columns!
        _is_neck_only = bool(_re_col.match(r"^(?:NC|CN|NECK|C0)\d*[A-Z]?$", _mk_compact)) or ("NECK" in _mk_raw)
        # Parapet / boundary-wall stiffener columns (SC, STIFFENER) are small 20×20cm non-structural stiffeners — never villa story columns!
        _is_stiffener = bool(_re_col.match(r"^SC\d*[A-Z]?$", _mk_compact)) or ("STIFFENER" in _mk_raw) or ("PARAPET" in _mk_raw)
        if _is_stiffener and floor_key in ("neck", "gf", "1f", "2f"):
            continue
        if _is_neck_only and floor_key in ("gf", "1f", "2f", "roof"):
            continue
        if has_per_floor:
            n = safe_int(c.get(f"count_{floor_key}"))
            # Structural Load-Path Invariant: a ground-floor column mark (non-planted) stands on
            # top of its foundation neck columns, so count_gf cannot exceed count_neck when both
            # were extracted from dedicated structural layouts (prevents GF schedule/callout double-count).
            _is_planted = bool(_re_col.match(r"^PC\d*[A-Z]?$", _mk_compact)) or ("PLANTED" in _mk_raw)
            _c_neck = safe_int(c.get("count_neck"))
            if floor_key == "gf" and not _is_planted and _c_neck > 0 and n > _c_neck:
                n = _c_neck
            # Neck-only marks (NC/CN) sometimes have their count stored under count_gf when read from a combined layout
            if floor_key == "neck" and _is_neck_only and n == 0:
                n = safe_int(c.get("count_gf")) or safe_int(c.get("count"))
            # If only count_neck was extracted (no superstructure sheets), fall back to count_neck for GF/1F
            if n == 0 and floor_key in ("gf", "1f", "2f"):
                has_super = _has_any_gf or _has_any_1f or _has_any_2f
                if not has_super and floor_key in ("gf", "1f"):
                    n = safe_int(c.get("count_neck"))
                elif floor_key == "1f" and not _has_any_1f and _has_any_gf and _struct_lvls >= 2:
                    # Multi-story villa with GF columns extracted but no separate 1F column sheet
                    n = safe_int(c.get("count_gf"))
                elif floor_key == "2f" and not _has_any_2f and _struct_lvls >= 3:
                    # G+2 villa with no separate 2F column sheet -> inherit from 1F or GF
                    n = safe_int(c.get("count_1f")) or safe_int(c.get("count_gf"))
        else:
            n = safe_int(c.get(f"count_{floor_key}")) or safe_int(c.get("count"))
            # A generic column schedule without explicit count_roof must NOT invent full-floor roof columns
            if floor_key == "roof" and c.get("count_roof") is None:
                n = 0
            
        if total_counts_in_schedule == 0:
            n = 0 if floor_key in ("neck", "roof") else fallback_count_per_col
            
        length_val = c.get("length_m") or c.get("length")
        if length_val is None:
            length_val = (c.get("depth_mm") or c.get("long_mm") or c.get("length_mm") or 0) / 1000
            
        width_val = c.get("width_m") or c.get("width")
        if width_val is None:
            width_val = (c.get("width_mm") or c.get("short_mm") or 0) / 1000
            
        # If dimensions are provided as strings like "200x600", "20x60", or "0.2x0.6"
        def parse_dim(v):
            if isinstance(v, str) and "x" in v.lower():
                parts = v.lower().split("x")
                try: return float(parts[0].strip()), float(parts[1].strip())
                except: pass
            return None, None
            
        l_x, w_x = parse_dim(length_val)
        if l_x is not None:
            length_val, width_val = max(l_x, w_x), min(l_x, w_x)
                
        l_x, w_x = parse_dim(width_val)
        if l_x is not None:
            length_val, width_val = max(l_x, w_x), min(l_x, w_x)

        length_f = _norm_struct_section_m(length_val, default_len)
        width_f  = _norm_struct_section_m(width_val, default_wid)
            
        n_int = safe_int(n)
        if n_int <= 0:
            continue
        out.append({
            "mark":     str(c.get("mark") or c.get("type") or "").strip(),
            "length_m": length_f,
            "width_m":  width_f,
            "count":    n_int,
        })
    return out


def _doors(project: dict) -> list[dict]:
    """
    Prefer explicit user override, then door schedule counts, else floor plan AI counts.
    """
    openings = project.get("openings", {})
    if openings.get("user_override_door_count") is not None:
        override_cnt = safe_int(openings.get("user_override_door_count"))
        return [{"count": override_cnt}] if override_cnt > 0 else []

    doors = openings.get("doors") or openings.get("doors_schedule") or []
    
    import re as _re_door
    sched_total = 0
    for d in doors:
        mark = str(d.get("mark") or d.get("type") or "").strip().upper()
        # Ignore bare arches (A1, A2, ARCH...) ONLY — NEVER skip Aluminum Doors (AD1, AD2, AL-D1)!
        if _re_door.match(r"^(?:ARCH\d*|A\d+)$", mark):
            continue
        sched_total += safe_int(d.get("count") or d.get("count_in_plans") or d.get("qty") or 1)
        
    plan_count = int(openings.get("totals", {}).get("door_count") or 0)
    # Type-Only Door Schedule Guard: when a schedule lists only door TYPES (every row has
    # count == 1 and no vector plan count_source), do not mistake N door types for N total doors
    # if the room-by-room floor plan count found strictly more doors!
    _valid_door_rows = [
        d for d in doors
        if not _re_door.match(r"^(?:ARCH\d*|A\d+)$", str(d.get("mark") or d.get("type") or "").strip().upper())
    ]
    _is_type_only_sched = (
        len(_valid_door_rows) >= 3
        and all(
            safe_int(d.get("count") or d.get("count_in_plans") or d.get("qty") or 1) == 1
            and not d.get("count_source")
            for d in _valid_door_rows
        )
    )
    _not_all_vec_src = bool(_valid_door_rows) and not all(bool(d.get("count_source")) for d in _valid_door_rows)
    if _not_all_vec_src and (_is_type_only_sched or sched_total < 12) and plan_count > sched_total:
        return [{"count": plan_count}]

    if sched_total > 0:
        return [{"count": sched_total}]

    if plan_count > 0:
        return [{"count": plan_count}]
    return []


def _opening_dim_to_m(val) -> float:
    """Coerce an opening dimension (width/height) safely to metres.
    UAE CAD/PDF schedules often provide mm (e.g., 1500 x 2400 mm = 1.5 x 2.4 m).
    Any single window dimension > 100.0 is treated as millimetres and divided by 1000."""
    v = safe_float(val)
    if v <= 0:
        return 0.0
    return round(v / 1000.0, 4) if v > 100.0 else v


def _windows(project: dict) -> list[dict]:
    """
    Prefer explicit user override, then window schedule, else floor plan AI area.
    """
    openings = project.get("openings", {})
    if openings.get("user_override_window_area") is not None:
        override_area = safe_float(openings.get("user_override_window_area"))
        return [{"width_m": 1.0, "height_m": override_area, "count": 1, "_is_area_override": True}] if override_area > 0 else []

    wins = openings.get("windows") or openings.get("windows_schedule") or []
    
    out = []
    for w in wins:
        if w.get("_is_area_override"):
            out.append({
                "width_m": safe_float(w.get("width_m") or 1.0),
                "height_m": safe_float(w.get("height_m") or 0.0),
                "count": safe_int(w.get("count") or 1),
                "_is_area_override": True,
            })
            continue
        if w.get("width_mm"):
            width_m  = safe_float(w["width_mm"]) / 1000.0
        else:
            width_m  = _opening_dim_to_m(w.get("width_m") or w.get("width"))
        if w.get("height_mm"):
            height_m = safe_float(w["height_mm"]) / 1000.0
        else:
            height_m = _opening_dim_to_m(w.get("height_m") or w.get("height") or w.get("length"))
        
        # Guard against swapping: if height is huge and width is small
        if width_m < 0.1 and height_m > 0.1: 
            pass # Keep as is, might be narrow window
            
        c = safe_int(w.get("count") or w.get("count_in_plans") or w.get("qty") or 1)
        out.append({
            "mark": str(w.get("mark") or w.get("type") or "").strip(),
            "width_m": width_m,
            "height_m": height_m,
            "count": c,
        })
        
    # Check if total calculated area from out is zero
    total_area_from_out = sum(w["width_m"] * w["height_m"] * w["count"] for w in out)
    
    if out and total_area_from_out > 0:
        return out
        
    plan_area = float(openings.get("totals", {}).get("window_area") or 0)
    if plan_area > 0:
        return [{"width_m": 1.0, "height_m": plan_area, "count": 1, "_is_area_override": True}]
    return []


# ══════════════════════════════════════════════════════════════════════════════
# 2.  Build base (project-wide) + per-floor input dicts
# ══════════════════════════════════════════════════════════════════════════════

def build_inputs(project: dict) -> tuple[dict, dict, dict]:
    """
    Returns (base, floors, meta).

      base   : project-wide inputs for calculate_item()
      floors : { 'gf': {...}, '1f': {...}, '2f': {...}, 'roof': {...} }
      meta   : { 'needs_input': [...], 'estimates': [...] }  for UI flagging
    """
    needs_input: list[str] = []
    estimates:   list[str] = []

    tb_w, tb_d, tb_len, tb_estimated = _tie_beam_dims(project)
    neck_cols_sched, nc_estimated = _neck_columns(project)
    
    if tb_estimated:
        estimates.append("tie_beam_total_length (estimated from perimeter + internal walls)")

    ext_perim = (project.get("external_perimeter")
                 or project.get("ext_perimeter") or 0.0)

    # gf_area: prefer explicit project field; fall back to gf floor area
    _gf_floor = project.get("floors", {}).get("gf", {}) or {}
    gf_area = (
        project.get("gf_area")
        or _gf_floor.get("area")
        or 0.0
    )

    # Rectangular Building Perimeter Invariant:
    # When a villa's ground floor occupies >= 88% of its outer bounding rectangle (LL × LW),
    # the building is a near-rectangle with minimal recesses, so its true outer perimeter
    # cannot exceed 2*(LL+LW) by more than ~6%.
    _LL_ep = safe_float(project.get("longest_length"))
    _LW_ep = safe_float(project.get("longest_width"))
    if _LL_ep >= 6.0 and _LW_ep >= 6.0 and gf_area >= 80.0 and ext_perim > 0.0:
        _rect_fill = gf_area / (_LL_ep * _LW_ep)
        _rect_perim = round(2.0 * (_LL_ep + _LW_ep), 2)
        if _rect_fill >= 0.88 and ext_perim > (_rect_perim * 1.06):
            ext_perim = _rect_perim

    # structural_levels: prefer explicit; fall back to count of floor keys
    _floor_keys = [k for k in project.get("floors", {}) if k in ("gf", "1f", "2f")]
    structural_levels = (
        project.get("structural_levels")
        or len(_floor_keys)
        or 1
    )

    base = {
        # plan dimensions
        "longest_length":    project.get("longest_length") or 0.0,
        "longest_width":     project.get("longest_width")  or 0.0,
        "gf_area":           gf_area,
        "plot_area":         project.get("plot_area")      or 0.0,
        "external_perimeter": ext_perim,
        "ext_perimeter":      ext_perim,
        "roof_perimeter":    project.get("roof_perimeter") or ext_perim,
        "roof_slab_area":    project.get("roof_slab_area") or 0.0,
        "compound_length":   project.get("compound_length") or 0.0,
        "total_villa_height": project.get("total_villa_height") or 0.0,
        "parapet_height":    project.get("parapet_height") if project.get("parapet_height") is not None else 0.0,
        "parapet_type":      project.get("parapet_type") or "block_with_rc_coping",
        "parapet_thickness": safe_float(project.get("parapet_thickness")) or 0.20,
        "parapet_rc_wall_length_m": safe_float(project.get("parapet_rc_wall_length_m")) or 0.0,
        "parapet_rc_wall_height_m": safe_float(project.get("parapet_rc_wall_height_m")) or 0.0,
        "parapet_rc_wall_section_area_m2": safe_float(project.get("parapet_rc_wall_section_area_m2")) or 0.0,
        "parapet_curb_length_m":    safe_float(project.get("parapet_curb_length_m")) or 0.0,
        "roof_screed_buildup_m":    safe_float(project.get("roof_screed_buildup_m")) or 0.0,
        "false_ceiling_height_m":   safe_float(project.get("false_ceiling_height_m")) or 0.0,
        "excavation_depth":  safe_float(project.get("excavation_depth")) if project.get("excavation_depth") is not None else 0.0,
        "neck_column_height": safe_float(project.get("neck_column_height")) if project.get("neck_column_height") is not None else 0.0,
        "solid_block_height": safe_float(project.get("solid_block_height")) if project.get("solid_block_height") is not None else 0.0,
        "pcc_thickness":     safe_float(project.get("pcc_thickness")) or 0.10,
        "road_base_thickness": safe_float(project.get("road_base_thickness")) if project.get("road_base_thickness") is not None else 0.25,
        "road_base_under_sog": bool(project.get("road_base_under_sog", False)),
        "road_base_included": bool(project.get("road_base_included", True)),
        "plinth_rise_m":     safe_float(project.get("plinth_rise_m")) or 0.0,
        "staircase_volume_per_level": project.get("staircase_volume_per_level") or 5.2,
        "sog_thickness":     safe_float(project.get("sog_thickness")) or 0.10,
        "structural_levels": structural_levels,
        # schedules (engine-correct keys)
        "foundations_schedule":  _footings(project),
        "neck_columns_schedule": neck_cols_sched,
        "tb_width":          tb_w,
        "tb_depth":          tb_d,
        "tb_total_length":   tb_len,
        "tb_sheet_ext_perimeter": safe_float(project.get("tb_sheet_ext_perimeter")) or 0.0,
        "strip_wall_footing_length_m": safe_float(project.get("strip_wall_footing_length_m")) or 0.0,
        "doors_schedule":    _doors(project),
        "windows_schedule":  _windows(project),
        "total_windows_area": (
            safe_float((project.get("openings") or {}).get("user_override_window_area"))
            if (project.get("openings") or {}).get("user_override_window_area") is not None
            else (project.get("total_windows_area") or (project.get("openings") or {}).get("totals", {}).get("window_area") or 0.0)
        ),
        "total_doors_count": (
            safe_int((project.get("openings") or {}).get("user_override_door_count"))
            if (project.get("openings") or {}).get("user_override_door_count") is not None
            else (project.get("total_doors_count") or (project.get("openings") or {}).get("totals", {}).get("door_count") or 0.0)
        ),
        "concrete_grade":    project.get("concrete_grade") or "C30/37",
        "block_thickness":   project.get("block_thickness") or "200mm",
    }

    # ── Guard: overall footprint (longest_length/width) over-read ─────────────
    # longest_length/longest_width are the building's overall bounding box. The
    # extractor sometimes latches onto the largest dimension line on the sheet —
    # a plot boundary, a setback/road chain, a scale bar — giving a box several
    # times the real footprint. That single mis-read then explodes EVERY item
    # derived from it: excavation = (L+2)(W+2)*depth, backfill, anti-termite
    # spray, and road-base sub-grade. The bounding box of a real floor of area A
    # is at worst ~1.4*A (an L-shaped plan); anything larger is a mis-read, so
    # scale both sides back to ~1.25*A keeping the detected aspect ratio. The
    # ground-floor area is the reliable anchor. General for every villa.
    _LL, _LW = base["longest_length"], base["longest_width"]
    _bbox_area = (_LL * _LW) if (_LL > 0 and _LW > 0) else 0.0
    _plot_cap = safe_float(base.get("plot_area"))
    _gf_exceeds_plot = bool(_plot_cap > 0 and gf_area > _plot_cap)
    # Physical geometry invariant: a floor polygon CANNOT exceed its own outer bounding box L * W!
    _gf_area_suspect = bool(_gf_exceeds_plot or (_bbox_area > 0 and gf_area > _bbox_area * 1.02))
    # Collect valid extracted slab/floor areas (>= 100 m², and <= plot_area when plot_area > 0)
    # so an invalid/under-read gf_area (< 100 m²) NEVER crushes valid structural slabs, and an
    # over-read area NEVER inflates gf_area above plot_area!
    _max_sane_area = min(_plot_cap, 1500.0) if _plot_cap >= 120.0 else 1500.0
    _valid_peer_slab_areas = [
        a for a in (
            safe_float((project.get("floors") or {}).get("1f", {}).get("area")),
            safe_float((project.get("floors") or {}).get("2f", {}).get("area")),
            safe_float((project.get("schedules") or {}).get("slab_1st", {}).get("slab_area")),
            safe_float((project.get("schedules") or {}).get("slab_2nd", {}).get("slab_area")),
            safe_float((project.get("schedules") or {}).get("roof_slab", {}).get("slab_area")),
            safe_float(base.get("roof_slab_area")),
        )
        if 100.0 <= a <= _max_sane_area
    ]
    if _gf_area_suspect:
        # Never let a misread gf_area (e.g. > plot_area or > 1.15 * bbox) overwrite valid 1F/Roof slab areas!
        _upper_cap = min(_bbox_area * 1.15, _max_sane_area) if _bbox_area > 0 else _max_sane_area
        _lower_cap = (0.40 * _bbox_area) if (_bbox_area > 0 and _bbox_area <= _max_sane_area * 1.25) else 100.0
        _valid_other_areas = [
            safe_float((project.get("floors") or {}).get(k, {}).get("area"))
            for k in ("1f", "2f")
            if _lower_cap <= safe_float((project.get("floors") or {}).get(k, {}).get("area")) <= _upper_cap
        ]
        if not _valid_other_areas:
            _valid_other_areas = [a for a in _valid_peer_slab_areas if _lower_cap <= a <= _upper_cap]
        if _valid_other_areas:
            _healed_gf = round(_valid_other_areas[0], 2)
        elif _bbox_area > 0 and (_bbox_area * 0.85) <= _max_sane_area:
            _healed_gf = round(_bbox_area * 0.85, 2)
        elif _plot_cap >= 120.0:
            _healed_gf = round(_plot_cap * 0.70, 2)
        else:
            _healed_gf = gf_area
        estimates.append(
            f"Ground floor area looked over-read ({round(gf_area)} m2 vs "
            f"{round(_plot_cap)} m2 plot / {round(_LL,1)}x{round(_LW,1)} m footprint) - "
            f"cross-checked to {_healed_gf} m2; please verify."
        )
        gf_area = _healed_gf
        base["gf_area"] = gf_area
        if isinstance((project.get("floors") or {}).get("gf"), dict):
            project["floors"]["gf"]["area"] = gf_area
    elif gf_area >= 100.0 and _LL > 0 and _LW > 0 and _bbox_area > max(gf_area * 2.2, 650.0):
        # Only shrink truly over-read plot/site-plan bounding boxes (> 2.2x gf_area AND > 650 m²);
        # NEVER shrink a valid villa structural bbox (e.g. 14.8 x 14.15 = 209 m² vs 132 m² gf_area)!
        _sc = (gf_area * 1.25 / _bbox_area) ** 0.5
        base["longest_length"] = round(_LL * _sc, 2)
        base["longest_width"]  = round(_LW * _sc, 2)
        estimates.append(
            f"Overall footprint looked over-read ({round(_LL)}x{round(_LW)} m = "
            f"{round(_bbox_area)} m2 vs a {round(gf_area)} m2 ground floor) - scaled to "
            f"{base['longest_length']}x{base['longest_width']} m so excavation / backfill "
            f"aren't inflated; confirm in review."
        )

    # ── Guard: roof-slab area over-read & stair-room / upper-roof distinction ─
    # NEVER cap valid extracted slab areas down to an invalid/under-read gf_area (< 100 m²)!
    _peer_anchor = max(_valid_peer_slab_areas) if _valid_peer_slab_areas else 0.0
    _footprint = max(gf_area, _peer_anchor) if (gf_area < 100.0 and _peer_anchor >= 100.0) else (gf_area or _peer_anchor or (base["longest_length"] * base["longest_width"]) or 0.0)
    if _footprint >= 100.0:
        # If roof_slab_area looks like a small stair-room / upper-roof slab (< 40% of main floor),
        # prefer a real main-roof candidate from roof_slab schedule or roof_floor_plan if extracted.
        if 0 < base["roof_slab_area"] < (_footprint * 0.40):
            _alt_roofs = [
                a for a in (
                    safe_float((project.get("schedules") or {}).get("roof_slab", {}).get("slab_area")),
                    safe_float((project.get("floors") or {}).get("roof", {}).get("area")),
                )
                if (_footprint * 0.40) <= a <= (_footprint * 1.25)
            ]
            if _alt_roofs:
                base["roof_slab_area"] = round(max(_alt_roofs), 2)
            else:
                estimates.append(
                    f"Roof slab area ({round(base['roof_slab_area'], 1)} m2) is < 40% of main floor "
                    f"({round(_footprint)} m2) — may be stair-room/upper-roof only; confirm main roof slab in Step 4."
                )
        _roof_cap = round(min(_footprint * 1.65, _max_sane_area), 2)
        if base["roof_slab_area"] > _roof_cap:
            _rs = base["roof_slab_area"]
            _alt_valid = [
                a for a in (
                    safe_float((project.get("schedules") or {}).get("roof_slab", {}).get("slab_area")),
                    safe_float((project.get("floors") or {}).get("roof", {}).get("area")),
                )
                if max(45.0, _footprint * 0.35) <= a <= _roof_cap
            ]
            base["roof_slab_area"] = round(max(_alt_valid), 2) if _alt_valid else _roof_cap
            estimates.append(
                f"Roof slab area looked over-read ({round(_rs)} m2 vs a ~{round(_footprint)} m2 "
                f"footprint / {_roof_cap} m2 cap) - adjusted to {base['roof_slab_area']} m2; confirm in review."
            )
        elif base["roof_slab_area"] <= 0:
            _f1_fb = safe_float((project.get("floors") or {}).get("1f", {}).get("area")) or safe_float((project.get("schedules") or {}).get("slab_1st", {}).get("slab_area"))
            _roof_fb = _f1_fb if 60.0 <= _f1_fb <= _roof_cap else _footprint
            base["roof_slab_area"] = round(_roof_fb, 2)
            estimates.append(
                f"Roof plan not detected - roof area estimated from the "
                f"{round(_roof_fb)} m2 uppermost floor; confirm in review."
            )
    elif _footprint > 0 and base["roof_slab_area"] <= 0:
        base["roof_slab_area"] = round(_footprint, 2)

    # ── Guard: tie-beam total length under-read (Structural Bay-Grid Geometry) ──
    # Tie beams run under the full external perimeter plus internal column grid lines
    # (typical UAE residential villa bay spacing ~4.8 m). Using actual L × W bay-grid
    # geometry prevents over-estimating small compact villas (~1.5x ep) while still
    # capturing dense multi-bay large villas (~2.2-2.4x ep).
    _ep = base["ext_perimeter"] or 0.0
    _tb_ll = base["longest_length"] or 0.0
    _tb_lw = base["longest_width"] or 0.0
    if _ep > 0 and _tb_ll >= 6.0 and _tb_lw >= 6.0:
        _int_grid_x = max(1, int(round(_tb_ll / 5.0)) - 1)
        _int_grid_y = max(1, int(round(_tb_lw / 5.0)) - 1)
        _grid_tb_est = round(
            min(max(_ep + (_int_grid_x * _tb_lw) + (_int_grid_y * _tb_ll), _ep * 1.45), _ep * 2.00),
            2,
        )
    else:
        _grid_tb_est = round(_ep * 2.0, 2) if _ep > 0 else 0.0
    _tb_sheet_ep = safe_float(project.get("tb_sheet_ext_perimeter")) or 0.0
    _tb_cap_ep = _tb_sheet_ep if (_ep > 0 and _tb_sheet_ep >= max(35.0, _ep * 0.84) and _tb_sheet_ep <= _ep) else _ep
    if _ep > 0 and base["tb_total_length"] < (_grid_tb_est * 0.85):
        if _grid_tb_est > base["tb_total_length"]:
            estimates.append(
                f"Tie-beam length looked under-read ({round(base['tb_total_length'])} m vs a "
                f"~{round(_ep)} m perimeter) - raised to {_grid_tb_est} m via bay-grid geometry; confirm in review."
            )
            base["tb_total_length"] = _grid_tb_est
    elif _tb_cap_ep > 0 and base["tb_total_length"] > (_tb_cap_ep * 2.18):
        _capped_tb = round(min(_grid_tb_est, _tb_cap_ep * 1.85), 2)
        estimates.append(
            f"Tie-beam length looked over-read ({round(base['tb_total_length'])} m vs a "
            f"~{round(_tb_cap_ep)} m perimeter) - capped to {_capped_tb} m via bay-grid geometry; confirm in review."
        )
        base["tb_total_length"] = _capped_tb

    if nc_estimated and base["foundations_schedule"]:
        estimates.append("neck columns (typical 0.30×0.40 m section × footing count)")
    if not base["foundations_schedule"]:
        needs_input.append("foundation schedule (no footings found)")
    if not base["longest_length"] or not base["longest_width"]:
        needs_input.append("building footprint longest_length / longest_width")
    if base["excavation_depth"] <= 0:
        needs_input.append("excavation_depth (not printed in foundation sections — confirm in Step 4)")
    if base["neck_column_height"] <= 0:
        needs_input.append("neck_column_height (not printed in foundation sections — confirm in Step 4)")
    if base["solid_block_height"] <= 0:
        needs_input.append("solid_block_height (not printed in foundation sections — confirm in Step 4)")
    if not (project.get("schedules", {}).get("column_schedule", {}).get("columns")):
        needs_input.append("column schedule (column concrete = 0 until provided)")

    # per-floor blocks
    floors: dict[str, dict] = {}
    proj_floors = project.get("floors", {})
    walls       = project.get("walls", {})
    heights     = {"gf": "gf_height", "1f": "f1_height", "2f": "f2_height"}
    slab_keys   = {"gf": None, "1f": "slab_1f", "2f": "slab_2f", "roof": "slab_roof"}

    total_area = sum((proj_floors.get(k, {}) or {}).get("area", 0.0) for k in ("gf", "1f", "2f"))
    if total_area == 0: total_area = 1.0

    _scheds_all = project.get("schedules", {}) or {}
    _col_list = (_scheds_all.get("column_schedule", {}) or {}).get("columns") or []
    _has_1f_struct = bool(
        _scheds_all.get("slab_1st") or _scheds_all.get("slab_1f")
        or any(safe_int(c.get("count_1f")) > 0 for c in _col_list)
    )
    _has_2f_struct = bool(
        _scheds_all.get("slab_2nd") or _scheds_all.get("slab_2f")
        or any(safe_int(c.get("count_2f")) > 0 for c in _col_list)
    )

    for fk in ("gf", "1f", "2f", "roof"):
        _in_proj_floors = fk in proj_floors
        if not _in_proj_floors and fk != "roof":
            if fk == "1f" and (structural_levels >= 2 or _has_1f_struct):
                pass  # Preserve 1st-floor structural context (slab_1st, beams, columns)
            elif fk == "2f" and (structural_levels >= 3 or _has_2f_struct):
                pass  # Preserve 2nd-floor structural context (slab_2nd, beams, columns)
            elif fk == "gf" and (gf_area > 0 or _footprint > 0):
                pass
            else:
                continue
        f = proj_floors.get(fk, {}) or {}
        w = walls.get(fk, {}) or {}
        # Roof slab_area MUST prefer the structural roof_slab area (base["roof_slab_area"]) over
        # an architectural roof_floor_plan stairhead room area (e.g. 24 m² vs 205 m² roof slab)!
        area = (base["roof_slab_area"] or f.get("area") or 0.0) if fk == "roof" else (f.get("area") or 0.0)

        # Fix #6a: Extract 1F / 2F area independently from its own floor plan or structural slab
        # sheet — NEVER silently copy gf_area into 1f.area when 1F or slab_1st has a real area!
        slab_key  = slab_keys[fk]
        _sched_slab_area = 0.0
        if slab_key:
            alt_keys = {"slab_1f": ["slab_1st", "slab_1f"], "slab_2f": ["slab_2nd", "slab_2f"], "slab_roof": ["roof_slab", "slab_roof"]}
            for k in alt_keys.get(slab_key, [slab_key]):
                sa = (project.get("schedules", {}).get(k, {}).get("slab_area"))
                if sa:
                    _sched_slab_area = safe_float(sa)
                    break
        if slab_key and area == 0.0 and _sched_slab_area > 0.0:
            area = _sched_slab_area

        # Clamp any over-read floor/roof slab area ONLY when it genuinely exceeds footprint ceiling (or plot_area).
        # Cantilevered roof slabs / canopies can span up to 1.65x GF enclosed area (still <= plot_area).
        _upper_mult = 1.65 if fk == "roof" else 1.35
        _floor_upper = min(_footprint * _upper_mult, _max_sane_area) if _footprint >= 100.0 else _max_sane_area
        if _footprint >= 100.0 and area > _floor_upper:
            _a = area
            if _sched_slab_area > 0 and _sched_slab_area <= _floor_upper:
                area = round(_sched_slab_area, 2)
            else:
                area = round(min(_footprint, _max_sane_area), 2)
            estimates.append(
                f"{fk}: floor/slab area over-read ({round(_a)} m2 vs a ~{round(_footprint)} m2 "
                f"footprint) - adjusted to {area} m2; confirm in review."
            )

        # Lower bound: if 1F area is partial (< 50% of GF) or missing (<= 0), prefer real structural
        # slab_1st / slab_2nd area (NEVER copy gf_area when structural slab area exists!).
        _min_floor_frac = 0.50 if fk == "1f" else 0.25
        if fk != "gf" and not f.get("is_stair_room") and _footprint > 0 and 0 <= area < _footprint * _min_floor_frac:
            _a = area
            if _sched_slab_area >= _footprint * _min_floor_frac and _sched_slab_area <= _floor_upper:
                area = round(_sched_slab_area, 2)
            elif area <= 0.0:
                area = round(_footprint * 0.95, 2)
                estimates.append(
                    f"ESTIMATED - {fk} floor/slab area missing "
                    f"(on a ~{round(_footprint)} m2 building) - set to {area} m2; please confirm or correct."
                )

        # Suspended slabs (1F/2F/roof): use ACTUAL extracted slab thickness from the drawing
        # (default 0.25 m ONLY when missing — never clamp a real 200mm or 220mm slab up to 250mm!).
        slab_thk  = 0.25
        actual_slab_thk = 0.22
        beams     = []
        if slab_key:
            alt_keys = {
                "slab_1f": ["slab_1st", "slab_1f"],
                "slab_2f": ["slab_2nd", "slab_2f"],
                "slab_roof": ["roof_slab", "slab_roof"]
            }
            keys_to_try = alt_keys.get(slab_key, [slab_key])
            for k in keys_to_try:
                thickness_mm = (project.get("schedules", {})
                                       .get(k, {})
                                       .get("slab_thickness_mm"))
                if thickness_mm:
                    actual_slab_thk = float(thickness_mm) / 1000
                    if 0.12 <= actual_slab_thk <= 0.45:
                        slab_thk = actual_slab_thk
                    break
            # Pass actual drawn slab thickness (clamped 0.14..0.28m) to beam drop-depth subtraction
            # so 200-280mm slabs deduct their real drawn depth from drop beams accurately!
            _beam_deduct_thk = min(max(actual_slab_thk, 0.14), 0.28)
            beams, beam_est = _slab_beams(project, slab_key, area, slab_thk_m=_beam_deduct_thk)
            if beam_est and beams:
                estimates.append(f"{slab_key} some beam lengths not measured — "
                                 f"fell back to count × typical bay (confirm in review)")

            # Sanity-bound beam lengths: UAE solid-slab villa drop-beam grids run ~0.95-1.38x external perimeter per floor
            _beam_perim_ref = max(ext_perim, safe_float(base.get("ext_perimeter")))
            _grid_cap = _beam_perim_ref * 1.38
            _beam_sum = sum(safe_float(b.get("length_m")) * max(1, safe_int(b.get("count") or 1)) for b in beams)
            if _grid_cap > 0 and _beam_sum > _grid_cap:
                _sc = _grid_cap / _beam_sum
                for b in beams:
                    b["length_m"] = round(safe_float(b.get("length_m")) * _sc, 2)
                estimates.append(
                    f"ESTIMATED - {slab_key} beam lengths looked over-read ({round(_beam_sum)} m vs a "
                    f"~{round(_grid_cap)} m grid limit) - scaled to fit; please confirm."
                )

        area_ratio = area / total_area if fk != "roof" else 0.0

        # Sanity-bound column volume: villa columns sit on the structural grid
        # (~1 per 12-16 m2) with sections up to ~0.3 m2, so column concrete per
        # floor is at most ~0.06 m3 per m2 of footprint. A schedule that yields
        # far more (a mis-read count, an oversized or double-counted section) is
        # scaled back to the grid limit and flagged as ESTIMATED. Clean schedules
        # (e.g. 12 cols x 0.6x0.2 = 5.8 m3 on a 368 m2 floor) stay untouched.
        # Roof floor_area is ONLY the enclosed penthouse/stair-room indoor area (never blown up
        # to the full open roof slab area, preventing Dry Flooring over-counts!).
        _raw_floor_area = safe_float(f.get("area")) if _in_proj_floors else 0.0
        _cols = _columns_for_floor(project, fk)
        _default_fh = 3.2 if fk == "roof" else 4.0
        _fh_col = project.get(heights.get(fk, ""), 0.0) or f.get("height") or _default_fh
        _col_xsec = sum(safe_float(c.get("length_m")) * safe_float(c.get("width_m"))
                        * safe_float(c.get("count")) for c in _cols)
        _col_vol = _col_xsec * _fh_col
        # Scale column cap generously (0.045 m3/m2 per metre of height -> ~0.18 m3/m2 on 4m Dubai villas)
        # and ONLY enforce when _footprint >= 100 m² so real schedules with dense/large columns
        # (e.g. 21-50 m³ total) are NEVER truncated down to a broken footprint!
        _col_cap = (_footprint or 0.0) * 0.045 * max(_fh_col, 3.0) if _footprint >= 100.0 else 0.0
        if _col_cap > 0 and _col_vol > _col_cap and _col_xsec > 0:
            _sc = _col_cap / _col_vol
            for c in _cols:
                c["count"] = round(safe_float(c.get("count")) * _sc, 2)
            estimates.append(
                f"ESTIMATED - {fk} columns looked over-read ({round(_col_vol)} m3 vs a "
                f"~{round(_col_cap)} m3 grid limit for a {round(_footprint)} m2 floor) - "
                f"scaled to fit; please confirm."
            )

        _walls_all = project.get("walls") or {}
        _has_per_floor_walls = bool(project.get("walls_user_verified")) or any(
            safe_float((_walls_all.get(_k) or {}).get("internal_10cm_m")) > 0
            or safe_float((_walls_all.get(_k) or {}).get("internal_20cm_m")) > 0
            or safe_float((_walls_all.get(_k) or {}).get("internal_total_m")) > 0
            for _k in ("gf", "1f", "2f")
        )
        _w10_fk = safe_float(w.get("internal_10cm_m"))
        _w20_fk = safe_float(w.get("internal_20cm_m"))
        _wtot_fk = safe_float(w.get("internal_total_m") or f.get("int_walls_length"))
        # Fix #2A plumbing: if per-floor internal_10cm_m is 0 but internal_total_m > internal_20cm_m
        # (or top-level int_walls_10cm_m > 0 while all per-floor 10cm are 0), recover it cleanly!
        if _w10_fk <= 0.0 and _wtot_fk > _w20_fk + 0.5 and _w20_fk > 0.0:
            _w10_fk = round(_wtot_fk - _w20_fk, 2)
        _any_floor_10cm = any(safe_float((_walls_all.get(_k) or {}).get("internal_10cm_m")) > 0 for _k in ("gf", "1f", "2f"))
        if _w10_fk <= 0.0 and not _any_floor_10cm and safe_float(project.get("int_walls_10cm_m")) > 0.0 and fk == "gf":
            _w10_fk = round(safe_float(project.get("int_walls_10cm_m")), 2)

        # Net Tileable Floor Area (POMI / NRM2): Gross BUA includes outer 20cm wall thickness +
        # internal partition footprint (~10-12% of BUA). Concrete slabs (`slab_area`) use Gross BUA,
        # while flooring tiles (`floor_area` -> `dry_floor`) cover ONLY net interior floor area!
        _ep_fk = (f.get("ext_perimeter") or ext_perim) if _in_proj_floors else 0.0
        # Sync rectangular perimeter cap onto GF & identical-perimeter upper floors too
        if _ep_fk > ext_perim * 1.06 and ext_perim > 0.0 and _LL_ep >= 6.0 and _LW_ep >= 6.0 and gf_area >= 80.0 and (gf_area / (_LL_ep * _LW_ep)) >= 0.88:
            _ep_fk = ext_perim
        # Independent Upper-Floor Setback Perimeter Scaling: if 1F/2F area is noticeably smaller
        # than GF (< 90%) yet its ext_perimeter was inherited/copied identical to GF, scale perimeter
        # geometrically by sqrt(area / gf_area) so recessed upper floors do not over-count ext_block.
        if (
            fk in ("1f", "2f")
            and _in_proj_floors
            and not f.get("is_stair_room")
            and gf_area >= 80.0
            and 40.0 <= area < (gf_area * 0.90)
            and ext_perim > 0.0
            and abs(_ep_fk - ext_perim) <= 0.5
        ):
            _ep_fk = round(ext_perim * ((area / gf_area) ** 0.5), 2)
        _gross_fa_fk = (_raw_floor_area if fk == "roof" else (area if _in_proj_floors else 0.0))
        _net_fa_fk = _gross_fa_fk
        if fk in ("gf", "1f", "2f") and _gross_fa_fk >= 80.0 and not f.get("is_stair_room"):
            # POMI/NRM2 Net Tileable Indoor Floor Area: deduct structural & masonry wall footprint,
            # outdoor balcony/terrace area (billed separately from indoor dry flooring), and
            # staircase footprint/void (~14 m²/floor on multi-story villas, billed as marble steps).
            _wall_fp_fk = (_ep_fk * 0.20) + (_w20_fk * 0.20) + (_w10_fk * 0.12)
            _wall_ded_fk = min(_wall_fp_fk, _gross_fa_fk * 0.15)
            _balc_ded_fk = safe_float(f.get("balcony_area")) if fk != "gf" else 0.0
            _stair_ded_fk = round(min(max(_gross_fa_fk * 0.075, 9.0), 16.0), 2) if (structural_levels >= 2 and _gross_fa_fk >= 100.0) else 0.0
            _tot_ded_fk = _wall_ded_fk + _balc_ded_fk + _stair_ded_fk
            if _tot_ded_fk > 0.0:
                _net_fa_fk = round(max(_gross_fa_fk - _tot_ded_fk, float(f.get("wet_area") or 0.0)), 2)

        # Clear Structural Floor Height (POMI / NRM2):
        # Per-floor columns, blockwork, internal plaster, and paint run from top of floor slab to
        # underside (soffit) of the overhead structural slab — NOT through the slab thickness!
        # (External facade plaster still uses full floor-to-floor `base["total_villa_height"]`.)
        _f2f_fh = project.get(heights.get(fk, ""), 0.0) or f.get("height") or _default_fh
        _clear_fh = _f2f_fh
        if fk in ("gf", "1f", "2f") and _f2f_fh >= 3.2:
            _above_keys = (
                ("slab_1st", "slab_1f") if fk == "gf"
                else (("slab_2nd", "slab_2f", "roof_slab", "slab_roof") if fk == "1f" else ("roof_slab", "slab_roof"))
            )
            _above_thk = 0.0
            for _ak in _above_keys:
                _tmm = (project.get("schedules", {}).get(_ak, {}) or {}).get("slab_thickness_mm")
                if _tmm:
                    _above_thk = float(_tmm) / 1000.0
                    break
            _above_thk = min(max(_above_thk or 0.24, 0.20), 0.35)
            _clear_fh = round(_f2f_fh - _above_thk, 2)

        # Compute real weighted average door opening area from extracted door schedule (clamped 1.95..2.65 m²)
        _d_area_sum, _d_cnt_sum = 0.0, 0
        for _drow in ((project.get("openings") or {}).get("doors") or []):
            _dw = safe_float(_drow.get("width_m") or 0)
            _dh = safe_float(_drow.get("height_m") or 0)
            _dc = safe_int(_drow.get("count") or 0)
            if 0.6 <= _dw <= 2.5 and 1.8 <= _dh <= 3.5 and _dc > 0:
                _d_area_sum += (_dw * _dh) * _dc
                _d_cnt_sum += _dc
        _avg_door_a = round(min(max(_d_area_sum / _d_cnt_sum, 1.95), 2.65), 2) if _d_cnt_sum > 0 else 2.15

        floors[fk] = {
            "floor_id":         fk,
            "is_ground_floor":  bool(f.get("is_ground_floor", fk == "gf")),
            "floor_area":       _net_fa_fk,
            "slab_area":        area,
            "slab_thickness":   slab_thk,
            "floor_height":     _clear_fh,
            "false_ceiling_height_m": safe_float(project.get("false_ceiling_height_m")) or 0.0,
            "ext_perimeter":    _ep_fk,
            "external_perimeter": _ep_fk,
            "int_walls_length": project.get("int_walls_length") if (fk == "gf" and not _has_per_floor_walls and project.get("int_walls_length") is not None) else _wtot_fk,
            "int_walls_10cm": project.get("int_walls_10cm_m") if (fk == "gf" and not _has_per_floor_walls and project.get("int_walls_10cm_m") is not None) else _w10_fk,
            "int_walls_20cm": project.get("int_walls_20cm_m") if (fk == "gf" and not _has_per_floor_walls and project.get("int_walls_20cm_m") is not None) else _w20_fk,
            "wet_area":         f.get("wet_area") or 0.0,
            "wet_perimeter":    f.get("wet_perimeter") or 0.0,
            "dry_perimeter":    f.get("dry_perimeter") or 0.0,
            "balcony_area":     f.get("balcony_area") or 0.0,
            "beams_schedule":   beams,
            "columns_schedule": _cols,
            "windows_deduction": base["total_windows_area"] * area_ratio,
            "doors_deduction_count": base["total_doors_count"] * area_ratio,
            "avg_door_area_m2": _avg_door_a,
        }

        # ── Euler Planar Wall-Conservation Lower Bound ─────────────────────
        # Planar graph identity: Sum(ALL interior space perimeters) == ext_perimeter + 2 * L_int.
        # Because `dry_perimeter + wet_perimeter` covers only extracted rooms (omitting corridors,
        # stairs, shafts), `(room_p - ep) / 2` is strictly a mathematical LOWER BOUND on internal
        # walls (NEVER an upper bound!). When AI wall segments clearly missed a wing/rooms
        # (`_split < 0.72 * _euler_m`), recover the missing run into 20cm main walls cleanly.
        _fa = floors[fk]["floor_area"] or 0.0
        if fk in ("gf", "1f", "2f") and _fa > 0 and not project.get("walls_user_verified") and not f.get("is_stair_room"):
            _room_p = safe_float(floors[fk]["dry_perimeter"]) + safe_float(floors[fk]["wet_perimeter"])
            _ep_eul = safe_float(floors[fk]["ext_perimeter"])
            _iwl10 = floors[fk]["int_walls_10cm"] or 0.0
            _iwl20 = floors[fk]["int_walls_20cm"] or 0.0
            _split = _iwl10 + _iwl20
            if _room_p > _ep_eul + 12.0 and _split > 0:
                _euler_m = (_room_p - _ep_eul) / 2.0
                if _split < _euler_m * 0.72:
                    _missing_m = round((_euler_m * 0.92) - _split, 2)
                    if _missing_m > 0.0:
                        floors[fk]["int_walls_20cm"] = round(_iwl20 + _missing_m, 2)
                        floors[fk]["int_walls_length"] = round(_iwl10 + floors[fk]["int_walls_20cm"], 2)
                        estimates.append(
                            f"{fk} internal walls ({round(_split)} m) were below room-topology conservation "
                            f"({round(_euler_m)} m) — added {_missing_m:.1f} m to 20cm main walls; confirm in review."
                        )

        if _fa > 0 and not project.get("walls_user_verified"):
            # Architectural internal wall density ceiling: compact floors (<145m2) reach ~0.46-0.50 m/m2,
            # while larger villa floors (>=145m2) sit in 0.23-0.40 m/m2 (cap at 0.43 m/m2).
            _cap = _fa * (0.50 if _fa < 145.0 else 0.43)
            _iwl10 = floors[fk]["int_walls_10cm"] or 0.0
            _iwl20 = floors[fk]["int_walls_20cm"] or 0.0
            _split = _iwl10 + _iwl20
            if _split > _cap:
                _s = _cap / _split
                floors[fk]["int_walls_10cm"] = round(_iwl10 * _s, 2)
                floors[fk]["int_walls_20cm"] = round(_iwl20 * _s, 2)
                estimates.append(
                    f"ESTIMATED - {fk} internal wall length could not be measured "
                    f"reliably ({round(_split)} m on a {round(_fa)} m2 floor) - bounded "
                    f"to {round(_cap)} m; please confirm."
                )
            if (floors[fk]["int_walls_length"] or 0.0) > _cap:
                floors[fk]["int_walls_length"] = round(_cap, 2)

    # Wire overhead slab drop-beams onto the floor below whose blockwork sits beneath them:
    # 1F slab drop-beams sit on top of GF walls; 2F/Roof slab drop-beams sit on top of 1F walls!
    if "gf" in floors and "1f" in floors:
        floors["gf"]["overhead_beams_schedule"] = floors["1f"].get("beams_schedule") or []
    if "1f" in floors:
        _ov_1f = (floors.get("2f") or {}).get("beams_schedule") or (floors.get("roof") or {}).get("beams_schedule") or []
        floors["1f"]["overhead_beams_schedule"] = _ov_1f
    if "2f" in floors and "roof" in floors:
        floors["2f"]["overhead_beams_schedule"] = floors["roof"].get("beams_schedule") or []

    # Keep base["roof_slab_area"] synchronized with floors["roof"]["slab_area"] so
    # Roof Slab Concrete, Roof Formwork, and Roof Waterproofing always use the exact same roof area.
    if "roof" in floors and safe_float(floors["roof"].get("slab_area")) > 0:
        base["roof_slab_area"] = round(safe_float(floors["roof"]["slab_area"]), 2)

    meta = {"needs_input": needs_input, "estimates": estimates}
    return base, floors, meta


# ══════════════════════════════════════════════════════════════════════════════
# 3.  Floor routing — which floor context does an item key belong to?
# ══════════════════════════════════════════════════════════════════════════════

def _route_floor(item_key: str, floors: dict) -> tuple[Optional[dict], bool]:
    """
    Decide the floor context for an item.

    Returns (floor_inputs, skip):
      - (floor_dict, False)  → floor item, floor exists → compute with it
      - (None, True)         → floor item but that floor doesn't exist → force 0
      - (None, False)        → project-wide item → compute with base only
    """
    # Column items embed two floor names; resolve them explicitly first.
    col_map = {
        "col_gf_to_1st":  "gf",
        "col_1st_to_2nd": "1f",
        "col_2nd_to_roof": "2f",
        "col_roof":        "roof",
        # legacy variants
        "col_gf":  "gf",
        "col_1f":  "1f",
        "col_2f":  "2f",
    }
    if item_key in col_map:
        fk = col_map[item_key]
        return (floors[fk], False) if fk in floors else (None, True)

    if item_key == "staircase_1st":
        # Staircase is project-wide (depends on structural_levels & staircase_volume_per_level),
        # so NEVER skip it as 0 just because 1st-floor architectural finishes weren't extracted.
        return (floors["1f"], False) if "1f" in floors else (None, False)

    # Ordered from most-specific to least — _2nd before _nd, _1st before _st etc.
    routes = [
        (("_gf",),                   "gf"),
        (("_1f", "_1st"),            "1f"),
        (("_2f", "_2nd"),            "2f"),
        (("_roof",),                 "roof"),
    ]
    for suffixes, fk in routes:
        if any(item_key.endswith(s) for s in suffixes):
            return (floors[fk], False) if fk in floors else (None, True)

    return None, False   # project-wide item (parapet, roof_waterproofing, etc.)


def compute_all_quantities(project: dict) -> tuple[dict, dict]:
    """
    Returns (results, meta).
      results : { item_key: quantity }   for every item in DRAWING_ITEMS_MAP
      meta    : { 'needs_input', 'estimates' }
    """
    base, floors, meta = build_inputs(project)
    results: dict[str, float] = {}

    road_base_off = project.get("road_base_included", True) is False

    for page_type, page in DRAWING_ITEMS_MAP.items():
        for item in page["items"]:
            key = item["key"]
            if key == "road_base" and road_base_off:
                results[key] = 0.0          # user said no road base
                continue
            floor, skip = _route_floor(key, floors)
            if skip:
                results[key] = 0.0          # floor item for a floor that doesn't exist
                continue
            inputs = {**base, **floor} if floor else base
            if key == "interlock_paving":
                # Honour explicitly extracted interlock/paved area (or plot - gf - landscape/pool)
                # from setting_out WITHOUT modifying engine/item_calculator.py (`plot_area - gf_area`).
                expl_il = safe_float(project.get("interlock_area_m2") or project.get("interlock_area") or project.get("paved_area"))
                land_a = safe_float(project.get("landscape_pool_area_m2") or project.get("landscape_area"))
                gf_a = safe_float(inputs.get("gf_area"))
                pa_a = safe_float(inputs.get("plot_area"))
                if expl_il > 0:
                    inputs = {**inputs, "plot_area": round(expl_il + gf_a, 2), "gf_area": gf_a}
                elif land_a > 0 and pa_a > gf_a:
                    inputs = {**inputs, "plot_area": round(max(gf_a, pa_a - land_a), 2)}
            qty = calculate_item(key, inputs)
            results[key] = round(qty, 2) if qty is not None else None

    return results, meta


# ══════════════════════════════════════════════════════════════════════════════
# 4.  Public API — compute everything + assemble the BOQ DataFrame
POMI_NRM_MAP = {
    # Earthworks
    "excavation": "C.1",
    "backfill": "C.2",
    "road_base": "C.3",
    "anti_termite_found": "C.4",
    "polyethylene_found": "C.5",
    "anti_termite_tb": "C.6",
    "poly_sheet_tb": "C.7",
    
    # Concrete Blinding
    "foundation_pcc": "D.1",
    "tie_beam_pcc": "D.2",
    
    # Reinforced Concrete
    "foundation_concrete": "D.3",
    "neck_column_concrete": "D.4",
    "tie_beam_concrete": "D.5",
    "slab_on_grade": "D.6",
    "col_gf_to_1st": "D.7.1",
    "col_1st_to_2nd": "D.7.2",
    "col_roof": "D.7.3",
    "beam_concrete_1st": "D.8.1",
    "beam_concrete_2nd": "D.8.2",
    "beam_concrete_roof": "D.8.3",
    "slab_concrete_1st": "D.9.1",
    "slab_concrete_2nd": "D.9.2",
    "slab_concrete_roof": "D.9.3",
    "staircase_1st": "D.10",
    "parapet_concrete": "D.11",
    
    # Masonry
    "solid_block_work": "E.1",
    "thermal_block_gf": "E.2.1",
    "thermal_block_1f": "E.2.2",
    "thermal_block_2f": "E.2.3",
    "internal_block_gf": "E.3.1",
    "internal_block_10_gf": "E.3.1b",
    "internal_block_1f": "E.3.2",
    "internal_block_10_1f": "E.3.2b",
    "internal_block_2f": "E.3.3",
    "internal_block_10_2f": "E.3.3b",
    "parapet_block_work": "E.4",
    
    # Waterproofing
    "foundation_bitumen": "F.1",
    "neck_column_bitumen": "F.2",
    "tie_beam_bitumen": "F.3",
    "block_work_bitumen": "F.4",
    "roof_waterproofing": "F.5",
    "wet_wp_1f": "F.6.1",
    "wet_wp_2f": "F.6.2",
    "balcony_wp_1f": "F.7.2",
    
    # Finishes
    "int_plaster_gf": "G.1.1",
    "int_plaster_1f": "G.1.2",
    "int_plaster_2f": "G.1.3",
    "external_plaster": "G.2",
    "int_paint_gf": "G.3.1",
    "int_paint_1f": "G.3.2",
    "int_paint_2f": "G.3.3",
    "external_finishes": "G.4",
    "dry_floor_gf": "G.5.1",
    "dry_floor_1f": "G.5.2",
    "dry_floor_2f": "G.5.3",
    "wet_floor_gf": "G.6.1",
    "wet_floor_1f": "G.6.2",
    "wet_floor_2f": "G.6.3",
    "wall_tiles_gf": "G.7.1",
    "wall_tiles_1f": "G.7.2",
    "wall_tiles_2f": "G.7.3",
    "skirting_gf": "G.8.1",
    "skirting_1f": "G.8.2",
    "skirting_2f": "G.8.3",
    "dry_ceiling_gf": "G.9.1",
    "dry_ceiling_1f": "G.9.2",
    "wet_ceiling_gf": "G.10.1",
    "wet_ceiling_1f": "G.10.2",
    "interlock_paving": "G.11",
    "compound_wall": "G.12",
    
    # Openings
    "door_openings": "H.1",
    "window_openings": "H.2",
}

BOQ_ITEM_DEFAULT_RATES = {
    "excavation": 20.0,
    "foundation_pcc": 295.0,
    "foundation_concrete": 350.0,
    "foundation_bitumen": 28.0,
    "neck_column_concrete": 350.0,
    "neck_column_bitumen": 28.0,
    "anti_termite_found": 5.0,
    "polyethylene_found": 3.5,
    "road_base": 95.0,
    "backfill": 85.0,
    "tie_beam_concrete": 350.0,
    "tie_beam_pcc": 295.0,
    "tie_beam_bitumen": 28.0,
    "slab_on_grade": 350.0,
    "solid_block_work": 220.0,
    "block_work_bitumen": 28.0,
    "anti_termite_tb": 5.0,
    "poly_sheet_tb": 3.5,
    "parapet_block_work": 45.0,
    "parapet_concrete": 350.0,
    "roof_waterproofing": 28.0,
    "external_plaster": 30.0,
    "external_finishes": 35.0,
    "interlock_paving": 65.0,
    "compound_wall": 450.0,
    "door_openings": 450.0,
    "window_openings": 350.0,
}

def _get_item_rate(item_key: str, emirate: str) -> float:
    # Pricing disabled by request — quantity-only BOQ (all rates & totals are zero).
    return 0.0


def build_boq_dataframe_from_project(project: dict) -> tuple[pd.DataFrame, dict]:
    """
    Build the export-ready BOQ DataFrame straight from _project_data.json.
    Returns (df, meta).  df columns match engine/boq_builder output so the
    existing Excel exporter & UI table work unchanged.
    """
    results, meta = compute_all_quantities(project)
    emirate = project.get("emirate") or "Dubai"

    rows = []
    item_num = 1

    def add_section(title: str):
        rows.append({
            "#": "", "Description (English)": f"■ {title}", "البيان": "", "الوصف": "",
            "Unit": "", "Quantity": "", "_is_header": True,
        })

    num_floors = int(project.get("structural_levels") or project.get("num_floors") or 2)

    for page_type, page in DRAWING_ITEMS_MAP.items():
        if page_type in ["first_floor_plan", "second_floor_plan"]:
            total_qty = sum(results.get(item["key"], 0.0) or 0.0 for item in page["items"])
            if total_qty == 0:
                continue
        elif page_type == "slab_1st" and num_floors < 2:
            total_qty = sum(results.get(item["key"], 0.0) or 0.0 for item in page["items"])
            if total_qty == 0:
                continue
        elif page_type == "slab_2nd" and num_floors < 3:
            total_qty = sum(results.get(item["key"], 0.0) or 0.0 for item in page["items"])
            if total_qty == 0:
                continue

        section_title = f"{page['label_en']} | {page['label_ar']}"
        add_section(section_title)
        for item in page["items"]:
            qty = results.get(item["key"], 0.0)
            nrm_code = POMI_NRM_MAP.get(item["key"], str(item_num))
            rate = _get_item_rate(item["key"], emirate)
            total = qty * rate if qty is not None and rate is not None else 0.0

            en_name = item["name_en"]
            ar_name = item["name_ar"]
            if "block" in item["key"]:
                t = "200mm"
                if "solid" in item["key"]:
                    t = project.get("solid_block_thickness", "200mm")
                elif "thermal" in item["key"] or "parapet" in item["key"]:
                    t = project.get("thermal_block_thickness", "200mm")
                elif "internal_block_10" in item["key"]:
                    t = "100mm"
                elif "internal" in item["key"]:
                    t = project.get("hollow_block_thickness", "100mm")
                if "Thickness)" not in en_name:
                    en_name += f" ({t} Thickness)"
                if "(سماكة " not in ar_name:
                    ar_name += f" (سماكة {t})"
            rows.append({
                "#": nrm_code,
                "Description (English)": en_name,
                "البيان": ar_name,
                "الوصف": ar_name,
                "Unit": item["unit"],
                "Quantity": round(float(qty), 2) if qty is not None else 0.0,
                "has_error": qty is None,
                "_is_header": False,
            })
            item_num += 1

    df = pd.DataFrame(rows)
    df = df.where(pd.notnull(df), None)
    return df, meta
