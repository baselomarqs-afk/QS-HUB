"""
Deterministic, low-RAM (<5 MB) PyMuPDF scanner for:
1. Official UAE Municipality Area Calculation / Built-Up Area Schedules and
   per-floor printed `AREA = XXX SQ.M` annotations across Architectural PDFs
   (Plot Area, Ground Floor, First Floor, Second Floor / Penthouse stair-room ratio,
   Interlock Area, Green/Landscape Area).
2. Sub-grade / Excavation / Founding-level notes across ALL Structural PDF pages
   (including General Structural Notes sheets that are normally classified `unknown`).

100% general engineering text rules — ZERO project hardcoding, ZERO AI API calls,
ZERO fabricated values (only returns numbers explicitly printed in the drawings).
"""
from __future__ import annotations

import gc
import os
import re
from typing import Any, Dict, List, Optional, Tuple


SQFT_TO_SQM = 0.09290304

_AREA_NUM_RE = re.compile(
    r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
    r"(SQ\.?\s*M\.?T?\.?2?|M\s*2|M²|SQM\.?|SQ\.?\s*FT\.?2?|FT\s*2|FT²|SQFT\.?)",
    re.IGNORECASE,
)

_RATIO_RE = re.compile(
    r"RATIO\s+TO\s+(?:VILLA\s+)?(?:FIRST|1ST)\s+FLOOR\s+ROOF\s*[=:]?\s*(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)

_SOIL_DEPTH_RE = re.compile(
    r"(?:EXCAVATION\s+(?:LEVEL|DEPTH)|FOUND(?:ING|ATION)\s+(?:LEVEL|DEPTH)|"
    r"DEPTH\s+OF\s+EXCAVATION(?:\s+AND\s+FOUND\w*\s+LEVEL)?|"
    r"A\s+DEPTH(?=\s*[=:]\s*\d+(?:\.\d+)?\s*m\b[^\n]{0,40}SOIL\s+REPORT))"
    r"\s*(?:IS|SHALL\s+BE)?\s*[=:]?\s*[+\-]?\s*(\d+(?:\.\d{1,3})?)\s*(m|mm|cm)\b",
    re.IGNORECASE,
)


def _parse_area_match(num_str: str, unit_str: str) -> float:
    val = float(num_str.replace(",", ""))
    u = unit_str.upper().replace(" ", "").replace(".", "")
    if "FT" in u:
        return round(val * SQFT_TO_SQM, 2)
    return round(val, 2)


def _is_sqft_unit(unit_str: str) -> bool:
    return "FT" in unit_str.upper()


def extract_areas_from_arch_text(pages_text: List[str]) -> Dict[str, Any]:
    """Parse explicitly printed official areas from architectural PDF page texts.

    Returns a dict with any verified keys found:
      plot_area, gf_area, f1_area, f2_area, f2_is_stair_room,
      interlock_area_m2, landscape_pool_area_m2, sources
    """
    out: Dict[str, Any] = {"sources": {}}
    gf_cands: List[Tuple[float, str]] = []
    f1_cands: List[Tuple[float, str]] = []
    f2_cands: List[Tuple[float, str]] = []
    plot_cands: List[Tuple[float, str]] = []
    interlock_cands: List[Tuple[float, str]] = []
    green_cands: List[Tuple[float, str]] = []
    f2_ratio_pct: Optional[float] = None

    for pidx, raw in enumerate(pages_text or []):
        if not raw or len(raw.strip()) < 20:
            continue
        txt = re.sub(r"%%[A-Za-z]|\\[A-Za-z]\d+;", " ", raw)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in txt.splitlines() if ln.strip()]
        joined = "\n".join(lines)
        up_joined = joined.upper()
        src_tag = f"arch_p{pidx + 1}_printed_area"

        # 1. Explicit interlock & landscape/green area annotations anywhere on site/area sheets
        for m in re.finditer(
            r"(?:TOTAL\s+)?INTERLOCK(?:ING)?\s+AREA\s*[:=\-]?\s*"
            r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
            r"(SQ\.?\s*M\.?2?|M\s*2|M²|SQM\.?|SQ\.?\s*FT\.?2?|FT\s*2|FT²|SQFT\.?)",
            joined,
            re.IGNORECASE,
        ):
            val = _parse_area_match(m.group(1), m.group(2))
            if 30.0 <= val <= 4000.0:
                interlock_cands.append((val, src_tag))

        for m in re.finditer(
            r"(?:TOTAL\s+)?(?:GREEN|LANDSCAPE|LANDSCAPING|GARDEN|PLANT(?:ING|ED)?)\s+AREA\s*[:=\-]?\s*"
            r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
            r"(SQ\.?\s*M\.?2?|M\s*2|M²|SQM\.?|SQ\.?\s*FT\.?2?|FT\s*2|FT²|SQFT\.?)",
            joined,
            re.IGNORECASE,
        ):
            val = _parse_area_match(m.group(1), m.group(2))
            if 10.0 <= val <= 4000.0:
                green_cands.append((val, src_tag))

        # 2. Explicit second-floor roof ratio (stairhead / roof-room indicator on UAE DM sheets)
        mr = _RATIO_RE.search(joined)
        if mr:
            try:
                f2_ratio_pct = float(mr.group(1))
            except ValueError:
                pass

        # 3. Direct same-line or adjacent-line floor/plot area labels:
        #    e.g. "GROUND FLOOR PLAN - 223.03 SQM", "AREA OF GROUND Floor = 263.20 SQ.M.",
        #    "GROUND FLOOR PLAN\n...\nAREA= 273.41 SQ.M"
        _direct_patterns = [
            (
                gf_cands,
                r"(?:AREA\s+OF\s+GROUND\s+FLOOR|GROUND\s+FLOOR\s+(?:PLAN|VILLA|AREA))\s*[\-:=]?\s*"
                r"(?:AREA\s*[=:]?\s*)?"
                r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
                r"(SQ\.?\s*M\.?T?\.?2?|M\s*2|M²|SQM\.?|SQ\.?\s*FT\.?2?|FT\s*2|FT²|SQFT\.?)",
                60.0,
                1500.0,
            ),
            (
                f1_cands,
                r"(?:AREA\s+OF\s+(?:FIRST|1ST)\s+FLOOR|(?:FIRST|1ST)\s+FLOOR\s+(?:PLAN|VILLA|AREA))\s*[\-:=]?\s*"
                r"(?:AREA\s*[=:]?\s*)?"
                r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
                r"(SQ\.?\s*M\.?T?\.?2?|M\s*2|M²|SQM\.?|SQ\.?\s*FT\.?2?|FT\s*2|FT²|SQFT\.?)",
                40.0,
                1500.0,
            ),
            (
                f2_cands,
                r"(?:AREA\s+OF\s+(?:SECOND|2ND)\s+FLOOR|(?:SECOND|2ND)\s+FLOOR\s+(?:PLAN|VILLA|AREA)|"
                r"PENTHOUSE\s+(?:PLAN|AREA)|ROOF\s+(?:FLOOR|ROOM)\s+AREA)\s*[\-:=]?\s*"
                r"(?:AREA\s*[=:]?\s*)?"
                r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
                r"(SQ\.?\s*M\.?T?\.?2?|M\s*2|M²|SQM\.?|SQ\.?\s*FT\.?2?|FT\s*2|FT²|SQFT\.?)",
                10.0,
                1500.0,
            ),
            (
                plot_cands,
                r"(?:TOTAL\s+)?(?:PLOT\s+AREA|AREA\s+OF\s+PLOT)\s*[\-:=]?\s*(?:\n\s*){0,2}"
                r"(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
                r"(SQ\.?\s*M\.?T?\.?2?|M\s*2|M²|SQM\.?|SQ\.?\s*FT\.?2?|FT\s*2|FT²|SQFT\.?)",
                120.0,
                10000.0,
            ),
        ]
        # 3a. DM Cover-Page "AREA OF PLOT" block where the plot m² figure sits right above
        #     "GROUND FLOOR AREA / sq.mt" (with optional blank/header lines between them).
        if "AREA OF PLOT" in up_joined and "GROUND FLOOR AREA" in up_joined:
            m_dm_plot = re.search(
                r"\b(\d{3,4}(?:\.\d{1,2})?)\s*\n\s*GROUND\s+FLOOR\s+AREA",
                joined,
                re.IGNORECASE,
            )
            if m_dm_plot:
                pv_dm = float(m_dm_plot.group(1))
                if 150.0 <= pv_dm <= 10000.0:
                    plot_cands.append((round(pv_dm, 2), src_tag + "_dm_cover"))
        for bucket, pat, lo, hi in _direct_patterns:
            for m in re.finditer(pat, joined, re.IGNORECASE):
                val = _parse_area_match(m.group(1), m.group(2))
                if lo <= val <= hi:
                    bucket.append((val, src_tag))

        # 3b. Per-sheet printed `AREA= 273.41 SQ.M` when sheet title clearly names a single floor plan
        _has_single_area = re.search(
            r"\bAREA\s*=\s*(\d+(?:\.\d{1,3})?)\s*(SQ\.?\s*M\.?2?|M\s*2|M²|SQM\.?)\b",
            joined,
            re.IGNORECASE,
        )
        if _has_single_area and "AREA CALCULATION" not in up_joined and "BUILT UP AREA SCHEDULE" not in up_joined:
            val = _parse_area_match(_has_single_area.group(1), _has_single_area.group(2))
            if re.search(r"\bGROUND\s+FLOOR\s+PLAN\b", up_joined) and not re.search(r"\b(?:FIRST|1ST)\s+FLOOR\s+PLAN\b", up_joined):
                if 60.0 <= val <= 1500.0:
                    gf_cands.append((val, src_tag))
            elif re.search(r"\b(?:FIRST|1ST)\s+FLOOR\s+PLAN\b", up_joined) and not re.search(r"\bGROUND\s+FLOOR\s+PLAN\b", up_joined):
                if 40.0 <= val <= 1500.0:
                    f1_cands.append((val, src_tag))
            elif re.search(r"\b(?:SECOND|2ND)\s+FLOOR\s+PLAN\b", up_joined) and not re.search(r"\bGROUND\s+FLOOR\s+PLAN\b", up_joined):
                if 10.0 <= val <= 1500.0:
                    f2_cands.append((val, src_tag))

        # 4. UAE Municipality Area Calculation / Built-Up Area Schedule sheet (block-level parsing)
        #    Handles both multi-section cards ("GROUND FLOOR ... TOTAL AREA 166.42 SQM | FIRST FLOOR ... TOTAL AREA 183.81 SQM")
        #    and columnar DM tables ("PLOT AREA | PROPOSED VILLA GROUND FLOOR | PROPOSED VILLA FIRST FLOOR | TOTAL AREA"
        #    followed by ordered SQ.M values).
        if re.search(r"\b(?:AREA\s+CALCULATION|BUILT[\s\-]*UP\s+AREA\s*(?:CALCULATION|SCHEDULE))\b", up_joined):
            # 4a. Multi-card schedule: split text into floor sections when "TOTAL AREA <num> SQM" appears per floor
            for flr_key, flr_re, bucket in (
                ("gf", r"\bGROUND\s+FLOOR(?:\s+VILLA)?\b", gf_cands),
                ("1f", r"\b(?:FIRST|1ST)\s+FLOOR(?:\s+VILLA)?\b", f1_cands),
                ("2f", r"\b(?:SECOND|2ND)\s+FLOOR(?:\s+VILLA)?\b", f2_cands),
            ):
                for m_flr in re.finditer(flr_re, joined, re.IGNORECASE):
                    # Look backward up to 220 chars OR forward up to 220 chars for "TOTAL AREA <num> SQM"
                    start = max(0, m_flr.start() - 220)
                    end = min(len(joined), m_flr.end() + 220)
                    # Check forward window first (stopping before the next floor heading or new schedule card)
                    fwd = joined[m_flr.end():end]
                    next_hdr = re.search(r"\b(?:GROUND|FIRST|1ST|SECOND|2ND|ROOF)\s+FLOOR\b|\bAREA\s+SCHEDULE\b|\bTOTAL\s+BUILT\s+UP\b", fwd, re.IGNORECASE)
                    if next_hdr:
                        fwd = fwd[:next_hdr.start()]
                    m_tot_fwd = re.search(
                        r"TOTAL\s+AREA\s*[:=\-]?\s*(?:\n\s*)?(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
                        r"(SQ\.?\s*M\.?2?|M\s*2|M²|SQM\.?)",
                        fwd,
                        re.IGNORECASE,
                    )
                    if m_tot_fwd:
                        v = _parse_area_match(m_tot_fwd.group(1), m_tot_fwd.group(2))
                        if 20.0 <= v <= 1500.0:
                            bucket.append((v, src_tag + "_card"))
                            continue
                    # Also check backward window ONLY when no "TOTAL BUILT UP" precedes it
                    bwd = joined[start:m_flr.start()]
                    prev_hdr = list(re.finditer(r"\b(?:GROUND|FIRST|1ST|SECOND|2ND|ROOF)\s+FLOOR\b|\bTOTAL\s+BUILT\s+UP\b", bwd, re.IGNORECASE))
                    if prev_hdr:
                        bwd = bwd[prev_hdr[-1].end():]
                    m_tot_bwd = list(re.finditer(
                        r"TOTAL\s+AREA\s*[:=\-]?\s*(?:\n\s*)?(\d{1,3}(?:,\d{3})*(?:\.\d{1,3})?|\d+(?:\.\d{1,3})?)\s*"
                        r"(SQ\.?\s*M\.?2?|M\s*2|M²|SQM\.?)",
                        bwd,
                        re.IGNORECASE,
                    ))
                    if m_tot_bwd:
                        v = _parse_area_match(m_tot_bwd[-1].group(1), m_tot_bwd[-1].group(2))
                        if 20.0 <= v <= 1500.0:
                            bucket.append((v, src_tag + "_card"))

            # 4b. Columnar DM Area Calculation table:
            #     Labels appear before a sequence of `XXX.XX SQ.M2` values (e.g. Plot, GF, 1F, Total).
            #     Only accept when arithmetic self-check passes: plot >= gf AND (gf + f1 ≈ total within 3%)!
            sqm_vals = [
                _parse_area_match(m.group(1), m.group(2))
                for m in _AREA_NUM_RE.finditer(joined)
                if not _is_sqft_unit(m.group(2))
            ]
            # Find ordered table labels
            if (
                len(sqm_vals) >= 4
                and re.search(r"\bPLOT\s+AREA\b", up_joined)
                and re.search(r"\bGROUND\s+FLOOR\b", up_joined)
                and re.search(r"\b(?:FIRST|1ST)\s+FLOOR\b", up_joined)
                and re.search(r"\bTOTAL\s+AREA\b", up_joined)
            ):
                # Look for contiguous 4-tuple (plot, gf, f1, total) where plot >= gf and abs((gf+f1) - total) <= 3%
                for idx in range(len(sqm_vals) - 3):
                    p_v, g_v, f1_v, t_v = sqm_vals[idx:idx + 4]
                    if (
                        200.0 <= p_v <= 10000.0
                        and 80.0 <= g_v <= p_v
                        and 60.0 <= f1_v <= p_v
                        and t_v > 0
                        and abs((g_v + f1_v) - t_v) / t_v <= 0.03
                    ):
                        plot_cands.append((p_v, src_tag + "_table"))
                        gf_cands.append((g_v, src_tag + "_table"))
                        f1_cands.append((f1_v, src_tag + "_table"))
                        break

        # 4c. Standard UAE "BUILT UP AREA SCHEDULE" (FLOOR | Sq.m | Sq.ft) where units sit in
        #     the column header and each floor row lists bare numbers: e.g.
        #     "01\nGROUND FLOOR\n233.44\n2512.00\n02\nFIRST FLOOR\n244.27\n2628.00\nTOTAL\n477.71"
        m_bua = re.search(r"BUILT[\s\-]*UP\s+AREA\s+SCHEDULE", joined, re.IGNORECASE)
        if m_bua:
            bua_seg = joined[m_bua.start():m_bua.start() + 600]
            if re.search(r"SQ\.?\s*M", bua_seg, re.IGNORECASE):
                def _bua_row(pat_lbl):
                    mm = re.search(
                        pat_lbl + r"\s*(?:\n\s*)?(\d{2,4}(?:\.\d{1,3})?)(?:\s*\n\s*(\d{3,5}(?:\.\d{1,3})?))?",
                        bua_seg,
                        re.IGNORECASE,
                    )
                    if not mm:
                        return None
                    v1 = float(mm.group(1))
                    v2 = float(mm.group(2)) if mm.group(2) else None
                    # Verify v1 is sqm (and if v2 exists, v2 ≈ v1 * 10.764 within 8%)
                    if v2 is not None and v1 > 0:
                        ratio = v2 / v1
                        if 9.8 <= ratio <= 11.6:
                            return round(v1, 2)
                        if 9.8 <= (v1 / max(v2, 1e-6)) <= 11.6:
                            return round(v2, 2)
                    return round(v1, 2) if 15.0 <= v1 <= 1500.0 else None

                b_gf = _bua_row(r"GROUND\s+FLOOR(?:\s+PLAN)?")
                b_f1 = _bua_row(r"(?:FIRST|1ST)\s+FLOOR(?:\s+PLAN)?")
                b_f2 = _bua_row(r"(?:SECOND|2ND)\s+FLOOR(?:\s+PLAN)?")
                b_tot = _bua_row(r"\bTOTAL\b")
                b_sum = (b_gf or 0.0) + (b_f1 or 0.0) + (b_f2 or 0.0)
                _arith_ok = (b_tot is None) or (b_tot > 0 and abs(b_sum - b_tot) / b_tot <= 0.05)
                if _arith_ok:
                    if b_gf and 60.0 <= b_gf <= 1500.0:
                        gf_cands.append((b_gf, src_tag + "_bua_sched"))
                    if b_f1 and 40.0 <= b_f1 <= 1500.0:
                        f1_cands.append((b_f1, src_tag + "_bua_sched"))
                    if b_f2 and 10.0 <= b_f2 <= 1500.0:
                        f2_cands.append((b_f2, src_tag + "_bua_sched"))

    # Parapet construction type detection from architectural sections/elevations
    _all_arch_up = "\n".join(pages_text or []).upper()
    _has_lw_block_parapet = bool(re.search(r"LIGHT\s*WEIGHT\s+BLOCK", _all_arch_up))
    _has_rc_coping_or_wall = bool(re.search(r"(?:COPING\s+BEAM|PARAPET\s+COPING|R\.?C\.?\s+PARAPET\s+WALL)", _all_arch_up))
    if _has_lw_block_parapet and not _has_rc_coping_or_wall:
        out["parapet_arch_hint"] = "block_only"

    if plot_cands:
        # Prefer the largest valid plot area candidate
        best_p = max(plot_cands, key=lambda x: x[0])
        out["plot_area"] = best_p[0]
        out["sources"]["plot_area"] = best_p[1]

    if gf_cands:
        # Prefer structured schedule cards/tables over loose text matches; filter against plot_area
        valid_gf = [c for c in gf_cands if not out.get("plot_area") or c[0] <= out["plot_area"] * 0.90]
        if valid_gf:
            sched_gf = [c for c in valid_gf if any(t in c[1] for t in ("_card", "_table", "_bua_sched"))]
            best_gf = (sched_gf[0] if sched_gf else max(valid_gf, key=lambda x: x[0]))
            out["gf_area"] = best_gf[0]
            out["sources"]["gf_area"] = best_gf[1]

    if f1_cands:
        valid_f1 = [c for c in f1_cands if not out.get("plot_area") or c[0] <= out["plot_area"] * 0.90]
        if valid_f1:
            sched_f1 = [c for c in valid_f1 if any(t in c[1] for t in ("_card", "_table", "_bua_sched"))]
            best_f1 = (sched_f1[0] if sched_f1 else max(valid_f1, key=lambda x: x[0]))
            out["f1_area"] = best_f1[0]
            out["sources"]["f1_area"] = best_f1[1]

    if f2_cands:
        valid_f2 = [c for c in f2_cands if not out.get("plot_area") or c[0] <= out["plot_area"] * 0.90]
        if valid_f2:
            best_f2 = min(valid_f2, key=lambda x: x[0]) if f2_ratio_pct is not None else max(valid_f2, key=lambda x: x[0])
            out["f2_area"] = best_f2[0]
            out["sources"]["f2_area"] = best_f2[1]
            if (f2_ratio_pct is not None and f2_ratio_pct < 25.0) or (
                out.get("gf_area") and best_f2[0] <= 45.0 and best_f2[0] < out["gf_area"] * 0.25
            ):
                out["f2_is_stair_room"] = True

    # Physical Site Conservation Invariant for Interlock & Landscape/Green areas:
    # A site's printed Interlock + Landscape/Green + GF Footprint CANNOT exceed Plot Area.
    # Rejects corrupt template copy-paste legends (e.g. interlock 459 + green 442 + gf 223 > plot 758).
    _pa_chk = out.get("plot_area") or 0.0
    _gf_chk = out.get("gf_area") or 0.0
    _max_open_site = (_pa_chk - _gf_chk) * 1.05 if (_pa_chk >= 120.0 and _gf_chk >= 60.0 and _pa_chk > _gf_chk) else 0.0

    _best_il_cand = None
    if interlock_cands:
        valid_il = [
            c for c in interlock_cands
            if (not _pa_chk or c[0] < _pa_chk)
            and (not _max_open_site or c[0] <= _max_open_site)
        ]
        if valid_il:
            _best_il_cand = max(valid_il, key=lambda x: x[0])

    _best_gr_cand = None
    if green_cands:
        valid_gr = [
            c for c in green_cands
            if (not _pa_chk or c[0] < _pa_chk)
            and (not _max_open_site or c[0] <= _max_open_site)
        ]
        if valid_gr:
            _best_gr_cand = max(valid_gr, key=lambda x: x[0])

    # Cross-check sum of interlock + green against open plot area (plot - gf)
    if _best_il_cand and _best_gr_cand and _pa_chk >= 120.0:
        _site_sum = _best_il_cand[0] + _best_gr_cand[0] + _gf_chk
        if _site_sum > _pa_chk * 1.12:
            # Contradictory copy-paste area legend -> reject both rather than poisoning interlock!
            _best_il_cand = None
            _best_gr_cand = None

    if _best_il_cand:
        out["interlock_area_m2"] = _best_il_cand[0]
        out["sources"]["interlock_area_m2"] = _best_il_cand[1]

    if _best_gr_cand:
        out["landscape_pool_area_m2"] = _best_gr_cand[0]
        out["sources"]["landscape_pool_area_m2"] = _best_gr_cand[1]

    return out


