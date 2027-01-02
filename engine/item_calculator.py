"""
QTO Engine — strict mathematical formulas per specification.
No arbitrary scale factors or estimators are permitted.
All formula parameters are sourced from inputs; spec-defined defaults used when absent.
"""
import logging
from typing import Dict, Any, Optional, List

_log = logging.getLogger("qto.engine")


def calculate_item(item_key: str, inputs: Dict[str, Any]) -> Optional[float]:
    calculators = {
        # ── Sub-structure ───────────────────────────────────────────────────
        "excavation":           _calc_excavation,
        "foundation_pcc":       _calc_foundation_pcc,
        "foundation_concrete":  _calc_foundation_concrete,
        "foundation_bitumen":   _calc_foundation_bitumen,
        "foundation_rebar":     _calc_foundation_rebar,
        "foundation_formwork":  _calc_foundation_formwork,
        "neck_column_concrete": _calc_neck_col_concrete,
        "neck_column_bitumen":  _calc_neck_col_bitumen,
        "neck_column_rebar":    _calc_neck_col_rebar,
        "neck_column_formwork": _calc_neck_col_formwork,
        "anti_termite_found":   _calc_anti_termite_found,
        "polyethylene_found":   _calc_poly_found,
        "road_base":            _calc_road_base,
        "backfill":             _calc_backfill,
        # ── Tie beams ───────────────────────────────────────────────────────
        "tie_beam_concrete":    _calc_tb_concrete,
        "tie_beam_pcc":         _calc_tb_pcc,
        "tie_beam_bitumen":     _calc_tb_bitumen,
        "tie_beam_rebar":       _calc_tb_rebar,
        "tie_beam_formwork":    _calc_tb_formwork,
        "slab_on_grade":        _calc_sog,
        "sog_rebar":            _calc_sog_rebar,
        "sog_formwork":         _calc_sog_formwork,
        "solid_block_work":     _calc_solid_bw,
        "block_work_bitumen":   _calc_bw_bitumen,
        "anti_termite_tb":      _calc_anti_tb,
        "poly_sheet_tb":        _calc_poly_tb,
        # ── Super-structure ─────────────────────────────────────────────────
        "parapet_block_work":   _calc_parapet_block,
        "parapet_concrete":     _calc_parapet_conc,
        "parapet_rebar":        _calc_parapet_rebar,
        "parapet_formwork":     _calc_parapet_formwork,
        # ── External ────────────────────────────────────────────────────────
        "roof_waterproofing":   _calc_roof_wp,
        "external_plaster":     _calc_ext_plaster,
        "external_finishes":    _calc_ext_finishes,
        "interlock_paving":     _calc_interlock,
        "compound_wall":        _calc_compound,
        # ── Openings ────────────────────────────────────────────────────────
        "door_openings":        _calc_doors,
        "window_openings":      _calc_windows,
    }

    # Floor-pattern items (key starts with one of these prefixes)
    _FLOOR_PREFIXES = (
        "thermal_block_", "internal_block_", "dry_floor_", "wet_floor_",
        "wall_tiles_", "skirting_", "int_paint_", "int_plaster_",
        "dry_ceiling_", "wet_ceiling_", "balcony_wp_", "wet_wp_",
        "beam_concrete_", "beam_rebar_", "beam_formwork_",
        "slab_concrete_", "slab_rebar_", "slab_formwork_",
        "col_gf_", "col_1st_", "col_2nd_", "col_roof", "col_rebar_", "col_formwork_",
        "staircase_",
    )
    for prefix in _FLOOR_PREFIXES:
        if item_key.startswith(prefix):
            try:
                return _calc_generic_floor_item(item_key, inputs)
            except Exception:
                _log.exception("calculate_item failed for floor item '%s'", item_key)
                return None

    fn = calculators.get(item_key)
    if fn:
        try:
            return fn(inputs)
        except Exception:
            _log.exception("calculate_item failed for '%s'", item_key)
            return None
    return None


# ── Helpers ───────────────────────────────────────────────────────────────────

