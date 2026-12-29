"""
STEP 2 — Classify Pages
Hybrid classifier:
  1. Deterministic title/keyword/content scoring with word boundaries, boilerplate
     stripping, floor-plan vs elevation/section disambiguation, and non-takeoff
     sheet rejection (cover sheets, regulations/notes, typical rebar details,
     structural boundary wall sheets).
  2. Concurrent AI Vision fallback (_ai_classify) for pages with scanned/raster
     images, SHX vector-stroke titles, or ambiguous text — reads Title Blocks &
     sheet numbers (S-01, A-03, etc.) and renders lightweight thumbnails on the
     fly from cached PDFs whenever background JPGs are not ready yet.
"""
import os
import io
import re
import json
import time
import numpy as np
from concurrent.futures import ThreadPoolExecutor

from pdf_engine.smart_classifier import classify_all_pages, PAGE_ITEMS_MAP
from pdf_engine.pdf_loader import page_to_pil
from workflow.workflow_state import mark_step_done

# Candidate types per PDF kind — used by the AI-vision refiner
_STRUCT_TYPES = [
    "foundations", "tie_beam", "column_layout", "upper_columns", "neck_columns",
    "ground_columns", "columns_1f", "columns_2f", "columns_roof",
    "slab_1st", "slab_2nd", "roof_slab", "beam_slab_schedule", "staircase", "unknown",
]
_ARCH_TYPES = [
    "ground_floor_plan", "first_floor_plan", "second_floor_plan",
    "roof_floor_plan", "elevations", "sections", "setting_out", "schedules", "staircase", "unknown",
]

# Repeating consultant title-block disclaimers that poison naive keyword matching
_BOILERPLATE_RE = re.compile(
    r"(?:"
    r"all\s+dimensions\s+are\s+in\s+\w+|"
    r"all\s+windows\s+are\s+double\s+glazed|"
    r"all\s+external\s+walls\s+shown|"
    r"all\s+external\s+roofs|"
    r"all\s+roofing\s+surfaces|"
    r"read\s+in\s+conjunction\s+with|"
    r"structural\s*,?\s*mechanical\s*[&and]+\s*electrical|"
    r"columns\s+are\s+designed\s+for\s+g\+\d|"
    r"f\.?f\.?l\.?\s+finished\s+floor\s+level|"
    r"f\.?s\.?l\.?\s+finished\s+site\s+level|"
    r"s\.?s\.?l\.?\s+structure\s+slab\s+level|"
    r"c\.?l\.?\s+concrete\s+level|"
    r"t\.?l\.?\s+top\s+level|"
    r"r\.?l\.?\s+road\s+level|"
    r"kicker\s+to\s+be\s+cast|"
    r"details\s+for\s+approval\s+before\s+starting"
    r")[^\n]*",
    re.IGNORECASE,
)

# Floor-plan room indicator words (whole words)
_ROOM_WORDS_RE = re.compile(
    r"\b(?:MAJLIS|LIVING|BED\s*ROOM|MASTER\s+BED|KITCHEN|DINING|TOILET|BATH\s*ROOM|"
    r"BATH|DRESSING|MAID|LAUNDRY|PANTRY|STORE|FOYER|HALL|LOBBY|FAMILY\s+HALL|"
    r"POWDER\s+ROOM|GUEST\s+ROOM|PRAYER|BALCONY|TERRACE|W\.?C\.?)\b",
    re.IGNORECASE,
)

# Strict opening mark tokens on architectural floor plans (D1, D2, MD1, W1, W6...)
_PLAN_MARK_RE = re.compile(
    r"(?<![A-Z0-9.])(?:MD|SD|FD|GD|CW|KW|SW|D|W|V)[\-\s]?0*[1-9]\d?(?![A-Z0-9.])",
    re.IGNORECASE,
)

# Level markers that appear on Elevations & Sections (e.g., "01 GROUND FLOOR F.F.L +0.60")
_LEVEL_MARKER_RE = re.compile(
    r"(?:F\.?F\.?L\.?|S\.?S\.?L\.?|T\.?O\.?S\.?|PARAPET\s+LEV\w*|GATE\s+LEVEL|INTERLOCK\s+LEVEL)"
    r"[\s.:=]*[+\-]?\s*\d+\.\d{1,2}",
    re.IGNORECASE,
)


def _is_garbled_text(raw_text: str) -> bool:
    """Detect scanned/empty pages OR AutoCAD custom-font / CID garbled text layers
    (e.g. Train 4 structural PDF & Train 9) so they route to low-RAM Title-Block Vision
    instead of being falsely rejected or left 'unknown'."""
    if not raw_text:
        return True
    s = raw_text.strip()
    if len(s) < 15:
        return True
    # Replacement chars, private-use Unicode glyphs, or control characters indicate broken ToUnicode CMap
    bad_chars = sum(
        1 for ch in s
        if ch == "\ufffd" or (ord(ch) < 32 and ch not in "\n\r\t") or (0xE000 <= ord(ch) <= 0xF8FF)
    )
    if bad_chars / max(1, len(s)) > 0.06:
        return True
    # Check ratio of recognizable ASCII/Arabic words (>= 3 letters)
    words = re.findall(r"[A-Za-z\u0600-\u06FF]{3,}", s)
    if len(words) < 2:
        return True
    non_space = sum(1 for ch in s if not ch.isspace())
    alpha_num = sum(1 for ch in s if ch.isalnum() or ch in " .,-:/()[]+&%×x")
    if non_space > 80 and (alpha_num / non_space) < 0.58:
        return True
    return False


def _clean_text(text: str) -> str:
    if not text:
        return ""
    # Strip AutoCAD formatting prefixes like %%U, \A1;
    cleaned = re.sub(r"%%[A-Za-z]|\\[A-Za-z]\d+;", " ", text)
    cleaned = _BOILERPLATE_RE.sub(" ", cleaned)
    return cleaned


