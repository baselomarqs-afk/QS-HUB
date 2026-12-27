import sys
import os
import gc
import math
import fitz
from collections import defaultdict
import re

sys.path.insert(0, os.path.dirname(__file__))

# Guard against bloated AutoCAD hatch PDFs that expand into 300-500MB Python dicts
# and OOM-kill 512MB hosts (Render Free/Starter). Above this raw content-stream size,
# skip vector parsing cleanly so AI Vision + OpenCV finish without crashing.
_MAX_VECTOR_STREAM_BYTES = int(
    os.environ.get(
        "QTO_MAX_VECTOR_STREAM_BYTES",
        "150000" if os.environ.get("RENDER") in ("true", "1") else "6000000",
    )
)
_MAX_RAW_SEGMENTS = 6000 if os.environ.get("RENDER") in ("true", "1") else 35000


def _page_stream_bytes(doc, page) -> int:
    total = 0
    try:
        for xref in page.get_contents() or ():
            stream = doc.xref_stream(xref)
            if stream:
                total += len(stream)
    except Exception:
        return 0
    return total

def _pt_to_m(scale_ratio: int) -> float:
    return (25.4 / 72.0) * scale_ratio / 1000.0

def detect_page_scale(page) -> int:
    try:
        txt = page.get_text("text")
    except Exception:
        return 100
    if not isinstance(txt, str):
        return 100
    ratios = [int(m) for m in re.findall(r"1\s*[:/]\s*(\d{2,3})", txt)]
    if not ratios: return 100
    if 100 in ratios: return 100
    return max(ratios)

def _is_valid_segment(L_m: float) -> bool:
    return 0.3 <= L_m <= 30.0

def _orient(x1, y1, x2, y2) -> str:
    dx = abs(x2 - x1)
    dy = abs(y2 - y1)
    if dx > dy * 3: return "H"
    if dy > dx * 3: return "V"
    return "O"

def _merge_intervals(intervals):
    intervals.sort()
    m = []
    for lo, hi in intervals:
        if m and lo <= m[-1][1] + 1.0:
            m[-1][1] = max(m[-1][1], hi)
        else:
            m.append([lo, hi])
    return m

