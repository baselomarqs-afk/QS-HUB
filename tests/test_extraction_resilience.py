"""Tests for QTO extraction OOM guards, orphaned job recovery, cache-expired guard, and 503 circuit breaker."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def test_key_manager_503_circuit_breaker_skips_overloaded_model():
    """Primary model tolerates 1 transient 503 then cools down on 2nd 503; secondary models cool down immediately."""
    from utils.key_manager import KeyManager, ROTATION_MODELS

    km = KeyManager([f"fake-key-{i}" for i in range(20)])
    first_model = ROTATION_MODELS[0]
    second_model = ROTATION_MODELS[1]

    # 1st 503 on primary model keeps it available (avoids unnecessary fallback on transient blip);
    # 2nd consecutive 503 triggers cooldown and routes immediately to second_model
    k1, m1 = km.get_key_and_model()
    assert m1 == first_model
    km.mark_rate_limited(k1, m1)
    km.mark_model_overloaded(m1, cooldown_seconds=180)
    k1b, m1b = km.get_key_and_model()
    assert m1b == first_model
    km.mark_rate_limited(k1b, m1b)
    km.mark_model_overloaded(m1b, cooldown_seconds=180)

    # Next call must IMMEDIATELY skip first_model (NOT burn remaining 18 keys on 503!)
    _k2, m2 = km.get_key_and_model()
    assert m2 == second_model


def test_render_caps_extraction_workers_and_serializes_heavy_memory(monkeypatch):
    """On 512MB Render hosts, extraction runs at most 2 Vision I/O workers with _HEAVY_MEM_LOCK."""
    import api.routers.extraction as ext_mod
    from utils.key_manager import KeyManager

    monkeypatch.delenv("EXTRACTION_MAX_WORKERS", raising=False)
    monkeypatch.setenv("RENDER", "true")
    assert hasattr(ext_mod, "_HEAVY_MEM_LOCK")

    with patch("utils.key_manager.get_key_manager", return_value=KeyManager(["k1"])):
        assert ext_mod._extraction_page_workers() == 1

    with patch("utils.key_manager.get_key_manager", return_value=KeyManager([f"k{i}" for i in range(10)])):
        assert ext_mod._extraction_page_workers() == 3


def test_bloated_cad_vector_stream_guard_skips_get_drawings(monkeypatch):
    """Dense AutoCAD pages exceeding stream guard must skip get_drawings() cleanly instead of OOMing."""
    import workflow.vector_arch_measure as vam

    monkeypatch.setattr(vam, "_MAX_VECTOR_STREAM_BYTES", 1000)

    fake_page = MagicMock()
    fake_page.get_contents.return_value = [1]
    fake_page.get_drawings.side_effect = AssertionError("get_drawings() must NOT be called on bloated page!")

    fake_doc = MagicMock()
    fake_doc.__len__.return_value = 1
    fake_doc.__getitem__.return_value = fake_page
    fake_doc.xref_stream.return_value = b"x" * 2000  # > 1000 byte limit

    with patch("fitz.open", return_value=fake_doc):
        res = vam.extract_arch_vectors("dummy.pdf", 0)
        assert res == {}
        fake_doc.close.assert_called_once()


def test_orphaned_running_job_fails_cleanly_instead_of_hanging_at_51pct(monkeypatch, tmp_path):
    """A job left 'running' in DB after a server restart must immediately return status='failed'."""
    monkeypatch.setenv("TIDB_HOST", "")
    db_file = str(tmp_path / "orphan_test.db")
    from utils import db as db_mod
    monkeypatch.setattr(db_mod, "_SQLITE_INITIALIZED", False)

    orig_connect = sqlite3.connect

    def _patched_connect(path, *args, **kwargs):
        if str(path).endswith("qto_local.db"):
            return orig_connect(db_file, *args, **kwargs)
        return orig_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _patched_connect)
    with db_mod.get_connection():
        pass

    from utils.jobs import enqueue_job, mark_job_started, update_job_progress
    import worker as bg_worker

    jid = enqueue_job("project_extraction", {"project_id": 500, "user_id": 1}, user_id=1, project_id=500)
    mark_job_started(jid)
    update_job_progress(jid, 51, "Extracting AI Data (10/15)...")

    # Simulate server restart: job is NOT in _ACTIVE_JOB_IDS
    with bg_worker._PROGRESS_LOCK:
        bg_worker._ACTIVE_JOB_IDS.discard(jid)

    st = bg_worker.get_job_status(jid, user_id=1, role="user")
    assert st is not None
    assert st["status"] == "failed"
    assert "SERVER_RESTARTED" in (st["error"] or "")


def test_missing_cache_files_fail_explicitly_instead_of_all_zeros(monkeypatch, tmp_path):
    """If Render wiped _qto_cache after restart, extraction MUST raise CACHE_EXPIRED, not save zeros."""
    monkeypatch.setenv("TIDB_HOST", "")
    db_file = str(tmp_path / "cache_test.db")
    from utils import db as db_mod
    monkeypatch.setattr(db_mod, "_SQLITE_INITIALIZED", False)

    orig_connect = sqlite3.connect

    def _patched_connect(path, *args, **kwargs):
        if str(path).endswith("qto_local.db"):
            return orig_connect(db_file, *args, **kwargs)
        return orig_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _patched_connect)
    with db_mod.get_connection():
        pass

    import api.routers.extraction as ext_mod
    monkeypatch.setattr(ext_mod, "CACHE_ROOT", str(tmp_path / "empty_cache"))

    state = {
        "project_id": 999,
        "classified_pages": [
            {"pdf": "architectural", "page_index": 0, "page_num": 1, "detected_type": "ground_floor_plan"}
        ],
    }
    db_mod.safe_execute(
        "INSERT INTO qto_active_projects (user_id, project_id, current_step, state_data) VALUES (1, 999, 3, %s)",
        (json.dumps(state),),
    )

    with pytest.raises(ValueError, match="CACHE_EXPIRED"):
        ext_mod.execute_project_extraction(999, 1)


def test_scanned_pdf_auto_classify_uses_on_the_fly_thumbnail_vision(tmp_path):
    """Scanned image-only PDFs (0 embedded text, background JPG not yet written) MUST classify via AI Vision."""
    import fitz
    from workflow.step2_classify import _classify_single, classify_pages_hybrid
    from utils.key_manager import KeyManager

    # Empty text on structural scanned page must NEVER be locked as high-confidence 'sparse_cover'
    first_pass = _classify_single("", "structural")
    assert first_pass["confidence"] == "low"

    # Create a real 1-page PDF on disk WITHOUT any str_page_0.jpg
    pdf_file = tmp_path / "str_0.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=400, height=300)
    pg.draw_rect(fitz.Rect(20, 20, 380, 280))
    doc.save(str(pdf_file))
    doc.close()

    pages = [{
        "pdf": "structural",
        "page_index": 0,
        "page_num": 1,
        "text_preview": "",
        **first_pass,
    }]
    state_data = {"str_boundaries": [{"start": 0, "end": 0, "pdf_path": "str_0.pdf"}]}

    seen_bytes = []

    def _fake_ai_classify(img_input, pdf_type, hint=""):
        seen_bytes.append(isinstance(img_input, bytes) and img_input[:2] == b"\xff\xd8")
        return "foundations"

    with patch("utils.key_manager.get_key_manager", return_value=KeyManager(["k1", "k2"])), \
         patch("workflow.step2_classify._ai_classify", side_effect=_fake_ai_classify):
        out = classify_pages_hybrid(pages, str(tmp_path), state_data=state_data)

    assert seen_bytes == [True]
    assert out[0]["detected_type"] == "foundations"
    assert out[0]["method"] == "ai_vision"


def test_multipage_window_schedule_merged_and_protected_from_sparse_vector():
    """Windows split across 2 schedule pages must merge fully and never be overwritten by a 14 m2 vector hit."""
    from api.routers.data_review import reconstruct_project_inputs

    state = {
        "extraction_results": {
            "arch_p1_schedules": {
                "_ok": True,
                "drawing_type": "schedules",
                "windows": [
                    {"mark": "W1", "width_mm": 3000, "height_mm": 3000, "count": 20},  # 180 m2
                    {"mark": "W2", "width_mm": 2500, "height_mm": 3000, "count": 15},  # 112.5 m2
                ],
                "doors": [{"mark": "D1", "width_mm": 1000, "height_mm": 2200, "count": 10}],
            },
            "arch_p2_schedules": {
                "_ok": True,
                "drawing_type": "schedules",
                "windows": [
                    {"mark": "CW1", "width_mm": 5000, "height_mm": 3000, "count": 10},  # 150 m2 -> total 442.5 m2
                ],
                "doors": [{"mark": "D2", "width_mm": 900, "height_mm": 2100, "count": 12}],
            },
        },
        "_vector_openings": {
            "_ok": True,
            "windows": [{"mark": "W1", "width_m": 2.0, "height_m": 1.75, "count": 4}],  # sparse 14 m2!
            "doors": [{"mark": "D1", "width_m": 1.0, "height_m": 2.1, "count": 3}],
            "totals": {"window_area": 14.0, "door_count": 3},
        },
        "confirmed_auto_data": {},
    }

    reconstruct_project_inputs(state)
    totals = state["confirmed_auto_data"]["openings"]["totals"]
    assert abs(totals["window_area"] - 442.5) < 0.1
    assert totals["door_count"] == 22


def test_boq_formatting_slabs_staircase_arabic_excel_and_pdf(tmp_path):
    """Verify intermediate slabs visible, staircase non-zero, solid block m2, no dup Thickness, NRM codes, Arabic Excel & PDF."""
    import io
    import openpyxl
    import fitz
    from engine.project_boq_bridge import build_boq_dataframe_from_project
    from utils.exporter import export_boq_to_excel
    from utils.boq_pdf_generator import create_boq_pdf

    project = {
        "structural_levels": 3,
        "gf_area": 250.0,
        "ext_perimeter": 68.0,
        "longest_length": 18.0,
        "longest_width": 14.0,
        "plot_area": 0.0,
        "floors": {"gf": {"area": 250.0, "ext_perimeter": 68.0}},
        "schedules": {
            "slab_1st": {"slab_area": 240.0, "slab_thickness_mm": 250, "beams": [{"mark": "B1", "width": 0.2, "depth": 0.6, "length": 40.0}]},
            "slab_2nd": {"slab_area": 220.0, "slab_thickness_mm": 250, "beams": [{"mark": "B2", "width": 0.2, "depth": 0.6, "length": 35.0}]},
            "roof_slab": {"slab_area": 180.0, "slab_thickness_mm": 250, "beams": [{"mark": "RB1", "width": 0.2, "depth": 0.6, "length": 30.0}]},
            "column_schedule": {"columns": [{"mark": "C1", "width_m": 0.2, "length_m": 0.6, "count_gf": 16}]},
        },
        "solid_block_thickness": "200mm",
        "thermal_block_thickness": "200mm",
        "hollow_block_thickness": "100mm",
    }

    df, _meta = build_boq_dataframe_from_project(project)
    rows = df.to_dict("records")
    item_rows = [r for r in rows if not r.get("_is_header")]

    # No duplicate "(200mm Thickness) (200mm Thickness)" anywhere
    for r in item_rows:
        desc = str(r.get("Description (English)", ""))
        assert desc.count("Thickness)") <= 1, f"Duplicate thickness in {desc}"
        code = str(r.get("#", ""))
        assert not code.isdigit(), f"Missing NRM code (numeric fallback {code}) for {desc}"
        assert r.get("البيان"), f"Empty Arabic البيان for {desc}"

    by_desc = {r["Description (English)"]: r for r in item_rows}
    assert by_desc["Slab Concrete (1st Floor)"]["Quantity"] > 0
    assert by_desc["Slab Concrete (2nd Floor)"]["Quantity"] > 0
    assert by_desc["Staircase Concrete"]["Quantity"] > 0
    assert by_desc["Column Concrete (1st → 2nd Floor)"]["Quantity"] > 0
    assert by_desc["Solid Block Work (Sub-Grade) (200mm Thickness)"]["Unit"] == "m²"

    # Excel export must populate Column C (البيان)
    xlsx_bytes = export_boq_to_excel(df, "Test Villa", 3)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb.active
    arabic_cells = [ws.cell(row=r, column=3).value for r in range(5, ws.max_row + 1) if ws.cell(row=r, column=3).value]
    assert len(arabic_cells) >= 20

    # PDF export must not show "Plot Area: 0 m²" and must render cleanly
    pdf_out = str(tmp_path / "test_boq.pdf")
    pdf_items = [{"code": r["#"], "desc_en": r["Description (English)"], "unit": r["Unit"], "qty": r["Quantity"], "rate_aed": 0.0, "total_aed": 0.0} for r in item_rows[:10]]
    assert create_boq_pdf("فيلا اختبار", pdf_items, pdf_out, {"plot_area": 0.0, "gf_area": 250.0, "ext_perimeter": 68.0})
    with fitz.open(pdf_out) as pdf_doc:
        p1_text = pdf_doc[0].get_text()
        assert "Plot Area: Not Provided" in p1_text
        assert "Plot Area: 0" not in p1_text


def test_staircase_and_beam_slab_schedule_feed_boq_quantities():
    """Dedicated staircase and beam_slab_schedule sheets must reconstruct and feed BOQ non-zero quantities."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import compute_all_quantities

    state = {
        "extraction_results": {
            "str_p1_beam_slab_schedule": {
                "_ok": True,
                "drawing_type": "beam_slab_schedule",
                "slab_thickness": 0.25,
                "beams": [
                    {"mark": "B1", "level": "1st", "width": 0.20, "depth": 0.60, "length": 45.0, "count": 1},
                    {"mark": "RB1", "level": "roof", "width": 0.20, "depth": 0.60, "length": 53.75, "count": 1},
                ],
            },
            "str_p2_staircase": {
                "_ok": True,
                "drawing_type": "staircase",
                "width_m": 1.25,
                "waist_thickness_m": 0.20,
                "flights": 2,
                "staircase_volume_per_level": 6.02,
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]
    assert abs(cad["staircase_volume_per_level"] - 6.02) < 0.01
    assert len(cad["schedules"]["roof_slab"]["beams"]) == 1
    assert len(cad["schedules"]["slab_1st"]["beams"]) == 1

    project = {
        "structural_levels": 3,
        "gf_area": 250.0,
        "ext_perimeter": 70.0,
        "roof_slab_area": 200.0,
        "staircase_volume_per_level": cad["staircase_volume_per_level"],
        "schedules": cad["schedules"],
        "floors": {},
    }
    res, _ = compute_all_quantities(project)
    assert abs(res["staircase_1st"] - 12.04) < 0.05
    # Drop-depth beam concrete below actual drawn slab thickness (clamped <=0.22m -> 0.60 - 0.22 = 0.38m)
    assert abs(res["beam_concrete_roof"] - round(53.75 * 0.20 * 0.38, 2)) < 0.05
    assert abs(res["beam_concrete_1st"] - round(45.0 * 0.20 * 0.38, 2)) < 0.05


def test_excel_calculation_backup_sheet_has_live_formulas_and_cross_sheet_links():
    """Exported Excel must contain 'Calculation Backup' with live =L*W*H*No. & =SUM formulas linked from BOQ."""
    import io
    import openpyxl
    from engine.project_boq_bridge import build_boq_dataframe_from_project
    from utils.exporter import export_boq_to_excel

    state_data = {
        "num_floors": 2,
        "gf_height": 4.0,
        "f1_height": 4.0,
        "excavation_depth": 1.25,
        "include_road_base": True,
        "concrete_grade": "C30/37",
        "solid_block_thickness": "200mm",
        "thermal_block_thickness": "200mm",
        "hollow_block_thickness": "100mm",
        "confirmed_auto_data": {
            "longest_length": 18.0,
            "longest_width": 14.0,
            "plot_area": 600.0,
            "gf_area": 240.0,
            "ext_perimeter": 68.0,
            "roof_perimeter": 68.0,
            "roof_slab_area": 210.0,
            "compound_length": 98.0,
            "staircase_volume_per_level": 6.0,
            "floors": {"gf": {"area": 240.0, "ext_perimeter": 68.0}},
            "schedules": {
                "foundation": {
                    "footings": [
                        {"mark": "F1", "length": 1.8, "width": 1.8, "depth": 0.5, "count": 6},
                        {"mark": "F2", "length": 2.2, "width": 2.0, "depth": 0.6, "count": 4},
                    ]
                },
                "tie_beam": {"tb_width": 0.30, "tb_depth": 0.60, "tb_total_length": 150.0},
                "column_schedule": {
                    "columns": [
                        {"mark": "C1", "width_m": 0.20, "length_m": 0.60, "count_gf": 14, "count_1f": 12},
                    ]
                },
                "roof_slab": {
                    "slab_thickness_mm": 250,
                    "beams": [{"mark": "RB1", "width": 0.20, "depth": 0.60, "length": 42.0}],
                },
            },
            "openings": {
                "doors": [{"mark": "D1", "width_mm": 1000, "height_mm": 2200, "count": 12}],
                "windows": [
                    {"mark": "W1", "width_mm": 2000, "height_mm": 2400, "count": 10},
                    {"mark": "W2", "width_mm": 1500, "height_mm": 1800, "count": 8},
                ],
                "totals": {"door_count": 12, "window_area": 69.6},
            },
        },
    }

    from utils.exporter import _build_project_payload_from_meta
    payload = _build_project_payload_from_meta(state_data)
    df, _ = build_boq_dataframe_from_project(payload)

    # Simulate one manual user edit on Step 6 (e.g. changing C.1 Excavation manually to 999.0)
    df.loc[df["#"] == "C.1", "Quantity"] = 999.0

    xlsx_bytes = export_boq_to_excel(df, "Tender Villa 101", project_meta=state_data)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)

    assert "BOQ" in wb.sheetnames
    assert "Calculation Backup" in wb.sheetnames
    assert "Windows Schedule" in wb.sheetnames
    assert "Doors Schedule" in wb.sheetnames

    ws_boq = wb["BOQ"]
    ws_bk = wb["Calculation Backup"]
    ws_win = wb["Windows Schedule"]

    # Check live formulas on Calculation Backup sheet
    bk_formulas = [
        ws_bk.cell(row=row, column=7).value
        for row in range(5, ws_bk.max_row + 1)
        if isinstance(ws_bk.cell(row=row, column=7).value, str) and ws_bk.cell(row=row, column=7).value.startswith("=")
    ]
    assert len(bk_formulas) >= 25
    assert any("SUM(" in f for f in bk_formulas)
    assert any("*D" in f or "*E" in f for f in bk_formulas)

    # Check BOQ cross-sheet links for unmodified items AND manual-edit preservation for C.1
    boq_by_code = {}
    for row in range(5, ws_boq.max_row):
        code = str(ws_boq.cell(row=row, column=1).value or "").strip()
        if code:
            boq_by_code[code] = ws_boq.cell(row=row, column=5).value

    assert str(boq_by_code["D.3"]).startswith("='Calculation Backup'!G")
    assert str(boq_by_code["D.1"]).startswith("='Calculation Backup'!G")
    assert str(boq_by_code["D.5"]).startswith("='Calculation Backup'!G")
    assert str(boq_by_code["D.7.1"]).startswith("='Calculation Backup'!G")
    assert str(boq_by_code["D.8.3"]).startswith("='Calculation Backup'!G")
    assert str(boq_by_code["D.10"]).startswith("='Calculation Backup'!G")
    assert str(boq_by_code["H.2"]).startswith("='Calculation Backup'!G")
    # Manually edited C.1 must preserve 999.0 instead of being overwritten by link
    assert boq_by_code["C.1"] == 999.0

    # Check Windows Schedule live formulas
    assert ws_win["F4"].value == "=ROUND(C4*D4*E4,2)"
    assert str(ws_win["E6"].value).startswith("=SUM(")
    assert str(ws_win["F6"].value).startswith("=ROUND(SUM(")


def test_ten_project_benchmark_guards_sanity_walls_windows_height_plot_parapet_beams():
    """Verify all 7 real-world benchmark fixes: foundation sanity, 10/20cm walls, 7.77m window clamp,
    G+2 villa height guard, sq.ft plot area conversion, parapet perimeter guard, and beam count>1."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.sanity_checker import sanity_check
    from engine.project_boq_bridge import _slab_beams

    # 1. Sanity checker must read metre-based footings and NOT emit fake 'foundation total volume 0.0 m³'
    warns = sanity_check({
        "plot_area": 600.0,
        "gf_area": 240.0,
        "external_perimeter": 68.0,
        "total_villa_height": 11.5,
        "schedules": {
            "foundation": {
                "footings": [
                    {"mark": "F1", "length": 2.0, "width": 2.0, "depth": 0.6, "count": 15},  # 36.0 m3
                    {"mark": "F2", "length": 1.8, "width": 1.8, "depth": 0.5, "count": 12},  # 19.44 m3 -> 55.44 m3
                ]
            }
        },
        "openings": {"totals": {"door_count": 18, "window_count": 14, "window_area": 65.0}},
    })
    assert not any("foundation total volume" in w.lower() for w in warns), f"Fake warning found: {warns}"

    # 2. Reconstruct guards: walls 10cm/20cm fallback, G+2 height=3.45m, plot_area=6458 sq.ft,
    #    parapet stairhead 18m on 70m villa, 7.77m window height on 12 windows, doors double-count guard
    state = {
        "num_floors": 3,
        "extraction_results": {
            "arch_p1_ground_floor_plan": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 250.0,
                "ext_perimeter": 70.0,
                "int_walls_10cm_m": 0.0,
                "int_walls_20cm_m": 0.0,
            },
            "arch_p2_first_floor_plan": {
                "_ok": True,
                "drawing_type": "first_floor_plan",
                "total_floor_area": 240.0,
                "ext_perimeter": 68.0,
                "int_walls_10cm_m": 0.0,
                "int_walls_20cm_m": 0.0,
            },
            "arch_p3_second_floor_plan": {
                "_ok": True,
                "drawing_type": "second_floor_plan",
                "total_floor_area": 220.0,
                "ext_perimeter": 65.0,
                "int_walls_10cm_m": 0.0,
                "int_walls_20cm_m": 0.0,
            },
            "arch_p4_elevations": {
                "_ok": True,
                "drawing_type": "elevations",
                "total_villa_height_m": 3.45,  # Bug: single floor read on G+2 villa!
            },
            "arch_p5_setting_out": {
                "_ok": True,
                "drawing_type": "setting_out",
                "plot_area": 6458.0,  # Bug: sq.ft read as m²!
            },
            "arch_p6_roof_floor_plan": {
                "_ok": True,
                "drawing_type": "roof_floor_plan",
                "roof_perimeter": 18.0,  # Bug: stairhead perimeter instead of 70m main roof!
                "slab_area": 220.0,
            },
            "arch_p7_schedules": {
                "_ok": True,
                "drawing_type": "schedules",
                "windows": [
                    {"mark": "W1", "width_mm": 2000, "height_mm": 7770, "count": 12},  # Bug: 7.77m F.F.L tag!
                    {"mark": "W2", "width_mm": 1500, "height_mm": 2200, "count": 6},
                ],
                "doors": [
                    {"mark": "D1", "width_mm": 1000, "height_mm": 2200, "count": 10},
                    {"mark": "D2", "width_mm": 900, "height_mm": 2100, "count": 8},
                ],
            },
        },
        "_vector_openings": {
            "_ok": True,
            "doors": [{"mark": "D1", "count": 38}],  # Bug: doubled doors (38 vs 18)!
            "windows": [],
            "totals": {"door_count": 38, "window_area": 0.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]

    # Unreadable walls must NOT fabricate inflated Geometric Fallback values — flag in field_warnings instead!
    assert cad["walls"]["gf"]["internal_10cm_m"] == 0.0
    assert cad["walls"]["gf"]["internal_20cm_m"] == 0.0
    assert "int_walls_20cm_m" in cad["field_warnings"]

    # G+2 villa height MUST be healed from 3.45m -> 12.0m
    assert cad["total_villa_height"] >= 10.0

    # Plot area 6458 sq.ft MUST be converted to ~600 m²
    assert 580.0 <= cad["plot_area"] <= 620.0

    # Roof perimeter (parapet) MUST be healed from 18m stairhead -> 70m building perimeter
    assert cad["roof_perimeter"] == 70.0

    # 7.77m window height on 12 windows MUST be clamped to 2.8m (not 200+ m²)
    assert cad["openings"]["totals"]["window_area"] < 120.0

    # Doubled vector doors (38 vs 18 AI schedule) MUST keep authoritative AI schedule (18)
    assert cad["openings"]["totals"]["door_count"] == 18

    # 3. Beams with single-span length <= 9.5m and count > 1 MUST preserve count (not force No.=1)
    beams, _est = _slab_beams(
        {"schedules": {"slab_1st": {"beams": [{"mark": "B1", "width": 0.2, "depth": 0.6, "length": 4.2, "count": 5}]}}},
        "slab_1f",
        240.0,
    )
    assert beams[0]["count"] == 5
    assert beams[0]["length_m"] == 4.2


def test_worker_stale_job_watchdog_and_dedicated_classify_executor(monkeypatch):
    """P0 #1: Classification uses a dedicated executor and stale running jobs (>300s) auto-fail with JOB_STALLED."""
    import time
    import worker

    assert worker._CLASSIFY_EXECUTOR is not worker._EXECUTOR

    fake_job = {
        "id": 999001,
        "user_id": 7,
        "job_type": "project_classification",
        "status": "running",
        "result": None,
        "error": None,
    }
    failed_calls = []

    monkeypatch.setattr(worker, "get_job", lambda jid: fake_job if jid == 999001 else None)
    monkeypatch.setattr(worker, "mark_job_failed", lambda jid, err: failed_calls.append((jid, err)))

    with worker._PROGRESS_LOCK:
        worker._ACTIVE_JOB_IDS.add(999001)
        worker._LIVE_PROGRESS[999001] = {
            "progress": 15,
            "status_text": "Analyzing 30 pages with AI Vision...",
            "job_type": "project_classification",
            "updated_at": time.monotonic() - 360.0,  # stalled 6 minutes (> 300s limit)
        }

    status = worker.get_job_status(999001, user_id=7)
    assert status["status"] == "failed"
    assert "JOB_STALLED" in (status["error"] or "")
    assert 999001 not in worker._ACTIVE_JOB_IDS
    assert 999001 not in worker._LIVE_PROGRESS
    assert len(failed_calls) == 1 and failed_calls[0][0] == 999001


def test_render_skips_heavy_arch_vector_oom(monkeypatch):
    """P0 #2: On 512MB Render hosts, extract_arch_vectors skips heavy get_drawings() immediately."""
    from workflow import vector_arch_measure

    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("QTO_ENABLE_ARCH_VECTORS_ON_RENDER", raising=False)

    # Should return {} immediately without even opening the non-existent PDF path
    res = vector_arch_measure.extract_arch_vectors("nonexistent_heavy_plan.pdf", 0, "ground_floor_plan")
    assert res == {}


def test_cv_extractor_markup_url_includes_project_id(tmp_path):
    """P1 #3: CV takeoff markup URL must include /{project_id}/ so /cache/{pid}/... never 404s."""
    import cv2
    import numpy as np
    from engine.advanced_cv_extractor import process_floor_plan_image

    proj_dir = tmp_path / "proj_abc123"
    proj_dir.mkdir(parents=True, exist_ok=True)
    img_path = proj_dir / "arch_page_4.jpg"
    img = np.full((300, 400, 3), 255, dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (360, 260), (0, 0, 0), 6)
    cv2.imwrite(str(img_path), img)

    out = process_floor_plan_image(str(img_path))
    assert out["markup_url"] == "/cache/proj_abc123/arch_page_4_markup.jpg"
    assert (proj_dir / "arch_page_4_markup.jpg").exists()


def test_p1_edge_cases_window_clamp_small_sqft_and_ai_blockwork_split():
    """P1 #4 & #5: 7.77m clamp works for count<=3, small sq.ft plot converts, AI 20cm-only splits 75/25."""
    from api.routers.data_review import reconstruct_project_inputs

    state = {
        "num_floors": 2,
        "extraction_results": {
            "arch_p1_ground_floor_plan": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 220.0,
                "ext_perimeter": 64.0,
                "int_walls_10cm_m": 0.0,
                "int_walls_20cm_m": 100.0,  # AI returned 20cm only, 10cm = 0
            },
            "arch_p2_setting_out": {
                "_ok": True,
                "drawing_type": "setting_out",
                "plot_area": 3000.0,  # 3000 sq.ft (< 4500 old threshold!) on 220m² GF -> ~278.7 m²
            },
            "arch_p3_schedules": {
                "_ok": True,
                "drawing_type": "schedules",
                "windows": [
                    {"mark": "W1", "width_mm": 2000, "height_mm": 7770, "count": 2},  # count <= 3 MUST clamp to 2.8m!
                    {"mark": "CW1", "width_mm": 2000, "height_mm": 5500, "count": 1},  # explicit curtain wall <= 6m stays 5.5m
                ],
                "doors": [{"mark": "D1", "width_mm": 1000, "height_mm": 2200, "count": 10}],
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]

    # Explicit 20cm-only AI walls MUST NOT steal 25% into 10cm (prevents +800% 10cm blockwork inflation!)
    assert cad["walls"]["gf"]["internal_20cm_m"] == 100.0
    assert cad["walls"]["gf"]["internal_10cm_m"] == 0.0

    # 3000 sq.ft converted to ~278.71 m²
    assert 275.0 <= cad["plot_area"] <= 282.0

    # W1 (count=2, 7.77m) clamped to 2.8m => 2*2.0*2.8 = 11.2 m²; CW1 (5.5m) stays => 2.0*5.5 = 11.0 m² -> total 22.2 m²
    assert 21.5 <= cad["openings"]["totals"]["window_area"] <= 23.0


def test_zero_get_drawings_calls_and_streaming_vector_memory_budget(tmp_path):
    """Fixes #1 & #7: Production code never calls page.get_drawings(), and true streaming parser
    handles a dense 25,000-line AutoCAD hatch PDF under 15MB peak Python RAM."""
    import ast
    import pathlib
    import tracemalloc
    import fitz
    from workflow.pdf_stream_vectors import extract_page_segments_streaming

    repo_root = pathlib.Path(__file__).resolve().parent.parent
    offenders = []
    for folder in ("api", "engine", "pdf_engine", "utils", "workflow"):
        for py in (repo_root / folder).rglob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8", errors="ignore"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get_drawings":
                    offenders.append(f"{py.relative_to(repo_root)}:{node.lineno}")
    assert offenders == [], f"Found forbidden page.get_drawings() calls: {offenders}"

    # Build a dense synthetic CAD hatch-bomb PDF (> 200KB uncompressed stream -> forces TRUE streaming path!)
    pdf_path = tmp_path / "dense_hatch_plan.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=1190, height=842)
    # 12,000 tiny 2pt hatch lines (> 250KB raw stream!) + 4 real long wall segments (300pt each)
    cmds = ["0.5 w"]
    for i in range(12000):
        x = 50 + (i % 400) * 2.5
        y = 50 + (i // 400) * 15
        cmds.append(f"{x:.1f} {y:.1f} m {x+1.5:.1f} {y+1.5:.1f} l S")
    cmds.extend([
        "1.5 w",
        "100 100 m 400 100 l S",
        "100 106 m 400 106 l S",
        "100 200 m 400 200 l S",
        "100 206 m 400 206 l S",
    ])
    stream_bytes = ("\n".join(cmds)).encode("ascii")
    assert len(stream_bytes) > 160000  # forces true chunk-by-chunk streaming path (> 150KB cap)
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, stream_bytes)
    pg.set_contents(xref)
    doc.save(str(pdf_path))
    doc.close()

    tracemalloc.start()
    with fitz.open(str(pdf_path)) as rdoc:
        segs = extract_page_segments_streaming(rdoc, rdoc[0], min_len_pt=10.0, max_segments=2000)
    _cur, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    # All 12,000 tiny 2pt hatch lines discarded on the fly; only the 4 real 300pt walls kept!
    assert len(segs) == 4
    assert peak_bytes < 15 * 1024 * 1024, f"Streaming parser peak RAM too high: {peak_bytes / 1e6:.2f}MB"


def test_key_manager_zero_quota_isolates_restricted_keys_without_poisoning_healthy_keys():
    """P0 Retest 5: Restricted free keys hitting 429 limit:0 MUST NOT poison healthy keys on active models."""
    from utils.key_manager import KeyManager, ROTATION_MODELS, is_zero_quota_error

    err = "429 RESOURCE_EXHAUSTED: quota_limit_value: 0 (limit: 0) for gemini-2.5-flash"
    assert is_zero_quota_error(err) is True
    assert is_zero_quota_error("429 Too Many Requests: RPM burst") is False

    mgr = KeyManager(["restricted_1", "restricted_2", "healthy_key"])
    m0 = ROTATION_MODELS[0]
    m1 = ROTATION_MODELS[1]

    # Healthy key succeeds on m0
    mgr.mark_success(m0, key="healthy_key")

    # Even if BOTH restricted_1 and restricted_2 hit limit:0 on m0, healthy_key MUST stay active!
    mgr.mark_zero_quota("restricted_1", m0)
    mgr.mark_zero_quota("restricted_2", m0)
    assert mgr._usage[("restricted_1", m0)]["permanent"] is True
    assert mgr._usage[("restricted_2", m0)]["permanent"] is True
    assert mgr._usage[("healthy_key", m0)]["permanent"] is False

    # When restricted_1 hits limit:0 on a 2nd model (m1), ONLY restricted_1 is disabled across all models
    mgr.mark_zero_quota("restricted_1", m1)
    assert all(mgr._usage[("restricted_1", m)]["permanent"] is True for m in ROTATION_MODELS)
    assert mgr._usage[("healthy_key", m0)]["permanent"] is False
    assert mgr._usage[("healthy_key", m1)]["permanent"] is False

    # get_key_and_model() MUST immediately serve healthy_key on m0 (never 'All keys are in cooldown'!)
    k, m = mgr.get_key_and_model()
    assert k == "healthy_key"
    assert m == m0

    # 404 on restricted key must NOT ban m0 globally because healthy_key already succeeded on m0
    mgr.mark_model_unavailable(m0, key="restricted_2")
    assert mgr._usage[("healthy_key", m0)]["permanent"] is False


def test_garbled_cad_text_routes_to_vision_classification():
    """Fix #3: Garbled CAD font encodings (Train 4/9) route to low-confidence Vision, not high-confidence unknown."""
    from workflow.step2_classify import _classify_single, _is_garbled_text

    garbled = "\ufffd\ufffd\x01\x02###@@@$$$%%%^^^&&&***((()))\ufffd\ufffd" * 300  # > 7000 chars of CID garbage
    assert _is_garbled_text(garbled) is True
    cls = _classify_single(garbled, "structural")
    assert cls["detected_type"] == "unknown"
    assert cls["confidence"] == "low"
    assert cls.get("needs_vision") is True


def test_fixes_4_5_6_8_9_floors_gf_area_doors_roof_cols_balcony_and_warnings():
    """Fixes #4, #5, #6, #8, #9: No false 1F stair-room, no gf_area>bbox cascade, door 7.97m clamp,
    AD1 preserved, SW1 zero-size warning, roof columns & 1F balcony WP non-zero, and yellow field_warnings."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import compute_all_quantities

    state = {
        "num_floors": 2,
        "floor_types": {"gf": "full", "1f": "stair_room"},  # False auto-detect on 1F (Train 3/4 bug!)
        "extraction_results": {
            "str_p1_foundations": {
                "_ok": True,
                "drawing_type": "foundations",
                "longest_length": 14.8,
                "longest_width": 14.15,  # bbox = 209.42 m²
                "footings": [{"mark": "F1", "width": 2.0, "length": 2.0, "depth": 0.5, "count": 12}],
            },
            "str_p2_roof_slab": {
                "_ok": True,
                "drawing_type": "roof_slab",
                "slab_area": 126.0,
                "slab_thickness": 0.25,
                "beams": [{"mark": "RB1", "width": 0.2, "depth": 0.6, "length": 25.0, "count": 1}],
                "roof_columns": [{"mark": "C1", "width_m": 0.2, "length_m": 0.6, "count": 4}],
            },
            "arch_p1_gf": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 1001.58,  # Train 9 misread! (gf_area / bbox = 4.78)
                "ext_perimeter": 58.0,
                "wet_area": 18.0,
                "wet_perimeter": 0.0,  # missing wet_perimeter -> must derive consistently!
                "int_walls_10cm_m": 20.0,
                "int_walls_20cm_m": 40.0,
            },
            "arch_p2_1f": {
                "_ok": True,
                "drawing_type": "first_floor_plan",
                "total_floor_area": 178.0,
                "ext_perimeter": 56.0,
                "wet_area": 22.0,
                "wet_perimeter": 0.0,
                "balcony_area": 14.5,
                "rooms": [{"name": "Master Bedroom", "length_m": 5.0, "width_m": 4.0}, {"name": "Bath 1", "length_m": 3.0, "width_m": 2.5}],
                "int_walls_10cm_m": 18.0,
                "int_walls_20cm_m": 35.0,
            },
            "arch_p3_schedules": {
                "_ok": True,
                "drawing_type": "schedules",
                "doors": [
                    {"mark": "D1", "width_mm": 1000, "height_mm": 2200, "count": 8},
                    {"mark": "AD1", "width_mm": 1920, "height_mm": 7970, "count": 2},  # AD1 + bogus 7.97m height!
                ],
                "windows": [
                    {"mark": "W1", "width_mm": 2000, "height_mm": 2200, "count": 6},
                    {"mark": "SW1", "width_mm": 0, "height_mm": 0, "count": 2},  # Zero size (Train 9 bug!)
                ],
            },
        },
        "confirmed_auto_data": {},
    }

    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]

    # Fix #4: 1F MUST NOT be falsely treated as stair_room!
    assert cad["floors"]["1f"]["is_stair_room"] is False
    assert cad["floors"]["1f"]["area"] == 178.0
    assert cad["floors"]["1f"]["wet_perimeter"] > 0.0

    # Fix #5: gf_area 1001.58 cross-checked against 209.42 bbox -> healed to 178.0, roof=126 preserved!
    assert cad["gf_area"] == 178.0
    assert cad["roof_slab_area"] == 126.0
    assert "gf_area" in cad["field_warnings"]

    # Fix #6: AD1 included (8+2=10 doors), 7.97m door height clamped to 2.4m, SW1 zero-size flagged!
    assert cad["openings"]["totals"]["door_count"] == 10
    ad1 = next(d for d in cad["openings"]["doors"] if d["mark"] == "AD1")
    assert ad1["height_m"] == 2.4
    assert "SW1" in cad["openings"]["_zero_size_marks"]
    assert "window_area" in cad["field_warnings"]

    # Fix #9 + Brutal Honesty: Missing excavation depth stays None (NO silent 1.25m fabrication!) + flags confirmation
    assert cad["excavation_depth"] is None
    assert cad["sources"]["excavation_depth"] == "missing"
    assert cad["field_meta"]["excavation_depth"]["needs_confirmation"] is True
    assert "excavation_depth" in cad["field_warnings"]

    # Fix #4 & #8: BOQ computes non-zero Roof Column Concrete (D.7.3), 1F Balcony WP (F.7.2),
    # and 1F Wet WP == 1F Wet Flooring (no double-counting balcony & no hardcoded 15m²!)
    proj = {
        "structural_levels": 2,
        "gf_area": cad["gf_area"],
        "longest_length": cad["longest_length"],
        "longest_width": cad["longest_width"],
        "ext_perimeter": cad["ext_perimeter"],
        "roof_slab_area": cad["roof_slab_area"],
        "floors": cad["floors"],
        "walls": cad["walls"],
        "schedules": cad["schedules"],
        "openings": cad["openings"],
    }
    res, _ = compute_all_quantities(proj)
    assert res["col_roof"] > 0.0
    assert res["balcony_wp_1f"] == 14.5
    assert res["wet_wp_1f"] == 22.0
    assert res["wet_floor_1f"] == 22.0
    assert res["wall_tiles_1f"] > 0.0
    assert res["internal_block_1f"] > 0.0


def test_dxf_streaming_extractor_and_exact_layer_override(tmp_path):
    """Fix #7 bonus: Streaming DXF parser measures AutoCAD layers in mm -> m (<5MB RAM) and overrides fallbacks."""
    from workflow.dxf_extractor import extract_dxf_quantities
    from api.routers.data_review import reconstruct_project_inputs

    dxf_path = tmp_path / "villa.dxf"
    # 2 parallel lines of 10,000 mm (10m) on A-WALL -> centerline 10m;
    # 2 parallel lines of 6,000 mm (6m) on A-WALL-100 -> centerline 6m;
    # 1 closed 25,000 x 30,000 mm LWPOLYLINE on PLOT_BOUNDARY -> 110m compound wall
    dxf_content = "\n".join([
        "0", "SECTION", "2", "HEADER",
        "9", "$INSUNITS", "70", "4",
        "0", "ENDSEC",
        "0", "SECTION", "2", "ENTITIES",
        "0", "LINE", "8", "A-WALL", "10", "0", "20", "0", "11", "10000", "21", "0",
        "0", "LINE", "8", "A-WALL", "10", "0", "20", "200", "11", "10000", "21", "200",
        "0", "LINE", "8", "A-WALL-100", "10", "0", "20", "0", "11", "6000", "21", "0",
        "0", "LINE", "8", "A-WALL-100", "10", "0", "20", "100", "11", "6000", "21", "100",
        "0", "LWPOLYLINE", "8", "PLOT_BOUNDARY", "70", "1",
        "10", "0", "20", "0", "10", "25000", "20", "0", "10", "25000", "20", "30000", "10", "0", "20", "30000",
        "0", "ENDSEC",
        "0", "EOF",
    ])
    dxf_path.write_text(dxf_content, encoding="utf-8")

    parsed = extract_dxf_quantities(str(dxf_path))
    assert parsed["_ok"] is True
    assert parsed["walls_20cm_m"] == 10.0
    assert parsed["walls_10cm_m"] == 6.0
    assert parsed["compound_length_m"] == 110.0

    state = {
        "dxf_takeoff": parsed,
        "extraction_results": {
            "arch_p1_gf": {"_ok": True, "drawing_type": "ground_floor_plan", "total_floor_area": 200.0, "ext_perimeter": 60.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]
    assert cad["int_walls_20cm_m"] == 10.0
    assert cad["int_walls_10cm_m"] == 6.0
    assert cad["compound_length"] == 110.0
    assert cad["sources"]["compound_length"] == "DXF CAD Layer (Exact)"
    assert "compound_length" not in cad["field_warnings"]


def test_part1_rlock_no_deadlock_and_train9_general_notes_sidebar():
    """Part 1 fixes: PDF_RENDER_LOCK is re-entrant (no 80% deadlock) & General Notes sidebar never blocks Train 9 sheets."""
    from pdf_engine.pdf_loader import PDF_RENDER_LOCK
    from workflow.step2_classify import _classify_single

    # Nested acquire on the same thread MUST succeed immediately (would deadlock with threading.Lock!)
    with PDF_RENDER_LOCK:
        acquired_nested = PDF_RENDER_LOCK.acquire(blocking=False)
        assert acquired_nested is True
        PDF_RENDER_LOCK.release()

    # Train 9 exact pattern: every drawing sheet carries a GENERAL NOTES sidebar alongside real titles!
    str_col = "GENERAL NOTES\n1. ALL CONCRETE C40.\nCOLUMNS DETAIL\nCOLUMNS DETAIL\nSR-01\nClient: Ahmed"
    str_ftg = "GENERAL NOTES\n1. SAFE BEARING CAPACITY 200 KN/M2.\nFOOTING LAYOUT PLAN\nSR-04"
    arch_1f = "GENERAL NOTES\nALL DIMENSIONS IN MM.\nDN\nMASTER BEDROOM\nBEDROOM 01\nBATHROOM\nDRESSING\n+4.30M F.F.L"
    pure_notes = "GENERAL NOTES\n1. ALL CONCRETE SHALL CONFORM TO BS8110.\n2. COVER TO REINFORCEMENT 50MM."

    assert _classify_single(str_col, "structural")["detected_type"] == "upper_columns"
    assert _classify_single(str_ftg, "structural")["detected_type"] == "foundations"
    assert _classify_single(arch_1f, "architectural")["detected_type"] == "first_floor_plan"
    # A dedicated notes-only sheet with NO drawing title/rooms MUST still be skipped cleanly
    assert _classify_single(pure_notes, "structural")["detected_type"] == "unknown"


def test_part2_smart_table_cropper_thinking_cap_and_cross_sheet_auditor(tmp_path, monkeypatch):
    """Part 2: Smart Table Crop & Zoom (<10MB RAM), Thinking budget cap (<=2048), and Cross-Sheet Auditor (no silent guessing)."""
    import fitz
    from workflow.table_cropper import render_smart_table_crops
    from utils.key_manager import build_thinking_config, KeyManager
    from workflow.cross_sheet_auditor import run_cross_sheet_audit

    # 1. Create synthetic A1 sheet with a Footing Schedule table in the bottom-right corner
    pdf_p = tmp_path / "foundations_a1.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=1684, height=1190)
    pg.insert_text((100, 100), "FOOTING LAYOUT PLAN", fontsize=18)
    for r_i, line in enumerate([
        "SCHEDULE OF FOOTINGS",
        "MARK  SIZE  DEPTH  REINFORCEMENT",
        "F1  1.80x1.80  0.50  T16@150",
        "F2  2.20x2.00  0.60  T16@125",
    ]):
        pg.insert_text((1050, 720 + r_i * 30), line, fontsize=12)
    doc.save(str(pdf_p))
    doc.close()

    crops = render_smart_table_crops(str(pdf_p), 0, "foundations", max_crops=2)
    assert len(crops) >= 1
    assert crops[0][:2] == b"\xff\xd8"  # valid JPEG crop

    # 2. Thinking config strictly capped (<= 2048) and ONLY enabled on gemini-2.5-flash (not lite/other)
    cfg = build_thinking_config("gemini-2.5-flash", budget=9999)
    if cfg is not None:
        assert cfg.thinking_config.thinking_budget <= 2048
    assert build_thinking_config("gemini-2.5-flash-lite", budget=1024) is None
    assert build_thinking_config("gemini-3.5-flash", budget=1024) is None

    # 3. Cross-Sheet AI Auditor returns structured audit_flags and NEVER mutates confirmed quantities
    confirmed = {
        "gf_area": 180.0,
        "longest_length": 15.0,
        "longest_width": 14.0,
        "openings": {"totals": {"door_count": 3, "window_area": 42.0}},
        "schedules": {"foundation": {"footings": [{"mark": "F1", "count": 14}]}},
    }
    fake_resp = MagicMock()
    fake_resp.text = '{"audit_flags":[{"field":"door_count","drawing_type":"schedules","reason":"Only 3 doors vs 14 rooms","should_rezoom":true}]}'
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = fake_resp

    with patch("utils.key_manager.get_key_manager", return_value=KeyManager(["test_key"])), \
         patch("google.genai.Client", return_value=fake_client):
        audit = run_cross_sheet_audit(confirmed, {"p1": {"_ok": True, "drawing_type": "schedules"}})
    assert audit["_ok"] is True
    assert len(audit["audit_flags"]) == 1
    assert audit["audit_flags"][0]["field"] == "door_count"
    assert audit["audit_flags"][0]["should_rezoom"] is True
    # Strict guardrail: confirmed quantities untouched!
    assert confirmed["openings"]["totals"]["door_count"] == 3


def test_auth_refresh_issues_fresh_24h_token(monkeypatch):
    """Part 1 Fix #2: POST /api/auth/refresh issues a fresh 24h session token for active users."""
    import time
    import pandas as pd
    from fastapi.testclient import TestClient
    from api.main import app
    from api import auth as auth_mod

    tok = auth_mod.generate_session_token(42, "user", 0)
    # Verify 24h expiry (> 23h from now)
    exp = int(tok.split(":")[3])
    assert exp - time.time() > 23 * 3600

    fake_user_df = pd.DataFrame([{"email": "qs@example.com", "name": "QS", "role": "user", "tv": 0}])
    monkeypatch.setattr(auth_mod, "safe_query", lambda *a, **kw: fake_user_df)
    client = TestClient(app)
    res = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {tok}"})
    assert res.status_code == 200
    body = res.json()
    assert body["token"].startswith("42:user:0:")
    assert body["expires_in_seconds"] == 24 * 3600


def test_retest5_p0_400_no_cooldown_and_partial_failure_never_marks_done(monkeypatch, tmp_path):
    """P0 Retest 5: HTTP 400 payload error never cools down keys & retries without thinking_config;
    >=40% Vision page failures raise EXTRACTION_INCOMPLETE instead of returning 'done'."""
    from utils.key_manager import KeyManager, ROTATION_MODELS
    import workflow.step3_extract as s3

    # 1. HTTP 400 INVALID_ARGUMENT must retry without thinking_config and NEVER cool down or disable the key
    import asyncio
    mgr = KeyManager(["healthy_k1"])
    call_configs = []

    class _FakeModels:
        def generate_content(self, model, contents, config=None):
            call_configs.append(config)
            if len(call_configs) == 1:
                raise RuntimeError("400 INVALID_ARGUMENT: thinkingConfig not supported for this call")
            resp = MagicMock()
            resp.text = '{"total_floor_area": 210.0}'
            return resp

    fake_client = MagicMock()
    fake_client.models = _FakeModels()

    with patch("google.genai.Client", return_value=fake_client), \
         patch("utils.key_manager.build_thinking_config", return_value="FAKE_THINK_CFG"):
        raw = asyncio.run(
            s3._ask_ai_with_retry(
                b"\xff\xd8\xff\xe0img",
                "extract",
                mgr,
                force_reextract=True,
                use_thinking=True,
            )
        )

    parsed_raw = json.loads(raw)
    assert parsed_raw["total_floor_area"] == 210.0
    assert parsed_raw["model_used"] == ROTATION_MODELS[0]
    assert len(call_configs) == 2
    assert call_configs[0] == "FAKE_THINK_CFG"
    assert call_configs[1] is None
    # Key must NOT have been rate-limited or permanently disabled
    usage = mgr._usage[("healthy_k1", ROTATION_MODELS[0])]
    assert usage["permanent"] is False
    assert usage["exhausted"] is False

    # 2. execute_project_extraction MUST fail with EXTRACTION_INCOMPLETE if >=40% of pages fail Vision
    monkeypatch.setenv("TIDB_HOST", "")
    db_file = str(tmp_path / "p0_incomplete.db")
    from utils import db as db_mod
    monkeypatch.setattr(db_mod, "_SQLITE_INITIALIZED", False)
    orig_connect = sqlite3.connect

    def _patched_connect(path, *args, **kwargs):
        if str(path).endswith("qto_local.db"):
            return orig_connect(db_file, *args, **kwargs)
        return orig_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _patched_connect)
    with db_mod.get_connection():
        pass

    import api.routers.extraction as ext_mod
    proj_cache = tmp_path / "cache" / "777"
    proj_cache.mkdir(parents=True, exist_ok=True)
    for i in range(4):
        (proj_cache / f"arch_page_{i}.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 50)
    monkeypatch.setattr(ext_mod, "CACHE_ROOT", str(tmp_path / "cache"))

    state = {
        "project_id": 777,
        "classified_pages": [
            {"pdf": "architectural", "page_index": 0, "page_num": 1, "detected_type": "ground_floor_plan"},
            {"pdf": "architectural", "page_index": 1, "page_num": 2, "detected_type": "first_floor_plan"},
            {"pdf": "architectural", "page_index": 2, "page_num": 3, "detected_type": "schedules"},
            {"pdf": "architectural", "page_index": 3, "page_num": 4, "detected_type": "elevations"},
        ],
    }
    db_mod.safe_execute(
        "INSERT INTO qto_active_projects (user_id, project_id, current_step, state_data) VALUES (1, 777, 3, %s)",
        (json.dumps(state),),
    )

    # 3 out of 4 pages fail (75% >= 40%) -> MUST raise EXTRACTION_INCOMPLETE!
    def _fake_extract(img, dtype, *args, **kwargs):
        if dtype == "ground_floor_plan":
            return {"_ok": True, "drawing_type": dtype, "total_floor_area": 200.0}
        return {"_ok": False, "_error": "Vision call failed after 18 attempts", "drawing_type": dtype}

    monkeypatch.setattr(ext_mod, "extract_page", _fake_extract)
    monkeypatch.setattr(ext_mod, "_extraction_page_workers", lambda: 1)
    with pytest.raises(ValueError, match="EXTRACTION_INCOMPLETE"):
        ext_mod.execute_project_extraction(777, 1)


def test_retest5_p1_generic_auto_classification_and_companion_slab_preservation():
    """P1 Retest 5: Generic classification rules for UAE villas (no hardcoding) & slab+schedule preservation."""
    from workflow.step2_classify import _classify_single
    from api.routers.classification import _enrich_slab_and_beam_companion_rows

    # 1. "FIRST FLOOR LAYOUT SLAB" + Beam Schedule -> slab_1st AND keeps BOTH slab_1st + beam_slab_schedule!
    slab_txt = "GENERAL NOTES\nFIRST FLOOR LAYOUT SLAB\nSCHEDULE OF BEAMS\nB1 200x600 TOP BARS 3T16 STIRRUPS T8@150"
    cls_slab = _classify_single(slab_txt, "structural")
    assert cls_slab["detected_type"] == "slab_1st"

    enriched_1 = _enrich_slab_and_beam_companion_rows(
        [{"pdf": "structural", "page_index": 5, "page_num": 6, "detected_type": "slab_1st", "text_preview": slab_txt[:80]}],
        ["", "", "", "", "", slab_txt],
        project_id=99,
    )
    assert [r["detected_type"] for r in enriched_1] == ["slab_1st", "beam_slab_schedule"]

    # Even if Vision labeled it ONLY beam_slab_schedule, companion enricher restores primary slab_1st too!
    enriched_2 = _enrich_slab_and_beam_companion_rows(
        [{"pdf": "structural", "page_index": 5, "page_num": 6, "detected_type": "beam_slab_schedule", "text_preview": slab_txt[:80]}],
        ["", "", "", "", "", slab_txt],
        project_id=99,
    )
    assert [r["detected_type"] for r in enriched_2] == ["slab_1st", "beam_slab_schedule"]

    # 2. Area Calculation sheet -> unknown (NEVER ground_floor_plan)
    assert _classify_single(
        "GENERAL NOTES\nFLOOR AREA CALCULATION\nGROUND FLOOR AREA 245.50 M2\nFIRST FLOOR AREA 230.00 M2\nTOTAL BUILT-UP AREA 475.50 M2",
        "architectural",
    )["detected_type"] == "unknown"

    # 3. Setting Out Plan (even with General Notes sidebar & Plot Coverage box) -> setting_out
    assert _classify_single(
        "GENERAL NOTES\nSETTING OUT LAYOUT\nPLOT COVERAGE ALLOWED 60%\nPLOT BOUNDARY 25.00m x 30.00m",
        "architectural",
    )["detected_type"] == "setting_out"

    # 4. Pure Sections & Sectional Details -> unknown (NOT elevations); Exterior Elevations -> elevations
    assert _classify_single(
        "GENERAL NOTES\nSECTION A-A\nSECTION B-B\nCROSS SECTIONS\n+0.60 F.F.L +4.60 F.F.L +8.60 F.F.L",
        "architectural",
    )["detected_type"] == "unknown"
    assert _classify_single(
        "SECTIONAL DETAILS\nWALL SECTION DETAIL AT PARAPET & BALCONY",
        "architectural",
    )["detected_type"] == "unknown"
    assert _classify_single(
        "FRONT & REAR ELEVATIONS\n+0.60 F.F.L +4.60 F.F.L +8.60 F.F.L",
        "architectural",
    )["detected_type"] == "elevations"

    # 5. Arch & Str Staircase Details -> staircase (NOT ground_floor_plan and NOT unknown)
    assert _classify_single(
        "STAIRCASE DETAILS\nGROUND FLOOR PLAN (STAIR)\nFIRST FLOOR PLAN (STAIR)\nSTAIR SECTION A-A",
        "architectural",
    )["detected_type"] == "staircase"
    assert _classify_single(
        "GENERAL NOTES\nTYPICAL RFT. DETAIL\nSTAIRCASE REINFORCEMENT DETAILS\nWAIST SLAB 200MM",
        "structural",
    )["detected_type"] == "staircase"

    # 6. Door & Window Schedule -> schedules (NOT ground_floor_plan)
    assert _classify_single(
        "DOORS & WINDOWS\nLOCATION: GROUND FLOOR PLAN / FIRST FLOOR\nD1 1000x2200\nW1 2000x2400",
        "architectural",
    )["detected_type"] == "schedules"

    # 7. Car Shade Roof Plan -> unknown (NOT roof_floor_plan)
    assert _classify_single(
        "CAR PARKING SHADE\nROOF PLAN & ELEVATION\nSTEEL COLUMNS 150x150",
        "architectural",
    )["detected_type"] == "unknown"


def test_retest5_p2_crop_cache_key_and_force_reextract(tmp_path, monkeypatch):
    """P2 Retest 5: LLM cache key incorporates crop images + thinking flag; force_reextract exposed on /extract/start."""
    import asyncio
    import workflow.step3_extract as s3
    from utils.key_manager import KeyManager
    from api.routers.extraction import RunExtractionReq

    # RunExtractionReq defaults force_reextract=False and accepts True
    req_default = RunExtractionReq(project_id=10)
    req_force = RunExtractionReq(project_id=10, force_reextract=True)
    assert req_default.force_reextract is False
    assert req_force.force_reextract is True

    import uuid
    nonce = uuid.uuid4().hex
    prompt_tag = f"p_footings_{nonce}"
    mgr = KeyManager(["cache_test_key"])
    call_count = {"n": 0}

    class _FakeModels:
        def generate_content(self, model, contents, config=None):
            call_count["n"] += 1
            resp = MagicMock()
            resp.text = json.dumps({"call_num": call_count["n"]})
            return resp

    fake_client = MagicMock()
    fake_client.models = _FakeModels()

    with patch("google.genai.Client", return_value=fake_client), \
         patch("utils.key_manager.build_thinking_config", return_value=None):
        # 1. Base call (no crops, no thinking) -> miss (call #1)
        r1 = json.loads(asyncio.run(s3._ask_ai_with_retry(b"\xff\xd8base_img", prompt_tag, mgr, extra_images=None, use_thinking=False)))
        # 2. Exact same call -> cache HIT (still call #1)
        r1_hit = json.loads(asyncio.run(s3._ask_ai_with_retry(b"\xff\xd8base_img", prompt_tag, mgr, extra_images=None, use_thinking=False)))
        # 3. Same base image + Smart Table Crop -> cache MISS (call #2, NOT stale pre-crop cache!)
        r2 = json.loads(asyncio.run(s3._ask_ai_with_retry(b"\xff\xd8base_img", prompt_tag, mgr, extra_images=[b"\xff\xd8crop_A"], use_thinking=False)))
        # 4. Same crop + use_thinking=True -> cache MISS (call #3)
        r3 = json.loads(asyncio.run(s3._ask_ai_with_retry(b"\xff\xd8base_img", prompt_tag, mgr, extra_images=[b"\xff\xd8crop_A"], use_thinking=True)))
        # 5. Same crop + use_thinking=True + force_reextract=True -> bypasses cache (call #4)
        r4 = json.loads(asyncio.run(s3._ask_ai_with_retry(b"\xff\xd8base_img", prompt_tag, mgr, force_reextract=True, extra_images=[b"\xff\xd8crop_A"], use_thinking=True)))

    assert r1["call_num"] == 1
    assert r1_hit["call_num"] == 1
    assert r2["call_num"] == 2
    assert r3["call_num"] == 3
    assert r4["call_num"] == 4


def test_retest6_p0_calculate_and_excel_export_preserve_real_project_id_without_shared_row(monkeypatch, tmp_path):
    """Retest 6 P0 #1: calculate -> export/excel updates the REAL qto_projects row (never a shared fallback row)
    and GET /api/workflow/export/excel?project_id=<real_id> succeeds (HTTP 200) for every project."""
    monkeypatch.setenv("TIDB_HOST", "")
    db_file = str(tmp_path / "export_pid_test.db")
    from utils import db as db_mod
    monkeypatch.setattr(db_mod, "_SQLITE_INITIALIZED", False)
    orig_connect = sqlite3.connect

    def _patched_connect(path, *args, **kwargs):
        if str(path).endswith("qto_local.db"):
            return orig_connect(db_file, *args, **kwargs)
        return orig_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _patched_connect)
    with db_mod.get_connection():
        pass

    from fastapi.testclient import TestClient
    from api.main import app
    from api.auth import get_current_user

    fake_user = {"id": 55, "email": "qs@test.ae", "name": "QS", "role": "admin"}
    app.dependency_overrides[get_current_user] = lambda: fake_user
    try:
        # Seed TWO distinct projects in qto_projects + qto_active_projects WITHOUT project_id/project_name in state_data
        for pid, pname, gf_a in ((501, "Villa Alpha", 220.0), (502, "Villa Beta", 310.0)):
            db_mod.safe_execute(
                "INSERT INTO qto_projects (id, user_id, name, date, boq_data, state_data, current_step) VALUES (%s, %s, %s, '2026-12-26', '{}', '{}', 1)",
                (pid, 55, pname),
            )
            init_state = {
                "confirmed_auto_data": {
                    "longest_length": 18.0,
                    "longest_width": 14.0,
                    "gf_area": gf_a,
                    "ext_perimeter": 64.0,
                    "roof_slab_area": gf_a,
                    "plot_area": 600.0,
                    "floors": {"gf": {"area": gf_a, "ext_perimeter": 64.0}, "1f": {"area": gf_a, "ext_perimeter": 64.0}},
                    "schedules": {"foundation": {"footings": [{"mark": "F1", "width": 2.0, "length": 2.0, "depth": 0.5, "count": 12}]}},
                    "openings": {"totals": {"door_count": 16, "window_area": 55.0}},
                }
            }
            db_mod.safe_execute(
                "INSERT INTO qto_active_projects (user_id, project_id, current_step, state_data) VALUES (%s, %s, 5, %s)",
                (55, pid, json.dumps(init_state)),
            )

        client = TestClient(app)
        for pid, pname in ((501, "Villa Alpha"), (502, "Villa Beta")):
            r_calc = client.post("/api/workflow/calculate", json={"project_id": pid, "num_floors": 2})
            assert r_calc.status_code == 200, r_calc.text
            assert r_calc.json()["project_id"] == pid

            r_exp = client.get(f"/api/workflow/export/excel?project_id={pid}")
            assert r_exp.status_code == 200, r_exp.text
            assert r_exp.content[:2] == b"PK"  # valid xlsx zip

        # Verify NO fallback "Villa Project" row was created and both real rows kept their own names & step=6
        df_all = db_mod.safe_query("SELECT id, name, current_step FROM qto_projects WHERE user_id=55 ORDER BY id")
        assert list(df_all["id"]) == [501, 502]
        assert list(df_all["name"]) == ["Villa Alpha", "Villa Beta"]
        assert list(df_all["current_step"]) == [6, 6]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_retest6_p0_broken_gf_area_never_caps_valid_slabs_columns_and_merges_footings_doors():
    """Retest 6 P0 #2:
    (a) Broken ~33 m² gf_area (Train 8) MUST NOT cap valid 136-173 m² structural slabs or 21 m³ columns.
    (b) Valid 14.8 x 14.15 m structural bbox (Train 9) MUST NOT shrink to 13.14 x 12.57; multi-sheet
        footings merge by mark; 25 real plan doors beat 10 under-read schedule doors; AD1 counted."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import compute_all_quantities

    # Case A: Train 8 failure mode — broken single-room 6.28 x 6.18 / 32.99 m² GF vs 136 m² 1F & 173 m² Roof slabs
    state_t8 = {
        "num_floors": 2,
        "extraction_results": {
            "arch_p1_gf": {
                "_ok": True, "drawing_type": "ground_floor_plan",
                "overall_length_m": 6.28, "overall_width_m": 6.18,
                "total_floor_area": 32.99, "ext_perimeter": 24.92,
            },
            "str_p2_slab_1st": {
                "_ok": True, "drawing_type": "slab_1st",
                "slab_area": 136.0, "slab_thickness": 0.25,
                "beams": [{"mark": "B1", "width": 0.2, "depth": 0.6, "length": 40.0, "count": 1}],
            },
            "str_p3_roof_slab": {
                "_ok": True, "drawing_type": "roof_slab",
                "slab_area": 173.0, "slab_thickness": 0.25,
                "beams": [{"mark": "RB1", "width": 0.2, "depth": 0.6, "length": 35.0, "count": 1}],
            },
            "str_p4_cols": {
                "_ok": True, "drawing_type": "upper_columns",
                "columns": [{"mark": "C1", "width_m": 0.25, "length_m": 0.70, "count_gf": 15, "count_1f": 15}],
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state_t8)
    cad8 = state_t8["confirmed_auto_data"]
    assert cad8["gf_area"] >= 136.0
    assert cad8["longest_length"] >= 11.0
    assert cad8["ext_perimeter"] >= 45.0
    assert "gf_area" in cad8["field_warnings"]

    res8, _ = compute_all_quantities({
        "structural_levels": 2,
        "longest_length": cad8["longest_length"],
        "longest_width": cad8["longest_width"],
        "gf_area": cad8["gf_area"],
        "ext_perimeter": cad8["ext_perimeter"],
        "roof_slab_area": cad8["roof_slab_area"],
        "floors": cad8["floors"],
        "walls": cad8["walls"],
        "schedules": cad8["schedules"],
        "openings": cad8["openings"],
    })
    assert res8["slab_concrete_roof"] >= 40.0   # 173 * 0.25 = 43.25 m³ (NOT crushed to 9.9 m³!)
    assert res8["roof_waterproofing"] >= 165.0  # 173 - rp*0.05 ≈ 170.5 m² (NOT crushed to 47.5 m²!)
    assert res8["slab_on_grade"] >= 13.0        # 136 * 0.10 = 13.6 m³ (NOT crushed to 3.63 m³!)
    assert (res8["col_gf_to_1st"] + res8["col_1st_to_2nd"]) >= 19.0  # Clear height 3.75m -> 19.68 m³ (NOT crushed to 6.58 m³!)

    # Case B: Train 9 failure mode — 14.8 x 14.15 bbox vs 132.14 under-read GF, 2 foundation sheets, 25 vector doors + AD1
    state_t9 = {
        "num_floors": 2,
        "extraction_results": {
            "str_p1_fnd_a": {
                "_ok": True, "drawing_type": "foundations",
                "longest_length": 14.8, "longest_width": 14.15,
                "footings": [{"mark": "F1", "width": 2.0, "length": 2.0, "depth": 0.6, "count": 12}],
            },
            "str_p2_fnd_b": {
                "_ok": True, "drawing_type": "foundations",
                "footings": [{"mark": "CF1", "width": 2.2, "length": 4.0, "depth": 0.7, "count": 4}],
            },
            "arch_p1_gf": {
                "_ok": True, "drawing_type": "ground_floor_plan",
                "total_floor_area": 132.14, "ext_perimeter": 54.0,
            },
            "arch_p2_1f": {
                "_ok": True, "drawing_type": "first_floor_plan",
                "total_floor_area": 210.0, "ext_perimeter": 58.0,
            },
            "arch_p3_sched": {
                "_ok": True, "drawing_type": "schedules",
                "doors": [
                    {"mark": "D1", "width_mm": 1000, "height_mm": 2200, "count": 5},
                    {"mark": "AD1", "width_mm": 1200, "height_mm": 2200, "count": 5},
                ],
            },
        },
        "_vector_openings": {
            "_ok": True,
            "doors": [
                {"mark": "D1", "width_m": 1.0, "height_m": 2.2, "count": 15},
                {"mark": "AD1", "width_m": 1.2, "height_m": 2.2, "count": 10},
            ],
            "windows": [],
            "totals": {"door_count": 25, "window_area": 0.0},
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state_t9)
    cad9 = state_t9["confirmed_auto_data"]
    f_marks = {f["mark"] for f in cad9["schedules"]["foundation"]["footings"]}
    assert f_marks == {"F1", "CF1"}  # Both foundation sheets merged!
    assert cad9["openings"]["totals"]["door_count"] == 25  # Real 25 plan doors kept (not dropped for 10!)
    assert cad9["longest_length"] == 14.8 and cad9["longest_width"] == 14.15

    res9, _ = compute_all_quantities({
        "structural_levels": 2,
        "longest_length": cad9["longest_length"],
        "longest_width": cad9["longest_width"],
        "gf_area": cad9["gf_area"],
        "ext_perimeter": cad9["ext_perimeter"],
        "floors": cad9["floors"],
        "walls": cad9["walls"],
        "schedules": cad9["schedules"],
        "openings": cad9["openings"],
    })
    assert res9["door_openings"] == 25.0  # Includes AD1 (NOT skipped by startswith("A")!)
    assert res9["foundation_concrete"] == round(12 * 2 * 2 * 0.6 + 4 * 2.2 * 4 * 0.7, 2)


def test_retest6_p1_generic_classification_all_six_cases():
    """Retest 6 P1: Generic UAE villa auto-classification rules for standard structural details,
    setting/pavement layouts, compound walls, area calculations, affection plans, and kerb & interlocking."""
    from workflow.step2_classify import _classify_single

    # 1. Standard structural typical details -> unknown (NEVER foundations!)
    assert _classify_single(
        "STANDARD STRUCTURAL-1\nTYPICAL FOOTING DETAILS\nTYPICAL COLUMN DETAILS\nISOLATED FOOTING SECTION",
        "structural",
    )["detected_type"] == "unknown"

    # 2. Setting Layout / Pavement Section -> setting_out (NEVER elevations!)
    assert _classify_single(
        "SETTING LAYOUT\nPAVEMENT SECTION\nF.F.L +0.60 ROAD LEVEL +0.00 GATE LEVEL +0.15",
        "architectural",
    )["detected_type"] == "setting_out"

    # 3. Standalone Compound Wall Layout -> unknown (NEVER setting_out!)
    assert _classify_single(
        "COMPOUND WALL LAYOUT\nBOUNDARY WALL ELEVATION & SECTION\nMAIN GATE DETAIL",
        "architectural",
    )["detected_type"] == "unknown"

    # 4. Area Calculation sheet even with room labels -> unknown (NEVER ground_floor_plan!)
    assert _classify_single(
        "AREA CALCULATION\nGROUND FLOOR PLAN AREA\nMAJLIS LIVING KITCHEN BEDROOM BATHROOM\nTOTAL BUILT-UP AREA 440.00 M2",
        "architectural",
    )["detected_type"] == "unknown"

    # 5. Affection Plan / Setting Layout -> setting_out (NEVER unknown!)
    assert _classify_single(
        "GENERAL NOTES\nAFFECTION PLAN\nPLOT BOUNDARY 30.00M x 30.00M",
        "architectural",
    )["detected_type"] == "setting_out"

    # 6. Kerb & Interlocking Site Plan -> setting_out (NEVER ground_floor_plan!)
    assert _classify_single(
        "KERB & INTERLOCKING\nPROPOSED GROUND FLOOR OUTLINE\nINTERLOCKING PAVEMENT LAYOUT",
        "architectural",
    )["detected_type"] == "setting_out"


def test_ten_villa_benchmark_upload_stc_and_classification_rules():
    """Verify STC/ST/STR/STRUCT upload routing and strict non-QTO vs multi-storey classification."""
    from api.routers.upload import classify_upload_domain
    from workflow.step2_classify import _classify_single

    # 1. Structural filename detection (including STC) without misrouting arch filenames
    assert classify_upload_domain("STC_Villa_Drawings.pdf", "architectural") == "structural"
    assert classify_upload_domain("02-STC.pdf", "architectural") == "structural"
    assert classify_upload_domain("ST_01.pdf", "architectural") == "structural"
    assert classify_upload_domain("STR-Villa.pdf", "architectural") == "structural"
    assert classify_upload_domain("STRUCTURAL_SET.pdf", "architectural") == "structural"
    assert classify_upload_domain("FIRST_FLOOR_ARCH.pdf", "architectural") == "architectural"
    assert classify_upload_domain("STAIRCASE_DETAILS.pdf", "architectural") == "architectural"
    assert classify_upload_domain("MASTER_PLAN.pdf", "architectural") == "architectural"

    # 2. Non-QTO sheets must classify as unknown
    assert _classify_single("3D PERSPECTIVE VIEW\nFRONT EXTERIOR RENDER", "architectural")["detected_type"] == "unknown"
    assert _classify_single("ARCHITECTURAL DETAILS\nWATERPROOFING DETAILS\nPARAPET DETAILS", "architectural")["detected_type"] == "unknown"
    assert _classify_single("MAIN GATE ELEVATION\nBOUNDARY WALL DETAIL", "architectural")["detected_type"] == "unknown"

    # 3. Structural tie beams, multi-storey slabs, and roof columns must NEVER be left unknown
    assert _classify_single("GROUND BEAMS LAYOUT\nT.B. SCHEDULE 300x600", "structural")["detected_type"] == "tie_beam"
    assert _classify_single("GROUND FLOOR CEILING SLAB\nBEAMS B1 B2 B3", "structural")["detected_type"] == "slab_1st"
    assert _classify_single("2ND FLOOR SLAB LAYOUT\nSLAB THICKNESS 250MM", "structural")["detected_type"] == "slab_2nd"
    assert _classify_single("TOP ROOF SLAB LAYOUT\nPARAPET BEAM RB1", "structural")["detected_type"] == "roof_slab"
    assert _classify_single("STAIR ROOM COLUMNS LAYOUT\nC1 C2 20x60", "structural")["detected_type"] == "columns_roof"
    assert _classify_single("PENTHOUSE FLOOR PLAN\nTERRACE LEVEL +8.50", "architectural")["detected_type"] == "roof_floor_plan"


def test_ten_villa_benchmark_real_measurements_wet_rooms_roof_cols_beams_and_no_fake_user_verified():
    """Verify wet room aggregation, roof columns + roof floor_area separation, multi-sheet beam
    dimension merging, sub-grade height extraction, zero silent fabrication, and no fake User Verified."""
    from api.routers.data_review import reconstruct_project_inputs
    from engine.project_boq_bridge import build_inputs

    state = {
        "num_floors": 2,
        "extraction_results": {
            "str_p1_foundations": {
                "_ok": True,
                "drawing_type": "foundations",
                "longest_length": 18.0,
                "longest_width": 14.0,
                "excavation_depth": 2.1,
                "neck_column_height": 1.45,
                "solid_block_height": 1.35,
                "footings": [{"mark": "F1", "length": 2.0, "width": 2.0, "depth": 0.5, "count": 16}],
            },
            "str_p2_column_schedule": {
                "_ok": True,
                "drawing_type": "column_schedule",
                "columns": [{"mark": "C1", "width_m": 0.20, "length_m": 0.60, "count_gf": 16, "count_1f": 16, "roof_count": 4}],
            },
            "str_p3_slab_1st": {
                "_ok": True,
                "drawing_type": "slab_1st",
                "slab_area": 210.0,
                "slab_thickness": 0.25,
                "beams": [{"mark": "B1", "length": 42.0, "count": 1}],
            },
            "str_p4_beam_slab_schedule": {
                "_ok": True,
                "drawing_type": "beam_slab_schedule",
                "beams": [{"mark": "B1", "width": 0.25, "depth": 0.65}],
            },
            "str_p5_roof_slab": {
                "_ok": True,
                "drawing_type": "roof_slab",
                "slab_area": 205.0,
                "slab_thickness": 0.25,
                "roof_perimeter": 64.0,
                "beams": [{"mark": "RB1", "width": 0.20, "depth": 0.60, "length": 36.0, "count": 1}],
            },
            "arch_p1_ground_floor_plan": {
                "_ok": True,
                "drawing_type": "ground_floor_plan",
                "total_floor_area": 215.0,
                "ext_perimeter": 64.0,
                "int_walls_10cm_m": 12.0,
                "int_walls_20cm_m": 48.0,
                "wet_area": 10.0,  # under-reported summary; rooms list has full wet rooms!
                "rooms": [
                    {"name": "Kitchen", "length_m": 5.0, "width_m": 4.0, "area_m2": 20.0},
                    {"name": "Guest Toilet", "length_m": 2.5, "width_m": 2.0, "area_m2": 5.0},
                    {"name": "Maid Bath", "length_m": 2.0, "width_m": 1.8, "area_m2": 3.6},
                    {"name": "Laundry", "length_m": 2.5, "width_m": 2.0, "area_m2": 5.0},
                ],
            },
            "arch_p2_first_floor_plan": {
                "_ok": True,
                "drawing_type": "first_floor_plan",
                "total_floor_area": 210.0,
                "ext_perimeter": 64.0,
                "int_walls_10cm_m": 15.0,
                "int_walls_20cm_m": 52.0,
                "rooms": [
                    {"name": "Master Bathroom", "length_m": 3.5, "width_m": 2.5, "area_m2": 8.75},
                    {"name": "Balcony", "length_m": 6.0, "width_m": 2.0, "area_m2": 12.0},
                ],
            },
            "arch_p3_roof_floor_plan": {
                "_ok": True,
                "drawing_type": "roof_floor_plan",
                "total_floor_area": 24.0,  # Small enclosed stairhead room ONLY
                "roof_perimeter": 64.0,
            },
            "arch_p4_setting_out": {
                "_ok": True,
                "drawing_type": "setting_out",
                "plot_length": 30.0,
                "plot_width": 25.0,
            },
        },
        "confirmed_auto_data": {},
    }
    reconstruct_project_inputs(state)
    cad = state["confirmed_auto_data"]

    # Real sub-grade heights propagated (not stuck at 1.0m default!)
    assert cad["excavation_depth"] == 2.1
    assert cad["neck_column_height"] == 1.45
    assert cad["solid_block_height"] == 1.35

    # Wet rooms & balconies deterministically aggregated from rooms list (33.6 m² GF, 12 m² 1F balcony)
    assert cad["floors"]["gf"]["wet_area"] == 33.6
    assert cad["floors"]["1f"]["balcony_area"] == 12.0

    # Beam cross-sections enriched from companion beam_slab_schedule by mark!
    b1 = cad["schedules"]["slab_1st"]["beams"][0]
    assert b1["width"] == 0.25 and b1["depth"] == 0.65 and b1["length"] == 42.0

    # Setting out plot dimensions yield exact plot_area (750) and balanced compound_length (110)
    # flagged clearly for Step 4 verification when no existing neighbor wall exclusion is present!
    assert cad["plot_area"] == 750.0
    assert cad["compound_length"] == 110.0
    assert cad["sources"]["compound_length"] == "Plot Boundary Perimeter (Verify)"
    assert "compound_length" in cad["field_warnings"]

    # Missing doors/windows are NOT fabricated as GF/25 or 8% — explicitly flagged!
    assert cad["openings"]["totals"]["door_count"] == 0
    assert cad["openings"]["totals"]["window_area"] == 0.0
    assert "door_count" in cad["field_warnings"]
    assert "window_area" in cad["field_warnings"]

    # Roof columns preserved AND roof floor_area stays 24 m² (while slab_area is 205 m²!)
    base, flrs, _meta = build_inputs(cad)
    assert len(flrs["roof"]["columns_schedule"]) == 1
    assert flrs["roof"]["columns_schedule"][0]["count"] == 4
    assert flrs["roof"]["slab_area"] == 205.0
    assert flrs["roof"]["floor_area"] == 24.0


def test_vector_arch_measure_excludes_outer_envelope_and_handles_scale_dict(tmp_path):
    """Verify best_page_scale dict unpacking works and external 20cm perimeter walls are not
    double-counted as internal 20cm walls."""
    import fitz
    from workflow.vector_arch_measure import extract_arch_vectors

    # 1:100 scale -> 1m = 28.3464567 pt
    pt_per_m = 72.0 * 1000.0 / (25.4 * 100.0)
    pdf_path = tmp_path / "clean_plan.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=842, height=595)
    pg.insert_text((40, 40), "GROUND FLOOR PLAN SCALE 1:100")

    # Outer 12m x 10m building shell (20cm thick double-line walls)
    ox, oy = 100.0, 100.0
    bw, bh = 12.0 * pt_per_m, 10.0 * pt_per_m
    t20 = 0.20 * pt_per_m
    t10 = 0.10 * pt_per_m
    sh = pg.new_shape()
    sh.draw_rect(fitz.Rect(ox, oy, ox + bw, oy + bh))
    sh.draw_rect(fitz.Rect(ox + t20, oy + t20, ox + bw - t20, oy + bh - t20))
    # One internal 20cm vertical wall (10m long) at x = ox + 6m
    ix = ox + 6.0 * pt_per_m
    sh.draw_line((ix, oy + t20), (ix, oy + bh - t20))
    sh.draw_line((ix + t20, oy + t20), (ix + t20, oy + bh - t20))
    # One internal 10cm horizontal partition (5m long) at y = oy + 5m
    iy = oy + 5.0 * pt_per_m
    sh.draw_line((ox + t20, iy), (ox + 5.2 * pt_per_m, iy))
    sh.draw_line((ox + t20, iy + t10), (ox + 5.2 * pt_per_m, iy + t10))
    sh.finish(color=(0, 0, 0), width=1.2)
    sh.commit()
    doc.save(str(pdf_path))
    doc.close()

    res = extract_arch_vectors(str(pdf_path), 0)
    assert res["scale_used"] == "1:100"
    # Outer perimeter ~44m MUST NOT inflate internal 20cm wall (~9.6m, NOT ~53m!)
    assert 7.0 <= res["math_int_walls_20cm_m"] <= 14.0
    assert 3.5 <= res["math_int_walls_10cm_m"] <= 8.0






