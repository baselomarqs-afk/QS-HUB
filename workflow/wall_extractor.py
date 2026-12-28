import json
import logging
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

# Prompt strictly focused on tracing wall lengths
WALL_PROMPT = """This is a floor plan of a UAE villa. Your ONLY task is to measure the total length of INTERNAL partition walls on this floor using the printed room dimensions and grid lines. DO NOT count external perimeter walls inside internal walls, and do not double-count shared walls between two rooms.

Read every printed dimension line, wall-thickness label/legend/callout (e.g. "200mm BLOCK", "100mm PARTITION", "20cm", "10cm"), AND the drawn wall thicknesses on the plan:
- "int_walls_20cm_m": total length (METRES) of internal 20cm (200mm) load-bearing / main room-dividing internal walls on this floor.
- "int_walls_10cm_m": total length (METRES) of thin internal 10cm (100mm) partition walls on this floor (thin single-block partitions around bathrooms, WCs, kitchens, maid rooms, ducts, closets/dressing rooms, and small utility partitions). Measure them directly from the plan dimensions — do NOT return 0 if thin interior bathroom/kitchen/duct/closet partitions exist on this floor!
- "int_walls_total_m": total combined length (METRES) of ALL internal walls on this floor (`int_walls_20cm_m + int_walls_10cm_m`).
- "wall_thickness_printed": true if the plan shows distinct 20cm vs 10cm walls (via labels, legend, or clearly thinner drawn partition walls), else false.

Return ONLY this JSON (no markdown):
{
  "int_walls_10cm_m": 0.0,
  "int_walls_20cm_m": 0.0,
  "int_walls_total_m": 0.0,
  "wall_thickness_printed": true,
  "confidence":"high|medium|low","notes":""
}"""

async def extract_wall_data(image_path: str, key_manager: KeyManager = None) -> dict:
    from workflow.step3_extract import _ask_ai_with_retry
    with open(image_path, "rb") as f:
        img_bytes = f.read()
    raw = await _ask_ai_with_retry(img_bytes, WALL_PROMPT, key_manager)
    import re
    raw = re.sub(r"```json|```", "", raw).strip()
    return json.loads(raw)
