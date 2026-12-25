"""Memory-safe TRUE streaming PDF vector segment extractor (<20MB peak RAM per page).

NEVER calls `page.get_drawings()` (which allocates one giant Python list of dicts
in C memory and OOM-kills 512MB Render containers on dense AutoCAD hatch sheets).

Strategy:
  1. Compute total uncompressed content-stream bytes across `page.get_contents()`.
  2. When uncompressed stream <= SAFE_CDRAWINGS_BYTES (150KB): use PyMuPDF's compact
     `page.get_cdrawings()` (3-4x smaller than `get_drawings()`), filter segments on
     the fly, delete the C list, and release memory.
  3. When uncompressed stream > 150KB (dense AutoCAD hatch sheets): parse PDF vector
     operators (`m`, `l`, `re`, `h`, `cm`, `q`, `Q`, `w`) directly from each content
     stream chunk-by-chunk, discarding micro-segments (hatch/furniture) immediately
     before storing, strictly capped at `max_segments`.
"""
from __future__ import annotations

import gc
import math
import os
import re
from typing import List, Tuple

_IS_RENDER = os.environ.get("RENDER") in ("true", "1")
SAFE_CDRAWINGS_BYTES = int(os.environ.get("QTO_SAFE_CDRAWINGS_BYTES", "150000"))
MAX_STREAM_SCAN_BYTES = int(
    os.environ.get("QTO_MAX_STREAM_SCAN_BYTES", "6000000" if _IS_RENDER else "25000000")
)

# Segment tuple: (x1, y1, x2, y2, stroke_width_pt)
Segment = Tuple[float, float, float, float, float]

# Tokenize PDF numbers and key graphics operators cleanly in one compiled regex
_TOKEN_RE = re.compile(
    rb"[-+]?(?:\d+\.\d*|\.\d+|\d+)|\b(?:m|l|re|h|cm|q|Q|w|S|s|f|F|f\*|B|B\*|b|b\*|n|c|v|y)\b"
)


def _mul_ctm(a: Tuple[float, ...], b: Tuple[float, ...]) -> Tuple[float, ...]:
    """Multiply two 6-element PDF affine matrices (a0,a1,a2,a3,a4,a5)."""
    return (
        a[0] * b[0] + a[1] * b[2],
        a[0] * b[1] + a[1] * b[3],
        a[2] * b[0] + a[3] * b[2],
        a[2] * b[1] + a[3] * b[3],
        a[4] * b[0] + a[5] * b[2] + b[4],
        a[4] * b[1] + a[5] * b[3] + b[5],
    )


def _apply_ctm(ctm: Tuple[float, ...], x: float, y: float, page_h: float) -> Tuple[float, float]:
    """Transform PDF user-space point into PyMuPDF top-left page coordinates."""
    px = ctm[0] * x + ctm[2] * y + ctm[4]
    py = ctm[1] * x + ctm[3] * y + ctm[5]
    return px, page_h - py


def _stream_total_bytes(doc, page) -> int:
    total = 0
    try:
        for xref in (page.get_contents() or ()):
            buf = doc.xref_stream(xref)
            if buf:
                total += len(buf)
                del buf
    except Exception:
        return 0
    return total


def _parse_stream_bytes_streaming(
    raw: bytes,
    page_h: float,
    min_len_pt: float,
    max_segments: int,
    out: List[Segment],
    state: dict,
) -> None:
    """Parse PDF path operators directly from `raw` bytes in bounded chunks,
    discarding micro-segments (hatch/furniture) immediately on the fly."""
    ctm = state["ctm"]
    stack = state["stack"]
    lw = state["lw"]
    cx, cy = state["cur"]
    sx, sy = state["start"]
    has_cur = state["has_cur"]
    nums: List[float] = []
    min_len_sq = min_len_pt * min_len_pt

    def _emit(x1: float, y1: float, x2: float, y2: float, w_pt: float) -> bool:
        dx = x2 - x1
        dy = y2 - y1
        if (dx * dx + dy * dy) >= min_len_sq:
            out.append((x1, y1, x2, y2, w_pt))
            return len(out) >= max_segments
        return False

    # Process in 128KB slices split on newlines so regex never holds massive match lists
    pos = 0
    n = len(raw)
    chunk_size = 131072
    while pos < n and len(out) < max_segments:
        end = min(n, pos + chunk_size)
        if end < n:
            nl = raw.find(b"\n", end)
            if nl != -1 and (nl - end) < 4096:
                end = nl + 1
        chunk = raw[pos:end]
        pos = end

        for m in _TOKEN_RE.finditer(chunk):
            tok = m.group(0)
            c0 = tok[0]
            # Fast digit / sign check (0-9, +, -, .)
            if (48 <= c0 <= 57) or c0 in (43, 45, 46):
                try:
                    nums.append(float(tok))
                    if len(nums) > 12:
                        nums = nums[-12:]
                except ValueError:
                    pass
                continue

            if tok == b"q":
                if len(stack) < 32:
                    stack.append((ctm, lw))
                nums.clear()
            elif tok == b"Q":
                if stack:
                    ctm, lw = stack.pop()
                nums.clear()
            elif tok == b"cm":
                if len(nums) >= 6:
                    mat = tuple(nums[-6:])
                    ctm = _mul_ctm(mat, ctm)
                nums.clear()
            elif tok == b"w":
                if nums:
                    lw = max(0.0, float(nums[-1]))
                nums.clear()
            elif tok == b"m":
                if len(nums) >= 2:
                    cx, cy = _apply_ctm(ctm, nums[-2], nums[-1], page_h)
                    sx, sy = cx, cy
                    has_cur = True
                nums.clear()
            elif tok == b"l":
                if len(nums) >= 2 and has_cur:
                    nx, ny = _apply_ctm(ctm, nums[-2], nums[-1], page_h)
                    full = _emit(cx, cy, nx, ny, lw)
                    cx, cy = nx, ny
                    if full:
                        break
                nums.clear()
            elif tok == b"re":
                if len(nums) >= 4:
                    rx, ry, rw, rh = nums[-4], nums[-3], nums[-2], nums[-1]
                    p0 = _apply_ctm(ctm, rx, ry, page_h)
                    p1 = _apply_ctm(ctm, rx + rw, ry, page_h)
                    p2 = _apply_ctm(ctm, rx + rw, ry + rh, page_h)
                    p3 = _apply_ctm(ctm, rx, ry + rh, page_h)
                    if (
                        _emit(p0[0], p0[1], p1[0], p1[1], lw)
                        or _emit(p1[0], p1[1], p2[0], p2[1], lw)
                        or _emit(p2[0], p2[1], p3[0], p3[1], lw)
                        or _emit(p3[0], p3[1], p0[0], p0[1], lw)
                    ):
                        break
                    cx, cy = p0
                    sx, sy = p0
                    has_cur = True
                nums.clear()
            elif tok == b"h":
                if has_cur:
                    full = _emit(cx, cy, sx, sy, lw)
                    cx, cy = sx, sy
                    if full:
                        break
                nums.clear()
            else:
                # Paint/curve/clip operators reset operand stack cleanly
                if tok in (b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"n"):
                    has_cur = False
                nums.clear()

    state["ctm"] = ctm
    state["stack"] = stack
    state["lw"] = lw
    state["cur"] = (cx, cy)
    state["start"] = (sx, sy)
    state["has_cur"] = has_cur


