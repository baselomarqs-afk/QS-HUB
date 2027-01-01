import json
import logging
from utils.key_manager import KeyManager

logger = logging.getLogger(__name__)

# Prompt strictly focused on tracing internal wall lengths with exhaustive H+V grid sweep
WALL_PROMPT = """This is a high-resolution cropped floor plan of a UAE villa. Your ONLY task is to perform an EXHAUSTIVE grid-by-grid takeoff of EVERY INTERNAL partition wall segment on this floor using the printed room/grid dimensions, and classify each segment's REAL drawn thickness (20cm vs 10cm).

STEP 1 — INSPECT ACTUAL DRAWN WALL THICKNESSES ON THIS PLAN (NEVER GUESS A FIXED RATIO!):
- Zoom mentally into the double-line thickness of interior partition walls and compare them directly against the outer 200mm (20cm) exterior facade wall, AND look for printed wall-thickness ticks ("10", "15", "20", "100", "150", "200") along dimension chains!
- Identify which wall system THIS drawing actually uses:
  (A) "mostly_20cm": Almost ALL room-to-room walls (bedrooms, living, corridors, kitchen, baths) are drawn at the SAME full 200mm width as the outer facade wall; ONLY small toilet/shaft/closet/dressing dividers are thin 100mm (10cm).
  (B) "heavy_10cm": Most interior partitions (bathrooms, WCs, dressing rooms, closets, pantries, laundries, maid rooms, corridors, and non-structural bedroom partitions) are drawn CLEARLY THINNER (~half the outer wall width, or labelled 10/100/15/150), while ONLY main structural/staircase/lift/majlis walls are 200mm (20cm).
  (C) "balanced": Roughly 35–45% thin 10cm partitions (wet rooms, dressing, closets, utility, secondary partitions) and 55–65% full 20cm walls.

STEP 2 — EXHAUSTIVE TWO-SWEEP TAKEOFF (COUNT EVERY INTERNAL WALL ONCE — NEVER STOP EARLY!):
1. EXCLUDE ALL EXTERNAL PERIMETER / FACADE WALLS completely — NEVER list outer facade walls!
2. TWIN / MIRRORED VILLAS: If the plan shows two symmetrical/mirrored units side-by-side, list ALL internal walls across BOTH units (counting the shared party wall once).
3. SWEEP A (`horizontal_walls`): Scan systematically from TOP to BOTTOM of the floor plan and list EVERY horizontal (East-West) internal partition wall segment between adjacent spaces.
4. SWEEP B (`vertical_walls`): Scan systematically from LEFT to RIGHT of the floor plan and list EVERY vertical (North-South) internal partition wall segment between adjacent spaces.
5. STRICT ANTI-OVERLAP RULE: NEVER list BOTH a full continuous corridor spine wall AND individual room-by-room sub-segments along that exact same wall line! Break each long corridor wall cleanly into non-overlapping room-to-room segments OR list it once as a single continuous segment — NEVER both!
6. COMPLETENESS CHECK: A real UAE villa floor of 120–280 m² typically has 10–18 horizontal internal wall segments AND 10–18 vertical internal wall segments (~20–35 segments total, ~45–80 m per floor). Do NOT stop after listing only the large rooms — you MUST include EVERY bathroom, toilet, WC, washroom, dressing room, closet/wardrobe, corridor/passage, staircase/lift shaft, pantry, store, maid room, and laundry wall!
7. Each entry MUST include `"between": "Space A / Space B"`, `"length_m"` (metres from printed dimensions), and `"thickness_cm"` (`20` or `10`).
8. Set `int_walls_20cm_m` = EXACT sum of `length_m` of all 20cm segments across `horizontal_walls` + `vertical_walls`, and `int_walls_10cm_m` = EXACT sum of all 10cm (or 15cm) segments.
9. Set `"wall_thickness_printed": true` ONLY if actual wall thickness numbers (`10`, `15`, `20`, `100mm`, `200mm`) are explicitly printed ON the partition walls (normal room dimensions like `4.20 × 3.80` do NOT mean wall thickness is printed!).

Return ONLY this JSON (no markdown):
{
  "wall_system": "mostly_20cm|heavy_10cm|balanced",
  "horizontal_walls": [
    {"between": "Room A / Room B", "length_m": 4.0, "thickness_cm": 20}
  ],
  "vertical_walls": [
    {"between": "Room C / Room D", "length_m": 3.2, "thickness_cm": 10}
  ],
  "int_walls_10cm_m": 0.0,
  "int_walls_20cm_m": 0.0,
  "int_walls_total_m": 0.0,
  "wall_thickness_printed": false,
  "confidence": "high|medium|low",
  "notes": ""
}"""