def extract_subgrade_from_all_structural_pages(str_pdf_paths: List[str]) -> Dict[str, Any]:
    """Scan ALL pages of structural PDF(s) — including General Structural Notes sheets
    normally marked `unknown` — for explicitly printed soil-report excavation/founding depths
    and sub-grade levels. Strictly ignores boundary-wall-only depth notes unless no main
    villa depth is found."""
    import fitz
    from workflow.structural_extractors import extract_subgrade_from_pdf_text

    main_found: Dict[str, Any] = {}
    bw_fallback: Dict[str, Any] = {}
    roof_ssl_cands: set = set()

    for pdf_path in str_pdf_paths or []:
        if not pdf_path or not os.path.exists(pdf_path):
            continue
        try:
            with fitz.open(pdf_path) as doc:
                for i in range(len(doc)):
                    txt = (doc[i].get_text("text") or "").strip()
                    if not txt or len(txt) < 20:
                        continue
                    up = txt.upper()
                    is_bw_sheet = bool(re.search(
                        r"\b(?:BOUNDARY\s+WALL\s+(?:LAYOUT|DETAIL|FOUNDATION)|"
                        r"TYPICAL\s+IN\s+BOUNDARY\s+WALL|COMPOUND\s*WALL\s+(?:STRUCTURAL|LAYOUT))\b",
                        up,
                    ))
                    if not is_bw_sheet and "ROOF" in up and any(t in up for t in ("SLAB", "LAYOUT", "BEAM", "PARAPET", "S.S.L", "T.O.S")):
                        for m_lvl in re.finditer(r"\+\s*(\d{1,2}\.\d{2,3})\b", txt):
                            try:
                                _lv = float(m_lvl.group(1))
                                if 5.0 <= _lv <= 20.0:
                                    roof_ssl_cands.add(round(_lv, 3))
                            except ValueError:
                                pass
                    target = bw_fallback if is_bw_sheet else main_found
                    rx = extract_subgrade_from_pdf_text(txt)
                    for k, v in rx.items():
                        if v is None or k in target:
                            continue
                        # Guard against spurious NGL/FFL numbers on general notes sheets
                        if k == "ngl_m" and abs(float(v)) > 0.60:
                            continue
                        if k == "ffl_m" and not (0.10 <= float(v) <= 1.80):
                            continue
                        target[k] = v
                    # Also check explicit soil-report depth phrasing (e.g. "A DEPTH= 1.00m DESCRIBED IN THE SOIL REPORT")
                    if "excavation_depth" not in target:
                        for m in _SOIL_DEPTH_RE.finditer(txt):
                            try:
                                val = float(m.group(1))
                            except ValueError:
                                continue
                            u = (m.group(2) or "m").lower()
                            if u == "mm":
                                val /= 1000.0
                            elif u == "cm":
                                val /= 100.0
                            if 0.6 <= val <= 4.5:
                                target["excavation_depth"] = round(val, 2)
                                break
        except Exception:
            pass
        finally:
            gc.collect()

    # Merge main villa findings first, falling back to boundary-wall only if nothing else exists
    merged = dict(main_found)
    for k, v in bw_fallback.items():
        if k not in merged and k != "excavation_depth":
            merged[k] = v
    if roof_ssl_cands:
        merged["roof_ssl_candidates_m"] = sorted(roof_ssl_cands)
    return merged


def extract_areas_from_arch_pdfs(arch_pdf_paths: List[str]) -> Dict[str, Any]:
    """Convenience wrapper that streams text page-by-page from architectural PDF(s)."""
    import fitz

    texts: List[str] = []
    for pdf_path in arch_pdf_paths or []:
        if not pdf_path or not os.path.exists(pdf_path):
            continue
        try:
            with fitz.open(pdf_path) as doc:
                for i in range(len(doc)):
                    texts.append((doc[i].get_text("text") or "").strip())
        except Exception:
            pass
        finally:
            gc.collect()
    return extract_areas_from_arch_text(texts)