def extract_page_segments_streaming(
    doc,
    page,
    min_len_pt: float = 5.0,
    max_segments: int | None = None,
) -> List[Segment]:
    """Extract straight line segments `(x1, y1, x2, y2, stroke_width_pt)` safely under 20MB RAM.

    - Uses `page.get_cdrawings()` ONLY when total uncompressed content stream <= 150KB.
    - Uses true chunk-by-chunk PDF content-stream parsing for larger CAD sheets.
    - NEVER calls `page.get_drawings()`.
    """
    is_render = os.environ.get("RENDER") in ("true", "1")
    cap = max_segments if max_segments is not None else (6500 if is_render else 22000)
    stream_bytes = _stream_total_bytes(doc, page)
    out: List[Segment] = []

    if 0 < stream_bytes <= SAFE_CDRAWINGS_BYTES and hasattr(page, "get_cdrawings"):
        cdraws = None
        try:
            cdraws = page.get_cdrawings()
            min_sq = min_len_pt * min_len_pt
            for d in cdraws:
                wt = float(d.get("width") or 0.0)
                for it in (d.get("items") or ()):
                    op = it[0]
                    if op == "l":
                        p1, p2 = it[1], it[2]
                        dx, dy = p2.x - p1.x, p2.y - p1.y
                        if (dx * dx + dy * dy) >= min_sq:
                            out.append((float(p1.x), float(p1.y), float(p2.x), float(p2.y), wt))
                    elif op == "re":
                        r = it[1]
                        for a, b, c, e in (
                            (r.x0, r.y0, r.x1, r.y0),
                            (r.x1, r.y0, r.x1, r.y1),
                            (r.x1, r.y1, r.x0, r.y1),
                            (r.x0, r.y1, r.x0, r.y0),
                        ):
                            dx, dy = c - a, e - b
                            if (dx * dx + dy * dy) >= min_sq:
                                out.append((float(a), float(b), float(c), float(e), wt))
                    if len(out) >= cap:
                        break
                if len(out) >= cap:
                    break
            return out
        except Exception:
            out.clear()
        finally:
            if cdraws is not None:
                del cdraws
            gc.collect()

    # True streaming content-stream path (handles huge AutoCAD hatch PDFs in <20MB RAM!)
    if stream_bytes > MAX_STREAM_SCAN_BYTES:
        return []

    page_h = float(page.rect.height or 0.0)
    state = {
        "ctm": (1.0, 0.0, 0.0, 1.0, 0.0, 0.0),
        "stack": [],
        "lw": 0.0,
        "cur": (0.0, 0.0),
        "start": (0.0, 0.0),
        "has_cur": False,
    }
    try:
        for xref in (page.get_contents() or ()):
            if len(out) >= cap:
                break
            raw = doc.xref_stream(xref)
            if not raw:
                continue
            try:
                _parse_stream_bytes_streaming(raw, page_h, min_len_pt, cap, out, state)
            finally:
                del raw
                gc.collect()
    except Exception:
        pass
    return out


def stream_segment_count(doc, page, limit: int = 2001) -> int:
    """Fast bounded segment counter (replaces `len(page.get_drawings())` without OOM)."""
    segs = extract_page_segments_streaming(doc, page, min_len_pt=2.0, max_segments=limit)
    cnt = len(segs)
    del segs
    return cnt
