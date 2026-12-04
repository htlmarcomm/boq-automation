"""BOQ projects: status and progress derived from the real workflow, status history, version
comparison, and linking pre-project data to projects.

A project's status is never set by a page. sync() works it out from the project's current
workbook version, its current run and that run's review state, and records every change.
"""
import logging
from collections import defaultdict
from pathlib import Path

import shutil

from sqlalchemy import case, delete, func, select

from app.core.config import get_settings
from app.models.tables import (
    BOQDescription, BOQProject, BOQUpload, ComponentMapping, ExportRecord, KnowledgeParent, KytesExport,
    MappingApproval, ProcessingHistory, ProjectAssignment, ProjectMember, ProjectStatusHistory, now,
)
from app.services.ai_matching.requirements import precedent_key

log = logging.getLogger(__name__)

STATUSES = ("draft", "uploaded", "processing", "in_progress", "paused", "under_review", "approved", "completed", "failed")
ACTIVE_JOB = ("queued", "running", "pausing")
NOT_MAPPED = ("skipped", "mapped", "incomplete", "zero", "non_billable")  # lines that never get components from a run
# Audit actions written by the system, not by a reviewer.
SYSTEM_ACTIONS = ("carried_over", "auto_approve")


class ProjectLocked(Exception):
    """The project cannot be changed right now (paused or archived)."""


def default_name(filename: str) -> str:
    return Path(filename).stem.replace("_", " ").strip()[:200] or "Untitled BOQ"


def current_upload(db, p: BOQProject) -> BOQUpload | None:
    return db.get(BOQUpload, p.current_upload_id) if p.current_upload_id else None


def current_job(db, p: BOQProject) -> ProcessingHistory | None:
    return db.get(ProcessingHistory, p.current_job_id) if p.current_job_id else None


def review_counts(db, job_id: int) -> tuple[int, int]:
    """(live components on in-scope lines, approved ones) of a run. Rejected ones don't count."""
    row = db.execute(
        select(func.count(ComponentMapping.id), func.sum(case((ComponentMapping.status == "approved", 1), else_=0)))
        .join(BOQDescription, BOQDescription.id == ComponentMapping.description_id)
        .where(BOQDescription.job_id == job_id, BOQDescription.status.notin_(NOT_MAPPED),
               ComponentMapping.status != "incorrect")).one()
    return row[0] or 0, row[1] or 0


def state(db, p: BOQProject) -> tuple[str, int]:
    """(status, progress 0-100) from what has actually happened to the project.

    Progress is how far mapping has got while a run is going, then the share of suggested
    components approved, and 100 once approved or exported.
    """
    if p.current_upload_id is None:
        return "draft", 0
    job = current_job(db, p)
    if job is None:
        return ("paused" if p.paused else "uploaded"), 0
    run_pct = int(job.processed * 100 / job.total) if job.total else 0
    if job.status in ACTIVE_JOB:
        return "processing", run_pct
    if job.status == "paused":
        return "paused", run_pct
    if job.status == "failed":
        return "failed", run_pct
    total, approved = review_counts(db, job.id)
    pct = int(approved * 100 / total) if total else 0
    if p.paused:
        return "paused", pct
    last_review = db.scalar(select(func.max(MappingApproval.created_at)).where(
        MappingApproval.job_id == job.id, MappingApproval.action.notin_(SYSTEM_ACTIONS)))
    last_export = db.scalar(select(func.max(ExportRecord.created_at)).where(
        ExportRecord.job_id == job.id, ExportRecord.status == "verified"))
    if last_export is not None and (last_review is None or _naive(last_export) >= _naive(last_review)):
        return "completed", 100
    if total and approved == total:
        return "approved", 100
    if last_review is not None or approved:
        return "under_review", pct
    return "in_progress", pct


def _naive(dt):
    return dt.replace(tzinfo=None) if dt is not None and dt.tzinfo is not None else dt


