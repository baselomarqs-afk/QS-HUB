import json
import logging
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

ARCH_PROMPT = """This is a floor plan of a UAE villa. Your task is to extract the overall building footprint dimensions and the complete list of rooms.

First, identify the MAXIMUM outer bounding box of the VILLA BUILDING OUTER WALLS ONLY (NEVER the outer plot/land boundary dimensions, and NEVER a single room or single bay!):
- TWIN / SEMI-DETACHED / MIRRORED VILLAS: If this plan shows TWO symmetrical/mirrored residential units side-by-side (e.g., Twin Villa / Duplex with two Living rooms, two Kitchens, two staircases), measure the ENTIRE combined building footprint spanning BOTH units, and list EVERY room from BOTH Left and Right units separately (e.g., "Living Area (Left)", "Living Area (Right)") — NEVER omit the mirrored unit!
- "overall_length_m": The TOTAL outermost dimension spanning the full length of the VILLA BUILDING outer walls — ALWAYS verify by summing EVERY bay along the full outermost horizontal/vertical grid chain from the first grid line (e.g., Grid 1 or A) to the very last grid line (e.g., Grid 6 or L); typically 12-28m for a UAE villa — NEVER stop partway down a long plan, NEVER read the plot boundary length like 35-50m, and NEVER a single 5-6m room!
- "overall_width_m": The TOTAL outermost orthogonal dimension spanning the full width of the VILLA BUILDING outer walls — ALWAYS sum EVERY bay along the perpendicular outer grid chain (typically 10-24m — NEVER the plot boundary width!).
- "printed_floor_area_m2": If the drawing explicitly prints a total BUILT-UP floor area (BUA) for THIS specific floor (in m², EXCLUDING open roof terraces/patios!), enter it here, else null.
- "balcony_terrace_area_m2": Total area (sqm) of any open external balconies or terraces shown on this floor (do NOT include open roof terrace area inside indoor room areas or printed_floor_area_m2).
- "compound_length": ONLY if a plot boundary / compound / fence wall is drawn & dimensioned around the villa on THIS ground-floor site plan (labelled BOUNDARY WALL / COMPOUND WALL / FENCE WALL — excluding existing neighbor walls), enter the total new wall length in metres, else null.

Then, list EVERY SINGLE enclosed indoor room and balcony/terrace shown on the plan ONCE ONLY (NEVER duplicate a room or list the same Kitchen/Corridor/Living area twice! Include ALL corridors, lobbies, halls, foyers, majlis, living, dining, bedrooms, dressing rooms, maid room, store, staircase hall, AND all wet rooms).
- DO NOT include outdoor site areas outside the building footprint (NEVER list SWIMMING POOL, CAR PARKING, CAR SHADE, GARDEN, OUTSIDE SITTING, YARD, DRIVEWAY, SETBACK, or DOUBLE-HEIGHT VOID as indoor rooms!).
- DIMENSION-CHAIN READING: For every room, read its printed length_m and width_m. If a room's text label omits L × W inside the room, read its real length_m and width_m directly from the adjacent interior/exterior dimension chains or grid spacings — NEVER leave length_m/width_m as null or 0 when dimension chains are visible on the plan!
For each room:
- "name": The exact name of the room (e.g. "Master Bedroom", "Kitchen", "Majlis", "Hallway").
- "length_m": Length of the room (meters) read from room label or dimension chains.
- "width_m": Width of the room (meters) read from room label or dimension chains.
- "area_m2": Area of the room if explicitly stated, otherwise compute L*W.

CRITICAL - WET ROOMS & BALCONIES: You MUST include EVERY wet room AND every balcony/terrace, each with its real printed length_m and width_m:
- Wet rooms (check ALL UAE abbreviations): KITCHEN / KITCH / DIRTY KITCHEN, ALL bathrooms (BATH / M.BATH / MAID BATH / ENSUITE / BATHROOM), TOILET / TOIL / G.TOILET / M.TOILET, W.C / WC, POWDER / P.R, WASH / WASH AREA / ABLUTION, LAUNDRY / LAUND / UTILITY, and PANTRY.
- Open balconies & terraces: BALCONY / BALC, TERRACE / TERR / OPEN TERRACE / VERANDA / LOGGIA.
These rooms drive waterproofing and wall-tiling quantities — read each small room's printed dimension lines; do NOT merge or omit small wet rooms or balconies.

Return ONLY this JSON (no markdown):
{
  "overall_length_m": 0.0,
  "overall_width_m": 0.0,
  "printed_floor_area_m2": null,
  "balcony_terrace_area_m2": 0.0,
  "compound_length": null,
  "rooms": [
    {"name": "", "length_m": 0.0, "width_m": 0.0, "area_m2": 0.0}
  ],
  "confidence":"high|medium|low","notes":""
}"""

async def extract_arch_data(image_path: str, key_manager: KeyManager = None) -> dict:
    from workflow.step3_extract import _ask_ai_with_retry
    with open(image_path, "rb") as f:
        img_bytes = f.read()
    raw = await _ask_ai_with_retry(img_bytes, ARCH_PROMPT, key_manager)
    import re
    raw = re.sub(r"```json|```", "", raw).strip()
    return json.loads(raw)
