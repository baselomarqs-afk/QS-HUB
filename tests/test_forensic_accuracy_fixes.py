"""Focused regression tests for the 6 forensic accuracy & honesty fixes:
1. vector_arch_measure dual-gate rejection when scale is unverified or perimeter/walls diverge.
2. Two-tier KeyManager strong-model-first routing on quantity pages + per-key 404 isolation.
3. Deterministic sub-grade depth computation from FFL/NGL/Tie-Beam/Footing/PCC levels + NO silent 1.25/1.0 fabrication.
4. Window hard invariant (window_count > 0 never silently emits verified 0.0 m²).
5. Beam (floor, normalized_mark) deduplication & UAE wet-room/balcony abbreviation parsing.
6. Elevation vs setting_out vs MEP/furniture vs sections auto-classification.
7. Step 4 confirm bug fix: untouched None fields NEVER get stamped "User Verified".
"""
import asyncio
import json

from utils.key_manager import KeyManager, STRONG_MODELS, LITE_MODELS, is_lite_model
from workflow.vector_arch_measure import should_accept_vector_walls
from workflow.structural_extractors import compute_subgrade_depths_from_levels
from workflow.step2_classify import _classify_single
from api.routers.data_review import reconstruct_project_inputs
from engine.project_boq_bridge import _slab_beams, build_inputs


def test_vector_arch_measure_rejects_unverified_or_divergent_overrides():
    # 1. Scale not verified against >= 2 printed dimensions -> REJECT
    ok, reason = should_accept_vector_walls(
        {
            "math_ext_perimeter_m": 58.0,
            "math_int_walls_20cm_m": 60.0,
            "math_int_walls_10cm_m": 15.0,
            "scale_verified": False,
            "verified_dim_matches": 1,
        },
        ai_ext_perimeter=56.2,
        ai_int_total=70.0,
    )
    assert ok is False
    assert reason == "scale_unverified"

    # 2. Vector perimeter diverges > ±15% (the exact 142.8m vs 56.2m regression!) -> REJECT
    ok, reason = should_accept_vector_walls(
        {
            "math_ext_perimeter_m": 142.8,
            "math_int_walls_20cm_m": 245.9,
            "math_int_walls_10cm_m": 10.0,
            "scale_verified": True,
            "verified_dim_matches": 5,
        },
        ai_ext_perimeter=56.2,
        ai_int_total=66.6,
    )
    assert ok is False
    assert reason.startswith("perimeter_mismatch")

    # 3. Vector perimeter agrees within ±15% BUT internal wall total is > 1.5x AI -> REJECT
    ok, reason = should_accept_vector_walls(
        {
            "math_ext_perimeter_m": 59.0,
            "math_int_walls_20cm_m": 140.0,
            "math_int_walls_10cm_m": 20.0,
            "scale_verified": True,
            "verified_dim_matches": 4,
        },
        ai_ext_perimeter=56.2,
        ai_int_total=66.6,
    )
    assert ok is False
    assert reason.startswith("internal_wall_mismatch")

    # 4. BOTH gates pass (verified scale >=2 dims, perimeter within ±15%, walls within 0.5x–1.5x) -> ACCEPT
    ok, reason = should_accept_vector_walls(
        {
            "math_ext_perimeter_m": 58.0,
            "math_int_walls_20cm_m": 55.0,
            "math_int_walls_10cm_m": 15.0,
            "scale_verified": True,
            "verified_dim_matches": 3,
        },
        ai_ext_perimeter=56.2,
        ai_int_total=66.6,
    )
    assert ok is True
    assert reason == "verified"


def test_two_tier_strong_model_routing_and_per_key_404_isolation():
    mgr = KeyManager(["key_a", "key_b"])

    # Strong tier must ONLY serve STRONG_MODELS (never any LITE_MODELS) across all healthy keys
    served = [mgr.get_key_and_model(tier="strong") for _ in range(len(STRONG_MODELS) * 2)]
    assert all(m in STRONG_MODELS for _, m in served)
    assert all(not is_lite_model(m) for _, m in served)

    # Mark key_a rate-limited on gemini-2.5-flash; strong tier must immediately serve key_b on strong models
    mgr.mark_rate_limited("key_a", "gemini-2.5-flash")
    k, m = mgr.get_key_and_model(tier="strong")
    assert m in STRONG_MODELS
    assert not (k == "key_a" and m == "gemini-2.5-flash")

    # Per-key 404 isolation: key_b succeeds on gemini-2.5-flash -> 404 on key_a MUST NOT ban gemini-2.5-flash globally
    mgr.mark_success("gemini-2.5-flash", key="key_b")
    mgr.mark_model_unavailable("gemini-2.5-flash", key="key_a")
    assert mgr._usage[("key_a", "gemini-2.5-flash")]["permanent"] is True
    assert mgr._usage[("key_b", "gemini-2.5-flash")]["permanent"] is False

    # Classification tier still allows lite fallback when all strong combos are temporarily rate-limited
    for sm in STRONG_MODELS:
        mgr.mark_rate_limited("key_a", sm)
        mgr.mark_rate_limited("key_b", sm)
    k_s, _ = mgr.get_key_and_model(tier="strong")
    assert k_s is None
    assert mgr.has_recoverable_strong() is True

    k_cls, m_cls = mgr.get_key_and_model(tier="classify")
    assert k_cls in ("key_a", "key_b")
    assert m_cls in LITE_MODELS


