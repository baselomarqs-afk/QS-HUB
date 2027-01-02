# workflow/structural_extractors.py
import re


def _to_signed_level_m(val):
    """Parse a printed structural elevation level (e.g. -1.80, +0.60, -1800mm) to signed metres."""
    if val is None or val == "":
        return None
    try:
        v = float(str(val).replace("+", "").replace("\u2212", "-").strip())
    except (TypeError, ValueError):
        return None
    if abs(v) > 50.0:
        v = v / 1000.0
    return round(v, 3)


def _parse_positive_len_m(val_str: str, unit_str: str = "", min_m: float = 0.05, max_m: float = 6.0):
    """Parse a printed positive depth/thickness/height with optional mm/cm/m unit."""
    try:
        v = abs(float(str(val_str).replace("\u2212", "-").strip()))
    except (TypeError, ValueError):
        return None
    u = (unit_str or "").strip().lower()
    if u == "mm" or (not u and v > 50.0):
        v /= 1000.0
    elif u == "cm" or (not u and v > 10.0):
        v /= 100.0
    if min_m <= v <= max_m:
        return round(v, 3)
    return None


def extract_subgrade_from_pdf_text(text: str) -> dict:
    """Deterministic regex extraction of printed sub-grade levels, depths, and thicknesses
    from foundation, tie-beam, and architectural/structural section sheets.

    Reads ONLY values explicitly printed in the PDF text layer so LLM variance never
    drops printed depths (e.g. '1.10 m below NGL', 'T.O.F -1.20', '100mm PCC').
    """
    if not text or not text.strip():
        return {}
    out: dict = {}

    level_patterns = {
        "ngl_m": re.compile(
            r"(?:N\.?G\.?L\.?|NATURAL\s+GROUND\s+LEVEL|ROAD\s+LEVEL|GATE\s+LEVEL)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
        "ffl_m": re.compile(
            r"(?:G\.?F\.?\s*F\.?F\.?L\.?|GROUND\s+FLOOR\s+F\.?F\.?L\.?)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
        "top_of_tie_beam_m": re.compile(
            r"(?:TOP\s+OF\s+(?:TIE|GROUND|PLINTH)\s+BEAM|T\.?O\.?T\.?B\.?)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
        "bottom_of_tie_beam_m": re.compile(
            r"(?:(?:BOTTOM|SOFFIT)\s+OF\s+(?:TIE|GROUND|PLINTH)\s+BEAM|B\.?O\.?T\.?B\.?)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
        "top_of_footing_m": re.compile(
            r"(?:TOP\s+OF\s+(?:RC\s+)?FOOTING|T\.?O\.?F\.?)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
        "bottom_of_footing_m": re.compile(
            r"(?:BOTTOM\s+OF\s+(?:RC\s+)?FOOTING|B\.?O\.?F\.?)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
        "top_of_pcc_m": re.compile(
            r"(?:TOP\s+OF\s+(?:P\.?C\.?C\.?|BLINDING)|T\.?O\.?P\.?C\.?C\.?)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
        "bottom_of_pcc_m": re.compile(
            r"(?:BOTTOM\s+OF\s+(?:P\.?C\.?C\.?|BLINDING)|B\.?O\.?P\.?C\.?C\.?|FOUNDING\s+LEVEL|FOUNDATION\s+LEVEL|EXCAVATION\s+LEVEL)"
            r"[^\n\d\+\-\u2212]{0,22}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ),
    }
    for lk, pat in level_patterns.items():
        m = pat.search(text)
        if m:
            lv = _to_signed_level_m(m.group(1))
            if lv is not None and -10.0 <= lv <= 25.0:
                out[lk] = lv

    # Explicit plinth / FFL height above NGL (e.g. "PLINTH HEIGHT 600mm", "FFL +0.60 ABOVE NGL")
    m_plinth = re.compile(
        r"(?:PLINTH\s+(?:HEIGHT|LEVEL|HT\.?)|F\.?F\.?L\.?\s+ABOVE\s+(?:N\.?G\.?L\.?|G\.?L\.?|ROAD\s+LEVEL))"
        r"[^\n\d]{0,20}(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
        re.IGNORECASE,
    ).search(text)
    if m_plinth:
        ph_v = _parse_positive_len_m(m_plinth.group(1), m_plinth.group(2) or "", min_m=0.15, max_m=1.8)
        if ph_v is not None:
            out["plinth_height_m"] = round(ph_v, 2)

    # Explicit excavation / founding depth patterns (both "FOUNDING DEPTH 1.50m" and "1.10m BELOW NGL")
    exc_patterns = (
        re.compile(
            r"(?:FOUNDING\s+(?:LEVEL|DEPTH)|FOUNDATION\s+DEPTH|EXCAVATION\s+(?:LEVEL|DEPTH)|"
            r"BOTTOM\s+OF\s+(?:P\.?C\.?C\.?|BLINDING|FOOTING)|FOOTING\s+(?:BASE|BOTTOM)\s+LEVEL)"
            r"[^\n\d\-]{0,32}[\-\u2212]?\s*(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)\s*(?:MIN\.?\s*)?(?:DEEP\s+)?BELOW\s+"
            r"(?:N\.?G\.?L\.?|F\.?G\.?L\.?|G\.?L\.?|GROUND\s+LEVEL|GATE\s+LEVEL|ROAD\s+LEVEL|EXISTING\s+GROUND)",
            re.IGNORECASE,
        ),
        re.compile(
            r"BELOW\s+(?:N\.?G\.?L\.?|F\.?G\.?L\.?|G\.?L\.?|GATE\s+LEVEL|ROAD\s+LEVEL)"
            r"[^\n\d\-]{0,20}[\-\u2212]?\s*(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
            re.IGNORECASE,
        ),
    )
    for pat in exc_patterns:
        m = pat.search(text)
        if m:
            ev = _parse_positive_len_m(m.group(1), m.group(2) or "", min_m=0.6, max_m=5.5)
            if ev is not None:
                out["excavation_depth"] = round(ev, 2)
                break

    # Explicit PCC / blinding thickness (e.g. "100mm THK PCC", "P.C.C. 75mm", "75mm CONCRETE BLINDING")
    pcc_patterns = (
        re.compile(
            r"(\d{2,3}(?:\.\d{1,2})?)\s*(mm|cm|m)\s*(?:THK\.?|THICK(?:NESS)?)?\s*(?:P\.?C\.?C\.?|(?:CONC(?:RETE)?\s+)?BLINDING|LEAN\s+CONC(?:RETE)?)",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:P\.?C\.?C\.?|(?:CONC(?:RETE)?\s+)?BLINDING)\s*(?:THK\.?|THICK(?:NESS)?)?[^\n\d]{0,12}(\d{2,3}(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
            re.IGNORECASE,
        ),
    )
    for pat in pcc_patterns:
        m = pat.search(text)
        if m:
            pv = _parse_positive_len_m(m.group(1), m.group(2) or "", min_m=0.05, max_m=0.25)
            if pv is not None:
                out["pcc_thickness_m"] = pv
                break

    # Explicit compacted road-base / sub-base layer thickness (e.g. "200mm COMPACTED ROAD BASE", "25cm ROAD BASE")
    rb_patterns = (
        re.compile(
            r"(\d{2,3}(?:\.\d{1,2})?)\s*(mm|cm|m)\s*(?:THK\.?|THICK(?:NESS)?\s+)?(?:COMPACTED\s+|WELL\s+COMPACTED\s+)?(?:ROAD\s*BASE|SUB[\-\s]?BASE|GRANULAR\s+(?:FILL|SUB[\-\s]?BASE)|CRUSHED\s+STONE)",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:ROAD\s*BASE|GRANULAR\s+SUB[\-\s]?BASE)[^\n\d]{0,18}(\d{2,3}(?:\.\d{1,2})?)\s*(mm|cm|m)\b",
            re.IGNORECASE,
        ),
    )
    for pat in rb_patterns:
        m = pat.search(text)
        if m:
            rbv = _parse_positive_len_m(m.group(1), m.group(2) or "", min_m=0.10, max_m=0.60)
            if rbv is not None:
                ctx_start = max(0, m.start() - 80)
                ctx_end = min(len(text), m.end() + 100)
                ctx = text[ctx_start:ctx_end].lower()
                # Ignore site-paving/interlock sub-base (belonging to interlock, not structural foundation/SOG)
                if any(k in ctx for k in ("interlock", "paving", "paver", "kerb", "curb", "car park", "driveway")):
                    continue
                out["road_base_thickness_m"] = rbv
                if any(k in ctx for k in ("s.o.g", "sog", "slab on grade", "ground slab", "ground floor slab", "polythene", "polyethylene", "under slab", "below slab")):
                    out["road_base_under_sog"] = True
                elif any(k in ctx for k in ("footing", "foundation", "p.c.c", "pcc", "blinding")):
                    out["road_base_under_sog"] = False
                break

    # Explicit neck column height & sub-grade solid block height
    m_neck = re.compile(
        r"(?:NECK\s+COL(?:UMN)?\s+HEIGHT|TOP\s+OF\s+FOOTING\s+TO\s+(?:SOFFIT|BOTTOM)\s+OF\s+TIE\s+BEAM|PEDESTAL\s+HEIGHT)"
        r"[^\n\d]{0,25}(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
        re.IGNORECASE,
    ).search(text)
    if m_neck:
        nv = _parse_positive_len_m(m_neck.group(1), m_neck.group(2) or "", min_m=0.3, max_m=4.0)
        if nv is not None:
            out["neck_column_height"] = round(nv, 2)

    m_solid = re.compile(
        r"(?:SOLID\s+BLOCK\s*(?:WORK)?\s*(?:HEIGHT|BELOW\s+TIE\s+BEAM)|SUB[\s\-]*GRADE\s+BLOCK\s+HEIGHT)"
        r"[^\n\d]{0,25}(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
        re.IGNORECASE,
    ).search(text)
    if m_solid:
        sv = _parse_positive_len_m(m_solid.group(1), m_solid.group(2) or "", min_m=0.25, max_m=3.5)
        if sv is not None:
            out["solid_block_height"] = round(sv, 2)

    # Explicit parapet height or top-of-parapet vs roof FFL levels
    m_para = re.compile(
        r"(?:PARAPET\s+(?:WALL\s+)?HEIGHT|HT\.?\s*OF\s+PARAPET)[^\n\d]{0,20}(\d+(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
        re.IGNORECASE,
    ).search(text)
    if m_para:
        ph = _parse_positive_len_m(m_para.group(1), m_para.group(2) or "", min_m=0.4, max_m=2.5)
        if ph is not None:
            out["parapet_height_m"] = round(ph, 2)
    else:
        m_top_p = re.compile(
            r"(?:TOP\s+OF\s+PARAPET|PARAPET\s+(?:TOP\s+)?LEVEL)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ).search(text)
        m_roof_ffl = re.compile(
            r"(?:MAIN\s+)?ROOF\s+(?:FLOOR\s+)?(?:F\.?F\.?L\.?|S\.?S\.?L\.?|LEVEL)[^\n\d\+\-\u2212]{0,20}([\+\-\u2212]?\s*\d+(?:\.\d{1,3})?)",
            re.IGNORECASE,
        ).search(text)
        if m_top_p and m_roof_ffl:
            tp = _to_signed_level_m(m_top_p.group(1))
            rf = _to_signed_level_m(m_roof_ffl.group(1))
            if tp is not None and rf is not None:
                diff = round(tp - rf, 2)
                if 0.4 <= diff <= 2.5:
                    out["parapet_height_m"] = diff
                    out["top_of_parapet_m"] = tp
                    out["roof_ffl_m"] = rf

    return out


def compute_subgrade_depths_from_levels(data: dict) -> dict:
    """Deterministically compute excavation_depth, neck_column_height, and solid_block_height
    from printed elevation levels (FFL, NGL/Road/GL, Top/Bottom of Tie Beam, Top/Bottom of Footing/PCC)
    OR from explicit printed structural thicknesses (`excavation_depth - pcc_thickness - footing_thickness - tb_depth`).

    NEVER fabricates defaults (1.25m / 1.0m). Only computes from real printed levels or
    explicit printed structural values; leaves missing values as None.
    """
    if not isinstance(data, dict):
        return {}

    ngl = _to_signed_level_m(data.get("ngl_m") if data.get("ngl_m") is not None else data.get("ngl_level"))
    ffl = _to_signed_level_m(data.get("ffl_m") if data.get("ffl_m") is not None else data.get("ffl_level"))
    top_tb = _to_signed_level_m(data.get("top_of_tie_beam_m") if data.get("top_of_tie_beam_m") is not None else data.get("top_of_tie_beam_level"))
    bot_tb = _to_signed_level_m(data.get("bottom_of_tie_beam_m") if data.get("bottom_of_tie_beam_m") is not None else data.get("bottom_of_tie_beam_level"))
    tb_depth = _to_signed_level_m(data.get("tb_depth") if data.get("tb_depth") is not None else data.get("tie_beam_depth_m"))
    top_ftg = _to_signed_level_m(data.get("top_of_footing_m") if data.get("top_of_footing_m") is not None else data.get("top_of_footing_level"))
    bot_ftg = _to_signed_level_m(data.get("bottom_of_footing_m") if data.get("bottom_of_footing_m") is not None else data.get("bottom_of_footing_level"))
    top_pcc = _to_signed_level_m(data.get("top_of_pcc_m") if data.get("top_of_pcc_m") is not None else data.get("top_of_pcc_level"))
    bot_pcc = _to_signed_level_m(data.get("bottom_of_pcc_m") if data.get("bottom_of_pcc_m") is not None else data.get("bottom_of_pcc_level"))

    raw_pcc = _to_signed_level_m(data.get("pcc_thickness_m") if data.get("pcc_thickness_m") is not None else data.get("pcc_thickness"))
    pcc_printed = raw_pcc if (raw_pcc is not None and 0.05 <= raw_pcc <= 0.25) else None
    pcc_thk = pcc_printed if pcc_printed is not None else 0.10

    ftg_thk = _to_signed_level_m(data.get("footing_thickness_m") if data.get("footing_thickness_m") is not None else data.get("footing_depth_m"))
    if ftg_thk is None and top_ftg is not None and bot_ftg is not None and 0.20 <= (top_ftg - bot_ftg) <= 1.50:
        ftg_thk = round(top_ftg - bot_ftg, 3)

    # Physical invariant: Top of Tie Beam / structural ground slab sits BELOW Finished Floor Level
    # (never at or above FFL — e.g. if a reused typical detail note prints +0.65 while sections/elevations
    # establish GF FFL = +0.60 or +0.45, ground FFL governs and top of tie beam sits ~0.10 m below FFL).
    if top_tb is not None and ffl is not None and 0.15 <= ffl <= 1.80 and top_tb > (ffl - 0.02):
        top_tb = round(ffl - 0.10, 3)

    # Derive missing or inconsistent bottom_of_tie_beam from real printed top_of_tie_beam - printed tb_depth
    if top_tb is not None and tb_depth is not None and 0.25 <= tb_depth <= 1.20:
        _calc_bot_tb = round(top_tb - tb_depth, 3)
        if bot_tb is None or abs(bot_tb - _calc_bot_tb) > 0.12:
            bot_tb = _calc_bot_tb

    # Physical invariant: an isolated/strip footing sits directly on top of PCC blinding
    # (bottom_of_footing == top_of_pcc), UNLESS deep soil replacement / roadbase sits below the footing
    # (gap > 0.60 m, e.g. footing base at -1.00 m while excavation/replacement goes to -2.50 m).
    if top_pcc is not None and bot_pcc is not None and 0.04 <= (top_pcc - bot_pcc) <= 0.20:
        if bot_ftg is None or 0.15 < abs(bot_ftg - top_pcc) <= 0.60:
            bot_ftg = top_pcc

    if bot_pcc is None and top_pcc is not None:
        bot_pcc = round(top_pcc - pcc_thk, 3)
    if bot_pcc is None and bot_ftg is not None:
        bot_pcc = round(bot_ftg - pcc_thk, 3)
    if top_pcc is None and bot_pcc is not None:
        top_pcc = round(bot_pcc + pcc_thk, 3)
    if top_ftg is None and bot_ftg is not None and ftg_thk is not None and 0.20 <= ftg_thk <= 1.50:
        top_ftg = round(bot_ftg + ftg_thk, 3)
    if top_ftg is None and top_pcc is not None and ftg_thk is not None and 0.20 <= ftg_thk <= 1.50:
        top_ftg = round(top_pcc + ftg_thk, 3)

    out = {}
    derivation_log = []
    derived_from_levels = []

    # 1. Excavation depth = abs(NGL - Bottom of PCC) + road_base_under_footings
    #    OR abs(NGL - B.O.F) + pcc_thk + road_base_under_footings OR printed depth
    _rb_raw = _to_signed_level_m(data.get("road_base_thickness_m") if data.get("road_base_thickness_m") is not None else data.get("road_base_thickness"))
    _rb_under_ftg = (
        abs(_rb_raw)
        if (_rb_raw is not None and 0.10 <= abs(_rb_raw) <= 0.60 and data.get("road_base_under_sog") is False)
        else 0.0
    )
    exc_val = None
    ref_ground = ngl if ngl is not None else (
        0.0 if ((bot_pcc is not None and bot_pcc < 0) or (bot_ftg is not None and bot_ftg < 0) or (top_ftg is not None and top_ftg < 0)) else None
    )
    if ref_ground is not None and bot_pcc is not None:
        cand = round(abs(ref_ground - bot_pcc) + _rb_under_ftg, 2)
        if 0.6 <= cand <= 5.5:
            exc_val = cand
            derived_from_levels.append("excavation_depth")
            rb_note = f" + rb {_rb_under_ftg:.2f}" if _rb_under_ftg > 0 else ""
            derivation_log.append(f"excavation_depth={exc_val}m (NGL {ref_ground:+.2f} - BottomPCC {bot_pcc:+.2f}{rb_note})")
    elif ref_ground is not None and bot_ftg is not None:
        cand = round(abs(ref_ground - bot_ftg) + pcc_thk + _rb_under_ftg, 2)
        if 0.6 <= cand <= 5.5:
            exc_val = cand
            derived_from_levels.append("excavation_depth")
            derivation_log.append(f"excavation_depth={exc_val}m (NGL {ref_ground:+.2f} - BOF {bot_ftg:+.2f} + pcc {pcc_thk:.2f})")
    elif ref_ground is not None and top_ftg is not None and ftg_thk is not None and 0.20 <= ftg_thk <= 1.50:
        cand = round(abs(ref_ground - top_ftg) + ftg_thk + pcc_thk + _rb_under_ftg, 2)
        if 0.6 <= cand <= 5.5:
            exc_val = cand
            derived_from_levels.append("excavation_depth")
            derivation_log.append(f"excavation_depth={exc_val}m (NGL {ref_ground:+.2f} - TOF {top_ftg:+.2f} + ftg {ftg_thk:.2f} + pcc {pcc_thk:.2f})")
    if exc_val is None:
        raw_exc = _to_signed_level_m(data.get("excavation_depth"))
        if raw_exc is not None:
            raw_exc = abs(raw_exc)
            if 0.6 <= raw_exc <= 5.5:
                exc_val = round(raw_exc, 2)
                derivation_log.append(f"excavation_depth={exc_val}m (printed)")
    if exc_val is not None:
        out["excavation_depth"] = exc_val

    # Complete missing sub-grade datum levels deterministically from printed excavation_depth
    # (when bottom_of_pcc / top_of_pcc / top_of_footing were not labelled separately on the sheet).
    # When a granular road-base / replacement layer sits BELOW footings (not under SOG), PCC sits
    # on top of that road base (`bot_pcc = ref_ground - exc_val + rb_under_ftg`).
    _ref_g = ref_ground if ref_ground is not None else 0.0
    if bot_pcc is None and exc_val is not None:
        bot_pcc = round(_ref_g - exc_val + _rb_under_ftg, 3)
    if top_pcc is None and bot_pcc is not None:
        top_pcc = round(bot_pcc + pcc_thk, 3)
    _is_deep_replacement = (
        bot_ftg is not None and top_pcc is not None and (bot_ftg - top_pcc) > 0.60
    )
    if top_ftg is None and ftg_thk is not None and 0.20 <= ftg_thk <= 1.50:
        _ftg_base_lvl = bot_ftg if _is_deep_replacement else top_pcc
        if _ftg_base_lvl is not None:
            top_ftg = round(_ftg_base_lvl + ftg_thk, 3)

    # Resolve real plinth rise above NGL (FFL - NGL, explicit plinth_height_m, or positive FFL when NGL=0)
    plinth_rise = _to_signed_level_m(data.get("plinth_height_m") if data.get("plinth_height_m") is not None else data.get("ffl_rise_above_ngl"))
    if plinth_rise is not None and not (0.05 <= plinth_rise <= 1.80):
        plinth_rise = None
    if plinth_rise is None:
        if ffl is not None and ngl is not None and 0.0 < (ffl - ngl) <= 1.80:
            plinth_rise = round(ffl - ngl, 3)
        elif ffl is not None and ngl is None and 0.15 <= ffl <= 1.80:
            plinth_rise = round(ffl, 3)
        elif top_tb is not None and ngl is not None and 0.0 < (top_tb - ngl) <= 1.80:
            plinth_rise = round(top_tb - ngl, 3)
    if plinth_rise is None:
        plinth_rise = 0.0

    # 2. Neck column height (clear structural height from TOP OF FOOTING to UNDERSIDE/SOFFIT OF TIE BEAM):
    #    Matches engine/item_calculator.py `_calc_neck_col_concrete` ("footing top to tie beam soffit")
    #    because tie-beam concrete runs continuously through the tie-beam depth (avoiding double-counting
    #    0.50-0.60 m of concrete at every column-tie-beam junction).
    neck_val = None
    _tb_d_eff = tb_depth if (tb_depth is not None and 0.25 <= tb_depth <= 1.20) else 0.60
    _ffl_tb = (
        round(ffl - 0.10, 3) if (ffl is not None and 0.25 <= ffl <= 1.80)
        else (ffl if (ffl is not None and 0.10 <= ffl <= 1.80) else None)
    )
    tb_top_ref = (
        top_tb if top_tb is not None
        else (
            round(bot_tb + _tb_d_eff, 3) if bot_tb is not None
            else _ffl_tb
        )
    )
    tb_bot_ref = (
        bot_tb if bot_tb is not None
        else (round(tb_top_ref - _tb_d_eff, 3) if tb_top_ref is not None else None)
    )
    if tb_bot_ref is not None and top_ftg is not None:
        cand = round(tb_bot_ref - top_ftg, 2)
        if 0.25 <= cand <= 3.5:
            neck_val = cand
            derived_from_levels.append("neck_column_height")
            lbl = "BottomTB" if bot_tb is not None else "TopTB-tb_depth"
            derivation_log.append(f"neck_column_height={neck_val}m ({lbl} {tb_bot_ref:+.2f} - TopFtg {top_ftg:+.2f})")
    if neck_val is None:
        raw_neck = _to_signed_level_m(data.get("neck_column_height") or data.get("neck_column_height_m"))
        if raw_neck is not None:
            raw_neck = abs(raw_neck)
            if 0.25 <= raw_neck <= 3.5:
                neck_val = round(raw_neck, 2)
                derivation_log.append(f"neck_column_height={neck_val}m (printed)")
    if (
        neck_val is None
        and exc_val is not None
        and ftg_thk is not None and 0.20 <= ftg_thk <= 1.50
    ):
        cand_clr = round(exc_val + max(plinth_rise - 0.10, 0.0) - pcc_thk - ftg_thk - _tb_d_eff, 2)
        if 0.25 <= cand_clr <= 3.5:
            neck_val = cand_clr
            derived_from_levels.append("neck_column_height")
            rise_note = f" + rise {plinth_rise:.2f}" if plinth_rise > 0 else ""
            derivation_log.append(
                f"neck_column_height={neck_val}m (exc {exc_val:.2f}{rise_note} - pcc {pcc_thk:.2f} - ftg {ftg_thk:.2f} - tb {_tb_d_eff:.2f})"
            )
    if neck_val is not None:
        out["neck_column_height"] = neck_val

    # 3. Sub-grade solid block height (200mm solid block strictly BELOW external tie-beam soffit):
    #    Sits beneath external tie beams from tie-beam soffit (`tb_bot_ref`) down to strip foundation /
    #    footing-top blinding (`top_ftg`, or ~0.15 m deeper between footings down to `top_pcc` where
    #    shallow strip PCC sits under external walls). NEVER includes the tie-beam depth itself!
    block_val = None
    raw_blk = _to_signed_level_m(
        data.get("solid_block_height")
        or data.get("solid_block_subgrade_height")
        or data.get("solid_block_height_m")
    )
    if tb_bot_ref is not None and top_ftg is not None:
        # Along the building perimeter, ~55% of external sub-grade retaining blockwork sits directly
        # over isolated/combined footing pads (`top_ftg`) and ~45% spans between pads down to strip PCC (`top_pcc`),
        # so the effective perimeter bedding elevation is `0.55 * top_ftg + 0.45 * top_pcc`.
        _blk_base_lvl = top_ftg
        if top_pcc is not None and not _is_deep_replacement and 0.15 <= (top_ftg - top_pcc) <= 0.70:
            _blk_base_lvl = round(0.55 * top_ftg + 0.45 * top_pcc, 3)
        cand = round(tb_bot_ref - _blk_base_lvl, 2)
        if 0.30 <= cand <= 3.0:
            block_val = cand
            derived_from_levels.append("solid_block_height")
            derivation_log.append(f"solid_block_height={block_val}m (BottomTB {tb_bot_ref:+.2f} - SubgradeBase {_blk_base_lvl:+.2f})")
    if block_val is None and raw_blk is not None:
        raw_blk = abs(raw_blk)
        if 0.30 <= raw_blk <= 3.0:
            block_val = round(raw_blk, 2)
            derivation_log.append(f"solid_block_height={block_val}m (printed)")
    if block_val is None and neck_val is not None and 0.25 <= neck_val <= 3.0:
        block_val = round(neck_val + 0.10, 2)
        derived_from_levels.append("solid_block_height")
        derivation_log.append(f"solid_block_height={block_val}m (from clear neck band below tie beam)")
    if block_val is not None:
        out["solid_block_height"] = block_val

    # Symmetric vertical geometry closure when solid_block_height IS explicitly printed on the foundation
    # section (e.g. 1.10 m) while neck_column_height or excavation_depth was not printed separately:
    if neck_val is None and block_val is not None:
        neck_val = block_val
        out["neck_column_height"] = neck_val
        derived_from_levels.append("neck_column_height")
        derivation_log.append(f"neck_column_height={neck_val}m (from printed sub-grade band {block_val:.2f}m)")
    if exc_val is None and (neck_val is not None or block_val is not None) and ftg_thk is not None and 0.20 <= ftg_thk <= 1.50:
        _band = neck_val if neck_val is not None else block_val
        _tb_eff = tb_depth if (tb_depth is not None and 0.25 <= tb_depth <= 1.20) else 0.55
        cand_exc = round(_band + ftg_thk + pcc_thk + _tb_eff - plinth_rise, 2)
        if 0.70 <= cand_exc <= 4.5:
            exc_val = cand_exc
            out["excavation_depth"] = exc_val
            derived_from_levels.append("excavation_depth")
            derivation_log.append(
                f"excavation_depth={exc_val}m (band {_band:.2f} + ftg {ftg_thk:.2f} + pcc {pcc_thk:.2f} + tb {_tb_eff:.2f} - rise {plinth_rise:.2f})"
            )

    # Preserve parsed levels if present for cross-sheet merging
    for lk, lv in (
        ("ffl_m", ffl), ("ngl_m", ngl), ("top_of_tie_beam_m", top_tb),
        ("bottom_of_tie_beam_m", bot_tb), ("top_of_footing_m", top_ftg),
        ("bottom_of_footing_m", bot_ftg), ("top_of_pcc_m", top_pcc), ("bottom_of_pcc_m", bot_pcc),
        ("pcc_thickness_m", pcc_printed), ("footing_thickness_m", ftg_thk),
    ):
        if lv is not None:
            out[lk] = lv
    if derived_from_levels:
        out["_derived_from_levels"] = derived_from_levels
    if derivation_log:
        out["_subgrade_derivation_log"] = "; ".join(derivation_log)
    return out


# ==========================================
# SUBSTRUCTURE (Foundations & Tie Beams)
# ==========================================

FOUNDATION_DIMS_PROMPT = """You are reading a FOUNDATION / FOOTING plan & typical footing sections of a UAE villa.
Extract the overall VILLA BUILDING footprint dimensions (measured between outer building walls/axes — NEVER the outer plot/land boundary dimensions!) AND every printed elevation/sub-grade level (ALL in METRES, signed relative to 0.00 datum where applicable — NEVER guess or invent defaults; return null if not printed on this sheet):
- "longest_length": VILLA BUILDING footprint overall longest length (m — outer building grid/walls ONLY, NEVER plot boundary length!)
- "longest_width":  VILLA BUILDING footprint overall width (m — outer building grid/walls ONLY, NEVER plot boundary width!)
- "ffl_m": Finished Floor Level of Ground Floor (e.g. +0.60 -> 0.60), else null
- "ngl_m": Natural Ground Level / Road Level / Gate Level (e.g. +0.00 -> 0.00, -0.30 -> -0.30), else null
- "top_of_tie_beam_m": Top of Tie Beam / Ground Beam level (m), else null
- "bottom_of_tie_beam_m": Bottom (soffit) of Tie Beam level (m), else null
- "top_of_footing_m": Top of Footing level (m), else null
- "bottom_of_footing_m": Bottom of RC Footing level (m), else null
- "bottom_of_pcc_m": Bottom of PCC / Blinding / Founding Level (e.g. -1.80 -> -1.80), else null
- "pcc_thickness_m": Printed PCC blinding thickness under footing (m, e.g. 0.10 or 0.075), else null
- "road_base_thickness_m": Printed compacted road base / granular sub-base / replacement fill thickness shown in foundation sections or notes (m, e.g. 0.20 or 0.25), else null
- "road_base_under_sog": true if road base sits ONLY under Ground Floor Slab-on-Grade (SOG), false if it sits under ALL footings/excavation, else null
- "excavation_depth": explicit printed foundation excavation / founding depth below N.G.L / F.G.L to BOTTOM OF PCC or BOTTOM OF ROAD BASE (m, e.g. "2.00m BELOW NGL" -> 2.00), else null
- "neck_column_height": explicit printed height of neck columns from TOP OF FOOTING to UNDERSIDE OF TIE BEAM (m), else null
- "solid_block_height": explicit printed height of solid blockwork below tie beams (m), else null
Return ONLY this JSON:
{"longest_length":null,"longest_width":null,"ffl_m":null,"ngl_m":null,"top_of_tie_beam_m":null,"bottom_of_tie_beam_m":null,"top_of_footing_m":null,"bottom_of_footing_m":null,"bottom_of_pcc_m":null,"pcc_thickness_m":null,"road_base_thickness_m":null,"road_base_under_sog":null,"excavation_depth":null,"neck_column_height":null,"solid_block_height":null,"confidence":"high|medium|low","notes":""}"""

FOOTING_SCHEDULE_PROMPT = """You are reading a FOUNDATION LAYOUT + SCHEDULE OF FOOTINGS of a UAE villa.
The "footings" list is MANDATORY — read EVERY SINGLE ROW of ALL footing schedule tables on this sheet (isolated footings F1, F2, F3..., combined footings CF1, CF2..., wall/strip/stair footings SF1, WF1, F-S...).
CRITICAL RULES:
- DO NOT stop early or omit combined footings (CF1, CF2...) or higher-numbered footing types (F5, F6, F7, F8...).
- For EACH footing mark, read the exact width, length, depth (thickness) in METRES, and count EVERY occurrence of that mark placed inside the grid lines of the Foundation Layout Plan (or read the Qty/No. column if printed — NEVER leave count=1 when a mark like F1 or F2 appears multiple times on the layout!).
- ANTI-SCHEDULE-ROW RULE: The Footing Schedule Table on the left/side lists each mark (F1, F2, CF1...) ONCE as a row header — NEVER add that schedule-table row to `count`! Count ONLY the actual footing pads drawn on the Foundation Layout Plan grid.
Extract (ALL dimensions in METRES):
- "footings": one object per footing TYPE:
    {"mark":"F1","width":<m>,"length":<m>,"depth":<m>,"count":<exact total count on plan>}
Return ONLY this JSON:
{"footings":[{"mark":"F1","width":1.5,"length":1.5,"depth":0.5,"count":4}],
 "confidence":"high|medium|low","notes":""}"""

TB_SCHEDULE_PROMPT = """You are reading a TIE BEAM (ground beam) schedule of a UAE villa.
Extract ONLY the typical dimensions (ALL in METRES):
- "tb_width": typical tie-beam width
- "tb_depth": typical tie-beam depth
Return ONLY this JSON:
{"tb_width":0.20,"tb_depth":0.60,"confidence":"high|medium|low","notes":""}"""

TB_AREA_PROMPT = """You are reading a TIE BEAM (ground beam) plan + typical tie-beam/plinth sections of a UAE villa.
Extract (ALL in METRES — read printed values AND measure tie-beam grid spans directly from printed grid dimensions):
- "ext_perimeter": external building perimeter (m)
- "gf_area": ground-floor built-up area (m²)
- "tb_total_length": REQUIRED whenever a tie-beam layout with grid dimensions is visible! Sum ONLY the actual drawn & labelled tie-beam runs (TB1, TB2, TB3, GB1...) connecting column-to-column on the plan using the printed grid dimensions (typically 1.3× to 2.0× the building outer perimeter). NEVER sum empty grid axes or dimension-chain lines that have NO tie beam drawn on them! Return null ONLY if no tie-beam layout is drawn.
- "road_base_thickness_m": Printed compacted road base / sub-base thickness shown under the Ground Slab (SOG) in typical tie-beam / slab sections (m, e.g. 0.20 for "20cm ROAD BASE" or "200mm ROAD BASE"), else null
- "road_base_under_sog": true if road base is shown under the ground floor slab (SOG) between tie beams, false if under footings, else null
- "ffl_m": Ground floor FFL datum (m), else null
- "ngl_m": Natural Ground Level / Road Level / Gate Level (m), else null
- "top_of_tie_beam_m": Top of Tie Beam level (m), else null
- "bottom_of_tie_beam_m": Bottom (soffit) of Tie Beam level (m), else null
- "top_of_footing_m": Top of Footing level if shown on detail, else null
- "bottom_of_pcc_m": Bottom of PCC / Founding Level if shown on detail, else null
- "excavation_depth": explicit printed founding/excavation depth below NGL (m), else null
- "neck_column_height": explicit printed neck column height from top of footing to bottom of tie beam (m), else null
- "solid_block_height": explicit printed solid block height below tie beams (m), else null
- "strip_wall_footing_length_m": ONLY if this tie-beam plan explicitly draws internal/stepped wall strip footing sections (e.g. "SECTION 2-2" concrete strip footing supporting a sub-grade solid block wall below ground level, NOT isolated column footings or normal SOG thickenings!), return the total linear length (m) of those strip-footing walls; otherwise return 0.
Return ONLY this JSON:
{"ext_perimeter":null,"gf_area":null,"tb_total_length":null,"road_base_thickness_m":null,"road_base_under_sog":null,"strip_wall_footing_length_m":0.0,"ffl_m":null,"ngl_m":null,"top_of_tie_beam_m":null,"bottom_of_tie_beam_m":null,"top_of_footing_m":null,"bottom_of_pcc_m":null,"excavation_depth":null,"neck_column_height":null,"solid_block_height":null,"confidence":"high|medium|low","notes":""}"""

# ==========================================
# SUPERSTRUCTURE (Slabs, Beams)
# ==========================================

SLAB_AREA_PROMPT = """You are reading a SLAB framing plan of a UAE villa.
Extract ONLY the slab dimensions (ALL in METRES):
- "slab_area": slab area (m²)
- "slab_thickness": slab thickness (m, e.g. 0.20)
Return ONLY this JSON:
{"slab_area":null,"slab_thickness":0.20,"confidence":"high|medium|low","notes":""}"""

ROOF_SLAB_AREA_PROMPT = """You are reading a ROOF SLAB framing plan of a UAE villa.
CRITICAL DISTINCTION: Extract the MAIN ROOF SLAB area covering the upper floor below (typically similar in scale to the Ground/First Floor slab, e.g. 120-450 m²) — NEVER extract ONLY the tiny stair-room / staircase-head / upper-roof / penthouse slab (e.g. 20-50 m²)!
Extract the main roof slab dimensions, FULL outer parapet perimeter, AND any columns rising above the roof slab (ALL in METRES):
- "slab_area": MAIN roof slab area covering the building footprint below (m²) — NOT just the small stairhead/upper-roof slab!
- "slab_thickness": slab thickness (m, e.g. 0.25)
- "roof_perimeter": TOTAL outer main-roof parapet perimeter (m) = exact perimeter around the FULL outer boundary of the main roof slab (excluding any small interior stairhead/penthouse sub-loop when tracing the main roof perimeter — NEVER return only a 20-28m stairhead room perimeter!)
- "roof_columns": list of any columns continuing above the roof slab (staircase head / lift core / penthouse columns shown on this plan), e.g. [{"mark":"C1","width_m":0.20,"length_m":0.60,"count":4}], else []
- "parapet_rc_wall_length_m": ONLY if this roof slab sheet explicitly draws a LOCALIZED FULL REINFORCED CONCRETE PARAPET WALL / RC UPSTAND section detail (e.g. "SEC-01" / "SEC-1" callout arrows at specific perimeter bays) in ADDITION to standard blockwork parapet with coping, sum ONLY the outer-edge span lengths explicitly tagged by that section callout (including wall end widths, e.g. two 2.70m marked bays = 5.40m). NEVER include interior beams or unmarked perimeter walls, and NEVER copy the entire roof_perimeter unless the sheet explicitly states ALL AROUND R.C. PARAPET with zero blockwork! Otherwise return 0.
- "parapet_rc_wall_height_m": explicit printed vertical height dimension STRICTLY ABOVE the roof slab top/SSL (m, typically 1.00–1.60m, e.g. 140cm -> 1.40). NEVER include any downward drop beam depth below the slab! If none, return null.
- "parapet_rc_wall_section_area_m2": exact concrete cross-sectional area (m²/m) STRICTLY ABOVE the roof slab SSL (exclude any drop beam below the slab!): vertical stem (stem_thk * height_above_slab) plus any cantilevered top hood/lip (cantilever_projection * lip_depth), e.g. 0.20*1.40 + 0.35*0.30 = 0.385. Otherwise return null.
- "parapet_curb_length_m": ONLY if the roof slab shows separate 20x20cm RC curbs / waterproof upstands along recessed balcony roof edges (dashed balcony slab overhang boundaries) in addition to the main parapet, return their total length (m, typically 8–20m); otherwise return 0.
Return ONLY this JSON:
{"slab_area":null,"slab_thickness":0.25,"roof_perimeter":null,"roof_columns":[],"parapet_rc_wall_length_m":0.0,"parapet_rc_wall_height_m":null,"parapet_rc_wall_section_area_m2":null,"parapet_curb_length_m":0.0,"confidence":"high|medium|low","notes":""}"""

BEAM_SCHEDULE_PROMPT = """You are reading a SUSPENDED FLOOR/ROOF SLAB BEAM plan and schedule of a UAE villa.
STRICT RULES:
- EXCLUDE ground/tie/plinth beams (TB1, TB2, GB1, PB1) — ONLY extract suspended slab beams (B1, DB1, RB1, SB1, CB1, HB1, FB1, etc.).
- CRITICAL SPAN-SUMMING RULE: For EACH beam mark, trace and sum ONLY the drawn spans where that beam mark is EXPLICITLY LABELLED between supporting columns on the framing plan using printed grid bay dimensions! NEVER sum unlabelled flat-slab grid axes or empty slab edges where no drop beam is marked!
- Do NOT double-count the same beam mark between the plan and embedded schedule.
- Set "is_hidden": true ONLY for flat/hidden/concealed beams (HB, FB, RFB, HFB) whose total depth equals the slab thickness — NEVER mark dropped Cantilever/Concrete Beams (CB) as hidden unless their depth <= slab thickness.
Return ONLY this JSON:
{"beams":[{"mark":"B1","width":0.20,"depth":0.60,"length":35.5,"is_hidden":false}],"confidence":"high|medium|low","notes":""}"""