def sync(db, p: BOQProject | int | None, user_id: int | None = None, note: str = "", touched: bool = True) -> BOQProject | None:
    """Recompute status and progress; record a status change. The caller commits."""
    if isinstance(p, int):
        p = db.get(BOQProject, p)
    if p is None:
        return None
    db.flush()
    status, progress = state(db, p)
    if status != p.status:
        db.add(ProjectStatusHistory(project_id=p.id, from_status=p.status or "", to_status=status,
                                    user_id=user_id, note=note))
        p.status = status
    p.progress = progress
    if touched:
        p.updated_at = now()
    return p


def record(db, p: BOQProject, user_id: int | None, note: str) -> None:
    """A user action worth keeping in the status history even when the status stays the same."""
    db.add(ProjectStatusHistory(project_id=p.id, from_status=p.status, to_status=p.status, user_id=user_id, note=note))


def ensure_editable(p: BOQProject) -> None:
    if p.archived_at is not None:
        raise ProjectLocked("This project is archived. Restore it to make changes.")
    if p.paused:
        raise ProjectLocked("This project is paused. Resume it to make changes.")


def project_of_job(db, job: ProcessingHistory) -> BOQProject | None:
    pid = job.project_id or (job.boq.project_id if job.boq else None)
    return db.get(BOQProject, pid) if pid else None


def create(db, name: str, client: str, user_id: int | None, project_type: str = "") -> BOQProject:
    p = BOQProject(name=name.strip()[:200] or "Untitled BOQ", client_name=(client or "").strip()[:200],
                   project_type=project_type,
                   status="draft", created_by=user_id)
    db.add(p)
    db.flush()
    db.add(ProjectStatusHistory(project_id=p.id, from_status="", to_status="draft", user_id=user_id, note="Created"))
    return p


class CannotDelete(Exception):
    """A BOQ cannot be deleted right now (a mapping run of it is still going)."""


def _purge_uploads(db, uploads: list[BOQUpload]) -> list[Path]:
    """Delete uploads with every run of them and everything those runs produced: lines,
    components, review history, exports and the approvals learnt from them. Returns the
    folders and files to remove from disk once the deletion is committed. The caller commits."""
    from app.services import jobs  # jobs imports this module
    upload_ids = [u.id for u in uploads]
    if not upload_ids:
        return []
    runs = db.scalars(select(ProcessingHistory).where(ProcessingHistory.boq_upload_id.in_(upload_ids))).all()
    if any(r.status in ACTIVE_JOB or jobs.busy(r.id) for r in runs):
        raise CannotDelete("Mapping is running on this BOQ. Pause it and wait for it to stop, then delete it.")
    run_ids = [r.id for r in runs]
    storage = get_settings().storage_dir
    paths: list[Path] = [Path(u.stored_path).parent for u in uploads if u.stored_path]
    if run_ids:
        for e in db.scalars(select(ExportRecord).where(ExportRecord.job_id.in_(run_ids))):
            paths.append(storage / "exports" / str(e.id))
        for k in db.scalars(select(KytesExport).where(KytesExport.job_id.in_(run_ids))):
            paths.append(storage / "kytes_exports" / str(k.id))
        desc_ids = select(BOQDescription.id).where(BOQDescription.job_id.in_(run_ids))
        # Approvals of these lines stop teaching the matcher (feedback records are keyed by line).
        feedback = db.scalars(select(KnowledgeParent).where(KnowledgeParent.source == "feedback",
                                                            KnowledgeParent.job_id.in_(run_ids))).all()
        for kp in feedback:
            db.delete(kp)  # with its components
        db.execute(delete(KytesExport).where(KytesExport.job_id.in_(run_ids)))
        db.execute(delete(ExportRecord).where(ExportRecord.job_id.in_(run_ids)))
        db.execute(delete(MappingApproval).where(MappingApproval.job_id.in_(run_ids)))
        db.execute(delete(ComponentMapping).where(ComponentMapping.description_id.in_(desc_ids)))
        db.execute(delete(BOQDescription).where(BOQDescription.job_id.in_(run_ids)))
        db.execute(delete(ProcessingHistory).where(ProcessingHistory.id.in_(run_ids)))
    db.execute(delete(ProjectMember).where(ProjectMember.boq_upload_id.in_(upload_ids)))
    db.execute(delete(BOQUpload).where(BOQUpload.id.in_(upload_ids)))
    return paths


