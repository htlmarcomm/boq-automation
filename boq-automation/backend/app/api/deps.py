"""Authentication and authorisation dependencies shared by every router.

Failures are consistent everywhere:
  401 + WWW-Authenticate: Bearer + X-Auth-Error (not_authenticated | token_expired |
      invalid_token | session_revoked | account_disabled) when the caller is not signed in;
  403 when signed in without the permission;
  404 for a project the caller may not open, exactly as if it did not exist, so ids
      cannot be probed.
"""
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.permissions import has_permission, permissions_for
from app.core.security import TokenError, decode_access_token
from app.database.session import get_db
from app.models.tables import (
    AuthSession, BOQDescription, BOQProject, BOQUpload, ComponentMapping, ExportRecord, ProcessingHistory,
    ProjectAssignment, User,
)


def auth_error(code: str, message: str) -> HTTPException:
    return HTTPException(401, message, headers={"WWW-Authenticate": "Bearer", "X-Auth-Error": code})


def aware(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; everything here is stored in UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise auth_error("not_authenticated", "Sign in to continue")
    try:
        claims = decode_access_token(token.strip())
    except TokenError as e:
        raise auth_error(e.code, e.message)
    try:
        user_id, session_id = int(claims["sub"]), int(claims["sid"])
    except (TypeError, ValueError):
        raise auth_error("invalid_token", "Invalid authentication token")
    session = db.get(AuthSession, session_id)
    if session is None or session.user_id != user_id or session.revoked_at is not None \
            or aware(session.expires_at) <= datetime.now(timezone.utc):
        raise auth_error("session_revoked", "You have been signed out. Please sign in again.")
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise auth_error("account_disabled", "This account is disabled. Contact an administrator.")
    request.state.user = user
    request.state.session_id = session_id
    return user


def require(*permissions: str):
    """Dependency: the signed-in user, provided their role has every one of these permissions."""
    def check(user: User = Depends(current_user)) -> User:
        missing = [p for p in permissions if not has_permission(user.role, p)]
        if missing:
            raise HTTPException(403, "You do not have permission to do this")
        return user
    check.__name__ = "require_" + "_".join(p.replace(":", "_") for p in permissions)
    return check


def can(user: User, permission: str) -> bool:
    return has_permission(user.role, permission)


def user_permissions(user: User) -> list[str]:
    return sorted(permissions_for(user.role))


# ---- project ownership ----
# A project owns its workbook versions and runs; descriptions, mappings and exports belong to a
# run. Every lookup by id goes through the project, so ids from another project read as absent.
def visible_project_ids(user: User):
    """None when the user can open every project; otherwise a subquery of the ids they can."""
    if can(user, "projects:view_all"):
        return None
    assigned = select(ProjectAssignment.project_id).where(ProjectAssignment.user_id == user.id)
    return select(BOQProject.id).where(or_(BOQProject.created_by == user.id, BOQProject.id.in_(assigned)))


def can_open_project(db: Session, user: User, project: BOQProject | None) -> bool:
    if project is None:
        return False
    if can(user, "projects:view_all") or project.created_by == user.id:
        return True
    return db.scalar(select(ProjectAssignment.id).where(ProjectAssignment.project_id == project.id,
                                                        ProjectAssignment.user_id == user.id)) is not None


def can_open_boq(db: Session, user: User, boq: BOQUpload | None) -> bool:
    return boq is not None and can_open_project(db, user, db.get(BOQProject, boq.project_id) if boq.project_id else None)


def can_manage_project(user: User, project: BOQProject) -> bool:
    return project.created_by == user.id or can(user, "projects:manage")


def project_for(db: Session, user: User, pid: int) -> BOQProject:
    p = db.get(BOQProject, pid)
    if p is None or not can_open_project(db, user, p):
        raise HTTPException(404, "Project not found")
    return p


def boq_for(db: Session, user: User, uid: int) -> BOQUpload:
    boq = db.get(BOQUpload, uid)
    if boq is None or not can_open_boq(db, user, boq):
        raise HTTPException(404, "Upload not found")
    return boq


def _job_project(db: Session, job: ProcessingHistory) -> BOQProject | None:
    pid = job.project_id or (job.boq.project_id if job.boq else None)
    return db.get(BOQProject, pid) if pid else None


def job_for(db: Session, user: User, jid: int) -> ProcessingHistory:
    job = db.get(ProcessingHistory, jid)
    if job is None or not can_open_project(db, user, _job_project(db, job)):
        raise HTTPException(404, "Job not found")
    return job


def description_for(db: Session, user: User, did: int) -> BOQDescription:
    desc = db.get(BOQDescription, did)
    job = db.get(ProcessingHistory, desc.job_id) if desc else None
    if job is None or not can_open_project(db, user, _job_project(db, job)):
        raise HTTPException(404, "Description not found")
    return desc


def mapping_for(db: Session, user: User, mid: int) -> ComponentMapping:
    m = db.get(ComponentMapping, mid)
    job = db.get(ProcessingHistory, m.description.job_id) if m else None
    if job is None or not can_open_project(db, user, _job_project(db, job)):
        raise HTTPException(404, "Mapping not found")
    return m


def export_for(db: Session, user: User, eid: int) -> ExportRecord:
    rec = db.get(ExportRecord, eid)
    job = db.get(ProcessingHistory, rec.job_id) if rec else None
    if job is None or not can_open_project(db, user, _job_project(db, job)):
        raise HTTPException(404, "Export not found")
    return rec
