# workflow/structural_extractors.py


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


def compute_subgrade_depths_from_levels(data: dict) -> dict:
    """Deterministically compute excavation_depth, neck_column_height, and solid_block_height
    from printed elevation levels (FFL, NGL/Road/GL, Top/Bottom of Tie Beam, Top/Bottom of Footing/PCC).

    NEVER fabricates defaults (1.25m / 1.0m). Only computes from real printed levels or
    explicit printed depth notes; leaves missing values as None.
    """
    if not isinstance(data, dict):
        return {}

    ngl = _to_signed_level_m(data.get("ngl_m"))
    ffl = _to_signed_level_m(data.get("ffl_m"))
    top_tb = _to_signed_level_m(data.get("top_of_tie_beam_m"))
    bot_tb = _to_signed_level_m(data.get("bottom_of_tie_beam_m"))
    top_ftg = _to_signed_level_m(data.get("top_of_footing_m"))
    bot_ftg = _to_signed_level_m(data.get("bottom_of_footing_m"))
    bot_pcc = _to_signed_level_m(data.get("bottom_of_pcc_m"))
    pcc_thk = _to_signed_level_m(data.get("pcc_thickness_m"))
    if pcc_thk is None or not (0.05 <= pcc_thk <= 0.25):
        pcc_thk = 0.10

    if bot_pcc is None and bot_ftg is not None:
        bot_pcc = round(bot_ftg - pcc_thk, 3)

    out = {}

    # 1. Excavation depth = NGL - Bottom of PCC (or explicit printed depth below NGL)
    exc_val = None
    ref_ground = ngl if ngl is not None else (0.0 if (bot_pcc is not None and bot_pcc < 0) else None)
    if ref_ground is not None and bot_pcc is not None:
        cand = round(ref_ground - bot_pcc, 2)
        if 0.6 <= cand <= 5.5:
            exc_val = cand
    if exc_val is None:
        raw_exc = _to_signed_level_m(data.get("excavation_depth"))
        if raw_exc is not None:
            raw_exc = abs(raw_exc)
            if 0.6 <= raw_exc <= 5.5:
                exc_val = round(raw_exc, 2)
    if exc_val is not None:
        out["excavation_depth"] = exc_val

    # 2. Neck column height = Bottom of Tie Beam - Top of Footing (or Top of Tie Beam - Top of Footing)
    neck_val = None
    tb_ref = bot_tb if bot_tb is not None else top_tb
    if tb_ref is not None and top_ftg is not None:
        cand = round(tb_ref - top_ftg, 2)
        if 0.3 <= cand <= 4.0:
            neck_val = cand
    if neck_val is None:
        raw_neck = _to_signed_level_m(data.get("neck_column_height") or data.get("neck_column_height_m"))
        if raw_neck is not None:
            raw_neck = abs(raw_neck)
            if 0.3 <= raw_neck <= 4.0:
                neck_val = round(raw_neck, 2)
    if neck_val is not None:
        out["neck_column_height"] = neck_val

    # 3. Sub-grade solid block height = Bottom of Tie Beam - Top of Footing (or explicit printed note)
    block_val = None
    if bot_tb is not None and top_ftg is not None:
        cand = round(bot_tb - top_ftg, 2)
        if 0.25 <= cand <= 3.5:
            block_val = cand
    if block_val is None:
        raw_blk = _to_signed_level_m(data.get("solid_block_height") or data.get("solid_block_height_m"))
        if raw_blk is not None:
            raw_blk = abs(raw_blk)
            if 0.25 <= raw_blk <= 3.5:
                block_val = round(raw_blk, 2)
    if block_val is not None:
        out["solid_block_height"] = block_val

    # Preserve parsed levels if present for cross-sheet merging
    for lk, lv in (
        ("ffl_m", ffl), ("ngl_m", ngl), ("top_of_tie_beam_m", top_tb),
        ("bottom_of_tie_beam_m", bot_tb), ("top_of_footing_m", top_ftg),
        ("bottom_of_footing_m", bot_ftg), ("bottom_of_pcc_m", bot_pcc),
    ):
        if lv is not None:
            out[lk] = lv
    return out


# ==========================================
# SUBSTRUCTURE (Foundations & Tie Beams)
# ==========================================

