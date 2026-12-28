import json
import logging
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

# Prompt strictly focused on tracing wall lengths
WALL_PROMPT = """This is a floor plan of a UAE villa. Your ONLY task is to measure the NET total length of INTERNAL partition walls on this floor using the printed room dimensions and grid lines.

STRICT ANTI-DOUBLE-COUNTING RULES (CRITICAL — FOLLOW EXACTLY):
1. NEVER include ANY external outer-shell walls (exterior perimeter walls belong to External Thermal Block, NOT internal walls!).
2. NEVER double-count a shared interior partition wall between two adjacent rooms — trace each wall segment ONCE (if Room A and Room B share a 4.5m wall, count 4.5m ONCE, NOT 9.0m!).
3. Do NOT count open archways, open corridors/hallways without physical masonry walls, staircases voids, or balcony railings as internal blockwork walls.
4. Sanity check before answering: on a typical 180–250 m² UAE villa floor, net internal masonry wall length is typically ~40–85 m (roughly 0.25–0.40 m per m² of floor area). If your sum is much higher, you double-counted room perimeters or included external walls — re-measure cleanly!

Read every printed dimension line and wall-thickness label/legend/callout on the plan (e.g. "200mm BLOCK", "100mm PARTITION", "20cm", "10cm", wall legend).
- "int_walls_20cm_m": net length (METRES) of internal 20cm (200mm) masonry walls ONLY if wall thicknesses are explicitly printed/labelled or unmistakably shown in the wall legend.
- "int_walls_10cm_m": net length (METRES) of internal 10cm (100mm) thin partitions ONLY if explicitly printed/labelled or shown in the wall legend.
- "int_walls_total_m": net combined length (METRES) of ALL internal masonry walls on this floor (each shared partition counted ONCE, external walls EXCLUDED).
- "wall_thickness_printed": true if the plan explicitly labels 20cm vs 10cm wall thicknesses, else false (in which case return null for int_walls_20cm_m and int_walls_10cm_m and put the net measured total in int_walls_total_m).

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
