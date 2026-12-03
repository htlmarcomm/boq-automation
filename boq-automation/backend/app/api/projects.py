"""BOQ projects: create, list, open, rename, archive, pause/resume, revised versions, comparison,
status history and assignments. Mapping, review and export stay in app/api/routes.py and act on
a project's runs."""
import copy
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    aware, can, can_manage_project, current_user, project_for, require, visible_project_ids,
)
from app.api.files import read_excel, require_project_type, store_boq
from app.core.config import get_settings
from app.database.session import get_db
from app.models.tables import (
    BOQProject, BOQUpload, ItemMasterUpload, ProcessingHistory, ProjectAssignment, ProjectStatusHistory, User, now,
)
from app.services.item_master import store as item_master_store
from app.services import jobs, projects
from app.services.boq_parser.combine import COMBINED_FILE, COMBINED_SHEET, combine_sheets, combined_entry
from app.services.excel_processor.workbook import WorkbookError

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/projects", tags=["projects"], dependencies=[Depends(current_user)])


class ProjectEdit(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    client_name: str | None = Field(None, max_length=200)
    project_type: str | None = Field(None, max_length=8)


class MemberIn(BaseModel):
    user_id: int


def _names(db: Session, ids) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: u.full_name or u.name for u in db.scalars(select(User).where(User.id.in_(ids)))}


def _assignees(db: Session, pids: list[int]) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {pid: [] for pid in pids}
    if not pids:
        return out
    rows = db.execute(select(ProjectAssignment.project_id, User.id, User.full_name, User.name)
                      .join(User, User.id == ProjectAssignment.user_id)
                      .where(ProjectAssignment.project_id.in_(pids)).order_by(User.full_name)).all()
    for pid, uid, full, name in rows:
        out[pid].append({"id": uid, "full_name": full or name})
    return out


def _brief(p: BOQProject, user: User, assignees: list[dict], live: tuple[str, int] | None = None) -> dict:
    status, progress = live or (p.status, p.progress)
    return {"id": p.id, "name": p.name, "client_name": p.client_name, "project_type": p.project_type or "",
            "status": status, "progress": progress,
            "updated_at": aware(p.updated_at), "archived": p.archived_at is not None, "assignees": assignees,
            "current_upload_id": p.current_upload_id, "current_job_id": p.current_job_id,
            "can_manage": can_manage_project(user, p)}


def _upload_out(u: BOQUpload, names: dict[int, str], with_changes: bool = False) -> dict:
    lay = next((s.get("layout") for s in u.sheets or [] if s.get("name") == u.selected_sheet), None) or {}
    out = {"id": u.id, "version": u.version, "filename": u.filename, "size_bytes": u.size_bytes,
           "selected_sheet": u.selected_sheet, "has_macros": u.has_macros, "created_at": aware(u.created_at),
           "uploaded_by": names.get(u.uploaded_by, ""), "needs_columns": bool(lay.get("needs_mapping")),
           "changes": (u.change_summary or {}).get("counts")}
    if with_changes:
        out["change_summary"] = u.change_summary or {}
    return out


def detail(db: Session, user: User, p: BOQProject) -> dict:
    status, progress = projects.state(db, p)
    up = projects.current_upload(db, p)
    job = projects.current_job(db, p)
    names = _names(db, [p.created_by, up.uploaded_by if up else None])
    return {
        **_brief(p, user, _assignees(db, [p.id])[p.id], (status, progress)),
        "paused": p.paused, "created_at": aware(p.created_at), "created_by": names.get(p.created_by, ""),
        "created_by_id": p.created_by,
        "version_count": db.scalar(select(func.count(BOQUpload.id)).where(BOQUpload.project_id == p.id)) or 0,
        "current_version": _upload_out(up, names) if up else None,
        "current_job": None if job is None else {
            "id": job.id, "status": job.status, "processed": job.processed, "total": job.total, "error": job.error,
            "item_master_upload_id": job.item_master_upload_id, "carried_from_job_id": job.carried_from_job_id,
            "revision": (job.summary or {}).get("revision"), "rerun": (job.summary or {}).get("rerun")},
        "permissions": {"manage": can_manage_project(user, p), "assign": can(user, "projects:assign"),
                        "upload": can(user, "boq:upload"), "run": can(user, "mapping:run"),
                        "pause": can(user, "mapping:edit") or can(user, "mapping:run")},
    }


