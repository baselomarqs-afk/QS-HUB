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
from workflow.step2_classify import _classify_single, classify_pages_hybrid, extract_title_block_texts

router = APIRouter()

CACHE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "_qto_cache")
os.makedirs(CACHE_ROOT, exist_ok=True)

class RunExtractionReq(BaseModel):
    project_id: int

class SaveClassificationReq(BaseModel):
    project_id: int
    classified_pages: List[Dict[str, Any]]

def _enrich_slab_and_beam_companion_rows(classified: list[dict], str_texts: list[str], project_id: int) -> list[dict]:
    """Ensure every structural slab sheet that also contains a Beam Schedule table ALWAYS
    keeps BOTH its primary slab row (slab_1st / slab_2nd / roof_slab) AND a companion
    beam_slab_schedule row (fixes Train 3 P4-P7 & Train 9 Str P6 losing slab_1st!)."""
    import re as _re
    _beam_sched_re = _re.compile(
        r"\b(?:SCHEDULE\s+(?:OF|FOR)\s+(?:SIMPLE\s+AND\s+CONT\w*\s+)?BEAMS?|BEAMS?\s+SCHEDULE|"
        r"BEAM\s*(?:&|AND|/)\s*SLAB\s+SCHEDULE|BEAM\s+MARK|TOP\s+BARS?\b.*?\bSTIRRUPS?)\b",
        _re.IGNORECASE | _re.DOTALL,
    )
    _roof_slab_re = _re.compile(
        r"\b(?:ROOF\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|UPPER\s+ROOF\s+SLAB|ROOF\s+FRAMING\s+PLAN)\b",
        _re.IGNORECASE,
    )
    _slab_2nd_re = _re.compile(
        r"\b(?:(?:2ND|SECOND)\s+(?:FLOOR\s+)?(?:LAYOUT\s+)?SLAB|(?:2ND|SECOND)\s+FLOOR\s+FRAMING)\b",
        _re.IGNORECASE,
    )
    _slab_1st_re = _re.compile(
        r"\b(?:(?:1ST|FIRST|F\.?)\s*FLOOR\s+(?:LAYOUT\s+)?SLAB|(?:1ST|FIRST)\s+(?:LAYOUT\s+)?SLAB|"
        r"G\.?\s*FLOOR\s+(?:LAYOUT\s+)?SLAB|GROUND\s+FLOOR\s+COVERING\s+SLAB|"
        r"(?:1ST|FIRST)\s+FLOOR\s+FRAMING|SLAB\s*&\s*BEAM\s+PLAN)\b",
        _re.IGNORECASE,
    )

    existing_bs_pages = {
        int(p.get("page_index", -1)) for p in classified
        if p.get("pdf") == "structural" and p.get("detected_type") == "beam_slab_schedule"
    }
    existing_slab_pages = {
        int(p.get("page_index", -1)) for p in classified
        if p.get("pdf") == "structural" and p.get("detected_type") in ("slab_1st", "slab_2nd", "roof_slab")
    }

    enriched = []
    for p in classified:
        pidx = int(p.get("page_index", -1))
        raw_txt = str_texts[pidx] if 0 <= pidx < len(str_texts) else (p.get("text_preview") or "")
        # Symmetric guard: if a slab+schedule sheet was labeled ONLY as beam_slab_schedule
        # (e.g. via Vision or fallback), restore its primary slab row BEFORE the companion row!
        if (
            p.get("pdf") == "structural"
            and p.get("detected_type") == "beam_slab_schedule"
            and pidx not in existing_slab_pages
            and raw_txt
        ):
            slab_type = None
            if _roof_slab_re.search(raw_txt):
                slab_type = "roof_slab"
            elif _slab_2nd_re.search(raw_txt):
                slab_type = "slab_2nd"
            elif _slab_1st_re.search(raw_txt):
                slab_type = "slab_1st"
            if slab_type:
                existing_slab_pages.add(pidx)
                enriched.append({
                    "pdf": "structural",
                    "page_index": pidx,
                    "page_num": pidx + 1,
                    "text_preview": p.get("text_preview", ""),
                    "image_url": p.get("image_url", f"/cache/{project_id}/str_page_{pidx}.jpg"),
                    "detected_type": slab_type,
                    "auto_detected_type": slab_type,
                    "confidence": "high",
                    "items": PAGE_ITEMS_MAP.get(slab_type, {}).get("extract_items", []),
                })

        enriched.append(p)

        if p.get("pdf") == "structural" and p.get("detected_type") in ("slab_1st", "slab_2nd", "roof_slab"):
            if pidx in existing_bs_pages:
                continue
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
    return enriched


def execute_project_classification(project_id: int, user_id: int, progress_cb=None) -> Dict[str, Any]:
    """Run Step 2 hybrid text + AI Vision classification cleanly inside a worker thread
    (prevents HTTP 502/504 proxy timeouts on large 20-40 page scanned PDFs)."""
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
    str_title_blocks = []
    for b in str_boundaries:
        pdf_p = os.path.join(project_cache, b.get("pdf_path", ""))
        if os.path.exists(pdf_p):
            p_texts = extract_page_text(pdf_p)
            str_texts.extend(p_texts)
            tb_texts = extract_title_block_texts(pdf_p)
            if len(tb_texts) == len(p_texts):
                str_title_blocks.extend(tb_texts)
            else:
                str_title_blocks.extend([""] * len(p_texts))
    if not str_texts:
        str_texts = state_data.get("str_texts") or []
        str_title_blocks = []

    arch_boundaries = state_data.get("arch_boundaries") or []
    arch_texts = []
    arch_title_blocks = []
    for b in arch_boundaries:
        pdf_p = os.path.join(project_cache, b.get("pdf_path", ""))
        if os.path.exists(pdf_p):
            p_texts = extract_page_text(pdf_p)
            arch_texts.extend(p_texts)
            tb_texts = extract_title_block_texts(pdf_p)
            if len(tb_texts) == len(p_texts):
                arch_title_blocks.extend(tb_texts)
            else:
                arch_title_blocks.extend([""] * len(p_texts))
    if not arch_texts:
        arch_texts = state_data.get("arch_texts") or []
        arch_title_blocks = []

    classified = []

    for i, txt in enumerate(str_texts):
        tb_txt = str_title_blocks[i] if i < len(str_title_blocks) else None
        cls_info = _classify_single(txt, "structural", title_block_text=tb_txt)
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
        tb_txt = arch_title_blocks[i] if i < len(arch_title_blocks) else None
        cls_info = _classify_single(txt, "architectural", title_block_text=tb_txt)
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

    # Auto-attach companion `beam_slab_schedule` AND guarantee primary slab row is NEVER dropped
    classified = _enrich_slab_and_beam_companion_rows(classified, str_texts, project_id)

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
