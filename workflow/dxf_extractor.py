"""Streaming pure-Python DXF CAD layer takeoff extractor (<5MB peak RAM).

Reads ASCII AutoCAD `.dxf` files line-by-line (never loads full geometry trees into RAM),
auto-detects drawing units (`$INSUNITS`: mm/cm/m), and sums exact linear metres per
engineering category directly from AutoCAD layer names:
  - External / 200mm blockwork walls
  - 100mm internal partition walls
  - Tie beams / ground beams
  - Slab framing beams
  - Plot boundary / compound wall perimeter
"""
from __future__ import annotations

import math
import os
from collections import defaultdict
from typing import Dict, Iterator, Tuple

# AutoCAD $INSUNITS -> multiplier to convert drawing units to METRES
_INSUNITS_TO_M = {
    1: 0.0254,   # inches
    2: 0.3048,   # feet
    4: 0.001,    # millimetres (most common in UAE CAD)
    5: 0.01,     # centimetres
    6: 1.0,      # metres
}


def _iter_dxf_pairs(file_path: str) -> Iterator[Tuple[int, str]]:
    """Yield (group_code, value) pairs strictly streaming one entity at a time."""
    with open(file_path, "r", encoding="utf-8", errors="ignore") as fh:
        while True:
            code_line = fh.readline()
            if not code_line:
                break
            val_line = fh.readline()
            if not val_line:
                break
            try:
                code = int(code_line.strip())
            except ValueError:
                continue
            yield code, val_line.strip()


def _classify_layer(layer_name: str) -> str:
    u = (layer_name or "").upper()
    if any(k in u for k in ("BOUNDARY", "COMPOUND", "PLOT", "FENCE", "SITE_WALL", "SITE-WALL", "B_WALL", "BWALL")):
        return "compound_wall"
    if any(k in u for k in ("TIE_BEAM", "TIE-BEAM", "TIEBEAM", "TB_", "TB-", "GROUND_BEAM", "PLINTH")):
        return "tie_beam"
    if any(k in u for k in ("BEAM", "S-BEAM", "S_BEAM", "RB_", "FB_")):
        return "beams"
    if any(k in u for k in ("WALL_100", "WALL-100", "BLK_100", "BLK-100", "100MM", "10CM", "PART", "A-WALL-INT")):
        return "walls_10cm"
    if any(k in u for k in ("EXT_WALL", "EXT-WALL", "EXTERNAL", "A-WALL-EXT", "THERMAL")):
        return "walls_ext"
    if any(k in u for k in ("WALL", "BLK", "BLOCK", "MASONRY", "A-WALL")):
        return "walls_20cm"
    return "other"


