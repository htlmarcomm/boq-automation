import errno
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth import router as auth_router
from app.api.routes import router
from app.api.projects import router as projects_router
from app.api.users import router as users_router
from app.core.config import get_settings
from app.database.session import SessionLocal, ensure_schema
from app.services import jobs, projects
from app.services.item_master import bundle, store as item_master_store
from app.services.knowledge import service as knowledge

logging.basicConfig(level=logging.INFO)
settings = get_settings()
settings.storage_dir.mkdir(parents=True, exist_ok=True)
ensure_schema()

# A run that was going when the process stopped is paused, not lost: every line it finished is
# already saved, and resuming it matches only the rest.
jobs.recover_interrupted()
# Uploads made before projects existed each become a project (only new columns are filled in).
with SessionLocal() as db:
    projects.backfill(db)
# Stored knowledge follows ENABLED_COST_SHEET_TYPES: enabling Lowside makes the Lowside mappings
# already extracted from verified BOQs usable at once (no file is read again).
with SessionLocal() as db:
    knowledge.rescope(db)
# One Item Master serves every BOQ: older databases get content hashes and a current one marked.
with SessionLocal() as db:
    item_master_store.backfill(db)
# The Components and Installation Item Master files kept on the server are combined into the one Item
# Master every BOQ uses. Nothing to upload: a changed or newly placed file is picked up here.
with SessionLocal() as db:
    if bundle.digest() and not bundle.current_is_combined(db):
        bundle.sync_in_background()
# Historical BOQs queued or mid-way when the server stopped are picked up again.
knowledge.resume_pending()

app = FastAPI(title="BOQ Component Mapping")
# Credentials (the refresh cookie) are only accepted from the listed origins; never "*".
origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip() and o.strip() != "*"]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                   allow_headers=["Authorization", "Content-Type"],
                   expose_headers=["Content-Disposition", "X-Auth-Error", "Retry-After"])
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(projects_router)
app.include_router(router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    """Give the page a reason it can show, rather than a bare 500."""
    logging.getLogger("app").exception("Unhandled error on %s", request.url.path)
    reason = str(exc) or type(exc).__name__
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == errno.ENOSPC or "disk is full" in reason.lower():
        reason = "The disk is full, so nothing could be saved. Free space on the C: drive and try again."
    return JSONResponse(status_code=500, content={"detail": f"Server error: {reason}"})


@app.get("/health")
def health():
    return {"status": "ok"}


# When the frontend has been built (frontend/dist), serve it from here too, so one address
# (http://<this-pc>:8000) is the whole website for everyone on the network.
_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if (_DIST / "index.html").is_file():
    app.mount("/assets", StaticFiles(directory=_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        if path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        target = (_DIST / path).resolve()
        if path and target.is_file() and _DIST in target.parents:
            return FileResponse(target)
        return FileResponse(_DIST / "index.html")
