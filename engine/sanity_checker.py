"""
Sanity Checker for QTO Engine
Validates extracted project data against typical engineering and geometric ranges.
"""
from typing import List, Dict, Any

# ── Sanity-check ranges (UAE villa typical) ───────────────────────────────────
SANITY = {
    "plot_area":           (200,  5000),    # m²
    "gf_area":             (100,  1500),    # m²
    "external_perimeter":  (30,   250),     # m
    "total_villa_height":  (4,    20),      # m
    "footing_depth_mm":    (300,  1000),
    "footing_long_mm":     (600,  6000),
    "tie_beam_width_mm":   (150,  500),
    "tie_beam_depth_mm":   (400,  800),
    "column_width_mm":     (150,  600),
    "column_depth_mm":     (200,  1000),
    "slab_thickness_mm":   (150,  350),
    "beam_width_mm":       (150,  600),
    "beam_depth_mm":       (300,  900),
    "foundation_total_m3": (20,   200),
    "wall_to_area_ratio":  (0.3,  5.0),     # internal walls m per floor m²
}

def _in_range(val, key: str, bounds: Dict[str, Any]) -> bool:
    """Check val against bounds[key]=(lo,hi)."""
    if val is None:
        return True
    try:
        val = float(val)
        lo, hi = bounds[key]
        return lo <= val <= hi
    except Exception:
        return True

