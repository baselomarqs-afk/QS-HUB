import json
import logging
import re
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

# Prompt strictly focused on extracting height levels & sub-grade section levels from Elevations and Sections
ELEVATION_PROMPT = """This is an Architectural Elevation or Section drawing of a UAE villa. Your ONLY task is to extract the printed vertical heights, parapet height, and any sub-grade/foundation section levels shown on this sheet. DO NOT guess — if a value is not clearly printed, return null.

Look carefully for level markers, elevation tags, datum lines, or vertical dimension chains (FFL, SSL, NGL, Road/Gate Level, Top/Bottom of Tie Beam, Top/Bottom of Footing, Bottom of PCC, Top of Parapet).
Extract ALL values in METRES:
- "gf_height_m": Ground floor-to-floor height (1F FFL minus GF FFL)
- "f1_height_m": First floor-to-floor height (Roof/2F FFL minus 1F FFL)
- "f2_height_m": Second floor-to-floor height if G+2 villa, else null
- "total_villa_height_m": Total height from Ground Level to Roof Slab / Top of Parapet
- "parapet_height_m": Printed height of the roof parapet wall (e.g. 1.00, 1.20, 1.50), else null
- "parapet_thickness_m": Printed thickness of the roof parapet wall (e.g. 0.20), else null
- "ffl_m": Ground Floor FFL datum (m), else null
- "ngl_m": Natural Ground Level / Road Level / Gate Level (m), else null
- "top_of_tie_beam_m": Top of Tie Beam level if shown on section, else null
- "bottom_of_tie_beam_m": Bottom (soffit) of Tie Beam level if shown on section, else null
- "top_of_footing_m": Top of Footing level if shown on section, else null
- "bottom_of_footing_m": Bottom of Footing level if shown on section, else null
- "top_of_pcc_m": Top of PCC / Blinding level if shown on section, else null
- "bottom_of_pcc_m": Bottom of PCC / Founding Level if shown on section, else null
- "excavation_depth": Explicit printed excavation/founding depth below NGL if shown, else null
- "neck_column_height": Explicit printed neck-column height (top of footing to underside of tie beam) if shown, else null
- "solid_block_height": Explicit printed sub-grade solid block height below tie beam if shown, else null

Return ONLY this JSON (no markdown, no explanations):
{
  "gf_height_m": null,
  "f1_height_m": null,
  "f2_height_m": null,
  "total_villa_height_m": null,
  "parapet_height_m": null,
  "parapet_thickness_m": null,
  "ffl_m": null,
  "ngl_m": null,
  "top_of_tie_beam_m": null,
  "bottom_of_tie_beam_m": null,
  "top_of_footing_m": null,
  "bottom_of_footing_m": null,
  "top_of_pcc_m": null,
  "bottom_of_pcc_m": null,
  "excavation_depth": null,
  "neck_column_height": null,
  "solid_block_height": null,
  "confidence": "high|medium|low",
  "notes": ""
}"""


async def extract_elevation_data(image_path: str, key_manager: KeyManager = None, extra_images: list | None = None, force_reextract: bool = False) -> dict:
    from workflow.step3_extract import _ask_ai_with_retry, parse_json
    from workflow.structural_extractors import compute_subgrade_depths_from_levels

    with open(image_path, "rb") as f:
        img_bytes = f.read()
    raw = await _ask_ai_with_retry(
        img_bytes,
        ELEVATION_PROMPT,
        key_manager,
        force_reextract=force_reextract,
        extra_images=extra_images,
        tier="quantity",
    )
    parsed = parse_json(raw)
    if not isinstance(parsed, dict):
        parsed = {}
    depths = compute_subgrade_depths_from_levels(parsed)
    for k, v in depths.items():
        if parsed.get(k) is None:
            parsed[k] = v
    return parsed
