import json
import logging
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

# Prompt strictly focused on tracing wall lengths
WALL_PROMPT = """This is a floor plan of a UAE villa. Your ONLY task is to measure the total length of INTERNAL partition walls on this floor using the printed room dimensions and grid lines. DO NOT count external perimeter walls inside internal walls, and do not double-count shared walls between two rooms.

Read every printed dimension line and wall-thickness label/legend/callout on the plan (e.g. "200mm BLOCK", "100mm PARTITION", "20cm", "10cm", wall legend).
- "int_walls_20cm_m": total length (METRES) of internal 20cm (200mm) walls ONLY if wall thicknesses are explicitly printed/labelled or unmistakably shown in the wall legend.
- "int_walls_10cm_m": total length (METRES) of internal 10cm (100mm) thin partitions ONLY if explicitly printed/labelled or shown in the wall legend.
- "int_walls_total_m": total combined length (METRES) of ALL internal walls on this floor (sum of all interior wall segments from printed room dimensions).
- "wall_thickness_printed": true if the plan explicitly labels 20cm vs 10cm wall thicknesses, else false (in which case return null for int_walls_20cm_m and int_walls_10cm_m and put the measured total in int_walls_total_m).

Return ONLY this JSON (no markdown):
{
  "int_walls_10cm_m": null,
  "int_walls_20cm_m": null,
  "int_walls_total_m": 0.0,
  "wall_thickness_printed": false,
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