def _has_kw(text: str, pattern: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def _is_non_takeoff_sheet(raw_text: str, clean_text: str, pdf_type: str) -> tuple[bool, str]:
    """
    Detect cover sheets, green-building regulations, general notes/abbreviations,
    typical rebar details, staircase details, and structural boundary-wall sheets
    so they are cleanly marked 'unknown' instead of corrupting QTO quantities.
    """
    # Garbled / scanned text layers must NEVER be rejected as high-confidence unknown;
    # route them to Title-Block Vision instead!
    if _is_garbled_text(raw_text):
        return False, ""

    up = clean_text.upper()

    # Many UAE consultants print a "GENERAL NOTES" sidebar inside EVERY drawing sheet border
    # (e.g. Train 9 — all 27 sheets carry a General Notes sidebar alongside real drawing titles!).
    # Detect whether the sheet carries an actual structural/architectural drawing title or plan content
    # BEFORE rejecting on "GENERAL NOTES" or dense text.
    _has_real_drawing_content = (
        _has_kw(
            up,
            r"\b(?:FOOTING\s+(?:LAYOUT|PLAN|SCHEDULE)|FOUNDATION\s+(?:LAYOUT|PLAN|SCHEDULE)|"
            r"TIE\s+BEAM\s+(?:LAYOUT|PLAN|SCHEDULE)|SCHEDULE\s+(?:OF|FOR)\s+(?:TIE\s+)?BEAMS?|COLUMNS?\s+(?:LAYOUT|SCHEDULE|DETAIL|PLAN)|"
            r"(?:GROUND|1ST|FIRST|2ND|SECOND|ROOF)\s+FLOOR\s+(?:COLUMNS?|LAYOUT\s+SLAB|COVERING\s+SLAB|SLAB|PLAN|LAYOUT)|"
            r"ROOF\s+(?:LAYOUT\s+)?(?:SLAB|PLAN|LAYOUT|FRAMING)|SLAB\s+(?:LAYOUT|PLAN|FRAMING|AS\s+SCHED\w*)|BEAMS?\s+SCHEDULE|"
            r"DOORS?\s*(?:&|AND|/)?\s*WINDOWS?\s+(?:SCHEDULE|DETAILS?)|DOOR\s+SCHEDULE|WINDOW\s+SCHEDULE|"
            r"SCHEDULE\s+OF\s+(?:DOORS?|WINDOWS?|OPENINGS?|JOINERY)|(?:OPENINGS?|JOINERY)\s+SCHEDULE|"
            r"SETTING[\s\-]*OUT(?:\s+(?:PLAN|LAYOUT))?|SETTING\s+LAYOUT|AFFECTION\s+PLAN|DEMARCATION\s+PLAN|"
            r"KERB\s*(?:&|AND|/)\s*INTERLOCK\w*|INTERLOCK(?:ING)?\s+(?:PLAN|LAYOUT|PAVING)|PAVEMENT\s+(?:SECTION|LAYOUT|PLAN)|"
            r"SITE\s+(?:PLAN|LAYOUT)|PLOT\s+(?:PLAN|LAYOUT)|BLOCK\s+PLAN|"
            r"(?:FRONT|REAR|SIDE|LEFT|RIGHT|NORTH|SOUTH|EAST|WEST)\s+ELEVATION|"
            r"STAIR\s*CASE(?:\s+(?:LAYOUT|DET(?:AILS?|IALS?)|SECTION|PLAN|RFT|REINFORCEMENT))?|"
            r"STAIRS?\s+(?:DET(?:AILS?|IALS?)|SECTION|PLAN|LAYOUT))\b",
        )
        or len(_ROOM_WORDS_RE.findall(up)) >= 3
        or len(_PLAN_MARK_RE.findall(up)) >= 5
    )

    # 1. Very dense prose pages (> 7,000 chars) WITHOUT a real drawing title/plan are regulations/notes
    if len(raw_text) > 7000 and not _has_real_drawing_content:
        return True, "dense_notes_or_regulations"

    # 2. Dedicated regulations/drawing-index sheets (reject "GENERAL NOTES" ONLY when no real drawing is on the sheet!)
    if _has_kw(up, r"\b(?:DUBAI\s+GREEN\s+BUILDING|GREEN\s+BUILDING\s+REGULATIONS|LIST\s+OF\s+DRAWINGS|DRAWING\s+INDEX|DRAWING\s+LIST|ABBREVIATIONS\s+AND\s+SYMBOLS)\b"):
        if not _has_real_drawing_content:
            return True, "notes_or_index"
    if _has_kw(up, r"\bGENERAL\s+NOTES\b") and not _has_real_drawing_content:
        return True, "notes_or_index"

    if pdf_type == "architectural":
        _is_site_or_setting_out = _has_kw(
            up,
            r"\b(?:SETTING[\s\-]*OUT(?:\s+(?:PLAN|LAYOUT|DRAWING|DETAILS?|NOTES))?|"
            r"SETTING\s+LAYOUT|AFFECTION\s+PLAN|DEMARCATION\s+PLAN|SURVEY\s+PLAN|"
            r"KERB\s*(?:&|AND|/)\s*INTERLOCK\w*|INTERLOCK(?:ING)?\s*(?:&|AND|/)?\s*KERB\w*|"
            r"INTERLOCK(?:ING)?\s+(?:PLAN|LAYOUT|PAVING|TILES?\s+LAYOUT)|"
            r"EXTERNAL\s+(?:WORKS|PAVING)\s+(?:PLAN|LAYOUT)|PAVEMENT\s+(?:LAYOUT|PLAN|SECTION|DETAILS?)|"
            r"SITE\s+(?:PLAN|LAYOUT)|PLOT\s+(?:PLAN|LAYOUT)|BLOCK\s+PLAN|MASTER\s+PLAN|LOCATION\s+PLAN)\b",
        )
        _room_cnt = len(_ROOM_WORDS_RE.findall(up))
        _mark_cnt = len(_PLAN_MARK_RE.findall(up))

        # MEP / Drainage / Plumbing / Electrical / HVAC / Furniture / Ceiling sheets
        # NEVER misclassify these as setting_out or architectural floor plans!
        if _has_kw(
            up,
            r"\b(?:DRAINAGE\s+(?:LAYOUT|PLAN|SYSTEM|DETAILS?)|SEWERAGE\s+(?:LAYOUT|PLAN)|"
            r"PLUMBING\s+(?:LAYOUT|PLAN|DETAILS?)|WATER\s+SUPPLY\s+(?:LAYOUT|PLAN)|"
            r"SANITARY\s+(?:LAYOUT|PLAN|DETAILS?)|ELECTRICAL\s+(?:LAYOUT|PLAN|DETAILS?)|"
            r"LIGHTING\s+(?:LAYOUT|PLAN)|SMALL\s+POWER\s+(?:LAYOUT|PLAN)|POWER\s+LAYOUT|"
            r"HVAC\s+(?:LAYOUT|PLAN)|A/?C\s+(?:LAYOUT|PLAN|DUCTING)|AIR\s+CONDITIONING\s+(?:LAYOUT|PLAN)|"
            r"MECHANICAL\s+(?:LAYOUT|PLAN)|FIRE\s+FIGHTING\s+(?:LAYOUT|PLAN)|CCTV\s+LAYOUT|"
            r"MEP\s+(?:LAYOUT|PLAN|COORDINATION)|FURNITURE\s+(?:LAYOUT|PLAN)|"
            r"REFLECTED\s+CEILING\s+(?:PLAN|LAYOUT)|CEILING\s+LAYOUT|FALSE\s+CEILING\s+(?:PLAN|LAYOUT))\b",
        ):
            return True, "mep_or_furniture_sheet"

        # Cover / plot data sheet (no rooms, no schedules, no setting-out plan, has approval / FAR / coverage table)
        if not _is_site_or_setting_out and _has_kw(up, r"\b(?:CIVIL\s+DEFENCE\s+APPROVAL|PLOT\s+COVERAGE\s+ALLOWED|FLOOR\s+AREA\s+RATIO\s+ALLOWED)\b") and _room_cnt < 3:
            return True, "cover_or_approval_sheet"

        # Area calculation / BUA summary table sheet (NOT a floor plan — even if it lists room names,
        # Ground/First Floor diagrams, or opening marks! Official printed areas are scanned separately
        # by workflow/area_table_extractor.py without double-counting doors/windows!)
        if (
            not _is_site_or_setting_out
            and (
                _has_kw(
                    up,
                    r"\b(?:AREAS?\s+(?:CALCULATION|STATEMENT|SCHEDULE|TABLE|SUMMARY)|"
                    r"FLOOR\s+AREA\s+(?:CALCULATION|STATEMENT|SCHEDULE|TABLE)|"
                    r"BUILT[\s\-]*UP\s+AREA\s*(?:CALCULATION|SCHEDULE|TABLE|SUMMARY)?|"
                    r"(?:GFA|BUA|FAR)\s+(?:CALCULATION|SCHEDULE|TABLE|SUMMARY)|"
                    r"PROPOSED\s+VILLA\s+GROUND\s+FLOOR)\b",
                )
                or (
                    _mark_cnt < 6
                    and _has_kw(up, r"\bGROUND\s+FLOOR\s+AREA\b")
                    and _has_kw(up, r"\b(?:FIRST|1ST)\s+FLOOR\s+AREA\b")
                    and _has_kw(up, r"\bTOTAL\s+(?:BUILT[\s\-]*UP\s+)?AREA\b")
                )
            )
        ):
            return True, "area_calculation_sheet"

        # Accessory / ancillary structure sheets (Car Shade, Pergola, Guard Room, Pump Room, etc.)
        # Must NOT reject sheets whose PROJECT NAME merely lists "VILLA + GUARD ROOM + CAR PARKING SHADE"
        # alongside door/window schedule details or opening marks!
        _is_door_win_detail = (
            _has_kw(up, r"\b(?:DOOR\s+JAMB|FRAME\s+TYPES?|SADDLE\s+TYPES?|WOODEN\s+DOORS?|ALUMINI?UM\s+OPENING)\b")
            or len(set(re.findall(r"\b(?:W|DW|AD|SD|GD)\s*0*\d+\b", up))) >= 4
        )
        _is_project_title_bundle = _has_kw(up, r"\b(?:VILLA\s*\(?\s*G\.?R?\.?\s*\+|PROPOSED\s+(?:G\+\d|VILLA))\b")
        if (
            not _is_site_or_setting_out
            and not _is_door_win_detail
            and not _is_project_title_bundle
            and _room_cnt < 3
            and _mark_cnt < 5
            and _has_kw(
                up,
                r"\b(?:CAR\s*(?:PARKING\s+)?SHADE|PARKING\s+SHADE|CARPORT|SHADE\s+STRUCTURE|"
                r"PERGOLA\s+(?:PLAN|DETAIL|ROOF|ELEVATION)|GAZEBO|GUARD\s+ROOM|WATCHMAN\s+ROOM|"
                r"PUMP\s+ROOM|GARBAGE\s+ROOM|SERVICE\s+BLOCK\s+(?:PLAN|ROOF))\b",
            )
        ):
            return True, "accessory_structure"

        # 3D Perspectives / Renders / Isometric Views (NEVER elevations or plans!)
        if (
            not _is_site_or_setting_out
            and _room_cnt < 3
            and _mark_cnt < 5
            and _has_kw(
                up,
                r"\b(?:3D\s+(?:PERSPECTIVE|VIEW|VIEWS|RENDER|ELEVATION|EXTERIOR|MODEL)|"
                r"PERSPECTIVE\s+(?:VIEW|VIEWS|RENDER)|EXTERIOR\s+PERSPECTIVE|ISOMETRIC\s+VIEW)\b",
            )
        ):
            return True, "perspective_3d"

        # Architectural Detail Sheets (Waterproofing, Parapet, Toilet, Kitchen, Construction, Typical Details)
        if (
            not _is_site_or_setting_out
            and _room_cnt < 3
            and _mark_cnt < 5
            and not _has_kw(up, r"\b(?:DOORS?\s*(?:&|AND|/)?\s*WINDOWS?\s+(?:SCHEDULE|DETAILS?)|DOOR\s+SCHEDULE|WINDOW\s+SCHEDULE|STAIR\s*CASE)\b")
            and _has_kw(
                up,
                r"\b(?:ARCHITECTURAL\s+DETAILS?|CONSTRUCTION\s+DETAILS?|WATERPROOFING\s+DETAILS?|"
                r"PARAPET\s+DETAILS?|TYPICAL\s+(?:ARCHITECTURAL\s+|BUILDING\s+|FLOOR\s+|ROOF\s+)?DETAILS?|"
                r"TOILET\s+DETAILS?|BATHROOM\s+DETAILS?|KITCHEN\s+DETAILS?|FIXING\s+DETAILS?|"
                r"HANDRAIL\s+DETAILS?|CLADDING\s+DETAILS?|DETAIL\s+SHEET)\b",
            )
        ):
            return True, "architectural_detail_sheet"

        # Dedicated Compound Wall / Boundary Wall layout, plan, elevation, or detail sheets
        # (NOT villa elevations and NOT villa site/setting-out plans!)
        if (
            not _is_site_or_setting_out
            and _room_cnt < 3
            and _has_kw(
                up,
                r"\b(?:(?:FRONT|REAR|LEFT|RIGHT)\s+ELEVATION\s+B\.?W\.?|"
                r"(?:BOUNDARY|COMPOUND)\s+WALL\s+(?:LAYOUT|PLAN|FRONT|REAR|SIDE|LEFT|RIGHT|ELEVATIONS?|SECTIONS?|DETAILS?)|"
                r"FENCE\s+(?:LAYOUT|PLAN|ELEVATIONS?|DETAILS?)|"
                r"(?:MAIN\s+)?GATE\s+(?:ELEVATION|DETAILS?|SECTION)|"
                r"SITE\s+SECTIONS?)\b",
            )
        ):
            return True, "boundary_wall_elevation"

        # Dedicated Sectional Details sheets (pure blow-up detail sheets without full building section or elevations)
        # Full Building Sections / Cross Sections / Longitudinal Sections / Typical Sections / Foundation Details
        # are routed to `sections` in _classify_architectural so real floor heights, parapet height,
        # and foundation founding/neck-column/sub-grade levels are extracted!
        _has_pure_sectional_detail = _has_kw(
            up,
            r"\b(?:SECTIONAL\s+DETAILS?|SECTIONS?\s*(?:&|AND)\s*DETAILS?)\b",
        )
        _has_full_building_section = _has_kw(
            up,
            r"\b(?:CROSS\s+SECTIONS?|LONGITUDINAL\s+SECTIONS?|BUILDING\s+SECTIONS?|"
            r"TYPICAL\s+(?:WALL\s+|BUILDING\s+)?SECTIONS?|FOUNDATION\s+DETAILS?|"
            r"SECTION\s*[\-:]?\s*(?:[A-Z]\s*[\-]\s*[A-Z]|[1-4]\s*[\-]\s*[1-4]))\b",
        )
        _has_exterior_elev_title = _has_kw(
            up,
            r"\b(?:(?:FRONT|REAR|BACK|LEFT|RIGHT|SIDE|NORTH|SOUTH|EAST|WEST)\s*(?:SIDE\s+)?ELEVATIONS?|"
            r"EXTERIOR\s+ELEVATIONS?|ELEVATIONS?\s*(?:&|AND)\s*SECTIONS?|ELEVATION\s+FINISHING|"
            r"VILLA\s+ELEVATIONS?|MAIN\s+ELEVATIONS?|ELEVATION\s+[A-D1-4]|ELEV\.?\s*[\-:]?\s*[A-D1-4])\b",
        )
        _has_stair_title = _has_kw(
            up,
            r"\b(?:STAIR\s*CASE|STAIRS?\s+(?:DET(?:AILS?|IALS?)|SECTION|PLAN|LAYOUT)|STAIR\s+SECTION)\b",
        )
        if (
            _has_pure_sectional_detail
            and not _has_full_building_section
            and not _has_exterior_elev_title
            and not _has_stair_title
            and not _is_site_or_setting_out
            and _mark_cnt < 6
        ):
            return True, "section_or_detail_sheet"

    elif pdf_type == "structural":
        # Cover / title page with explicit cover keywords and NO structural layout keywords.
        # IMPORTANT: Scanned / image-only PDF pages have < 60 chars of embedded text; NEVER
        # mark them as high-confidence 'unknown' here so AI Vision can read their title blocks!
        if (
            60 <= len(raw_text.strip()) < 650
            and _has_kw(up, r"\b(?:COVER\s+SHEET|DRAWING\s+LIST|PROJECT\s+TITLE|MUNICIPALITY\s+APPROVAL|CLIENT\s*:)\b")
            and not _has_kw(up, r"\b(?:FOOTING|FOUNDATION|TIE\s+BEAM|SLAB|COLUMN|BEAM|STAIR)\b")
        ):
            return True, "sparse_cover"
        # Structural boundary-wall / fence / parapet-stiffener / swimming-pool sheets
        # (must NEVER be mixed with main villa foundations, tie-beams, or main story columns!)
        if _has_kw(
            up,
            r"\b(?:BOUNDARY\s+WALL\s+(?:LAYOUT|DETAIL|SECTION|FOOTING|FOUNDATION)|"
            r"TYPICAL\s+IN\s+BOUNDARY\s+WALL|"
            r"COMPOUND\s*WALL\s+(?:STRUCTURAL|LAYOUT|FOOTING|FOUNDATION|DETAIL)|"
            r"SCHEDULE\s+OF\s+BOUNDARY\s+(?:FOOTINGS?|BEAMS?)|"
            r"STIFFENER\s+COLUMN\s+(?:FOR\s+PARAPET|LAYOUT)|"
            r"SHOWING\s+STIFFENER\s+COLUMN)\b",
        ):
            return True, "structural_boundary_wall"
        if _has_kw(
            up,
            r"\bSWIMMING\s+POOL\s+(?:STRUCTURE|STRUCTURAL|LAYOUT|PLAN|DETAILS?|SECTION|FOOTING|RAFT|WALL|SLAB|RFT|REINFORCEMENT)\b",
        ) and not _has_kw(
            up,
            r"\b(?:VILLA\s+FOUNDATION|FOOTING\s+(?:AXIS\s+)?LAYOUT|FOUNDATIONS?\s+(?:LAYOUT|PLAN)|"
            r"COLUMN\s+(?:AXIS\s+)?(?:LAYOUT|SCHEDULE)|TIE\s+BEAM\s+(?:LAYOUT|PLAN)|GROUND\s+BEAM|"
            r"(?:FIRST|1ST|SECOND|2ND|ROOF|PENTHOUSE)\s+(?:FLOOR\s+)?SLAB\s+(?:LAYOUT|FRAMING))\b",
        ):
            return True, "structural_swimming_pool"
        # Standard/typical structural details & rebar notes sheets (NO project-specific layout and NOT a staircase sheet!)
        # Prevents "STANDARD STRUCTURAL-1" / typical footing/column detail sheets from being classified as foundations!
        _is_str_stair = _has_kw(
            up,
            r"\b(?:STAIR\s*CASE|STAIRS?\s+(?:DET(?:AILS?|IALS?)|LAYOUT|SECTION|PLAN|RFT|REINFORCEMENT)|"
            r"STAIR\s+(?:SECTION|DET(?:AILS?|IALS?)|LAYOUT|FLIGHT)|WAIST\s+SLAB)\b",
        )
        _has_project_str_layout = _has_kw(
            up,
            r"\b(?:FOOTING\s+(?:AXIS\s+)?LAYOUT|FOUNDATION\s+(?:LAYOUT|PLAN)|SCHEDULE\s+(?:OF|FOR)\s+FOOTINGS?|"
            r"TIE\s+BEAM\s+(?:LAYOUT|PLAN)|COLUMN\s+(?:AXIS\s+)?LAYOUT|(?:1ST|FIRST|2ND|SECOND|ROOF)\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|"
            r"SLAB\s+DESCRIPTION)\b",
        )
        if not _is_str_stair and (
            _has_kw(up, r"\b(?:TYPICAL\s+ARRANGEMENT\s+OF|TYPICAL\s+RFT\.?\s+DETAIL|TYPICAL\s+DETAIL\s+OF|TYPICAL\s+SLAB\s+DETAIL|SLEEVE\s+THROUGH|COLUMN\s+REACTIONS)\b")
            or (
                not _has_project_str_layout
                and _has_kw(
                    up,
                    r"\b(?:STANDARD\s+STRUCTURAL(?:\s*[\-\d]*|\s+DETAILS?)?|STRUCTURAL\s+STANDARD(?:\s+DETAILS?)?|"
                    r"STANDARD\s+(?:FOOTING|FOUNDATION|COLUMN|BEAM|SLAB|RFT\.?|REINFORCEMENT)\s+DETAILS?|"
                    r"TYPICAL\s+(?:STRUCTURAL|FOOTING|FOUNDATION|COLUMN|BEAM)\s+DETAILS?|"
                    r"GENERAL\s+STRUCTURAL\s+DETAILS?)\b",
                )
            )
        ):
            return True, "typical_rebar_detail"
        # Legend / abbreviation sheet
        if _has_kw(up, r"\bSETTING\s+OUT\s+POINT\b") and _has_kw(up, r"\bSTRUCT'?L\.?\s+LEVEL\b"):
            return True, "structural_legend"

    return False, ""


def _classify_structural(raw_text: str, clean_text: str, title_block_text: str | None = None) -> dict:
    """High-precision deterministic classifier for UAE structural PDF pages.
    Uses normalized Title Block text first (collapsing spaced/vertical AutoCAD titles like
    'R O O F  S L A B' or 'T I E  B E A M') to disambiguate structural levels strictly from
    the sheet title rather than incidental cross-references in body notes."""
    tb_up = _normalize_title_block_text(title_block_text) if title_block_text else ""
    body_up = _normalize_title_block_text(clean_text) if clean_text else ""
    combined_raw = (raw_text or "") + ("\n" + tb_up if tb_up else "")
    combined_clean = (body_up or "") + ("\n" + tb_up if tb_up else "")
    is_skip, reason = _is_non_takeoff_sheet(combined_raw, combined_clean, "structural")
    if is_skip:
        return {"detected_type": "unknown", "confidence": "high", "items": [], "reason": reason}

    # Prefer Title Block text for level & sheet-type disambiguation when it contains an explicit
    # structural drawing title; fall back to full normalized page text when title block is empty/generic.
    def _match_str(pattern: str) -> bool:
        if tb_up and _has_kw(tb_up, pattern):
            return True
        return False

    up = combined_clean
    # Check title block FIRST for strict structural level/type identification (Fix #8b & #8c):
    if tb_up:
        # 1. Title-block Staircase
        if _match_str(r"\b(?:STAIR\s*CASE|STAIRS?\s+(?:DET(?:AILS?|IALS?)|LAYOUT|SECTION|PLAN|RFT|REINFORCEMENT)|STAIR\s+(?:SECTION|DET(?:AILS?|IALS?)|LAYOUT|PLAN|FLIGHT|WAIST))\b") and not _match_str(r"\b(?:SLAB|FOOTING|FOUNDATION|TIE\s+BEAM)\b"):
            return {"detected_type": "staircase", "confidence": "high", "items": PAGE_ITEMS_MAP["staircase"]["extract_items"]}
        # 1b. Title-block Tie Beam (check BEFORE generic column_layout because some consultants
        #     label tie-beam sheets "TIE BEAM COLUMN LAYOUT" alongside "TIE BEAM LAYOUT"!)
        _tb_is_col_range = _match_str(r"\b(?:UP\s*TO\s+TIE\s+BEAM|FOUNDATION\s+TO\s+TIE\s+BEAM|FOOTING\s+TO\s+TIE\s+BEAM|TIE\s+BEAM\s+TO\s+(?:F\.?\s*FLOOR|FIRST|1ST|ROOF))\b")
        if not _tb_is_col_range and _match_str(r"\b(?:TIE\s+BEAMS?\s+(?:LAYOUT|PLAN|SCHEDULE|DETAILS?|FRAMING)|TIE\s+BEAM\s+COLUMN\s+LAYOUT|FOUNDATION\s+TIE\s+BEAMS?|SCHEDULE\s+(?:OF|FOR)\s+TIE\s+BEAMS?|GROUND\s+BEAMS?\s+(?:LAYOUT|PLAN|SCHEDULE)|GRADE\s+BEAMS?\s+(?:LAYOUT|PLAN)|PLINTH\s+BEAMS?\s+(?:LAYOUT|PLAN)|T\.?B\.?\s+(?:LAYOUT|PLAN|SCHEDULE))\b") and not _match_str(r"\b(?:FOOTING\s+(?:AXIS\s+)?LAYOUT|FOUNDATION\s+(?:LAYOUT|PLAN)|SCHEDULE\s+(?:OF|FOR)\s+FOOTINGS?)\b"):
            return {"detected_type": "tie_beam", "confidence": "high", "items": PAGE_ITEMS_MAP["tie_beam"]["extract_items"]}
        # 2. Title-block Column Level Disambiguation (neck / ground / 1f / 2f / roof / schedule)
        _tb_col = _match_str(r"\b(?:COLUMN\s+AXIS\s+LAYOUT|COLUMNS?\s+(?:LAYOUT|LOCATION|PLAN|SCHEDULE|DETAIL(?:S)?)|(?:GROUND|1ST|FIRST|2ND|SECOND|ROOF|NECK|SUBSTRUCTURE)\s+(?:FLOOR\s+)?COLUMNS?|COL\.?\s*SCH\.?|UP\s*TO\s+TIE\s+BEAM|FOUNDATION\s+TO\s+TIE\s+BEAM|FOOTING\s+TO\s+TIE\s+BEAM)\b")
        if _tb_col:
            if _match_str(r"\b(?:UP\s*TO\s+TIE\s+BEAM|FOUNDATION\s+TO\s+TIE\s+BEAM|FOOTING\s+TO\s+TIE\s+BEAM|NECK\s+COL\w*|SUBSTRUCTURE\s+COL\w*)\b"):
                best_c = "neck_columns"
            elif _match_str(r"\b(?:TIE\s+BEAM\s+TO\s+(?:F\.?\s*FLOOR|FIRST|1ST)|GROUND\s+FLOOR\s+COL\w*|G\.?F\.?\s+COL\w*)\b"):
                best_c = "ground_columns"
            elif _match_str(r"\b(?:(?:2ND|SECOND)\s*(?:SLAB|FLOOR)?\s*TO\s+ROOF|(?:2ND|SECOND)\s+FLOOR\s+COL\w*)\b"):
                best_c = "columns_2f"
            elif (
                _match_str(r"\b(?:ROOF\s+(?:FLOOR\s+)?COL\w*|PENTHOUSE\s+COL\w*|UPPER\s+ROOF\s+COL\w*|STAIR\s*(?:ROOM|CASE)\s+COL\w*|ROOF\s+TO\s+(?:UPPER|TOP))\b")
                and not _match_str(r"\b(?:F\.?\s*FLOOR|FIRST|1ST)\s*(?:SLAB|FLOOR)?\s*TO\s+ROOF\b")
            ):
                best_c = "columns_roof"
            elif _match_str(r"\b(?:(?:F\.?\s*FLOOR|FIRST|1ST)\s*(?:SLAB|FLOOR)?\s*TO\s+(?:ROOF|2ND|SECOND)|(?:FIRST|1ST|FISRT)\s+FLOOR\s+COL\w*)\b"):
                best_c = "columns_1f"
            elif _match_str(r"\b(?:COLUMN\s+SCHEDULE|COLUMNS?\s+SCHEDULE|SCHEDULE\s+OF\s+COLUMNS?|COL\.?\s*SCH\.?)\b"):
                best_c = "upper_columns"
            else:
                best_c = "column_layout"
            return {"detected_type": best_c, "confidence": "high", "items": PAGE_ITEMS_MAP.get(best_c, {}).get("extract_items", [])}
        # 3. Title-block Foundations / Footings
        if _match_str(r"\b(?:FOOTING\s+(?:AXIS\s+)?LAYOUT|FOOTINGS?\s+PLAN|FOUNDATION\s+(?:LAYOUT|PLAN|SCHEDULE)|SCHEDULE\s+(?:OF|FOR)\s+FOOTINGS?|FOOTING\s+SCHEDULE|ISOLATED\s+FOOTING)\b"):
            return {"detected_type": "foundations", "confidence": "high", "items": PAGE_ITEMS_MAP["foundations"]["extract_items"]}
        # 4. Title-block Tie Beam
        if _match_str(r"\b(?:TIE\s+BEAMS?\s+(?:LAYOUT|PLAN|SCHEDULE|DETAILS?|FRAMING)|FOUNDATION\s+TIE\s+BEAMS?|GROUND\s+BEAMS?\s+(?:LAYOUT|PLAN|SCHEDULE)|GRADE\s+BEAMS?\s+(?:LAYOUT|PLAN)|PLINTH\s+BEAMS?\s+(?:LAYOUT|PLAN)|T\.?B\.?\s+(?:LAYOUT|PLAN|SCHEDULE))\b"):
            return {"detected_type": "tie_beam", "confidence": "high", "items": PAGE_ITEMS_MAP["tie_beam"]["extract_items"]}
        # 5. Title-block Slab Level Disambiguation (Roof vs 2nd vs 1st strictly from Title Block!)
        if _match_str(r"\b(?:(?:MAIN\s+|TOP\s+|UPPER\s+|PENTHOUSE\s+|STAIR\s*(?:CASE|ROOM)\s+)?ROOF\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|(?:FIRST|1ST)\s+FLOOR\s+(?:CEILING|COVERING|ROOF)\s+SLAB|ROOF\s+SLAB\s+(?:LAYOUT|PLAN|STEEL|FRAMING|RFT|REINFORCEMENT|DETAILS?)|UPPER\s+ROOF\s+(?:SLAB|FRAMING)|TOP\s+ROOF\s+(?:SLAB|FRAMING)|ROOF\s+FRAMING\s+(?:PLAN|LAYOUT))\b"):
            return {"detected_type": "roof_slab", "confidence": "high", "items": PAGE_ITEMS_MAP["roof_slab"]["extract_items"]}
        if _match_str(r"\b(?:(?:2ND|SECOND)\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|(?:2ND|SECOND)\s+FLOOR\s+(?:SLAB\s+)?(?:LAYOUT|PLAN|FRAMING|RFT))\b"):
            return {"detected_type": "slab_2nd", "confidence": "high", "items": PAGE_ITEMS_MAP["slab_2nd"]["extract_items"]}
        if _match_str(r"\b(?:(?:1ST|FIRST|F\.?)\s*FLOOR\s+(?:LAYOUT\s+)?SLAB|(?:1ST|FIRST)\s+(?:LAYOUT\s+)?SLAB|(?:G\.?|GROUND)\s*FLOOR\s+(?:CEILING|COVERING|ROOF)\s+SLAB|(?:G\.?|GROUND)\s*FLOOR\s+(?:LAYOUT\s+)?SLAB|(?:1ST|FIRST)\s+FLOOR\s+(?:SLAB\s+)?(?:FRAMING|RFT|REINFORCEMENT)|SLAB\s*&\s*BEAM\s+PLAN)\b"):
            return {"detected_type": "slab_1st", "confidence": "high", "items": PAGE_ITEMS_MAP["slab_1st"]["extract_items"]}
        if _match_str(r"\b(?:BEAM\s*(?:&|AND|/)?\s*SLAB\s+SCHEDULE|SLAB\s*(?:&|AND|/)?\s*BEAM\s+SCHEDULE|SCHEDULE\s+(?:OF|FOR)\s+(?:BEAMS?|SLABS?)|BEAMS?\s+SCHEDULE)\b"):
            return {"detected_type": "beam_slab_schedule", "confidence": "high", "items": PAGE_ITEMS_MAP["beam_slab_schedule"]["extract_items"]}

    # 0. Dedicated Staircase Structural Layout / Section / Reinforcement Detail Sheet
    if _has_kw(
        up,
        r"\b(?:STAIR\s*CASE(?:\s+(?:LAYOUT|DET(?:AILS?|IALS?)|SECTION|PLAN|REINFORCEMENT|RFT|TREAD|SCHEDULE|FLIGHT))?|"
        r"STAIRS?\s+(?:DET(?:AILS?|IALS?)|LAYOUT|SECTION|PLAN|REINFORCEMENT|RFT)|"
        r"STAIR\s+(?:SECTION|DET(?:AILS?|IALS?)|LAYOUT|PLAN|FLIGHT|WAIST))\b",
    ) and not _has_kw(
        up,
        r"\b(?:(?:FIRST|1ST|2ND|SECOND|F\.?)\s*FLOOR\s+(?:LAYOUT\s+)?SLAB|ROOF\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|"
        r"FOOTING\s+(?:AXIS\s+)?LAYOUT|FOUNDATION\s+(?:LAYOUT|PLAN)|TIE\s+BEAM\s+(?:LAYOUT|PLAN))\b",
    ):
        return {
            "detected_type": "staircase",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["staircase"]["extract_items"],
        }

    # 1. Explicit Tie-Beam Layout (must check BEFORE generic "column layout" because
    #    some consultants title the tie-beam plan "TIE BEAM COLUMN LAYOUT" alongside
    #    "TIE BEAM LAYOUT", whereas actual column layouts say "UPTO TIE BEAM" or "TIE BEAM TO ...").
    is_col_level_range = _has_kw(
        up,
        r"\b(?:UP\s*TO\s+TIE\s+BEAM|FOUNDATION\s+TO\s+TIE\s+BEAM|TIE\s+BEAM\s+TO\s+(?:F\.?\s*FLOOR|FIRST|1ST|ROOF))\b",
    )
    if not is_col_level_range and _has_kw(
        up,
        r"\b(?:TIE\s+BEAMS?\s+(?:LAYOUT|PLAN|SCHEDULE|DETAILS?|FRAMING)|"
        r"TIE\s+BEAM\s+COLUMN\s+LAYOUT|"
        r"FOUNDATION\s+TIE\s+BEAMS?|SCHEDULE\s+(?:OF|FOR)\s+TIE\s+BEAMS?|"
        r"GROUND\s+BEAMS?\s+(?:LAYOUT|PLAN|SCHEDULE)|GRADE\s+BEAMS?\s+(?:LAYOUT|PLAN)|"
        r"PLINTH\s+BEAMS?\s+(?:LAYOUT|PLAN)|T\.?B\.?\s+(?:LAYOUT|PLAN|SCHEDULE)|G\.?B\.?\s+(?:LAYOUT|PLAN))\b",
    ) and not _has_kw(up, r"\b(?:FOOTING\s+AXIS\s+LAYOUT|FOOTING\s+LAYOUT|FOUNDATION\s+(?:LAYOUT|PLAN)|SCHEDULE\s+(?:OF|FOR)\s+FOOTINGS?)\b"):
        return {
            "detected_type": "tie_beam",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["tie_beam"]["extract_items"],
        }

    # 2. Column layouts & schedules (check before roof_slab / foundations because
    #    titles literally say "UPTO TIE BEAM COLUMN LAYOUT" or "F.FLOOR TO ROOF SLAB COLUMN LAYOUT"!)
    is_col_title = _has_kw(
        up,
        r"\b(?:COLUMN\s+AXIS\s+LAYOUT|COLUMNS?\s+LAYOUT|AXIS\s+AND\s+COLUMN\s+LAYOUT|"
        r"COLUMN\s+LOCATION|COLUMNS?\s+PLAN|(?:GROUND|1ST|FIRST|2ND|SECOND|ROOF)\s+FLOOR\s+COLUMNS?|"
        r"FISRT\s+FLOOR\s+COLUMNS?|NECK\s+COLUMNS?)\b",
    )
    is_col_sched = _has_kw(
        up,
        r"\b(?:COLUMN\s+SCHEDULE|COLUMNS?\s+SCHEDULE|SCHEDULE\s+OF\s+COLUMNS?|"
        r"TYPICAL\s+COLUMN\s+SCHEDULE|COL\.?\s*SCH\.?|COLUMNS?\s+DETAIL(?:S)?)\b",
    )

    if is_col_title or is_col_sched:
        # Map structural level ranges accurately for UAE G / G+1 / G+2 villas:
        # - UPTO TIE BEAM / FOUNDATION TO TIE BEAM -> neck_columns (below tie beam)
        # - TIE BEAM TO F.FLOOR / TIE BEAM TO 1ST / GROUND FLOOR COL -> ground_columns (GF -> 1st)
        # - F.FLOOR TO ROOF / 1ST SLAB TO ROOF / 1ST TO 2ND / 1ST FLOOR COL -> columns_1f (1st -> 2nd/Roof)
        # - 2ND FLOOR COL / 2ND TO ROOF -> columns_2f (2nd -> Roof)
        # - ROOF FLOOR COL / PENTHOUSE COL / UPPER ROOF COL -> columns_roof (columns ON roof slab)
        # - TIE BEAM TO ROOF (single combined sheet for both GF & 1F) -> column_layout
        if _has_kw(up, r"\b(?:UP\s*TO\s+TIE\s+BEAM|FOUNDATION\s+TO\s+TIE\s+BEAM|NECK\s+COL\w*)\b"):
            best = "neck_columns"
        elif _has_kw(up, r"\b(?:TIE\s+BEAM\s+TO\s+(?:F\.?\s*FLOOR|FIRST|1ST)|GROUND\s+FLOOR\s+COL\w*|G\.?F\.?\s+COL\w*)\b"):
            best = "ground_columns"
        elif _has_kw(up, r"\b(?:(?:2ND|SECOND)\s*(?:SLAB|FLOOR)?\s*TO\s+ROOF|(?:2ND|SECOND)\s+FLOOR\s+COL\w*)\b"):
            best = "columns_2f"
        elif (
            _has_kw(up, r"\b(?:ROOF\s+(?:FLOOR\s+)?COL\w*|PENTHOUSE\s+COL\w*|UPPER\s+ROOF\s+COL\w*|STAIR\s*(?:ROOM|CASE)\s+COL\w*|ROOF\s+TO\s+(?:UPPER|TOP))\b")
            and not _has_kw(up, r"\b(?:F\.?\s*FLOOR|FIRST|1ST)\s*(?:SLAB|FLOOR)?\s*TO\s+ROOF\b")
        ):
            best = "columns_roof"
        elif _has_kw(up, r"\b(?:(?:F\.?\s*FLOOR|FIRST|1ST)\s*(?:SLAB|FLOOR)?\s*TO\s+(?:ROOF|2ND|SECOND)|(?:FIRST|1ST|FISRT)\s+FLOOR\s+COL\w*)\b"):
            best = "columns_1f"
        elif is_col_sched:
            best = "upper_columns"
        else:
            best = "column_layout"
        return {
            "detected_type": best,
            "confidence": "high",
            "items": PAGE_ITEMS_MAP.get(best, {}).get("extract_items", []),
        }

    # 3. Foundations / Footings layout & schedule (beats tie_beam if both words appear in notes)
    if _has_kw(
        up,
        r"\b(?:FOOTING\s+AXIS\s+LAYOUT|FOOTING\s+LAYOUT|FOOTINGS?\s+PLAN|"
        r"FOUNDATION\s+(?:LAYOUT|PLAN)|SCHEDULE\s+(?:OF|FOR)\s+FOOTINGS?|"
        r"FOOTING\s+SCHEDULE|FOUNDATION\s+SCHEDULE|ISOLATED\s+FOOTING)\b",
    ):
        return {
            "detected_type": "foundations",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["foundations"]["extract_items"],
        }

    # 4. Slabs (Roof / 2nd / 1st)
    if _has_kw(
        up,
        r"\b(?:(?:MAIN\s+|TOP\s+|UPPER\s+|PENTHOUSE\s+|STAIR\s*(?:CASE|ROOM)\s+)?ROOF\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|"
        r"(?:FIRST|1ST)\s+FLOOR\s+(?:CEILING|COVERING|ROOF)\s+SLAB|"
        r"ROOF\s+SLAB\s+(?:LAYOUT|PLAN|STEEL|FRAMING|RFT|REINFORCEMENT|DETAILS?)|"
        r"UPPER\s+ROOF\s+(?:SLAB|FRAMING)|TOP\s+ROOF\s+(?:SLAB|FRAMING)|"
        r"SCHEDULE\s+OF\s+ROO?F\s+BEAMS?|ROOF\s+FRAMING\s+(?:PLAN|LAYOUT))\b",
    ):
        return {
            "detected_type": "roof_slab",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["roof_slab"]["extract_items"],
        }

    if _has_kw(
        up,
        r"\b(?:(?:2ND|SECOND)\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|(?:2ND|SECOND)\s+FLOOR\s+(?:SLAB\s+)?(?:LAYOUT|PLAN|FRAMING|RFT)|"
        r"SCHEDULE\s+OF\s+(?:2ND|SECOND)\s+(?:FLOOR\s+)?SLAB)\b",
    ):
        return {
            "detected_type": "slab_2nd",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["slab_2nd"]["extract_items"],
        }

    if _has_kw(
        up,
        r"\b(?:(?:1ST|FIRST|F\.?)\s*FLOOR\s+(?:LAYOUT\s+)?SLAB|(?:1ST|FIRST)\s+(?:LAYOUT\s+)?SLAB|"
        r"(?:G\.?|GROUND)\s*FLOOR\s+(?:CEILING|COVERING|ROOF)\s+SLAB|"
        r"(?:G\.?|GROUND)\s*FLOOR\s+(?:LAYOUT\s+)?SLAB\s*(?:LAYOUT|PLAN)?|"
        r"(?:1ST|FIRST)\s+FLOOR\s+(?:SLAB\s+)?(?:FRAMING|RFT|REINFORCEMENT)|SCHEDULE\s+OF\s+(?:FIRST|1ST)\s+(?:FLOOR\s+)?SLAB|"
        r"SLAB\s*&\s*BEAM\s+PLAN)\b",
    ):
        return {
            "detected_type": "slab_1st",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["slab_1st"]["extract_items"],
        }

    # 4b. Dedicated Beam & Slab Schedule Sheet (standalone schedule without a floor slab layout)
    if _has_kw(
        up,
        r"\b(?:BEAM\s*(?:&|AND|/)?\s*SLAB\s+SCHEDULE|SLAB\s*(?:&|AND|/)?\s*BEAM\s+SCHEDULE|"
        r"SCHEDULE\s+(?:OF|FOR)\s+(?:BEAMS?|SLABS?|SLABS?\s*(?:&|AND)\s*BEAMS?|BEAMS?\s*(?:&|AND)\s*SLABS?)|"
        r"BEAMS?\s+SCHEDULE|SLABS?\s+SCHEDULE)\b",
    ):
        return {
            "detected_type": "beam_slab_schedule",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["beam_slab_schedule"]["extract_items"],
        }

    # 5. Soft keyword fallback (low/medium confidence -> triggers AI Vision confirmation!)
    scores = {}
    for ptype, config in PAGE_ITEMS_MAP.items():
        if config.get("pdf_type") != "structural":
            continue
        score = 0
        for kw in config.get("drawing_keywords", []):
            if len(kw) <= 3:
                if re.search(rf"\b{re.escape(kw)}\b", up):
                    score += 1
            elif kw.upper() in up:
                score += 1
        scores[ptype] = score
    best = max(scores, key=scores.get) if scores else "unknown"
    best_score = scores.get(best, 0)
    if best_score > 0:
        return {
            "detected_type": best,
            "confidence": "medium" if best_score >= 2 else "low",
            "items": PAGE_ITEMS_MAP[best]["extract_items"],
        }
    return {"detected_type": "unknown", "confidence": "low", "items": []}


def _normalize_title_block_text(text: str) -> str:
    """Normalize CAD title-block text: collapse AutoCAD spaced/vertical single-letter titles
    like 'S E C T I O N   A - A' or 'S\\nE\\nC\\nT\\nI\\nO\\nN' back into 'SECTION A-A'."""
    if not text:
        return ""
    cleaned = _clean_text(text).upper()
    # Collapse runs of >= 3 single uppercase letters separated by single spaces or newlines
    # (e.g. "T I E" -> "TIE", "R O O F" -> "ROOF", "S E C T I O N" -> "SECTION")
    def _join_spaced(m: re.Match) -> str:
        return re.sub(r"[\s]+", "", m.group(0))
    cleaned = re.sub(r"(?<![A-Z])(?:[A-Z][ \t\r\n]){2,}[A-Z](?![A-Z])", _join_spaced, cleaned)
    # Also normalize spaced hyphenated cut letters like "A - A" or "A  A" after SECTION/SEC.
    cleaned = re.sub(r"\b(SECTIONS?|SEC\.?)\s+([A-Z])\s*[-–—]\s*([A-Z])\b", r"\1 \2-\3", cleaned)
    return cleaned


def extract_title_block_texts(pdf_path: str) -> list[str]:
    """Extract ONLY text sitting inside CAD Title Block regions (bottom 26% strip OR right 24% border)
    for every page of `pdf_path` (<1MB RAM, zero rendering). Used to distinguish true Drawing Titles
    (e.g. 'SECTION A-A' in the title block) from in-drawing section-cut callout bubbles on floor/site plans."""
    if not pdf_path or not os.path.exists(pdf_path):
        return []
    out: list[str] = []
    try:
        import fitz
        from pdf_engine.pdf_loader import release_memory
        with fitz.open(pdf_path) as doc:
            for page in doc:
                r = page.rect
                pw, ph = float(r.width or 0), float(r.height or 0)
                if pw <= 0 or ph <= 0:
                    out.append("")
                    continue
                tb_chunks: list[str] = []
                for blk in (page.get_text("blocks") or []):
                    x0, y0, x1, y1, btxt = float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3]), str(blk[4] or "")
                    if not btxt.strip():
                        continue
                    # Bottom title bar (bottom 28%) OR right-hand vertical title border (right 26%)
                    if y1 >= (r.y0 + ph * 0.72) or x0 >= (r.x0 + pw * 0.74):
                        tb_chunks.append(btxt.strip())
                out.append("\n".join(tb_chunks))
        release_memory()
    except Exception:
        return []
    return out


