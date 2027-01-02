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
- "roof_ffl_m": Main Roof FFL / SSL datum level (m, e.g. 8.20), else null
- "top_of_parapet_m": Top of Parapet Wall datum level (m, e.g. 9.40), else null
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
  "false_ceiling_height_m": null,
  "total_villa_height_m": null,
  "parapet_height_m": null,
  "parapet_thickness_m": null,
  "roof_ffl_m": null,
  "top_of_parapet_m": null,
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


# Dedicated high-focus prompt for Building Section sheets (paired with bottom-45% high-DPI foundation band crops)
SECTION_SUBGRADE_PROMPT = """This is a VERTICAL BUILDING SECTION / FOUNDATION SECTION drawing of a UAE villa.
Zoomed high-resolution crop image(s) of the bottom 45% (foundation / neck column / tie beam / PCC blinding zone) are attached after the full sheet.
Your PRIMARY task is to read EVERY printed datum level, sub-grade vertical dimension, floor height, and parapet height from the section and zoomed sub-grade crops. DO NOT guess — return null only if genuinely absent from the sheet.

Look carefully at the bottom sub-grade zone (footing pad, PCC blinding, neck column, tie beam, solid blockwork below tie beam, NGL/Road/Gate level, Ground Floor FFL) AND vertical dimension chains:
- "ngl_level": Natural Ground Level / Road Level / Gate Level / GL (signed metres, e.g. 0.00 or -0.30), else null
- "ffl_level": Ground Floor Finished Floor Level (e.g. +0.60 -> 0.60), else null
- "top_of_tie_beam_m": Top of Tie Beam / Ground Beam level (m), else null
- "bottom_of_tie_beam_level": Bottom (soffit) of Tie Beam level (m), else null
- "top_of_footing_level": Top of RC Footing level (m, e.g. -1.20), else null
- "bottom_of_footing_level": Bottom of RC Footing level (m, e.g. -1.70), else null
- "bottom_of_pcc_m": Bottom of PCC / Blinding / Founding Level (m, e.g. -1.80), else null
- "pcc_thickness": PCC blinding thickness under footing (m, e.g. 0.10), else null
- "excavation_depth": Printed founding / excavation depth below NGL to bottom of PCC (m), else null
- "neck_column_height": Printed vertical height of neck column (top of footing to underside of tie beam, m), else null
- "solid_block_subgrade_height": Printed height of solid blockwork below tie beam (m), else null
- "gf_height_m": Ground floor-to-floor height (m), else null
- "f1_height_m": First floor-to-floor height (m), else null
- "f2_height_m": Second floor-to-floor height if G+2 (m), else null
- "false_ceiling_height_m": Printed clear height from FFL to suspended gypsum FALSE CEILING (m, e.g. 3.00 or 2.80) ONLY if explicitly dimensioned/labelled on this section drawing, else null
- "total_villa_height_m": Total building height from ground to roof/parapet (m), else null
- "parapet_height_m": Printed roof parapet height (m), else null
- "parapet_thickness_m": Printed roof parapet thickness (m), else null
- "roof_ffl_m": Main Roof FFL / SSL datum level (m), else null
- "top_of_parapet_m": Top of Roof Parapet Wall datum level (m), else null

Return ONLY this JSON (no markdown, no explanations):
{
  "ngl_level": null,
  "ffl_level": null,
  "top_of_tie_beam_m": null,
  "bottom_of_tie_beam_level": null,
  "top_of_footing_level": null,
  "bottom_of_footing_level": null,
  "bottom_of_pcc_m": null,
  "pcc_thickness": null,
  "excavation_depth": null,
  "neck_column_height": null,
  "solid_block_subgrade_height": null,
  "gf_height_m": null,
  "f1_height_m": null,
  "f2_height_m": null,
  "false_ceiling_height_m": null,
  "total_villa_height_m": null,
  "parapet_height_m": null,
  "parapet_thickness_m": null,
  "roof_ffl_m": null,
  "top_of_parapet_m": null,
  "confidence": "high|medium|low",
  "notes": ""
}"""


async def extract_elevation_data(
    image_path: str,
    key_manager: KeyManager = None,
    extra_images: list | None = None,
    force_reextract: bool = False,
    drawing_type: str = "elevations",
) -> dict:
    from workflow.step3_extract import _ask_ai_with_retry, parse_json
    from workflow.structural_extractors import compute_subgrade_depths_from_levels

    with open(image_path, "rb") as f:
        img_bytes = f.read()
    prompt = SECTION_SUBGRADE_PROMPT if str(drawing_type).lower() == "sections" else ELEVATION_PROMPT
    raw = await _ask_ai_with_retry(
        img_bytes,
        prompt,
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
        if k.startswith("_"):
            continue
        # Only fill when no printed value was extracted — NEVER overwrite a printed 1.00 m value!
        if parsed.get(k) is None or (isinstance(parsed.get(k), (int, float)) and float(parsed.get(k)) <= 0 and k in ("excavation_depth", "neck_column_height", "solid_block_height")):
            parsed[k] = v
    # Derive parapet_height_m deterministically from printed (top_of_parapet_m - roof_ffl_m) if absent
    if not parsed.get("parapet_height_m"):
        try:
            _tp = parsed.get("top_of_parapet_m")
            _rf = parsed.get("roof_ffl_m")
            if _tp is not None and _rf is not None:
                _diff = round(float(_tp) - float(_rf), 2)
                if 0.4 <= _diff <= 2.5:
                    parsed["parapet_height_m"] = _diff
        except (TypeError, ValueError):
            pass
    if depths.get("_subgrade_derivation_log"):
        parsed["_subgrade_derivation_log"] = depths["_subgrade_derivation_log"]
    return parsed
