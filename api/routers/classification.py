from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks
from pydantic import BaseModel
from typing import List, Dict, Any
import os
import json
import numpy as np
from PIL import Image

from api.auth import get_current_user
from utils.db import safe_query, safe_execute
from pdf_engine.smart_classifier import PAGE_ITEMS_MAP
from workflow.step2_classify import _classify_single, classify_pages_hybrid

router = APIRouter()

CACHE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "_qto_cache")
os.makedirs(CACHE_ROOT, exist_ok=True)

class RunExtractionReq(BaseModel):
    project_id: int

class SaveClassificationReq(BaseModel):
    project_id: int
    classified_pages: List[Dict[str, Any]]

def execute_project_classification(project_id: int, user_id: int, progress_cb=None) -> Dict[str, Any]:
    """Run Step 2 hybrid text + AI Vision classification cleanly inside a worker thread
    (prevents HTTP 502/504 proxy timeouts on large 20-40 page scanned PDFs)."""
    import re as _re
    from pdf_engine.pdf_loader import extract_page_text, release_memory

    def _emit(prog: int, msg: str):
        if progress_cb:
            try:
                progress_cb(int(prog), str(msg))
            except Exception:
                pass

    df_state = safe_query(
        "SELECT state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s",
        (user_id, project_id),
    )
    if df_state.empty or not df_state.iloc[0]["state_data"]:
        raise ValueError("No active project uploaded.")

    state_data = json.loads(df_state.iloc[0]["state_data"])
    project_cache = os.path.join(CACHE_ROOT, str(project_id))

    _emit(5, "Reading drawing text layers...")

    str_boundaries = state_data.get("str_boundaries") or []
    str_texts = []
    for b in str_boundaries:
        pdf_p = os.path.join(project_cache, b.get("pdf_path", ""))
        if os.path.exists(pdf_p):
            str_texts.extend(extract_page_text(pdf_p))
    if not str_texts:
        str_texts = state_data.get("str_texts") or []

    arch_boundaries = state_data.get("arch_boundaries") or []
    arch_texts = []
    for b in arch_boundaries:
        pdf_p = os.path.join(project_cache, b.get("pdf_path", ""))
        if os.path.exists(pdf_p):
            arch_texts.extend(extract_page_text(pdf_p))
    if not arch_texts:
        arch_texts = state_data.get("arch_texts") or []

    classified = []
    _beam_sched_re = _re.compile(
        r"\b(?:SCHEDULE\s+(?:OF|FOR)\s+(?:SIMPLE\s+AND\s+CONT\w*\s+)?BEAMS?|BEAMS?\s+SCHEDULE|"
        r"BEAM\s*(?:&|AND|/)\s*SLAB\s+SCHEDULE|BEAM\s+MARK|TOP\s+BARS?\b.*?\bSTIRRUPS?)\b",
        _re.IGNORECASE | _re.DOTALL,
    )

    for i, txt in enumerate(str_texts):
        cls_info = _classify_single(txt, "structural")
        entry = {
            "pdf": "structural",
            "page_index": i,
            "page_num": i + 1,
            "text_preview": txt[:100].replace("\n", " "),
            "image_url": f"/cache/{project_id}/str_page_{i}.jpg",
            "auto_detected_type": cls_info.get("detected_type"),
            **cls_info,
        }
        classified.append(entry)

    for i, txt in enumerate(arch_texts):
        cls_info = _classify_single(txt, "architectural")
        classified.append({
            "pdf": "architectural",
            "page_index": i,
            "page_num": i + 1,
            "text_preview": txt[:100].replace("\n", " "),
            "image_url": f"/cache/{project_id}/arch_page_{i}.jpg",
            "auto_detected_type": cls_info.get("detected_type"),
            **cls_info,
        })

    _emit(15, f"Analyzing {len(classified)} pages with AI Vision...")
    classified = classify_pages_hybrid(classified, project_cache, state_data=state_data, progress_cb=progress_cb)

    # Auto-attach companion `beam_slab_schedule` row AFTER both text & Vision classification
    # whenever a slab sheet ALSO contains a beam schedule table (fixes Train 3 P4-P7 & Train 9 P6-P7).
    existing_bs_pages = {
        p.get("page_index") for p in classified
        if p.get("pdf") == "structural" and p.get("detected_type") == "beam_slab_schedule"
    }
    enriched = []
    for p in classified:
        enriched.append(p)
        if p.get("pdf") == "structural" and p.get("detected_type") in ("slab_1st", "slab_2nd", "roof_slab"):
            pidx = int(p.get("page_index", -1))
            if pidx in existing_bs_pages:
                continue
            raw_txt = str_texts[pidx] if 0 <= pidx < len(str_texts) else ""
            has_table = bool(p.get("has_beam_schedule")) or bool(_beam_sched_re.search(raw_txt or ""))
            if has_table:
                existing_bs_pages.add(pidx)
                enriched.append({
                    "pdf": "structural",
                    "page_index": pidx,
                    "page_num": pidx + 1,
                    "text_preview": p.get("text_preview", ""),
                    "image_url": p.get("image_url", f"/cache/{project_id}/str_page_{pidx}.jpg"),
                    "detected_type": "beam_slab_schedule",
                    "auto_detected_type": "beam_slab_schedule",
                    "confidence": "high",
                    "items": PAGE_ITEMS_MAP.get("beam_slab_schedule", {}).get("extract_items", []),
                })
    classified = enriched

    state_data["classified_pages"] = classified
    state_data["current_step"] = 2

    from utils.db import upsert_active_state
    upsert_active_state(user_id, project_id, 2, state_data)
    release_memory()

    return {
        "classified_pages": classified,
        "next_step": 3,
    }


