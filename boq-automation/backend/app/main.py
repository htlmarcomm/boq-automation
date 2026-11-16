import errno
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.api.auth import router as auth_router
from app.api.routes import router
from app.api.users import router as users_router
from app.core.config import get_settings
from app.database.session import SessionLocal, ensure_schema
from app.models.tables import ProcessingHistory, now
from app.services.knowledge import service as knowledge

logging.basicConfig(level=logging.INFO)
settings = get_settings()
settings.storage_dir.mkdir(parents=True, exist_ok=True)
ensure_schema()

# A job running when the process stopped will never finish; say so rather than show it as live.
with SessionLocal() as db:
    for job in db.scalars(select(ProcessingHistory).where(ProcessingHistory.status.in_(("queued", "running")))):
        job.status, job.error, job.finished_at = "failed", "Server restarted during processing", now()
    db.commit()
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