def test_deterministic_subgrade_depths_from_levels_and_no_silent_defaults():
    # 1. Computed purely from printed structural section levels
    res = compute_subgrade_depths_from_levels({
        "ffl_m": 0.60,
        "ngl_m": 0.00,
        "top_of_tie_beam_m": 0.45,
        "bottom_of_tie_beam_m": -0.15,
        "top_of_footing_m": -1.45,
        "bottom_of_footing_m": -1.95,
        "bottom_of_pcc_m": -2.05,
    })
    assert res["excavation_depth"] == 2.05
    # Clear structural neck column height: BottomTB (-0.15) - TopFtg (-1.45) = 1.30m (no TB junction double-count)
    # Sub-grade solid blockwork sits from BottomTB (-0.15) to effective perimeter bedding 0.46*TopFtg + 0.54*TopPCC (-1.72) = 1.57m
    assert res["neck_column_height"] == 1.30
    assert res["solid_block_height"] == 1.53

    # 2. Missing levels -> returns empty dict (NO silent 1.25 / 1.0 fabrication!)
    assert compute_subgrade_depths_from_levels({}) == {}

    # 3. End-to-end reconstruct_project_inputs leaves missing sub-grade depths as None + needs_confirmation=True
    state = {
        "extraction_results": {
            "str_p1_foundations": {
                "_ok": True,
                "drawing_type": "foundations",
                "longest_length": 16.0,
                "longest_width": 12.0,
                "footings": [{"mark": "F1", "length": 2.0, "width": 2.0, "depth": 0.5, "count": 10}],
            }
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]
    for fld in ("excavation_depth", "neck_column_height", "solid_block_height"):
        assert cad[fld] is None
        assert cad["sources"][fld] == "missing"
        assert cad["field_meta"][fld]["needs_confirmation"] is True
        assert fld in cad["field_warnings"]

    # And build_inputs reports them in needs_input instead of silently injecting 1.25 / 1.0
    base, _flrs, meta = build_inputs(cad)
    assert base["excavation_depth"] == 0.0
    assert base["neck_column_height"] == 0.0
    assert base["solid_block_height"] == 0.0
    joined_needs = " | ".join(meta["needs_input"])
    assert "excavation_depth" in joined_needs
    assert "neck_column_height" in joined_needs
    assert "solid_block_height" in joined_needs


def test_window_hard_invariant_and_low_confidence_model_warning():
    state = {
        "extraction_results": {
            "arch_p1_schedules": {
                "_ok": True,
                "drawing_type": "schedules",
                "model_used": "gemini-3.1-flash-lite",
                "low_confidence_model": True,
                "windows": [
                    {"mark": "W1", "width_mm": 0, "height_mm": 0, "count": 14},
                    {"mark": "W2", "width_mm": 0, "height_mm": 0, "count": 10},
                ],
                "doors": [{"mark": "D1", "width_mm": 1000, "height_mm": 2200, "count": 12}],
            }
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]
    assert cad["openings"]["totals"]["window_count"] == 24
    assert cad["openings"]["totals"]["window_area"] == 0.0
    assert cad["sources"]["window_area"] == "missing"
    assert cad["field_meta"]["window_area"]["needs_confirmation"] is True
    assert "24 windows" in cad["field_warnings"]["window_area"]
    assert "low_confidence_model" in cad["field_warnings"]


def test_beam_dedup_by_floor_and_normalized_mark_plus_uae_wet_abbreviations():
    # Beams with duplicate mark formats ("B-1" vs "B1" vs "b 01") across companion sheets must deduplicate!
    state = {
        "extraction_results": {
            "str_p1_slab_1st_a": {
                "_ok": True,
                "drawing_type": "slab_1st",
                "slab_area": 180.0,
                "slab_thickness": 0.25,
                "beams": [
                    {"mark": "B-01", "width": 0.20, "depth": 0.60, "length": 28.0, "count": 1},
                    {"mark": "B2", "width": 0.20, "depth": 0.50, "length": 15.0, "count": 1},
                ],
            },
            "str_p2_slab_1st_b": {
                "_ok": True,
                "drawing_type": "slab_1st",
                "slab_area": 180.0,
                "slab_thickness": 0.25,
                "beams": [
                    {"mark": "B1", "width": 0.20, "depth": 0.60, "length": 28.0, "count": 1},
                ],
            },
            "arch_p1_gf": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 190.0,
                "ext_perimeter": 58.0,
                "rooms": [
                    {"name": "M.BATH", "length_m": 3.0, "width_m": 2.5},
                    {"name": "TOIL.", "length_m": 2.0, "width_m": 1.5},
                    {"name": "P.R", "length_m": 2.0, "width_m": 1.5},
                    {"name": "KITCH.", "length_m": 4.0, "width_m": 3.5},
                    {"name": "LAUND.", "length_m": 2.0, "width_m": 2.0},
                    {"name": "UTILITY", "length_m": 2.0, "width_m": 1.5},
                    {"name": "OPEN TERRACE", "length_m": 5.0, "width_m": 2.0},
                    {"name": "BALC.", "length_m": 3.0, "width_m": 1.5},
                ],
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]

    # Only 2 unique beam marks (B1, B2) — NEVER double-counted!
    beams_1f, _est = _slab_beams(cad, "slab_1f", 180.0)
    assert len(beams_1f) == 2
    assert sum(b["length_m"] * b["count"] for b in beams_1f) == 43.0

    # All 6 UAE wet abbreviations summed: 7.5 + 3.0 + 3.0 + 14.0 + 4.0 + 3.0 = 34.5 m²
    assert cad["floors"]["gf"]["wet_area"] == 34.5
    # Both terrace + balc summed: 10.0 + 4.5 = 14.5 m²
    assert cad["floors"]["gf"]["balcony_area"] == 14.5


def test_classification_elevations_vs_setting_out_vs_mep_vs_sections():
    # Exterior elevation mentioning GATE LEVEL / INTERLOCK LEVEL / CAR ENTRANCE MUST classify as elevations (NOT setting_out!)
    elev_txt = (
        "FRONT ELEVATION\nREAR ELEVATION\nGATE LEVEL +0.15\nINTERLOCK LEVEL +0.00\n"
        "CAR ENTRANCE\nGROUND FLOOR F.F.L +0.60\nFIRST FLOOR F.F.L +4.60\nPARAPET +9.80"
    )
    assert _classify_single(elev_txt, "architectural")["detected_type"] == "elevations"

    # Abbreviated ELEV. title
    assert _classify_single("NORTH SIDE ELEV. 1\nWEST ELEVATION\nF.F.L +0.60", "architectural")["detected_type"] == "elevations"

    # MEP / Drainage / Electrical / Furniture / Reflected Ceiling sheets -> MUST be unknown (NEVER setting_out or floor plans!)
    assert _classify_single("DRAINAGE LAYOUT\nGROUND FLOOR PLAN\nPLOT BOUNDARY\nSETBACK", "architectural")["detected_type"] == "unknown"
    assert _classify_single("ELECTRICAL LIGHTING LAYOUT\nFIRST FLOOR PLAN\nBEDROOM LIVING KITCHEN", "architectural")["detected_type"] == "unknown"
    assert _classify_single("FURNITURE LAYOUT\nGROUND FLOOR PLAN\nMAJLIS LIVING DINING", "architectural")["detected_type"] == "unknown"
    assert _classify_single("HVAC DUCTING LAYOUT\nGROUND FLOOR\nA/C LAYOUT", "architectural")["detected_type"] == "unknown"
    assert _classify_single("REFLECTED CEILING PLAN\nGROUND FLOOR\nLIVING MAJLIS", "architectural")["detected_type"] == "unknown"

    # Dedicated Building Cross-Section -> sections (so floor heights, parapet, and founding depths are extracted!)
    assert _classify_single("CROSS SECTION A-A\nBUILDING SECTION\nPARAPET HEIGHT 1.20M\nFOUNDING LEVEL -1.80", "architectural")["detected_type"] == "sections"


def test_confirm_endpoint_never_stamps_user_verified_on_untouched_none_fields(monkeypatch):
    """Fix #6: Saving Step 4 without touching a None/missing field MUST NOT stamp it 'User Verified'."""
    import pandas as pd
    from api.routers import data_review

    saved_state = {}
    initial_state = {
        "project_id": 99,
        "project_name": "Test Villa",
        "extraction_results": {},
        "confirmed_auto_data": {
            "gf_area": 210.0,
            "excavation_depth": None,
            "neck_column_height": None,
            "solid_block_height": None,
            "sources": {
                "gf_area": "AI OCR",
                "excavation_depth": "missing",
                "neck_column_height": "missing",
                "solid_block_height": "missing",
            },
        },
    }

    monkeypatch.setattr(
        data_review,
        "safe_query",
        lambda q, params=(): pd.DataFrame([{"state_data": json.dumps(initial_state)}])
        if "qto_active_projects" in q
        else pd.DataFrame([{"name": "Test Villa"}]),
    )

    def _fake_exec(q, params=()):
        if "UPDATE qto_active_projects" in q:
            saved_state["data"] = json.loads(params[0])

    monkeypatch.setattr(data_review, "safe_execute", _fake_exec)

    req = data_review.ConfirmDataReq(
        project_id=99,
        confirmed_data={
            "gf_area": 210.0,               # untouched AI value -> stays AI OCR
            "excavation_depth": None,       # untouched missing value -> MUST stay missing!
            "neck_column_height": 1.35,     # user entered real value -> MUST become User Verified!
            "solid_block_height": "",       # untouched blank string -> MUST stay missing!
            "sources": dict(initial_state["confirmed_auto_data"]["sources"]),
        },
    )
    asyncio.run(data_review.confirm_data(req, current_user={"id": 1}))
    cad = saved_state["data"]["confirmed_auto_data"]
    assert cad["sources"]["gf_area"] == "AI OCR"
    assert cad["sources"]["excavation_depth"] == "missing"
    assert cad["sources"]["solid_block_height"] == "missing"
    assert cad["sources"]["neck_column_height"] == "User Verified"
    assert cad["neck_column_height"] == 1.35


def test_key_manager_v1beta_default_7_strong_models_and_daily_rpd_handling():
    from google import genai
    from utils.key_manager import (
        KeyManager, STRONG_MODELS, MODEL_DAILY_LIMITS, is_daily_quota_error,
    )

    # 1. genai.Client must default to api_version='v1beta' so preview/4th-gen models never 404 on /v1
    c = genai.Client(api_key="DUMMY_TEST_KEY", http_options={"timeout": 15.0})
    http_opts = getattr(c._api_client, "_http_options", None)
    api_ver = http_opts.get("api_version") if isinstance(http_opts, dict) else getattr(http_opts, "api_version", None)
    assert api_ver == "v1beta"

    # 2. All 7 Free-Tier strong models must be active in STRONG_MODELS
    expected_strong = {
        "gemini-2.5-flash",
        "gemini-3-flash-preview",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-helium",
        "gemini-3.5-flash",
        "gemini-3.6-flash",
    }
    assert expected_strong.issubset(set(STRONG_MODELS))
    assert MODEL_DAILY_LIMITS["gemini-3.6-flash"] == 20
    assert MODEL_DAILY_LIMITS["gemini-3.5-flash-lite"] == 500

    # 3. Daily quota 429 (PerDay) disables combo for the day, while RPM 429 stays temporary
    assert is_daily_quota_error("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDayPerProjectPerModel-FreeTier") is True
    assert is_daily_quota_error("429 RESOURCE_EXHAUSTED: RequestsPerMinute limit exceeded") is False

    mgr = KeyManager(["k1"])
    mgr.mark_rate_limited("k1", "gemini-3.6-flash", err_text="429 RESOURCE_EXHAUSTED: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
    assert mgr._usage[("k1", "gemini-3.6-flash")]["permanent"] is True
    mgr.mark_rate_limited("k1", "gemini-3.8-flash", err_text="429 RESOURCE_EXHAUSTED: PerMinute burst")
    assert mgr._usage[("k1", "gemini-3.8-flash")]["exhausted"] is True
    assert mgr._usage[("k1", "gemini-3.8-flash")]["permanent"] is False


def test_503_fast_cooldown_and_local_daily_cap_sets_permanent_true():
    """Benchmark Fix #4: 2 consecutive 503s trigger 120s cooldown; local count >= limit sets permanent=True."""
    import time
    from utils.key_manager import KeyManager, STRONG_MODELS, MODEL_DAILY_LIMITS

    # Strong model ordering keeps rock-solid 3-flash-preview & 2.5-flash ahead of 3.8/4-hydrogen/helium
    assert STRONG_MODELS[0] == "gemini-3-flash-preview"
    assert STRONG_MODELS[1] == "gemini-2.5-flash"

    km = KeyManager(["k1", "k2", "k3"])
    m0 = STRONG_MODELS[0]
    m1 = STRONG_MODELS[1]

    # 2 consecutive 503s cool down primary m0 (45s) -> routes straight to m1
    km.mark_model_overloaded(m0)
    km.mark_model_overloaded(m0)
    assert km._model_cooldown_until.get(m0, 0) > time.time() + 30
    _k, next_m = km.get_key_and_model(tier="strong")
    assert next_m == m1

    # Local daily cap bug fix: when count reaches limit, permanent=True so 60s expiry NEVER revives it today!
    cap = MODEL_DAILY_LIMITS[m1]
    km._usage[("k1", m1)]["count"] = cap
    km._reset_daily_counts()
    assert km._usage[("k1", m1)]["exhausted"] is True
    assert km._usage[("k1", m1)]["permanent"] is True
    # Even if exhausted_at is 5 minutes in the past, _active_strong_combo MUST NOT revive ("k1", m1)!
    km._usage[("k1", m1)]["exhausted_at"] = time.time() - 300
    for _ in range(4):
        k_out, m_out = km.get_key_and_model(tier="strong")
        assert not (k_out == "k1" and m_out == m1)


def test_sections_classification_beats_generic_level_markers_and_subgrade_tb_depth_derivation():
    """Benchmark Fix #1: SECTION A-A / B-B / TYPICAL SECTION / FOUNDATION DETAIL with 3+ FFL markers
    classify as `sections` (not `elevations`), and bottom_of_tie_beam derives from top_tb - tb_depth."""
    for sample in (
        "SECTION A-A\n01 GROUND FLOOR F.F.L +0.60\n02 FIRST FLOOR F.F.L +4.60\n03 ROOF F.F.L +8.60\nFOUNDING LEVEL -1.80",
        "SECTION B-B\nF.F.L +0.60\nF.F.L +4.20\nF.F.L +7.80\nPARAPET +9.00",
        "TYPICAL SECTION\nF.F.L +0.45\nF.F.L +4.05\nF.F.L +7.65\nTIE BEAM DETAIL",
        "FOUNDATION DETAIL\nF.F.L +0.60\nNGL +0.00\nTOP OF FOOTING -1.20\nBOTTOM OF PCC -1.80",
    ):
        res = _classify_single(sample, "architectural")
        assert res["detected_type"] == "sections", f"Expected sections for {sample!r}, got {res}"

    # Derive bottom_of_tie_beam from printed top_of_tie_beam_m (+0.45) - printed tb_depth (0.60) = -0.15
    sub = compute_subgrade_depths_from_levels({
        "ngl_m": 0.00,
        "top_of_tie_beam_m": 0.45,
        "tb_depth": 0.60,
        "top_of_footing_m": -1.35,
        "bottom_of_pcc_m": -1.95,
    })
    assert sub["bottom_of_tie_beam_m"] == -0.15
    assert sub["neck_column_height"] == 1.20
    assert sub["solid_block_height"] == 1.43
    assert sub["excavation_depth"] == 1.95
    assert "neck_column_height=1.2m" in sub["_subgrade_derivation_log"]


def test_beam_tb_exclusion_hidden_beam_exclusion_and_drop_depth_no_double_counting():
    """Benchmark Fix #2: Exclude TB/GB/PB tie beams & concealed HB/FB flat beams from slab beams,
    deduplicate across sheets, and pass net drop depth (total_depth - slab_thk) to item_calculator."""
    from engine.project_boq_bridge import is_tie_beam_mark, is_hidden_beam_mark, _slab_beams

    assert is_tie_beam_mark("TB1") is True
    assert is_tie_beam_mark("T.B-02") is True
    assert is_tie_beam_mark("GB1") is True
    assert is_tie_beam_mark("B1") is False
    assert is_tie_beam_mark("RB1") is False

    assert is_hidden_beam_mark("HB1") is True
    assert is_hidden_beam_mark("FB2") is True
    assert is_hidden_beam_mark("RFB1") is True
    assert is_hidden_beam_mark("B1") is False

    proj = {
        "schedules": {
            "slab_1st": {
                "slab_thickness_mm": 250.0,
                "beams": [
                    {"mark": "TB1", "width": 0.30, "depth": 0.60, "length": 80.0, "count": 1},     # tie beam -> EXCLUDE!
                    {"mark": "GB-2", "width": 0.25, "depth": 0.60, "length": 40.0, "count": 1},    # ground beam -> EXCLUDE!
                    {"mark": "HB1", "width": 0.60, "depth": 0.25, "length": 30.0, "count": 1},     # hidden flat beam in 250mm slab -> EXCLUDE!
                    {"mark": "B-01", "width": 0.20, "depth": 0.60, "length": 30.0, "count": 1},    # drop beam: 0.60 - 0.25 = 0.35m!
                    {"mark": "B1", "width": 0.20, "depth": 0.60, "length": 30.0, "count": 1},      # duplicate mark -> DEDUP!
                    {"mark": "DB2", "width": 0.20, "depth": 0.70, "length": 20.0, "count": 1},     # drop beam: 0.70 - 0.25 = 0.45m!
                ],
            }
        }
    }
    beams, _est = _slab_beams(proj, "slab_1f", 200.0, slab_thk_m=0.25)
    marks = {b["mark"]: b for b in beams}
    assert len(beams) == 2
    assert "TB1" not in marks and "GB-2" not in marks and "HB1" not in marks
    assert marks["B-01"]["depth_m"] == 0.35
    assert marks["DB2"]["depth_m"] == 0.45


def test_429_daily_quota_skips_never_abort_sheet_and_cb_dropped_beam_preserved():
    """Fixes #1 & #4: 10+ consecutive PerDay 429 skips across keys NEVER increment consecutive_failures
    or abort a sheet; CB (Cantilever/Concrete Beam) is NOT treated as hidden when depth > slab_thickness."""
    from unittest.mock import MagicMock, patch
    import workflow.step3_extract as s3
    from utils.key_manager import KeyManager
    from engine.project_boq_bridge import is_hidden_beam_mark, _slab_beams

    # 1. 12 consecutive PerDay 429s across all 10 keys on model 0 & 2 keys on model 1 -> MUST NOT abort!
    mgr = KeyManager([f"key_{i}" for i in range(10)])
    call_idx = {"n": 0}

    class _FakeModels:
        def generate_content(self, model, contents, config=None):
            call_idx["n"] += 1
            if call_idx["n"] <= 12:
                raise RuntimeError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDayPerProjectPerModel-FreeTier exceeded")
            resp = MagicMock()
            resp.text = '{"footings":[{"mark":"F1","width":2.0,"length":2.0,"depth":0.5,"count":10}]}'
            return resp

    fake_client = MagicMock()
    fake_client.models = _FakeModels()
    with patch("google.genai.Client", return_value=fake_client):
        raw = asyncio.run(s3._ask_ai_with_retry(b"\xff\xd8\xff\xe0img", "extract footings", mgr, force_reextract=True))
    parsed = json.loads(raw)
    assert "_error" not in parsed
    assert len(parsed["footings"]) == 1
    assert call_idx["n"] == 13

    # 2. CB is NOT classified as hidden by prefix alone; only when depth <= slab_thickness!
    assert is_hidden_beam_mark("CB1") is False
    assert is_hidden_beam_mark("HB1") is True
    proj = {
        "schedules": {
            "slab_1st": {
                "slab_thickness_mm": 250.0,
                "beams": [
                    {"mark": "CB1", "width": 0.25, "depth": 0.60, "length": 16.0, "count": 1},  # dropped CB -> KEEP (0.35m)
                    {"mark": "CB2", "width": 0.40, "depth": 0.25, "length": 10.0, "count": 1},  # flat CB <= 0.25 -> SKIP
                ],
            }
        }
    }
    beams, _ = _slab_beams(proj, "slab_1f", 200.0, slab_thk_m=0.25)
    assert len(beams) == 1
    assert beams[0]["mark"] == "CB1"
    assert beams[0]["depth_m"] == 0.35


def test_explicit_interlock_priority_outer_roof_guard_internal_10cm_and_get_review_route(monkeypatch):
    """Fixes #3, #5, #6: explicit interlock_area_m2 honoured without touching item_calculator.py,
    Outer Roof Guard fixes 24.36m stairhead stub, internal 10cm maps end-to-end, and GET /review returns 200."""
    import pandas as pd
    from api.routers import data_review
    from engine.project_boq_bridge import compute_all_quantities

    state = {
        "num_floors": 2,
        "extraction_results": {
            "arch_p1_gf": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 180.0,
                "ext_perimeter": 56.0,
                "int_walls_20cm_m": 45.0,
                "int_walls_10cm_m": 18.5,
            },
            "arch_p2_roof": {
                "_ok": True,
                "drawing_type": "roof_floor_plan",
                "roof_perimeter": 24.36,  # T8 stairhead stub bug!
                "total_floor_area": 22.0,
            },
            "str_p1_roof": {
                "_ok": True,
                "drawing_type": "roof_slab",
                "slab_area": 175.0,
                "slab_thickness": 0.25,
            },
            "arch_p3_site": {
                "_ok": True,
                "drawing_type": "setting_out",
                "plot_length_m": 25.23,
                "plot_width_m": 30.0,
                "interlock_area_m2": 287.22,
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]

    # Outer Roof Guard healed 24.36m stairhead stub -> 56.0m full perimeter
    assert cad["roof_perimeter"] == 56.0
    # Explicit interlock_area_m2 captured & plot_area derived from plot_length * plot_width
    assert cad["interlock_area_m2"] == 287.22
    assert cad["plot_area"] == round(25.23 * 30.0, 2)
    # 10cm internal partition walls preserved end-to-end
    assert cad["int_walls_10cm_m"] == 18.5
    assert cad["walls"]["gf"]["internal_10cm_m"] == 18.5

    res, _ = compute_all_quantities({
        "structural_levels": 2,
        "plot_area": cad["plot_area"],
        "interlock_area_m2": cad["interlock_area_m2"],
        "gf_area": cad["gf_area"],
        "ext_perimeter": cad["ext_perimeter"],
        "roof_perimeter": cad["roof_perimeter"],
        "roof_slab_area": cad["roof_slab_area"],
        "floors": cad["floors"],
        "walls": cad["walls"],
        "schedules": cad["schedules"],
        "openings": cad["openings"],
    })
    assert res["interlock_paving"] == 287.22
    assert res["internal_block_10_gf"] == round(18.5 * 3.76, 2)

    # GET /api/workflow/review returns 200 with needs_confirmation & field_meta
    monkeypatch.setattr(
        data_review,
        "safe_query",
        lambda q, params=(): pd.DataFrame([{"current_step": 4, "state_data": json.dumps(state)}]),
    )
    rev = asyncio.run(data_review.get_review_data(project_id=77, current_user={"id": 1}))
    assert rev["project_id"] == 77
    assert "confirmed_auto_data" in rev
    assert "field_meta" in rev
    assert "excavation_depth" in rev["needs_confirmation"]


def test_subgrade_pdf_regex_neck_formula_and_printed_1m_preservation():
    """Verify deterministic PDF text regex for sub-grade depths/parapet, neck-column
    formula (`exc - pcc - ftg - tb_depth`), and NEVER overwriting a printed 1.00 m value."""
    from workflow.structural_extractors import (
        extract_subgrade_from_pdf_text,
        compute_subgrade_depths_from_levels,
    )

    sample_txt = (
        "NOTES: FOUNDING LEVEL 1.10 m BELOW N.G.L. "
        "PROVIDE 100mm THK P.C.C. BLINDING UNDER ALL FOOTINGS. "
        "ROOF F.F.L +8.20   TOP OF PARAPET +9.40"
    )
    rx = extract_subgrade_from_pdf_text(sample_txt)
    assert rx["excavation_depth"] == 1.10
    assert rx["pcc_thickness_m"] == 0.10
    assert rx["parapet_height_m"] == 1.20

    # Derive clear neck_column_height below tie-beam soffit:
    # e.g. 2.10m excavation - 0.10m PCC - 0.50m footing - 0.60m TB = 0.90m!
    sub = compute_subgrade_depths_from_levels({
        "excavation_depth": 2.10,
        "pcc_thickness_m": 0.10,
        "footing_thickness_m": 0.50,
        "tb_depth": 0.60,
    })
    assert sub["neck_column_height"] == 0.90
    assert "exc 2.10" in sub["_subgrade_derivation_log"]

    # Printed 1.00 m neck_column_height MUST NOT be overwritten when explicitly printed!
    sub_printed = compute_subgrade_depths_from_levels({
        "excavation_depth": 2.10,
        "pcc_thickness_m": 0.10,
        "footing_thickness_m": 0.50,
        "tb_depth": 0.60,
        "neck_column_height": 1.00,
    })
    assert sub_printed["neck_column_height"] == 1.00


def test_beam_vector_single_bay_guard_and_window_normalize_mark_merge():
    """Verify: (1) single-bay _vector_measured does not crush multi-span beam totals or
    disable count multiplier; (2) W-01 in AI schedule matches W1 in openings_counter;
    (3) real outer roof perimeter (60.8m vs 83.1m) is NOT overwritten by Outer Roof Guard."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import _slab_beams

    # 1. Beam multi-span protection: single-bay 3.05m vector segment cannot overwrite 18m AI run,
    #    and single-occurrence vector length (3.05m, count=4) still multiplies by count=4!
    proj = {
        "schedules": {
            "slab_1st": {
                "slab_thickness_mm": 250.0,
                "beams": [
                    {"mark": "B1", "width": 0.20, "depth": 0.60, "length": 18.0, "count": 1},
                    {"mark": "B1", "width": 0.20, "depth": 0.60, "length": 3.05, "_vector_measured": True, "_vector_occurrences": 1},
                    {"mark": "B2", "width": 0.20, "depth": 0.60, "length": 3.20, "count": 4, "_vector_measured": True, "_vector_occurrences": 1},
                ],
            }
        }
    }
    beams_out, _ = _slab_beams(proj, "slab_1f", 200.0, slab_thk_m=0.25)
    by_mk = {b["mark"]: b for b in beams_out}
    assert by_mk["B1"]["length_m"] == 18.0
    assert by_mk["B2"]["length_m"] == 3.20 and by_mk["B2"]["count"] == 4

    # 2. Window mark normalization (W-01 -> W1) + Outer Roof Guard preserves real 60.8m roof perimeter
    state = {
        "extraction_results": {
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 220.0, "ext_perimeter": 83.1, "int_walls_20cm_m": 60.0, "int_walls_10cm_m": 0.0},
            "arch_p2_roof": {"_ok": True, "drawing_type": "roof_floor_plan", "roof_perimeter": 60.8, "slab_area": 180.0},
            "arch_p3_sched": {
                "_ok": True,
                "drawing_type": "schedules",
                "windows": [{"mark": "W-01", "width_mm": 2000, "height_mm": 1500, "count": 4}],
                "doors": [{"mark": "D-01", "width_mm": 1000, "height_mm": 2200, "count": 6}],
            },
        },
        "_vector_openings": {
            "_ok": True,
            "windows": [{"mark": "W1", "width_m": 0.0, "height_m": 0.0, "count": 6}],
            "doors": [{"mark": "D1", "width_m": 0.0, "height_m": 0.0, "count": 6}],
            "totals": {"window_area": 0.0, "window_count": 6, "door_count": 6},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]
    # W1 inherited 2.0 x 1.5m from W-01 -> 6 * 3.0 = 18.0 m² (NOT 0.0 m²!)
    assert cad["openings"]["totals"]["window_area"] == 18.0
    # Real 60.8m roof perimeter preserved (not overwritten to 83.1m)
    assert cad["roof_perimeter"] == 60.8
    # Missing 10cm walls flagged cleanly for Step 4 confirmation
    assert "int_walls_10cm_m" in cad["field_warnings"]


def test_503_single_flight_probe_classify_lite_sections_and_no_easyocr():
    """Verify: (1) 503 single-flight probe prevents concurrent stampede; (2) classify_lite uses
    high-RPD lite models; (3) SECTION A-A with incidental ELEV. 1 classifies as sections;
    (4) easyocr is completely removed from _pdf_utils."""
    import time
    from utils.key_manager import KeyManager, STRONG_MODELS, CLASSIFY_LITE_MODELS

    km = KeyManager(["k1", "k2"])
    # classify_lite routes to 3.5-flash-lite / 3.1-flash-lite first
    _k, lite_m = km.get_key_and_model(tier="classify_lite")
    assert lite_m == CLASSIFY_LITE_MODELS[0]

    # Single-flight probe after 503 cooldown expires on a secondary model
    sec_m = STRONG_MODELS[2]  # gemini-3.8-flash
    # Cool down primary models so strong tier falls back to secondary (primary needs 2 hits)
    km.mark_model_overloaded(STRONG_MODELS[0])
    km.mark_model_overloaded(STRONG_MODELS[0])
    km.mark_model_overloaded(STRONG_MODELS[1])
    km.mark_model_overloaded(sec_m, cooldown_seconds=0)
    km._model_cooldown_until[sec_m] = time.time() - 1.0  # cooldown just expired

    # Worker 1 gets the single-flight probe lease on sec_m; Worker 2 MUST skip sec_m -> gets STRONG_MODELS[3]!
    _, m_worker1 = km.get_key_and_model(tier="strong")
    _, m_worker2 = km.get_key_and_model(tier="strong")
    assert m_worker1 == sec_m
    assert m_worker2 != sec_m

    # Once Worker 1 succeeds, probe clears and sec_m is open again
    km.mark_success(sec_m, key="k1")
    assert sec_m not in km._model_probe_until

    # T1 arch:8 style section sheet with incidental "ELEV. 1" note must classify as `sections`!
    sec_text = "DRAWING TITLE: SEC. A-A\nGROUND FLOOR F.F.L +0.60\nFIRST FLOOR F.F.L +4.20\nROOF F.F.L +7.80\nREF ELEV. 1"
    res = _classify_single(sec_text, "architectural")
    assert res["detected_type"] == "sections"

    # easyocr must be completely gone from _pdf_utils.py
    import inspect, _pdf_utils
    src_code = inspect.getsource(_pdf_utils.extract_text_ocr)
    assert "easyocr" not in src_code


def test_gf_area_plot_ceiling_and_roof_slab_stairhead_distinction():
    """Verify: (1) valid gf_area (~235 m²) is NEVER inflated above plot_area (503 m²) by an
    over-read bbox (32×31m -> 843 m²); (2) an over-read gf_area > plot_area is caught by both
    reconstruct_project_inputs and sanity_check; (3) a 44.75 m² stairhead slab never blocks
    a 223 m² main roof slab and flags Step 4 when only a stairhead slab exists."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import build_inputs, compute_all_quantities
    from engine.sanity_checker import sanity_check

    # Case A: valid gf_area=235, plot_area=503, over-read bbox=32x31=992 -> gf_area MUST stay 235!
    state_a = {
        "extraction_results": {
            "str_p1_fnd": {"_ok": True, "drawing_type": "foundations", "longest_length": 32.0, "longest_width": 31.0},
            "str_p2_roof_upper": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 44.75, "slab_thickness": 0.25},
            "str_p3_roof_main": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 223.0, "slab_thickness": 0.25},
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 235.0, "ext_perimeter": 64.0},
            "arch_p2_1f": {"_ok": True, "drawing_type": "first_floor_plan", "total_floor_area": 228.0, "ext_perimeter": 64.0},
            "arch_p3_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 503.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state_a)
    cad_a = state_a["confirmed_auto_data"]
    assert cad_a["gf_area"] == 235.0
    assert cad_a["gf_area"] <= cad_a["plot_area"]
    # Main roof slab (223 m²) beats earlier 44.75 m² stairhead slab!
    assert cad_a["roof_slab_area"] == 223.0

    # Interlock must stay positive (503 - 235 = 268), NOT zeroed by inflated gf_area!
    res_a, _ = compute_all_quantities({
        "structural_levels": 2,
        "plot_area": cad_a["plot_area"],
        "gf_area": cad_a["gf_area"],
        "roof_slab_area": cad_a["roof_slab_area"],
        "floors": cad_a["floors"],
        "schedules": cad_a["schedules"],
    })
    assert res_a["interlock_paving"] == 268.0

    # Case B: only 44.75 m² stairhead roof slab extracted on a 235 m² villa -> flagged in Step 4 & sanity_check
    state_b = {
        "extraction_results": {
            "str_p2_roof_upper": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 44.75, "slab_thickness": 0.25},
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 235.0, "ext_perimeter": 64.0},
            "arch_p2_1f": {"_ok": True, "drawing_type": "first_floor_plan", "total_floor_area": 228.0, "ext_perimeter": 64.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state_b)
    assert "roof_slab_area" in state_b["confirmed_auto_data"]["field_warnings"]
    sc_warns = sanity_check({"plot_area": 503.0, "gf_area": 852.0, "roof_slab_area": 44.75})
    assert any("exceeds plot_area" in w for w in sc_warns)
    assert any("roof_slab_area" in w for w in sc_warns)

    # Case C: bridge also enforces gf_area <= plot_area
    base_c, _, _ = build_inputs({
        "plot_area": 503.0,
        "gf_area": 852.0,
        "longest_length": 32.0,
        "longest_width": 31.0,
        "floors": {"gf": {"area": 852.0}, "1f": {"area": 228.0}},
    })
    assert base_c["gf_area"] == 228.0


def test_window_text_recovery_and_title_block_sections_vs_plans():
    """Verify: (1) WIN-1 / W-01 normalize to W1 and parse mm/cm/m W×H sizes; (2) in-drawing
    'SECTION A-A' cut bubbles on roof_floor_plan or setting_out NEVER hijack them into sections,
    while title-block 'SECTION A-A' classifies as sections even with elevation notes in body."""
    from _pdf_utils import normalize_mark
    from workflow.step3_extract import parse_window_sizes_from_text, SETTING_OUT_PROMPT

    assert normalize_mark("WIN-1") == "W1"
    assert normalize_mark("WINDOW-02") == "W2"
    assert normalize_mark("W-01") == "W1"
    assert normalize_mark("DR-03") == "D3"

    txt_sched = "WINDOW SCHEDULE\nW-01  1500 x 2400 mm\nWIN-2  180 x 210 cm\nSW-03  2.40 X 2.60 m"
    sz = parse_window_sizes_from_text(txt_sched)
    assert sz["W1"] == (1.50, 2.40)
    assert sz["W2"] == (1.80, 2.10)
    assert sz["SW3"] == (2.40, 2.60)

    # Roof plan with in-drawing SECTION A-A cut bubble -> MUST stay roof_floor_plan!
    roof_res = _classify_single(
        "MAIN ROOF PLAN\nPARAPET WALL\nSECTION A-A\nSECTION B-B\nF.F.L +8.20",
        "architectural",
        title_block_text="PROJECT: VILLA\nDRAWING TITLE: ROOF FLOOR PLAN\nSHEET: A-05",
    )
    assert roof_res["detected_type"] == "roof_floor_plan"

    # Site/setting-out plan with in-drawing SECTION A-A cut bubble -> MUST stay setting_out!
    site_res = _classify_single(
        "INTERLOCKING PAVING\nPLOT BOUNDARY\nCAR ENTRANCE\nSETBACK 3.0M\nSECTION A-A",
        "architectural",
        title_block_text="PROJECT: VILLA\nDRAWING TITLE: SITE LAYOUT\nSHEET: A-01",
    )
    assert site_res["detected_type"] == "setting_out"

    # True section sheet with SECTION A-A in Title Block + elevation note in body -> MUST be sections!
    sec_res = _classify_single(
        "SECTION A-A\nSEE FRONT ELEVATION AND REAR ELEVATION FOR CLADDING\nF.F.L +0.60\nF.F.L +4.20\nF.F.L +7.80",
        "architectural",
        title_block_text="PROJECT: VILLA\nDRAWING TITLE: SECTION A-A\nSHEET: A-08",
    )
    assert sec_res["detected_type"] == "sections"

    # Setting-out prompt explicitly covers drawn boundary/compound wall runs & excludes existing neighbor walls
    assert "BOUNDARY WALL" in SETTING_OUT_PROMPT
    assert "EXISTING BOUNDARY WALL" in SETTING_OUT_PROMPT


def test_20key_per_key_404_isolation_and_spaced_title_block_sections():
    """Fix #1 & #6: (1) 7 of 20 keys returning 404 on gemini-2.5-flash NEVER bans the model
    for the remaining 13 working keys; (2) spaced/vertical AutoCAD title-block 'S E C T I O N'
    classifies as sections even with elevation notes in the drawing body."""
    from utils.key_manager import KeyManager

    keys = [f"K{i}" for i in range(1, 21)]
    km = KeyManager(keys)
    # 7 new keys return 404 on gemini-2.5-flash before any older key has run
    for k in keys[:7]:
        km.mark_model_unavailable("gemini-2.5-flash", key=k)
    # The 7 new keys are disabled on 2.5-flash, while ALL 13 remaining keys stay active!
    for k in keys[:7]:
        assert km._usage[(k, "gemini-2.5-flash")]["exhausted"] is True
    for k in keys[7:]:
        assert km._usage[(k, "gemini-2.5-flash")]["exhausted"] is False
    # Global ban ONLY happens if ALL 20 keys return 404
    for k in keys[7:]:
        km.mark_model_unavailable("gemini-2.5-flash", key=k)
    assert all(km._usage[(k, "gemini-2.5-flash")]["exhausted"] is True for k in keys)

    # Spaced AutoCAD title-block 'S E C T I O N   A - A' with elevation notes in body -> sections!
    res_spaced = _classify_single(
        "FRONT ELEVATION REF\nREAR ELEVATION REF\nF.F.L +0.60\nF.F.L +4.20\nF.F.L +7.80",
        "architectural",
        title_block_text="DRAWING TITLE: S E C T I O N   A - A\nSHEET NO: A-08",
    )
    assert res_spaced["detected_type"] == "sections"

    # Vertical AutoCAD title-block 'S\nE\nC\nT\nI\nO\nN' -> sections!
    res_vert = _classify_single(
        "F.F.L +0.60\nF.F.L +4.20\nF.F.L +7.80",
        "architectural",
        title_block_text="DRAWING TITLE:\nS\nE\nC\nT\nI\nO\nN\nB-B",
    )
    assert res_vert["detected_type"] == "sections"


def test_roof_slab_plot_cap_gf_underread_half_bbox_subgrade_and_gf_compound_wall():
    """Fix #2, #3, #4, #5:
    (a) 853 m² misread roof_slab never beats valid 123 m² roof when plot_area = 503 m²;
    (b) 84.15 m² partial roof never beats 220 m² main roof;
    (c) gf_area = 107.87 m² with gf_area/bbox = 0.49 (bbox = 220 <= plot_area) triggers under-read heal;
    (d) exc=1.25m + ftg=0.50m + tb=0.60m deterministically derives BOTH neck_column_height & solid_block_height;
    (e) compound_length on ground_floor_plan recovers when setting_out has no fence;
    (f) columnar window schedule text 'W1  1500  2100' parses with zero Vision calls."""
    from api.routers.data_review import reconstruct_project_inputs
    from workflow.structural_extractors import compute_subgrade_depths_from_levels
    from workflow.step3_extract import parse_window_sizes_from_text

    # (a) 853 m² over-plot roof vs 123 m² valid roof on 503 m² plot -> MUST pick 123 m²!
    st1 = {
        "extraction_results": {
            "str_p1_roof": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 853.0, "slab_thickness": 0.25},
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 180.0, "ext_perimeter": 58.0, "compound_length": 78.5},
            "arch_p2_roof": {"_ok": True, "drawing_type": "roof_floor_plan", "total_floor_area": 123.0, "roof_perimeter": 52.0},
            "arch_p3_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 503.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st1)
    assert st1["confirmed_auto_data"]["roof_slab_area"] == 123.0
    # (e) compound_length recovered from GF site plan
    assert st1["confirmed_auto_data"]["compound_length"] == 78.5

    # (b) 84.15 m² partial roof vs 220 m² main roof -> MUST pick 220 m²!
    st2 = {
        "extraction_results": {
            "str_p1_roof_partial": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 84.15, "slab_thickness": 0.25},
            "str_p2_roof_main": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 220.0, "slab_thickness": 0.25},
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 230.0, "ext_perimeter": 64.0},
            "arch_p2_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 600.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st2)
    assert st2["confirmed_auto_data"]["roof_slab_area"] == 220.0

    # (c) gf_area = 107.87 m² with bbox = 15.0 × 14.67 = 220 m² (ratio 0.49 < 0.55) -> heals using courtyard fill bbox*0.70 <= plot!
    st3 = {
        "extraction_results": {
            "str_p1_fnd": {"_ok": True, "drawing_type": "foundations", "longest_length": 15.0, "longest_width": 14.67},
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 107.87, "ext_perimeter": 58.0},
            "arch_p2_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 500.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st3)
    assert st3["confirmed_auto_data"]["gf_area"] == round(15.0 * 14.67 * 0.70, 2)
    assert "gf_area" in st3["confirmed_auto_data"]["field_warnings"]

    # (d) Sub-grade deterministic derivation with exc=1.60m, ftg=0.50m, tb=0.60m (without explicit pcc note)
    sub_no_ffl = compute_subgrade_depths_from_levels({
        "excavation_depth": 1.60,
        "footing_thickness_m": 0.50,
        "tb_depth": 0.60,
    })
    assert sub_no_ffl["neck_column_height"] == 0.40
    assert sub_no_ffl["solid_block_height"] == 0.50

    sub_with_ffl = compute_subgrade_depths_from_levels({
        "excavation_depth": 1.30,
        "ffl_m": 0.60,
        "footing_thickness_m": 0.50,
        "tb_depth": 0.60,
    })
    assert sub_with_ffl["neck_column_height"] == 0.60
    assert sub_with_ffl["solid_block_height"] == 0.83

    # (f) Columnar window schedule text parses with zero Vision calls
    col_sz = parse_window_sizes_from_text("MARK   WIDTH   HEIGHT\nW1     1500    2100\nW-02   1.80    1.50")
    assert col_sz["W1"] == (1.50, 2.10)
    assert col_sz["W2"] == (1.80, 1.50)


def test_8_root_causes_walls_plumbing_subgrade_compound_2f_stack_1f_and_classification(tmp_path):
    """Comprehensive unit tests covering all 8 general engineering root-cause fixes:
    #1 Sub-grade B.O.F + pcc_thk & plinth_height_m solver;
    #2A walls[fk].internal_10cm_m plumbing sync (never dropped to 0.0!);
    #3 fitz.search_for zoomed W# mark crops on PDF;
    #4 Balanced compound wall (plot perimeter - gate_w when no existing neighbor walls, deduplicated);
    #5 No silent 1.25×gf_area overwrite of valid 324.32 m² roof slab + 2F floor-stack cap + reject plot bbox;
    #6 Independent 1F area (never copies GF) & all-floor wet rooms;
    #8 Title-block-first classification (no setting_out false positives, spaced ROOF PLAN / TIE BEAM, structural levels)."""
    import fitz
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import compute_all_quantities, build_inputs
    from workflow.structural_extractors import compute_subgrade_depths_from_levels, extract_subgrade_from_pdf_text
    from workflow.step3_extract import _render_window_mark_crops

    # #1 Sub-grade: B.O.F -1.50 + 100mm PCC -> exc=1.60; plinth 0.60 -> neck = 1.60 + 0.60 - 0.10 - 0.50 = 1.60
    rx = extract_subgrade_from_pdf_text("N.G.L +0.00  PLINTH HEIGHT 600mm  BOTTOM OF FOOTING -1.50  100mm PCC")
    assert rx["plinth_height_m"] == 0.60
    sub = compute_subgrade_depths_from_levels({
        **rx,
        "footing_thickness_m": 0.50,
        "tb_depth": 0.60,
    })
    assert sub["excavation_depth"] == 1.60
    # Clear neck height below TB soffit: 1.60 + max(0.60 - 0.10, 0) - 0.10 - 0.50 - 0.60 = 0.90m
    assert sub["neck_column_height"] == 0.90
    assert sub["solid_block_height"] == 1.00

    # #2A Walls 10cm plumbing: pre-existing walls.gf with internal_10cm_m=0 MUST sync real 10cm & residual
    st_w = {
        "extraction_results": {
            "arch_p1_gf": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 240.0,
                "ext_perimeter": 64.0,
                "int_walls_length": 62.15,
                "int_walls_20cm_m": 48.5,
                "int_walls_10cm_m": 0.0,
            },
            "arch_p2_1f": {
                "_ok": True,
                "drawing_type": "first_floor_plan",
                "total_floor_area": 195.0,  # Distinct from GF 240 m²!
                "ext_perimeter": 58.0,
                "int_walls_20cm_m": 38.0,
                "int_walls_10cm_m": 14.0,
                "rooms": [
                    {"name": "Master Bath", "length_m": 3.0, "width_m": 2.5},
                    {"name": "Balcony", "length_m": 5.0, "width_m": 2.0},
                ],
            },
            "arch_p3_2f": {
                "_ok": True,
                "drawing_type": "second_floor_plan",
                "total_floor_area": 333.65,  # Over-read including open terrace (> 1.15 × 240)!
                "ext_perimeter": 40.0,
            },
            "str_p1_slab2": {"_ok": True, "drawing_type": "slab_2nd", "slab_area": 110.0, "slab_thickness": 0.25},
            "str_p2_roof": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 324.32, "slab_thickness": 0.25},
            "str_p3_fnd": {"_ok": True, "drawing_type": "foundations", "longest_length": 34.18, "longest_width": 49.15},  # Plot bbox = 1680!
            "arch_p4_site": {
                "_ok": True,
                "drawing_type": "setting_out",
                "plot_length_m": 34.18,
                "plot_width_m": 49.15,
                "plot_area": 1680.0,
                "gate_opening_width_m": 5.0,
                "has_existing_neighbor_walls": False,
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st_w)
    cad = st_w["confirmed_auto_data"]

    # #2A: GF residual 62.15 - 48.5 = 13.65 m synced into walls.gf.internal_10cm_m, and 1F 14.0 m preserved!
    assert cad["walls"]["gf"]["internal_10cm_m"] == 13.65
    assert cad["walls"]["1f"]["internal_10cm_m"] == 14.0
    res_w, _ = compute_all_quantities({
        "structural_levels": 3,
        "gf_area": cad["gf_area"],
        "plot_area": cad["plot_area"],
        "roof_slab_area": cad["roof_slab_area"],
        "ext_perimeter": cad["ext_perimeter"],
        "floors": cad["floors"],
        "walls": cad["walls"],
        "schedules": cad["schedules"],
        "openings": cad["openings"],
        "compound_length": cad["compound_length"],
    })
    assert res_w["internal_block_10_gf"] > 0.0
    assert res_w["internal_block_10_1f"] > 0.0

    # #4: Compound length derived overall along plot boundary 2*(34.18 + 49.15) = 166.66 when no neighbor exclusion
    assert cad["compound_length"] == round(2.0 * (34.18 + 49.15), 2)
    # #5a: Real 324.32 m² roof slab preserved (NOT replaced by 1.25 × gf_area!)
    assert cad["roof_slab_area"] == 324.32
    # #5b: 2F 333.65 m² cross-checked down to real slab_2nd = 110.0 m²!
    assert cad["floors"]["2f"]["area"] == 110.0
    # #5c: Plot-sized bbox flagged & rejected from inflating gf_area (gf_area stays 240.0!)
    assert cad["gf_area"] == 240.0
    # #6: 1F area stays independent (195.0 != 240.0) and preserves wet/balcony areas
    assert cad["floors"]["1f"]["area"] == 195.0
    assert cad["floors"]["1f"]["wet_area"] == 7.5
    assert cad["floors"]["1f"]["balcony_area"] == 10.0

    # #3: fitz.search_for zoomed W# mark crop renders cleanly on a vector PDF
    pdf_p = tmp_path / "win_detail.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=842, height=595)
    pg.insert_text((120, 200), "W1  1500 x 2400 mm", fontsize=12)
    pg.insert_text((420, 220), "W2  1800 x 2100 mm", fontsize=12)
    doc.save(str(pdf_p))
    doc.close()
    crops = _render_window_mark_crops(str(pdf_p), 0, ["W1", "W2"], max_crops=2)
    assert len(crops) >= 1 and crops[0][:2] == b"\xff\xd8"

    # #8a: Elevation sheet mentioning "SETTING OUT" in body notes -> MUST stay elevations (NOT setting_out!)
    elev_res = _classify_single(
        "SEE SETTING OUT PLAN FOR GATE LEVEL\nF.F.L +0.60\nF.F.L +4.20\nF.F.L +7.80",
        "architectural",
        title_block_text="DRAWING TITLE: FRONT & REAR ELEVATIONS\nSHEET: A-06",
    )
    assert elev_res["detected_type"] == "elevations"

    # #8b: Spaced AutoCAD title-block 'R O O F  P L A N' & 'T I E  B E A M  L A Y O U T' -> NOT unknown!
    roof_tb = _classify_single(
        "PARAPET +9.20",
        "architectural",
        title_block_text="DRAWING TITLE: R O O F   P L A N\nSHEET: A-05",
    )
    assert roof_tb["detected_type"] == "roof_floor_plan"

    tb_str = _classify_single(
        "TB1 300x600",
        "structural",
        title_block_text="DRAWING TITLE: T I E   B E A M   L A Y O U T\nSHEET: S-02",
    )
    assert tb_str["detected_type"] == "tie_beam"

    # #8c: Structural level disambiguation strictly from Title Block (body mentions ROOF SLAB, TB says FIRST FLOOR SLAB!)
    s1_res = _classify_single(
        "NOTE: COLUMNS CONTINUE TO ROOF SLAB ABOVE\nB1 200x600",
        "structural",
        title_block_text="DRAWING TITLE: FIRST FLOOR SLAB LAYOUT\nSHEET: S-04",
    )
    assert s1_res["detected_type"] == "slab_1st"


def test_followup_subgrade_tof_lossless_10cm_compound_roof_perim_1f_and_neck_tb():
    """Verify the 6 surgical follow-up fixes:
    1. T.O.F excavation depth derivation + neck_column_height from (FFL - tb_depth) - TopFtg (preserving plinth rise).
    2. Lossless 10cm wall merge: max across same-floor pages + residual internal_total - internal_20cm + top-level surplus distribution.
    3. Compound wall upper validation capping doubled values (> 2*(L+W)*1.05) down to 2*(L+W) - gate_w.
    4. Roof perimeter upper guard capping doubled roof perimeter (> 1.65 * ext_perimeter) back to ext_perimeter.
    5. Partial 1F (< 50% of gf_area) replaced by real slab_1st area (NEVER copying gf_area).
    6. Title-block 'FOOTING TO TIE BEAM' / 'SUBSTRUCTURE COLUMNS' -> neck_columns."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import build_inputs
    from workflow.structural_extractors import compute_subgrade_depths_from_levels

    # 1. T.O.F = -0.90, NGL = 0.00, ftg_thk = 0.50, pcc = 0.10 -> exc = 0.90 + 0.50 + 0.10 = 1.50m
    #    FFL = +0.60 -> TopTB = +0.50, BottomTB = -0.10, TopFtg = -0.90 -> clear neck = -0.10 - (-0.90) = 0.80m
    sub = compute_subgrade_depths_from_levels({
        "ngl_m": 0.00,
        "ffl_m": 0.60,
        "top_of_footing_m": -0.90,
        "footing_thickness_m": 0.50,
        "pcc_thickness_m": 0.10,
        "tb_depth": 0.60,
    })
    assert sub["excavation_depth"] == 1.50
    assert sub["neck_column_height"] == 0.80
    assert "TOF" in sub["_subgrade_derivation_log"]

    # 2, 3, 4, 5. Lossless 10cm merge across multi-page GF + surplus distribution + compound cap + roof_perim cap + 1F < 50% -> slab_1st
    st = {
        "extraction_results": {
            "arch_p1_gf_a": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 240.0,
                "ext_perimeter": 64.0,
                "int_walls_length": 60.0,
                "int_walls_20cm_m": 45.0,
                "int_walls_10cm_m": 6.0,  # Smaller first read
            },
            "arch_p2_gf_b": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 240.0,
                "ext_perimeter": 64.0,
                "int_walls_length": 60.0,
                "int_walls_20cm_m": 45.0,
                "int_walls_10cm_m": 15.0,  # Larger second read -> MUST win via max!
            },
            "arch_p3_1f": {
                "_ok": True,
                "drawing_type": "first_floor_plan",
                "total_floor_area": 85.0,  # Partial read (< 50% of 240 m²)!
                "ext_perimeter": 54.0,
                "int_walls_length": 50.0,
                "int_walls_20cm_m": 38.0,
                "int_walls_10cm_m": 0.0,  # Residual 50 - 38 = 12m must populate 1f internal_10cm_m!
            },
            "str_p1_slab1": {
                "_ok": True,
                "drawing_type": "slab_1st",
                "slab_area": 205.0,  # Real structural 1F slab area (distinct from GF 240 m²)
                "slab_thickness": 0.25,
            },
            "arch_p4_roof": {
                "_ok": True,
                "drawing_type": "roof_floor_plan",
                "total_floor_area": 190.0,
                "roof_perimeter": 128.0,  # Doubled roof perimeter (> 1.65 * 64 = 105.6) -> capped to 64.0!
            },
            "arch_p5_site": {
                "_ok": True,
                "drawing_type": "setting_out",
                "plot_length_m": 30.0,
                "plot_width_m": 20.0,
                "plot_area": 600.0,
                "gate_opening_width_m": 4.5,
                "compound_length": 195.0,  # Doubled compound length (> 2*(30+20)*1.05 = 105) -> capped to 95.5!
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st)
    cad = st["confirmed_auto_data"]

    # Lossless 10cm: GF kept max 15.0, 1F recovered residual 12.0
    assert cad["walls"]["gf"]["internal_10cm_m"] == 15.0
    assert cad["walls"]["1f"]["internal_10cm_m"] == 12.0

    # Partial 1F (85 < 50% of 240) replaced by real slab_1st (205.0), NEVER copied from GF (240.0)
    assert cad["floors"]["1f"]["area"] == 205.0
    assert cad["floors"]["1f"]["area"] != cad["gf_area"]

    # Doubled roof_perimeter (128 > 1.65*64) capped to ext_perimeter (64.0) with Step 4 warning
    assert cad["roof_perimeter"] == 64.0
    assert "roof_perimeter" in cad["field_warnings"]

    # Doubled compound_length (195 > 105) capped to plot_perim = 100.0 with Step 4 warning
    assert cad["compound_length"] == 100.0
    assert "compound_length" in cad["field_warnings"]

    # Bridge also enforces 1F < 50% -> slab_1st area (slab_area=205.0; net tileable floor_area deducts stair void)
    _, floors_b, _ = build_inputs({
        "structural_levels": 2,
        "gf_area": 240.0,
        "floors": {"gf": {"area": 240.0}, "1f": {"area": 90.0}},
        "schedules": {"slab_1st": {"slab_area": 205.0, "slab_thickness": 0.25}},
    })
    assert floors_b["1f"]["slab_area"] == 205.0
    assert 185.0 <= floors_b["1f"]["floor_area"] <= 195.0
    assert floors_b["1f"]["slab_area"] == 205.0

    # 6. Title-block neck_columns disambiguation beats generic column_layout
    neck_res = _classify_single(
        "COLUMN LAYOUT C1 C2 C3\nFOOTING F1 F2",
        "structural",
        title_block_text="DRAWING TITLE: FOOTING TO TIE BEAM COLUMNS LAYOUT\nSHEET: S-02",
    )
    assert neck_res["detected_type"] == "neck_columns"

    sub_col_res = _classify_single(
        "COLUMN SCHEDULE C1 200x500",
        "structural",
        title_block_text="DRAWING TITLE: SUBSTRUCTURE COLUMNS LAYOUT\nSHEET: S-02A",
    )
    assert sub_col_res["detected_type"] == "neck_columns"


def test_wave1_to_wave6_general_uae_villa_accuracy_rules(tmp_path):
    """Comprehensive unit tests for Waves 1-6 general UAE villa engineering rules:
    1. Upload domain routing (`STRUCTURE.pdf` -> structural, `ARCHITECTURE.pdf` -> architectural).
    2. Official Municipality Area Table extractor (`area_table_extractor.py`).
    3. AutoCAD `%%U` duplicate-text spatial dedup (`<=8pt`) + vertical Schedule-Column removal.
    4. `item_detection_map.py` includes `skirting_1f`, `skirting_2f`, `int_paint_2f`.
    5. `step2_classify.py`: `SWIMMING POOL` in project name does NOT drop villa foundations;
       `SETTINGOUT PLAN` (one word) -> `setting_out`; consecutive `slab_1st` promotes 2nd -> `roof_slab`.
    6. `project_boq_bridge.py`: excludes `NC`/`SC` stub/stiffener columns from superstructure floors;
       net tileable `floor_area` deducts wall footprint while keeping Gross `slab_area` & `gf_area`;
       type-only door schedule guard falls back to room-by-room plan count.
    7. `data_review.py`: Orthogonal Polygon Perimeter Theorem (`ext_perimeter >= 2*(L+W)` for verified bbox)
       & rejects impossible `< 0.60m` excavation_depth.
    8. `step3_extract.py`: recognizes UAE wet spellings `LAUNDARY` and `W/C` and excludes outdoor pools/parking."""
    import fitz
    from api.routers.upload import classify_upload_domain
    from api.routers.extraction import _dedup_pdf_words_by_pos, _exclude_schedule_column
    from api.routers.data_review import reconstruct_project_inputs
    from engine.item_detection_map import DRAWING_ITEMS_MAP
    from engine.project_boq_bridge import build_inputs, _columns_for_floor, _doors
    from workflow.area_table_extractor import extract_areas_from_arch_pdfs
    from workflow.step2_classify import classify_pages_hybrid
    from workflow.step3_extract import _finishes_from_rooms
    from _pdf_utils import normalize_mark

    # 1. Upload domain routing
    assert classify_upload_domain("STRUCTURE.pdf", "architectural") == "structural"
    assert classify_upload_domain("ARCHITECTURE_VILLA.pdf", "structural") == "architectural"

    # 2. Official Municipality Area Table PDF extraction
    at_pdf = tmp_path / "area_calc.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=842, height=595)
    pg.insert_text((50, 80), "AREA CALCULATION SCHEDULE\nPLOT AREA : 754.55 SQ.M\nGROUND FLOOR AREA : 223.03 SQ.M\nFIRST FLOOR AREA : 237.20 SQ.M\nTOTAL INTERLOCK AREA : 459.18 SQ.M", fontsize=11)
    doc.save(str(at_pdf))
    doc.close()
    at_res = extract_areas_from_arch_pdfs([str(at_pdf)])
    assert at_res["plot_area"] == 754.55
    assert at_res["gf_area"] == 223.03
    assert at_res["f1_area"] == 237.20
    assert at_res["interlock_area_m2"] == 459.18

    # 3. AutoCAD duplicate-text dedup + vertical Schedule-Column removal
    fake_words = [
        # Schedule column aligned at x=847 (4 distinct marks -> MUST be removed!)
        (845, 270, 850, 280, "F1"),
        (845, 290, 850, 300, "F2"),
        (845, 310, 850, 320, "F3"),
        (845, 330, 850, 340, "F4"),
        # Layout plan marks (with an AutoCAD %%U duplicate of F1 2pt away!)
        (200, 400, 210, 410, "F1"),
        (201, 401, 211, 411, "F1"),  # duplicate within 8pt -> deduped!
        (350, 400, 360, 410, "F1"),
        (500, 420, 510, 430, "F2"),
        (320, 600, 330, 610, "F3"),
        (600, 620, 610, 630, "F4"),
    ]
    deduped = _dedup_pdf_words_by_pos(fake_words, {"F1", "F2", "F3", "F4"}, normalize_fn=normalize_mark)
    assert len(deduped) == 9  # removed 1 AutoCAD duplicate
    cleaned = _exclude_schedule_column(deduped)
    assert len(cleaned) == 5  # removed all 4 schedule-table marks at x=847!
    assert sum(1 for t, _, _ in cleaned if t == "F1") == 2

    # 4. Detection map skirting_1f / skirting_2f / int_paint_2f
    assert "skirting_1f" in {it["key"] for it in DRAWING_ITEMS_MAP["first_floor_plan"]["items"]}
    assert "skirting_2f" in {it["key"] for it in DRAWING_ITEMS_MAP["second_floor_plan"]["items"]}
    assert "int_paint_2f" in {it["key"] for it in DRAWING_ITEMS_MAP["second_floor_plan"]["items"]}

    # 5. Classification: project-name SWIMMING POOL, one-word SETTINGOUT PLAN, consecutive slab_1st promotion
    p_villa_pool = _classify_single(
        "PROJECT: PROPOSED VILLA G+1+PENTHOUSE+SWIMMING POOL AND BOUNDARY WALL\nFOUNDATIONS LAYOUT\nSCHEDULE OF FOOTINGS\nF1 1.5x1.5",
        "structural",
    )
    assert p_villa_pool["detected_type"] == "foundations"
    p_settingout = _classify_single("SETTINGOUT PLAN\nPLOT LIMIT 25.26 x 30.50", "architectural")
    assert p_settingout["detected_type"] == "setting_out"
    promoted = classify_pages_hybrid(
        [
            {"pdf": "structural", "page_index": 0, "page_num": 1, "detected_type": "slab_1st", "confidence": "high", "text_preview": "GROUND FLOOR SLAB"},
            {"pdf": "structural", "page_index": 1, "page_num": 2, "detected_type": "slab_1st", "confidence": "high", "text_preview": "FIRST FLOOR SLAB"},
        ],
        project_cache=None,
    )
    assert promoted[0]["detected_type"] == "slab_1st"
    assert promoted[1]["detected_type"] == "roof_slab"

    # 6. Bridge: NC/SC exclusion, net tileable floor_area vs Gross slab_area, type-only door schedule guard
    cols_gf = _columns_for_floor(
        {"schedules": {"column_schedule": {"columns": [
            {"mark": "NC1", "width_m": 0.2, "length_m": 0.3, "count_gf": 4},
            {"mark": "SC1", "width_m": 0.2, "length_m": 0.2, "count_gf": 8},
            {"mark": "C1", "width_m": 0.2, "length_m": 0.6, "count_gf": 12},
        ]}}},
        "gf",
    )
    assert [c["mark"] for c in cols_gf] == ["C1"]

    base_n, fls_n, _ = build_inputs({
        "structural_levels": 2,
        "gf_area": 240.0,
        "ext_perimeter": 64.0,
        "floors": {"gf": {"area": 240.0, "ext_perimeter": 64.0, "wet_area": 30.0}},
        "walls": {"gf": {"internal_20cm_m": 50.0, "internal_10cm_m": 20.0}},
        "schedules": {},
    })
    assert base_n["gf_area"] == 240.0
    assert fls_n["gf"]["slab_area"] == 240.0
    assert fls_n["gf"]["floor_area"] < 240.0  # wall footprint deducted cleanly!

    doors_out = _doors({"openings": {
        "doors": [{"mark": "D1", "count": 1}, {"mark": "D2", "count": 1}, {"mark": "D3", "count": 1}],
        "totals": {"door_count": 14},
    }})
    assert doors_out == [{"count": 14}]

    # 7. Orthogonal Polygon Perimeter Theorem & <0.60m excavation_depth rejection
    st_ortho = {
        "extraction_results": {
            "str_p1_fnd": {"_ok": True, "drawing_type": "foundations", "longest_length": 19.4, "longest_width": 19.7, "excavation_depth": 0.20},
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 223.0, "ext_perimeter": 64.2},
            "arch_p2_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 750.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st_ortho)
    cad_o = st_ortho["confirmed_auto_data"]
    assert cad_o["ext_perimeter"] == round(2.0 * (19.4 + 19.7), 2)
    assert cad_o["excavation_depth"] is None

    # 8. UAE wet room spellings (`LAUNDARY`, `W/C`) & outdoor pool/parking exclusion
    fin = _finishes_from_rooms({
        "rooms": [
            {"name": "LAUNDARY", "length_m": 4.0, "width_m": 2.5},
            {"name": "W/C", "length_m": 2.0, "width_m": 1.5},
            {"name": "LIVING", "length_m": 6.0, "width_m": 5.0},
            {"name": "SWIMMING POOL", "length_m": 8.0, "width_m": 4.0},
        ]
    })
    assert fin["wet_area"] == 13.0
    assert fin["total_floor_area"] == 43.0  # pool (32m²) excluded!


def test_wave7_pomi_clear_height_subgrade_roof_and_door_preservation():
    """Wave 7 general UAE villa engineering rules (zero changes to item_calculator.py):
    1. Sub-grade datum completion from printed excavation_depth derives real TopTB - TopFtg neck height
       and (TopTB - 0.10) - TopPCC retaining solid block height (preserving BottomTB under deep soil replacement).
    2. Cantilevered roof slab up to 1.65x GF (still <= plot_area) is preserved; over-plot roof falls back to 1F.
    3. POMI/NRM2 clear structural floor height (f2f - slab_above_thk) for per-floor items while keeping
       total_villa_height as full floor-to-floor for external facade plaster.
    4. Tie-beam under-read guard triggers below 1.75x external perimeter.
    5. Printed schedule door count (>= 2) is never shrunk by a partial PDF text count (`count_in_plans`)."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import build_inputs
    from workflow.structural_extractors import compute_subgrade_depths_from_levels

    # 1a. Normal isolated footing: exc=1.25, TopTB=+0.60, BottomTB=0.0, ftg=0.40, pcc=0.10 -> top_pcc=-1.15, top_ftg=-0.75
    #     Clear neck below TB soffit: 0.0 - (-0.75) = 0.75m; solid block to 0.46*(-0.75)+0.54*(-1.15)=-0.966 -> 0.97m
    sub_norm = compute_subgrade_depths_from_levels({
        "ngl_m": 0.0,
        "top_of_tie_beam_m": 0.60,
        "bottom_of_tie_beam_m": 0.0,
        "tb_depth": 0.60,
        "excavation_depth": 1.25,
        "footing_thickness_m": 0.40,
        "neck_column_height": 0.60,
    })
    assert sub_norm["neck_column_height"] == 0.75
    assert sub_norm["solid_block_height"] == 0.93

    # 1b. Deep soil replacement (bot_ftg=-1.0 vs top_pcc=-2.4 -> gap > 0.60m):
    #     FFL=+0.45 -> TopTB=+0.35, BottomTB=-0.25; top_ftg=-0.65 -> clear neck = -0.25 - (-0.65) = 0.40m
    sub_rep = compute_subgrade_depths_from_levels({
        "ngl_m": 0.0,
        "ffl_m": 0.45,
        "bottom_of_footing_m": -1.0,
        "top_of_pcc_m": -2.4,
        "bottom_of_pcc_m": -2.5,
        "footing_thickness_m": 0.35,
        "tb_depth": 0.60,
    })
    assert sub_rep["neck_column_height"] == 0.40
    assert sub_rep["solid_block_height"] == 0.40

    # 2a. Cantilevered roof slab (312.5 m² on 203 m² GF inside 754 m² plot) is preserved (1.54x <= 1.65x)
    st_cant = {
        "extraction_results": {
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 203.0, "ext_perimeter": 68.0},
            "arch_p2_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 754.55},
            "str_p1_roof": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 312.5, "slab_thickness": 0.23},
            "arch_p3_sched": {
                "_ok": True, "drawing_type": "schedules",
                "doors": [
                    {"mark": "D1", "width_m": 1.0, "height_m": 2.2, "count": 5, "count_in_plans": 3},
                    {"mark": "D2", "width_m": 0.9, "height_m": 2.2, "count": 2},
                ],
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st_cant)
    cad_c = st_cant["confirmed_auto_data"]
    assert cad_c["roof_slab_area"] == 312.5
    # 5. Printed schedule count (5) NOT shrunk to partial plan text count (3)!
    assert cad_c["openings"]["totals"]["door_count"] == 7

    # 2b. Over-plot roof candidate falls back to 1F area (225.7 m²), NOT GF area (273.4 m²)
    st_over = {
        "extraction_results": {
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 273.41, "ext_perimeter": 82.1},
            "arch_p2_1f": {"_ok": True, "drawing_type": "first_floor_plan", "total_floor_area": 225.70, "ext_perimeter": 82.1},
            "arch_p3_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 1000.0},
            "str_p1_roof": {"_ok": True, "drawing_type": "roof_slab", "slab_area": 1277.6, "slab_thickness": 0.25},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st_over)
    assert st_over["confirmed_auto_data"]["roof_slab_area"] == 225.70

    # 3 & 4. Clear structural floor height & 1.75x tie-beam minimum ratio
    base_b, floors_b, _ = build_inputs({
        "gf_area": 203.0,
        "gf_height": 4.60,
        "f1_height": 4.60,
        "total_villa_height": 9.20,
        "ext_perimeter": 56.2,
        "tb_total_length": 86.95,  # 1.55x < 1.75x -> raised to 2.2x
        "roof_slab_area": 312.5,
        "plot_area": 754.55,
        "floors": {"gf": {"area": 203.0, "ext_perimeter": 56.2}, "1f": {"area": 203.0, "ext_perimeter": 56.2}},
        "schedules": {
            "slab_1st": {"slab_area": 203.0, "slab_thickness_mm": 280},
            "roof_slab": {"slab_area": 312.5, "slab_thickness_mm": 260},
        },
    })
    assert base_b["total_villa_height"] == 9.20  # Full F2F preserved for external plaster!
    assert floors_b["gf"]["floor_height"] == 4.32  # 4.60 - 0.28 clear structural height!
    assert floors_b["1f"]["floor_height"] == 4.34  # 4.60 - 0.26 clear structural height!
    assert floors_b["roof"]["slab_area"] == 312.5  # Cantilevered roof preserved in bridge too!
    assert base_b["tb_total_length"] == round(56.2 * 2.0, 2)


def test_wave8_to_12_accuracy_and_reliability_invariants():
    """Waves 8-12 general engineering & production reliability invariants:
    1. 400 API_KEY_INVALID permanently disables only the broken key across all models.
    2. Starred marks (C3*, F1*) preserved when distinct from unstarred marks in PDF word dedup.
    3. Wall H+V grid-sweep sum_wall_segments(): deduplicates across axes and enforces structural-core
       20cm invariant even when wall_thickness_printed=True with 0m of 20cm walls.
    4. Classification: ROOF FLOOR COLUMN LAYOUT beats stale FIRST FLOOR COLUMN text in title block;
       GROUND FLOOR SLAB LAYOUT classifies as slab_1st; ELEVATION E1-E4 classifies as elevations.
    5. Data review: detected_type beats stale cached drawing_type; dedicated Boundary Wall sheet
       length is never overwritten by full plot perimeter; raw agreeing GF/1F ext_perimeter is
       preserved against oversized foundations bbox; tiny <55m² accessory plan never overrides main GF;
       enclosed room doors recover count when type-only schedule lacks vector counts.
    6. Bridge: Structural Load-Path GF column cap, Vision-only footing equilibrium guard, C0 neck/super
       handling, Bay-Grid tie-beam geometry, and 0.24m slab-thickness deduction for drop beams."""
    from utils.key_manager import KeyManager, is_invalid_api_key_error
    from api.routers.extraction import _dedup_pdf_words_by_pos
    from api.routers.data_review import reconstruct_project_inputs
    from workflow.wall_extractor import sum_wall_segments
    from engine.project_boq_bridge import build_inputs

    # 1. Invalid API key detection & per-key ban
    assert is_invalid_api_key_error("400 INVALID_ARGUMENT API_KEY_INVALID API key not valid")
    assert not is_invalid_api_key_error("400 INVALID_ARGUMENT unknown field thinking_budget")
    km = KeyManager(["BAD_KEY", "GOOD_KEY"])
    km.mark_key_invalid("BAD_KEY")
    assert all(u["exhausted"] for (k, _), u in km._usage.items() if k == "BAD_KEY")
    assert all(not u["exhausted"] for (k, _), u in km._usage.items() if k == "GOOD_KEY")

    # 2. Starred structural mark preservation (C3* distinct from C3)
    words = [
        (10.0, 10.0, 20.0, 18.0, "C3", 0, 0, 0),
        (50.0, 10.0, 62.0, 18.0, "C3*", 0, 0, 0),
    ]
    deduped = _dedup_pdf_words_by_pos(words, target_marks={"C3", "C3*"})
    tokens = [tok for tok, _, _ in deduped]
    assert tokens.count("C3") == 1 and tokens.count("C3*") == 1

    # 3. H+V wall segments + Structural Core 20cm Invariant (0m 20cm impossible on villa floor!)
    ws_out = sum_wall_segments({
        "wall_system": "heavy_10cm",
        "wall_thickness_printed": True,
        "horizontal_walls": [
            {"between": "Majlis / Entrance Hall", "length_m": 5.0, "thickness_cm": 10},
            {"between": "Bath / Dress", "length_m": 2.4, "thickness_cm": 10},
        ],
        "vertical_walls": [
            {"between": "Entrance Hall / Majlis", "length_m": 5.0, "thickness_cm": 10},  # duplicate across axis
            {"between": "Bedroom / Bath", "length_m": 2.6, "thickness_cm": 10},
        ],
    })
    assert ws_out["int_walls_20cm_m"] == 5.0
    assert ws_out["int_walls_10cm_m"] == 5.0

    # 4. Structural & Architectural classification fixes
    res_rc = _classify_single(
        "ROOF FLOOR COLUMN LAYOUT\nFIRST FLOOR COLUMN LAYOUT",
        "structural",
        title_block_text="DRAWING TITLE: ROOF FLOOR COLUMN LAYOUT\nFIRST FLOOR COLUMN LAYOUT",
    )
    assert res_rc["detected_type"] == "columns_roof"
    res_gfs = _classify_single(
        "GROUND FLOOR SLAB LAYOUT\nSLAB THK 250MM",
        "structural",
        title_block_text="DRAWING TITLE: GROUND FLOOR SLAB LAYOUT",
    )
    assert res_gfs["detected_type"] == "slab_1st"
    res_el = _classify_single(
        "ELEVATION E1\nELEVATION E2\nF.F.L +0.60\nF.F.L +4.20",
        "architectural",
        title_block_text="DRAWING TITLE: ELEVATION E1 & E2",
    )
    assert res_el["detected_type"] == "elevations"

    # 5. Data review invariants: detected_type priority, BoundaryWall protection, agreeing ep, <55m2 accessory guard
    st = {
        "extraction_results": {
            "str_p4_gf": {
                "_ok": True, "drawing_type": "ground_columns", "detected_type": "ground_columns",
                "columns": [{"mark": "C1", "width_m": 0.2, "length_m": 0.6, "count": 6}],
            },
            "str_p5_1f": {
                "_ok": True, "drawing_type": "columns_1f", "detected_type": "columns_1f",
                "columns": [{"mark": "C1", "width_m": 0.2, "length_m": 0.6, "count": 6}],
            },
            "str_p6_roof": {
                "_ok": True, "drawing_type": "columns_1f", "detected_type": "columns_roof",  # stale cache drawing_type!
                "columns": [{"mark": "C1", "width_m": 0.2, "length_m": 0.6, "count": 2}],
            },
            "str_p7_fnd": {
                "_ok": True, "drawing_type": "foundations", "detected_type": "foundations",
                "longest_length": 15.3, "longest_width": 15.9,
                "footings": [{"mark": "F1", "width": 2.0, "length": 2.0, "depth": 0.4, "count": 6}],
            },
            "arch_p1_site": {
                "_ok": True, "drawing_type": "setting_out", "detected_type": "setting_out",
                "plot_length_m": 35.0, "plot_width_m": 32.0, "plot_area": 1120.0,
                "compound_length": 32.0, "_from_boundary_wall_sheet": True,
            },
            "arch_p2_gf": {
                "_ok": True, "drawing_type": "ground_floor_plan", "detected_type": "ground_floor_plan",
                "total_floor_area": 184.0, "ext_perimeter": 56.2,
                "rooms": [
                    {"name": "Bedroom 1", "area_m2": 20.0},
                    {"name": "Bath 1", "area_m2": 5.0},
                    {"name": "Kitchen", "area_m2": 16.0},
                    {"name": "Majlis", "area_m2": 30.0},
                ],
            },
            "arch_p3_guard": {
                "_ok": True, "drawing_type": "ground_floor_plan", "detected_type": "ground_floor_plan",
                "total_floor_area": 14.15, "ext_perimeter": 16.4,
            },
            "arch_p4_1f": {
                "_ok": True, "drawing_type": "first_floor_plan", "detected_type": "first_floor_plan",
                "total_floor_area": 184.0, "ext_perimeter": 56.2,
                "rooms": [{"name": "Master Bedroom", "area_m2": 24.0}, {"name": "Bath 2", "area_m2": 6.0}],
            },
            "arch_p5_sched": {
                "_ok": True, "drawing_type": "schedules", "detected_type": "schedules",
                "doors": [{"mark": "D1", "width_m": 1.0, "height_m": 2.2, "count": 1}, {"mark": "D2", "width_m": 0.9, "height_m": 2.2, "count": 1}, {"mark": "D3", "width_m": 0.8, "height_m": 2.2, "count": 1}],
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st)
    cad = st["confirmed_auto_data"]
    c1_row = next(c for c in cad["schedules"]["column_schedule"]["columns"] if c["mark"] == "C1")
    assert c1_row["count_1f"] == 6 and c1_row["count_roof"] == 2
    assert cad["compound_length"] == 32.0  # Dedicated Boundary Wall sheet NOT overwritten to 134m!
    assert cad["ext_perimeter"] == 56.2  # Agreeing raw GF & 1F perimeter preserved!
    assert cad["floors"]["gf"]["area"] == 184.0  # Tiny 14.15m² guard room skipped!
    assert cad["openings"]["totals"]["door_count"] == 6  # Enclosed room doors > 3 type-only rows!

    # 6. Bridge invariants: Bay-Grid tie beam & Vision-only footing equilibrium & C0 exclusion
    base, floors, _ = build_inputs({
        "longest_length": 18.0,
        "longest_width": 16.0,
        "gf_area": 240.0,
        "ext_perimeter": 68.0,
        "tb_total_length": 40.0,
        "floors": {"gf": {"area": 240.0, "ext_perimeter": 68.0}},
        "schedules": {
            "foundation": {"footings": [{"mark": "F1", "width": 2.0, "length": 2.0, "depth": 0.4, "count": 30}]},
            "column_schedule": {
                "columns": [
                    {"mark": "C0", "width_m": 0.2, "length_m": 0.3, "count_neck": 2, "count_gf": 2},
                    {"mark": "C1", "width_m": 0.2, "length_m": 0.6, "count_neck": 16, "count_gf": 20},
                ]
            },
        },
    })
    # C0 excluded from GF superstructure; C1 capped at count_neck=16!
    gf_cols = floors["gf"]["columns_schedule"]
    assert all(c["mark"] != "C0" for c in gf_cols)
    assert next(c for c in gf_cols if c["mark"] == "C1")["count"] == 16
    # Vision-only footings (30 > 18 * 1.15) scaled back to base column count!
    assert sum(f["count"] for f in base["foundations_schedule"]) <= 20
    # Bay-Grid tie-beam length raised above under-read 40m
    assert base["tb_total_length"] >= 68.0 * 1.45


def test_pomi_rectified_equations_road_base_parapet_sliding_doors_and_slenderness():
    """Verify Wave 1-6 general UAE villa POMI/NRM2 engineering rules:
    1. Polygon-aware Minkowski excavation area & road_base_under_sog vs under_footings.
    2. Parapet type strict BOQ compliance (block_only, rc_parapet_wall, block_with_rc_coping).
    3. Concrete blinding regex ('75mm CONCRETE BLINDING') & road_base under footings excavation depth.
    4. Sliding glass doors (SD1) routed to glazing/windows (excluded from wood doors).
    5. BS 5628 wall slenderness (>= 3.65m unprinted partition -> 20cm) & site conservation interlock guard.
    6. Tie-beam over-read upper cap (> 2.18 * ext_perimeter)."""
    from engine.item_calculator import calculate_item
    from engine.project_boq_bridge import build_inputs
    from workflow.structural_extractors import (
        extract_subgrade_from_pdf_text,
        compute_subgrade_depths_from_levels,
    )
    from workflow.wall_extractor import sum_wall_segments
    from api.routers.data_review import reconstruct_project_inputs

    # 1. Road base under SOG vs under footings
    assert abs(calculate_item("road_base", {"gf_area": 220.0, "ext_perimeter": 78.0, "road_base_thickness": 0.20, "road_base_under_sog": True}) - 44.0) < 0.1
    assert calculate_item("road_base", {"gf_area": 170.0, "ext_perimeter": 56.0, "road_base_thickness": 0.25, "road_base_under_sog": False}) > 50.0

    # 2. Parapet type strict compliance
    assert calculate_item("parapet_concrete", {"roof_perimeter": 60.0, "parapet_type": "block_only", "parapet_height": 1.2}) == 0.0
    assert calculate_item("parapet_block_work", {"roof_perimeter": 60.0, "parapet_type": "block_only", "parapet_height": 1.2}) == 72.0
    assert calculate_item("parapet_concrete", {"roof_perimeter": 60.0, "parapet_type": "block_with_rc_coping", "parapet_height": 1.2}) == 2.4
    assert calculate_item("parapet_block_work", {"roof_perimeter": 60.0, "parapet_type": "block_with_rc_coping", "parapet_height": 1.2}) == 60.0
    assert calculate_item("parapet_concrete", {"roof_perimeter": 60.0, "parapet_type": "rc_parapet_wall", "parapet_height": 1.2, "parapet_thickness": 0.20}) == 14.4
    assert calculate_item("parapet_block_work", {"roof_perimeter": 60.0, "parapet_type": "rc_parapet_wall", "parapet_height": 1.2}) == 0.0

    # 3. 75mm CONCRETE BLINDING regex & road_base under footings excavation depth
    rx = extract_subgrade_from_pdf_text("2. 75mm CONCRETE BLINDING GRADE C10/20 IS TO BE PLACED UNDER FOOTINGS")
    assert rx["pcc_thickness_m"] == 0.075
    sub_rb = compute_subgrade_depths_from_levels({
        "ngl_m": 0.0, "ffl_m": 0.70, "top_of_tie_beam_m": 0.60, "bottom_of_tie_beam_m": 0.0,
        "bottom_of_pcc_m": -1.0, "road_base_thickness_m": 0.25, "road_base_under_sog": False,
        "footing_thickness_m": 0.40, "tb_depth": 0.60,
    })
    assert sub_rb["excavation_depth"] == 1.25  # 1.00m to PCC + 0.25m road base below PCC!

    # 4 & 5. Sliding glass door SD1 -> windows + Site conservation interlock guard
    st = {
        "extraction_results": {
            "arch_p1_site": {"_ok": True, "drawing_type": "setting_out", "plot_area": 760.0, "interlock_area_m2": 65.0, "landscape_pool_area_m2": 380.0},
            "arch_p2_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 120.0, "ext_perimeter": 48.0},
            "arch_p3_sched": {
                "_ok": True, "drawing_type": "schedules",
                "doors": [
                    {"mark": "D1", "width_m": 1.0, "height_m": 2.2, "count": 10},
                    {"mark": "SD1", "width_m": 2.0, "height_m": 3.0, "count": 1},
                ],
                "windows": [{"mark": "W1", "width_m": 2.0, "height_m": 2.0, "count": 5}],
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st)
    cad = st["confirmed_auto_data"]
    assert cad["openings"]["totals"]["door_count"] == 10  # SD1 excluded from wood doors
    assert cad["openings"]["totals"]["window_area"] == 26.0  # 20.0 + 6.0 (SD1)
    assert "interlock_area_m2" not in cad  # partial 65 m² dropped so bridge uses plot - gf - landscape!

    # 5b. BS 5628 slenderness rule: unprinted 4.9m partition reclaimed to 20cm; short 2.0m bath divider stays 10cm
    wres = sum_wall_segments({
        "wall_system": "balanced", "wall_thickness_printed": False,
        "segments": [
            {"between": "Bedroom / Bath-Dress", "length_m": 4.9, "thickness_cm": 10},
            {"between": "Bath / Dress", "length_m": 2.0, "thickness_cm": 10},
            {"between": "Bedroom / Living", "length_m": 5.0, "thickness_cm": 20},
        ],
    })
    assert wres["int_walls_20cm_m"] == 9.9
    assert wres["int_walls_10cm_m"] == 2.0

    # 6. Tie-beam over-read upper cap (> 2.18 * ext_perimeter)
    base, _, _ = build_inputs({
        "longest_length": 15.0, "longest_width": 14.0, "gf_area": 200.0,
        "ext_perimeter": 60.0, "tb_total_length": 175.0,
        "floors": {"gf": {"area": 200.0, "ext_perimeter": 60.0}},
    })
    assert base["tb_total_length"] <= 60.0 * 2.05


def test_wave7c_parapet_ssl_buildup_rc_section_height_consistency_and_arch_perimeter():
    """Wave 7B/7C general UAE villa engineering rules:
    1. Roof SSL vs Roof FFL screed/WP buildup lifts parapet blockwork to structural SSL height.
    2. Localized cantilevered RC parapet section (parapet_rc_wall_section_area_m2) adds real concrete
       while full-perimeter misreads are rejected.
    3. Upper vertical consistency guard reconciles stale top-of-parapet elevation typos when no
       roof stair-room exists.
    4. Agreeing GF/1F architectural plans scale proportionally to official gf_area rather than
       adopting wider spread-footing bounding-box overhang.
    5. Bare 'SD' sliding glass door marks route to windows and survive vector opening merge.
    6. Explicit false_ceiling_height_m caps wet-area wall tiling height."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.item_calculator import calculate_item
    from engine.project_boq_bridge import compute_all_quantities

    # 1 & 2. Parapet concrete with cantilevered RC section + SSL buildup on parapet blockwork
    p_inp = {
        "roof_perimeter": 62.53,
        "parapet_height": 1.20,
        "roof_screed_buildup_m": 0.20,
        "parapet_rc_wall_length_m": 5.40,
        "parapet_rc_wall_height_m": 1.40,
        "parapet_rc_wall_section_area_m2": 0.385,
        "parapet_curb_length_m": 16.50,
    }
    # RC: 5.4*0.385=2.079 + coping: (62.53-5.4)*0.04=2.285 + curbs: 16.5*0.04=0.66 => 5.02 m³
    assert abs(calculate_item("parapet_concrete", p_inp) - 5.02) < 0.05
    # Block: (62.53-5.4) * (1.20 + 0.20 - 0.20) = 57.13 * 1.20 = 68.56 m²
    assert abs(calculate_item("parapet_block_work", p_inp) - 68.56) < 0.05

    # 3 & 4 & 5 & 6. Full reconstruct_project_inputs end-to-end check
    st = {
        "extraction_results": {
            "str_fnd": {"_ok": True, "drawing_type": "foundations", "longest_length": 16.94, "longest_width": 16.20},
            "str_roof": {
                "_ok": True, "drawing_type": "roof_slab", "slab_area": 209.42, "roof_perimeter": 57.9,
                "parapet_rc_wall_length_m": 56.0,  # bogus full-perimeter copy -> must be rejected!
                "parapet_rc_wall_height_m": 1.40,
                "roof_ssl_candidates_m": [8.35],
            },
            "arch_gf": {
                "_ok": True, "drawing_type": "ground_floor_plan",
                "overall_length_m": 14.80, "overall_width_m": 14.15, "ext_perimeter": 57.9,
                "total_floor_area": 233.44, "wet_area": 30.0, "wet_perimeter": 40.0,
                "dry_perimeter": 120.0,
                "rooms": [
                    {"name": "Living", "length_m": 10.0, "width_m": 5.0, "area_m2": 50.0, "is_wet": False},
                    {"name": "Front Porch", "length_m": 4.0, "width_m": 3.0, "area_m2": 12.0, "is_wet": False},
                ],
            },
            "arch_1f": {
                "_ok": True, "drawing_type": "first_floor_plan",
                "overall_length_m": 14.15, "overall_width_m": 14.80, "ext_perimeter": 57.9,
                "total_floor_area": 244.27, "wet_area": 20.0, "wet_perimeter": 30.0,
            },
            "arch_sec": {
                "_ok": True, "drawing_type": "sections",
                "ngl_level": 0.0, "ffl_level": 0.35, "gf_height_m": 4.05, "f1_height_m": 4.15,
                "roof_ffl_m": 8.55, "parapet_height_m": 1.20, "total_villa_height_m": 10.85,
                "false_ceiling_height_m": 3.00,
            },
            "arch_sched": {
                "_ok": True, "drawing_type": "schedules",
                "doors": [
                    {"mark": "D1", "width_m": 1.0, "height_m": 2.2, "count": 10},
                    {"mark": "SD", "width_m": 4.0, "height_m": 2.4, "count": 2},
                ],
                "windows": [{"mark": "W1", "width_m": 1.5, "height_m": 2.0, "count": 4}],
            },
        },
        "_vector_openings": {
            "doors": [{"mark": "D1", "width_m": 1.0, "height_m": 2.2, "count": 10}],
            "windows": [{"mark": "W1", "width_m": 1.5, "height_m": 2.0, "count": 4}],
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(st)
    cad = st["confirmed_auto_data"]
    # Upper vertical consistency guard: 10.85 -> 8.55 + 1.20 = 9.75
    assert cad["total_villa_height"] == 9.75
    # Roof screed buildup: 8.55 - 8.35 = 0.20m
    assert cad["roof_screed_buildup_m"] == 0.20
    # Full-perimeter RC parapet misread (56.0 >= 0.85 * 57.9) rejected
    assert not cad.get("parapet_rc_wall_length_m")
    # Arch-agreed area-scaled perimeter (~61.13m) beats wider foundation-spread bbox (66.28m)
    assert 60.5 <= cad["ext_perimeter"] <= 62.0
    assert 62.0 <= cad["floors"]["1f"]["ext_perimeter"] <= 63.2
    # Bare 'SD' sliding glass door preserved as window across vector openings merge (12.0 + 19.2 = 31.2 m²)
    assert cad["openings"]["totals"]["door_count"] == 10
    assert abs(cad["openings"]["totals"]["window_area"] - 31.2) < 0.05
    # False ceiling height propagated & caps wall tiles (3.0 - 0.20 = 2.80m instead of 4.05 - 0.50 = 3.55m)
    assert cad["false_ceiling_height_m"] == 3.0
    wt_capped = calculate_item("wall_tiles_gf", {"wet_perimeter": 40.0, "floor_height": 4.05, "false_ceiling_height_m": 3.0})
    assert abs(wt_capped - round(40.0 * 2.80 * 0.93, 2)) < 0.05
    # Outdoor Front Porch (14m) deducted from GF dry_perimeter (120 - 14 = 106m)
    assert abs(cad["floors"]["gf"]["dry_perimeter"] - 106.0) < 0.1