@router.post("/classify/start")
async def start_auto_classify(req: RunExtractionReq, current_user: dict = Depends(get_current_user)):
    """Enqueue Step 2 Auto-Classification as a non-blocking background job (prevents 502/504)."""
    df_state = safe_query(
        "SELECT state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s",
        (current_user["id"], req.project_id),
    )
    if df_state.empty or not df_state.iloc[0]["state_data"]:
        raise HTTPException(status_code=400, detail="No active project uploaded.")

    from utils.jobs import enqueue_job
    import worker as bg_worker

    # Deduplicate active classification jobs for the same project
    try:
        df_active = safe_query(
            "SELECT id, status FROM qto_background_jobs "
            "WHERE user_id=%s AND project_id=%s AND job_type='project_classification' "
            "AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
            (current_user["id"], req.project_id),
        )
        if not df_active.empty:
            existing_id = int(df_active.iloc[0]["id"])
            with bg_worker._PROGRESS_LOCK:
                if existing_id in bg_worker._ACTIVE_JOB_IDS:
                    return {"job_id": existing_id, "status": str(df_active.iloc[0]["status"]), "progress": 5}
    except Exception:
        pass

    job_id = enqueue_job(
        "project_classification",
        {"project_id": req.project_id, "user_id": current_user["id"]},
        user_id=current_user["id"],
        project_id=req.project_id,
    )
    if not job_id:
        raise HTTPException(status_code=500, detail="Failed to queue classification job.")
    bg_worker.submit_background_job(job_id, job_type="project_classification")
    return {"job_id": job_id, "status": "queued", "progress": 2}


@router.get("/classify/status/{job_id}")
async def get_classify_job_status(job_id: int, current_user: dict = Depends(get_current_user)):
    """Poll status and live progress of a background classification job."""
    import worker as bg_worker

    info = bg_worker.get_job_status(job_id, current_user["id"], current_user.get("role", "user"))
    if info is None:
        raise HTTPException(status_code=404, detail="Classification job not found.")
    if info.get("_forbidden"):
        raise HTTPException(status_code=403, detail="Access denied.")
    return info


@router.post("/classify/auto")
async def auto_classify(req: RunExtractionReq, current_user: dict = Depends(get_current_user)):
    import asyncio
    try:
        return await asyncio.to_thread(execute_project_classification, req.project_id, current_user["id"])
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

def _background_record_memory(user_id: int, pages: list):
    try:
        from engine.qto_memory import record_mapping
        for p in pages:
            dtype = (p.get("detected_type") or "").strip()
            auto_dtype = (p.get("auto_detected_type") or "").strip()
            preview = (p.get("text_preview") or "").strip()
            if not dtype or dtype == "unknown":
                continue
            # Only learn when the user corrected an auto-detected category (map real page text clue -> corrected type)
            if auto_dtype and dtype != auto_dtype:
                clue = (preview or auto_dtype)[:120]
                if clue:
                    record_mapping(user_id, clue, dtype)
    except Exception as e:
        print(f"qto_memory record error: {e}")

@router.post("/classify/save")
async def save_classification(req: SaveClassificationReq, background_tasks: BackgroundTasks, current_user: dict = Depends(get_current_user)):
    try:
        df_state = safe_query("SELECT state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s", (current_user["id"], req.project_id))
        
        state_data = {}
        if not df_state.empty and df_state.iloc[0]["state_data"]:
            try:
                state_data = json.loads(df_state.iloc[0]["state_data"])
            except Exception:
                state_data = {}
        
        state_data["classified_pages"] = req.classified_pages
        state_data["current_step"] = 3
        
        from utils.db import upsert_active_state
        success, msg = upsert_active_state(current_user["id"], req.project_id, 3, state_data)

        if not success:
            print(f"[classify/save] DB ERROR: {msg}")
            raise HTTPException(status_code=500, detail=f"DB error: {msg}")

        # Learning loop pushed to background to prevent 502 Proxy Timeout
        background_tasks.add_task(_background_record_memory, current_user["id"], req.classified_pages or [])

        return {"message": "Classifications saved successfully."}
    except HTTPException:
        raise
    except Exception as e:
        print(f"[classify/save] UNHANDLED ERROR: {e}")
        import traceback; traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Server error: {str(e)}")