_THIN_PARTITION_RE = None
_MAIN_CORE_RE = None


def sum_wall_segments(wall_data: dict) -> dict:
    """Deterministically sum itemized `segments` into `int_walls_20cm_m` and `int_walls_10cm_m`
    (deduplicating identical room-pair entries and rejecting bogus <0.3m or >18m segments).
    Eliminates LLM scalar canned-template hallucinations (e.g. 88.0m / 24.5m).

    UAE Municipality / QS architectural partition rule:
    When Gemini stamps `thickness_cm: 20` generically on every segment without explicit
    printed thickness labels, non-structural wet/dressing/closet/utility partitions
    (BOTH sides secondary wet/dressing/utility, OR a short <= 2.8m internal bath/WC/dress/
    store/laundry divider NOT bordering a main structural core/living/majlis/corridor)
    are classified as 10cm (100mm) non-structural hollow blockwork."""
    import re
    global _THIN_PARTITION_RE, _MAIN_CORE_RE
    if _THIN_PARTITION_RE is None:
        _THIN_PARTITION_RE = re.compile(
            r"\b(?:BATH|M\.?BATH|TOILET|TOIL|W\.?C|WC|WASH|POWDER|SHOWER|"
            r"DRESS\w*|DRS|CLOSET|WARDROBE|STORE|STORAGE|LAUND\w*|PANTRY|"
            r"IRON\w*|DUCT|SHAFT|ENSUITE|MAID|HW)\b",
            re.IGNORECASE,
        )
        _MAIN_CORE_RE = re.compile(
            r"\b(?:STAIR\w*|LIFT|ELEVATOR|EXTERIOR|FACADE|PARTY|"
            r"MAJLIS|LIVING|DINING|FOYER)\b",
            re.IGNORECASE,
        )
    if not isinstance(wall_data, dict):
        return {}
    out = dict(wall_data)
    segs = wall_data.get("segments") or wall_data.get("wall_segments")
    if not (isinstance(segs, list) and len(segs) >= 2):
        _hw = wall_data.get("horizontal_walls") or []
        _vw = wall_data.get("vertical_walls") or []
        if isinstance(_hw, list) or isinstance(_vw, list):
            segs = (
                [dict(s, _axis="H") for s in _hw if isinstance(s, dict)]
                + [dict(s, _axis="V") for s in _vw if isinstance(s, dict)]
            )
    if isinstance(segs, list) and len(segs) >= 2:
        seen = set()
        sum_20 = 0.0
        sum_10 = 0.0
        valid_segs = []
        _ws_mode = str(wall_data.get("wall_system") or "").strip().lower()
        _thk_printed = bool(wall_data.get("wall_thickness_printed", False))
        _raw_10_pre = 0.0
        _raw_20_pre = 0.0
        for _s0 in segs:
            if not isinstance(_s0, dict):
                continue
            try:
                _l0 = float(_s0.get("length_m") or _s0.get("length") or 0.0)
                _t0 = float(_s0.get("thickness_cm") or _s0.get("thickness") or 20.0)
            except (TypeError, ValueError):
                continue
            if not (0.30 <= _l0 <= 18.0):
                continue
            if _t0 >= 80.0:
                _t0 /= 10.0
            if _t0 < 17.5:
                _raw_10_pre += _l0
            else:
                _raw_20_pre += _l0
        _tot_pre = _raw_10_pre + _raw_20_pre
        _respect_mostly_20 = (
            _ws_mode == "mostly_20cm"
            and _tot_pre > 0.0
            and (_raw_10_pre / _tot_pre) >= 0.16
        )
        # Structural Core 20cm Wall Invariant: a UAE villa floor can NEVER have 0% 20cm walls
        # (or >70% 10cm without explicit printed wall thicknesses) — stair/lift shafts, majlis,
        # living, dining, foyer, and long main spans (>= 4.2m) are 200mm hollow blockwork!
        _enforce_core_20 = (
            _tot_pre > 0.0
            and (_raw_20_pre <= 0.5 or (not _thk_printed and (_raw_10_pre / _tot_pre) > 0.70))
        )
        for s in segs:
            if not isinstance(s, dict):
                continue
            try:
                L = float(s.get("length_m") or s.get("length") or 0.0)
            except (TypeError, ValueError):
                continue
            if not (0.30 <= L <= 18.0):
                continue
            try:
                thk = float(s.get("thickness_cm") or s.get("thickness") or 20.0)
            except (TypeError, ValueError):
                thk = 20.0
            if thk >= 80.0:
                thk /= 10.0  # mm -> cm
            between = str(s.get("between") or s.get("location") or "").strip()
            parts_raw = [p.strip() for p in between.replace("-", "/").split("/") if p.strip()]
            parts = sorted(p.lower() for p in parts_raw)
            sig = ("/".join(parts), round(L, 1)) if parts else (f"seg_{len(valid_segs)}", round(L, 1))
            if parts and sig in seen:
                continue
            seen.add(sig)
            both_thin = len(parts_raw) >= 2 and all(_THIN_PARTITION_RE.search(x) for x in parts_raw)
            any_thin = bool(_THIN_PARTITION_RE.search(between))
            any_core = bool(_MAIN_CORE_RE.search(between))
            if _enforce_core_20:
                # Reclaim structural core / main-space / long-span walls back to 20cm when AI stamped 10cm everywhere
                if any_core or (not any_thin) or L >= 3.65:
                    is_10cm = False
                else:
                    is_10cm = True
            elif (not _thk_printed) and (not both_thin) and L >= 3.65:
                # BS 5628 / UAE Municipality masonry slenderness law: an unprinted 100mm hollow block
                # partition at typical UAE floor height (3.8-4.6m) cannot span >= 3.65m unsupported
                # between main rooms/corridors — those long spans are 200mm (20cm) blockwork.
                is_10cm = False
            elif _respect_mostly_20:
                is_10cm = (thk < 17.5) or (both_thin and not any_core)
            elif _ws_mode == "mostly_20cm":
                is_10cm = (thk < 17.5) or (both_thin and not any_core) or (any_thin and not any_core and L <= 2.90)
            else:
                is_10cm = (thk < 17.5) or (both_thin and not any_core) or (any_thin and not any_core and L <= 3.60)
            eff_thk = 10 if is_10cm else 20
            if is_10cm:
                sum_10 += L
            else:
                sum_20 += L
            valid_segs.append({"between": between, "length_m": round(L, 2), "thickness_cm": eff_thk})
        if (sum_20 + sum_10) > 0.0:
            out["segments"] = valid_segs
            out["int_walls_20cm_m"] = round(sum_20, 2)
            out["int_walls_10cm_m"] = round(sum_10, 2)
            out["int_walls_total_m"] = round(sum_20 + sum_10, 2)
    return out

async def extract_wall_data(image_path: str, key_manager: KeyManager = None) -> dict:
    from workflow.step3_extract import _ask_ai_with_retry
    with open(image_path, "rb") as f:
        img_bytes = f.read()
    raw = await _ask_ai_with_retry(img_bytes, WALL_PROMPT, key_manager)
    import re
    raw = re.sub(r"```json|```", "", raw).strip()
    return json.loads(raw)
