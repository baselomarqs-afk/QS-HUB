"""
STEP 3 — Extract Data
OCR + OpenCV + AI Vision — all together per classified page
Each page extracts ONLY what its formulas need
"""
import os, json, re, io, threading
import numpy as np

# Serializes access to the shared LLM cache file across extraction worker threads
_LLM_CACHE_LOCK = threading.Lock()
from PIL import Image
from pdf_engine.pdf_loader import page_to_pil
from engine.dimension_filter import (
    DRAWING_REQUIRED_INPUTS,
    get_ai_prompt_for_drawing,
    filter_ocr_by_drawing_inputs,
)
from workflow.workflow_state import get_current_step, set_step, step_done, STEPS
from _pdf_utils import normalize_mark
from workflow.workflow_state import mark_step_done



# Combined column SCHEDULE page → per-floor counts in one table
COLUMN_TYPES  = {"upper_columns", "column_schedule"}
COLUMN_PROMPT = """You are reading a STRUCTURAL COLUMN SCHEDULE for a UAE villa.

For EACH column mark AND any RC shear wall / lift core wall mark in the table (including C1, C2, C3, Cn, SW1, CW1, LIFT CORE, etc.), extract:
- "mark": the column or shear wall label (e.g. C1, C2, Cn, SW1)
- "width_m":  the smaller plan dimension / wall thickness, in METRES (e.g. 20 cm = 0.20, 30 cm = 0.30, 200 mm = 0.20 — NEVER 0.02!)
- "length_m": the larger plan dimension / wall length, in METRES (e.g. 60 cm = 0.60, 90 cm = 0.90, 240 cm = 2.40 — NEVER 0.06!)
- "count_gf": number of elements of this mark on the Ground Floor (or "count" if the table has only one general count column)
- "count_1f": number of elements on the First Floor (IMPORTANT: if the table shows this column continuing through Ground & First floors, set count_1f accordingly — do NOT leave 0!)
- "count_2f": number of elements on the Second Floor
- "count_roof": number of elements on the Roof / Penthouse / Upper Roof Floor (staircase-head columns, lift core walls, parapet/roof columns — check ROOF / TOP ROOF / PENTHOUSE columns carefully!)

Return ONLY this JSON (no extra text):
{"columns": [{"mark":"C1","width_m":0.20,"length_m":0.60,"count_gf":12,"count_1f":12,"count_2f":0,"count_roof":4}],
 "confidence":"high|medium|low", "notes":""}"""

# Dedicated PER-FLOOR column pages → single count for that one floor
PERFLOOR_COLUMN_TYPES = {
    "neck_columns": "neck",
    "ground_columns": "gf",
    "columns_1f": "1f",
    "columns_2f": "2f",
    "columns_roof": "roof",
    "column_layout": "gf_and_1f",
}
PERFLOOR_COLUMN_PROMPT = """You are reading a STRUCTURAL COLUMN layout + section legend for ONE level of a UAE villa.

Read EVERY column type AND any RC shear wall / lift core wall shown in the section table/legend (e.g. Cn, C1, C2, C3, C4, SW1, CW1...) and count how many times EACH mark appears on the column layout plan:
- "mark": the column or shear wall label (e.g. Cn, C1, C2, C3, SW1)
- "width_m":  the smaller plan dimension / wall thickness, in METRES (WARNING: UAE structural drawings often label sections in CENTIMETRES like "20" x "60" or "20" x "90" -> 0.20 and 0.60 m, NOT 0.02 or 0.06 m!)
- "length_m": the larger plan dimension / wall length, in METRES (e.g. 60 cm = 0.60 m, 90 cm = 0.90 m, 220 cm = 2.20 m)
- "count": exact number of elements of this mark placed on THIS layout plan across the ENTIRE building (if the layout shows a Twin Villa / two symmetrical units side-by-side, count BOTH units combined — do not count the single legend label itself)

Return ONLY this JSON (no extra text):
{"columns": [{"mark":"Cn","width_m":0.20,"length_m":0.30,"count":10},{"mark":"C1","width_m":0.20,"length_m":0.60,"count":14}],
 "confidence":"high|medium|low", "notes":""}"""

# ── Foundations / Tie beam / Slab / Schedules — list-based, in METRES ─────────
FOUNDATION_TYPES = {"foundations"}
TIE_BEAM_TYPES   = {"tie_beam"}
SLAB_TYPES       = {"slab_1st", "slab_2nd", "slab_roof", "roof_slab"}
SCHEDULE_TYPES   = {"schedules", "door_schedule", "window_schedule", "arch_doors", "arch_windows"}
STAIRCASE_TYPES  = {"staircase"}
BEAM_SLAB_SCHEDULE_TYPES = {"beam_slab_schedule"}
SETTING_OUT_TYPES= {"setting_out"}
ELEVATION_TYPES  = {"elevations", "sections"}

FOUNDATION_PROMPT = """You are reading a FOUNDATION / FOOTING plan + SCHEDULE OF FOOTINGS of a UAE villa.
The "footings" list is MANDATORY — there is always a footing schedule table; read every
row. Do NOT return an empty footings list.
Extract (ALL dimensions in METRES):
- "longest_length": building footprint overall longest length (m)
- "longest_width":  building footprint overall width (m)
- "excavation_depth": TOTAL foundation excavation depth below Natural Ground Level (N.G.L / E.G.L / Road Level) in METRES — MUST INCLUDE any compacted granular fill / road base / soil replacement layer below the footing PCC! (e.g. if footing rests at -1.00m on top of 0.25m compacted granular fill / road base, total excavation_depth = 1.25m; if soil report says "excavate 1.25m below EGL and place 250mm granular fill", excavation_depth = 1.25 and road_base_thickness_m = 0.25). Return null ONLY if no depth/level is printed anywhere on the sheet.
- "road_base_thickness_m": compacted road base / granular fill / sub-base thickness below footings or SOG in METRES ONLY if explicitly printed on a footing section or geotechnical note (e.g. "20cm ROAD BASE" -> 0.20, "250mm GRANULAR FILL" -> 0.25), else null
- "neck_column_height": vertical height of neck columns from TOP OF FOOTING to UNDERSIDE OF TIE BEAM in METRES ONLY if printed on a section/detail, else null
- "solid_block_height": vertical height of solid blockwork below tie beams in METRES ONLY if printed on a section/detail, else null
- "footings": one object per footing TYPE (F1, F2, CF1 …):
    {"mark":"F1","width":<m>,"length":<m>,"depth":<m>,"count":<how many>}
  CRITICAL COUNTING RULE: Count ONLY the footing boxes drawn on the LAYOUT PLAN — NEVER include the label row inside the Schedule of Footings table in "count" (if a mark like F5 or F8 appears ONCE on the plan and ONCE in the schedule table, count MUST be 1, NOT 2!). Verify that total footing pads + columns sharing combined footings matches the column count!
  COMBINED / L-SHAPED FOOTING RULE: For large combined or L-shaped footings (CF1, CF2, RF1) supporting 2+ columns, read ALL leg dimensions drawn on the plan and report equivalent width × length equal to the TRUE TOTAL plan area of the combined footing (e.g. an L-shaped footing of 10.4 m² -> width 2.6, length 4.0) — NEVER report just one narrow leg!
Return ONLY this JSON:
{"longest_length":null,"longest_width":null,"excavation_depth":null,"road_base_thickness_m":null,"neck_column_height":null,"solid_block_height":null,
 "footings":[{"mark":"F1","width":1.5,"length":1.5,"depth":0.5,"count":4}],
 "confidence":"high|medium|low","notes":""}"""

TIE_BEAM_PROMPT = """You are reading a TIE BEAM (ground beam) plan + schedule + ground-slab section of a UAE villa.
Extract (ALL in METRES):
- "tb_width": typical tie-beam width (m, e.g. 0.20 or 0.25)
- "tb_depth": typical tie-beam depth (m, e.g. 0.60)
- "tb_total_length": TOTAL run length (m) of ALL drawn tie beams (perimeter + interior grid tie beams) summed using the printed structural grid dimensions — DO NOT return null if grid dimensions are readable!
- "road_base_thickness_m": compacted road base / sub-base thickness shown directly beneath the Ground Slab / SOG in a section or note (e.g. "20 CM THICK COMPACTED ROAD BASE" -> 0.20, "250mm ROAD BASE" -> 0.25), else null
- "ext_perimeter": external building perimeter (m)
- "gf_area": ground-floor built-up area (m²)
Return ONLY this JSON:
{"tb_width":0.20,"tb_depth":0.60,"tb_total_length":null,"road_base_thickness_m":null,"ext_perimeter":null,"gf_area":null,
 "confidence":"high|medium|low","notes":""}"""

SLAB_PROMPT = """You are reading a SUSPENDED SLAB / BEAM framing plan + schedule of one UAE villa floor.
STRICT RULES:
- EXCLUDE ground/tie/plinth beams (TB1, TB2, GB1, PB1) — ONLY extract suspended slab beams (B1, DB1, RB1, SB1, CB1, HB1, FB1).
- CRITICAL SPAN-SUMMING RULE: For EACH beam mark, trace the ACTUAL grid segments where THAT specific beam mark (e.g. B1, B2, B3, CB1) is labelled on the framing plan and SUM ONLY those labelled bays using the printed grid dimensions (NEVER return a single 3m bay for a multi-bay mark, and NEVER blindly multiply every beam mark by the full building width!).
- Do NOT double-count the same beam mark between the plan and embedded schedule.
- Set "is_hidden": true ONLY for flat/hidden/concealed beams (HB, FB, RFB, HFB) whose depth equals the slab thickness — NEVER mark dropped Cantilever/Concrete Beams (CB) as hidden unless depth <= slab thickness.
Extract (ALL in METRES):
- "slab_area": net suspended slab area (m²)
- "slab_thickness": slab thickness (m, e.g. 0.25)
- "beams": list EVERY suspended beam mark on THIS floor only:
    {"mark":"B1","width":<m>,"depth":<total_structural_depth_m>,"length":<total run length of ALL spans of that mark in m>,"count":1,"is_hidden":false}
Return ONLY this JSON:
{"slab_area":null,"slab_thickness":0.25,
 "beams":[{"mark":"B1","width":0.20,"depth":0.60,"length":18.0,"count":1,"is_hidden":false}],
 "confidence":"high|medium|low","notes":""}"""

ROOF_SLAB_PROMPT = """You are reading a ROOF SLAB / BEAM framing plan + schedule of a UAE villa.
CRITICAL DISTINCTION: Extract the MAIN ROOF SLAB area covering the upper floor below (typically similar in scale to the Ground/First Floor slab, e.g. 120-450 m²) — NEVER extract ONLY the tiny stair-room / staircase-head / upper-roof / penthouse slab (e.g. 20-50 m²)!
Extract (ALL in METRES):
- "slab_area": MAIN roof slab area covering the building footprint below (m²) — NOT just the small stairhead/upper-roof slab!
- "slab_thickness": slab thickness (m, e.g. 0.25)
- "roof_perimeter": TOTAL outer main-roof parapet perimeter (m) = exact perimeter around the FULL outer boundary of the main roof slab (excluding any small interior stairhead/penthouse sub-loop when tracing the main roof perimeter — NEVER return only a 20-28m stairhead room perimeter!)
- "beams": list EVERY suspended roof beam mark (RB1, RFB1, B1 — EXCLUDE tie/ground beams TB/GB; mark hidden/flat beams with "is_hidden":true):
    {"mark":"RB1","width":<m>,"depth":<total_depth_m>,"length":<total run length of that mark in m (or single span if count>1)>,"count":<1 if length is total run, else count of identical spans>,"is_hidden":false}
- "roof_columns": OPTIONAL list of any columns rising ABOVE the roof slab (staircase head / lift core / penthouse columns shown on this roof layout), else []
Return ONLY this JSON:
{"slab_area":null,"slab_thickness":0.25,"roof_perimeter":null,
 "beams":[{"mark":"RB1","width":0.20,"depth":0.60,"length":14.0,"count":1,"is_hidden":false}],
 "roof_columns":[],
 "confidence":"high|medium|low","notes":""}"""

SCHEDULE_PROMPT = """You are reading DOOR and/or WINDOW SCHEDULES of a UAE villa.

IMPORTANT RULES:
- Extract EVERY SINGLE ROW of the window, glazing, curtain wall, louver, and door schedule tables on this sheet (W1..W30, WIN-1.., SW1.., CW1.., V1.., P1.., D1..D30, MD1.., SD1..). DO NOT truncate or stop after the first few rows!
- Dimensions (width, height) come FROM THE SCHEDULE TABLE — read them precisely, including merged "SIZE (W x H)" or "DIMENSIONS (W × H)" columns!
- CHECK UNITS CAREFULLY (mm, cm, or m) and ALWAYS convert to MILLIMETRES in the output: e.g. 1.50 m -> 1500, 150 cm -> 1500, 1500 mm -> 1500.
- CRITICAL WINDOW HEIGHT RULE: Read the NET OPENING HEIGHT (`height_mm`) of each window — NEVER report the LINTEL / TOP LEVEL (`sill + height`, e.g. 3000mm for a bathroom window with 1800mm sill and 1200mm height -> `height_mm` is `1200`, NOT `3000`!).
- READ THE QUANTITY / TOTAL COLUMN (QTY / NO. / COUNT / NOS / TOTAL) for EACH mark — this is the
  authoritative TOTAL number of that door/window TYPE in the whole villa. If a schedule splits counts
  by floor (e.g. GF + 1F + Roof), SUM them into "count". NEVER default the count to 1 when a quantity
  column is printed!
- STRICT RULE: This is a RESIDENTIAL VILLA. Ignore only explicitly commercial "SHOP" / "RETAIL" rows.

Extract every residential row of the door schedule table:
- "doors": [{"mark":"D1", "width_mm":900, "height_mm":2100, "count":<total count from schedule>}]

Extract every row of the window / glazed panel / curtain wall schedule table:
- "windows": [{"mark":"W1", "width_mm":1500, "height_mm":2400, "count":<total count from schedule>}]

Return ONLY this JSON (no markdown, no explanation):
{"doors":[{"mark":"D1","width_mm":900,"height_mm":2100,"count":5}],
 "windows":[{"mark":"W1","width_mm":1500,"height_mm":2400,"count":6}],
 "confidence":"high|medium|low","notes":""}"""