def after_delete(paths: list[Path]) -> None:
    """Once a deletion is committed: forget the approvals it removed and remove its stored
    folders, only ever inside the application's own storage."""
    from app.services.knowledge.service import cache
    cache.bump()
    root = get_settings().storage_dir.resolve()
    for path in paths:
        try:
            target = path.resolve()
            target.relative_to(root)
        except (OSError, ValueError):
            continue
        if target != root and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)


def delete_project(db, p: BOQProject) -> list[Path]:
    """Delete a project and all of it: every workbook version, run, review decision and export.
    Returns the stored folders to remove after commit. The caller commits."""
    uploads = db.scalars(select(BOQUpload).where(BOQUpload.project_id == p.id)).all()
    paths = _purge_uploads(db, list(uploads))
    db.execute(delete(ProjectAssignment).where(ProjectAssignment.project_id == p.id))
    db.execute(delete(ProjectStatusHistory).where(ProjectStatusHistory.project_id == p.id))
    db.delete(p)
    db.flush()
    return paths


def delete_latest_version(db, p: BOQProject, user_id: int | None) -> list[Path]:
    """Delete a project's newest workbook version (say, the wrong file was uploaded as a revision)
    with its runs. The previous version becomes current again, with its latest run.
    Returns the stored folders to remove after commit. The caller commits."""
    rows = db.scalars(select(BOQUpload).where(BOQUpload.project_id == p.id)
                      .order_by(BOQUpload.version.desc())).all()
    if len(rows) < 2:
        raise CannotDelete("This is the project's only version. Delete the whole project instead.")
    latest, previous = rows[0], rows[1]
    label = f"Version {latest.version} deleted: {latest.filename}"
    paths = _purge_uploads(db, [latest])
    last_run = db.scalar(select(ProcessingHistory).where(ProcessingHistory.boq_upload_id == previous.id)
                         .order_by(ProcessingHistory.id.desc()).limit(1))
    p.current_upload_id = previous.id
    p.current_job_id = last_run.id if last_run else None
    db.flush()
    before = p.status
    sync(db, p, user_id, label)
    if p.status == before:  # sync only records a change of status; the deletion is always recorded
        record(db, p, user_id, label)
    return paths


def attach_upload(db, p: BOQProject, upload: BOQUpload, user_id: int | None) -> None:
    """Make an upload the project's newest version."""
    previous = current_upload(db, p)
    # Numbered before the upload joins the project, or it would count itself.
    latest = db.scalar(select(func.max(BOQUpload.version)).where(BOQUpload.project_id == p.id,
                                                                 BOQUpload.id != upload.id)) or 0
    upload.project_id = p.id
    upload.version = latest + 1
    upload.previous_upload_id = previous.id if previous else None
    p.current_upload_id = upload.id
    p.current_job_id = None  # a new version has not been mapped yet
    p.paused = False
    db.flush()
    sync(db, p, user_id, f"Version {upload.version} uploaded: {upload.filename}")


# ---- version comparison ----
def _key(line) -> tuple:
    return (precedent_key(line.row.text, line.context), (line.row.uom or "").strip().lower(),
            line.row.cost_sheet_type or "")


def line_key(desc: BOQDescription) -> tuple:
    """The same identity for a stored line, ignoring an engineer's edit of its text."""
    original = (desc.edits or {}).get("original", {})
    text = original.get("description", desc.description)
    uom = original.get("uom", desc.uom)
    return (precedent_key(text, desc.context or []), (uom or "").strip().lower(), desc.cost_sheet_type or "")


