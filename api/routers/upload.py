from fastapi import APIRouter, HTTPException, Depends, UploadFile, File, Form, BackgroundTasks
from typing import Optional, List
import os
import json
import re

from api.auth import get_current_user
from utils.db import safe_query, safe_execute
from utils.storage import save_file
from pdf_engine.pdf_loader import load_pdf_pages, extract_page_text, page_to_pil

router = APIRouter()

CACHE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "_qto_cache")
os.makedirs(CACHE_ROOT, exist_ok=True)

# Absolute safety ceiling (memory-DoS guard). The REAL per-file limit is the
# user's plan (max_file_mb) — this just caps truly absurd uploads. Keep it above
# the highest plan (admin = 500 MB) so it never overrides a legitimate plan.
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "512")) * 1024 * 1024

_STRUCT_FNAME_RE = re.compile(
    r"(?:^|[\s_\-\(\)\[\]0-9])(STC|STR|STRUCT|STRUCTURE|STRUCTURAL|ST)(?:$|[\s_\-\(\)\[\]0-9\.])",
    re.IGNORECASE,
)
_ARCH_FNAME_RE = re.compile(
    r"(?:^|[\s_\-\(\)\[\]0-9])(ARCH|ARCHITECTURE|ARCHITECTURAL|ARC|AR)(?:$|[\s_\-\(\)\[\]0-9\.])",
    re.IGNORECASE,
)


def classify_upload_domain(filename: str, declared: str = "architectural") -> str:
    """Detect structural PDFs named STC / ST / STR / STRUCT / STRUCTURAL even if
    uploaded in the architectural slot, without misrouting architectural files."""
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    if not stem:
        return declared
    has_arch = bool(_ARCH_FNAME_RE.search(stem))
    has_struct = bool(_STRUCT_FNAME_RE.search(stem))
    if has_struct and not has_arch:
        return "structural"
    if has_arch and not has_struct and declared == "structural":
        return "architectural"
    return declared

