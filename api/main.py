import warnings
warnings.filterwarnings("ignore", module="streamlit")

# Make the app's own loggers (qto.*) actually emit — without this, all the
# diagnostic logging added across the codebase would be silently dropped.
import logging as _logging
_logging.getLogger("qto").setLevel(_logging.INFO)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import os
import json
import traceback
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi import Request

import asyncio
from contextlib import asynccontextmanager

from api.auth import router as auth_router
from api.projects import router as projects_router
from api.workflow import router as workflow_router
from api.market import router as market_router
from api.agents import router as agents_router
from api.billing import router as billing_router
from api.admin import router as admin_router
from api.modules import router as modules_router
from api.routers.feedback import router as feedback_router
from api.routers.community import router as community_router
from utils.garbage_collection import cache_cleanup_task


# ── RENDER PROXY MODE ──
# If running on Render, serve the high-speed HuggingFace Space via an iframe for all GET requests.
# This allows keeping the custom domain (qshub.online) while using 16GB RAM for processing!
is_render = os.environ.get("RENDER") == "true" or os.environ.get("RENDER") == "1"

def _ensure_feedback_tables():
    """Ensure the ratings + complaints tables exist on MySQL.

    These were only defined in the local SQLite bootstrap, so on the production
    MySQL DB the "Rate Your Experience" insert (and the admin panel that reads
    it) had no table to hit. This runs only the two idempotent CREATE TABLE IF
    NOT EXISTS statements — it deliberately does NOT run the full migration
    suite, because migration 008 drops qto_active_projects and would wipe every
    user's in-progress project state on each startup.
    """
    from utils.db import is_sqlite, safe_execute
    if is_sqlite():
        return  # SQLite bootstrap (initialize_sqlite_db) already creates these.
    safe_execute(
        """
        CREATE TABLE IF NOT EXISTS qto_project_feedback (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            tool_name VARCHAR(100) NOT NULL,
            project_name VARCHAR(255) NOT NULL,
            rating INT NOT NULL,
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    safe_execute(
        """
        CREATE TABLE IF NOT EXISTS qto_customer_complaints (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            complaint_text TEXT NOT NULL,
            status VARCHAR(50) DEFAULT 'open',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    safe_execute(
        """
        CREATE TABLE IF NOT EXISTS qto_active_projects (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            project_id INT NOT NULL,
            current_step INT DEFAULT 1,
            state_data JSON,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            UNIQUE KEY unique_user_project (user_id, project_id)
        )
        """
    )
    safe_execute(
        """
        CREATE TABLE IF NOT EXISTS qto_inquiries (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NULL,
            name VARCHAR(255) NULL,
            email VARCHAR(255) NOT NULL,
            subject VARCHAR(255) NOT NULL,
            message TEXT NOT NULL,
            category VARCHAR(50) DEFAULT 'general',
            status VARCHAR(50) DEFAULT 'new',
            admin_notes TEXT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    safe_execute(
        """
        CREATE TABLE IF NOT EXISTS qto_reviews (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NULL,
            user_name VARCHAR(255) NOT NULL,
            user_role VARCHAR(255) NULL,
            company VARCHAR(255) NULL,
            rating INT NOT NULL,
            review_title VARCHAR(255) NULL,
            review_text TEXT NOT NULL,
            is_approved TINYINT(1) DEFAULT 0,
            is_featured TINYINT(1) DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    safe_execute(
        """
        CREATE TABLE IF NOT EXISTS qto_boq_revisions (
            id INT AUTO_INCREMENT PRIMARY KEY,
            project_id INT NOT NULL,
            user_id INT NOT NULL,
            rev_no INT NOT NULL DEFAULT 0,
            label VARCHAR(160) DEFAULT 'Calculation',
            item_count INT DEFAULT 0,
            grand_total DOUBLE DEFAULT 0,
            boq_json LONGTEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_boq_rev_proj_user (project_id, user_id)
        )
        """
    )
    safe_execute(
        """
        CREATE TABLE IF NOT EXISTS qto_background_jobs (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NULL,
            project_id INT NULL,
            job_type VARCHAR(100) NOT NULL,
            status VARCHAR(32) DEFAULT 'queued',
            payload LONGTEXT,
            result LONGTEXT,
            error TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            started_at TIMESTAMP NULL,
            finished_at TIMESTAMP NULL
        )
        """
    )
    # Backward compatibility: mark all pre-existing users (registered before email verification)
    # as verified so no existing customer or admin is ever locked out.
    safe_execute(
        "UPDATE qto_users SET email_verified=1 WHERE (email_verified=0 OR email_verified IS NULL) AND (verification_token_hash IS NULL OR verification_token_hash='')"
    )
    try:
        from utils.db import seed_mockup_reviews
        seed_mockup_reviews()
    except Exception as e:
        _logging.getLogger("qto").warning("seed mockup reviews failed: %s", e)



@asynccontextmanager
async def lifespan(app: FastAPI):
    # Make sure the feedback/complaints tables exist (MySQL prod). Best-effort:
    # never let a DB hiccup stop the app from booting.
    try:
        _ensure_feedback_tables()
    except Exception as _e:
        _logging.getLogger("qto").warning("ensure feedback tables failed: %s", _e)
    # Mark any orphaned 'running'/'queued' extraction jobs left over from a previous
    # container crash/restart as failed immediately so browsers never hang at 51%.
    try:
        import worker as _bg_worker
        _bg_worker.cleanup_orphaned_running_jobs()
    except Exception as _we:
        _logging.getLogger("qto").warning("cleanup orphaned jobs failed: %s", _we)
    # Start the garbage collection background task on startup
    task = asyncio.create_task(cache_cleanup_task())
    yield
    # Cancel the task on shutdown
    task.cancel()

app = FastAPI(
    title="THE QS HUB API",
    description="SaaS Backend API for Quantity Takeoff (QTO) and BOQ Automation",
    version="1.0.0",
    lifespan=lifespan
)

from fastapi.exceptions import HTTPException as _StarletteHTTPException

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    if isinstance(exc, _StarletteHTTPException):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    err_str = traceback.format_exc()
    _logging.getLogger("qto").error("GLOBAL EXCEPTION: %s", err_str)
    if os.environ.get("QTO_DEBUG") == "1":
        return JSONResponse(status_code=500, content={"detail": str(exc), "traceback": err_str})
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})

@app.get("/test-health")
def test_health():
    return {"status": "ok"}



# Enable CORS for the React frontend (explicit allowlist; never wildcard regex with credentials).
_DEFAULT_ALLOWED_ORIGINS = [
    "https://qshub.online",
    "https://www.qshub.online",
    "https://villa-qto.onrender.com",
    "https://basel0-qshub.hf.space",
    "http://localhost:5173",
    "http://localhost:8000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:8000",
]
_cors_env = os.environ.get("CORS_ALLOW_ORIGINS", "")
ALLOWED_ORIGINS = [o.strip() for o in _cors_env.split(",") if o.strip() and o.strip() != "*"]
if not ALLOWED_ORIGINS:
    ALLOWED_ORIGINS = _DEFAULT_ALLOWED_ORIGINS

# ── Lightweight in-process rate limiting (per client IP, /api/* only) ──
# Registered BEFORE CORSMiddleware so Starlette runs CORSMiddleware outermost,
# ensuring preflight OPTIONS bypasses throttling and 429 responses keep CORS headers.
import time as _time
from collections import defaultdict, deque

_RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_MIN", "300"))
_RATE_WINDOW = 60.0
_rate_hits = defaultdict(deque)


import ipaddress as _ipaddress


def _is_trusted_proxy_peer(host: str | None) -> bool:
    """Return True if the immediate TCP peer is a loopback/private reverse proxy."""
    if not host:
        return False
    if host in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        ip_obj = _ipaddress.ip_address(host)
        return ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
    except ValueError:
        return False


def _rate_client_ip(request: Request) -> str:
    """Extract real client IP resistant to X-Forwarded-For spoofing.

    An attacker can forge arbitrary values on the LEFT of X-Forwarded-For, while
    a trusted reverse proxy (Render / Cloudflare / HF) appends the real peer IP
    on the RIGHT. We therefore ONLY read proxy headers when running behind a
    trusted proxy (RENDER / SPACE_ID / TRUST_PROXY_HEADERS=1 with a private peer),
    and we pick from the RIGHT (`-hops`), never index 0.
    """
    peer = request.client.host if request.client else "unknown"
    behind_proxy = (
        os.environ.get("RENDER") in ("true", "1")
        or bool(os.environ.get("RAILWAY_ENVIRONMENT"))
        or bool(os.environ.get("SPACE_ID"))
        or os.environ.get("TRUST_PROXY_HEADERS") == "1"
    )
    if behind_proxy and _is_trusted_proxy_peer(peer):
        # Cloudflare / Render single-value edge headers set by the proxy itself
        cf_ip = (request.headers.get("cf-connecting-ip") or request.headers.get("true-client-ip") or "").strip()
        if cf_ip:
            return cf_ip
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            hops = max(1, int(os.environ.get("TRUSTED_PROXY_HOPS", "1")))
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                idx = max(0, len(parts) - hops)
                return parts[idx]
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
    return peer


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if (
        request.method == "OPTIONS"
        or path in ("/api/health", "/test-health", "/api/workflow/classify/save")
        or path.startswith("/api/workflow/extract/status/")
        or path.startswith("/api/workflow/classify/status/")
        or not path.startswith("/api/")
    ):
        return await call_next(request)

    ip = _rate_client_ip(request)
    now = _time.time()
    cutoff = now - _RATE_WINDOW
    dq = _rate_hits[ip]
    while dq and dq[0] < cutoff:
        dq.popleft()
    if len(dq) >= _RATE_LIMIT:
        return JSONResponse(status_code=429, content={"detail": "Too many requests. Please slow down."})
    dq.append(now)

    # Bound in-memory tracking map under high cardinality traffic
    if len(_rate_hits) > 5000:
        stale_ips = [k for k, q in list(_rate_hits.items()) if not q or q[-1] < cutoff]
        for k in stale_ips:
            _rate_hits.pop(k, None)

    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=r"^https://([a-z0-9-]+\.)?(qshub\.online|hf\.space)$|^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------------
# Non-blocking Visitor Tracking Middleware
# ------------------------------------------------------------------
from utils.visitor import log_visitor_hit

@app.middleware("http")
async def track_visitors_middleware(request: Request, call_next):
    path = request.url.path
    method = request.method

    if method != "OPTIONS":
        skip_prefixes = ("/assets/", "/favicon", "/health", "/test-health", "/docs", "/openapi", "/redoc")
        skip_extensions = (".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".mp4", ".webm")

        if not path.startswith(skip_prefixes) and not any(path.endswith(ext) for ext in skip_extensions):
            client_ip = _rate_client_ip(request) or "127.0.0.1"
            user_agent = request.headers.get("user-agent", "")
            referer = request.headers.get("referer", "")
            try:
                log_visitor_hit(client_ip, path, user_agent, referer)
            except Exception:
                pass

    response = await call_next(request)
    return response



# Include API Routers
app.include_router(auth_router, prefix="/api/auth", tags=["Authentication"])
app.include_router(projects_router, prefix="/api/projects", tags=["Projects"])
app.include_router(workflow_router, prefix="/api/workflow", tags=["Workflow"])
app.include_router(market_router, prefix="/api/market", tags=["Market Prices"])
app.include_router(agents_router, prefix="/api/agents", tags=["AI Agents"])
app.include_router(billing_router, prefix="/api/billing", tags=["Billing"])
app.include_router(admin_router, prefix="/api/admin", tags=["Admin Dashboard"])
app.include_router(modules_router, prefix="/api/modules", tags=["Programme & Cash Flow"])
app.include_router(feedback_router, prefix="/api/feedback", tags=["Feedback"])
app.include_router(community_router, prefix="/api", tags=["Community & Reviews"])


@app.post("/webhooks/dodopayments")
async def dodo_webhook(request: Request):
    payload = await request.body()
    try:
        from utils.payments import handle_dodo_webhook
        ok, message = handle_dodo_webhook(payload, request.headers)
        return {"ok": ok, "message": message}
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

# Cached PDF page images. These are CONFIDENTIAL engineering drawings, so the
# folder is NOT served as public static files. Access requires a valid session
# and (for project-scoped paths) ownership of that project.
cache_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_qto_cache")
os.makedirs(cache_dir, exist_ok=True)

from fastapi import HTTPException as _HTTPException
from fastapi.responses import FileResponse

# ── Cache-image serving speedup ──
# A drawing page fires one <img> request per preview, so this route runs in a
# burst of dozens of hits. The security-hardening pass replaced the old instant
# StaticFiles mount with per-request DB auth (token check + ownership check),
# which turned every image into 2 remote-DB round-trips and made previews slow.
# We keep the exact same security, but:
#   1. run as a plain `def` (FastAPI runs it in a threadpool, so the blocking DB
#      calls no longer freeze the whole server's event loop), and
#   2. cache the token/ownership results in-memory for a few seconds so a burst
#      of images for the same user/project doesn't re-hit the DB every time.
# Revocation still takes effect after the short TTL expires.
import time as _time

_AUTH_TTL = 60           # seconds a verified token is trusted before re-checking
_OWN_TTL = 300           # seconds an ownership result is cached
_auth_cache: dict = {}   # token -> (expires_at, user_dict)
_own_cache: dict = {}     # (user_id, pid) -> expires_at


@app.get("/cache/{file_path:path}")
def serve_cache(file_path: str, request: Request):
    from api.auth import verify_session_token
    from utils.db import safe_query

    now = _time.time()

    # SECURITY: Authenticate strictly via Authorization Bearer header (never URL query params).
    # Frontend drawing previews fetch /cache/* with Bearer header and render via Blob URLs.
    auth = request.headers.get("authorization", "")
    token = auth.split(" ", 1)[1].strip() if auth.startswith("Bearer ") else ""
    if not token:
        raise _HTTPException(status_code=401, detail="Authentication required.")

    cached = _auth_cache.get(token)
    if cached and cached[0] > now:
        user = cached[1]
    else:
        user = verify_session_token(token)  # raises 401 on invalid/expired
        _auth_cache[token] = (now + _AUTH_TTL, user)

    # Path-traversal protection.
    rel = os.path.normpath(file_path).replace("\\", "/")
    full = os.path.abspath(os.path.join(cache_dir, rel))
    if not full.startswith(os.path.abspath(cache_dir) + os.sep):
        raise _HTTPException(status_code=400, detail="Invalid path.")

    # Ownership: cache images live under /cache/{project_id}/... — verify the
    # requester owns that project (admins bypass).
    parts = rel.split("/")
    if len(parts) >= 2 and parts[0].isdigit() and user.get("role") != "admin":
        pid = int(parts[0])
        own_key = (user["id"], pid)
        own_exp = _own_cache.get(own_key)
        if not (own_exp and own_exp > now):
            owned = safe_query(
                "SELECT 1 FROM qto_projects WHERE id=%s AND user_id=%s "
                "UNION SELECT 1 FROM qto_active_projects WHERE project_id=%s AND user_id=%s",
                (pid, user["id"], pid, user["id"]),
            )
            if owned.empty:
                raise _HTTPException(status_code=403, detail="Access denied.")
            _own_cache[own_key] = now + _OWN_TTL

    if not os.path.isfile(full):
        raise _HTTPException(status_code=404, detail="Not found.")
    # Let the browser reuse the image instead of re-downloading it on every
    # revisit. Short max-age + ETag revalidation means a re-upload to the same
    # project (which reuses filenames) still gets picked up quickly.
    return FileResponse(full, headers={"Cache-Control": "private, max-age=300"})

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "user_settings.json")

from fastapi import Depends
from api.admin import verify_admin

@app.get("/api/settings")
def get_settings(admin: dict = Depends(verify_admin)):
    if os.path.exists(SETTINGS_FILE):
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

@app.post("/api/settings")
async def save_settings(request: Request, admin: dict = Depends(verify_admin)):
    data = await request.json()
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return {"status": "success"}

@app.get("/test-html", response_class=HTMLResponse)
def test_html():
    print("HTML ENDPOINT HIT!")
    return "<html><body>Hello HF Space!</body></html>"

@app.get("/api/logs")
async def get_logs(admin: dict = Depends(verify_admin)):
    try:
        with open("app.log", "r", encoding="utf-8", errors="ignore") as f:
            return {"logs": f.readlines()[-50:]}
    except Exception as e:
        return {"error": str(e)}

@app.get("/api/health")
async def health():
    return {
        "status": "online",
        "message": "THE QS HUB API is fully operational."
    }

# ── Serve the built React SPA (production) ──
# Mounted LAST so /api/* and /cache/* always take precedence over the catch-all.
# Skipped automatically in dev (no frontend/dist yet) — use `npm run dev` there.
_frontend_dist = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "dist"
)

if os.path.isdir(_frontend_dist):
    @app.get("/")
    async def serve_index():
        index_path = os.path.join(_frontend_dist, "index.html")
        if os.path.exists(index_path):
            return FileResponse(index_path)
        return {"detail": "Not Found"}

    _dist_real = os.path.realpath(_frontend_dist)

    @app.get("/assets/{file_path:path}")
    async def serve_assets(file_path: str):
        assets_root = os.path.realpath(os.path.join(_dist_real, "assets"))
        full_path = os.path.realpath(os.path.join(assets_root, file_path))
        if not full_path.startswith(assets_root + os.sep):
            raise _HTTPException(status_code=400, detail="Invalid asset path.")
        if os.path.isfile(full_path):
            return FileResponse(full_path)
        return {"detail": "Not Found"}

    @app.get("/{file_name}")
    async def serve_root_files(file_name: str):
        full_path = os.path.realpath(os.path.join(_dist_real, file_name))
        if full_path.startswith(_dist_real + os.sep) and os.path.isfile(full_path):
            if file_name.lower().endswith((".mp4", ".webm")):
                return FileResponse(full_path, media_type="video/mp4", headers={"Cache-Control": "public, max-age=86400"})
            return FileResponse(full_path)
        index_path = os.path.join(_dist_real, "index.html")
        if os.path.exists(index_path):
            return FileResponse(index_path)
        return {"detail": "Not Found"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api.main:app", host="0.0.0.0", port=8000, reload=True)
