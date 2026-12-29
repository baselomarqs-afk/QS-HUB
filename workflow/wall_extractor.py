import json
import logging
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

# Prompt strictly focused on tracing internal wall lengths with anti-double-count rules
WALL_PROMPT = """This is a floor plan of a UAE villa. Your ONLY task is to measure the COMPLETE total length of INTERNAL partition walls on this floor systematically using the printed room dimensions and grid lines.

SYSTEMATIC TRACING & ANTI-DOUBLE-COUNT RULES:
1. EXCLUDE ALL EXTERNAL PERIMETER WALLS completely — NEVER include outer facade walls in internal wall totals.
2. TWIN / MIRRORED VILLAS: If the plan shows two symmetrical/mirrored units side-by-side, measure ALL internal partition walls across BOTH units combined (including the party/dividing wall between units once) — NEVER measure only one half!
3. TRACE EVERY SINGLE INTERNAL WALL ROOM-BY-ROOM: scan all horizontal internal walls top-to-bottom, then all vertical internal walls left-to-right (including bedroom walls, bathroom/WC walls, dressing/closet walls, kitchen/pantry/laundry walls, corridor/hallway walls, staircase enclosure walls, and majlis/living/dining dividers). Do NOT skip small rooms or short corridor partitions.
3. COUNT EACH SHARED INTERNAL WALL BETWEEN TWO ADJACENT ROOMS ONCE ONLY (never add both sides of the same wall).
4. NEVER COUNT THE SAME WALL IN BOTH `int_walls_20cm_m` AND `int_walls_10cm_m` — the two groups must be strictly mutually exclusive (`int_walls_total_m = int_walls_20cm_m + int_walls_10cm_m`).
5. DISTINGUISH THIN PARTITIONS (10cm / 15cm) FROM 20cm MAIN WALLS:
   - Check the drawing's wall-thickness legend/notes AND visually compare drawn wall line-pair thicknesses across the plan.
   - Put ALL thinner non-structural interior partitions (100mm/10cm or 150mm/15cm hollow block: visibly thinner walls around bathrooms/toilets/WCs/washrooms, dressing rooms & walk-in closets, pantry/laundry/store/maid dividers, shafts/ducts, and thin secondary partitions) into `int_walls_10cm_m`.
   - Put full-thickness 200mm (20cm) main structural/acoustic room-dividing walls (staircase/lift walls, majlis/living main dividers, main bedroom walls drawn at full 200mm thickness) into `int_walls_20cm_m`.
   - Return `int_walls_10cm_m: 0.0` ONLY when every single internal wall on the plan is clearly drawn at full 200mm thickness.

Extract (ALL in METRES):
- "int_walls_20cm_m": total length (METRES) of internal 20cm (200mm) main room-dividing walls on this floor.
- "int_walls_10cm_m": total length (METRES) of thin 10cm/15cm (100mm/150mm) non-structural interior partitions on this floor.
- "int_walls_total_m": total combined length (METRES) of ALL internal walls on this floor (`int_walls_20cm_m + int_walls_10cm_m`).
- "wall_thickness_printed": true if the plan explicitly labels `200mm`/`150mm`/`100mm` (or `20cm`/`15cm`/`10cm`) wall thicknesses OR visibly draws thinner partitions distinct from 200mm walls, else false.

Return ONLY this JSON (no markdown):
{
  "int_walls_10cm_m": 0.0,
  "int_walls_20cm_m": 0.0,
  "int_walls_total_m": 0.0,
  "wall_thickness_printed": false,
  "confidence": "high|medium|low",
  "notes": ""
}"""

async def extract_wall_data(image_path: str, key_manager: KeyManager = None) -> dict:
    from workflow.step3_extract import _ask_ai_with_retry
    with open(image_path, "rb") as f:
        img_bytes = f.read()
    raw = await _ask_ai_with_retry(img_bytes, WALL_PROMPT, key_manager)
    import re
    raw = re.sub(r"```json|```", "", raw).strip()
    return json.loads(raw)