def diff_lines(old_lines, new_lines, limit: int = 1000) -> dict:
    """What changed between two parses of a BOQ.

    A line is the same line when its text and section heading (normalised), unit and Cost
    Sheet Type match; a quantity change alone keeps it the same line. Lines left over are paired
    by their Unique No. (modified) or reported as added / removed.
    """
    pool = defaultdict(list)
    for l in old_lines:
        pool[_key(l)].append(l)
    counts = {"unchanged": 0, "quantity_changed": 0, "modified": 0, "added": 0, "removed": 0}
    items, leftover_new = [], []
    for l in new_lines:
        bucket = pool.get(_key(l))
        if bucket:
            o = bucket.pop(0)
            if (o.row.billable_qty or 0) != (l.row.billable_qty or 0) or o.row.qty_state != l.row.qty_state:
                counts["quantity_changed"] += 1
                items.append(_item("quantity_changed", o, l))
            else:
                counts["unchanged"] += 1
        else:
            leftover_new.append(l)
    leftover_old = [l for b in pool.values() for l in b]
    by_uno = {o.row.unique_no: o for o in leftover_old if o.row.unique_no}
    for l in leftover_new:
        o = by_uno.pop(l.row.unique_no, None) if l.row.unique_no else None
        if o is not None:
            leftover_old.remove(o)
            counts["modified"] += 1
            items.append(_item("modified", o, l))
        else:
            counts["added"] += 1
            items.append(_item("added", None, l))
    for o in leftover_old:
        counts["removed"] += 1
        items.append(_item("removed", o, None))
    items.sort(key=lambda x: (x["new_row"] or x["old_row"] or 0))
    return {"counts": counts, "items": items[:limit], "truncated": len(items) > limit}


def _item(change: str, o, n) -> dict:
    def side(l):
        return None if l is None else {"row": l.row.row, "unique_no": l.row.unique_no, "description": l.row.text,
                                       "context": l.context[:1], "uom": l.row.uom, "quantity": l.row.billable_qty}
    return {"change": change, "old": side(o), "new": side(n),
            "old_row": o.row.row if o else None, "new_row": n.row.row if n else None}


def parse_version(upload: BOQUpload):
    from app.services.boq_parser.parser import parse_boq
    from app.services.jobs import boq_layout, sheet_path
    return parse_boq(sheet_path(upload, upload.selected_sheet), upload.selected_sheet, boq_layout(upload, upload.selected_sheet))


def compare(old: BOQUpload, new: BOQUpload) -> dict:
    result = diff_lines(parse_version(old).lines, parse_version(new).lines)
    return {**result, "from_version": old.version, "to_version": new.version}


# ---- pre-project data ----
def backfill(db) -> int:
    """Give every upload made before projects existed its own project (version 1), link its runs,
    and copy assignments. Only new columns are filled in; nothing existing is changed. Idempotent."""
    made = 0
    for upload in db.scalars(select(BOQUpload).where(BOQUpload.project_id.is_(None)).order_by(BOQUpload.id)).all():
        runs = db.scalars(select(ProcessingHistory).where(ProcessingHistory.boq_upload_id == upload.id)
                          .order_by(ProcessingHistory.id)).all()
        last = runs[-1] if runs else None
        p = BOQProject(name=default_name(upload.filename), status="draft", created_by=upload.uploaded_by,
                       created_at=upload.created_at, updated_at=(last.finished_at or last.created_at) if last else upload.created_at,
                       current_upload_id=upload.id, current_job_id=last.id if last else None)
        db.add(p)
        db.flush()
        upload.project_id, upload.version = p.id, 1
        for r in runs:
            r.project_id = p.id
        db.add(ProjectStatusHistory(project_id=p.id, from_status="", to_status="draft", user_id=upload.uploaded_by,
                                    note="Project created for an upload made before projects existed"))
        sync(db, p, touched=False)
        made += 1
    for job in db.scalars(select(ProcessingHistory).where(ProcessingHistory.project_id.is_(None))).all():
        job.project_id = job.boq.project_id if job.boq else None
    for m in db.scalars(select(ProjectMember)).all():
        upload = db.get(BOQUpload, m.boq_upload_id)
        if upload is None or upload.project_id is None:
            continue
        exists = db.scalar(select(ProjectAssignment.id).where(ProjectAssignment.project_id == upload.project_id,
                                                              ProjectAssignment.user_id == m.user_id))
        if exists is None:
            db.add(ProjectAssignment(project_id=upload.project_id, user_id=m.user_id, added_by=m.added_by,
                                     created_at=m.created_at))
    db.commit()
    if made:
        log.info("Created %d projects for earlier uploads", made)
    return made