def _classify_architectural(raw_text: str, clean_text: str, title_block_text: str | None = None) -> dict:
    """High-precision deterministic classifier for UAE architectural PDF pages."""
    is_skip, reason = _is_non_takeoff_sheet(raw_text, clean_text, "architectural")
    if is_skip:
        return {"detected_type": "unknown", "confidence": "high", "items": [], "reason": reason}

    up = _normalize_title_block_text(clean_text) if clean_text else ""
    tb_up = _normalize_title_block_text(title_block_text) if title_block_text is not None else None
    room_hits = len(_ROOM_WORDS_RE.findall(up))
    mark_hits = len(_PLAN_MARK_RE.findall(up))
    level_markers = _LEVEL_MARKER_RE.findall(up)

    # Explicit Title-Block Elevation / Detail / Non-takeoff Guard (Fix #8a: prevents body notes
    # mentioning "SITE" or "SETTING OUT" from hijacking Elevations or Detail sheets into setting_out!)
    _TB_ELEV_PAT = (
        r"\b(?:ELEVATION\s+FINISHING|(?:FRONT|REAR|BACK|LEFT|RIGHT|SIDE|NORTH|SOUTH|EAST|WEST)\s*"
        r"(?:(?:&|AND|/)\s*(?:FRONT|REAR|BACK|LEFT|RIGHT|SIDE|NORTH|SOUTH|EAST|WEST)\s*)?(?:SIDE\s+)?ELEVATIONS?|"
        r"VILLA\s+ELEVATIONS?|EXTERIOR\s+ELEVATIONS?|MAIN\s+ELEVATIONS?|ELEVATIONS?\s*&\s*SECTIONS?|"
        r"ELEVATION\s*[\-:]?\s*(?:E\s*[1-4]|[A-D1-4]))\b"
    )
    _TB_DETAIL_OR_BW_PAT = (
        r"\b(?:ARCHITECTURAL\s+DETAILS?|CONSTRUCTION\s+DETAILS?|WATERPROOFING\s+DETAILS?|"
        r"PARAPET\s+DETAILS?|TOILET\s+DETAILS?|KITCHEN\s+DETAILS?|TYPICAL\s+DETAILS?|DETAIL\s+SHEET|"
        r"(?:BOUNDARY|COMPOUND)\s+WALL\s+(?:LAYOUT|PLAN|ELEVATIONS?|SECTIONS?|DETAILS?)|"
        r"DRAINAGE\s+(?:LAYOUT|PLAN)|PLUMBING\s+(?:LAYOUT|PLAN)|ELECTRICAL\s+(?:LAYOUT|PLAN)|"
        r"HVAC\s+(?:LAYOUT|PLAN)|LIGHTING\s+(?:LAYOUT|PLAN)|FURNITURE\s+(?:LAYOUT|PLAN)|"
        r"AREA\s+CALCULATION|BUILT[\s\-]*UP\s+AREA)\b"
    )
    _tb_explicit_elev = bool(tb_up and _has_kw(tb_up, _TB_ELEV_PAT))
    _tb_explicit_detail = bool(tb_up and _has_kw(tb_up, _TB_DETAIL_OR_BW_PAT))

    # 1. Door & Window Schedules (explicit schedule title OR repeated DOOR-01 / WINDOW-01 blocks without room layout)
    has_sched_title = _has_kw(
        up,
        r"\b(?:DOORS?\s*(?:&|AND|/)?\s*WINDOWS?\s+(?:SCHEDULE|DETAILS?|ELEVATIONS?|TYPES?)|"
        r"DOOR\s+SCHEDULE|WINDOW\s+SCHEDULE|"
        r"SCHEDULE\s+OF\s+(?:DOORS?|WINDOWS?|OPENINGS?|JOINERY|ALUMINI?UM)|"
        r"(?:OPENINGS?|JOINERY|GLAZING)\s+(?:SCHEDULE|DETAILS?)|"
        r"PANELS?\s*(?:&|AND)\s*DOORS?\s*(?:&|AND)\s*WINDOWS?|"
        r"DOORS?\s+DETAILS?|WINDOWS?\s+DETAILS?)\b",
    ) or (
        room_hits < 3
        and _has_kw(up, r"\bDOORS?\s*(?:&|AND|/)\s*WINDOWS?\b")
    )
    has_glazing_spec = (
        room_hits < 3
        and _has_kw(up, r"\b(?:POWDER\s+COATED|UPVC\s+SECTIONS|ALUMINI?UM\s+SECTIONS)\b")
        and _has_kw(up, r"\b(?:WINDOW|DOOR)\b")
    )
    has_sched_items = (
        (len(re.findall(r"\b(?:MAIN\s+DOOR|DOOR|WINDOW|PANEL)\s*[\-:]\s*0*\d+\b", up)) >= 3 and room_hits < 3)
        or (
            room_hits == 0
            and not _has_kw(up, _TB_ELEV_PAT)
            and not _has_kw(up, r"\bSECTION\s+[A-Z]\s*-\s*[A-Z]\b")
            and (
                len(set(re.findall(r"\b(?:W|DW|AD|SD|GD)\s*0*\d+\b", up))) >= 4
                or (
                    _has_kw(up, r"\bDOOR\s+JAMB\b|\bFRAME\s+TYPES?\b|\bSADDLE\s+TYPES?\b")
                    and len(set(re.findall(r"\bD\s*0*\d+\b", up))) >= 2
                )
            )
        )
    )
    if has_sched_title or has_sched_items or has_glazing_spec:
        return {
            "detected_type": "schedules",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["schedules"]["extract_items"],
        }

    # 2. Explicit Setting Out / Site Plan / Affection Plan / Interlocking Site Plan TITLE (Fix #8a):
    #    When Title Block text is present, require setting-out keywords to appear in the Title Block
    #    (so body notes on Elevations / Detail / Boundary-Wall sheets NEVER trigger setting_out!).
    _SITE_TITLE_PAT = (
        r"\b(?:SETTING[\s\-]*OUT(?:\s+(?:PLAN|LAYOUT|DRAWING|DETAILS?|NOTES))?|"
        r"SETTING\s+LAYOUT|AFFECTION\s+PLAN|DEMARCATION\s+PLAN|SURVEY\s+PLAN|"
        r"KERB\s*(?:&|AND|/)\s*INTERLOCK\w*|INTERLOCK(?:ING)?\s*(?:&|AND|/)?\s*KERB\w*|"
        r"INTERLOCK(?:ING)?\s+(?:PLAN|LAYOUT|PAVING|TILES?\s+LAYOUT)|"
        r"EXTERNAL\s+(?:WORKS|PAVING)\s+(?:PLAN|LAYOUT)|PAVEMENT\s+(?:LAYOUT|PLAN|SECTION|DETAILS?)|"
        r"SITE\s+(?:PLAN|LAYOUT)|PLOT\s+(?:PLAN|LAYOUT)|BLOCK\s+PLAN|MASTER\s+PLAN|LOCATION\s+PLAN)\b"
    )
    _tb_has_any_arch_title = bool(
        tb_up and (
            _tb_explicit_elev
            or _tb_explicit_detail
            or _has_kw(tb_up, _SITE_TITLE_PAT)
            or _has_kw(tb_up, r"\b(?:GROUND|1ST|FIRST|2ND|SECOND|ROOF)\s+(?:FLOOR\s+)?PLAN\b")
            or _has_kw(tb_up, r"\b(?:SECTIONS?|SEC\.?)\s*[\-:]?\s*(?:[A-Z]\s*[\-]\s*[A-Z]|[1-4]\s*[\-]\s*[1-4])|\b(?:CROSS|LONGITUDINAL|BUILDING)\s+SECTIONS?\b")
            or _has_kw(tb_up, r"\b(?:DOORS?|WINDOWS?|OPENINGS?)\s+SCHEDULE\b")
        )
    )
    # Explicit "SETTING OUT PLAN" / "SITE PLAN" in body text beats generic title-block approval stamps
    # (e.g. "DRAINAGE APPROVAL" / "BOUNDARY WALL" in a consultant border on a Setting Out sheet!)
    _body_explicit_setting_out = _has_kw(
        up,
        r"\b(?:SETTING[\s\-]*OUT\s+(?:PLAN|LAYOUT)|SETTING\s+LAYOUT|SITE\s+(?:PLAN|LAYOUT))\b",
    ) and not _tb_explicit_elev and not _has_kw(tb_up or "", r"\b(?:GROUND|1ST|FIRST|2ND|SECOND|ROOF)\s+(?:FLOOR\s+)?PLAN\b|\bAREA\s+CALCULATION\b|\bBUILT[\s\-]*UP\s+AREA\b")
    if _body_explicit_setting_out:
        has_site_title = True
    elif _tb_has_any_arch_title:
        has_site_title = _has_kw(tb_up, _SITE_TITLE_PAT) and not _tb_explicit_elev and not _tb_explicit_detail
    else:
        has_site_title = _has_kw(up, _SITE_TITLE_PAT) and not _has_kw(up, _TB_ELEV_PAT) and not _has_kw(up, _TB_DETAIL_OR_BW_PAT)
    if has_site_title:
        return {
            "detected_type": "setting_out",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["setting_out"]["extract_items"],
        }

    # If the Title Block explicitly says DETAIL / BOUNDARY WALL / MEP / AREA CALCULATION (and NOT
    # a floor plan, section, or elevation), cleanly classify as `unknown` instead of falling into setting_out!
    if _tb_explicit_detail and not _tb_explicit_elev and not _has_kw(tb_up or "", r"\b(?:GROUND|1ST|FIRST|2ND|SECOND|ROOF)\s+(?:FLOOR\s+)?PLAN\b"):
        return {"detected_type": "unknown", "confidence": "high", "items": [], "reason": "title_block_detail_or_mep"}

    # 2b. Dedicated Staircase Details / Sections Sheet (checked BEFORE floor plans so
    #     "STAIRCASE DETAILS (GROUND FLOOR / FIRST FLOOR)" never gets misclassified as ground_floor_plan,
    #     but NEVER hijack an exterior elevation sheet that merely has a staircase window callout!)
    _is_elev_sheet_hint = _tb_explicit_elev or (
        _has_kw(up, _TB_ELEV_PAT) and len(level_markers) >= 2 and not _has_kw(tb_up or "", r"\bSTAIR\s*CASE\b")
    )
    if room_hits < 3 and not _is_elev_sheet_hint and _has_kw(
        up,
        r"\b(?:STAIRS?\s+(?:DET(?:AILS?|IALS?)|SECTION|PLAN|LAYOUT)|"
        r"STAIR\s*CASE(?:\s+(?:DET(?:AILS?|IALS?)|SECTION|PLAN|LAYOUT|ELEVATION))?|"
        r"STAIR\s+(?:SECTION|DET(?:AILS?|IALS?)|PLAN|LAYOUT))\b",
    ):
        return {
            "detected_type": "staircase",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["staircase"]["extract_items"],
        }

    # 2c. Explicit Floor Plan Titles (MUST run BEFORE generic section-cut matching so a floor/roof
    #     plan containing an in-drawing "SECTION A-A" cut arrow NEVER gets hijacked into `sections`!)
    #     Exception: if the TITLE BLOCK ITSELF explicitly says SECTION (and NOT a floor plan),
    #     route directly to `sections` below!
    _SEC_TITLE_PAT = (
        r"\b(?:CROSS\s+SECTIONS?|LONGITUDINAL\s+SECTIONS?|BUILDING\s+SECTIONS?|"
        r"TYPICAL\s+(?:WALL\s+|BUILDING\s+)?SECTIONS?|WALL\s+SECTIONS?|"
        r"FOUNDATION\s+(?:DETAILS?|SECTIONS?)|SUBSTRUCTURE\s+SECTIONS?|"
        r"SECTIONS?\s*[\-:]?\s*(?:[A-Z]\s*[\-]?\s*[A-Z]|[1-4]\s*[\-]\s*[1-4])|"
        r"SEC\.?\s*[\-:]?\s*(?:[A-Z]\s*[\-]\s*[A-Z]|[1-4]\s*[\-]\s*[1-4]))\b"
    )
    _FLOOR_TITLE_PAT = (
        r"\b(?:GROUND\s+FLOOR\s+(?:ARCHITECTURAL\s+)?(?:PLAN|LAYOUT)|G\.?F\.?\s*(?:FLOOR\s+)?PLAN|PROPOSED\s+GROUND\s+FLOOR|"
        r"(?:1ST|FIRST)\s+FLOOR\s+(?:ARCHITECTURAL\s+)?(?:PLAN|LAYOUT)|1F\s+PLAN|F\.?F\.?\s+PLAN|"
        r"(?:2ND|SECOND)\s+FLOOR\s+(?:ARCHITECTURAL\s+)?(?:PLAN|LAYOUT)|2F\s+PLAN|"
        r"(?:MAIN\s+|TOP\s+|UPPER\s+)?ROOF\s+(?:FLOOR\s+)?(?:PLAN|LAYOUT)|PENTHOUSE\s+(?:FLOOR\s+)?PLAN|TERRACE\s+(?:FLOOR\s+)?PLAN)\b"
    )
    has_elev_finishing = _has_kw(
        up,
        r"\b(?:ELEVATION\s+FINISHING|FRONT\s*&\s*(?:BACK|REAR)\s+ELEVATIONS?|"
        r"LEFT\s*&\s*RIGHT\s+ELEVATIONS?|NORTH\s*&\s*SOUTH\s+ELEVATIONS?|EAST\s*&\s*WEST\s+ELEVATIONS?|"
        r"ELEVATIONS?\s*&\s*SECTIONS?|VILLA\s+ELEVATIONS?|EXTERIOR\s+ELEVATIONS?|"
        r"MAIN\s+ELEVATIONS?|SIDE\s+ELEVATIONS?)\b",
    )
    has_elev_words = _has_kw(
        up,
        r"\b(?:FRONT|REAR|BACK|LEFT|RIGHT|SIDE|NORTH|SOUTH|EAST|WEST)\s*(?:SIDE\s+)?ELEV(?:ATION|\.)s?\b|"
        r"\bELEVATION\s*[\-:]?\s*[A-D1-4]\b",
    )
    _distinct_dir_elevs = set(
        re.findall(
            r"\b(FRONT|REAR|BACK|LEFT|RIGHT|NORTH|SOUTH|EAST|WEST)\s*(?:SIDE\s+)?ELEV(?:ATION|\.)s?\b",
            up,
        )
    )

    # When title-block text is available (all real PDFs), check `SECTION` strictly inside the
    # Title Block first: an explicit SECTION drawing title (including spaced/rotated AutoCAD
    # titles like "S E C T I O N A-A", "ARCHITECTURAL SECTION", or standalone "SECTION" on a
    # DRAWING TITLE line) beats incidental elevation notes in the drawing body, while in-drawing
    # "SECTION A-A" cut bubbles on floor/site plans are ignored!
    _TB_EXTRA_SEC_PAT = (
        r"(?:DRAWING\s+TITLE|SHEET\s+TITLE|TITLE)\s*[:\-]?\s*(?:ARCHITECTURAL\s+|VILLA\s+|MAIN\s+)?SECTIONS?\b|"
        r"\b(?:ARCHITECTURAL|VILLA|MAIN|DETAILED)\s+SECTIONS?\b|"
        r"(?:^|\n)\s*SECTIONS?\s*(?:[A-Z0-9\-\s&/]{0,12})?(?:$|\n)"
    )
    if tb_up is not None and tb_up.strip():
        _tb_has_sec = _has_kw(tb_up, _SEC_TITLE_PAT) or _has_kw(tb_up, _TB_EXTRA_SEC_PAT)
        _tb_has_floor = _has_kw(tb_up, _FLOOR_TITLE_PAT)
        _tb_has_site = _has_kw(tb_up, r"\b(?:SETTING[\s\-]*OUT|SITE\s+(?:PLAN|LAYOUT)|PLOT\s+(?:PLAN|LAYOUT)|AFFECTION\s+PLAN)\b")
        _tb_has_elev = _has_kw(
            tb_up,
            r"\b(?:ELEVATION\s+FINISHING|(?:FRONT|REAR|BACK|LEFT|RIGHT|NORTH|SOUTH|EAST|WEST)\s*(?:&\s*(?:FRONT|REAR|BACK|LEFT|RIGHT|NORTH|SOUTH|EAST|WEST)\s*)?ELEVATIONS?|"
            r"VILLA\s+ELEVATIONS?|EXTERIOR\s+ELEVATIONS?|MAIN\s+ELEVATIONS?|SIDE\s+ELEVATIONS?|ELEVATIONS?\s*&\s*SECTIONS?)\b",
        )
        if _tb_has_sec and not _tb_has_floor and not _tb_has_site and not _tb_has_elev and mark_hits < 6:
            return {
                "detected_type": "sections",
                "confidence": "high",
                "items": PAGE_ITEMS_MAP["sections"]["extract_items"],
            }
        # Explicit Title-Block Elevations (Fix #8a & #8b: normalized spaced/vertical ELEVATIONS title block
        # beats incidental site/setting-out body notes and never falls into unknown!)
        if _tb_explicit_elev and not _tb_has_floor and not _tb_has_sec and mark_hits < 6:
            return {
                "detected_type": "elevations",
                "confidence": "high",
                "items": PAGE_ITEMS_MAP["elevations"]["extract_items"],
            }

    # 3. Explicit Floor Plan Titles (check both normalized body & normalized Title Block so spaced
    #    AutoCAD titles like "R O O F  P L A N" never fall into `unknown`!)
    up_all = up + ("\n" + tb_up if tb_up else "")
    if _has_kw(up_all, r"\b(?:GROUND\s+FLOOR\s+(?:ARCHITECTURAL\s+)?(?:PLAN|LAYOUT)|G\.?F\.?\s*(?:FLOOR\s+)?PLAN|PROPOSED\s+GROUND\s+FLOOR)\b") and not _has_kw(up_all, r"\bSTAIR\s+PLAN\b"):
        return {
            "detected_type": "ground_floor_plan",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["ground_floor_plan"]["extract_items"],
        }
    if _has_kw(up_all, r"\b(?:(?:1ST|FIRST)\s+FLOOR\s+(?:ARCHITECTURAL\s+)?(?:PLAN|LAYOUT)|1F\s+PLAN|F\.?F\.?\s+PLAN)\b") and not _has_kw(up_all, r"\bSTAIR\s+PLAN\b"):
        return {
            "detected_type": "first_floor_plan",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["first_floor_plan"]["extract_items"],
        }
    if _has_kw(up_all, r"\b(?:(?:2ND|SECOND)\s+FLOOR\s+(?:ARCHITECTURAL\s+)?(?:PLAN|LAYOUT)|2F\s+PLAN)\b"):
        return {
            "detected_type": "second_floor_plan",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["second_floor_plan"]["extract_items"],
        }
    if _has_kw(up_all, r"\b(?:(?:MAIN\s+|TOP\s+|UPPER\s+)?ROOF\s+(?:FLOOR\s+)?(?:PLAN|LAYOUT)|PENTHOUSE\s+(?:FLOOR\s+)?PLAN|TERRACE\s+(?:FLOOR\s+)?PLAN)\b"):
        return {
            "detected_type": "roof_floor_plan",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["roof_floor_plan"]["extract_items"],
        }

    # 3b. Soft Setting Out / Site Plan check BEFORE fallback section-cut matching so a site plan
    #     carrying a "SECTION A-A" cut arrow across the plot/yard is NEVER misclassified as `sections`!
    has_site_content = (
        _has_kw(up, r"\b(?:INTERLOCK(?:ING)?\s+PAV\w*|CAR\s+PARK(?:ING)?|CAR\s+ENTRANCE|PLOT\s+LIMIT|PLOT\s+BOUNDARY|SETBACK)\b")
        and room_hits < 3
    )

    # 3c. Fallback Section Sheet Match (when title_block_text wasn't supplied, e.g. raw-text mode,
    #     OR when title block used SHX strokes while section title appears in body text without
    #     any floor-plan or site-plan markers).
    _sec_source = tb_up if (tb_up is not None and tb_up.strip()) else up
    has_section_title = _has_kw(_sec_source, _SEC_TITLE_PAT)
    if (
        has_section_title
        and not has_elev_finishing
        and len(_distinct_dir_elevs) < 2
        and not has_site_content
        and mark_hits < 6
    ):
        return {
            "detected_type": "sections",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["sections"]["extract_items"],
        }

    # 4. Exterior Villa Elevations (sections already routed above!)
    distinct_levels = {re.search(r"\d+\.\d{1,2}", m).group(0) for m in level_markers if re.search(r"\d+\.\d{1,2}", m)}
    if (has_elev_finishing or has_elev_words) and mark_hits < 6 and room_hits < 4:
        return {
            "detected_type": "elevations",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["elevations"]["extract_items"],
        }
    if len(distinct_levels) >= 3 or (len(distinct_levels) >= 2 and room_hits < 4):
        return {
            "detected_type": "elevations",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["elevations"]["extract_items"],
        }

    # 4c. Soft Setting Out content fallback (ONLY after ruling out explicit elevations, sections,
    #     detail/boundary-wall title blocks, and floor plans — Fix #8a!)
    if has_site_content and not _tb_explicit_elev and not _tb_explicit_detail and not (tb_up and tb_up.strip() and not _has_kw(tb_up, r"\b(?:SITE|PLOT|SETTING|INTERLOCK|EXTERNAL|PAVING|LAYOUT|BLOCK|MASTER|AFFECTION)\b")):
        return {
            "detected_type": "setting_out",
            "confidence": "high",
            "items": PAGE_ITEMS_MAP["setting_out"]["extract_items"],
        }

    # 5. Floor plan with SHX stroke-font title (like Kayan Villa 10 P07/P08/P09!):
    #    Title text isn't selectable PDF text, ONLY room names + opening marks + elevation callouts are.
    #    Mark confidence='low' so the Vision refiner reads the actual SHX title block cleanly!
    if mark_hits >= 5 or room_hits >= 3:
        # Best deterministic guess in case Vision is unavailable (e.g., offline tests):
        if _has_kw(up, r"\b(?:MD[\-\s]?0*1|MAJLIS|KITCHEN|DINING|CAR\s+PARK|ENTRANCE)\b"):
            guess = "ground_floor_plan"
        elif _has_kw(up, r"\bDN\b") and not _has_kw(up, r"\bUP\b"):
            guess = "first_floor_plan"
        else:
            guess = "first_floor_plan"
        return {
            "detected_type": guess,
            "confidence": "low",
            "items": PAGE_ITEMS_MAP[guess]["extract_items"],
            "needs_vision": True,
        }

    # Roof plan with SHX title: single high F.F.L level repeated (e.g., F.F.L 9.56 × 5) + elevation callouts
    if len(distinct_levels) == 1 and len(level_markers) >= 3:
        try:
            lvl_val = float(next(iter(distinct_levels)))
            if lvl_val >= 6.0:
                return {
                    "detected_type": "roof_floor_plan",
                    "confidence": "low",
                    "items": PAGE_ITEMS_MAP["roof_floor_plan"]["extract_items"],
                    "needs_vision": True,
                }
        except ValueError:
            pass

    if has_elev_words and mark_hits < 4 and room_hits < 2:
        return {
            "detected_type": "elevations",
            "confidence": "low",
            "items": PAGE_ITEMS_MAP["elevations"]["extract_items"],
            "needs_vision": True,
        }

    return {"detected_type": "unknown", "confidence": "low", "items": [], "needs_vision": True}


