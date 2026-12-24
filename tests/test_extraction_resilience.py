"""Tests for QTO extraction OOM guards, orphaned job recovery, cache-expired guard, and 503 circuit breaker."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def test_key_manager_503_circuit_breaker_skips_overloaded_model():
    """After 3 consecutive 503s on one model, KeyManager immediately routes to the next healthy model."""
    from utils.key_manager import KeyManager, ROTATION_MODELS

    km = KeyManager([f"fake-key-{i}" for i in range(20)])
    first_model = ROTATION_MODELS[0]
    second_model = ROTATION_MODELS[1]

    # Trigger 3 consecutive 503s on first_model
    k1, m1 = km.get_key_and_model()
    assert m1 == first_model
    km.mark_rate_limited(k1, m1)
    km.mark_model_overloaded(m1, cooldown_seconds=90)

    k2, m2 = km.get_key_and_model()
    assert m2 == first_model
    km.mark_rate_limited(k2, m2)
    km.mark_model_overloaded(m2, cooldown_seconds=90)

    k3, m3 = km.get_key_and_model()
    assert m3 == first_model
    km.mark_rate_limited(k3, m3)
    km.mark_model_overloaded(m3, cooldown_seconds=90)

    # 4th call must IMMEDIATELY skip first_model (NOT burn remaining 17 keys on 503!)
    _k4, m4 = km.get_key_and_model()
    assert m4 == second_model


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
        assert ext_mod._extraction_page_workers() == 2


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
    assert abs(res["beam_concrete_roof"] - 6.45) < 0.05
    assert abs(res["beam_concrete_1st"] - 5.40) < 0.05
