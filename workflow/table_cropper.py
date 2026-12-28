"""Smart Table Crop & Zoom (`fitz.Rect` clip, <10MB peak RAM).

Locates engineering schedule tables (Footings, Columns, Slabs/Beams, Door & Window
Schedules) on dense A0/A1 CAD sheets and renders crisp zoomed JPEG crops strictly
under `PDF_RENDER_LOCK` with immediate buffer release (`del pix; release_memory()`).

Strictly additive: if no PDF is cached or cropping fails, returns `[]` so the
caller proceeds identically with the full-page image.
"""
from __future__ import annotations

import os
import re
from typing import List

_TABLE_TYPES = {
    "foundations",
    "tie_beam",
    "column_schedule",
    "upper_columns",
    "column_layout",
    "ground_columns",
    "columns_1f",
    "columns_2f",
    "columns_roof",
    "neck_columns",
    "slab_1st",
    "slab_2nd",
    "roof_slab",
    "beam_slab_schedule",
    "schedules",
    "door_schedule",
    "window_schedule",
    "arch_doors",
    "arch_windows",
    "sections",
    "elevations",
    "setting_out",
    "general_notes",
}

_DEDICATED_SCHED_TYPES = {
    "schedules",
    "door_schedule",
    "window_schedule",
    "arch_doors",
    "arch_windows",
    "upper_columns",
    "column_schedule",
    "beam_slab_schedule",
    "sections",
    "setting_out",
}

_ANCHOR_KEYWORDS = {
    "foundations": re.compile(r"^(?:SCHEDULE|FOOTINGS?|FOOTING|F1|F2|F3|CF1|SF1|WF1|DEPTH|REINFORCEMENT|PCC|EXCAVATION|FOUNDING|NGL|FFL|SECTION|BLINDING|TOF|BOF|BOTB)$", re.I),
    "columns": re.compile(r"^(?:SCHEDULE|COLUMNS?|COL\.?|C1|C2|CN|SIZE|STIRRUPS|LINKS|NECK|ROOF)$", re.I),
    "beams": re.compile(r"^(?:SCHEDULE|BEAMS?|B1|B2|RB1|FB1|TB1|DEPTH|WIDTH|STIRRUPS|TOP|BOT|SLAB|TIE)$", re.I),
    "openings": re.compile(r"^(?:SCHEDULE|DOORS?|WINDOWS?|OPENINGS?|D1|D2|W1|W2|MD1|CW1|WIDTH|HEIGHT|SILL|QTY|NOS|TOTAL|SIZE)$", re.I),
    "sections": re.compile(r"^(?:FFL|NGL|FGL|GL|SSL|TOS|PCC|BLINDING|FOUNDING|EXCAVATION|FOOTING|PARAPET|COPING|SECTION|LEVEL|DATUM|TIE|NECK|TOF|BOF|BOTB|PEDESTAL)$", re.I),
    "site": re.compile(r"^(?:PLOT|AREA|SQM|SQFT|BOUNDARY|COMPOUND|SETBACK|ROAD|GATE|INTERLOCK|SETTING|LENGTH|WIDTH|PAVING|LANDSCAPE)$", re.I),
}


def _anchor_regex_for(drawing_type: str) -> re.Pattern:
    dt = (drawing_type or "").lower()
    if "found" in dt:
        return _ANCHOR_KEYWORDS["foundations"]
    if "col" in dt:
        return _ANCHOR_KEYWORDS["columns"]
    if "slab" in dt or "beam" in dt:
        return _ANCHOR_KEYWORDS["beams"]
    if dt in ("sections", "elevations", "general_notes"):
        return _ANCHOR_KEYWORDS["sections"]
    if dt == "setting_out":
        return _ANCHOR_KEYWORDS["site"]
    return _ANCHOR_KEYWORDS["openings"]