def _classify_single(text: str, pdf_type: str, title_block_text: str | None = None) -> dict:
    """
    Deterministic first-pass page classifier (fast, word-boundary safe, domain-isolated).
    Returns {detected_type, confidence ('high'|'medium'|'low'), items, ...}.
    Pages with confidence != 'high' (including garbled/empty text layers) are refined
    visually by low-RAM Title-Block Vision in Step 2.
    """
    _norm_tb = _normalize_title_block_text(title_block_text) if title_block_text else ""
    if _is_garbled_text(text or "") and _is_garbled_text(_norm_tb):
        return {
            "detected_type": "unknown",
            "confidence": "low",
            "items": [],
            "needs_vision": True,
            "reason": "garbled_or_scanned_text",
        }
    clean = _clean_text(text)
    if pdf_type == "structural":
        return _classify_structural(text or "", clean, title_block_text=title_block_text)
    if pdf_type == "architectural":
        return _classify_architectural(text or "", clean, title_block_text=title_block_text)
    return {"detected_type": "unknown", "confidence": "low", "items": []}


def _detect_mime(img: bytes) -> str:
    return "image/jpeg" if img and img[:2] == b"\xff\xd8" else "image/png"


def _ai_classify(
    img_input,
    pdf_type: str,
    text_hint: str = "",
    title_crop_bytes: bytes | list[bytes] | None = None,
    prefer_strong: bool = False,
):
    """Classify ONE page by vision when keyword matching is unsure (e.g. SHX stroke titles,
    garbled CAD fonts, or scanned PDFs).

    3-stage hybrid model routing (saves Free-Tier Strong RPD quota for QTO extraction):
      - prefer_strong=False (default for clear/semi-text pages): uses high-RPD Lite models
        (`gemini-3.5-flash-lite` / `gemini-3.1-flash-lite`) with crisp title-block crop(s).
      - prefer_strong=True (garbled/scanned pages or retry when Lite returns unknown): uses
        `STRONG_MODELS` (`gemini-3-flash-preview` / `gemini-2.5-flash`).

    Returns (detected_type, has_beam_schedule) when title_crop_bytes is supplied, else detected_type / None."""
    from utils.key_manager import get_key_manager, is_zero_quota_error, is_daily_quota_error
    mgr = get_key_manager()
    if mgr.key_count() == 0:
        return None
    choices = _STRUCT_TYPES if pdf_type == "structural" else _ARCH_TYPES
    try:
        from google import genai
        from google.genai import types

        if isinstance(img_input, bytes):
            img = img_input
        elif isinstance(img_input, str) and os.path.exists(img_input):
            with open(img_input, "rb") as f:
                img = f.read()
        elif isinstance(img_input, np.ndarray):
            pil_img = page_to_pil(img_input)
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            img = buf.getvalue()
        else:
            return None

        mime_type = _detect_mime(img)
        if pdf_type == "architectural":
            guidance = (
                "Carefully read the DRAWING TITLE BLOCK (usually bottom-right or right border: Drawing Title & Sheet Number like A-01, A-03, A-07, etc.) AND inspect the visual drawing. Pick ONE type from:\n"
                "- ground_floor_plan: Ground Floor architectural plan of the MAIN VILLA ONLY (shows rooms: entrance, majlis, living, kitchen, bath — NEVER use for Service Block, Guard Room, Driver Room, Area Calculation tables/diagrams, Affection Plans, Kerb & Interlocking site plans, Setting Out plans, Staircase details, or Door/Window schedules)\n"
                "- first_floor_plan: First Floor architectural plan of the MAIN VILLA ONLY (upper bedrooms — NEVER Service Block / Guard Room)\n"
                "- second_floor_plan: Second Floor architectural plan OR Dubai 'Exception Roof Floor Plan' / Penthouse floor plan that contains habitable enclosed rooms (Maid Room, Laundry, Bath, Bedroom, Store)\n"
                "- roof_floor_plan: Main Villa open Roof / Top Roof plan (ONLY when mostly open roof without full habitable rooms; NEVER use for Car Shade / Parking Shade / Pergola / Guard Room / Service Block)\n"
                "- elevations: Exterior Villa Elevations ONLY (Front, Rear, Left, Right, North/South/East/West, Elevation E1/E2/E3/E4 exterior facades — NEVER pick setting_out or sections for elevations!)\n"
                "- sections: Vertical Building Cross-Sections, Longitudinal Sections, Typical Wall Sections, or Foundation Sections (titled SECTION A-A / B-B / 1-1 / TYPICAL SECTION / FOUNDATION DETAIL — shows cut interior rooms, slabs, stairs, tie beams, footings, and vertical datum levels; NEVER classify these as elevations or ground_floor_plan!)\n"
                "- setting_out: Site Plan / Setting Out Plan / Setting Layout / Affection Plan / Kerb & Interlocking Site Plan / External Paving & Pavement Layout / Plot Layout / Block Plan (shows full plot boundary, setbacks, dimensions to boundary, road/gate, interlock — NEVER pick setting_out for Elevations, General Notes, or Door/Window Opening Details!)\n"
                "- schedules: Door and/or Window Schedule, Aluminum Opening Details, Wooden Door Details, Joinery Schedule, or Opening Details sheet (even if a table column lists Ground Floor / First Floor)\n"
                "- staircase: Dedicated Staircase Details, Stair Section, or Staircase Plan/Layout sheet\n"
                "- unknown: Cover sheet, general notes, regulations, legend, Area Calculation / BUA summary table, standalone Compound Wall / Boundary Wall layout/elevation/details, Service Block / Guard Room / Driver Room / Majlis Annex sheets, MEP / Drainage / Plumbing / Electrical / Lighting / HVAC / Furniture / Reflected Ceiling sheets, Car Shade / Pergola / Accessory structures, 3D perspectives, or blank/non-takeoff sheet."
            )
            json_fmt = '{"type": "<chosen_type>"}'
        else:
            guidance = (
                "Carefully read the DRAWING TITLE BLOCK (usually bottom-right or right border: Drawing Title & Sheet Number like S-01, S-02, S-06, etc.) AND inspect the visual drawing. Pick ONE type from:\n"
                "- foundations: Project-specific MAIN VILLA Footing / Foundation Layout Plan or Footing Schedule (NEVER Service Block / Guard Room / Driver Room foundations, NEVER standard/typical structural details, and NEVER boundary wall)\n"
                "- tie_beam: MAIN VILLA Tie Beam / Ground Beam / Plinth Beam Layout Plan or Tie Beam Schedule (NEVER Service Block / Guard Room tie beams)\n"
                "- column_layout: MAIN VILLA General Column Axis Layout Plan\n"
                "- upper_columns: Combined Column Schedule / Column Reinforcement Details table\n"
                "- neck_columns: Foundation-to-Tie-Beam / Up-to-Tie-Beam Neck Column Layout\n"
                "- ground_columns: Tie-Beam-to-First-Floor / Ground Floor Column Layout\n"
                "- columns_1f: First-Floor-to-Roof (or 1st-to-2nd) / First Floor Column Layout\n"
                "- columns_2f: Second-Floor-to-Roof / Second Floor Column Layout\n"
                "- columns_roof: Roof-Level / Penthouse Column Layout (columns standing ON the roof slab)\n"
                "- slab_1st: MAIN VILLA First Floor Slab & Beam Framing Layout (or Ground Floor Covering Slab) — ALWAYS pick slab_1st (NOT beam_slab_schedule) if the sheet has a 1st Floor Slab plan AND a beam table!\n"
                "- slab_2nd: MAIN VILLA Second Floor Slab & Beam Framing Layout — ALWAYS pick slab_2nd if the sheet has a 2nd Floor Slab plan AND a beam table!\n"
                "- roof_slab: MAIN VILLA Main Roof Slab & Beam Framing Layout — ALWAYS pick roof_slab if the sheet has a Main Roof Slab plan AND a beam table! (NEVER use for secondary 'Roof Floor Cover Slab' / Upper Roof Cover Slab / Penthouse Cover Slab / Stairhead Cover Slab / Entrance Canopy Slab / Service Block / Guard Room roof slabs!)\n"
                "- beam_slab_schedule: ONLY for a standalone Beam/Slab Schedule table sheet with NO floor slab plan\n"
                "- staircase: Staircase Structural Layout, Stair Section, Flight/Landing & Waist Slab Reinforcement Details\n"
                "- unknown: Cover sheet, general notes, legend, STANDARD STRUCTURAL / typical footing-column-beam-slab rebar details (NOT project layouts!), secondary Roof Floor Cover Slab / Upper Roof Cover Slab / Stairhead Cover Slab, Service Block / Guard Room / Driver Room / Car Shade / Entrance Canopy Slab / Boundary Wall / Swimming Pool structural sheets, or non-takeoff sheet.\n"
                "ALSO set has_beam_schedule=true ONLY if this sheet is a slab layout (slab_1st, slab_2nd, roof_slab) AND visibly contains a Beam Schedule table (listing beam marks B1/RB1/FB1 with width, depth, top/bottom bars, stirrups)."
            )
            json_fmt = '{"type": "<chosen_type>", "has_beam_schedule": false}'

        prompt = (
            f"You are classifying a UAE residential villa {pdf_type} drawing sheet.\n"
            f"{guidance}\n"
            f"Allowed values: {choices}\n"
            f"Reply ONLY with valid JSON: {json_fmt}"
        )
        if text_hint and not _is_garbled_text(text_hint):
            prompt += f"\nText excerpt on page: {text_hint[:400]}"

        parts = [types.Part.from_bytes(data=img, mime_type=mime_type)]
        crop_list = (
            [c for c in title_crop_bytes if c]
            if isinstance(title_crop_bytes, (list, tuple))
            else ([title_crop_bytes] if title_crop_bytes else [])
        )
        for c_bytes in crop_list:
            parts.append(types.Part.from_bytes(data=c_bytes, mime_type=_detect_mime(c_bytes)))
        if crop_list:
            prompt += "\n(The additional zoomed image(s) are high-resolution crops of the bottom/bottom-right Title Block — read the Drawing Title & Sheet Number from them first.)"
        parts.append(prompt)

        target_tier = "strong" if prefer_strong else "classify_lite"
        t_deadline = time.monotonic() + 45.0
        zero_quota_skips = 0
        attempts_used = 0
        while attempts_used < 8 and zero_quota_skips < 24:
            if time.monotonic() > t_deadline:
                return None
            try:
                api_key, current_model = mgr.get_key_and_model(tier=target_tier)
                if (not api_key or api_key == "NO_API_KEY_FOUND") and target_tier != "classify":
                    api_key, current_model = mgr.get_key_and_model(tier="classify")
            except TypeError:
                api_key, current_model = mgr.get_key_and_model()
            if not api_key or api_key == "NO_API_KEY_FOUND":
                return None

            try:
                client = genai.Client(api_key=api_key, http_options={"timeout": 22.0})
                resp = client.models.generate_content(
                    model=current_model,
                    contents=parts,
                )
                if hasattr(mgr, "mark_success"):
                    mgr.mark_success(current_model, key=api_key)
                raw = re.sub(r"```json|```", "", resp.text or "").strip()
                m_json = re.search(r"\{.*\}", raw, re.DOTALL)
                parsed = json.loads(m_json.group(0) if m_json else raw)
                result = str(parsed.get("type", "")).strip()
                has_bs = bool(parsed.get("has_beam_schedule", False))
                if result == "unknown" or result in PAGE_ITEMS_MAP:
                    return (result, has_bs) if title_crop_bytes is not None else result
                return None
            except Exception as e:
                err = str(e)
                low = err.lower()
                key_hint = f"...{api_key[-4:]}" if api_key and len(api_key) >= 4 else "????"
                print(f"[Gemini classify err] model={current_model} key={key_hint} err={err[:300]}")
                from utils.key_manager import is_invalid_api_key_error
                if is_invalid_api_key_error(err):
                    if hasattr(mgr, "mark_key_invalid"):
                        mgr.mark_key_invalid(api_key)
                    zero_quota_skips += 1
                    continue
                # NEVER disable/cool down keys on 400 payload/schema errors
                if "400" in low or "invalid_argument" in low:
                    attempts_used += 1
                    time.sleep(0.3)
                    continue
                if "404" in low or "not found" in low or "no longer available" in low:
                    if hasattr(mgr, "mark_model_unavailable"):
                        mgr.mark_model_unavailable(current_model, key=api_key)
                    zero_quota_skips += 1
                    continue
                if is_zero_quota_error(err):
                    if hasattr(mgr, "mark_zero_quota"):
                        mgr.mark_zero_quota(api_key, current_model)
                    else:
                        mgr.mark_rate_limited(api_key, current_model)
                    zero_quota_skips += 1
                    continue
                if is_daily_quota_error(err):
                    try:
                        mgr.mark_rate_limited(api_key, current_model, err_text=err)
                    except TypeError:
                        mgr.mark_rate_limited(api_key, current_model)
                    zero_quota_skips += 1
                    continue
                if "503" in low or "unavailable" in low or "overloaded" in low:
                    mgr.mark_rate_limited(api_key, current_model)
                    if hasattr(mgr, "mark_model_overloaded"):
                        mgr.mark_model_overloaded(current_model, cooldown_seconds=180)
                    zero_quota_skips += 1
                    continue
                attempts_used += 1
                if any(code in low for code in ("429", "resource_exhausted", "quota")):
                    try:
                        mgr.mark_rate_limited(api_key, current_model, err_text=err)
                    except TypeError:
                        mgr.mark_rate_limited(api_key, current_model)
                    time.sleep(min(2.5, 0.5 * attempts_used))
                    continue
                time.sleep(0.5)

        return None
    except Exception:
        return None