STAIRCASE_PROMPT = """You are reading a STAIRCASE DETAILS / SECTION / SCHEDULE drawing of a UAE residential villa.
Extract (ALL dimensions in METRES):
- "width_m": flight width in metres (e.g. 1.20)
- "waist_thickness_m": waist slab thickness in metres (e.g. 0.18 or 0.20)
- "flights": number of flights per floor (typically 2)
- "staircase_volume_per_level": total concrete volume per floor level in cubic metres (m³), including waist slab, steps/risers, and mid-landing (typical UAE villa: 4.0 to 10.0 m³ per level). Compute it geometrically from the drawn dimensions if not printed.
Return ONLY this JSON (no extra text):
{"width_m":1.20,"waist_thickness_m":0.20,"flights":2,"staircase_volume_per_level":5.5,"confidence":"high|medium|low","notes":""}"""

BEAM_SLAB_SCHEDULE_PROMPT = """You are reading a STRUCTURAL SLAB & BEAM SCHEDULE sheet of a UAE villa.
STRICT RULES:
- EXCLUDE ground/tie/plinth beams (TB1, TB2, GB1, PB1) — ONLY extract suspended slab beams (B1, DB1, FB1, HB1, RB1, RFB1, SB1).
- Set "is_hidden": true ONLY for flat/hidden/concealed beams (HB, FB, RFB, CB) whose depth equals the slab thickness.
Extract EVERY suspended beam mark and slab thickness shown (ALL dimensions in METRES):
- "slab_thickness": typical suspended slab thickness in metres (e.g. 0.25)
- "beams": list of every suspended beam type in the schedule:
    {"mark":"RB1","level":"roof|1st|2nd|general","width":<m>,"depth":<total_depth_m>,"length":<total run length in m if shown else 0>,"count":<count if shown else 1>,"is_hidden":false}
Return ONLY this JSON (no extra text):
{"slab_thickness":0.25,
 "beams":[{"mark":"B1","level":"1st","width":0.20,"depth":0.60,"length":18.0,"count":1,"is_hidden":false},{"mark":"RB1","level":"roof","width":0.20,"depth":0.60,"length":22.0,"count":1,"is_hidden":false}],
 "confidence":"high|medium|low","notes":""}"""

SETTING_OUT_PROMPT = """You are reading a SETTING OUT (site layout / master plan / affection plan) of a UAE villa.

Extract (ALL in METRES / SQUARE METRES — read ONLY explicit printed plot boundary dimensions, plot area table, and paved/interlock callouts; NEVER confuse building footprint with plot area, and return null if plot dimensions are NOT drawn on this sheet):
- "plot_length_m": Longest outer side length of the plot boundary (m), else null
- "plot_width_m": Shorter outer side width of the plot boundary (m), else null
- "gate_opening_width_m": Width of the main car/pedestrian gate opening in the compound wall (m, e.g. 4.0 or 5.0) ONLY if shown/dimensioned, else null
- "plot_area": The total area of the PLOT / SITE BOUNDARY in SQUARE METRES (m²) — NOT the building built-up area!
  CRITICAL UAE UNIT RULE: Dubai/UAE site plans almost always print BOTH SQ.FT and SQ.M (1 m² = 10.7639 sq.ft).
  ALWAYS return SQUARE METRES (m²) — NEVER SQ.FT! If only SQ.FT is printed (e.g. 6,458 SQ.FT), divide by 10.7639 (= 600 m²).
  If plot boundary side dimensions are shown (e.g. 25.0m x 30.0m), verify plot_area ≈ plot_length_m * plot_width_m.
- "compound_length": The TOTAL length (m) of the ACTUAL DRAWN / LABELLED NEW/PROPOSED COMPOUND / BOUNDARY / FENCE WALL runs shown on this site plan (look for labels like "BOUNDARY WALL", "COMPOUND WALL", "FENCE WALL", "B.W.", or hatched/dimensioned wall runs around the plot, minus any gate/driveway opening width).
  * If compound/boundary wall runs ARE clearly drawn and dimensioned on the site plan, SUM their actual lengths — do NOT return null or 0!
  * EXCLUDE sides explicitly labelled "EXISTING BOUNDARY WALL" / "NEIGHBOR WALL" and exclude open driveway/gate gaps when only specific sides have a new compound wall — do NOT blindly copy the full plot perimeter 2*(L+W) when only partial sides have a compound wall.
  * Return null ONLY if no compound/boundary wall is shown or dimensioned anywhere on the sheet.
- "has_existing_neighbor_walls": true ONLY if the site plan explicitly writes "EXISTING BOUNDARY WALL" / "EXISTING WALL" / "EXISTING COMPOUND WALL" on a side (NOTE: generic parcel labels like "NEIGHBOR PLOT 12345" or "ADJACENT PLOT" do NOT mean an existing wall is built — set false for those!), else false
- "interlock_area_m2": REQUIRED whenever a site layout is drawn inside the plot boundary! Total NET area (m²) of ONLY the INTERLOCK PAVING / HARDSCAPE zones drawn inside the plot (driveway, car parking bay, paved walkways around villa — NEVER include the villa GF footprint, planted/green/garden strips, swimming pool, raised stone/granite entrance platforms, or unpaved setbacks).
  * First check if an explicit interlock area is printed AND physically valid (gf_area + interlock + landscape <= plot_area).
  * Otherwise, COMPUTE it geometrically from the drawn site plan using the printed plot dimensions, villa setbacks, and hatched interlock zones (DO NOT leave null when hatched paving or open setback areas are visible!).
- "landscape_pool_area_m2": REQUIRED whenever green/planted/garden strips, swimming pool, raised entrance platforms, or unpaved sand/setback areas are visible inside the plot boundary! Compute the total area (m²) of ALL non-interlock open site zones from the printed setback widths/lengths so that (villa_gf_area + interlock_area_m2 + landscape_pool_area_m2 ≈ plot_area). Return 0 ONLY if 100% of the open plot around the villa is solid interlock paving.

Return ONLY this JSON (no extra text):
{"plot_length_m":null, "plot_width_m":null, "gate_opening_width_m":null, "plot_area":null, "compound_length":null, "has_existing_neighbor_walls":false, "interlock_area_m2":null, "landscape_pool_area_m2":null,
 "confidence":"high|medium|low", "notes":""}"""

FLOORPLAN_TYPES = {"ground_floor_plan", "first_floor_plan", "second_floor_plan"}
FLOOR_PLAN_PROMPT = """You are reading an ARCHITECTURAL FLOOR PLAN of a UAE villa floor.
CRITICAL: You MUST extract EVERY SINGLE ROOM shown on the plan — scan BOTH the left side AND right side of the plan completely (on symmetric or twin-wing villas, count BOTH wings' kitchens, bathrooms, WCs, living rooms, and balconies — NEVER stop after one side!).
CRITICAL: DO NOT SKIP ANY BATHROOMS, TOILETS, POWDER ROOMS, EN-SUITE BATHS, WASH AREAS, LAUNDRY ROOMS, PANTRIES, KITCHENS, OR BALCONIES/TERRACES. List EVERY SINGLE ONE ONCE (NEVER list the same physical bathroom twice under two names such as "Master Bath" and "Bath (Master Suite)") with its exact printed L x W dimensions — missing or duplicating even 1-2 bathrooms breaks waterproofing and tiling quantities!
Villa plans rarely write the room AREA, but they DO show each room's name and its DIMENSIONS (e.g. "5.00 x 4.00").
READ THE DIMENSIONS from the dimension lines or text — do not guess.

List EVERY room/space in the "rooms" array:
- "name": room name (Living, Bedroom, Bathroom, Kitchen, Majlis, Terrace, WC, Laundry …)
- "length_m","width_m": the room size from its dimension labels (METRES) — REQUIRED
- "area_m2": only if an area is explicitly printed (else null)
- "doors_count": count the doors (swing arcs/sliding symbols) for THIS specific room.
- "windows_count": count the windows on the external walls of THIS specific room.

Also read the overall dimension lines:
- "overall_length_m","overall_width_m": building outer dimensions (METRES)
- "balcony_terrace_area_m2": open balcony + terrace area if shown (else null)
- "floor_height_m": floor-to-floor or floor-to-ceiling height if shown anywhere on the plan or in a note/section (e.g. 3.2, 4.0, 4.6) — in METRES. null if not found.

CRITICAL RULE ABOUT AREA STATEMENTS:
If the drawing contains a "CALCULATION SHEET", "AREA STATEMENT", or "BUILT-UP AREA" table, you MUST extract the exact Gross Floor Area for THIS specific floor and return it in the root "area_m2" field. Do not sum rooms for this field; read the explicit printed number.

- "int_walls_10cm_m" / "int_walls_20cm_m": total length (METRES) of the INTERNAL walls
  BY THICKNESS, read from the plan. 10 cm (100 mm) = thin partitions (around
  bathrooms/WCs, closets/dressing, light dividers); 20 cm (200 mm) = the main internal
  walls between rooms. Read the wall line thickness / any wall-type note. If you truly
  cannot tell them apart, return 0 for BOTH (the system then treats all internal walls
  as 20 cm).

Return ONLY this JSON (no markdown):
{"rooms":[{"name":"Living","length_m":5.0,"width_m":4.0,"area_m2":null,"doors_count":2,"windows_count":1}],
 "overall_length_m":null,"overall_width_m":null,"balcony_terrace_area_m2":null,
 "floor_height_m":null,
 "area_m2": null,
 "int_walls_10cm_m":0.0,"int_walls_20cm_m":0.0,
 "confidence":"high|medium|low","notes":""}"""

METRES_NOTE = (
    "\n\nCRITICAL: Return ALL dimensions in METRES (e.g. 0.20, 0.60, 2.20, 0.40, 6.0). "
    "Check the drawing's unit carefully: UAE structural drawings often label columns, beams, "
    "footings, and slabs in CENTIMETRES (cm — e.g. '20', '60', '90', '200cm', '40cm', '24cm', "
    "'SIZE (cm)'), in which case divide by 100 (20cm -> 0.20, 60cm -> 0.60, 200cm -> 2.00, 40cm -> 0.40). "
    "If labels are in MILLIMETRES (mm — e.g. '200', '600', '2000mm', '400mm'), divide by 1000. "
    "NEVER divide centimetre dimensions by 1000 (a concrete column can NEVER be 0.02m or 0.06m!)."
)


def _to_m(v, mm_above):
    """Convert an obvious-millimetre value to metres."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return v
    return round(v / 1000.0, 4) if v > mm_above else v


def _to_section_m(v):
    """Convert column/beam cross-section width/depth (m, cm, mm, or mis-divided cm/1000) to metres."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return v
    if v <= 0:
        return v
    if 0.01 <= v < 0.12:
        return round(v * 10.0, 4)  # fixes 20cm/1000 = 0.02 -> 0.20m
    if v > 150.0:
        return round(v / 1000.0, 4)  # mm (e.g. 200, 300, 600)
    if v >= 10.0:
        return round(v / 100.0, 4)  # cm (e.g. 20, 30, 60, 90)
    return round(v, 4)


def _to_slab_thk_m(v):
    """Convert slab thickness (m, cm, mm, or mis-divided cm/1000) to metres."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return v
    if v <= 0:
        return v
    if 0.01 <= v < 0.08:
        return round(v * 10.0, 4)  # fixes 24cm/1000 = 0.024 -> 0.24m
    if v > 50.0:
        return round(v / 1000.0, 4)  # mm (e.g. 200, 240, 250)
    if v >= 8.0:
        return round(v / 100.0, 4)  # cm (e.g. 20, 23, 24, 25)
    return round(v, 4)


def _to_footing_plan_m(v):
    """Convert footing width/length (m, cm, mm, or mis-divided cm/1000) to metres."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return v
    if v <= 0:
        return v
    if 0.05 <= v < 0.55:
        return round(v * 10.0, 4)  # fixes 200cm/1000 = 0.20 -> 2.00m
    if v > 600.0:
        return round(v / 1000.0, 4)  # mm (e.g. 1500, 2200, 3300)
    if v >= 60.0:
        return round(v / 100.0, 4)  # cm (e.g. 110, 160, 200, 330, 480)
    return round(v, 4)


