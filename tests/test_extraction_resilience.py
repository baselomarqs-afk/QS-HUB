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


def test_render_forces_single_extraction_worker(monkeypatch):
    """On 512MB Render hosts, extraction page concurrency must be 1 to avoid OOM restarts."""
    from api.routers.extraction import _extraction_page_workers

    monkeypatch.delenv("EXTRACTION_MAX_WORKERS", raising=False)
    monkeypatch.setenv("RENDER", "true")
    assert _extraction_page_workers() == 1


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
