"""Cross-Sheet AI Auditor (<2MB RAM, 1 text-only Thinking call).

Reviews ALL extracted sheets & reconstructed project parameters together as one
coherent UAE villa model to catch cross-sheet contradictions (e.g. gf_area vs
footprint bbox, column count vs footing count, door count vs room count, zero-size
windows, missing roof columns, or suspicious tie-beam/slab ratios).

STRICT NO-SILENT-GUESSING RULE:
- This auditor NEVER invents, estimates, or silently overwrites ANY quantity.
- Its ONLY allowed outputs are structured `audit_flags`:
    1. Triggering a Targeted Re-Zoom Retry on the exact source drawing sheet, AND/OR
    2. Surfacing a clear yellow `field_warnings` transparency flag on Step 4 (Confirm).
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List

_ALLOWED_REZOOM_TYPES = {
    "foundations",
    "tie_beam",
    "column_schedule",
    "upper_columns",
    "column_layout",
    "ground_columns",
    "columns_1f",
    "columns_2f",
    "columns_roof",
    "slab_1st",
    "slab_2nd",
    "roof_slab",
    "beam_slab_schedule",
    "ground_floor_plan",
    "first_floor_plan",
    "second_floor_plan",
    "roof_floor_plan",
    "schedules",
    "door_schedule",
    "window_schedule",
    "setting_out",
    "elevations",
}


def _build_compact_audit_summary(confirmed: dict, extraction_results: dict) -> dict:
    """Build a compact (<15KB) text-only engineering summary of the entire villa project."""
    scheds = confirmed.get("schedules") or {}
    footings = (scheds.get("foundation") or {}).get("footings") or []
    cols = (scheds.get("column_schedule") or {}).get("columns") or []
    openings = confirmed.get("openings") or {}
    floors = confirmed.get("floors") or {}
    walls = confirmed.get("walls") or {}

    extracted_types = sorted({
        str(v.get("drawing_type") or v.get("detected_type") or "")
        for v in (extraction_results or {}).values()
        if isinstance(v, dict) and v.get("_ok")
    })
    failed_types = sorted({
        str(v.get("drawing_type") or v.get("detected_type") or "")
        for v in (extraction_results or {}).values()
        if isinstance(v, dict) and v.get("_ok") is False
    })

    # Count total rooms extracted on floor plans
    total_rooms = 0
    for v in (extraction_results or {}).values():
        if isinstance(v, dict) and v.get("_ok") and isinstance(v.get("rooms"), list):
            total_rooms += len(v["rooms"])

    return {
        "extracted_sheet_types": extracted_types,
        "failed_sheet_types": failed_types,
        "footprint": {
            "longest_length_m": confirmed.get("longest_length"),
            "longest_width_m": confirmed.get("longest_width"),
            "plot_area_m2": confirmed.get("plot_area"),
            "gf_area_m2": confirmed.get("gf_area"),
            "ext_perimeter_m": confirmed.get("ext_perimeter"),
            "roof_slab_area_m2": confirmed.get("roof_slab_area"),
            "roof_perimeter_m": confirmed.get("roof_perimeter"),
            "total_villa_height_m": confirmed.get("total_villa_height"),
            "parapet_height_m": confirmed.get("parapet_height"),
            "compound_length_m": confirmed.get("compound_length"),
            "excavation_depth_m": confirmed.get("excavation_depth"),
            "neck_column_height_m": confirmed.get("neck_column_height"),
            "solid_block_height_m": confirmed.get("solid_block_height"),
        },
        "floors": {
            fk: {
                "area_m2": f.get("area"),
                "wet_area_m2": f.get("wet_area"),
                "balcony_area_m2": f.get("balcony_area"),
                "is_stair_room": f.get("is_stair_room", False),
            }
            for fk, f in floors.items()
            if isinstance(f, dict)
        },
        "walls": walls,
        "footings_summary": {
            "types": len(footings),
            "total_count": sum(int(f.get("count") or 0) for f in footings),
        },
        "columns_summary": {
            "types": len(cols),
            "roof_column_count": sum(int(c.get("count_roof") or 0) for c in cols),
            "sample": cols[:8],
        },
        "tie_beam": {
            "tb_total_length_m": (scheds.get("tie_beam") or {}).get("tb_total_length"),
            "tb_width_m": (scheds.get("tie_beam") or {}).get("tb_width"),
            "tb_depth_m": (scheds.get("tie_beam") or {}).get("tb_depth"),
        },
        "openings": {
            "door_count": (openings.get("totals") or {}).get("door_count"),
            "door_types": len(openings.get("doors") or []),
            "window_area_m2": (openings.get("totals") or {}).get("window_area"),
            "window_types": len(openings.get("windows") or []),
            "zero_size_marks": openings.get("_zero_size_marks") or [],
            "total_rooms_on_plans": total_rooms,
        },
        "existing_sources": confirmed.get("sources") or {},
    }


def run_cross_sheet_audit(
    confirmed: dict,
    extraction_results: dict,
    max_seconds: float = 55.0,
) -> Dict[str, Any]:
    """Run 1 text-only Senior QS cross-sheet consistency audit using Gemini 2.5 Flash Thinking.

    NEVER modifies quantities directly; returns structured `audit_flags` only.
    """
    from utils.key_manager import get_key_manager, build_thinking_config, is_zero_quota_error

    mgr = get_key_manager()
    if mgr.key_count() == 0:
        return {"_ok": False, "audit_flags": [], "reason": "no_keys"}

    summary = _build_compact_audit_summary(confirmed, extraction_results)
    prompt = (
        "You are a Senior UAE Quantity Surveyor (QS) auditing the cross-sheet consistency of an extracted villa takeoff.\n"
        "STRICT RULES:\n"
        "1. NEVER invent, guess, or fabricate replacement numbers.\n"
        "2. Inspect the JSON project summary below for REAL engineering contradictions ONLY, such as:\n"
        "   - gf_area vs footprint (longest_length * longest_width) or vs upper floor areas\n"
        "   - column counts vs footing counts (e.g. every column type = 1 on a full villa, or 0 columns on GF/1F)\n"
        "   - door_count way below room count (e.g. <= 5 doors on a 15-room villa)\n"
        "   - window_area unrealistically tiny (< 10 m²) or huge (> 45% of facade), or zero-size window marks\n"
        "   - missing excavation_depth / tie_beam length / compound_length contradiction\n"
        "   - roof_slab_area severely mismatched with floor footprint\n"
        "3. Return AT MOST 4 highest-impact flags. If everything looks consistent, return an empty list [].\n"
        "4. Set should_rezoom=true ONLY if re-zooming a specific extracted sheet from `extracted_sheet_types` could read a real printed value more accurately.\n\n"
        "Reply ONLY with valid JSON:\n"
        '{"audit_flags": [{"field": "gf_area|door_count|window_area|column_schedule|foundations|tie_beam|roof_slab_area|compound_length|excavation_depth", '
        '"drawing_type": "<one of extracted_sheet_types or empty>", '
        '"reason": "<concise 1-sentence engineering contradiction>", '
        '"should_rezoom": true}]}\n\n'
        f"PROJECT SUMMARY:\n{json.dumps(summary, ensure_ascii=False)}"
    )

    try:
        from google import genai
    except Exception:
        return {"_ok": False, "audit_flags": [], "reason": "genai_unavailable"}

    t_deadline = time.monotonic() + max_seconds
    attempts = 0
    zero_skips = 0

    while attempts < 4 and zero_skips < 12 and time.monotonic() < t_deadline:
        try:
            api_key, model = mgr.get_key_and_model(tier="strong")
        except TypeError:
            api_key, model = mgr.get_key_and_model()
        if not api_key or api_key == "NO_API_KEY_FOUND":
            api_key, model = mgr.get_key_and_model()
        if not api_key or api_key == "NO_API_KEY_FOUND":
            break
        try:
            client = genai.Client(api_key=api_key, http_options={"timeout": 30.0})
            think_cfg = build_thinking_config(model, budget=1536)
            call_kwargs: Dict[str, Any] = {"model": model, "contents": prompt}
            if think_cfg is not None:
                call_kwargs["config"] = think_cfg
            try:
                resp = client.models.generate_content(**call_kwargs)
            except Exception as cfg_err:
                err_s = str(cfg_err).lower()
                if think_cfg is not None and any(tok in err_s for tok in ("thinking", "400", "invalid_argument", "unknown name")):
                    call_kwargs.pop("config", None)
                    resp = client.models.generate_content(**call_kwargs)
                else:
                    raise

            if hasattr(mgr, "mark_success"):
                try:
                    mgr.mark_success(model, key=api_key)
                except TypeError:
                    mgr.mark_success(model)
            raw = re.sub(r"```json|```", "", resp.text or "").strip()
            m_json = re.search(r"\{.*\}", raw, re.DOTALL)
            parsed = json.loads(m_json.group(0) if m_json else raw)
            raw_flags = parsed.get("audit_flags") or []
            clean_flags: List[Dict[str, Any]] = []
            for fl in raw_flags[:4]:
                if not isinstance(fl, dict):
                    continue
                fld = str(fl.get("field") or "").strip()
                rsn = str(fl.get("reason") or "").strip()
                dt = str(fl.get("drawing_type") or "").strip()
                if not fld or not rsn:
                    continue
                clean_flags.append({
                    "field": fld,
                    "drawing_type": dt if dt in _ALLOWED_REZOOM_TYPES else "",
                    "reason": rsn[:220],
                    "should_rezoom": bool(fl.get("should_rezoom")) and (dt in _ALLOWED_REZOOM_TYPES),
                })
            return {"_ok": True, "audit_flags": clean_flags, "model": model}
        except Exception as exc:
            err = str(exc)
            low = err.lower()
            print(f"[CrossSheetAuditor err] model={model} key=...{str(api_key)[-6:]} err={err[:300]}")
            if "400" in low or "invalid_argument" in low:
                # NEVER cool down a healthy key on a 400 payload error
                attempts += 1
                continue
            if "404" in low or "not found" in low:
                if hasattr(mgr, "mark_model_unavailable"):
                    mgr.mark_model_unavailable(model, key=api_key)
                zero_skips += 1
                continue
            if is_zero_quota_error(err):
                if hasattr(mgr, "mark_zero_quota"):
                    mgr.mark_zero_quota(api_key, model)
                zero_skips += 1
                continue
            if any(k in low for k in ("429", "503", "unavailable", "resource_exhausted", "overloaded", "quota")):
                try:
                    mgr.mark_rate_limited(api_key, model, err_text=err)
                except TypeError:
                    mgr.mark_rate_limited(api_key, model)
            attempts += 1
            time.sleep(0.5)

    return {"_ok": False, "audit_flags": [], "reason": "timeout_or_quota"}
