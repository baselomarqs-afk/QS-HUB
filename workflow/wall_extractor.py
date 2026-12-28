import json
import logging
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

# Prompt strictly focused on tracing internal wall lengths with anti-double-count rules
WALL_PROMPT = """This is a floor plan of a UAE villa. Your ONLY task is to measure the total length of INTERNAL partition walls on this floor using the printed room dimensions and grid lines.

STRICT ANTI-DOUBLE-COUNT RULES:
1. EXCLUDE ALL EXTERNAL PERIMETER WALLS completely — NEVER include outer facade walls in internal wall totals.
2. COUNT EACH SHARED INTERNAL WALL BETWEEN TWO ADJACENT ROOMS ONCE ONLY (never add both sides of the same wall).
3. NEVER COUNT THE SAME WALL IN BOTH `int_walls_20cm_m` AND `int_walls_10cm_m` — the two groups must be strictly mutually exclusive (`int_walls_total_m = int_walls_20cm_m + int_walls_10cm_m`).
4. DISTINGUISH 10cm/15cm THIN PARTITIONS FROM 20cm MAIN WALLS: Check the drawing's wall-thickness legend/notes AND compare drawn wall thicknesses carefully. Put thin non-structural interior partitions (visibly thinner lines around bathrooms/WCs, closets/dressing rooms, pantries, shafts/ducts, light kitchen dividers, OR labelled `100mm`/`10cm`/`150mm`) in `int_walls_10cm_m`, and put standard 200mm (20cm) main room-dividing walls in `int_walls_20cm_m`. DO NOT fabricate `10cm` walls if all internal walls on the plan are clearly 200mm thick — return `0.0` and `wall_thickness_printed: false` when no thinner partitions exist.

Extract (ALL in METRES):
- "int_walls_20cm_m": total length (METRES) of internal 20cm (200mm) main room-dividing walls on this floor.
- "int_walls_10cm_m": total length (METRES) of clearly labelled or visibly thinner 10cm (100mm) internal partitions on this floor, else 0.0.
- "int_walls_total_m": total combined length (METRES) of ALL internal walls on this floor (`int_walls_20cm_m + int_walls_10cm_m`).
- "wall_thickness_printed": true ONLY if the plan explicitly labels `200mm`/`100mm` (or `20cm`/`10cm`) wall thicknesses OR clearly draws thinner 10cm partitions distinct from 20cm walls, else false.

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