def _to_footing_depth_m(v):
    """Convert footing depth (m, cm, mm, or mis-divided cm/1000) to metres."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return v
    if v <= 0:
        return v
    if 0.015 <= v < 0.15:
        return round(v * 10.0, 4)  # fixes 40cm/1000 = 0.04 -> 0.40m
    if v > 150.0:
        return round(v / 1000.0, 4)  # mm (e.g. 400, 500, 600)
    if v >= 15.0:
        return round(v / 100.0, 4)  # cm (e.g. 35, 40, 45, 50)
    return round(v, 4)


def _finishes_from_rooms(data: dict) -> dict:
    """
    Turn a reliable ROOM LIST into the finishes inputs the formulas need.
    Geometric identities (no guessing):
      total_floor_area = Σ room areas (or overall L×W)
      wet_area         = Σ wet-room areas
      ext_perimeter    = 2(L+W) from overall dims
      int_walls_length = (Σ room perimeters − ext_perimeter) / 2
                         (each internal wall borders 2 rooms, external 1)
      wet/dry_perimeter= Σ 2(l+w) of wet / dry rooms
    """
    rooms = data.get("rooms") or []
    if not rooms:
        return data

    # Deterministic wet-room, open-balcony, & outdoor-site detection by NAME (full words + UAE abbreviations)
    _WET_KW = ("bath", "m.bath", "maid bath", "toilet", "kitchen", "pantry", "laundry", "laundary",
               "ensuite", "en-suite", "powder", "shower", "washroom", "wash room", "wash",
               "ablution", "dirty kitchen", "utility",
               "حمام", "دورة", "مطبخ", "مغسلة", "تواليت", "مرحاض")
    _WET_ABBR_RE = re.compile(r"\b(?:w\.?\s*/?\s*c\.?|p\.?r\.?|toil\.?|kitch\.?|laund\w*|m\.?\s*bath|g\.?\s*toil\w*|util\.?)\b", re.IGNORECASE)
    _BALCONY_KW = ("balcony", "terrace", "open terrace", "veranda", "verandah", "loggia", "open deck",
                   "بلكونة", "بلكون", "تراس", "شرفة")
    _BALCONY_ABBR_RE = re.compile(r"\b(?:balc\.?|terr\.?)\b", re.IGNORECASE)
    _OUTDOOR_KW = ("swimming pool", "pool", "car parking", "parking", "car shade", "carport",
                   "outside sitting", "outdoor sitting", "garden", "landscape", "yard",
                   "driveway", "setback", "ramp", "open to sky", "double height", "void",
                   "cutout", "cut-out", "atrium", "court", "pergola", "barbeque", "bbq")

    def is_outdoor(r):
        name = str(r.get("name", "")).lower().strip()
        if any(kw in name for kw in _BALCONY_KW) or bool(_BALCONY_ABBR_RE.search(name)):
            return False
        return any(kw in name for kw in _OUTDOOR_KW)

    def is_balcony(r):
        name = str(r.get("name", "")).lower()
        return any(kw in name for kw in _BALCONY_KW) or bool(_BALCONY_ABBR_RE.search(name))

    def is_wet(r):
        if is_balcony(r) or is_outdoor(r):
            return False
        if r.get("wet") is True:
            return True
        name = str(r.get("name", "")).lower()
        return any(kw in name for kw in _WET_KW) or bool(_WET_ABBR_RE.search(name))

    def dim(v):
        try: v = float(v)
        except (TypeError, ValueError): return 0.0
        return v / 1000.0 if v > 50 else v        # mm → m

    def per(r):
        l, w = dim(r.get("length_m")), dim(r.get("width_m"))
        return 2 * (l + w) if (l and w) else 0.0

    def area(r):
        # Prefer a labelled area; if absent (the usual case) compute L×W from the
        # room dimensions, which ARE shown on villa plans.
        try: a = float(r.get("area_m2") or 0)
        except (TypeError, ValueError): a = 0.0
        if a:
            return a
        l, w = dim(r.get("length_m")), dim(r.get("width_m"))
        return l * w

    _NON_SKIRT_RE = re.compile(r"\b(?:porch|spiral\s*stair|ramp|veranda|verandah|open\s+to\s+below|void)\b", re.IGNORECASE)
    indoor_rooms = [r for r in rooms if not is_balcony(r) and not is_outdoor(r)]
    balcony_rooms_area = sum(area(r) for r in rooms if is_balcony(r))
    total_area = sum(area(r) for r in indoor_rooms)
    wet_area   = sum(area(r) for r in indoor_rooms if is_wet(r))
    wet_per    = sum(per(r)  for r in indoor_rooms if is_wet(r))
    dry_per    = sum(per(r)  for r in indoor_rooms if not is_wet(r) and not _NON_SKIRT_RE.search(str(r.get("name", ""))))
    sum_per    = sum(per(r)  for r in indoor_rooms)

    # Sum doors and windows from rooms
    door_cnt = 0
    win_cnt = 0
    for r in rooms:
        try: door_cnt += int(r.get("doors_count") or 0)
        except: pass
        try: win_cnt += int(r.get("windows_count") or 0)
        except: pass

    # Divide by 2 because interior doors are shared between two spaces (e.g. hallway and bedroom).
    # We add 1 for the main entrance door as a safe baseline.
    if door_cnt > 0:
        data["total_doors_count"] = max(1, int(door_cnt / 2) + 1)
    
    # Assume an average window is 2.0 sqm
    if win_cnt > 0:
        data["total_windows_area"] = win_cnt * 2.0

    L = data.get("overall_length_m") if data.get("overall_length_m") is not None else data.get("longest_length")
    W = data.get("overall_width_m") if data.get("overall_width_m") is not None else data.get("longest_width")
    L, W = dim(L), dim(W)
    ext_per = 2 * (L + W) if (L and W) else 0.0
    
    summed_rooms_area = total_area
    
    # Priority: If an explicit printed floor area was found on the drawing, use it.
    explicit_area = data.get("printed_floor_area_m2") or data.get("area_m2")
    if explicit_area is not None:
        try:
            _ea = float(explicit_area)
            if _ea > 0:
                total_area = _ea
        except (TypeError, ValueError):
            pass
    if total_area <= 0 or (L and W):
        # When AI extracted a complete room list (>= 8 indoor rooms totalling >= 120 m²),
        # prefer the actual enclosed room sum + wall thickness allowance (1.12x) over L*W*0.85,
        # because L-shaped/U-shaped/courtyard UAE villas have large open cutouts inside L*W!
        # Only fall back to L*W*0.85 when room extraction is clearly incomplete (< 8 rooms or < 120 m²),
        # and NEVER use a plot-sized L*W (> 650 m²).
        if L and W and not explicit_area:
            _lw_box = L * W
            if len(indoor_rooms) >= 8 and summed_rooms_area >= 120.0:
                total_area = round(summed_rooms_area * 1.12, 2)
                if _lw_box <= 650.0 and total_area < _lw_box * 0.55:
                    total_area = round(_lw_box * 0.72, 2)
            elif _lw_box <= 650.0:
                bounding_area = _lw_box * 0.85
                total_area = max(summed_rooms_area, bounding_area)

    # --> Consistency: a floor's external perimeter must match its built area <--
    # Only override perimeter if we DON'T have explicit L and W from dimension lines.
    if total_area > 0 and not (L and W):
        implied = (ext_per / 4.0) ** 2 if ext_per else 0.0
        if (not ext_per) or implied > total_area * 1.8:
            ext_per = round(4.2 * (total_area ** 0.5), 2)

    int_walls = max((sum_per - ext_per) / 2.0, 0.0) if (sum_per and ext_per) else 0.0

    data["total_floor_area"] = round(total_area, 2) or data.get("total_floor_area")
    data["wet_area"]         = round(wet_area, 2) or data.get("wet_area")
    data["wet_perimeter"]    = round(wet_per, 2) or data.get("wet_perimeter")
    data["dry_perimeter"]    = round(dry_per, 2) or data.get("dry_perimeter")
    if ext_per:
        data["ext_perimeter"] = round(ext_per, 2)
    data["int_walls_length"] = round(int_walls, 2) or data.get("int_walls_length")
    explicit_balcony = float(data.get("balcony_terrace_area_m2") or data.get("balcony_area") or 0)
    data["balcony_area"] = round(explicit_balcony if explicit_balcony > 0 else balcony_rooms_area, 2)
    # Map AI's floor_height_m → flat floor_height key expected by display + step4
    fh = data.get("floor_height_m") or data.get("floor_height")
    if fh is not None:
        try:
            fh = float(fh)
            if fh > 50:    # mm → m
                fh = fh / 1000.0
            data["floor_height"] = round(fh, 2)
        except (TypeError, ValueError):
            pass
    return data


def parse_json(raw_str: str) -> dict:
    import json, re
    if not raw_str:
        return {}
    if raw_str.startswith('{"_error"'):
        try:
            return json.loads(raw_str)
        except Exception:
            return {"_error": "Failed to parse error"}
    raw_str = re.sub(r"```json|```", "", raw_str).strip()
    try:
        return json.loads(raw_str)
    except Exception:
        match = re.search(r'(\{.*\})', raw_str, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except:
                return {}
    return {}

def _normalize_units(data: dict) -> dict:
    """Safety net: coerce centimetre (cm), millimetre (mm), and mis-divided cm/1000
    structural dimensions safely to metres."""
    for k in ("tb_width", "tb_depth"):
        if data.get(k) is not None:
            data[k] = _to_section_m(data[k])
    if data.get("slab_thickness") is not None:
        data["slab_thickness"] = _to_slab_thk_m(data["slab_thickness"])
    for k, thr in (("longest_length", 100), ("longest_width", 100), ("ext_perimeter", 100),
                   ("tb_total_length", 500), ("wet_perimeter", 500), ("dry_perimeter", 500),
                   ("int_walls_length", 500)):
        if data.get(k) is not None:
            data[k] = _to_m(data[k], thr)
            
    # CRITICAL: A UAE villa overall building footprint dimension is NEVER a single 5-7m room!
    # If the AI hallucinates a footing or single room (e.g. 6.28m) as overall length/width, clear it
    # so cross-validation against structural layouts heals it cleanly.
    for k in ["longest_length", "longest_width", "overall_length_m", "overall_width_m"]:
        if data.get(k) is not None:
            try:
                val = float(data[k])
                if 0 < val < 7.5:
                    data[k] = 0.0
            except Exception:
                pass
                
    for f in data.get("footings", []) or []:
        f["width"]  = _to_footing_plan_m(f.get("width"))
        f["length"] = _to_footing_plan_m(f.get("length"))
        f["depth"]  = _to_footing_depth_m(f.get("depth"))
        if not f.get("depth"):          # missing footing depth → typical 0.40 m
            f["depth"] = 0.40
    for b in data.get("beams", []) or []:
        b["width"]  = _to_section_m(b.get("width"))
        b["depth"]  = _to_section_m(b.get("depth"))
        b["length"] = _to_m(b.get("length"), 500)
    for c in data.get("columns", []) or []:
        for kk in ("width_m", "length_m", "width", "length"):
            if c.get(kk) is not None:
                c[kk] = _to_section_m(c[kk])
    for lst in ("doors", "windows"):
        for o in data.get(lst, []) or []:
            # New _mm-suffixed fields (from updated SCHEDULE_PROMPT) — convert to metres safely
            for kk_mm, kk_m in (("width_mm", "width_m"), ("height_mm", "height_m")):
                if o.get(kk_mm) is not None:
                    o[kk_m] = _to_m(o[kk_mm], 25)
            # Legacy or metre-labelled fields (safety net: if value looks like mm > 25, convert)
            for kk in ("width_m", "height_m", "width", "height", "length"):
                if o.get(kk) is not None:
                    o[kk] = _to_m(o[kk], 25)
    return data


def _png_bytes(arr: np.ndarray) -> bytes:
    rgb = arr[:, :, ::-1].copy()
    pil = Image.fromarray(rgb)
    w, h = pil.size
    if max(w, h) > 2000:
        s = 2000 / max(w, h)
        pil = pil.resize((int(w*s), int(h*s)), Image.LANCZOS)
    buf = io.BytesIO()
    pil.save(buf, format="PNG", optimize=True)
    return buf.getvalue()

def _detect_image_mime(img_bytes: bytes) -> str:
    """Return the true MIME type so Gemini Vision receives exact JPEG/PNG metadata."""
    if img_bytes and img_bytes[:2] == b"\xff\xd8":
        return "image/jpeg"
    return "image/png"


def _pick_key_and_model_for_tier(mgr, tier: str, allow_lite_fallback: bool):
    """Select (api_key, model) honoring strong-first routing for quantity/schedule pages."""
    if tier == "quantity" and not allow_lite_fallback:
        try:
            k, m = mgr.get_key_and_model(tier="strong")
        except TypeError:
            k, m = mgr.get_key_and_model()
        return k, m
    try:
        return mgr.get_key_and_model(tier="any")
    except TypeError:
        return mgr.get_key_and_model()


def _tag_model_metadata(raw_text: str, model_used: str, tier: str) -> str:
    """Attach `_model_used` and `low_confidence_model` into JSON payloads cleanly."""
    from utils.key_manager import is_lite_model
    try:
        obj = json.loads(raw_text)
        if isinstance(obj, dict) and "_error" not in obj:
            obj["_model_used"] = model_used
            obj["model_used"] = model_used
            if tier == "quantity" and is_lite_model(model_used):
                obj["low_confidence_model"] = True
            return json.dumps(obj, ensure_ascii=False)
    except Exception:
        pass
    return raw_text


async def _ask_ai_with_retry(
    img_bytes: bytes,
    full_prompt: str,
    mgr,
    force_reextract: bool = False,
    extra_images: list | None = None,
    use_thinking: bool = False,
    thinking_budget: int = 1024,
    tier: str = "quantity",
) -> str:
    import hashlib
    import os
    import json
    import asyncio
    import re
    from google import genai
    from google.genai import types
    
    # MD5-based Caching Mechanism
    cache_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_qto_cache")
    os.makedirs(cache_dir, exist_ok=True)
    cache_file = os.path.join(cache_dir, "llm_cache.json")
    
    hasher = hashlib.md5()
    hasher.update(img_bytes)
    hasher.update(full_prompt.encode('utf-8'))
    crop_list = [b for b in (extra_images or []) if isinstance(b, (bytes, bytearray)) and len(b) > 0][:2]
    for cb in crop_list:
        hasher.update(cb)
    hasher.update(f"|think={int(bool(use_thinking))}:{thinking_budget}|tier={tier}".encode('utf-8'))
    cache_key = hasher.hexdigest()
    
    if not force_reextract and os.path.exists(cache_file):
        try:
            with _LLM_CACHE_LOCK:
                with open(cache_file, "r", encoding="utf-8") as f:
                    cache_data = json.load(f)
            if cache_key in cache_data:
                cached_res = cache_data[cache_key]
                return json.dumps(cached_res)
        except Exception as cache_ex:
            print(f"Cache read error: {cache_ex}")
            
    import random
    from utils.key_manager import is_zero_quota_error, is_daily_quota_error, build_thinking_config

    last_err = ""
    key_count = max(1, mgr.key_count())
    max_attempts = min(18, max(10, key_count))
    max_zero_quota_skips = max(60, key_count * 7)
    cooldown_waits = 0
    consecutive_failures = 0
    zero_quota_skips = 0
    transient_hits = 0
    strong_wait_total = 0.0
    max_strong_wait_s = 32.0
    allow_lite_fallback = (tier != "quantity")
    mime_type = _detect_image_mime(img_bytes)
    prompt_with_crops = full_prompt
    if crop_list:
        prompt_with_crops += (
            "\n\n[ZOOMED SCHEDULE CROPS ATTACHED]\n"
            "Additional high-resolution zoomed crop image(s) of the schedule/table region are attached after the full sheet. "
            "Read exact numbers, marks, dimensions, and counts primarily from the zoomed crop(s)."
        )
    
    while consecutive_failures < max_attempts and zero_quota_skips < max_zero_quota_skips:
        current_key, current_model = _pick_key_and_model_for_tier(mgr, tier, allow_lite_fallback)
        if (not current_key or current_key == "NO_API_KEY_FOUND") and tier == "quantity" and not allow_lite_fallback:
            has_rec = mgr.has_recoverable_strong() if hasattr(mgr, "has_recoverable_strong") else False
            if has_rec and strong_wait_total < max_strong_wait_s:
                wait_s = min(5.0, max_strong_wait_s - strong_wait_total)
                strong_wait_total += wait_s
                print(f"[KeyTier] Strong models cooling down — waiting {wait_s:.1f}s ({strong_wait_total:.1f}/{max_strong_wait_s:.0f}s) before lite fallback...")
                await asyncio.sleep(wait_s)
                continue
            # Strong models permanently exhausted or still cooling after cap -> allow graceful lite fallback (flagged & logged!)
            print(f"[KeyTier] Exhausted strong retry budget ({strong_wait_total:.1f}s) — allowing lite fallback (flagged low_confidence_model).")
            allow_lite_fallback = True
            continue
        if not current_key or current_key == "NO_API_KEY_FOUND":
            last_err = "No valid API key found. All keys are in cooldown."
            cooldown_waits += 1
            if cooldown_waits > 3:  # Max 45 seconds total waiting for cooldown
                print("Aborting _ask_ai_with_retry after 45s of total cooldown.")
                break
            print(f"All keys in cooldown. Waiting 15 seconds... (Wait {cooldown_waits}/3)")
            await asyncio.sleep(15)
            continue
            
        try:
            def _call_model():
                http_to = 60.0 if use_thinking else 75.0
                client = genai.Client(api_key=current_key, http_options={'timeout': http_to})
                parts = [types.Part.from_bytes(data=img_bytes, mime_type=mime_type)]
                for cb in crop_list:
                    parts.append(types.Part.from_bytes(data=cb, mime_type=_detect_image_mime(cb)))
                parts.append(prompt_with_crops)
                call_kw = {"model": current_model, "contents": parts}
                think_cfg = build_thinking_config(current_model, budget=thinking_budget) if use_thinking else None
                if think_cfg is not None:
                    call_kw["config"] = think_cfg
                try:
                    return client.models.generate_content(**call_kw)
                except Exception as cfg_err:
                    err_s = str(cfg_err).lower()
                    if think_cfg is not None and any(tok in err_s for tok in ("thinking", "400", "invalid_argument", "unknown name")):
                        call_kw.pop("config", None)
                        return client.models.generate_content(**call_kw)
                    raise

            resp = await asyncio.to_thread(_call_model)
            if hasattr(mgr, "mark_success"):
                try:
                    mgr.mark_success(current_model, key=current_key)
                except TypeError:
                    mgr.mark_success(current_model)
            raw = re.sub(r"```json|```", "", resp.text).strip()
            raw = _tag_model_metadata(raw, current_model, tier)
            from utils.key_manager import is_lite_model as _is_lite_m
            if tier == "quantity" and _is_lite_m(current_model):
                print(f"[KeyTier] Quantity extraction sheet read by LITE model={current_model} (flagged low_confidence_model)")
            
            # Save to Cache
            try:
                data_to_cache = json.loads(raw)
                with _LLM_CACHE_LOCK:
                    cache_data = {}
                    if os.path.exists(cache_file):
                        try:
                            with open(cache_file, "r", encoding="utf-8") as f:
                                cache_data = json.load(f)
                        except Exception:
                            cache_data = {}
                    cache_data[cache_key] = data_to_cache
                    tmp = f"{cache_file}.{os.getpid()}.tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(cache_data, f, ensure_ascii=False, indent=2)
                    os.replace(tmp, cache_file)
            except Exception:
                pass # JSON parsing failed or cache write failed, handled gracefully
                
            return raw
        except Exception as e:
            last_err = str(e)
            low_err = last_err.lower()
            print(f"[Gemini async err] model={current_model} key=...{str(current_key)[-6:]} err={last_err[:300]}")
            is_bad_request = "400" in low_err or "invalid_argument" in low_err
            is_not_found = "404" in low_err or "no longer available" in low_err or "not found" in low_err
            is_zero_quota = is_zero_quota_error(last_err)
            is_daily_quota = is_daily_quota_error(last_err)
            is_overloaded = any(code in low_err for code in ("503", "unavailable", "high demand", "overloaded"))
            is_transient = is_overloaded or any(code in low_err for code in ("429", "resource_exhausted", "quota"))

            from utils.key_manager import is_invalid_api_key_error
            if is_invalid_api_key_error(last_err):
                if hasattr(mgr, "mark_key_invalid"):
                    mgr.mark_key_invalid(current_key)
                zero_quota_skips += 1
                continue

            if is_bad_request:
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    break
                continue

            if is_not_found:
                if hasattr(mgr, "mark_model_unavailable"):
                    mgr.mark_model_unavailable(current_model, key=current_key)
                zero_quota_skips += 1
                continue

            if is_zero_quota:
                if hasattr(mgr, "mark_zero_quota"):
                    mgr.mark_zero_quota(current_key, current_model)
                else:
                    mgr.mark_rate_limited(current_key, current_model)
                zero_quota_skips += 1
                continue

            # Daily-quota (PerDay) 429: permanently retire THIS (key, model) for today and
            # rotate immediately to the next healthy strong model WITHOUT incrementing consecutive_failures!
            if is_daily_quota:
                try:
                    mgr.mark_rate_limited(current_key, current_model, err_text=last_err)
                except TypeError:
                    mgr.mark_rate_limited(current_key, current_model)
                zero_quota_skips += 1
                continue

            # 503 overloaded: immediately cool down THIS model for 180s and rotate to the next
            # healthy strong model WITHOUT sleep stalls or aborting the sheet!
            if is_overloaded:
                try:
                    mgr.mark_rate_limited(current_key, current_model, err_text=last_err)
                except TypeError:
                    mgr.mark_rate_limited(current_key, current_model)
                if hasattr(mgr, "mark_model_overloaded"):
                    mgr.mark_model_overloaded(current_model, cooldown_seconds=180)
                zero_quota_skips += 1
                continue

            if is_transient:
                try:
                    mgr.mark_rate_limited(current_key, current_model, err_text=last_err)
                except TypeError:
                    mgr.mark_rate_limited(current_key, current_model)
            consecutive_failures += 1
            
            if not is_transient:
                if consecutive_failures >= max_attempts:
                    print(f"Aborting _ask_ai_with_retry after {consecutive_failures} non-rate-limit failures. Last error: {last_err}")
                    break
                continue
                
            transient_hits += 1
            if consecutive_failures >= max_attempts:
                print(f"Aborting _ask_ai_with_retry after {consecutive_failures} consecutive transient failures. Last error: {last_err}")
                break
            # Exponential backoff with jitter so burst 429s settle without dropping schedule pages
            base_wait = 0.45 if key_count > 1 else 1.5
            backoff = min(5.0, base_wait * (1.5 ** min(transient_hits - 1, 5))) + random.uniform(0.05, 0.25)
            await asyncio.sleep(backoff)
            
    return json.dumps({"_error": last_err})


def _vision_failure_fallback(drawing_type: str, err: object) -> dict:
    """Return an explicit failure marker instead of fabricated default villa dimensions."""
    return {
        "_ok": False,
        "_fallback": True,
        "_error": str(err or "Vision API failed"),
        "confidence": "failed (API Error)",
        "notes": f"Gemini vision call failed ({err}). Manual verification required.",
        "drawing_type": drawing_type,
    }


def extract_page(page_arr: np.ndarray, drawing_type: str, page_texts: str, user_id: int = None, previous_warnings: list = None, image_path: str = None, pdf_path: str = None, internal_page_idx: int = None, force_reextract: bool = False) -> dict:
    csv_injection = ""
    if pdf_path and internal_page_idx is not None:
        # Prevent catastrophic O(N^3) CPU hangs in pdfplumber by ONLY running table extraction on schedule pages.
        # Dense floor plans or CAD elevations will cause pdfplumber to freeze indefinitely trying to intersect thousands of lines.
        is_schedule = any(k in drawing_type.lower() for k in ["schedule", "table", "details"])
        if is_schedule:
            from pdf_engine.table_extractor import extract_tables_as_csv
            raw_csv = extract_tables_as_csv(pdf_path, internal_page_idx)
            if raw_csv:
                csv_injection = f"\n\n[DETERMINISTIC PDF EXTRACTION OVERRIDE]\nThe following is the raw CSV data of the tables extracted perfectly from the PDF using OCR. Rely on this text heavily for counts and dimensions, and use the image only as a visual reference:\n```csv\n{raw_csv}\n```\n"

        # Ground the model with deterministic vector geometry (scale, footprint,
        # closed-polygon area, dimension labels) read straight from the PDF paths.
        # Purely additive: it only appends context; failure leaves the prompt as-is.
        try:
            import fitz as _fitz
            from pdf_engine.vector_intelligence import build_geometry_context
            from workflow.vector_area_measure import detect_page_scale as _dps
            _doc = _fitz.open(pdf_path)
            if internal_page_idx < len(_doc):
                _pg = _doc[internal_page_idx]
                _geo = build_geometry_context(_pg, _dps(_pg))
                if _geo:
                    csv_injection += "\n\n" + _geo + "\n"
            _doc.close()
        except Exception:
            pass

    """
    Extract the values a drawing's formulas need.
    Uses AI Vision for complex readings, and strict Vector Math (PyMuPDF) for beam lengths.
    """
    from google import genai
    from google.genai import types
    import json
    import os
    import re

    # Smart Table Crop & Zoom (<10MB RAM under PDF_RENDER_LOCK) for schedule/table sheets & re-zoom retries
    table_crops: list[bytes] = []
    if pdf_path and internal_page_idx is not None:
        try:
            from workflow.table_cropper import render_smart_table_crops
            table_crops = render_smart_table_crops(
                pdf_path,
                internal_page_idx,
                drawing_type,
                max_crops=2,
                force_zoom=force_reextract,
            )
        except Exception:
            table_crops = []

    # Removed static api_key fallback as the KeyManager handles all keys dynamically
    if drawing_type in COLUMN_TYPES:
        full_prompt = COLUMN_PROMPT
    elif drawing_type in PERFLOOR_COLUMN_TYPES:
        full_prompt = PERFLOOR_COLUMN_PROMPT
    elif drawing_type in STAIRCASE_TYPES:
        full_prompt = STAIRCASE_PROMPT
    elif drawing_type in BEAM_SLAB_SCHEDULE_TYPES:
        full_prompt = BEAM_SLAB_SCHEDULE_PROMPT
        
    elif drawing_type in FOUNDATION_TYPES:
        import asyncio
        from utils.key_manager import get_key_manager
        mgr = get_key_manager()
        if image_path and os.path.exists(image_path):
            with open(image_path, "rb") as f: img_bytes = f.read()
        else:
            img_bytes = _png_bytes(page_arr)

        # Outlined-vector foundation plans (fewer than 4 selectable F#/CF# marks in PDF text):
        # render ONE ultra-crisp cropped plan image (excluding the right title-block strip) so
        # footing labels are razor-sharp WITHOUT overlapping halves that cause double-counting!
        if pdf_path and internal_page_idx is not None and os.path.exists(pdf_path):
            _fnd_txt_marks = re.findall(r"\b(?:CF|SF|RF|F)\s*0*\d+\*?\b", page_texts or "", re.I)
            if len(_fnd_txt_marks) < 4:
                try:
                    import fitz as _fitz_fn
                    from pdf_engine.pdf_loader import PDF_RENDER_LOCK as _FN_LOCK
                    with _FN_LOCK:
                        with _fitz_fn.open(pdf_path) as _fndoc:
                            if 0 <= internal_page_idx < len(_fndoc):
                                _fnpg = _fndoc[internal_page_idx]
                                _fnr = _fnpg.rect
                                _fnx = _fnr.x0 + (_fnr.width * 0.80 if _fnr.width > _fnr.height else _fnr.width * 0.96)
                                _fnclip = _fitz_fn.Rect(_fnr.x0, _fnr.y0, _fnx, _fnr.y1)
                                _fsc = min(2400.0 / max(_fnclip.width, _fnclip.height, 1.0), 3.0)
                                _fpix = _fnpg.get_pixmap(matrix=_fitz_fn.Matrix(_fsc, _fsc), clip=_fnclip, colorspace=_fitz_fn.csRGB, alpha=False)
                                img_bytes = _fpix.tobytes("jpeg", jpg_quality=92)
                                del _fpix
                except Exception:
                    pass
            
        async def run_foundations():
            from workflow.structural_extractors import FOUNDATION_DIMS_PROMPT, FOOTING_SCHEDULE_PROMPT
            p1 = FOUNDATION_DIMS_PROMPT + METRES_NOTE
            p2 = FOOTING_SCHEDULE_PROMPT + METRES_NOTE
            
            if previous_warnings and len(previous_warnings) > 0:
                warning_text = "\n- ".join(previous_warnings)
                refl = f"\n\n[CRITICAL SELF-REFLECTION REQUIRED]\nYour previous extraction failed these checks:\n- {warning_text}\nOutput a FIXED JSON."
                p1 += refl; p2 += refl
            
            p1 += csv_injection
            p2 += csv_injection
                
            if page_texts and page_texts.strip():
                txt = f"\n\n--- RAW TEXT ---\n{page_texts}\n-----------------"
                p1 += txt; p2 += txt
                
            t1 = _ask_ai_with_retry(img_bytes, p1, mgr, force_reextract=force_reextract, extra_images=table_crops, tier="quantity")
            t2 = _ask_ai_with_retry(img_bytes, p2, mgr, force_reextract=force_reextract, extra_images=table_crops, use_thinking=True, thinking_budget=1024, tier="quantity")
            r1, r2 = await asyncio.gather(t1, t2)
            
            d1 = parse_json(r1)
            d2 = parse_json(r2)
            if "_error" in d1 or "_error" in d2:
                err = d1.get("_error") or d2.get("_error")
                return _vision_failure_fallback(drawing_type, err)
            merged = {**d1, **d2}
            if d1.get("low_confidence_model") or d2.get("low_confidence_model"):
                merged["low_confidence_model"] = True
            merged["model_used"] = d2.get("model_used") or d1.get("model_used")
            return merged
            
        data = asyncio.run(run_foundations())
        if data.get("_ok") is False:
            return data
        # Deterministically compute sub-grade depths from printed levels + PDF text regex
        from workflow.structural_extractors import (
            compute_subgrade_depths_from_levels,
            extract_subgrade_from_pdf_text,
        )
        if page_texts:
            for _rk, _rv in extract_subgrade_from_pdf_text(page_texts).items():
                if data.get(_rk) is None:
                    data[_rk] = _rv
        _sub_depths = compute_subgrade_depths_from_levels(data)
        for _dk, _dv in _sub_depths.items():
            if _dk.startswith("_"):
                continue
            # Only fill when missing/zero — NEVER overwrite a genuinely printed 1.00 m value!
            if data.get(_dk) is None or (isinstance(data.get(_dk), (int, float)) and float(data.get(_dk)) <= 0 and _dk in ("excavation_depth", "neck_column_height", "solid_block_height")):
                data[_dk] = _dv
        if _sub_depths.get("_subgrade_derivation_log"):
            print(f"  [Sub-Grade Derived foundations] {_sub_depths['_subgrade_derivation_log']}")
        data = _normalize_units(data)
        
        from workflow.sanity_checks import perform_structural_sanity_checks
        warnings = perform_structural_sanity_checks(data, drawing_type)
        if warnings: data["_sanity_warnings"] = warnings
        
        data["_ok"] = True
        data["drawing_type"] = drawing_type
        return data

    elif drawing_type in TIE_BEAM_TYPES:
        import asyncio
        from utils.key_manager import get_key_manager
        mgr = get_key_manager()
        if image_path and os.path.exists(image_path):
            with open(image_path, "rb") as f: img_bytes = f.read()
        else:
            img_bytes = _png_bytes(page_arr)
            
        async def run_tie_beams():
            from workflow.structural_extractors import TB_SCHEDULE_PROMPT, TB_AREA_PROMPT
            p1 = TB_SCHEDULE_PROMPT + METRES_NOTE
            p2 = TB_AREA_PROMPT + METRES_NOTE
            if previous_warnings and len(previous_warnings) > 0:
                warning_text = "\n- ".join(previous_warnings)
                refl = f"\n\n[CRITICAL SELF-REFLECTION REQUIRED]\nYour previous extraction failed these checks:\n- {warning_text}\nOutput a FIXED JSON."
                p1 += refl; p2 += refl
                
            p1 += csv_injection
            p2 += csv_injection

            if page_texts and page_texts.strip():
                txt = f"\n\n--- RAW TEXT ---\n{page_texts}\n-----------------"
                p1 += txt; p2 += txt
            t1 = _ask_ai_with_retry(img_bytes, p1, mgr, force_reextract=force_reextract, use_thinking=True, thinking_budget=1024)
            t2 = _ask_ai_with_retry(img_bytes, p2, mgr, force_reextract=force_reextract, extra_images=table_crops, use_thinking=True, thinking_budget=1024)
            r1, r2 = await asyncio.gather(t1, t2)
            
            d1 = parse_json(r1)
            d2 = parse_json(r2)
            if "_error" in d1 or "_error" in d2:
                err = d1.get("_error") or d2.get("_error")
                return _vision_failure_fallback(drawing_type, err)
            merged = {**d1, **d2}
            if d1.get("low_confidence_model") or d2.get("low_confidence_model"):
                merged["low_confidence_model"] = True
            merged["model_used"] = d2.get("model_used") or d1.get("model_used")
            
            # --- VECTOR MEASUREMENT OVERRIDES ---
            if pdf_path and internal_page_idx is not None:
                try:
                    from workflow.vector_measure import measure_tie_beams
                    print(f"  [Vector Engine] Computing Tie Beams geometrically for page {internal_page_idx}...")
                    v_res = measure_tie_beams(pdf_path, internal_page_idx)
                    total_tb_m = sum(m.get("measured_m", 0) for m in v_res.values())
                    if total_tb_m > 0:
                        merged["tb_total_length"] = total_tb_m
                        merged["_tb_vector_data"] = v_res
                        merged["notes"] = (merged.get("notes", "") + f" [Vector Engine Computed: Tie Beam lengths computed geometrically from CAD vectors ({total_tb_m}m)]").strip()
                except Exception as ve:
                    print(f"  [Vector Engine Error] {ve}")
                    
            return merged
            
        data = asyncio.run(run_tie_beams())
        if data.get("_ok") is False:
            return data
        from workflow.structural_extractors import (
            compute_subgrade_depths_from_levels,
            extract_subgrade_from_pdf_text,
        )
        if page_texts:
            for _rk, _rv in extract_subgrade_from_pdf_text(page_texts).items():
                if data.get(_rk) is None:
                    data[_rk] = _rv
        _tb_sub = compute_subgrade_depths_from_levels(data)
        for _dk, _dv in _tb_sub.items():
            if _dk.startswith("_"):
                continue
            if data.get(_dk) is None:
                data[_dk] = _dv
        if _tb_sub.get("_subgrade_derivation_log"):
            print(f"  [Sub-Grade Derived tie_beam] {_tb_sub['_subgrade_derivation_log']}")
        data = _normalize_units(data)
        
        from workflow.sanity_checks import perform_structural_sanity_checks
        warnings = perform_structural_sanity_checks(data, drawing_type)
        if warnings: data["_sanity_warnings"] = warnings
        
        data["_ok"] = True
        data["drawing_type"] = drawing_type
        return data

    elif drawing_type in SLAB_TYPES or drawing_type == "roof_slab":
        import asyncio
        from utils.key_manager import get_key_manager
        mgr = get_key_manager()
        if image_path and os.path.exists(image_path):
            with open(image_path, "rb") as f: img_bytes = f.read()
        else:
            img_bytes = _png_bytes(page_arr)
            
        async def run_slabs():
            from workflow.structural_extractors import SLAB_AREA_PROMPT, ROOF_SLAB_AREA_PROMPT, BEAM_SCHEDULE_PROMPT
            p1 = (ROOF_SLAB_AREA_PROMPT if drawing_type == "roof_slab" else SLAB_AREA_PROMPT) + METRES_NOTE
            p2 = BEAM_SCHEDULE_PROMPT + METRES_NOTE
            if previous_warnings and len(previous_warnings) > 0:
                warning_text = "\n- ".join(previous_warnings)
                refl = f"\n\n[CRITICAL SELF-REFLECTION REQUIRED]\nYour previous extraction failed these checks:\n- {warning_text}\nOutput a FIXED JSON."
                p1 += refl; p2 += refl
            
            p1 += csv_injection
            p2 += csv_injection
                
            if page_texts and page_texts.strip():
                txt = f"\n\n--- RAW TEXT ---\n{page_texts}\n-----------------"
                p1 += txt; p2 += txt
            t1 = _ask_ai_with_retry(img_bytes, p1, mgr, force_reextract=force_reextract, use_thinking=True, thinking_budget=1024)
            t2 = _ask_ai_with_retry(img_bytes, p2, mgr, force_reextract=force_reextract, extra_images=table_crops, use_thinking=True, thinking_budget=1024)
            r1, r2 = await asyncio.gather(t1, t2)
            
            d1 = parse_json(r1)
            d2 = parse_json(r2)
            if "_error" in d1 or "_error" in d2:
                err = d1.get("_error") or d2.get("_error")
                return _vision_failure_fallback(drawing_type, err)
            merged = {**d1, **d2}
            if d1.get("low_confidence_model") or d2.get("low_confidence_model"):
                merged["low_confidence_model"] = True
            merged["model_used"] = d2.get("model_used") or d1.get("model_used")
            
            # --- VECTOR MEASUREMENT OVERRIDES ---
            if pdf_path and internal_page_idx is not None:
                try:
                    from workflow.vector_measure import measure_page
                    print(f"  [Vector Engine] Computing Structural Beams geometrically for page {internal_page_idx}...")
                    v_res = measure_page(pdf_path, internal_page_idx)
                    if v_res and merged.get("beams"):
                        replaced_count = 0
                        for b in merged["beams"]:
                            mk = normalize_mark(str(b.get("mark", "")).strip())
                            v_entry = v_res.get(mk)
                            if not v_entry:
                                continue
                            v_len = float(v_entry.get("measured_m") or 0)
                            v_matched = int(v_entry.get("matched") or 0)
                            ai_len = float(b.get("length") or b.get("length_m") or 0)
                            ai_cnt = int(b.get("count") or 1)
                            if v_len <= 0:
                                continue
                            # NEVER let a single-bay vector measurement (matched <= 1) crush a
                            # multi-span AI total (e.g. T2 3.05m overriding 18m total run)!
                            if v_matched <= 1 and (ai_cnt > 1 or (ai_len >= 6.0 and v_len < ai_len * 0.65)):
                                continue
                            b["length"] = v_len
                            b["_vector_measured"] = True
                            b["_vector_occurrences"] = v_matched
                            replaced_count += 1
                        if replaced_count > 0:
                            merged["notes"] = (merged.get("notes", "") + f" [Vector Engine Computed: {replaced_count} beam lengths computed geometrically from CAD vectors]").strip()
                except Exception as ve:
                    print(f"  [Vector Engine Error] {ve}")
                    
            return merged
            
        data = asyncio.run(run_slabs())
        if data.get("_ok") is False:
            return data
        data = _normalize_units(data)
        
        from workflow.sanity_checks import perform_structural_sanity_checks
        warnings = perform_structural_sanity_checks(data, drawing_type)
        if warnings: data["_sanity_warnings"] = warnings
        
        data["_ok"] = True
        data["drawing_type"] = drawing_type
        return data

    elif drawing_type in SCHEDULE_TYPES:
        full_prompt = SCHEDULE_PROMPT
    elif drawing_type in SETTING_OUT_TYPES:
        full_prompt = SETTING_OUT_PROMPT
    elif drawing_type in ELEVATION_TYPES:
        import asyncio
        from utils.key_manager import get_key_manager
        mgr = get_key_manager()
        from workflow.elevation_extractor import extract_elevation_data
        
        if image_path and os.path.exists(image_path):
            data = asyncio.run(
                extract_elevation_data(
                    image_path,
                    mgr,
                    extra_images=table_crops,
                    force_reextract=force_reextract,
                    drawing_type=drawing_type,
                )
            )
            if isinstance(data, dict) and "_error" in data:
                return _vision_failure_fallback(drawing_type, data.get("_error"))
        elif page_arr is not None:
            import tempfile
            _tmp_el = None
            try:
                _el_bytes = _png_bytes(page_arr)
                with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as _tf:
                    _tf.write(_el_bytes)
                    _tmp_el = _tf.name
                data = asyncio.run(
                    extract_elevation_data(
                        _tmp_el,
                        mgr,
                        extra_images=table_crops,
                        force_reextract=force_reextract,
                        drawing_type=drawing_type,
                    )
                )
                if isinstance(data, dict) and "_error" in data:
                    return _vision_failure_fallback(drawing_type, data.get("_error"))
            finally:
                if _tmp_el and os.path.exists(_tmp_el):
                    try:
                        os.unlink(_tmp_el)
                    except OSError:
                        pass
        else:
            data = {"gf_height_m": None, "f1_height_m": None, "total_villa_height_m": None, "parapet_height_m": None}
        if page_texts:
            from workflow.structural_extractors import (
                compute_subgrade_depths_from_levels,
                extract_subgrade_from_pdf_text,
            )
            for _rk, _rv in extract_subgrade_from_pdf_text(page_texts).items():
                if data.get(_rk) is None:
                    data[_rk] = _rv
            _el_sub = compute_subgrade_depths_from_levels(data)
            for _dk, _dv in _el_sub.items():
                if not _dk.startswith("_") and data.get(_dk) is None:
                    data[_dk] = _dv
        
        data["_ok"] = True
        data["drawing_type"] = drawing_type
        return data
    elif drawing_type in FLOORPLAN_TYPES:
        import asyncio
        from utils.key_manager import get_key_manager
        mgr = get_key_manager()
        
        if image_path and os.path.exists(image_path):
            with open(image_path, "rb") as f:
                img_bytes = f.read()
        else:
            img_bytes = _png_bytes(page_arr)

        # High-DPI Cropped-Building Rendering (ALL architectural floor plans — < 20 MB peak RAM):
        # Strip off the right title-block strip (keep left 80% building plan region) and render ONE
        # ultra-crisp 2400px JPEG so 20cm vs 10cm wall double-line widths, small wet-room dimensions,
        # and door swings are razor-sharp WITHOUT overlapping halves that cause double-counting!
        if pdf_path and internal_page_idx is not None and os.path.exists(pdf_path):
            try:
                import fitz as _fitz_fp
                from pdf_engine.pdf_loader import PDF_RENDER_LOCK as _FP_LOCK
                with _FP_LOCK:
                    with _fitz_fp.open(pdf_path) as _fpdoc:
                        if 0 <= internal_page_idx < len(_fpdoc):
                            _fppg = _fpdoc[internal_page_idx]
                            _fpr = _fppg.rect
                            _x_end = _fpr.x0 + (_fpr.width * 0.80 if _fpr.width > _fpr.height else _fpr.width * 0.96)
                            _fpclip = _fitz_fp.Rect(_fpr.x0, _fpr.y0, _x_end, _fpr.y1)
                            _fpsc = min(2400.0 / max(_fpclip.width, _fpclip.height, 1.0), 3.0)
                            _fppix = _fppg.get_pixmap(matrix=_fitz_fp.Matrix(_fpsc, _fpsc), clip=_fpclip, colorspace=_fitz_fp.csRGB, alpha=False)
                            img_bytes = _fppix.tobytes("jpeg", jpg_quality=92)
                            del _fppix
            except Exception:
                pass
            
        async def run_dedicated_extractors():
            from workflow.arch_extractor import ARCH_PROMPT
            from workflow.wall_extractor import WALL_PROMPT
            from workflow.openings_extractor import OPENINGS_PROMPT
            
            # Format prompts
            arch_p = ARCH_PROMPT + METRES_NOTE
            wall_p = WALL_PROMPT + METRES_NOTE
            open_p = OPENINGS_PROMPT + METRES_NOTE
            
            if previous_warnings and len(previous_warnings) > 0:
                warning_text = "\n- ".join(previous_warnings)
                refl = f"\n\n[CRITICAL SELF-REFLECTION REQUIRED]\nYour previous extraction failed these checks:\n- {warning_text}\nOutput a FIXED JSON."
                arch_p += refl; wall_p += refl; open_p += refl
            
            arch_p += csv_injection
            wall_p += csv_injection
            open_p += csv_injection
                
            if page_texts and page_texts.strip():
                txt = f"\n\n--- RAW TEXT ---\n{page_texts}\n-----------------"
                arch_p += txt; wall_p += txt; open_p += txt
                
            # Run all 3 dedicated extractors concurrently across separate API keys when
            # >= 3 keys are configured (zero extra image RAM, identical prompts & accuracy,
            # 3x faster per floor plan); stay sequential on single-key setups.
            if mgr.key_count() >= 3:
                arch_raw, wall_raw, open_raw = await asyncio.gather(
                    _ask_ai_with_retry(img_bytes, arch_p, mgr, force_reextract=force_reextract, use_thinking=True, thinking_budget=1024),
                    _ask_ai_with_retry(img_bytes, wall_p, mgr, force_reextract=force_reextract, use_thinking=True, thinking_budget=1024),
                    _ask_ai_with_retry(img_bytes, open_p, mgr, force_reextract=force_reextract),
                )
            else:
                arch_raw = await _ask_ai_with_retry(img_bytes, arch_p, mgr, force_reextract=force_reextract, use_thinking=True, thinking_budget=1024)
                wall_raw = await _ask_ai_with_retry(img_bytes, wall_p, mgr, force_reextract=force_reextract, use_thinking=True, thinking_budget=1024)
                open_raw = await _ask_ai_with_retry(img_bytes, open_p, mgr, force_reextract=force_reextract)
            
            arch_data = parse_json(arch_raw)
            wall_data = parse_json(wall_raw)
            open_data = parse_json(open_raw)
            
            if any("_error" in d for d in [arch_data, wall_data, open_data]):
                errs = [d.get("_error") for d in [arch_data, wall_data, open_data] if "_error" in d]
                err = errs[0] if errs else "Unknown Error"
                return _vision_failure_fallback(drawing_type, err)
            
            # Merge them together into the schema expected by _finishes_from_rooms
            merged = {}
            merged.update(arch_data)
            
            # Inject openings into the rooms array so _finishes_from_rooms can sum them up!
            rooms_arch = merged.get("rooms", [])
            rooms_open = open_data.get("rooms", [])
            for r_arch in rooms_arch:
                # Find matching room in openings
                for r_op in rooms_open:
                    if str(r_op.get("name", "")).lower() == str(r_arch.get("name", "")).lower():
                        if "doors_count" in r_op: r_arch["doors_count"] = r_op["doors_count"]
                        if "windows_count" in r_op: r_arch["windows_count"] = r_op["windows_count"]
                        break
            
            # Inject walls (deterministically sum itemized room-to-room segments when present!)
            from workflow.wall_extractor import sum_wall_segments
            wall_data = sum_wall_segments(wall_data)
            merged["wall_thickness_printed"] = bool(wall_data.get("wall_thickness_printed", False))
            if wall_data.get("wall_system"):
                merged["wall_system"] = wall_data.get("wall_system")
            if wall_data.get("segments"):
                merged["wall_segments"] = wall_data.get("segments")
            if wall_data.get("int_walls_10cm_m") is not None:
                merged["int_walls_10cm_m"] = wall_data.get("int_walls_10cm_m")
            else:
                merged["int_walls_10cm_m"] = 0.0
            if wall_data.get("int_walls_20cm_m") is not None:
                merged["int_walls_20cm_m"] = wall_data.get("int_walls_20cm_m")
            else:
                merged["int_walls_20cm_m"] = 0.0
            if wall_data.get("int_walls_total_m"):
                merged["int_walls_total_m"] = wall_data.get("int_walls_total_m")
                if not merged["int_walls_20cm_m"] and not merged["int_walls_10cm_m"]:
                    merged["int_walls_length"] = wall_data.get("int_walls_total_m")
            if any(d.get("low_confidence_model") for d in (arch_data, wall_data, open_data)):
                merged["low_confidence_model"] = True
            merged["model_used"] = arch_data.get("model_used") or wall_data.get("model_used") or open_data.get("model_used")
            return merged
            
        data = asyncio.run(run_dedicated_extractors())
        if data.get("_ok") is False:
            return data

        # Compute AI finishes & outer perimeter FIRST so vector measurements can be cross-validated!
        data = _finishes_from_rooms(data)
        ai_ext_perim = float(data.get("ext_perimeter") or 0.0)
        ai_int_total = (
            float(data.get("int_walls_20cm_m") or 0.0)
            + float(data.get("int_walls_10cm_m") or 0.0)
            or float(data.get("int_walls_total_m") or data.get("int_walls_length") or 0.0)
        )

        # --- GUARDED VECTOR MEASUREMENT OVERRIDE (ZERO BLIND OVERWRITES!) ---
        # Only accept vector measurements when BOTH sanity gates pass:
        #   (a) Scale verified against >=2 printed dimension strings within ±5%
        #   (b) Vector perimeter agrees with AI/grid perimeter within ±15% AND
        #       vector internal walls are within 0.5x-1.5x of AI estimate.
        if pdf_path and internal_page_idx is not None:
            try:
                from workflow.vector_arch_measure import extract_arch_vectors, should_accept_vector_walls
                print(f"  [Vector Engine] Checking Architectural Walls geometrically for page {internal_page_idx}...")
                v_res = extract_arch_vectors(pdf_path, internal_page_idx)
                accepted, gate_reason = should_accept_vector_walls(v_res, ai_ext_perim, ai_int_total)
                if accepted:
                    data["ext_perimeter"] = v_res["math_ext_perimeter_m"]
                    if data.get("wall_thickness_printed") or (float(data.get("int_walls_20cm_m") or 0) == 0 and float(data.get("int_walls_10cm_m") or 0) == 0):
                        data["int_walls_20cm_m"] = v_res["math_int_walls_20cm_m"]
                        data["int_walls_10cm_m"] = v_res.get("math_int_walls_10cm_m", 0.0)
                    data["notes"] = (data.get("notes", "") + f" [Vector Verified Perimeter: {v_res['math_ext_perimeter_m']}m | Parallel Walls: 20cm={v_res['math_int_walls_20cm_m']}m, 10cm={v_res.get('math_int_walls_10cm_m', 0.0)}m]").strip()
                else:
                    print(f"  [Vector Engine] Discarded arch vector override ({gate_reason}); keeping AI Vision dimensions.")
            except Exception as ve:
                print(f"  [Vector Engine Error] {ve}")
        
        # --- BULLSHIT FILTER ---
        try:
            length = float(data.get("overall_length_m") or 0.0)
            width = float(data.get("overall_width_m") or 0.0)
            bbox_area = length * width
            
            is_vector_measured = "Vector Verified Perimeter" in data.get("notes", "")
            
            if bbox_area > 0:
                area = float(data.get("total_floor_area") or 0.0)
                _has_full_rooms = len(data.get("rooms") or []) >= 8
                if area <= 0 or (area > bbox_area * 1.1 and not _has_full_rooms) or (area < bbox_area * 0.3 and bbox_area <= 650.0):
                    data["total_floor_area"] = round(bbox_area * 0.85, 2)
                    data["notes"] = (data.get("notes", "") + " [BULLSHIT FILTER: AI Area rejected. Geometric fallback used.]").strip()
                    
                perim = float(data.get("ext_perimeter") or 0.0)
                if not is_vector_measured and (perim <= 0 or perim > (length + width) * 4 or perim < (length + width) * 1.5):
                    data["ext_perimeter"] = round((length + width) * 2, 2)
                    data["notes"] = (data.get("notes", "") + " [BULLSHIT FILTER: AI Perimeter rejected. Geometric fallback used.]").strip()
        except Exception as e:
            print(f"Bullshit filter error: {e}")

        data = _normalize_units(data)
        
        from workflow.sanity_checks import perform_floor_plan_sanity_checks
        warnings = perform_floor_plan_sanity_checks(data)
        if warnings: data["_sanity_warnings"] = warnings
        
        data["_ok"] = True
        data["drawing_type"] = drawing_type
        return data
    else:
        prompt  = get_ai_prompt_for_drawing(drawing_type)
        config  = DRAWING_REQUIRED_INPUTS.get(drawing_type, {})
        extract = config.get("extract_only", [])
        # Build JSON schema
        schema = "{" + ", ".join(f'"{k}": null' for k in extract) + ', "confidence": "high|medium|low", "notes": ""}'
        full_prompt = f"""{prompt}