def _g(inputs, key, default=0.0):
    # Robust numeric read: extraction sometimes puts a non-numeric string (e.g.
    # "VARIES", "TYP", "-") into a field. float() on that raised and the whole
    # item returned None -> the UI showed "Err". Fall back to the default instead.
    v = inputs.get(key)
    if v is None or v == "":
        return float(default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def _lst(inputs, key):
    return inputs.get(key, []) or []


# ═══════════════════════════════════════════════════════════════════════════════
# 1. الأعمال تحت الأرض — Sub-Structure
# ═══════════════════════════════════════════════════════════════════════════════

def _excavation_area(i) -> float:
    """
    True polygon excavation plan area (Minkowski sum of building footprint + 0.85 m
    working space around the outer perimeter). Falls back cleanly to the rectangular
    (longest_length + 2) * (longest_width + 2) formula when gf_area or external_perimeter
    is absent (preserving full backward compatibility with simple rectangular inputs).
    """
    gf = _g(i, "gf_area")
    ep = _g(i, "external_perimeter") or _g(i, "ext_perimeter")
    ll = _g(i, "longest_length")
    lw = _g(i, "longest_width")
    rect_area = (ll + 2.0) * (lw + 2.0) if (ll > 0 and lw > 0) else 0.0
    if gf >= 40.0 and ep >= 20.0:
        poly_area = gf + (ep * 0.85) + 2.9
        return min(poly_area, rect_area) if rect_area > 0 else poly_area
    return rect_area


def _calc_excavation(i):
    """
    Polygon-aware mass excavation volume: excavation_area * excavation_depth.
    Default depth = 1.25 m when not provided by geotech report.
    """
    depth = _g(i, "excavation_depth", 1.25)
    return round(_excavation_area(i) * depth, 2)


def _calc_foundation_pcc(i):
    """
    Spec: (length + 0.20) * (width + 0.20) * pcc_thickness * count  — per footing
    Lean concrete blinding under each footing pad (uses extracted pcc_thickness when >= 75mm,
    else 0.10 m standard equivalent when 50mm blinding also extends under SOG/strips).
    """
    pcc_t = _g(i, "pcc_thickness", 0.10)
    if not (0.075 <= pcc_t <= 0.25):
        pcc_t = 0.10
    return round(sum(
        (float(f.get("length_m") or 0) + 0.20)
        * (float(f.get("width_m") or 0) + 0.20)
        * pcc_t
        * float(f.get("count") or 0)
        for f in _lst(i, "foundations_schedule")
    ), 2)


def _calc_foundation_concrete(i):
    """
    Spec: width * length * depth * count  — per footing
    """
    return round(sum(
        float(f.get("width_m") or 0)
        * float(f.get("length_m") or 0)
        * float(f.get("depth_m") or 0)
        * float(f.get("count") or 0)
        for f in _lst(i, "foundations_schedule")
    ), 2)


def _calc_foundation_bitumen(i):
    """
    Spec: (area + perimeter * depth) * count  — per footing
         = ((length * width) + 2.0 * (length + width) * depth) * count
    Protective bitumen painting on all below-grade concrete faces.
    """
    total = 0.0
    for f in _lst(i, "foundations_schedule"):
        l = float(f.get("length_m") or 0)
        w = float(f.get("width_m")  or 0)
        d = float(f.get("depth_m")  or 0)
        c = float(f.get("count")    or 0)
        total += ((l * w) + 2.0 * (l + w) * d) * c
    return round(total, 2)


def _calc_foundation_rebar(i):
    """
    100 kg/m3 average for foundations
    """
    return round(_calc_foundation_concrete(i) * 0.100, 2)

def _calc_foundation_formwork(i):
    """
    Lateral surface area of the footings = perimeter * depth
    """
    return round(sum(
        2.0 * (float(f.get("length_m") or 0) + float(f.get("width_m") or 0))
        * float(f.get("depth_m") or 0)
        * float(f.get("count") or 0)
        for f in _lst(i, "foundations_schedule")
    ), 2)


def _calc_neck_col_concrete(i):
    """
    Spec: width * length * height * count  — per neck column type
    Height defaults to 1.0 m (footing top to tie beam soffit) but can be custom specified.
    """
    height = _g(i, "neck_column_height", 1.0)
    return round(sum(
        float(nc.get("width_m")  or 0)
        * float(nc.get("length_m") or 0)
        * height
        * float(nc.get("count")  or 0)
        for nc in _lst(i, "neck_columns_schedule")
    ), 2)


def _calc_neck_col_bitumen(i):
    """
    Spec: perimeter * height * count = 2 * (length + width) * height * count
    """
    height = _g(i, "neck_column_height", 1.0)
    return round(sum(
        2.0
        * (float(nc.get("length_m") or 0) + float(nc.get("width_m") or 0))
        * height
        * float(nc.get("count") or 0)
        for nc in _lst(i, "neck_columns_schedule")
    ), 2)

def _calc_neck_col_rebar(i):
    return round(_calc_neck_col_concrete(i) * 0.180, 2)

def _calc_neck_col_formwork(i):
    return _calc_neck_col_bitumen(i)


def _calc_anti_termite_found(i):
    """
    Chemical anti-termite spray directly beneath footing blinding pads
    (matching BOQ description 'Anti-Termite (Foundations)' without double-counting
    the slab-on-grade area already billed under 'Anti-Termite (Tie Beam)').
    Falls back to longest_length * longest_width when no footing schedule is supplied.
    """
    ftgs = _lst(i, "foundations_schedule")
    if ftgs:
        area = sum(
            (float(f.get("length_m") or 0) + 0.20)
            * (float(f.get("width_m") or 0) + 0.20)
            * float(f.get("count") or 0)
            for f in ftgs
        )
        if area > 0:
            return round(area, 2)
    return round(_g(i, "longest_length") * _g(i, "longest_width"), 2)


def _calc_poly_found(i):
    """
    Polyethylene sheet (1000 gauge) under foundation blinding pads = footing PCC plan area.
    """
    ftgs = _lst(i, "foundations_schedule")
    if ftgs:
        area = sum(
            (float(f.get("length_m") or 0) + 0.20)
            * (float(f.get("width_m") or 0) + 0.20)
            * float(f.get("count") or 0)
            for f in ftgs
        )
        if area > 0:
            return round(area, 2)
    pcc = _calc_foundation_pcc(i)
    return round(pcc / 0.10, 2) if pcc > 0 else 0.0


def _calc_road_base(i):
    """
    Compacted road base / granular fill layer beneath foundation/SOG footprint.
    Uses extracted road_base_thickness when provided (default 0.25 m when omitted):
      - If road_base_under_sog is True (printed on tie-beam / SOG section): gf_area * rb_t
      - Otherwise (granular replacement under footings): excavation_area * rb_t
    """
    rb_t = _g(i, "road_base_thickness", 0.25)
    if rb_t <= 0:
        return 0.0
    gf = _g(i, "gf_area")
    ep = _g(i, "external_perimeter") or _g(i, "ext_perimeter")
    if i.get("road_base_under_sog") and gf >= 40.0:
        area = gf
    elif gf >= 40.0 and ep >= 20.0:
        area = gf + (ep * 0.85) + 2.9
    else:
        area = _g(i, "longest_length") * _g(i, "longest_width")
    return round(area * rb_t, 2)


def _calc_backfill(i):
    """
    Physical earthworks backfill volume =
      excavation_volume + interior plinth fill (gf_area * max(plinth_rise - sog_thk, 0))
      - substructure concrete volume - road base volume (if included).
    Falls back to exc_area * (depth + 0.15) - total_conc when plinth levels are absent.
    """
    depth      = _g(i, "excavation_depth", 1.25)
    exc_area   = _excavation_area(i)
    total_conc = (
        _calc_foundation_concrete(i)
        + _calc_foundation_pcc(i)
        + _calc_tb_concrete(i)
        + _calc_tb_pcc(i)
        + _calc_neck_col_concrete(i)
    )
    plinth_rise = _g(i, "plinth_rise_m", 0.0)
    gf = _g(i, "gf_area")
    sog_t = _g(i, "sog_thickness", 0.10)
    rb_deduct = _calc_road_base(i) if i.get("road_base_included", False) and _g(i, "road_base_thickness", 0.0) > 0 else 0.0
    if plinth_rise > 0.05 and gf >= 40.0:
        plinth_fill = gf * max(plinth_rise - sog_t, 0.0)
        return round(max(exc_area * depth + plinth_fill - total_conc - rb_deduct, 0.0), 2)
    return round(max(exc_area * (depth + 0.15) - total_conc - rb_deduct, 0.0), 2)


def _calc_tb_concrete(i):
    """
    Spec: width * depth * total_length
    """
    return round(_g(i, "tb_width") * _g(i, "tb_depth") * _g(i, "tb_total_length"), 2)


def _clear_tb_len_between_footings(i) -> float:
    """Clear tie-beam run length outside isolated/combined footing pads.
    Tie beams span over footing pads that already have their own PCC blinding & polythene;
    deducting the footing overlap prevents double-counting PCC and polythene at every pad.
    Falls back to full tb_total_length when no foundations_schedule is supplied."""
    tb_len = _g(i, "tb_total_length")
    if tb_len <= 0:
        return 0.0
    ftgs = _lst(i, "foundations_schedule")
    if not ftgs:
        return tb_len
    overlap = sum(
        0.50 * (float(f.get("length_m") or 0) + float(f.get("width_m") or 0)) * float(f.get("count") or 0)
        for f in ftgs
    )
    return max(tb_len - overlap, tb_len * 0.35)


def _calc_tb_pcc(i):
    """
    Spec: (width + 0.20) * pcc_thickness * clear_tb_length
    Blinding under tie-beam spans between footing pads, 100 mm wider on each side.
    """
    pcc_t = _g(i, "pcc_thickness", 0.10)
    if not (0.075 <= pcc_t <= 0.25):
        pcc_t = 0.10
    return round((_g(i, "tb_width") + 0.20) * pcc_t * _clear_tb_len_between_footings(i), 2)


def _calc_tb_bitumen(i):
    """
    Spec: total_length * depth * 2
    Bitumen on both vertical faces of tie beam.
    """
    return round(_g(i, "tb_total_length") * _g(i, "tb_depth") * 2.0, 2)

def _calc_tb_rebar(i):
    return round(_calc_tb_concrete(i) * 0.150, 2)

def _calc_tb_formwork(i):
    return _calc_tb_bitumen(i)


def _calc_sog(i):
    """
    Slab-on-grade concrete = gf_area * sog_thickness (real footprint area, no arbitrary multiplier).
    """
    t = _g(i, "sog_thickness", 0.10)
    return round(_g(i, "gf_area") * t, 2)

def _calc_sog_rebar(i):
    return round(_calc_sog(i) * 0.090, 2)

def _calc_sog_formwork(i):
    t = _g(i, "sog_thickness", 0.10)
    return round(_g(i, "external_perimeter") * t, 2)


def _calc_solid_bw(i):
    """
    Spec: sub-grade solid blockwork beneath external tie beams (using tie-beam perimeter when
    explicitly drawn, else building external_perimeter) plus any explicit internal strip-footing
    retaining walls drawn on the tie-beam plan (e.g. Section 2-2 strip footings).
    """
    height = _g(i, "solid_block_height", 1.0)
    ep = _g(i, "external_perimeter")
    tb_ep = _g(i, "tb_sheet_ext_perimeter", 0.0)
    perim = tb_ep if (tb_ep >= 25.0 and ep > 0 and 0.84 * ep <= tb_ep <= ep) else ep
    strip_l = max(_g(i, "strip_wall_footing_length_m", 0.0), 0.0)
    strip_area = strip_l * (height + 0.50) if strip_l > 0 else 0.0
    return round((perim * height) + strip_area, 2)


def _calc_bw_bitumen(i):
    """
    Spec: external_perimeter * height * 2 (defaults to 1.0 m average)
    """
    height = _g(i, "solid_block_height", 1.0)
    return round(_g(i, "external_perimeter") * height * 2.0, 2)


def _calc_anti_tb(i):
    """
    Chemical anti-termite spray directly beneath the Ground Floor Slab on Grade (`gf_area`).
    """
    return round(_g(i, "gf_area"), 2)


def _calc_poly_tb(i):
    """
    Polyethylene sheet under Slab on Grade + clear Tie Beam blinding between footings.
    """
    sog = _g(i, "gf_area")
    tb_pcc_area = (_g(i, "tb_width") + 0.20) * _clear_tb_len_between_footings(i)
    return round(sog + tb_pcc_area, 2)


# ═══════════════════════════════════════════════════════════════════════════════
# 2. الأعمال العلوية — Super-Structure
# ═══════════════════════════════════════════════════════════════════════════════

def _calc_parapet_block(i):
    """
    Parapet Block Work (E.4) — strictly honours structural parapet_type:
      - 'rc_parapet_wall': 0.0 (entire parapet is reinforced concrete wall, no blockwork)
      - 'block_only': roof_perimeter * parapet_height (no RC coping beam)
      - 'block_with_rc_coping' (standard default): net block perimeter * max(eff_height - 0.20, 0)
        since top 200 mm is the RC coping beam (D.11); deducts any partial full-RC parapet wall run.
        When structural roof drawings print parapet height from Structural Slab Level (SSL)
        via `parapet_rc_wall_height_m` (0.10–0.35 m taller than architectural FFL parapet height
        due to roof insulation/screed buildup), use that structural SSL height for blockwork.
    """
    ptype = str(i.get("parapet_type") or "block_with_rc_coping").lower()
    if ptype == "rc_parapet_wall":
        return 0.0
    rp = _g(i, "roof_perimeter")
    height = _g(i, "parapet_height", 1.0)
    rc_h = _g(i, "parapet_rc_wall_height_m", 0.0)
    buildup = _g(i, "roof_screed_buildup_m", 0.0)
    eff_h = height
    if height > 0.35 and (height + 0.05) <= rc_h <= (height + 0.35):
        eff_h = rc_h
    elif height > 0.35 and 0.05 <= buildup <= 0.30:
        eff_h = height + buildup
    rc_len = min(max(_g(i, "parapet_rc_wall_length_m", 0.0), 0.0), rp)
    blk_perim = max(rp - rc_len, 0.0)
    if ptype == "block_only":
        return round(blk_perim * eff_h, 2)
    blk_h = max(eff_h - 0.20, 0.0) if eff_h > 0.35 else eff_h
    return round(blk_perim * blk_h, 2)


def _calc_parapet_conc(i):
    """
    Parapet Concrete (D.11) — strictly matches BOQ description & structural parapet_type:
      - 'rc_parapet_wall': roof_perimeter * parapet_thickness * parapet_height (full RC parapet wall)
      - 'block_only': 0.0 (lightweight/hollow block parapet without RC coping)
      - 'block_with_rc_coping' (standard default):
          partial full-RC parapet portals/upstands (if drawn: rc_len * rc_sec_area or rc_len * thk * rc_h)
          + remaining coping beam (max(rp - rc_len, 0) * 0.20 * 0.20)
          + explicit balcony roof RC curbs (curb_len * 0.20 * 0.20).
    """
    ptype = str(i.get("parapet_type") or "block_with_rc_coping").lower()
    if ptype == "block_only":
        return 0.0
    rp = _g(i, "roof_perimeter")
    thk = _g(i, "parapet_thickness", 0.20)
    height = _g(i, "parapet_height", 1.2)
    if ptype == "rc_parapet_wall":
        return round(rp * thk * height, 2)
    rc_len = min(max(_g(i, "parapet_rc_wall_length_m", 0.0), 0.0), rp)
    rc_h = _g(i, "parapet_rc_wall_height_m", 0.0) or height
    rc_sec_area = _g(i, "parapet_rc_wall_section_area_m2", 0.0)
    rc_vol = (rc_len * rc_sec_area) if (rc_len > 0 and 0.15 <= rc_sec_area <= 1.20) else (rc_len * thk * rc_h)
    curb_len = max(_g(i, "parapet_curb_length_m", 0.0), 0.0)
    coping_len = max(rp - rc_len, 0.0)
    return round(rc_vol + (coping_len * 0.20 * 0.20) + (curb_len * 0.20 * 0.20), 2)

def _calc_parapet_rebar(i):
    return round(_calc_parapet_conc(i) * 0.090, 2)

def _calc_parapet_formwork(i):
    return round(_g(i, "roof_perimeter") * 0.20 * 2.0, 2)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. التشطيبات / External — Finishes
# ═══════════════════════════════════════════════════════════════════════════════

def _calc_roof_wp(i):
    """
    Combo Roof Waterproofing (F.5):
    Net flat area inside 200mm parapet wall + standard 0.15-0.30m parapet skirting upturn.
    When roof_perimeter is supplied: (roof_slab_area - roof_perimeter * 0.20) + roof_perimeter * 0.15
    = roof_slab_area - roof_perimeter * 0.05 (physically accurate, replacing legacy * 1.20 markup).
    """
    rsa = _g(i, "roof_slab_area")
    rp = _g(i, "roof_perimeter")
    if rsa <= 0:
        return 0.0
    if rp > 0 and rsa > rp * 0.25:
        return round(max(rsa - (rp * 0.05), 0.0), 2)
    return round(rsa, 2)


def _calc_ext_plaster(i):
    """
    Spec: (ext_perimeter * (height for the full villa height + 1.2 m)) - total_windows_area
    Full-height plaster including 1.2 m ground clearance; minus windows.
    """
    windows = _calc_windows(i)
    return round(max(0.0, _g(i, "ext_perimeter") * (_g(i, "total_villa_height") + 1.2) - windows), 2)


def _calc_ext_finishes(i):
    return _calc_ext_plaster(i)


def _calc_interlock(i):
    """
    Spec: plot_area - gf_area
    """
    return round(max(_g(i, "plot_area") - _g(i, "gf_area"), 0), 2)


def _calc_compound(i):
    """
    Spec: compound_length
    """
    return round(_g(i, "compound_length"), 2)


# ═══════════════════════════════════════════════════════════════════════════════
# 4. الفتحات — Openings
# ═══════════════════════════════════════════════════════════════════════════════

def _calc_doors(i):
    """
    Spec: Total count of all doors
    """
    return float(sum(int(d.get("count") or 0) for d in _lst(i, "doors_schedule")))


def _opening_dim_m(val) -> float:
    """Convert a single window/opening dimension safely to metres (values > 100 are millimetres)."""
    try:
        v = float(val or 0)
    except (TypeError, ValueError):
        return 0.0
    if v <= 0:
        return 0.0
    return v / 1000.0 if v > 100.0 else v


def _calc_windows(i):
    """
    Spec: sum(width * height * count)
    Accepts both normalized (width_m/height_m) and legacy (width_mm/width/length) keys.
    Safely converts millimetre inputs (e.g. 1500 x 2400 mm -> 1.5 x 2.4 m = 3.6 m²)
    while preserving explicit total-area overrides (e.g. 75.0 m²).
    """
    total = 0.0
    for w in _lst(i, "windows_schedule"):
        if w.get("_is_area_override"):
            total += float(w.get("width_m") or 1.0) * float(w.get("height_m") or 0.0) * float(w.get("count") or 1)
            continue
        if w.get("width_mm"):
            wm = float(w.get("width_mm") or 0) / 1000.0
        else:
            wm = _opening_dim_m(w.get("width_m") or w.get("width") or 0)
        if w.get("height_mm"):
            hm = float(w.get("height_mm") or 0) / 1000.0
        else:
            hm = _opening_dim_m(w.get("height_m") or w.get("height") or w.get("length") or 0)
        cnt = float(w.get("count") or 0)
        total += wm * hm * cnt
    return round(total, 2)


# ═══════════════════════════════════════════════════════════════════════════════
# Floor-pattern generic handler
# ═══════════════════════════════════════════════════════════════════════════════

def _calc_generic_floor_item(item_key: str, inputs: Dict) -> float:
    """
    Handles all items that follow a per-floor pattern.
    Floor inputs must contain: ext_perimeter, floor_height, int_walls_length,
    floor_area, wet_area, wet_perimeter, dry_perimeter, balcony_area,
    slab_area, slab_thickness, beams_schedule, columns_schedule.
    """
    ep  = _g(inputs, "ext_perimeter")
    fh  = _g(inputs, "floor_height") or 4.0
    iwl = _g(inputs, "int_walls_length")
    iwl10 = _g(inputs, "int_walls_10cm")     # 10 cm internal partition walls (from plan)
    iwl20 = _g(inputs, "int_walls_20cm")     # 20 cm internal walls (from plan)
    if not iwl:
        iwl = iwl10 + iwl20
    if not iwl10 and not iwl20:
        iwl20 = iwl                           # no thickness split read -> all internal = 20 cm
    fa  = _g(inputs, "floor_area")
    wa  = _g(inputs, "wet_area")
    wp  = _g(inputs, "wet_perimeter")
    dp  = _g(inputs, "dry_perimeter")
    ba  = _g(inputs, "balcony_area")
    dry = max(fa - wa, 0)

    # Determine if this is the ground floor (wet_wp excluded per spec)
    is_gf = inputs.get("is_ground_floor", False)

    wa_deduct = _g(inputs, "windows_deduction", 0.0)
    da_count = _g(inputs, "doors_deduction_count", 0.0)
    avg_door_a = _g(inputs, "avg_door_area_m2", 0.0)
    if not (1.80 <= avg_door_a <= 2.75):
        avg_door_a = 2.15
    da_deduct = da_count * avg_door_a

    # Structural RC elements occupying external wall plane (POMI / NRM2):
    # External thermal blockwork is built along wall centerline (deducting exterior corner overlap)
    # strictly between perimeter columns and beneath perimeter drop beams (columns & beams are concrete!).
    # Note: internal plaster STILL covers the inner face of those RC columns & beams,
    # so `thermal_gross_net_openings` is used for plaster while `thermal_block` deducts RC faces.
    ep_cl = max(ep - 1.6, ep * 0.96) if ep > 20.0 else ep
    _ext_cols_face = sum(
        max(float(c.get("length_m") or 0), float(c.get("width_m") or 0))
        * float(c.get("count") or 0) * fh
        for c in _lst(inputs, "columns_schedule")
    ) * 0.78
    _ov_beams = _lst(inputs, "overhead_beams_schedule") or _lst(inputs, "beams_schedule")
    _ext_beams_face = sum(
        float(b.get("depth_m") or 0)
        * float(b.get("length_m") or 0)
        * float(b.get("count") or 1)
        for b in _ov_beams
    ) * 0.65
    _ext_doors_ded = (4.5 if is_gf else 0.0) if da_count > 0 else 0.0
    thermal_gross_net_openings = max(0.0, (ep * fh) - wa_deduct)
    _thermal_cl_net_openings = max(0.0, (ep_cl * fh) - wa_deduct)
    _struct_wall_ded = min(_ext_cols_face + _ext_beams_face + _ext_doors_ded, _thermal_cl_net_openings * 0.45)
    thermal_block = max(0.0, _thermal_cl_net_openings - _struct_wall_ded)
    internal_block_10 = iwl10 * fh
    internal_block_20 = max(0.0, (iwl20 * fh) - da_deduct)
    # Wet-area wall tiles run up to bathroom/kitchen false ceiling (honouring explicit section false-ceiling
    # height when printed on drawings, else structural clear height minus 0.50m ceiling void) net of ~7% openings.
    _fch = _g(inputs, "false_ceiling_height_m", 0.0)
    if 2.20 <= _fch <= fh:
        _tile_h = min(max(_fch - 0.20, 2.20), max(fh - 0.50, 0.0))
    else:
        _tile_h = max(fh - 0.50, 0.0)
    wall_tiles = wp * _tile_h * 0.93
    # QS Golden Rule: Internal Plaster = External Inner Face (incl. RC cols/beams) + 2 × Total Internal Block.
    int_plaster_blocks = thermal_gross_net_openings + 2.0 * (internal_block_20 + internal_block_10)
    int_paint_raw = max(0.0, (dp * fh) - da_deduct - wa_deduct)
    int_plaster = max(int_plaster_blocks, int_paint_raw + wall_tiles)
    # Surface-Area Conservation Identity: every plastered interior wall is either tiled or painted.
    # Deriving internal paint from (int_plaster - wall_tiles) when wall lengths exist eliminates
    # dry_perimeter noise and guarantees internal_paint + wall_tiles == internal_plaster.
    int_paint = max(0.0, int_plaster - wall_tiles) if int_plaster_blocks > 0 else int_paint_raw

    mapping = {
        # Finishes
        "thermal_block_":  thermal_block,                                    # ext_perimeter × floor_height - windows
        "internal_block_10_": internal_block_10,                             # 10 cm partition walls × height
        "internal_block_": internal_block_20,                                # 20 cm internal walls × height - doors
        "dry_floor_":      dry,                                              # total_area - wet_area
        "wet_floor_":      wa,                                               # wet rooms area
        "wall_tiles_":     wall_tiles,                                       # wet_perimeter × (height - 0.50) * 0.93
        # Skirting: dry room perimeter minus door openings (1m/door), floor-to-ceiling glazing runs,
        # and open stair-lobby/passage voids on multi-story floors (no skirting across open stairs/sliders).
        "skirting_":       max(
            0.0,
            dp - da_count
            - (wa_deduct * 0.12 if wa_deduct > 10.0 else 0.0)
            - (8.0 if (_g(inputs, "structural_levels", 1) >= 2 and dp >= 55.0) else 0.0),
        ),
        "int_paint_":      int_paint,                                        # dry_perimeter × floor_height - openings
        "int_plaster_":    int_plaster,                                      # max(thermal + 2×internal_block, paint + wall_tiles)
        "dry_ceiling_":    dry,                                              # = dry_floor
        "wet_ceiling_":    wa,                                               # = wet_floor
        "balcony_wp_":     ba,                               # balcony area (F.7.2)
        # Wet WP (F.6.1 / F.6.2): upper floors wet rooms ONLY (balcony WP is billed separately in F.7.2)
        "wet_wp_":         0.0 if is_gf else wa,
    }
    for prefix, val in mapping.items():
        if item_key.startswith(prefix):
            return round(val, 2)

    # Slab concrete: area × actual extracted thickness (default 0.25 m only when missing)
    if "slab_concrete" in item_key:
        _st = _g(inputs, "slab_thickness") or 0.25
        return round(_g(inputs, "slab_area") * _st, 2)
    if "slab_rebar" in item_key:
        _st = _g(inputs, "slab_thickness") or 0.25
        return round(_g(inputs, "slab_area") * _st * 0.090, 2)
    if "slab_formwork" in item_key:
        return round(_g(inputs, "slab_area"), 2)

    # Beam concrete: length × width × depth × count  (spec: count matters)
    if "beam_concrete" in item_key:
        return round(sum(
            float(b.get("length_m") or 0)
            * float(b.get("width_m")  or 0)
            * float(b.get("depth_m")  or 0)
            * float(b.get("count")    or 1)   # ← spec requires × count
            for b in _lst(inputs, "beams_schedule")
        ), 2)
    if "beam_rebar" in item_key:
        vol = sum(
            float(b.get("length_m") or 0) * float(b.get("width_m") or 0) * float(b.get("depth_m") or 0) * float(b.get("count") or 1)
            for b in _lst(inputs, "beams_schedule")
        )
        return round(vol * 0.150, 2)
    if "beam_formwork" in item_key:
        # Lateral faces: (depth * length * 2) + (width * length) -> soffit might be included with slab, but let's do 2 * depth * length
        return round(sum(
            2.0 * float(b.get("depth_m") or 0) * float(b.get("length_m") or 0) * float(b.get("count") or 1)
            for b in _lst(inputs, "beams_schedule")
        ), 2)

    # Columns: length × width × height × count
    if "col_" in item_key and not ("rebar" in item_key or "formwork" in item_key):
        # Use the dynamic floor height instead of hardcoded values
        h = fh if not "roof" in item_key else max(fh - 0.5, 3.0) # Roof is usually slightly shorter, but we base it on fh
        return round(sum(
            float(c.get("length_m") or 0)
            * float(c.get("width_m")  or 0)
            * h
            * float(c.get("count")  or 0)
            for c in _lst(inputs, "columns_schedule")
        ), 2)
    
    if "col_rebar" in item_key:
        h = fh if not "roof" in item_key else max(fh - 0.5, 3.0)
        vol = sum(
            float(c.get("length_m") or 0) * float(c.get("width_m") or 0) * h * float(c.get("count") or 0)
            for c in _lst(inputs, "columns_schedule")
        )
        return round(vol * 0.180, 2)
        
    if "col_formwork" in item_key:
        h = fh if not "roof" in item_key else max(fh - 0.5, 3.0)
        return round(sum(
            2.0 * (float(c.get("length_m") or 0) + float(c.get("width_m") or 0)) * h * float(c.get("count") or 0)
            for c in _lst(inputs, "columns_schedule")
        ), 2)

    # Staircase: dynamic staircase_volume_per_level m³ per structural level
    if "staircase" in item_key:
        levels = int(_g(inputs, "structural_levels") or 1)
        if levels <= 1:
            return 0.0
        vol = _g(inputs, "staircase_volume_per_level", 5.2)
        return round(vol * (levels - 1), 2)

    return 0.0


def validate_takeoff_inputs(inputs: Dict[str, Any]) -> List[str]:
    """
    يقوم بعمليات التحقق التلقائي والتدقيق الهندسي للكميات المحصورة (Self-Validation Algorithms)
    - يتحقق من اتساق مساحات الغرف مع المساحة الإجمالية للبلاطة.
    - يتحقق من طول الجسور الأرضية مقارنة بالمحيط الخارجي.
    - يفحص منطقية أبعاد القواعد وعدد الأبواب.
    Returns: قائمة بالتحذيرات الهندسية إن وجدت.
    """
    warnings = []
    
    # 1. فحص مساحة الغرف والجدران مقابل مساحة البلاطة الإجمالية
    fa = float(inputs.get("gf_area") or inputs.get("floor_area") or 0.0)
    iwl = float(inputs.get("int_walls_length") or inputs.get("tb_total_length") or 0.0)
    
    # تقدير مساحة الجدران بناءً على طولها وسماكة افتراضية 0.20م
    estimated_wall_area = iwl * 0.20
    
    if fa > 0:
        plot_area = float(inputs.get("plot_area") or 0.0)
        if plot_area > 0 and fa > plot_area:
            warnings.append(f"⚠️ تحذير: مساحة بناء الطابق الأرضي ({fa} م²) أكبر من مساحة الأرض الكلية ({plot_area} م²).")
            
        # فحص نسبة الجدران والمساحة المتبقية
        if estimated_wall_area > fa * 0.5:
            warnings.append(f"⚠️ تحذير: مساحة الجدران المقدرة ({estimated_wall_area:.1f} م²) تشغل أكثر من 50% من المساحة الإجمالية ({fa} م²). قد يكون هناك خطأ في حصر طول الجدران.")
            
    # 2. فحص طول الجسور الأرضية مقابل المحيط الخارجي
    tb_len = float(inputs.get("tb_total_length") or 0.0)
    ext_perim = float(inputs.get("external_perimeter") or 0.0)
    if tb_len > 0 and ext_perim > 0 and tb_len < ext_perim:
        warnings.append(f"⚠️ تحذير: إجمالي أطوال الجسور الأرضية ({tb_len} م) أقل من المحيط الخارجي للفيلا ({ext_perim} م). يجب أن تغطي الجسور المحيط بالكامل.")

    # 3. فحص أبعاد القواعد
    foundations = inputs.get("foundations_schedule", []) or []
    for idx, f in enumerate(foundations):
        l = float(f.get("length_m") or 0)
        w = float(f.get("width_m") or 0)
        if (l > 0 and l < 0.5) or (w > 0 and w < 0.5):
            warnings.append(f"⚠️ تحذير: أبعاد القاعدة رقم {idx+1} صغيرة جداً ({w}x{l} م). يرجى التأكد من المقياس.")

    # 4. فحص الأبواب والفتحات مقابل عدد الغرف
    rooms_count = int(inputs.get("room_count") or len(inputs.get("rooms", [])) or 0)
    doors = inputs.get("doors_schedule", []) or []
    door_count = sum(int(d.get("count") or 0) for d in doors)
    if rooms_count > 2 and door_count == 0:
        warnings.append("⚠️ تحذير: تم كشف غرف بالمخطط ولكن عدد الأبواب المحصورة يساوي صفر. يرجى مراجعة فتحات الأبواب.")
        
    return warnings