def _resolve_cached_pdf(project_cache: str, prefix: str, pidx: int, state_data: dict | None = None) -> tuple[str | None, int]:
    if not project_cache:
        return None, pidx
    boundaries = (state_data or {}).get(f"{prefix}_boundaries") or []
    for b in boundaries:
        start = int(b.get("start", 0))
        end = int(b.get("end", -1))
        if start <= pidx <= end:
            cand = os.path.join(project_cache, b.get("pdf_path", ""))
            if os.path.exists(cand):
                return cand, pidx - start
    fallback = os.path.join(project_cache, f"{prefix}_0.pdf")
    if os.path.exists(fallback):
        return fallback, pidx
    return None, pidx


def _render_classify_thumbnail(project_cache: str, prefix: str, pidx: int, state_data: dict | None = None) -> bytes | None:
    """Render a lightweight JPEG thumbnail directly from the cached PDF on disk (<3MB RAM)."""
    pdf_path, local_idx = _resolve_cached_pdf(project_cache, prefix, pidx, state_data)
    if not pdf_path:
        return None
    try:
        import fitz
        from pdf_engine.pdf_loader import PDF_RENDER_LOCK, release_memory
        with PDF_RENDER_LOCK:
            with fitz.open(pdf_path) as doc:
                if local_idx < 0 or local_idx >= len(doc):
                    return None
                page = doc[local_idx]
                is_render = os.environ.get("RENDER") in ("true", "1")
                max_dim = max(page.rect.width, page.rect.height)
                cap_px = 900.0 if is_render else 1200.0
                max_sc = 1.2 if is_render else 1.6
                scale = min(cap_px / max_dim, max_sc) if max_dim > 0 else 1.0
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
                data = pix.tobytes("jpeg", jpg_quality=72 if is_render else 82)
                del pix
        release_memory()
        return data
    except Exception:
        return None