Return ONLY this JSON structure (null for not found):
{schema}"""

    full_prompt += METRES_NOTE
    full_prompt += csv_injection
    
    if user_id:
        from engine.qto_memory import format_rules_for_prompt
        memory_rules = format_rules_for_prompt(user_id)
        if memory_rules:
            full_prompt += "\n" + memory_rules
            
    if page_texts and page_texts.strip():
        full_prompt += f"\n\n--- RAW TEXT EXTRACTED FROM PDF (Use this to read blurry dimensions accurately) ---\n{page_texts}\n-----------------------------------------------------------------"

    if previous_warnings and len(previous_warnings) > 0:
        warning_text = "\n- ".join(previous_warnings)
        full_prompt += f"\n\n[CRITICAL SELF-REFLECTION REQUIRED]\nYour previous extraction of this exact drawing failed the following engineering sanity checks:\n- {warning_text}\n\nYou must carefully review the drawing again, find where you made a mistake, and output a FIXED JSON. Do NOT repeat the same mistake."

    import time
    import hashlib
    from utils.key_manager import get_key_manager
    mgr = get_key_manager()
    
    if image_path and os.path.exists(image_path):
        with open(image_path, "rb") as f:
            img_bytes = f.read()
    else:
        img_bytes = _png_bytes(page_arr)
    
    # MD5-based Caching Mechanism
    cache_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_qto_cache")
    os.makedirs(cache_dir, exist_ok=True)
    cache_file = os.path.join(cache_dir, "llm_cache.json")
    
    _sync_thinking = (
        drawing_type in COLUMN_TYPES
        or drawing_type in SCHEDULE_TYPES
        or drawing_type in BEAM_SLAB_SCHEDULE_TYPES
        or force_reextract
    )
    hasher = hashlib.md5()
    hasher.update(img_bytes)
    hasher.update(full_prompt.encode('utf-8'))
    for cb in table_crops[:2]:
        hasher.update(cb)
    hasher.update(f"|dt={drawing_type}|think={int(bool(_sync_thinking))}:1024".encode('utf-8'))
    cache_key = hasher.hexdigest()
    
    if not force_reextract and os.path.exists(cache_file):
        try:
            with _LLM_CACHE_LOCK:
                with open(cache_file, "r", encoding="utf-8") as f:
                    cache_data = json.load(f)
            if cache_key in cache_data:
                cached_res = dict(cache_data[cache_key])
                cached_res["drawing_type"] = drawing_type
                cached_res["detected_type"] = drawing_type
                cached_res["_from_cache"] = True
                return cached_res
        except Exception as cache_ex:
            print(f"Cache read error: {cache_ex}")
            
    last_err = ""
    key_count = max(1, mgr.key_count())
    import random, time
    from utils.key_manager import is_zero_quota_error, is_daily_quota_error, build_thinking_config
    max_attempts = min(18, max(10, key_count))
    max_zero_quota_skips = max(60, key_count * 7)
    cooldown_waits = 0
    consecutive_failures = 0
    zero_quota_skips = 0
    transient_hits = 0
    strong_wait_total = 0.0
    max_strong_wait_s = 16.0
    allow_lite_fallback = False
    mime_type = _detect_image_mime(img_bytes)
    _sync_prompt = full_prompt
    if table_crops:
        _sync_prompt += (
            "\n\n[ZOOMED SCHEDULE CROPS ATTACHED]\n"
            "High-resolution zoomed crop image(s) of the schedule/table region are attached after the full sheet. "
            "Read exact marks, dimensions, and counts primarily from the zoomed crop(s)."
        )
    
    while consecutive_failures < max_attempts and zero_quota_skips < max_zero_quota_skips:
        current_key, current_model = _pick_key_and_model_for_tier(mgr, "quantity", allow_lite_fallback)
        if (not current_key or current_key == "NO_API_KEY_FOUND") and not allow_lite_fallback:
            has_rec = mgr.has_recoverable_strong() if hasattr(mgr, "has_recoverable_strong") else False
            if has_rec and strong_wait_total < max_strong_wait_s:
                wait_s = min(5.0, max_strong_wait_s - strong_wait_total)
                strong_wait_total += wait_s
                print(f"[KeyTier sync] Strong models cooling down — waiting {wait_s:.1f}s ({strong_wait_total:.1f}/{max_strong_wait_s:.0f}s)...")
                time.sleep(wait_s)
                continue
            allow_lite_fallback = True
            continue
            
        if not current_key or current_key == "NO_API_KEY_FOUND":
            last_err = "No valid API key found. All keys in cooldown."
            cooldown_waits += 1
            if cooldown_waits > 3: # Max 45s wait
                print("Aborting synchronous extraction after 45s of total cooldown.")
                break
            print(f"All keys in cooldown. Waiting 15 seconds... (Wait {cooldown_waits}/3)")
            time.sleep(15)
            continue
            
        try:
            http_to = 60.0 if _sync_thinking else 75.0
            client = genai.Client(api_key=current_key, http_options={'timeout': http_to})
            parts = [types.Part.from_bytes(data=img_bytes, mime_type=mime_type)]
            for cb in table_crops[:2]:
                parts.append(types.Part.from_bytes(data=cb, mime_type=_detect_image_mime(cb)))
            parts.append(_sync_prompt)
            call_kw = {"model": current_model, "contents": parts}
            think_cfg = build_thinking_config(current_model, budget=1024) if _sync_thinking else None
            if think_cfg is not None:
                call_kw["config"] = think_cfg
            try:
                resp = client.models.generate_content(**call_kw)
            except Exception as cfg_err:
                err_s = str(cfg_err).lower()
                if think_cfg is not None and any(tok in err_s for tok in ("thinking", "400", "invalid_argument", "unknown name")):
                    call_kw.pop("config", None)
                    resp = client.models.generate_content(**call_kw)
                else:
                    raise
            if hasattr(mgr, "mark_success"):
                try:
                    mgr.mark_success(current_model, key=current_key)
                except TypeError:
                    mgr.mark_success(current_model)
            raw  = re.sub(r"```json|```", "", resp.text).strip()
            data = json.loads(raw)
            from utils.key_manager import is_lite_model
            data["model_used"] = current_model
            data["_model_used"] = current_model
            if is_lite_model(current_model):
                data["low_confidence_model"] = True
            
            # --- VECTOR MEASUREMENT OVERRIDES ---
            if pdf_path and internal_page_idx is not None:
                try:
                    from workflow.vector_measure import measure_tie_beams, measure_page
                    
                    if drawing_type in TIE_BEAM_TYPES:
                        print(f"  [Vector Engine] Computing Tie Beams geometrically for page {internal_page_idx}...")
                        v_res = measure_tie_beams(pdf_path, internal_page_idx)
                        total_tb_m = sum(m.get("measured_m", 0) for m in v_res.values())
                        if total_tb_m > 0:
                            data["tb_total_length"] = total_tb_m
                            data["_tb_vector_data"] = v_res
                            data["notes"] = (data.get("notes", "") + f" [100% Precision: Tie Beam lengths computed geometrically from CAD vectors ({total_tb_m}m)]").strip()
                            
                    elif drawing_type in SLAB_TYPES or drawing_type == "roof_slab":
                        print(f"  [Vector Engine] Computing Structural Beams geometrically for page {internal_page_idx}...")
                        v_res = measure_page(pdf_path, internal_page_idx)
                        if v_res and data.get("beams"):
                            replaced_count = 0
                            for b in data["beams"]:
                                mk = normalize_mark(str(b.get("mark", "")).strip())
                                v_entry = v_res.get(mk)
                                if not v_entry:
                                    continue
                                v_len = float(v_entry.get("measured_m") or 0)
                                v_matched = int(v_entry.get("matched") or 0)
                                ai_len = float(b.get("length") or b.get("length_m") or 0)
                                ai_cnt = int(b.get("count") or 1)
                                if v_len <= 0:
                                    continue
                                if v_matched <= 1 and (ai_cnt > 1 or (ai_len >= 6.0 and v_len < ai_len * 0.65)):
                                    continue
                                b["length"] = v_len
                                b["_vector_measured"] = True
                                b["_vector_occurrences"] = v_matched
                                replaced_count += 1
                            if replaced_count > 0:
                                data["notes"] = (data.get("notes", "") + f" [100% Precision: {replaced_count} beam lengths computed geometrically from CAD vectors]").strip()

                    elif drawing_type in SETTING_OUT_TYPES:
                        from workflow.vector_arch_measure import extract_setting_out_compound_length
                        so_vec = extract_setting_out_compound_length(pdf_path, internal_page_idx)
                        if so_vec and so_vec.get("compound_length_m", 0) > 0:
                            cur_cl = float(data.get("compound_length") or 0)
                            if cur_cl <= 0 or cur_cl > 260.0:
                                data["compound_length"] = so_vec["compound_length_m"]
                                data["notes"] = (data.get("notes", "") + f" [Streaming Vector Boundary: {so_vec['compound_length_m']}m]").strip()
                            if not data.get("plot_area") and so_vec.get("plot_area_m2", 0) > 0:
                                data["plot_area"] = so_vec["plot_area_m2"]
                        # Deterministic PDF text regex for printed Plot Area (m² or sq.ft) and Interlock Area
                        if page_texts:
                            if not data.get("plot_area"):
                                _pm = re.search(
                                    r"PLOT\s+AREA[^\n\d]{0,25}(\d[\d,]*(?:\.\d{1,2})?)\s*(SQ\.?\s*M|M2|M²|SQ\.?\s*FT|FT2|FT²)?",
                                    page_texts,
                                    re.IGNORECASE,
                                )
                                if _pm:
                                    try:
                                        _pv = float(_pm.group(1).replace(",", ""))
                                        _pu = (_pm.group(2) or "").upper()
                                        if "FT" in _pu or _pv > 2500.0:
                                            _pv = round(_pv / 10.7639, 2)
                                        if 120.0 <= _pv <= 5000.0:
                                            data["plot_area"] = round(_pv, 2)
                                    except (TypeError, ValueError):
                                        pass
                            if not data.get("interlock_area_m2"):
                                _im = re.search(
                                    r"(?:INTERLOCK(?:ING)?|PAVING|PAVED|HARDSCAPE)\s+AREA[^\n\d]{0,25}(\d[\d,]*(?:\.\d{1,2})?)\s*(SQ\.?\s*M|M2|M²|SQ\.?\s*FT|FT2)?",
                                    page_texts,
                                    re.IGNORECASE,
                                )
                                if _im:
                                    try:
                                        _iv = float(_im.group(1).replace(",", ""))
                                        _iu = (_im.group(2) or "").upper()
                                        if "FT" in _iu:
                                            _iv = round(_iv / 10.7639, 2)
                                        if 15.0 <= _iv <= 3000.0:
                                            data["interlock_area_m2"] = round(_iv, 2)
                                    except (TypeError, ValueError):
                                        pass
                except Exception as ve:
                    print(f"  [Vector Engine Error] {ve}")
            # ------------------------------------

            if drawing_type in FLOORPLAN_TYPES:
                data = _finishes_from_rooms(data)   # rooms → finishes inputs
                
            data = _normalize_units(data)        # mm → m safety net
            
            # --- SANITY CHECKS ---
            from workflow.sanity_checks import perform_floor_plan_sanity_checks, perform_structural_sanity_checks
            warnings = []
            if drawing_type in FLOORPLAN_TYPES:
                warnings.extend(perform_floor_plan_sanity_checks(data))
            else:
                warnings.extend(perform_structural_sanity_checks(data, drawing_type))
            
            if warnings:
                data["_sanity_warnings"] = warnings
                print(f"  [Sanity Checks] {len(warnings)} warnings found for {drawing_type}")
            # ---------------------
            
            data["_ok"]          = True
            data["drawing_type"] = drawing_type
            
            # Save to Cache (lock + atomic write — safe across worker threads)
            try:
                with _LLM_CACHE_LOCK:
                    cache_data = {}
                    if os.path.exists(cache_file):
                        try:
                            with open(cache_file, "r", encoding="utf-8") as f:
                                cache_data = json.load(f)
                        except Exception:
                            cache_data = {}  # corrupted cache -> rebuild instead of crashing
                    cache_data[cache_key] = data
                    tmp = f"{cache_file}.{os.getpid()}.tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(cache_data, f, ensure_ascii=False, indent=2)
                    os.replace(tmp, cache_file)  # atomic on the same filesystem
            except Exception as cache_ex:
                print(f"Cache write error: {cache_ex}")
                
            return data
            
        except Exception as e:
            last_err = str(e)
            low_err = last_err.lower()
            print(f"[Gemini sync err] model={current_model} key=...{str(current_key)[-6:]} err={last_err[:300]}")
            is_bad_request = "400" in low_err or "invalid_argument" in low_err
            is_not_found = "404" in low_err or "no longer available" in low_err or "not found" in low_err
            is_zero_quota = is_zero_quota_error(last_err)
            is_daily_quota = is_daily_quota_error(last_err)
            is_overloaded = any(code in low_err for code in ("503", "unavailable", "high demand", "overloaded"))
            is_transient = is_overloaded or any(code in low_err for code in ("429", "resource_exhausted", "quota"))

            from utils.key_manager import is_invalid_api_key_error
            if is_invalid_api_key_error(last_err):
                if hasattr(mgr, "mark_key_invalid"):
                    mgr.mark_key_invalid(current_key)
                zero_quota_skips += 1
                continue

            if is_bad_request:
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    break
                continue

            if is_not_found:
                if hasattr(mgr, "mark_model_unavailable"):
                    mgr.mark_model_unavailable(current_model, key=current_key)
                zero_quota_skips += 1
                continue

            if is_zero_quota:
                if hasattr(mgr, "mark_zero_quota"):
                    mgr.mark_zero_quota(current_key, current_model)
                else:
                    mgr.mark_rate_limited(current_key, current_model)
                zero_quota_skips += 1
                continue

            # Daily-quota (PerDay) 429: permanently retire THIS (key, model) for today and
            # rotate immediately to the next healthy strong model WITHOUT incrementing consecutive_failures!
            if is_daily_quota:
                try:
                    mgr.mark_rate_limited(current_key, current_model, err_text=last_err)
                except TypeError:
                    mgr.mark_rate_limited(current_key, current_model)
                zero_quota_skips += 1
                continue

            # 503 overloaded: immediately cool down THIS model for 180s and rotate to the next
            # healthy strong model WITHOUT sleep stalls or aborting the sheet!
            if is_overloaded:
                try:
                    mgr.mark_rate_limited(current_key, current_model, err_text=last_err)
                except TypeError:
                    mgr.mark_rate_limited(current_key, current_model)
                if hasattr(mgr, "mark_model_overloaded"):
                    mgr.mark_model_overloaded(current_model, cooldown_seconds=180)
                zero_quota_skips += 1
                continue

            if is_transient:
                try:
                    mgr.mark_rate_limited(current_key, current_model, err_text=last_err)
                except TypeError:
                    mgr.mark_rate_limited(current_key, current_model)
            consecutive_failures += 1
            
            if not is_transient:
                if consecutive_failures >= max_attempts:
                    print(f"Aborting synchronous extraction after {consecutive_failures} non-rate-limit failures. Last error: {last_err}")
                    break
                continue
                
            transient_hits += 1
            if consecutive_failures >= max_attempts:
                print(f"Aborting synchronous extraction after {consecutive_failures} consecutive transient failures. Last error: {last_err}")
                break
                
            base_wait = 0.45 if key_count > 1 else 1.5
            backoff = min(5.0, base_wait * (1.5 ** min(transient_hits - 1, 5))) + random.uniform(0.05, 0.25)
            time.sleep(backoff)

    # Explicit API failure marker (never inject fabricated villa dimensions)
    fallback_data = _vision_failure_fallback(
        drawing_type,
        f"Vision call failed after {max_attempts} attempts ({last_err})",
    )
    return fallback_data

def merge_schedule_json_to_results(results: dict):
    """
    Loads _schedule_data.json, _arch_data.json, and _openings_data.json
    from the active workspace directory and merges them into the `results`
    dictionary under the correct drawing types, translating keys to what
    the calculation engine expects.
    """
    import os, json

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
    def get_or_create(dtype):
        for data in results.values():
            if isinstance(data, dict) and data.get("drawing_type") == dtype:
                return data
        key = f"synthetic_{dtype}"
        results[key] = {
            "drawing_type": dtype,
            "_ok": True,
            "pdf": "architectural" if ("plan" in dtype or dtype in ("schedules", "setting_out")) else "structural",
            "page_num": 1,
            "page_index": 0
        }
        return results[key]

    # 1. Merge _schedule_data.json (Structural schedules)
    schedule_path = os.path.join(root, "_schedule_data.json")
    if os.path.exists(schedule_path):
        try:
            with open(schedule_path, encoding='utf-8') as f:
                sched = json.load(f)
            
            if "foundation" in sched:
                data = get_or_create("foundations")
                foots = sched["foundation"].get("footings", [])
                mapped = []
                for f in foots:
                    mapped.append({
                        "mark": f.get("type", ""),
                        "width": float(f.get("short_mm") or 0) / 1000.0,
                        "length": float(f.get("long_mm") or 0) / 1000.0,
                        "depth": float(f.get("depth_mm") or 0) / 1000.0,
                        "count": int(f.get("count") or 0)
                    })
                data["footings"] = mapped
                data["_ok"] = True

            if "tie_beam" in sched:
                data = get_or_create("tie_beam")
                tbs = sched["tie_beam"].get("tie_beams", [])
                if tbs:
                    data["tb_width"] = float(tbs[0].get("width_mm") or 200) / 1000.0
                    data["tb_depth"] = float(tbs[0].get("depth_mm") or 600) / 1000.0
                    measured_total = sum(float(t.get("length_m") or 0) for t in tbs)
                    if measured_total > 0:
                        data["tb_total_length"] = measured_total
                data["_ok"] = True

            for dtype, sched_key in [("slab_1st", "slab_1f"), ("slab_2nd", "slab_2f"), ("roof_slab", "slab_roof")]:
                if sched_key in sched:
                    data = get_or_create(dtype)
                    s = sched[sched_key]
                    data["slab_thickness"] = float(s.get("slab_thickness_mm") or 200) / 1000.0
                    beams = s.get("beams", [])
                    mapped_beams = []
                    for b in beams:
                        mapped_beams.append({
                            "mark": b.get("mark", ""),
                            "width": float(b.get("width_mm") or 200) / 1000.0,
                            "depth": float(b.get("depth_mm") or 600) / 1000.0,
                            "length": float(b.get("length_m") or b.get("span_m") or 0) or (float(b.get("count", 1)) * 4.5),
                            "count": int(b.get("count") or 1)
                        })
                    data["beams"] = mapped_beams
                    data["_ok"] = True

            if "column_schedule" in sched:
                for col_type in ("column_schedule", "upper_columns", "ground_columns"):
                    data = get_or_create(col_type)
                    cols = sched["column_schedule"].get("columns", [])
                    mapped_cols = []
                    for c in cols:
                        mapped_cols.append({
                            "mark": c.get("mark", ""),
                            "width_m": float(c.get("width_mm") or 200) / 1000.0,
                            "length_m": float(c.get("depth_mm") or 600) / 1000.0,
                            "count_gf": int(c.get("count_gf") or 0) if c.get("count_gf") is not None else 0,
                            "count_1f": int(c.get("count_1f") or 0) if c.get("count_1f") is not None else 0,
                            "count_2f": int(c.get("count_2f") or 0) if c.get("count_2f") is not None else 0,
                            "count_roof": int(c.get("count_roof") or 0) if c.get("count_roof") is not None else 0,
                        })
                    data["columns"] = mapped_cols
                    data["_ok"] = True
        except Exception as e:
            print(f"Error loading _schedule_data.json: {e}")

    # 2. Merge _arch_data.json (Architectural plan parameters)
    arch_path = os.path.join(root, "_arch_data.json")
    if os.path.exists(arch_path):
        try:
            with open(arch_path, encoding='utf-8') as f:
                arch_data = json.load(f)
            
            if arch_data.get("plot_area") is not None or arch_data.get("compound_length") is not None:
                so = get_or_create("setting_out")
                if arch_data.get("plot_area") is not None:
                    so["plot_area"] = arch_data["plot_area"]
                if arch_data.get("compound_length") is not None:
                    so["compound_length"] = arch_data["compound_length"]
                so["_ok"] = True

            if arch_data.get("longest_length") is not None or arch_data.get("longest_width") is not None:
                fnd = get_or_create("foundations")
                if arch_data.get("longest_length") is not None:
                    fnd["longest_length"] = arch_data["longest_length"]
                if arch_data.get("longest_width") is not None:
                    fnd["longest_width"] = arch_data["longest_width"]
                fnd["_ok"] = True

            if arch_data.get("gf_area") is not None or arch_data.get("external_perimeter") is not None:
                tb = get_or_create("tie_beam")
                if arch_data.get("gf_area") is not None:
                    tb["gf_area"] = arch_data["gf_area"]
                if arch_data.get("external_perimeter") is not None:
                    tb["ext_perimeter"] = arch_data["external_perimeter"]
                tb["_ok"] = True

            if arch_data.get("roof_slab_area") is not None or arch_data.get("roof_perimeter") is not None:
                rs = get_or_create("roof_slab")
                if arch_data.get("roof_slab_area") is not None:
                    rs["slab_area"] = arch_data["roof_slab_area"]
                if arch_data.get("roof_perimeter") is not None:
                    rs["roof_perimeter"] = arch_data["roof_perimeter"]
                rs["_ok"] = True

            fheights = arch_data.get("floor_heights") or []
            if fheights:
                plan_types = ["ground_floor_plan", "first_floor_plan", "second_floor_plan"]
                for idx, h in enumerate(fheights):
                    if idx < len(plan_types):
                        fl_plan = get_or_create(plan_types[idx])
                        fl_plan["floor_height"] = h
                        fl_plan["_ok"] = True

            slevels = arch_data.get("structural_levels")
            if slevels is not None:
                for dtype in ("slab_1st", "slab_2nd", "roof_slab"):
                    sl = get_or_create(dtype)
                    sl["structural_levels"] = slevels
                    sl["_ok"] = True

                # NOTE: structural_levels is carried in `results` dict entries;
                # no separate session-state write is needed in headless / API mode.

            floors = arch_data.get("floors") or {}
            floor_map = {
                "gf": "ground_floor_plan",
                "1f": "first_floor_plan",
                "2f": "second_floor_plan",
                "roof": "roof_floor_plan"
            }
            for f_key, plan_type in floor_map.items():
                f_val = floors.get(f_key)
                if isinstance(f_val, dict):
                    plan = get_or_create(plan_type)
                    area = f_val.get("area")
                    if area is None:
                        if f_key == "gf":
                            area = arch_data.get("gf_area")
                        elif f_key == "roof":
                            area = arch_data.get("roof_slab_area")
                    if area is not None:
                        plan["total_floor_area"] = area
                    
                    perim = f_val.get("ext_perimeter")
                    if perim is None:
                        if f_key == "gf":
                            perim = arch_data.get("external_perimeter")
                        elif f_key == "roof":
                            perim = arch_data.get("roof_perimeter")
                    if perim is not None:
                        plan["ext_perimeter"] = perim
                        
                    if f_val.get("wet_area") is not None:
                        plan["wet_area"] = f_val["wet_area"]
                    if f_val.get("wet_perimeter") is not None:
                        plan["wet_perimeter"] = f_val["wet_perimeter"]
                    if f_val.get("dry_perimeter") is not None:
                        plan["dry_perimeter"] = f_val["dry_perimeter"]
                    if f_val.get("wall_internal") is not None:
                        plan["int_walls_length"] = f_val["wall_internal"]
                    if f_val.get("dry_area") is not None:
                        plan["dry_area"] = f_val["dry_area"]
                    plan["_ok"] = True
        except Exception as e:
            print(f"Error loading _arch_data.json: {e}")

    # 3. Merge _openings_data.json (Doors & Windows schedules)
    openings_path = os.path.join(root, "_openings_data.json")
    if os.path.exists(openings_path):
        try:
            with open(openings_path, encoding='utf-8') as f:
                openings_data = json.load(f)
            
            if openings_data.get("doors") or openings_data.get("windows"):
                sched_entry = get_or_create("schedules")
                if openings_data.get("doors") is not None:
                    sched_entry["doors"] = openings_data["doors"]
                if openings_data.get("windows") is not None:
                    sched_entry["windows"] = openings_data["windows"]
                sched_entry["_ok"] = True
        except Exception as e:
            print(f"Error loading _openings_data.json: {e}")


# ── General Window Dimension Recovery (when marks are counted but W x H are missing) ──

WINDOW_SIZES_RECOVERY_PROMPT = """You are reading an architectural sheet (Window Schedule, Elevation, or Floor Plan) of a UAE villa.
Window marks were counted on the floor plans, but their real Width × Height dimensions are still missing.
Look carefully at ALL schedule tables, merged `SIZE (W x H)` columns, dimension lines, and window callouts for these marks: {marks_hint}

