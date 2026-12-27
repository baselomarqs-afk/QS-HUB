# workflow/structural_extractors.py

# ==========================================
# SUBSTRUCTURE (Foundations & Tie Beams)
# ==========================================

FOUNDATION_DIMS_PROMPT = """You are reading a FOUNDATION / FOOTING plan & sections of a UAE villa.
Extract the overall building boundary dimensions AND founding/sub-grade vertical dimensions (ALL in METRES):
- "longest_length": building footprint overall longest length (m)
- "longest_width":  building footprint overall width (m)
- "excavation_depth": foundation excavation / founding depth from Natural Ground Level (N.G.L / F.G.L / Gate Level) to BOTTOM OF PCC / BLINDING in METRES ONLY if explicitly printed on a footing section, note, or schedule (e.g. "FOUNDING LEVEL -1.80", "EXCAVATION DEPTH 2.00m", "2000mm BELOW NGL" -> 2.00), else null
- "neck_column_height": vertical height of neck columns from TOP OF FOOTING to UNDERSIDE OF TIE BEAM / GROUND SLAB in METRES ONLY if explicitly shown on a foundation section/detail, else null
- "solid_block_height": vertical height of solid blockwork below tie beams / ground-floor plinth in METRES ONLY if explicitly shown on a section/detail, else null
Return ONLY this JSON:
{"longest_length":null,"longest_width":null,"excavation_depth":null,"neck_column_height":null,"solid_block_height":null,"confidence":"high|medium|low","notes":""}"""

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