@router.post("/upload")
async def upload_drawings(
    background_tasks: BackgroundTasks,
    project_id: int = Form(...),
    str_files: List[UploadFile] = File([]),
    arch_files: List[UploadFile] = File([]),
    dxf_files: List[UploadFile] = File([]),
    current_user: dict = Depends(get_current_user)
):
    try:
        # Verify project belongs to user (check both projects history and active projects)
        df = safe_query(
            "SELECT id FROM qto_projects WHERE id=%s AND user_id=%s "
            "UNION SELECT project_id as id FROM qto_active_projects WHERE project_id=%s AND user_id=%s",
            (project_id, current_user["id"], project_id, current_user["id"])
        )
        if df.empty:
            raise HTTPException(status_code=404, detail="Project not found or access denied.")

        project_cache = os.path.join(CACHE_ROOT, str(project_id))
        os.makedirs(project_cache, exist_ok=True)
        
        state_data = {}
        
        # Load existing state if any
        df_state = safe_query("SELECT current_step, state_data FROM qto_active_projects WHERE user_id=%s AND project_id=%s", (current_user["id"], project_id))
        if not df_state.empty:
            existing_step = int(df_state.iloc[0]["current_step"] or 1)
            if existing_step >= 7 and current_user.get("role") != "admin":
                raise HTTPException(
                    status_code=403,
                    detail="This project is already completed. Please start a new project from the Dashboard.",
                )
            if df_state.iloc[0]["state_data"]:
                try:
                    state_data = json.loads(df_state.iloc[0]["state_data"])
                except Exception:
                    pass
        else:
            df_done = safe_query("SELECT current_step FROM qto_projects WHERE id=%s AND user_id=%s", (project_id, current_user["id"]))
            if not df_done.empty and int(df_done.iloc[0]["current_step"] or 1) >= 7 and current_user.get("role") != "admin":
                raise HTTPException(
                    status_code=403,
                    detail="This project is already completed. Please start a new project from the Dashboard.",
                )

        # Clear old pipeline data while preserving canonical project identity
        state_data["project_id"] = int(project_id)
        if not state_data.get("project_name") or state_data.get("project_name") == "Villa Project":
            df_pname = safe_query(
                "SELECT name FROM qto_projects WHERE id=%s AND user_id=%s",
                (project_id, current_user["id"]),
            )
            if not df_pname.empty and df_pname.iloc[0]["name"]:
                state_data["project_name"] = str(df_pname.iloc[0]["name"])
        state_data["classified_pages"] = []
        state_data["extraction_results"] = {}
        state_data["confirmed_auto_data"] = {}
        state_data["current_step"] = 1
        
        # Auto-route misfiled structural PDFs (e.g. STC_01.pdf, ST-Drawings.pdf, STR.pdf)
        routed_str_files = []
        routed_arch_files = []
        for sf in (str_files or []):
            if not sf.filename:
                continue
            if classify_upload_domain(sf.filename, "structural") == "architectural" and not arch_files:
                routed_arch_files.append(sf)
            else:
                routed_str_files.append(sf)
        for af in (arch_files or []):
            if not af.filename:
                continue
            if classify_upload_domain(af.filename, "architectural") == "structural":
                routed_str_files.append(af)
            else:
                routed_arch_files.append(af)

        # Selective prefix cleanup to support sequential/chunked uploads
        if routed_str_files:
            state_data["str_fnames"] = []
            state_data["str_texts"] = []
            state_data["str_boundaries"] = []
            state_data["str_page_count"] = 0
            for f in os.listdir(project_cache):
                if f.startswith("str_"):
                    try: os.remove(os.path.join(project_cache, f))
                    except: pass
        if routed_arch_files:
            state_data["arch_fnames"] = []
            state_data["arch_texts"] = []
            state_data["arch_boundaries"] = []
            state_data["arch_page_count"] = 0
            for f in os.listdir(project_cache):
                if f.startswith("arch_"):
                    try: os.remove(os.path.join(project_cache, f))
                    except: pass

        # Helper function to stream uploaded PDF directly to disk in 1MB chunks (zero RAM spike on 512MB Render!)
        def process_file(file_obj, prefix, start_idx):
            # Validate type & size before doing any work
            fname = (file_obj.filename or "").lower()
            ctype = (file_obj.content_type or "").lower()
            if not fname.endswith(".pdf") and "pdf" not in ctype:
                raise HTTPException(status_code=400, detail=f"Only PDF drawings are accepted (got '{file_obj.filename}').")

            from utils.plans import get_plan_for_user
            plan = get_plan_for_user(current_user["id"], current_user.get("role"))
            max_mb = plan.max_file_mb if (plan and plan.max_file_mb > 0) else 100
            cap = min(max_mb * 1024 * 1024, MAX_UPLOAD_BYTES)

            pdf_cache_path = os.path.join(project_cache, f"{prefix}_{start_idx}.pdf")
            written = 0
            try:
                with open(pdf_cache_path, "wb") as out_f:
                    while True:
                        chunk = file_obj.file.read(1024 * 1024)  # 1MB streaming chunks
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > cap:
                            out_f.close()
                            try:
                                os.remove(pdf_cache_path)
                            except OSError:
                                pass
                            raise HTTPException(status_code=413, detail=f"File too large. Your plan allows up to {max_mb} MB per file.")
                        out_f.write(chunk)
            except HTTPException:
                raise
            except Exception as write_err:
                raise HTTPException(status_code=400, detail=f"Failed to save uploaded PDF ({file_obj.filename}): {write_err}")

            # Save to permanent storage only off-Render (avoids duplicating 20MB+ buffers on 512MB hosts)
            is_render = os.environ.get("RENDER") in ("true", "1")
            if not is_render:
                try:
                    with open(pdf_cache_path, "rb") as rf:
                        save_file(current_user["id"], file_obj.filename, rf.read(), "application/pdf", project_id)
                except Exception as ex:
                    print(f"save_file warning: {ex}")

            try:
                import fitz
                from pdf_engine.pdf_loader import fast_save_pdf_pages, release_memory
                with fitz.open(pdf_cache_path) as doc:
                    page_count = len(doc)
                    # On Render 512MB skip synchronous full-text extraction here (execute_project_classification
                    # reads full text asynchronously in the background worker so /upload returns in <2s!).
                    texts = ["" for _ in range(page_count)] if is_render else [
                        (doc[i].get_text() or "").strip() for i in range(page_count)
                    ]
                release_memory()

                # Fast Native Image Extraction pushed to Background Task to prevent 502 Proxy Timeouts
                background_tasks.add_task(fast_save_pdf_pages, pdf_cache_path, project_id, prefix, start_idx)
            except HTTPException:
                raise
            except Exception as pdf_err:
                print(f"[upload] PDF Processing error for {file_obj.filename}: {pdf_err}")
                raise HTTPException(status_code=400, detail=f"Error reading PDF file ({file_obj.filename}): {str(pdf_err)}")

            return page_count, texts

        str_count = 0
        str_texts = []
        str_fnames = []
        str_boundaries = []
        import gc
        for sf in routed_str_files:
            if not sf.filename: continue
            start = str_count
            c, t = process_file(sf, "str", str_count)
            str_count += c
            str_texts.extend([txt[:250] for txt in t])
            str_fnames.append(sf.filename)
            str_boundaries.append({"start": start, "end": str_count - 1, "pdf_path": f"str_{start}.pdf"})
            gc.collect()
            
        arch_count = 0
        arch_texts = []
        arch_fnames = []
        arch_boundaries = []
        for af in routed_arch_files:
            if not af.filename: continue
            start = arch_count
            c, t = process_file(af, "arch", arch_count)
            arch_count += c
            arch_texts.extend([txt[:250] for txt in t])
            arch_fnames.append(af.filename)
            arch_boundaries.append({"start": start, "end": arch_count - 1, "pdf_path": f"arch_{start}.pdf"})
            gc.collect()
            
        if routed_str_files:
            state_data["str_fnames"] = str_fnames
            state_data["str_page_count"] = str_count
            state_data["str_texts"] = str_texts
            state_data["str_boundaries"] = str_boundaries
        if routed_arch_files:
            state_data["arch_fnames"] = arch_fnames
            state_data["arch_page_count"] = arch_count
            state_data["arch_texts"] = arch_texts
            state_data["arch_boundaries"] = arch_boundaries

        # Optional DXF CAD upload for exact layer-based linear takeoff (<5MB RAM streaming)
        if dxf_files:
            from workflow.dxf_extractor import extract_dxf_quantities
            dxf_merged = {
                "_ok": False,
                "files": [],
                "walls_20cm_m": 0.0,
                "walls_10cm_m": 0.0,
                "ext_perimeter_m": 0.0,
                "tb_total_length_m": 0.0,
                "compound_length_m": 0.0,
                "layers_m": {},
            }
            for idx_d, df_obj in enumerate(dxf_files):
                if not df_obj.filename:
                    continue
                if not df_obj.filename.lower().endswith(".dxf"):
                    raise HTTPException(status_code=400, detail=f"Optional CAD files must be .dxf (got '{df_obj.filename}').")
                dxf_cap = min(50 * 1024 * 1024, MAX_UPLOAD_BYTES)
                dxf_bytes = df_obj.file.read(dxf_cap + 1)
                if len(dxf_bytes) > dxf_cap:
                    raise HTTPException(status_code=413, detail="DXF file exceeds 50 MB limit.")
                dxf_path = os.path.join(project_cache, f"dxf_{idx_d}.dxf")
                with open(dxf_path, "wb") as out_f:
                    out_f.write(dxf_bytes)
                del dxf_bytes
                gc.collect()
                parsed_dxf = extract_dxf_quantities(dxf_path)
                if parsed_dxf.get("_ok"):
                    dxf_merged["_ok"] = True
                    dxf_merged["files"].append(df_obj.filename)
                    for k_num in ("walls_20cm_m", "walls_10cm_m", "ext_perimeter_m", "tb_total_length_m", "compound_length_m"):
                        dxf_merged[k_num] = round(dxf_merged[k_num] + float(parsed_dxf.get(k_num) or 0.0), 2)
                    dxf_merged["layers_m"].update(parsed_dxf.get("layers_m") or {})
            if dxf_merged["_ok"]:
                state_data["dxf_takeoff"] = dxf_merged

        # Save initial state back to database
        from utils.db import upsert_active_state
        success, msg = upsert_active_state(current_user["id"], project_id, 1, state_data)
        if not success:
            raise HTTPException(status_code=500, detail=f"Failed to save project state to database: {msg}")
        
        return {
            "project_id": project_id,
            "str_fnames": state_data.get("str_fnames", []),
            "str_page_count": state_data.get("str_page_count", 0),
            "arch_fnames": state_data.get("arch_fnames", []),
            "arch_page_count": state_data.get("arch_page_count", 0),
            "next_step": 2
        }
    except HTTPException:
        raise
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"[upload] UNHANDLED EXCEPTION: {e}")
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")