UNIT RULES (CRITICAL):
- Read printed units carefully (`mm`, `cm`, or `m`) and return EVERY width and height strictly in METRES:
  * Millimetres (e.g. 1500 x 2400 mm) -> width_m: 1.50, height_m: 2.40
  * Centimetres (e.g. 150 x 240 cm) -> width_m: 1.50, height_m: 2.40
  * Metres (e.g. 1.50 x 2.40 m) -> width_m: 1.50, height_m: 2.40
- Handle any mark prefix format (`W1`, `W-01`, `WIN-1`, `WINDOW-1`, `SW1`, `CW1`, `V1`, `P1`).
- NEVER invent or guess sizes — return ONLY marks whose real dimensions are printed on this sheet!

Return ONLY this JSON (no markdown):
{{"windows": [{{"mark": "W1", "width_m": 1.50, "height_m": 2.40}}], "confidence": "high|medium|low"}}"""


def _coerce_opening_dim_to_m(raw_val, unit_hint: str = "") -> float:
    """Convert a printed window width/height (m, cm, or mm) reliably into metres."""
    try:
        v = float(str(raw_val).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0
    if v <= 0:
        return 0.0
    u = (unit_hint or "").strip().lower()
    if u == "mm":
        v /= 1000.0
    elif u == "cm":
        v /= 100.0
    elif u == "m":
        pass
    else:
        if v >= 450.0:
            v /= 1000.0
        elif v > 20.0:
            v /= 100.0
    return round(v, 3) if 0.20 <= v <= 12.0 else 0.0


def parse_window_sizes_from_text(text: str) -> dict[str, tuple[float, float]]:
    """Deterministically extract `{NORMALIZED_MARK: (width_m, height_m)}` from PDF text
    for window schedules / callouts (`W-01 1500x2400`, `WIN-1 150 x 210 cm`, `W2 1.80 x 1.50 m`,
    and columnar table rows like `W1  1500  2100`)."""
    if not text or not text.strip():
        return {}
    out: dict[str, tuple[float, float]] = {}
    pat_x = re.compile(
        r"(?<![A-Z0-9.])((?:WINDOW|WIN|CW|KW|SW|AW|FW|LW|RW|TW|VW|BW|DW|LV|EV|W|V)[\-\s]?0*[1-9]\d?)"
        r"[^\n\d]{0,30}?(\d{1,4}(?:\.\d{1,2})?)\s*(mm|cm|m)?\s*[xX×\*]\s*(\d{1,4}(?:\.\d{1,2})?)\s*(mm|cm|m)?\b",
        re.IGNORECASE,
    )
    for m in pat_x.finditer(text):
        mk = normalize_mark(m.group(1))
        u1 = m.group(3) or m.group(5) or ""
        u2 = m.group(5) or m.group(3) or ""
        w_m = _coerce_opening_dim_to_m(m.group(2), u1)
        h_m = _coerce_opening_dim_to_m(m.group(4), u2)
        if mk and w_m > 0 and h_m > 0 and mk not in out:
            out[mk] = (round(w_m, 2), round(h_m, 2))

    # Secondary pattern: columnar schedule lines (`W1 | 1500 | 2400` or `W-01   1.50   2.10`)
    pat_col = re.compile(
        r"^\s*((?:WINDOW|WIN|CW|KW|SW|AW|FW|LW|RW|TW|VW|BW|DW|LV|EV|W|V)[\-\s]?0*[1-9]\d?)"
        r"[\s|,:;]+(\d{3,4}|\d\.\d{2})\s*(mm|cm|m)?[\s|,:;]+(\d{3,4}|\d\.\d{2})\s*(mm|cm|m)?\b",
        re.IGNORECASE | re.MULTILINE,
    )
    for m in pat_col.finditer(text):
        mk = normalize_mark(m.group(1))
        if not mk or mk in out:
            continue
        u1 = m.group(3) or m.group(5) or ""
        u2 = m.group(5) or m.group(3) or ""
        w_m = _coerce_opening_dim_to_m(m.group(2), u1)
        h_m = _coerce_opening_dim_to_m(m.group(4), u2)
        if w_m > 0 and h_m > 0:
            out[mk] = (round(w_m, 2), round(h_m, 2))
    return out


def _render_window_mark_crops(
    pdf_path: str | None,
    internal_page_idx: int | None,
    missing_marks: list[str],
    max_crops: int = 2,
) -> list[bytes]:
    """Locate bounding boxes of `W#` / `CW#` / `DW#` / `SW#` tokens via `fitz.search_for`
    and render crisp zoomed high-res crops around those marks (strictly under PDF_RENDER_LOCK
    with immediate buffer release) so Vision reads tiny printed W×H callouts on elevations & detail sheets."""
    if not pdf_path or internal_page_idx is None or not os.path.exists(pdf_path):
        return []
    import fitz
    from pdf_engine.pdf_loader import PDF_RENDER_LOCK, release_memory

    search_tokens = []
    seen_tok = set()
    for mk in (missing_marks or [])[:16]:
        nmk = normalize_mark(str(mk))
        if not nmk:
            continue
        m_parts = re.match(r"^([A-Z]+)(\d+)$", nmk)
        variants = [nmk]
        if m_parts:
            pref, num = m_parts.group(1), m_parts.group(2)
            variants.extend([f"{pref}-{num}", f"{pref}-0{num}" if len(num) == 1 else f"{pref}-{num}"])
        for v in variants:
            if v not in seen_tok:
                seen_tok.add(v)
                search_tokens.append(v)
    if not search_tokens:
        search_tokens = ["W1", "W2", "W3", "W-1", "W-01", "CW1", "DW1", "WINDOW"]

    crops: list[bytes] = []
    try:
        with PDF_RENDER_LOCK:
            with fitz.open(pdf_path) as doc:
                idx = int(internal_page_idx)
                if idx < 0 or idx >= len(doc):
                    return []
                page = doc[idx]
                r = page.rect
                pw, ph = float(r.width or 0), float(r.height or 0)
                if pw <= 10 or ph <= 10:
                    return []
                rects = []
                for tok in search_tokens:
                    for hit in (page.search_for(tok) or []):
                        if hit.width > 0 and hit.height > 0:
                            rects.append(hit)
                if not rects:
                    return []
                # Cluster hit rects into 1-2 tight zoom regions (split left/right if wide across sheet)
                xs0 = sorted(rc.x0 for rc in rects)
                ys0 = sorted(rc.y0 for rc in rects)
                xs1 = sorted(rc.x1 for rc in rects)
                ys1 = sorted(rc.y1 for rc in rects)
                pad_x, pad_y = pw * 0.08, ph * 0.10
                full_box = fitz.Rect(
                    max(r.x0, xs0[0] - pad_x),
                    max(r.y0, ys0[0] - pad_y),
                    min(r.x1, xs1[-1] + pad_x),
                    min(r.y1, ys1[-1] + pad_y),
                )
                clips = []
                if full_box.width > pw * 0.58 and max_crops >= 2:
                    mid_x = (full_box.x0 + full_box.x1) / 2.0
                    clips.append(fitz.Rect(full_box.x0, full_box.y0, min(r.x1, mid_x + pw * 0.04), full_box.y1))
                    clips.append(fitz.Rect(max(r.x0, mid_x - pw * 0.04), full_box.y0, full_box.x1, full_box.y1))
                else:
                    clips.append(full_box)

                is_render = os.environ.get("RENDER") in ("true", "1")
                cap_px = 1200.0 if is_render else 1600.0
                for clip in clips[:max(1, max_crops)]:
                    ms = max(1.0, clip.width, clip.height)
                    scale = min(cap_px / ms, 3.0)
                    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, colorspace=fitz.csRGB, alpha=False)
                    jpg = pix.tobytes("jpeg", jpg_quality=86)
                    del pix
                    if jpg:
                        crops.append(jpg)
    except Exception:
        return []
    finally:
        release_memory()
    return crops


def extract_window_sizes_targeted(
    image_path: str | None,
    pdf_path: str | None,
    internal_page_idx: int | None,
    drawing_type: str,
    missing_marks: list[str],
    page_texts: str = "",
) -> dict[str, tuple[float, float]]:
    """Recover missing `{NORMALIZED_MARK: (width_m, height_m)}` from a candidate sheet
    (schedules / window detail sheets / elevations / floor plans) using deterministic text parsing first,
    then zoomed `fitz.search_for` token crops around `W#` marks (or smart table crop) + fast strong Vision."""
    found = parse_window_sizes_from_text(page_texts or "")
    target_set = {normalize_mark(m) for m in (missing_marks or []) if m}
    if target_set and target_set.issubset(found.keys()):
        return found

    if not image_path or not os.path.exists(image_path):
        return found

    try:
        import asyncio
        from utils.key_manager import get_key_manager
        from workflow.table_cropper import render_smart_table_crops

        mgr = get_key_manager()
        if mgr.key_count() == 0:
            return found

        # Prefer exact `fitz.search_for` zoomed crops around actual W# tokens on the sheet;
        # fall back to 1 sharp Smart Table Crop if marks are raster/SHX strokes.
        crops = _render_window_mark_crops(pdf_path, internal_page_idx, list(target_set), max_crops=2)
        if not crops:
            crops = render_smart_table_crops(
                pdf_path,
                internal_page_idx,
                drawing_type or "schedules",
                max_crops=1,
                force_zoom=True,
            )
        with open(image_path, "rb") as f:
            img_bytes = f.read()

        marks_hint = ", ".join(sorted(target_set)[:30]) if target_set else "W1..W30, SW1.., CW1.., V1.."
        prompt = WINDOW_SIZES_RECOVERY_PROMPT.format(marks_hint=marks_hint)
        if page_texts and page_texts.strip():
            prompt += f"\n\n--- RAW TEXT ---\n{page_texts[:3000]}\n-----------------"

        raw = asyncio.run(
            _ask_ai_with_retry(
                img_bytes,
                prompt,
                mgr,
                force_reextract=True,
                extra_images=crops,
                use_thinking=False,
                tier="quantity",
            )
        )
        parsed = parse_json(raw)
        for item in (parsed.get("windows") or []):
            if not isinstance(item, dict):
                continue
            mk = normalize_mark(str(item.get("mark") or item.get("type") or "").strip())
            if not mk:
                continue
            w_raw = item.get("width_m") if item.get("width_m") not in (None, "") else (item.get("width_mm") or item.get("width_cm") or item.get("width"))
            h_raw = item.get("height_m") if item.get("height_m") not in (None, "") else (item.get("height_mm") or item.get("height_cm") or item.get("height"))
            wu = "mm" if (item.get("width_mm") and not item.get("width_m")) else ("cm" if (item.get("width_cm") and not item.get("width_m")) else "")
            hu = "mm" if (item.get("height_mm") and not item.get("height_m")) else ("cm" if (item.get("height_cm") and not item.get("height_m")) else "")
            w_m = _coerce_opening_dim_to_m(w_raw, wu)
            h_m = _coerce_opening_dim_to_m(h_raw, hu)
            if w_m > 0 and h_m > 0 and mk not in found:
                found[mk] = (round(w_m, 2), round(h_m, 2))
    except Exception as exc:
        print(f"  [window_size_recovery] skipped ({drawing_type}): {exc}")

    return found