FOUNDATION_DIMS_PROMPT = """You are reading a FOUNDATION / FOOTING plan & typical footing sections of a UAE villa.
Extract the overall building boundary dimensions AND every printed elevation/sub-grade level (ALL in METRES, signed relative to 0.00 datum where applicable — NEVER guess or invent defaults; return null if not printed on this sheet):
- "longest_length": building footprint overall longest length (m)
- "longest_width":  building footprint overall width (m)
- "ffl_m": Finished Floor Level of Ground Floor (e.g. +0.60 -> 0.60), else null
- "ngl_m": Natural Ground Level / Road Level / Gate Level (e.g. +0.00 -> 0.00, -0.30 -> -0.30), else null
- "top_of_tie_beam_m": Top of Tie Beam / Ground Beam level (m), else null
- "bottom_of_tie_beam_m": Bottom (soffit) of Tie Beam level (m), else null
- "top_of_footing_m": Top of Footing level (m), else null
- "bottom_of_footing_m": Bottom of RC Footing level (m), else null
- "bottom_of_pcc_m": Bottom of PCC / Blinding / Founding Level (e.g. -1.80 -> -1.80), else null
- "excavation_depth": explicit printed foundation excavation / founding depth below N.G.L / F.G.L to BOTTOM OF PCC (m, e.g. "2.00m BELOW NGL" -> 2.00), else null
- "neck_column_height": explicit printed height of neck columns from TOP OF FOOTING to UNDERSIDE OF TIE BEAM (m), else null
- "solid_block_height": explicit printed height of solid blockwork below tie beams (m), else null
Return ONLY this JSON:
{"longest_length":null,"longest_width":null,"ffl_m":null,"ngl_m":null,"top_of_tie_beam_m":null,"bottom_of_tie_beam_m":null,"top_of_footing_m":null,"bottom_of_footing_m":null,"bottom_of_pcc_m":null,"excavation_depth":null,"neck_column_height":null,"solid_block_height":null,"confidence":"high|medium|low","notes":""}"""

FOOTING_SCHEDULE_PROMPT = """You are reading a SCHEDULE OF FOOTINGS of a UAE villa.
The "footings" list is MANDATORY — read every row of the table.
Extract (ALL dimensions in METRES):
- "footings": one object per footing TYPE (F1, F2, CF1 …):
    {"mark":"F1","width":<m>,"length":<m>,"depth":<m>,"count":<how many>}
Return ONLY this JSON:
{"footings":[{"mark":"F1","width":1.5,"length":1.5,"depth":0.5,"count":4}],
 "confidence":"high|medium|low","notes":""}"""

TB_SCHEDULE_PROMPT = """You are reading a TIE BEAM (ground beam) schedule of a UAE villa.
Extract ONLY the typical dimensions (ALL in METRES):
- "tb_width": typical tie-beam width
- "tb_depth": typical tie-beam depth
Return ONLY this JSON:
{"tb_width":0.30,"tb_depth":0.60,"confidence":"high|medium|low","notes":""}"""

TB_AREA_PROMPT = """You are reading a TIE BEAM plan of a UAE villa.
Extract (ALL in METRES):
- "ext_perimeter": external building perimeter (m)
- "gf_area": ground-floor built-up area (m²)
- "tb_total_length": total measured run length of all tie beams on the layout (m), or null if unreadable
Return ONLY this JSON:
{"ext_perimeter":null,"gf_area":null,"tb_total_length":null,"confidence":"high|medium|low","notes":""}"""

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
Extract the roof slab dimensions AND any columns rising above the roof slab (ALL in METRES):
- "slab_area": total roof slab area (m²)
- "slab_thickness": slab thickness (m, e.g. 0.25)
- "roof_perimeter": OUTER external perimeter of the ENTIRE main roof slab (m) — for parapet calculation (NOT just the stairhead)
- "roof_columns": list of any columns continuing above the roof slab (staircase head / lift core / penthouse columns shown on this plan), e.g. [{"mark":"C1","width_m":0.20,"length_m":0.60,"count":4}], else []
Return ONLY this JSON:
{"slab_area":null,"slab_thickness":0.25,"roof_perimeter":null,"roof_columns":[],"confidence":"high|medium|low","notes":""}"""

BEAM_SCHEDULE_PROMPT = """You are reading a BEAM plan and schedule of a UAE villa.
Extract ONLY the beam types, their section dimensions, AND their estimated total lengths from the plan (ALL in METRES):
- "beams": one object per beam TYPE:
    {"mark":"B1","width":<m>,"depth":<m>,"length":<total_length_of_all_segments_m>}
Return ONLY this JSON:
{"beams":[{"mark":"B1","width":0.20,"depth":0.60,"length":35.5}],"confidence":"high|medium|low","notes":""}"""