def extract_arch_vectors(pdf_path: str, page_index: int, scale_ratio: int = None) -> dict:
    """
    Extracts mathematical lengths of walls by finding PARALLEL LINE PAIRS spaced by wall thickness.
    Extracts the external perimeter using the Bounding Box of major architectural lines.
    Uses TRUE streaming PDF Content Stream parsing (`extract_page_segments_streaming`) —
    NEVER calls `page.get_drawings()`, keeping peak RAM <20MB per page on Render 512MB.
    """
    if not pdf_path:
        return {}
    from workflow.pdf_stream_vectors import extract_page_segments_streaming

    try:
        doc = fitz.open(pdf_path)
    except Exception:
        return {}
    if page_index < 0 or page_index >= len(doc):
        doc.close()
        return {}
    page = doc[page_index]

    ratio = scale_ratio
    if not ratio:
        try:
            from pdf_engine.vector_intelligence import best_page_scale
            cal = best_page_scale(page, detect_page_scale(page))
            cal_scale = cal.get("ratio") if isinstance(cal, dict) else (cal[0] if isinstance(cal, (list, tuple)) else cal)
            ratio = int(cal_scale) if cal_scale else detect_page_scale(page)
        except Exception:
            ratio = detect_page_scale(page)
    pt_to_m = _pt_to_m(ratio)

    # Verify scale deterministically against >=2 printed dimension strings within ±5%
    scale_verified = False
    verified_dim_matches = 0
    try:
        from pdf_engine.vector_intelligence import verify_scale_against_dimensions
        ver = verify_scale_against_dimensions(page, ratio, tol=0.05)
        scale_verified = bool(ver.get("verified"))
        verified_dim_matches = int(ver.get("matches") or 0)
    except Exception:
        scale_verified = False
        verified_dim_matches = 0

    # Discard tiny hatch/furniture micro-segments (< 0.25 m) directly while streaming
    min_len_pt = max(5.0, 0.25 / max(pt_to_m, 1e-6))
    raw = extract_page_segments_streaming(doc, page, min_len_pt=min_len_pt, max_segments=_MAX_RAW_SEGMENTS)
    doc.close()
    gc.collect()
    try:
        from pdf_engine.pdf_loader import release_memory
        release_memory()
    except Exception:
        pass
    if not raw:
        return {}

    # Line-weight filter: keep only the heavier (wall-weight) lines — but ONLY
    # when there is a clear weight distinction AND enough lines survive, otherwise
    # fall back to using everything (never risk under-counting walls).
    widths = sorted(w for *_ , w in raw if w > 0)
    segments = [(a, b, cc, d2) for a, b, cc, d2, _w in raw]
    if len(widths) >= 12:
        thr = widths[len(widths) // 2]  # median weight
        if thr > 0:
            heavy = [(a, b, cc, d2) for a, b, cc, d2, w in raw if w >= thr]
            if len(heavy) >= 8:
                segments = heavy

    h_lines = defaultdict(list)
    v_lines = defaultdict(list)
    
    # Bounding box of valid segments
    min_x, max_x, min_y, max_y = float('inf'), float('-inf'), float('inf'), float('-inf')

    for x1, y1, x2, y2 in segments:
        L_m = math.hypot(x2 - x1, y2 - y1) * pt_to_m
        if not _is_valid_segment(L_m):
            continue
            
        ori = _orient(x1, y1, x2, y2)
        if ori == "H":
            y = round((y1 + y2) / 2)
            lo, hi = min(x1, x2), max(x1, x2)
            h_lines[y].append([lo, hi])
            min_x, max_x = min(min_x, lo), max(max_x, hi)
            min_y, max_y = min(min_y, y), max(max_y, y)
        elif ori == "V":
            x = round((x1 + x2) / 2)
            lo, hi = min(y1, y2), max(y1, y2)
            v_lines[x].append([lo, hi])
            min_x, max_x = min(min_x, x), max(max_x, x)
            min_y, max_y = min(min_y, lo), max(max_y, hi)

    # Calculate actual Bounding Box perimeter (assuming the main lines represent the building)
    # If the page had no lines, default to 0
    if min_x == float('inf'):
        math_ext_perimeter_m = 0.0
    else:
        width_m = (max_x - min_x) * pt_to_m
        height_m = (max_y - min_y) * pt_to_m
        math_ext_perimeter_m = (width_m + height_m) * 2

    # Find parallel pairs (Wall thickness detection)
    # 20cm wall ~ 0.2m / pt_to_m points; 10cm partition ~ 0.1m / pt_to_m points
    tol_20cm_pts = 0.20 / pt_to_m
    tol_10cm_pts = 0.10 / pt_to_m
    env_margin_pts = 0.45 / max(pt_to_m, 1e-6)

    def calculate_wall_lengths(line_dict, target_gap_pts, exclude_coords=None, outer_bounds=None):
        total_wall_len_pts = 0.0
        matched_coords = set()
        coords = sorted(line_dict.keys())
        for i, c1 in enumerate(coords):
            if exclude_coords and c1 in exclude_coords:
                continue
            # Skip lines sitting directly on the outer external building envelope
            # so external 20cm walls are NOT double-counted inside internal walls!
            if outer_bounds is not None:
                lo_b, hi_b = outer_bounds
                if abs(c1 - lo_b) <= env_margin_pts or abs(c1 - hi_b) <= env_margin_pts:
                    continue
            ivs1 = _merge_intervals(line_dict[c1])
            for j in range(i + 1, len(coords)):
                c2 = coords[j]
                if exclude_coords and c2 in exclude_coords:
                    continue
                gap = abs(c2 - c1)
                if target_gap_pts * 0.85 <= gap <= target_gap_pts * 1.15:
                    ivs2 = _merge_intervals(line_dict[c2])
                    pair_overlap = 0.0
                    for l1, h1 in ivs1:
                        for l2, h2 in ivs2:
                            overlap_lo = max(l1, l2)
                            overlap_hi = min(h1, h2)
                            if overlap_hi > overlap_lo:
                                pair_overlap += (overlap_hi - overlap_lo)
                    if pair_overlap > 0:
                        total_wall_len_pts += pair_overlap
                        matched_coords.add(c1)
                        matched_coords.add(c2)
                        break  # Each wall face pairs with at most ONE opposite face
                elif gap > target_gap_pts * 1.15:
                    break
        return total_wall_len_pts, matched_coords

    h_bounds = (min_y, max_y) if min_y < max_y else None
    v_bounds = (min_x, max_x) if min_x < max_x else None

    h_20cm_len, h_20_used = calculate_wall_lengths(h_lines, tol_20cm_pts, outer_bounds=h_bounds)
    v_20cm_len, v_20_used = calculate_wall_lengths(v_lines, tol_20cm_pts, outer_bounds=v_bounds)
    h_10cm_len, _ = calculate_wall_lengths(h_lines, tol_10cm_pts, exclude_coords=h_20_used, outer_bounds=h_bounds)
    v_10cm_len, _ = calculate_wall_lengths(v_lines, tol_10cm_pts, exclude_coords=v_20_used, outer_bounds=v_bounds)

    math_int_walls_20cm_m = (h_20cm_len + v_20cm_len) * pt_to_m
    math_int_walls_10cm_m = (h_10cm_len + v_10cm_len) * pt_to_m

    return {
        "math_ext_perimeter_m": round(math_ext_perimeter_m, 2),
        "math_int_walls_20cm_m": round(math_int_walls_20cm_m, 2),
        "math_int_walls_10cm_m": round(math_int_walls_10cm_m, 2),
        "scale_used": f"1:{ratio}",
        "scale_verified": scale_verified,
        "verified_dim_matches": verified_dim_matches,
        "confidence": "high_if_vector" if scale_verified else "unverified_scale",
    }


def should_accept_vector_walls(
    v_res: dict,
    ai_ext_perimeter: float,
    ai_int_total: float,
    perim_tol: float = 0.15,
) -> tuple[bool, str]:
    """Strict dual-gate check before allowing vector wall measurements to override AI Vision.

    BOTH gates MUST pass:
      (a) Vector scale is verified against >= 2 printed dimension strings on that sheet within ±5%.
      (b) Vector building perimeter agrees with the AI/grid outer perimeter within ±15% AND
          vector internal wall total is within 0.5x–1.5x of the AI floor-plan estimate (when present).
    """
    if not isinstance(v_res, dict):
        return False, "empty_vector_result"
    vec_perim = float(v_res.get("math_ext_perimeter_m") or 0.0)
    if vec_perim <= 0.0:
        return False, "zero_vector_perimeter"
    if not v_res.get("scale_verified") or int(v_res.get("verified_dim_matches") or 0) < 2:
        return False, "scale_unverified"
    if ai_ext_perimeter <= 0.0:
        return False, "missing_ai_perimeter_anchor"
    perim_diff = abs(vec_perim - ai_ext_perimeter) / ai_ext_perimeter
    if perim_diff > perim_tol:
        return False, f"perimeter_mismatch (vec={vec_perim:.1f}m vs ai={ai_ext_perimeter:.1f}m)"
    vec_int_total = float(v_res.get("math_int_walls_20cm_m") or 0.0) + float(v_res.get("math_int_walls_10cm_m") or 0.0)
    if ai_int_total > 0.0 and vec_int_total > 0.0:
        ratio = vec_int_total / ai_int_total
        if ratio < 0.5 or ratio > 1.5:
            return False, f"internal_wall_mismatch (vec={vec_int_total:.1f}m vs ai={ai_int_total:.1f}m)"
    return True, "verified"


def extract_setting_out_compound_length(pdf_path: str, page_index: int, scale_ratio: int = None) -> dict:
    """Measure plot boundary / compound wall perimeter from a Setting Out / Site Plan
    using our TRUE streaming PDF content-stream parser (<20MB peak RAM)."""
    if not pdf_path:
        return {}
    from workflow.pdf_stream_vectors import extract_page_segments_streaming

    try:
        doc = fitz.open(pdf_path)
    except Exception:
        return {}
    if page_index < 0 or page_index >= len(doc):
        doc.close()
        return {}
    page = doc[page_index]
    w_pt, h_pt = float(page.rect.width or 0), float(page.rect.height or 0)
    ratio = scale_ratio
    if not ratio:
        try:
            from pdf_engine.vector_intelligence import best_page_scale
            cal = best_page_scale(page, detect_page_scale(page))
            cal_scale = cal.get("ratio") if isinstance(cal, dict) else (cal[0] if isinstance(cal, (list, tuple)) else cal)
            ratio = int(cal_scale) if cal_scale else detect_page_scale(page)
        except Exception:
            ratio = detect_page_scale(page)
    pt_to_m = _pt_to_m(ratio)

    # Verify scale deterministically against >=2 printed dimension strings within ±5%
    scale_verified = False
    verified_dim_matches = 0
    try:
        from pdf_engine.vector_intelligence import verify_scale_against_dimensions
        ver = verify_scale_against_dimensions(page, ratio, tol=0.05)
        scale_verified = bool(ver.get("verified"))
        verified_dim_matches = int(ver.get("matches") or 0)
    except Exception:
        scale_verified = False
        verified_dim_matches = 0
    # Only keep long boundary-scale lines (>= 2.5m) inside drawing area (exclude outer title border)
    min_pt = max(10.0, 2.5 / max(pt_to_m, 1e-6))
    segs = extract_page_segments_streaming(doc, page, min_len_pt=min_pt, max_segments=4000)
    doc.close()
    gc.collect()
    try:
        from pdf_engine.pdf_loader import release_memory
        release_memory()
    except Exception:
        pass
    if not segs or w_pt <= 0 or h_pt <= 0:
        return {}

    mx, my = w_pt * 0.06, h_pt * 0.06
    xs, ys = [], []
    for x1, y1, x2, y2, _wt in segs:
        if mx < x1 < (w_pt - mx) and my < y1 < (h_pt - my) and mx < x2 < (w_pt - mx) and my < y2 < (h_pt - my):
            L_m = math.hypot(x2 - x1, y2 - y1) * pt_to_m
            if 5.0 <= L_m <= 80.0:
                xs.extend([x1, x2])
                ys.extend([y1, y2])
    if len(xs) < 4:
        return {}
    span_w_m = (max(xs) - min(xs)) * pt_to_m
    span_h_m = (max(ys) - min(ys)) * pt_to_m
    perim_m = 2.0 * (span_w_m + span_h_m)
    area_m2 = span_w_m * span_h_m
    # Sanity window for UAE residential villa plots (compound wall 50m..260m, plot 180..3500 m²)
    if 50.0 <= perim_m <= 260.0 and 180.0 <= area_m2 <= 3500.0:
        return {
            "compound_length_m": round(perim_m, 2),
            "plot_area_m2": round(area_m2, 2),
            "scale_used": f"1:{ratio}",
        }
    return {}

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 2:
        res = extract_arch_vectors(sys.argv[1], int(sys.argv[2]) - 1)
        print(res)