def _render_title_block_crop(project_cache: str, prefix: str, pidx: int, state_data: dict | None = None) -> list[bytes] | None:
    """Render crisp low-RAM crops of the Title Block zone:
      1. Bottom-right corner zoom (where Drawing Title + Sheet Number sit on ~90% of UAE CAD sheets),
      2. Bottom 24% strip (catches full-width bottom title blocks).
    Bounded to <2MB peak RAM under PDF_RENDER_LOCK with immediate buffer release."""
    pdf_path, local_idx = _resolve_cached_pdf(project_cache, prefix, pidx, state_data)
    if not pdf_path:
        return None
    try:
        import fitz
        from pdf_engine.pdf_loader import PDF_RENDER_LOCK, release_memory
        crops: list[bytes] = []
        with PDF_RENDER_LOCK:
            with fitz.open(pdf_path) as doc:
                if local_idx < 0 or local_idx >= len(doc):
                    return None
                page = doc[local_idx]
                r = page.rect
                if r.width <= 0 or r.height <= 0:
                    return None
                is_render = os.environ.get("RENDER") in ("true", "1")
                tb_px = 1000.0 if is_render else 1400.0
                tb_sc = 2.0 if is_render else 2.6
                # Crop 1: Bottom-right title-block corner (sharp zoom for small A0/A1 title boxes)
                br_clip = fitz.Rect(r.x0 + r.width * 0.62, r.y0 + r.height * 0.66, r.x1, r.y1)
                # Crop 2: Full bottom 22% strip (catches bottom-center or full-bottom title bars)
                bot_clip = fitz.Rect(r.x0, r.y0 + r.height * 0.78, r.x1, r.y1)
                for clip in (br_clip, bot_clip):
                    max_s = max(1.0, clip.width, clip.height)
                    scale = min(tb_px / max_s, tb_sc)
                    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, colorspace=fitz.csRGB, alpha=False)
                    data = pix.tobytes("jpeg", jpg_quality=80 if is_render else 88)
                    del pix
                    if data:
                        crops.append(data)
        release_memory()
        return crops or None
    except Exception:
        return None