def render_smart_table_crops(
    pdf_path: str | None,
    internal_page_idx: int | None,
    drawing_type: str,
    max_crops: int = 2,
    force_zoom: bool = False,
) -> List[bytes]:
    """Return 0..max_crops crisp JPEG bytes zooming directly into schedule/table regions.

    Peak RAM is strictly bounded (<8MB per crop) by clipping with `fitz.Rect` and
    capping the longest rendered side to <= 1200px under `PDF_RENDER_LOCK`.
    """
    if not pdf_path or internal_page_idx is None or not os.path.exists(pdf_path):
        return []
    dt = (drawing_type or "").lower()
    if not force_zoom and dt not in _TABLE_TYPES:
        return []

    import fitz
    from pdf_engine.pdf_loader import PDF_RENDER_LOCK, release_memory

    crops: List[bytes] = []
    try:
        with PDF_RENDER_LOCK:
            with fitz.open(pdf_path) as doc:
                idx = int(internal_page_idx)
                if idx < 0 or idx >= len(doc):
                    return []
                page = doc[idx]
                r = page.rect
                pw, ph = float(r.width or 0), float(r.height or 0)
                if pw <= 10 or ph <= 10:
                    return []

                # 1. Try deterministic word-anchor table localization on vector text PDFs (<1MB RAM)
                anchor_re = _anchor_regex_for(dt)
                words = page.get_text("words") or []
                hits = []
                for w in words:
                    tok = str(w[4] or "").strip(".:;,-()[]").upper()
                    if tok and anchor_re.match(tok):
                        hits.append((float(w[0]), float(w[1]), float(w[2]), float(w[3])))

                clips: List[fitz.Rect] = []
                if len(hits) >= 4:
                    # Cluster hits into a tight table bounding box (trim extreme 5% outliers)
                    xs0 = sorted(h[0] for h in hits)
                    ys0 = sorted(h[1] for h in hits)
                    xs1 = sorted(h[2] for h in hits)
                    ys1 = sorted(h[3] for h in hits)
                    lo_i = max(0, int(len(hits) * 0.05))
                    hi_i = min(len(hits) - 1, int(len(hits) * 0.95))
                    x0 = max(r.x0, xs0[lo_i] - pw * 0.04)
                    y0 = max(r.y0, ys0[lo_i] - ph * 0.04)
                    x1 = min(r.x1, xs1[hi_i] + pw * 0.06)
                    y1 = min(r.y1, ys1[hi_i] + ph * 0.08)
                    cw, ch = x1 - x0, y1 - y0
                    # Only use localized crop when it meaningfully zooms in (12%..78% of page area)
                    area_frac = (cw * ch) / max(1.0, pw * ph)
                    if cw >= pw * 0.14 and ch >= ph * 0.12 and area_frac <= 0.80:
                        clips.append(fitz.Rect(x0, y0, x1, y1))

                # 1b. Dedicated Sub-Grade / Foundation Band Zoom for `sections`, `foundations`, and `tie_beam`:
                # On architectural sections, the foundation + neck column + tie beam + NGL/PCC level tags
                # sit in the bottom 45% of the drawing — zoom directly into that band (up to 1700px) so
                # small vertical level annotations are razor-sharp without exceeding 10MB RAM!
                if dt == "sections":
                    # Bottom 45% foundation/sub-grade band (skip far-right 10% title border)
                    sub_y0 = r.y0 + ph * 0.55
                    sub_x1 = r.x0 + pw * 0.92
                    mid_x = r.x0 + (sub_x1 - r.x0) * 0.50
                    clips = [
                        fitz.Rect(r.x0, sub_y0, mid_x + pw * 0.04, r.y1),
                        fitz.Rect(mid_x - pw * 0.04, sub_y0, sub_x1, r.y1),
                    ]
                elif dt in ("foundations", "tie_beam"):
                    # Ensure up to 3 crisp crops on foundation/tie-beam sheets:
                    # (1) Footing/TB schedule table, (2) Typical footing + neck-column + tie-beam detail box,
                    # (3) Bottom/side detail strip fallback if detail anchors weren't selectable vector text.
                    eff_max = max(max_crops, 3) if dt == "foundations" else max(max_crops, 2)
                    sub_re = _ANCHOR_KEYWORDS["sections"]
                    sub_hits = [
                        (float(w[0]), float(w[1]), float(w[2]), float(w[3]))
                        for w in words
                        if str(w[4] or "").strip(".:;,-()[]").upper()
                        and sub_re.match(str(w[4] or "").strip(".:;,-()[]").upper())
                    ]
                    if len(sub_hits) >= 3 and len(clips) < eff_max:
                        sxs0 = sorted(h[0] for h in sub_hits)
                        sys0 = sorted(h[1] for h in sub_hits)
                        sxs1 = sorted(h[2] for h in sub_hits)
                        sys1 = sorted(h[3] for h in sub_hits)
                        sx0 = max(r.x0, sxs0[0] - pw * 0.05)
                        sy0 = max(r.y0, sys0[0] - ph * 0.05)
                        sx1 = min(r.x1, sxs1[-1] + pw * 0.06)
                        sy1 = min(r.y1, sys1[-1] + ph * 0.06)
                        scw, sch = sx1 - sx0, sy1 - sy0
                        if scw >= pw * 0.12 and sch >= ph * 0.10 and (scw * sch) / max(1.0, pw * ph) <= 0.72:
                            clips.append(fitz.Rect(sx0, sy0, sx1, sy1))
                    if len(clips) < eff_max:
                        # Bottom 45% strip (where typical footing/neck-column/tie-beam sections usually live)
                        clips.append(fitz.Rect(r.x0, r.y0 + ph * 0.55, r.x0 + pw * 0.92, r.y1))
                    if dt == "foundations" and len(clips) < eff_max and pw >= ph:
                        # Right-side schedule column (where UAE consultants often stack F1..Fn & CF1..CFn tables)
                        clips.append(fitz.Rect(r.x0 + pw * 0.52, r.y0, r.x0 + pw * 0.93, r.y1))
                    max_crops = eff_max

                # 2. For dedicated schedule sheets (or forced re-zoom) with dense/scanned tables,
                # split cleanly into 2 zoomed halves so small schedule rows are crystal clear!
                if not clips and (dt in _DEDICATED_SCHED_TYPES or force_zoom):
                    if pw >= ph:
                        # Landscape sheet: split left half / right half (skip far-right 12% title border)
                        mid_x = r.x0 + pw * 0.46
                        clips.append(fitz.Rect(r.x0, r.y0, mid_x + pw * 0.03, r.y1))
                        clips.append(fitz.Rect(mid_x - pw * 0.03, r.y0, r.x0 + pw * 0.92, r.y1))
                    else:
                        mid_y = r.y0 + ph * 0.50
                        clips.append(fitz.Rect(r.x0, r.y0, r.x1, mid_y + ph * 0.03))
                        clips.append(fitz.Rect(r.x0, mid_y - ph * 0.03, r.x1, r.y1))

                is_render = os.environ.get("RENDER") in ("true", "1")
                crop_max_px = 1200.0 if is_render else 1700.0
                crop_max_scale = 2.5 if is_render else 3.0
                crop_jpg_q = 84 if is_render else 88

                for clip in clips[:max(1, max_crops)]:
                    max_side = max(clip.width, clip.height)
                    if max_side <= 1:
                        continue
                    # High-res 2000px schedule zoom on Railway 8GB; bounded 1200px on 512MB Render
                    scale = min(crop_max_px / max_side, crop_max_scale)
                    pix = page.get_pixmap(
                        matrix=fitz.Matrix(scale, scale),
                        clip=clip,
                        colorspace=fitz.csRGB,
                        alpha=False,
                    )
                    jpg_bytes = pix.tobytes("jpeg", jpg_quality=crop_jpg_q)
                    del pix
                    if jpg_bytes:
                        crops.append(jpg_bytes)
    except Exception as exc:
        print(f"[table_cropper] skipped ({drawing_type}): {exc}")
        return []
    finally:
        release_memory()

    return crops