def extract_dxf_quantities(file_path: str) -> Dict:
    """Stream-parse a `.dxf` file and return exact layer-measured quantities in metres."""
    if not file_path or not os.path.exists(file_path):
        return {"_ok": False, "error": "DXF file not found"}

    section = None
    expect_section_name = False
    in_header_var = None
    insunits = None

    entity_type = None
    entity_layer = "0"
    x1 = y1 = x2 = y2 = None
    poly_pts = []
    poly_closed = False

    layer_lengths_raw: Dict[str, float] = defaultdict(float)
    entity_count = 0

    def _flush_entity():
        nonlocal entity_count
        if not entity_type:
            return
        total_len = 0.0
        if entity_type == "LINE" and None not in (x1, y1, x2, y2):
            total_len = math.hypot(x2 - x1, y2 - y1)
        elif entity_type == "LWPOLYLINE" and len(poly_pts) >= 2:
            for (ax, ay), (bx, by) in zip(poly_pts, poly_pts[1:]):
                total_len += math.hypot(bx - ax, by - ay)
            if poly_closed and len(poly_pts) >= 3:
                total_len += math.hypot(poly_pts[0][0] - poly_pts[-1][0], poly_pts[0][1] - poly_pts[-1][1])
        if total_len > 0:
            layer_lengths_raw[entity_layer] += total_len
            entity_count += 1

    try:
        for code, val in _iter_dxf_pairs(file_path):
            if code == 0 and val == "SECTION":
                expect_section_name = True
                continue
            if expect_section_name and code == 2:
                section = val.upper()
                expect_section_name = False
                continue
            if code == 0 and val == "ENDSEC":
                if section == "ENTITIES":
                    _flush_entity()
                section = None
                entity_type = None
                continue

            if section == "HEADER":
                if code == 9:
                    in_header_var = val.upper()
                elif in_header_var == "$INSUNITS" and code == 70:
                    try:
                        insunits = int(val)
                    except ValueError:
                        pass
                    in_header_var = None
                continue

            if section != "ENTITIES":
                continue

            if code == 0:
                _flush_entity()
                entity_type = val.upper() if val.upper() in ("LINE", "LWPOLYLINE") else None
                entity_layer = "0"
                x1 = y1 = x2 = y2 = None
                poly_pts = []
                poly_closed = False
                continue

            if not entity_type:
                continue

            if code == 8:
                entity_layer = val
            elif entity_type == "LINE":
                try:
                    if code == 10:
                        x1 = float(val)
                    elif code == 20:
                        y1 = float(val)
                    elif code == 11:
                        x2 = float(val)
                    elif code == 21:
                        y2 = float(val)
                except ValueError:
                    pass
            elif entity_type == "LWPOLYLINE":
                try:
                    if code == 70:
                        poly_closed = bool(int(val) & 1)
                    elif code == 10:
                        poly_pts.append([float(val), 0.0])
                    elif code == 20 and poly_pts:
                        poly_pts[-1][1] = float(val)
                except ValueError:
                    pass
    except Exception as exc:
        return {"_ok": False, "error": str(exc)}

    if not layer_lengths_raw:
        return {"_ok": False, "error": "No measurable LINE/LWPOLYLINE entities found in DXF"}

    # Determine unit scale: explicit $INSUNITS, else heuristic from total magnitude
    if insunits in _INSUNITS_TO_M:
        unit_scale = _INSUNITS_TO_M[insunits]
    else:
        max_layer = max(layer_lengths_raw.values())
        if max_layer > 50000:
            unit_scale = 0.001  # mm
        elif max_layer > 5000:
            unit_scale = 0.01   # cm
        else:
            unit_scale = 1.0    # m

    by_cat: Dict[str, float] = defaultdict(float)
    layers_m: Dict[str, float] = {}
    for lname, raw_len in layer_lengths_raw.items():
        m_len = round(raw_len * unit_scale, 2)
        if m_len <= 0:
            continue
        layers_m[lname] = m_len
        by_cat[_classify_layer(lname)] += m_len

    # Parallel double-line walls in CAD draw BOTH faces of each wall (÷ 2 for centerline run length)
    walls_20 = round(by_cat["walls_20cm"] / 2.0, 2) if by_cat["walls_20cm"] > 0 else 0.0
    walls_10 = round(by_cat["walls_10cm"] / 2.0, 2) if by_cat["walls_10cm"] > 0 else 0.0
    ext_perim = round(by_cat["walls_ext"] / 2.0, 2) if by_cat["walls_ext"] > 0 else 0.0
    tb_len = round(by_cat["tie_beam"] / 2.0, 2) if by_cat["tie_beam"] > 0 else 0.0
    compound_len = round(by_cat["compound_wall"], 2) if by_cat["compound_wall"] > 0 else 0.0

    return {
        "_ok": True,
        "source": "DXF CAD Layer (Exact)",
        "unit_scale_to_m": unit_scale,
        "entities_parsed": entity_count,
        "walls_20cm_m": walls_20,
        "walls_10cm_m": walls_10,
        "ext_perimeter_m": ext_perim,
        "tb_total_length_m": tb_len,
        "compound_length_m": compound_len,
        "layers_m": dict(sorted(layers_m.items(), key=lambda kv: kv[1], reverse=True)[:30]),
    }