def classify_pages_hybrid(pages: list[dict], project_cache: str = "", state_data: dict | None = None, progress_cb=None) -> list[dict]:
    """
    Refine any low/medium-confidence pages in `pages` using AI Vision with low-RAM
    title-block crops (handles scanned/image-only PDFs, garbled CAD fonts, and SHX titles).
    """
    from utils.key_manager import get_key_manager
    mgr = get_key_manager()
    if mgr.key_count() == 0:
        return pages

    to_refine = []
    for idx, p in enumerate(pages):
        if p.get("confidence") == "high":
            continue
        prefix = "str" if p.get("pdf") == "structural" else "arch"
        pidx = p.get("page_index", 0)
        img_path = None
        if project_cache:
            for ext in ("jpg", "jpeg", "png"):
                cand = os.path.join(project_cache, f"{prefix}_page_{pidx}.{ext}")
                if os.path.exists(cand):
                    img_path = cand
                    break
        if img_path or project_cache:
            to_refine.append((idx, img_path, prefix, pidx, p.get("pdf", "architectural"), p.get("text_preview", "")))

    def _promote_consecutive_slabs(pg_list):
        """When >= 2 structural pages classify as `slab_1st` and 0 as `roof_slab`
        (e.g. 'GROUND FLOOR SLAB' + 'FIRST FLOOR SLAB' naming), promote later slab sheet(s) to `roof_slab`."""
        _str_s1 = [
            i for i, p in enumerate(pg_list)
            if p.get("pdf") == "structural" and p.get("detected_type") == "slab_1st"
        ]
        _has_str_roof = any(
            p.get("pdf") == "structural" and p.get("detected_type") == "roof_slab"
            for p in pg_list
        )
        if len(_str_s1) >= 2 and not _has_str_roof:
            for _pi in _str_s1[1:3]:
                pg_list[_pi]["detected_type"] = "roof_slab"
                pg_list[_pi]["auto_detected_type"] = "roof_slab"
                pg_list[_pi]["items"] = PAGE_ITEMS_MAP.get("roof_slab", {}).get("extract_items", [])
        return pg_list

    if not to_refine:
        return _promote_consecutive_slabs(pages)

    def _classify_item(item):
        idx, img_path, prefix, pidx, ptype, hint = item
        img_input = img_path
        if not img_input:
            for ext in ("jpg", "jpeg", "png"):
                cand = os.path.join(project_cache, f"{prefix}_page_{pidx}.{ext}")
                if os.path.exists(cand):
                    img_input = cand
                    break
        if not img_input:
            img_input = _render_classify_thumbnail(project_cache, prefix, pidx, state_data)
        if not img_input:
            return None
        # Render crisp low-RAM title-block crops from cached PDF when available
        tb_crop = _render_title_block_crop(project_cache, prefix, pidx, state_data) if project_cache else None
        # 3-stage hybrid strategy:
        # - Garbled/scanned pages go directly to Strong Vision so broken fonts never misclassify.
        # - Semi-readable / SHX-title pages use high-RPD Lite Vision first (saving Strong 20-RPD
        #   quota for QTO extraction!), escalating ONCE to Strong Vision only if Lite fails or returns 'unknown'.
        is_garbled_or_scanned = _is_garbled_text(hint or "")
        try:
            res = _ai_classify(img_input, ptype, hint, title_crop_bytes=tb_crop, prefer_strong=is_garbled_or_scanned)
            res_type = res[0] if isinstance(res, tuple) else res
            if not is_garbled_or_scanned and (res is None or res_type == "unknown"):
                strong_res = _ai_classify(img_input, ptype, hint, title_crop_bytes=tb_crop, prefer_strong=True)
                if strong_res is not None:
                    res = strong_res
        except TypeError:
            # Backward compatibility if _ai_classify is monkeypatched in tests with 3-4 args
            try:
                res = _ai_classify(img_input, ptype, hint, title_crop_bytes=tb_crop)
            except TypeError:
                res = _ai_classify(img_input, ptype, hint)
        del img_input, tb_crop
        return res

    is_render = os.environ.get("RENDER") in ("true", "1")
    import concurrent.futures as _cf
    # PDF_RENDER_LOCK serializes thumbnail/title-block rendering while I/O workers
    # safely overlap Gemini HTTP waits (3 on Render 512MB, 4 on Railway 1024MB).
    kc = max(1, mgr.key_count())
    workers = min(3 if is_render else 4, kc)
    done_cnt = 0
    total_refine = len(to_refine)
    from pdf_engine.pdf_loader import release_memory
    job_timeout_s = max(180.0, min(300.0, total_refine * 12.0))
    ex = ThreadPoolExecutor(max_workers=workers)
    futs = {ex.submit(_classify_item, item): item[0] for item in to_refine}
    try:
        for fut in _cf.as_completed(futs, timeout=job_timeout_s):
            idx = futs[fut]
            try:
                ai_out = fut.result(timeout=1.0)
                if isinstance(ai_out, tuple):
                    ai_type, has_bs = ai_out
                else:
                    ai_type, has_bs = ai_out, False
                if ai_type is not None:
                    pages[idx]["detected_type"] = ai_type
                    pages[idx]["auto_detected_type"] = ai_type
                    pages[idx]["confidence"] = "high" if ai_type != "unknown" else "medium"
                    pages[idx]["items"] = PAGE_ITEMS_MAP.get(ai_type, {}).get("extract_items", []) if ai_type != "unknown" else []
                    pages[idx]["method"] = "ai_vision"
                    if has_bs:
                        pages[idx]["has_beam_schedule"] = True
            except Exception:
                pass
            done_cnt += 1
            if progress_cb:
                try:
                    pct = 15 + int(80 * (done_cnt / max(1, total_refine)))
                    progress_cb(pct, f"Classifying drawing {done_cnt}/{total_refine} via AI Vision...")
                except Exception:
                    pass
    except _cf.TimeoutError:
        for f in futs:
            f.cancel()
        if progress_cb:
            try:
                progress_cb(95, f"Classification finished ({done_cnt}/{total_refine} pages analyzed).")
            except Exception:
                pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    _promote_consecutive_slabs(pages)
    release_memory()
    return pages