def sanity_check(data: Dict[str, Any], custom_bounds: Dict[str, Any] = None) -> List[str]:
    """Return list of warnings; empty list = all OK."""
    bounds = dict(SANITY)
    if custom_bounds:
        bounds.update(custom_bounds)
        
    warns = []

    # ── Base dimensions ───────────────────────────────────────────────────────
    for k in ("plot_area", "gf_area", "external_perimeter", "total_villa_height"):
        v = data.get(k)
        if v is not None and not _in_range(v, k, bounds):
            lo, hi = bounds[k]
            warns.append(f"{k} = {v} is outside typical range ({lo}-{hi})")

    # ── Physical plot_area vs gf_area check ───────────────────────────────────
    pa = data.get("plot_area")
    ga = data.get("gf_area")
    if pa and ga:
        try:
            if float(pa) > 0 and float(ga) > float(pa):
                warns.append(
                    f"[CRITICAL] gf_area ({float(ga):.1f} m²) exceeds plot_area ({float(pa):.1f} m²) — "
                    f"impossible for a villa footprint; verify Ground Floor area and Plot area."
                )
        except Exception:
            pass

    # ── Roof slab area vs main floor area (stair-room / upper-roof check) ─────
    rs_a = data.get("roof_slab_area")
    if rs_a and ga:
        try:
            f1_a = float((data.get("floors") or {}).get("1f", {}).get("area") or 0)
            s1_a = float((data.get("schedules") or {}).get("slab_1st", {}).get("slab_area") or 0)
            main_a = max(float(ga), f1_a, s1_a)
            if main_a >= 100.0 and 0 < float(rs_a) < (main_a * 0.40):
                warns.append(
                    f"[WARNING] roof_slab_area ({float(rs_a):.1f} m²) is < 40% of main floor area ({main_a:.1f} m²) — "
                    f"may have extracted only the stair-room / upper-roof slab; verify main roof slab area."
                )
        except Exception:
            pass

    # ── Bbox vs gf_area cross-check ───────────────────────────────────────────
    ll = data.get("longest_length")
    lw = data.get("longest_width")
    if ll and lw and ga:
        try:
            ratio = float(ga) / (float(ll) * float(lw))
            if ratio < 0.5 or ratio > 1.05:
                warns.append(
                    f"gf_area/bbox ratio = {ratio:.2f} (expected 0.5-1.05) — "
                    f"likely a mis-read of one of: gf_area, longest_length, longest_width"
                )
        except Exception:
            pass

    # ── Foundations ──────────────────────────────────────────────────────────
    footings = data.get("schedules", {}).get("foundation", {}).get("footings", [])
    if not footings:
        warns.append("No footings extracted — check foundation schedule")
    else:
        def _f_m(val, mm_fallback, plan_side=True):
            v = float(val or 0)
            if v <= 0 and mm_fallback:
                v = float(mm_fallback or 0) / 1000.0
            if v <= 0:
                return 0.0
            if plan_side:
                if v > 600: return v / 1000.0
                if v >= 60: return v / 100.0
            else:
                if v > 150: return v / 1000.0
                if v >= 15: return v / 100.0
            return v

        try:
            total_v = sum(
                _f_m(f.get("length") or f.get("length_m"), f.get("long_mm") or f.get("length_mm"), True)
                * _f_m(f.get("width") or f.get("width_m"), f.get("short_mm") or f.get("width_mm"), True)
                * _f_m(f.get("depth") or f.get("depth_m"), f.get("depth_mm"), False)
                * int(f.get("count", 0) or 0)
                for f in footings
            )
            if not _in_range(total_v, "foundation_total_m3", bounds):
                lo, hi = bounds["foundation_total_m3"]
                warns.append(f"foundation total volume {total_v:.1f} m³ outside {lo}-{hi}")
        except Exception:
            pass
            
        for f in footings:
            try:
                d_mm = f.get("depth_mm")
                if not d_mm and (f.get("depth") or f.get("depth_m")):
                    d_mm = round(_f_m(f.get("depth") or f.get("depth_m"), 0, False) * 1000.0, 1)
                l_mm = f.get("long_mm")
                if not l_mm and (f.get("length") or f.get("length_m")):
                    l_mm = round(_f_m(f.get("length") or f.get("length_m"), 0, True) * 1000.0, 1)
                lbl = f.get("mark") or f.get("type") or "F?"
                if d_mm and not _in_range(d_mm, "footing_depth_mm", bounds):
                    lo, hi = bounds["footing_depth_mm"]
                    warns.append(f"Footing {lbl}: depth={d_mm}mm outside {lo}-{hi}")
                if l_mm and not _in_range(l_mm, "footing_long_mm", bounds):
                    lo, hi = bounds["footing_long_mm"]
                    warns.append(f"Footing {lbl}: long={l_mm}mm outside {lo}-{hi}")
                if not f.get("count"):
                    warns.append(f"Footing {lbl}: count missing or zero")
            except Exception:
                pass

    # ── Tie beams ─────────────────────────────────────────────────────────────
    tbs = data.get("schedules", {}).get("tie_beam", {}).get("tie_beams", [])
    for t in tbs:
        try:
            if t.get("width_mm") and not _in_range(t["width_mm"], "tie_beam_width_mm", bounds):
                lo, hi = bounds["tie_beam_width_mm"]
                warns.append(f"TB {t.get('type')}: width={t['width_mm']}mm outside {lo}-{hi}")
            if t.get("depth_mm") and not _in_range(t["depth_mm"], "tie_beam_depth_mm", bounds):
                lo, hi = bounds["tie_beam_depth_mm"]
                warns.append(f"TB {t.get('type')}: depth={t['depth_mm']}mm outside {lo}-{hi}")
        except Exception:
            pass

    # ── Columns ───────────────────────────────────────────────────────────────
    cols = data.get("schedules", {}).get("column_schedule", {}).get("columns", [])
    for c in cols:
        try:
            if c.get("width_mm") and not _in_range(c["width_mm"], "column_width_mm", bounds):
                lo, hi = bounds["column_width_mm"]
                warns.append(f"Column {c.get('mark')}: width={c['width_mm']}mm outside {lo}-{hi}")
            if c.get("depth_mm") and not _in_range(c["depth_mm"], "column_depth_mm", bounds):
                lo, hi = bounds["column_depth_mm"]
                warns.append(f"Column {c.get('mark')}: depth={c['depth_mm']}mm outside {lo}-{hi}")
        except Exception:
            pass

    # ── Slab beams (all floors) ───────────────────────────────────────────────
    for slab_key in ("slab_1st", "slab_2nd", "roof_slab"):
        slab = data.get("schedules", {}).get(slab_key, {})
        try:
            st = slab.get("slab_thickness_mm")
            if st and not _in_range(st, "slab_thickness_mm", bounds):
                lo, hi = bounds["slab_thickness_mm"]
                warns.append(f"{slab_key}: slab_thickness={st}mm outside {lo}-{hi}")
            for b in slab.get("beams", []):
                if b.get("width_mm") and not _in_range(b["width_mm"], "beam_width_mm", bounds):
                    lo, hi = bounds["beam_width_mm"]
                    warns.append(f"{slab_key} {b.get('mark')}: width={b['width_mm']}mm outside {lo}-{hi}")
                if b.get("depth_mm") and not _in_range(b["depth_mm"], "beam_depth_mm", bounds):
                    lo, hi = bounds["beam_depth_mm"]
                    warns.append(f"{slab_key} {b.get('mark')}: depth={b['depth_mm']}mm outside {lo}-{hi}")
        except Exception:
            pass

    # ── Openings ──────────────────────────────────────────────────────────────
    op_tot = data.get("openings", {}).get("totals", {})
    if int(op_tot.get("door_count", 0) or 0) == 0:
        warns.append("[CRITICAL] No doors extracted. Review Door Schedule.")
    
    win_count = int(op_tot.get("window_count", 0) or 0)
    win_area = float(op_tot.get("window_area", 0) or 0)
    if win_count == 0 and win_area == 0:
        warns.append("[CRITICAL] Zero windows extracted! Please review the Window Schedule or Floor Plans.")
        
    # ── Identical Floors ──────────────────────────────────────────────────────
    floors = data.get("floors", {})
    gf = floors.get("gf", {})
    f1 = floors.get("1f", {})
    if gf and f1:
        gf_wall = float(gf.get("wall_internal") or 0)
        f1_wall = float(f1.get("wall_internal") or 0)
        gf_per = float(gf.get("ext_perimeter") or 0)
        f1_per = float(f1.get("ext_perimeter") or 0)
        if gf_wall > 0 and gf_wall == f1_wall and gf_per == f1_per:
            warns.append("[WARNING] First Floor blockwork and perimeter are exactly identical to Ground Floor. Likely a misclassification or duplication error.")
            
    # ── Roof Beams ────────────────────────────────────────────────────────────
    roof_slab = data.get("schedules", {}).get("roof_slab", {})
    if roof_slab and float(roof_slab.get("slab_thickness_mm", 0) or 0) > 0:
        if not roof_slab.get("beams") and not roof_slab.get("_beams_estimated"):
            warns.append("[WARNING] Roof slab detected, but no roof beams found. Are you missing a roof framing plan?")

    # ── Cross-floor internal-wall ratio ───────────────────────────────────────
    # An upper floor with far MORE internal wall than the ground floor is almost
    # always an extraction error (the "2nd floor = 3× ground" bug).
    walls = data.get("walls", {})
    gf_iw = float((walls.get("gf") or {}).get("internal_total_m") or 0)
    if gf_iw > 0:
        for fk, label in (("1f", "First"), ("2f", "Second")):
            fiw = float((walls.get(fk) or {}).get("internal_total_m") or 0)
            if fiw > gf_iw * 1.5:
                warns.append(
                    f"[CRITICAL] {label}-floor internal walls ({fiw:.0f}m) exceed 1.5× the "
                    f"ground floor ({gf_iw:.0f}m) — likely an over-read. Auto-capped; please verify."
                )

    return warns