def _manageable(user: User, p: BOQProject) -> None:
    if not can_manage_project(user, p):
        raise HTTPException(403, "Only the project's creator or an admin can do this")


def _editable(p: BOQProject) -> None:
    try:
        projects.ensure_editable(p)
    except projects.ProjectLocked as e:
        raise HTTPException(409, str(e))


# ---- list and create ----
@router.get("")
def list_projects(q: str = "", status: str = "", limit: int = Query(200, le=1000), db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """The projects this user can open, most recently changed first, with three small counts."""
    stmt = select(BOQProject)
    ids = visible_project_ids(user)
    if ids is not None:
        stmt = stmt.where(BOQProject.id.in_(ids))
    rows = db.scalars(stmt.order_by(BOQProject.updated_at.desc(), BOQProject.id.desc())).all()
    live = {}
    for p in rows:  # progress of a run that is going changes line by line
        if p.status in ("processing", "paused") and p.archived_at is None:
            live[p.id] = projects.state(db, p)
    active = [p for p in rows if p.archived_at is None]
    status_of = lambda p: live.get(p.id, (p.status, p.progress))[0]  # noqa: E731
    summary = {"total": len(active), "in_progress": sum(status_of(p) not in ("paused", "completed", "draft") for p in active),
               "paused": sum(status_of(p) == "paused" for p in active), "archived": len(rows) - len(active)}
    if status == "archived":
        rows = [p for p in rows if p.archived_at is not None]
    else:
        rows = [p for p in active if not status or status_of(p) == status]
    needle = q.strip().lower()
    if needle:
        rows = [p for p in rows if needle in p.name.lower() or needle in (p.client_name or "").lower()]
    rows = rows[:limit]
    people = _assignees(db, [p.id for p in rows])
    return {"summary": summary, "items": [_brief(p, user, people[p.id], live.get(p.id)) for p in rows]}


@router.post("", status_code=201)
async def create_project(name: str = Form("", max_length=200), client_name: str = Form("", max_length=200),
                         project_type: str = Form("", max_length=8),
                         file: UploadFile | None = File(None), db: Session = Depends(get_db),
                         user: User = Depends(require("boq:upload"))):
    """A new project, normally with its BOQ workbook (version 1). Without a file it stays a draft."""
    upload = None
    has_file = file is not None and bool(file.filename)
    content, fname = await read_excel(file, (".xlsx", ".xlsm")) if has_file else (b"", "")
    kind = require_project_type(project_type) if has_file or project_type else ""
    if has_file:
        upload = store_boq(db, content, fname, user.id, kind)
    p = projects.create(db, name or (projects.default_name(upload.filename) if upload else ""), client_name, user.id, kind)
    if upload is not None:
        projects.attach_upload(db, p, upload, user.id)
    db.commit()
    return detail(db, user, p)


# ---- one project ----
@router.get("/{pid}")
def get_project(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return detail(db, user, project_for(db, user, pid))


@router.patch("/{pid}")
def edit_project(pid: int, body: ProjectEdit, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = project_for(db, user, pid)
    _manageable(user, p)
    changes = []
    if body.name is not None and body.name.strip() and body.name.strip() != p.name:
        changes.append(f"Renamed from “{p.name}” to “{body.name.strip()}”")
        p.name = body.name.strip()
    if body.client_name is not None and body.client_name.strip() != (p.client_name or ""):
        changes.append("Client changed")
        p.client_name = body.client_name.strip()
    if body.project_type is not None:
        kind = require_project_type(body.project_type)
        if kind != p.project_type:
            changes.append(f"Project type set to {kind}")
            p.project_type = kind
    if changes:
        projects.record(db, p, user.id, "; ".join(changes))
        p.updated_at = now()
        db.commit()
    return detail(db, user, p)


@router.post("/{pid}/archive")
def archive(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Hide a project from the main list. Nothing is deleted; it can be restored."""
    p = project_for(db, user, pid)
    _manageable(user, p)
    job = projects.current_job(db, p)
    if job is not None and job.status in projects.ACTIVE_JOB:
        raise HTTPException(409, "Mapping is running. Pause the project first, then archive it.")
    if p.archived_at is None:
        p.archived_at = now()
        projects.record(db, p, user.id, "Archived")
        db.commit()
    return detail(db, user, p)


@router.post("/{pid}/restore")
def restore(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = project_for(db, user, pid)
    _manageable(user, p)
    if p.archived_at is not None:
        p.archived_at = None
        projects.record(db, p, user.id, "Restored from the archive")
        p.updated_at = now()
        db.commit()
    return detail(db, user, p)


@router.delete("/{pid}")
def delete_project(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Permanently delete a project uploaded by mistake: every workbook version, mapping run,
    review decision and export, and the approvals the matcher learnt from it. Cannot be undone."""
    p = project_for(db, user, pid)
    _manageable(user, p)
    name = p.name
    try:
        paths = projects.delete_project(db, p)
    except projects.CannotDelete as e:
        raise HTTPException(409, str(e))
    db.commit()
    projects.after_delete(paths)
    log.info("Project %s (%s) deleted by user %s", pid, name, user.id)
    return {"ok": True}


@router.delete("/{pid}/versions/latest")
def delete_latest_version(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Delete the newest workbook version (a wrong file uploaded as a revision) with its runs.
    The previous version becomes current again."""
    p = project_for(db, user, pid)
    _manageable(user, p)
    if p.archived_at is not None:
        raise HTTPException(409, "This project is archived. Restore it first.")
    try:
        paths = projects.delete_latest_version(db, p, user.id)
    except projects.CannotDelete as e:
        raise HTTPException(409, str(e))
    db.commit()
    projects.after_delete(paths)
    return detail(db, user, p)


@router.post("/{pid}/pause")
def pause(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Set a project aside. A running mapping stops taking new lines; lines already being
    matched finish and are saved; everything done so far is kept for resuming."""
    p = project_for(db, user, pid)
    if not (can(user, "mapping:edit") or can(user, "mapping:run")):
        raise HTTPException(403, "You do not have permission to do this")
    if p.archived_at is not None:
        raise HTTPException(409, "This project is archived")
    if p.current_upload_id is None:
        raise HTTPException(409, "Upload a BOQ before pausing the project")
    job = projects.current_job(db, p)
    if job is not None and job.status in ("queued", "running"):
        jobs.request_pause(db, job)
    p.paused = True
    projects.sync(db, p, user.id, f"Paused by {user.full_name or user.name}")
    db.commit()
    return detail(db, user, p)


@router.post("/{pid}/resume")
def resume(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Continue a paused (or failed, or interrupted) project. Mapping picks up where it stopped:
    lines already matched are not matched again."""
    p = project_for(db, user, pid)
    if not (can(user, "mapping:edit") or can(user, "mapping:run")):
        raise HTTPException(403, "You do not have permission to do this")
    if p.archived_at is not None:
        raise HTTPException(409, "This project is archived. Restore it first.")
    job = projects.current_job(db, p)
    if job is not None and (job.status == "pausing" or jobs.busy(job.id)):
        raise HTTPException(409, "The project is still saving its progress. Try again in a moment.")
    requeue = job is not None and jobs.resume(db, job)
    p.paused = False
    try:
        projects.sync(db, p, user.id, f"Resumed by {user.full_name or user.name}")
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Another mapping run of this project is already active")
    if requeue:
        jobs.submit(job.id)
    return detail(db, user, p)


# ---- versions ----
@router.get("/{pid}/versions")
def versions(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = project_for(db, user, pid)
    rows = db.scalars(select(BOQUpload).where(BOQUpload.project_id == p.id).order_by(BOQUpload.version.desc())).all()
    runs = db.scalars(select(ProcessingHistory).where(ProcessingHistory.project_id == p.id)
                      .order_by(ProcessingHistory.id.desc())).all()
    names = _names(db, [u.uploaded_by for u in rows])
    out = []
    for u in rows:
        item = _upload_out(u, names, with_changes=True)
        item["current"] = u.id == p.current_upload_id
        item["runs"] = [{"id": r.id, "status": r.status, "created_at": aware(r.created_at),
                         "carried_from_job_id": r.carried_from_job_id, "revision": (r.summary or {}).get("revision")}
                        for r in runs if r.boq_upload_id == u.id]
        out.append(item)
    return out


def _version(db: Session, p: BOQProject, number: int) -> BOQUpload:
    u = db.scalar(select(BOQUpload).where(BOQUpload.project_id == p.id, BOQUpload.version == number))
    if u is None:
        raise HTTPException(404, f"Version {number} not found")
    return u


@router.get("/{pid}/versions/{number}/file")
def version_file(pid: int, number: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The workbook exactly as uploaded for that version."""
    p = project_for(db, user, pid)
    u = _version(db, p, number)
    path = Path(u.stored_path).resolve()
    if not path.is_relative_to(get_settings().storage_dir.resolve()) or not path.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(path, filename=u.filename, headers={"Cache-Control": "no-store"})


@router.get("/{pid}/compare")
def compare(pid: int, to_version: int | None = None, from_version: int | None = None, db: Session = Depends(get_db),
            user: User = Depends(current_user)):
    """Line-by-line differences between two versions (default: the current one and the one before)."""
    p = project_for(db, user, pid)
    new = _version(db, p, to_version) if to_version else projects.current_upload(db, p)
    if new is None:
        raise HTTPException(404, "This project has no BOQ yet")
    old = _version(db, p, from_version) if from_version else (db.get(BOQUpload, new.previous_upload_id)
                                                              if new.previous_upload_id else None)
    if old is None:
        raise HTTPException(409, "There is no earlier version to compare with")
    try:
        return projects.compare(old, new)
    except Exception as e:
        raise HTTPException(422, f"These versions could not be compared: {e}")


def _reuse_layout(prev: BOQUpload, new: BOQUpload, project_type: str = "") -> None:
    """A revision normally keeps the worksheets and columns the engineer confirmed last time.
    Worksheets the previous version did not have are processed with them."""
    known = {s.get("name") for s in prev.sheets or []}
    added = [s["name"] for s in new.sheets or []
             if s.get("name") not in known and (s.get("review") or {}).get("relevant")]
    if prev.selected_sheet == COMBINED_SHEET:
        entry = next((s for s in prev.sheets or [] if s.get("name") == COMBINED_SHEET), None)
        _reuse_combination(prev, new, ((entry or {}).get("combined_from") or []) + added, project_type)
        return
    layout = jobs.boq_layout(prev, prev.selected_sheet)
    if not layout or not any(s.get("name") == prev.selected_sheet for s in new.sheets or []):
        return
    if added and layout.get("format") == "generic":
        _reuse_combination(prev, new, [prev.selected_sheet, *added], project_type)
        return
    before = (copy.deepcopy(new.sheets), new.selected_sheet)
    sheets = [dict(s) for s in new.sheets]
    for s in sheets:
        if s.get("name") == prev.selected_sheet:
            s["layout"], s["header_row"] = copy.deepcopy(layout), layout.get("header_row")
    new.sheets, new.selected_sheet = sheets, prev.selected_sheet
    try:
        if not projects.parse_version(new).lines:
            raise ValueError("no lines")
    except Exception:
        new.sheets, new.selected_sheet = before


def _reuse_combination(prev: BOQUpload, new: BOQUpload, wanted: list[str], project_type: str) -> None:
    """Combine these worksheets of a revision (those it still has), with the columns confirmed last time."""
    have = {s.get("name"): dict(s) for s in new.sheets or [] if s.get("name") != COMBINED_SHEET}
    names = [n for n in wanted if n in have]
    if len(names) < 2:
        return
    for n in names:
        layout = jobs.boq_layout(prev, n)
        if layout and any(s.get("name") == n for s in prev.sheets or []):
            have[n]["layout"], have[n]["header_row"] = copy.deepcopy(layout), layout.get("header_row")
    before = (copy.deepcopy(new.sheets), new.selected_sheet)
    try:
        # Written to the same file as any combination made at upload; the entries below replace it.
        layout = combine_sheets(new.stored_path, [have[n] for n in names],
                                Path(new.stored_path).parent / COMBINED_FILE, project_type)
        new.sheets = [have[s["name"]] for s in before[0] if s.get("name") in have] + [combined_entry(layout)]
        new.selected_sheet = COMBINED_SHEET
        if not projects.parse_version(new).lines:
            raise ValueError("no lines")
    except Exception:
        log.warning("The previous worksheets could not be combined for the revision", exc_info=True)
        new.sheets, new.selected_sheet = before


@router.post("/{pid}/versions", status_code=201)
async def upload_revision(pid: int, file: UploadFile = File(...), project_type: str = Form("", max_length=8),
                          db: Session = Depends(get_db),
                          user: User = Depends(require("boq:upload"))):
    """Upload a revised BOQ as the next version. The earlier versions, their runs and every
    review decision are kept. When the columns are known, mapping starts straight away and
    only lines that are new or changed are matched; unchanged lines keep their components and
    approvals."""
    p = project_for(db, user, pid)
    _editable(p)
    prev_job = projects.current_job(db, p)
    if prev_job is not None and prev_job.status in projects.ACTIVE_JOB:
        raise HTTPException(409, "Mapping is running. Wait for it to finish, or pause the project, first.")
    content, name = await read_excel(file, (".xlsx", ".xlsm"))
    prev = projects.current_upload(db, p)
    # Chosen once per project; asked for here when the project does not have it yet.
    kind = require_project_type(project_type or p.project_type)
    p.project_type = kind
    upload = store_boq(db, content, name, user.id, kind)
    if prev is not None:
        _reuse_layout(prev, upload, kind)
    projects.attach_upload(db, p, upload, user.id)
    if prev is not None:
        try:
            diff = projects.compare(prev, upload)
            upload.change_summary = {"against_version": prev.version, "counts": diff["counts"],
                                     "items": diff["items"][:300], "truncated": diff["truncated"] or len(diff["items"]) > 300}
        except Exception as e:  # e.g. the new version's columns still need confirming
            upload.change_summary = {"against_version": prev.version, "error": str(e)}
    started = None
    layout = jobs.boq_layout(upload, upload.selected_sheet) or {}
    # A revised BOQ is mapped against the Item Master every BOQ uses now.
    im = item_master_store.current(db) if prev_job else None
    if (prev_job is not None and prev_job.status in ("completed", "paused") and im is not None and im.status == "ready"
            and not layout.get("needs_mapping") and can(user, "mapping:run")):
        started = jobs.create_run(db, p, upload, im.id, dict(prev_job.config), upload.selected_sheet, user.id,
                                  carried_from=prev_job.id)
    db.commit()
    if started is not None:
        jobs.submit(started.id)
    return {**detail(db, user, p), "started_job_id": started.id if started else None,
            "change_summary": upload.change_summary}


# ---- history ----
@router.get("/{pid}/history")
def history(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = project_for(db, user, pid)
    rows = db.scalars(select(ProjectStatusHistory).where(ProjectStatusHistory.project_id == p.id)
                      .order_by(ProjectStatusHistory.id.desc()).limit(200)).all()
    names = _names(db, [r.user_id for r in rows])
    return [{"from": r.from_status, "to": r.to_status, "note": r.note, "by": names.get(r.user_id, ""),
             "at": aware(r.created_at)} for r in rows]


# ---- assignments ----
@router.get("/{pid}/members")
def members(pid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    p = project_for(db, user, pid)
    owner = db.get(User, p.created_by) if p.created_by else None
    rows = db.execute(select(ProjectAssignment, User).join(User, User.id == ProjectAssignment.user_id)
                      .where(ProjectAssignment.project_id == p.id).order_by(User.full_name)).all()
    return {"owner": None if owner is None else {"id": owner.id, "full_name": owner.full_name or owner.name},
            "members": [{"user_id": u.id, "full_name": u.full_name or u.name, "username": u.name, "role": u.role,
                         "added_at": aware(m.created_at)} for m, u in rows]}


@router.post("/{pid}/members", status_code=201)
def add_member(pid: int, body: MemberIn, db: Session = Depends(get_db), user: User = Depends(require("projects:assign"))):
    p = project_for(db, user, pid)
    target = db.get(User, body.user_id)
    if target is None or not target.is_active:
        raise HTTPException(404, "User not found")
    exists = db.scalar(select(ProjectAssignment).where(ProjectAssignment.project_id == p.id,
                                                       ProjectAssignment.user_id == target.id))
    if exists is None and target.id != p.created_by:
        db.add(ProjectAssignment(project_id=p.id, user_id=target.id, added_by=user.id))
        projects.record(db, p, user.id, f"{target.full_name or target.name} assigned")
        db.commit()
    return {"ok": True}


@router.delete("/{pid}/members/{member_id}")
def remove_member(pid: int, member_id: int, db: Session = Depends(get_db),
                  user: User = Depends(require("projects:assign"))):
    p = project_for(db, user, pid)
    row = db.scalar(select(ProjectAssignment).where(ProjectAssignment.project_id == p.id,
                                                    ProjectAssignment.user_id == member_id))
    if row is None:
        raise HTTPException(404, "This person is not assigned to the project")
    db.delete(row)
    projects.record(db, p, user.id, "Assignment removed")
    db.commit()
    return {"ok": True}
