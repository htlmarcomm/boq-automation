from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from app.api.deps import (
    boq_for, can, can_open_boq, can_open_project, current_user, description_for, export_for, job_for, mapping_for,
    project_for, require, visible_project_ids,
)
from app.api.files import read_excel, require_project_type, store_boq
from app.core.config import get_settings
from app.core.cost_sheets import REGISTRY
from app.database.session import get_db
from app.models.tables import (
    BOQDescription, BOQUpload, ComponentMapping, ExportRecord, HistoricalBOQ, HistoricalScan, ItemMasterComponent,
    ItemMasterUpload, KnowledgeComponent, KnowledgeParent, KytesExport, MappingApproval, ProcessingHistory, User,
)
from app.schemas import api as s
from app.services import gaps as gap_causes, jobs, kytes_service, metrics, projects
from app.services.item_master import bundle, exclusions, store as item_master_store
from app.services.excel_export import kytes
from app.services.boq_parser.combine import COMBINED_FILE, COMBINED_SHEET, combine_sheets, combined_entry
from app.services.boq_parser.layout import detect_layout, layout_at, validate_layout
from app.services.boq_parser.parser import parse_boq, parse_generic
from app.services.boq_parser.units import units_differ
from app.services.excel_processor.workbook import WorkbookError, inspect_boq, open_values, preview_sheet
from app.services.knowledge import service as knowledge

# Every route here needs a signed-in user; individual routes add permission and project checks.
router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


def _audit(db, desc: BOQDescription, action: str, user: User, mapping=None, previous=None, **detail) -> None:
    db.add(MappingApproval(job_id=desc.job_id, description_id=desc.id, mapping_id=mapping.id if mapping else None,
                           action=action, item_no=mapping.item_no if mapping else None, previous_item_no=previous,
                           detail=detail, user_id=user.id))


def _scoped(stmt, user: User, project_column):
    """Limit a query to the projects this user may open."""
    ids = visible_project_ids(user)
    return stmt if ids is None else stmt.where(project_column.in_(ids))


def _lock(db, job_id: int):
    """Refuse changes to a paused or archived project. Returns the project."""
    job = db.get(ProcessingHistory, job_id)
    p = projects.project_of_job(db, job) if job else None
    if p is not None:
        try:
            projects.ensure_editable(p)
        except projects.ProjectLocked as e:
            raise HTTPException(409, str(e))
    return p


def _save(db, job_id: int, user: User) -> None:
    """Commit a change and bring the project's status and progress up to date with it."""
    job = db.get(ProcessingHistory, job_id)
    projects.sync(db, projects.project_of_job(db, job) if job else None, user.id)
    db.commit()


def _require_eligible(desc: BOQDescription) -> None:
    excluded = exclusions.term_in(desc.description)
    if excluded:  # the exclusion covers the parent description too: not even by hand
        raise HTTPException(409, f"This BOQ description names {excluded}, which is excluded; it gets no "
                                 "component mapping, manual or automatic.")
    if desc.status == "non_billable":
        raise HTTPException(409, f"{desc.skip_reason}. Components are not added to non-billable items.")
    if desc.status == "zero":  # zero quantity or unit: deliberately left without components
        raise HTTPException(409, desc.skip_reason or "No components can be added because the quantity or unit is 0.")
    if desc.status == "incomplete":
        raise HTTPException(409, f"{desc.skip_reason}. Components are only added to BOQ items that have "
                                 "both a unit and a quantity.")


def _settle(desc: BOQDescription) -> None:
    """Keep a description's status honest after manual edits."""
    if desc.status in ("skipped", "mapped", "incomplete", "zero", "non_billable"):
        return
    if desc.status == "scope_review" and not desc.mappings:
        return
    if desc.mappings:
        desc.status = "partial" if desc.unmatched else "matched"
    else:
        desc.status = "unmatched"


_read_excel = read_excel


# ---- configuration ----
@router.get("/config/options")
def options():
    cfg = get_settings()
    return {
        "cost_sheet_types": [{"name": n, "group": REGISTRY[n].group, "activity": REGISTRY[n].activity}
                             for n in cfg.enabled_types if n in REGISTRY],
        "all_cost_sheet_types": list(REGISTRY),
        "ai_mode": cfg.resolved_ai_mode, "model": cfg.active_model,
        "embedding_backend": cfg.embedding_backend,
        "database": "postgresql" if cfg.database_url.startswith("postgres") else "sqlite",
        "defaults": {"confidence_threshold": cfg.default_confidence_threshold,
                     "max_candidates": cfg.default_max_candidates,
                     "auto_approve": cfg.auto_approve_enabled, "auto_approve_threshold": cfg.auto_approve_threshold,
                     "add_all_matches": cfg.add_all_matches},
    }


# ---- uploads ----
@router.post("/uploads/boq", response_model=s.BOQUploadOut)
async def upload_boq(file: UploadFile = File(...), project_type: str = Form(""), db: Session = Depends(get_db),
                     user: User = Depends(require("boq:upload"))):
    """Upload a BOQ: every upload becomes a project of its own (version 1). To add a version to
    an existing project use POST /api/projects/{id}/versions."""
    content, name = await _read_excel(file, (".xlsx", ".xlsm"))
    kind = require_project_type(project_type)
    row = store_boq(db, content, name, user.id, kind)
    p = projects.create(db, projects.default_name(name), "", user.id, kind)
    projects.attach_upload(db, p, row, user.id)
    db.commit()
    return row


@router.get("/uploads/boq", response_model=list[s.BOQUploadOut])
def list_boq(project_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    stmt = _scoped(select(BOQUpload), user, BOQUpload.project_id)
    if project_id is not None:
        stmt = stmt.where(BOQUpload.project_id == project_id)
    return db.scalars(stmt.order_by(BOQUpload.id.desc()).limit(50)).all()


class LayoutIn(BaseModel):
    sheet: str
    header_row: int | None = None
    columns: dict[str, int | None] = {}


def _layout_summary(parsed) -> dict:
    headings = sum(1 for r in parsed.rows if r.sales_item != "Y")
    sample = [{"row": l.row.row, "text": l.row.text, "context": l.context[:2], "quantity": l.row.billable_qty,
               "unit": l.row.uom} for l in parsed.lines[:6]]
    return {"lines": len(parsed.lines), "headings": headings, "sample": sample, "warnings": parsed.warnings[:5]}


@router.get("/uploads/boq/{uid}/layout")
def detect_boq_layout(uid: int, sheet: str, header_row: int | None = None, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    """Suggested columns for a worksheet, optionally from a header row the engineer picked."""
    row = boq_for(db, user, uid)
    if sheet == COMBINED_SHEET and jobs.boq_layout(row, sheet):
        return jobs.boq_layout(row, sheet)  # written by the app: its columns are known
    wb = open_values(jobs.sheet_path(row, sheet))
    try:
        if sheet not in wb.sheetnames:
            raise HTTPException(404, f"Worksheet not found: {sheet}")
        ws = wb[sheet]
        return layout_at(ws, header_row) if header_row else detect_layout(ws)
    finally:
        wb.close()


@router.put("/uploads/boq/{uid}/layout")
def save_boq_layout(uid: int, body: LayoutIn, db: Session = Depends(get_db), user: User = Depends(require("boq:upload"))):
    """Confirm which worksheet, header row and columns hold the BOQ. Nothing in the file changes."""
    row = boq_for(db, user, uid)
    project = db.get(projects.BOQProject, row.project_id) if row.project_id else None
    if project is not None:
        try:
            projects.ensure_editable(project)
        except projects.ProjectLocked as e:
            raise HTTPException(409, str(e))
    if body.sheet == COMBINED_SHEET and jobs.boq_layout(row, body.sheet):
        # The combined worksheet's columns are the app's own: choosing it only selects it again.
        return _select_sheet(db, row, project, user, body.sheet, jobs.boq_layout(row, body.sheet))
    wb = open_values(row.stored_path)
    try:
        if body.sheet not in wb.sheetnames:
            raise HTTPException(404, f"Worksheet not found: {body.sheet}")
        ws = wb[body.sheet]
        detected = detect_layout(ws)
        if detected["format"] == "sales_bom" and not body.columns:
            layout = detected
        else:
            layout = layout_at(ws, body.header_row) if body.header_row else detected
            layout.update(columns={k: v for k, v in body.columns.items() if v is not None},
                          confidence="confirmed", needs_mapping=False, notes=[])
            problems = validate_layout(layout)
            if problems:
                raise HTTPException(422, " ".join(problems))
            if layout["format"] == "generic" and layout["header_row"]:
                headers = layout["headers"]
                for role, col in layout["columns"].items():
                    if col >= max(len(headers), ws.max_column or 0):
                        raise HTTPException(422, f"Column {col + 1} for {role} is outside the sheet")
        try:
            parsed = parse_generic(ws, layout) if layout["format"] == "generic" else None
        except WorkbookError as e:
            raise HTTPException(422, str(e))
    finally:
        wb.close()
    if parsed is None:
        parsed = parse_boq(row.stored_path, body.sheet, layout)
    if not parsed.lines:
        raise HTTPException(422, "No BOQ items were found with these columns. " + " ".join(parsed.warnings))
    sheets = [dict(x) for x in row.sheets or []]
    for x in sheets:
        if x.get("name") == body.sheet:
            x["layout"] = layout
            x["header_row"] = layout["header_row"]
    row.sheets = sheets
    row.selected_sheet = body.sheet
    if project is not None:
        projects.sync(db, project, user.id)
    db.commit()
    return {"upload": s.BOQUploadOut.model_validate(row).model_dump(mode="json"), "summary": _layout_summary(parsed)}


def _select_sheet(db, row, project, user, sheet: str, layout: dict) -> dict:
    """Make an already-known worksheet the one processed, after checking it still yields BOQ items."""
    try:
        parsed = parse_boq(jobs.sheet_path(row, sheet), sheet, layout)
    except WorkbookError as e:
        raise HTTPException(422, str(e))
    if not parsed.lines:
        raise HTTPException(422, "No BOQ items were found. " + " ".join(parsed.warnings))
    row.selected_sheet = sheet
    if project is not None:
        projects.sync(db, project, user.id)
    db.commit()
    return {"upload": s.BOQUploadOut.model_validate(row).model_dump(mode="json"), "summary": _layout_summary(parsed)}


class CombineIn(BaseModel):
    sheets: list[str] = Field(min_length=2)


@router.post("/uploads/boq/{uid}/combine")
def combine_boq_sheets(uid: int, body: CombineIn, db: Session = Depends(get_db),
                       user: User = Depends(require("boq:upload"))):
    """Process several worksheets as one BOQ, one below the other, each under its sheet name.
    The original file is not changed: the combined worksheet is written to a new file beside it."""
    row = boq_for(db, user, uid)
    project = db.get(projects.BOQProject, row.project_id) if row.project_id else None
    if project is not None:
        try:
            projects.ensure_editable(project)
        except projects.ProjectLocked as e:
            raise HTTPException(409, str(e))
    by_name = {x.get("name"): x for x in row.sheets or []}
    names = list(dict.fromkeys(body.sheets))
    if COMBINED_SHEET in names:
        raise HTTPException(422, f"'{COMBINED_SHEET}' is itself a combination; choose the original worksheets")
    try:
        layout = combine_sheets(row.stored_path, [by_name.get(n) or {"name": n} for n in names],
                                jobs.sheet_path(row, COMBINED_SHEET) if COMBINED_SHEET in by_name
                                else Path(row.stored_path).parent / COMBINED_FILE,
                                project.project_type if project else "")
    except WorkbookError as e:
        raise HTTPException(422, str(e))
    entry = combined_entry(layout)
    row.sheets = [dict(x) for x in row.sheets or [] if x.get("name") != COMBINED_SHEET] + [entry]
    return _select_sheet(db, row, project, user, COMBINED_SHEET, entry["layout"])


@router.get("/uploads/boq/{uid}/preview")
def boq_preview(uid: int, sheet: str | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    row = boq_for(db, user, uid)
    try:
        return preview_sheet(jobs.sheet_path(row, sheet or row.selected_sheet), sheet or row.selected_sheet)
    except WorkbookError as e:
        raise HTTPException(422, str(e))


@router.post("/uploads/item-master", response_model=s.ItemMasterUploadOut)
async def upload_item_master(tasks: BackgroundTasks, file: UploadFile = File(...), db: Session = Depends(get_db),
                             user: User = Depends(require("item_master:manage"))):
    """Replace the Item Master every BOQ uses. The same file again is recognised by its content and
    not stored a second time; it simply becomes the current one again."""
    content, name = await _read_excel(file, (".xlsx",))
    # The Item Master is two files used together, Components (CO-) and Installation (IN-). Each is kept
    # permanently; a file replaces only its own half and the combination becomes the current Item Master.
    kind = _item_master_kind(content, name)
    if kind:
        bundle.save_source(kind, content, name)
        if kind == "installation" or bundle.source_path("installation").exists():
            row, new = bundle.prepare()
            if new:
                tasks.add_task(jobs.ingest_item_master, row.id)
            return {**s.ItemMasterUploadOut.model_validate(row).model_dump(), "duplicate": not new}
    digest = item_master_store.sha256_bytes(content)
    same = item_master_store.find_same(db, digest)
    if same is not None:
        if same.status == "ready":
            item_master_store.make_current(db, same)
            db.commit()
        return {**s.ItemMasterUploadOut.model_validate(same).model_dump(), "duplicate": True}
    path = jobs.store_upload(content, "item_master", name)
    row = ItemMasterUpload(filename=name, stored_path=str(path), size_bytes=len(content), uploaded_by=user.id,
                           sha256=digest)
    db.add(row)
    db.commit()
    tasks.add_task(jobs.ingest_item_master, row.id)
    return row


def _item_master_kind(content: bytes, name: str) -> str | None:
    """"components" / "installation" by the Item Nos in the file, or None for any other layout."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        probe = Path(d) / "probe.xlsx"
        probe.write_bytes(content)
        try:
            return bundle.detect_kind(probe)
        except Exception:
            return None


@router.get("/item-master/sources", dependencies=[Depends(require("item_master:view"))])
def item_master_sources():
    """The two Item Master files kept on the server (Components, Installation)."""
    return list(bundle.sources().values())


@router.get("/uploads/item-master", response_model=list[s.ItemMasterUploadOut],
            dependencies=[Depends(require("item_master:view"))])
def list_item_master(db: Session = Depends(get_db)):
    """The current Item Master first, then one being read (if any). Older ones are not offered."""
    cur = item_master_store.current(db)
    reading = db.scalars(select(ItemMasterUpload).where(ItemMasterUpload.status == "processing")
                         .order_by(ItemMasterUpload.id.desc())).all()
    return ([cur] if cur else []) + [r for r in reading if not cur or r.id != cur.id]


@router.get("/item-master/current", response_model=s.ItemMasterUploadOut | None,
            dependencies=[Depends(require("item_master:view"))])
def current_item_master(db: Session = Depends(get_db)):
    return item_master_store.current(db)


@router.get("/item-master/unused", dependencies=[Depends(require("item_master:manage"))])
def unused_item_masters(db: Session = Depends(get_db)):
    """Older Item Master uploads no run uses: what a cleanup would remove."""
    cur = item_master_store.current(db)
    return item_master_store.describe(db, item_master_store.unused(db, cur.id if cur else None))


@router.post("/item-master/cleanup", dependencies=[Depends(require("item_master:manage"))])
def cleanup_item_masters(db: Session = Depends(get_db)):
    """Remove every Item Master upload that is not current and that no run uses."""
    cur = item_master_store.current(db)
    if cur is None:
        raise HTTPException(409, "There is no current Item Master; nothing is removed")
    return item_master_store.remove(db, item_master_store.unused(db, cur.id), get_settings().storage_dir)


@router.get("/item-master/{uid}/search", dependencies=[Depends(require("item_master:view"))])
def search_items(uid: int, q: str = "", cost_sheet_type: str = "", types: str = "", limit: int = Query(50, le=200), offset: int = 0,
                 db: Session = Depends(get_db)):
    stmt = select(ItemMasterComponent).where(ItemMasterComponent.upload_id == uid)
    if cost_sheet_type == "(blank)":
        stmt = stmt.where(ItemMasterComponent.cost_sheet_type == "")
    elif cost_sheet_type:
        stmt = stmt.where(ItemMasterComponent.cost_sheet_type == cost_sheet_type)
    elif types:  # filter here, not in the browser, or paging hides in-scope records
        stmt = stmt.where(ItemMasterComponent.cost_sheet_type.in_([t for t in types.split(",") if t]))
    for word in q.split():
        pattern = f"%{word}%"
        stmt = stmt.where(or_(ItemMasterComponent.item_brief.ilike(pattern), ItemMasterComponent.item_no.ilike(pattern)))
    blocked = list(jobs.excluded_items(uid))  # excluded records are never offered, whatever the search
    if blocked:
        stmt = stmt.where(ItemMasterComponent.item_no.notin_(blocked))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(ItemMasterComponent.item_brief).limit(limit).offset(offset)).all()
    return {"total": total, "items": [
        {"item_no": r.item_no, "item_brief": r.item_brief, "cost_sheet_type": r.cost_sheet_type, "uom": r.uom,
         "cost": r.cost, "family": r.family} for r in rows]}


@router.get("/item-master/{uid}/items/{item_no}", dependencies=[Depends(require("item_master:view"))])
def item_detail(uid: int, item_no: str, db: Session = Depends(get_db)):
    row = db.scalar(select(ItemMasterComponent).where(ItemMasterComponent.upload_id == uid,
                                                      ItemMasterComponent.item_no == item_no))
    if row is None:
        raise HTTPException(404, f"{item_no} is not in the Item Master")
    return {"item_no": row.item_no, "raw": {k: v for k, v in row.raw.items() if v != ""},
            "excluded": jobs.excluded_items(uid).get(item_no, "")}


# ---- jobs ----
@router.post("/jobs", response_model=s.JobOut)
def create_job(body: s.JobCreate, db: Session = Depends(get_db), user: User = Depends(require("mapping:run"))):
    cfg = get_settings()
    bad = [t for t in body.cost_sheet_types if t not in cfg.enabled_types or t not in REGISTRY]
    if bad:
        raise HTTPException(400, f"Cost Sheet Type not enabled: {', '.join(bad)}")
    boq = boq_for(db, user, body.boq_upload_id)
    project = db.get(projects.BOQProject, boq.project_id)
    try:
        projects.ensure_editable(project)
    except projects.ProjectLocked as e:
        raise HTTPException(409, str(e))
    if not project.project_type:
        raise HTTPException(409, "Select the project type (HVAC or MEP) on the Setup tab first.")
    if project.current_upload_id != boq.id:
        raise HTTPException(409, f"This is not the project's current BOQ version. Open version "
                                 f"{db.get(BOQUpload, project.current_upload_id).version} instead.")
    im = (db.get(ItemMasterUpload, body.item_master_upload_id) if body.item_master_upload_id
          else item_master_store.current(db))
    if im is None:
        raise HTTPException(409 if not body.item_master_upload_id else 404,
                            "No Item Master yet. An administrator uploads it once in Settings."
                            if not body.item_master_upload_id else "Upload not found")
    if im.status != "ready":
        raise HTTPException(409, f"Item Master is {im.status}")
    layout = jobs.boq_layout(boq, body.sheet or boq.selected_sheet)
    if layout and layout.get("format") == "generic":
        problems = validate_layout(layout)
        if problems:
            raise HTTPException(422, " ".join(problems))
        if layout.get("needs_mapping"):
            raise HTTPException(409, "Confirm the BOQ columns on the Upload page first. "
                                     "A description column is mandatory for AI matching.")
    config = body.model_dump(exclude={"boq_upload_id", "item_master_upload_id", "sheet", "carry_over"})
    if config.get("auto_approve") is None:
        config["auto_approve"] = cfg.auto_approve_enabled
    if config.get("auto_approve_threshold") is None:
        config["auto_approve_threshold"] = cfg.auto_approve_threshold
    if config.get("add_all_matches") is None:
        config["add_all_matches"] = cfg.add_all_matches
    carried = None
    if body.carry_over and boq.previous_upload_id:
        # A revision continues the latest run of an earlier version with the same scope, so
        # unchanged lines keep their components and review decisions and are not matched again.
        earlier = db.scalars(select(ProcessingHistory).where(
            ProcessingHistory.project_id == project.id, ProcessingHistory.boq_upload_id != boq.id,
            ProcessingHistory.status.in_(("completed", "paused"))).order_by(ProcessingHistory.id.desc())).all()
        carried = next((j.id for j in earlier
                        if sorted(j.config.get("cost_sheet_types", [])) == sorted(config["cost_sheet_types"])), None)
    try:
        job = jobs.create_run(db, project, boq, im.id, config, body.sheet or boq.selected_sheet, user.id, carried)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Mapping is already running for this project. Wait for it to finish, or pause it.")
    jobs.submit(job.id)
    return job


@router.get("/jobs", response_model=list[s.JobOut])
def list_jobs(project_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    stmt = _scoped(select(ProcessingHistory), user, ProcessingHistory.project_id)
    if project_id is not None:
        stmt = stmt.where(ProcessingHistory.project_id == project_id)
    return db.scalars(stmt.order_by(ProcessingHistory.id.desc()).limit(100)).all()


@router.get("/metrics/mapping")
def mapping_metrics(job_id: int | None = None, project_id: int | None = None, limit: int = Query(20, le=100),
                    db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Coverage and accuracy of mapping runs, per run and in total (services/metrics.py). Compare a
    run made before an engine change with one made after it on the same BOQ."""
    if job_id is not None:
        ids = [job_for(db, user, job_id).id]
    else:
        stmt = _scoped(select(ProcessingHistory.id), user, ProcessingHistory.project_id)
        if project_id is not None:
            stmt = stmt.where(ProcessingHistory.project_id == project_id)
        ids = list(db.scalars(stmt.order_by(ProcessingHistory.id.desc()).limit(limit)))
    return metrics.mapping_metrics(db, ids)


@router.get("/jobs/{jid}", response_model=s.JobOut)
def get_job(jid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return job_for(db, user, jid)


@router.get("/jobs/{jid}/descriptions", response_model=list[s.DescriptionOut])
def descriptions(jid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    job = job_for(db, user, jid)
    stmt = (select(BOQDescription).where(BOQDescription.job_id == jid).options(selectinload(BOQDescription.mappings))
            .order_by(BOQDescription.row_number))
    rows = db.scalars(stmt).all()
    blocked = jobs.excluded_items(job.item_master_upload_id)
    unit_of = {c.item_no: c.uom for c in jobs.components_for(job.item_master_upload_id)}
    for d in rows:
        for m in d.mappings:
            m.excluded = blocked.get(m.item_no, "")  # not stored: read from the Item Master every time
            m.component_uom = unit_of.get(m.item_no, "")
            m.uom_mismatch = units_differ(d.uom, m.component_uom)  # follows an edited line unit too
    return rows


@router.get("/jobs/{jid}/gaps")
def gaps(jid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Lines with no (or only partial) suggestion, grouped by why."""
    job_for(db, user, jid)
    rows = db.scalars(select(BOQDescription).where(BOQDescription.job_id == jid).order_by(BOQDescription.row_number)).all()
    return gap_causes.summarize(rows)


@router.get("/jobs/{jid}/audit")
def audit(jid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    job_for(db, user, jid)
    rows = db.scalars(select(MappingApproval).where(MappingApproval.job_id == jid).order_by(MappingApproval.id.desc())
                      .limit(500)).all()
    return [{"id": r.id, "description_id": r.description_id, "action": r.action, "item_no": r.item_no,
             "previous_item_no": r.previous_item_no, "detail": r.detail, "created_at": r.created_at} for r in rows]


# ---- review ----
@router.post("/mappings/{mid}/approve", response_model=s.MappingOut)
def approve(mid: int, db: Session = Depends(get_db), user: User = Depends(require("mapping:approve"))):
    m = mapping_for(db, user, mid)
    _lock(db, m.description.job_id)
    _refuse_excluded(db, m)
    confirmed = m.approval == "auto"
    m.status, m.approval = "approved", "manual"  # an engineer's approval (or confirmation of an auto one)
    _audit(db, m.description, "confirm_auto" if confirmed else "approve", user, m)
    knowledge.sync_feedback(db, m.description)
    _save(db, m.description.job_id, user)
    return m


@router.post("/mappings/{mid}/reopen", response_model=s.MappingOut)
def reopen(mid: int, db: Session = Depends(get_db), user: User = Depends(require("mapping:approve"))):
    """Undo an approval (automatic or by an engineer) or a rejection: back to the review queue."""
    m = mapping_for(db, user, mid)
    _lock(db, m.description.job_id)
    before = f"{m.status}{' (auto)' if m.approval == 'auto' else ''}"
    m.status, m.approval = "review", ""
    m.review_reasons = list(dict.fromkeys([*(m.review_reasons or []), "Reopened by an engineer"]))
    _audit(db, m.description, "reopen", user, m, before=before)
    knowledge.sync_feedback(db, m.description)
    _save(db, m.description.job_id, user)
    return m


@router.post("/mappings/{mid}/incorrect", response_model=s.MappingOut)
def incorrect(mid: int, body: s.MarkIncorrect, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    m = mapping_for(db, user, mid)
    _lock(db, m.description.job_id)
    was = m.approval
    m.status, m.approval = "incorrect", ""
    _audit(db, m.description, "mark_incorrect", user, m, note=body.note, **({"was": "auto_approved"} if was == "auto" else {}))
    knowledge.sync_feedback(db, m.description)
    _save(db, m.description.job_id, user)
    return m


@router.delete("/mappings/{mid}")
def remove(mid: int, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    m = mapping_for(db, user, mid)
    _lock(db, m.description.job_id)
    desc = m.description
    _audit(db, desc, "remove", user, m, item_brief=m.item_brief)
    desc.mappings.remove(m)
    _settle(desc)
    knowledge.sync_feedback(db, desc)
    _save(db, desc.job_id, user)
    return {"ok": True}


def _refuse_excluded(db, m: ComponentMapping) -> None:
    """An excluded component can be removed or replaced, never approved or kept."""
    job = db.get(ProcessingHistory, m.description.job_id)
    why = jobs.excluded_items(job.item_master_upload_id).get(m.item_no)
    if why:
        raise HTTPException(409, f"{m.item_no} is excluded ({why}). Remove it or replace it with an eligible "
                                 "component; it cannot be approved or exported.")


def _master(db_job: ProcessingHistory, item_no: str):
    c = jobs.indexes_for(db_job.item_master_upload_id).by_no.get(item_no)
    if c is None:
        raise HTTPException(400, f"{item_no} is not in the Item Master")
    if c.excluded:
        raise HTTPException(400, f"{item_no} is excluded ({c.excluded}) and cannot be added or used as a replacement")
    if not c.cost_sheet_type:
        raise HTTPException(400, f"{item_no} has a blank Cost Sheet Type in the Item Master; fix the master first")
    if c.cost_sheet_type not in db_job.config["cost_sheet_types"]:
        raise HTTPException(400, f"{item_no} is {c.cost_sheet_type}, outside this run's selected Cost Sheet Types")
    return c


@router.post("/mappings/{mid}/replace", response_model=s.MappingOut)
def replace(mid: int, body: s.ReplaceMapping, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    m = mapping_for(db, user, mid)
    _lock(db, m.description.job_id)
    desc = m.description
    job = db.get(ProcessingHistory, desc.job_id)
    c = _master(job, body.item_no)
    if any(o.item_no == c.item_no and o.id != m.id for o in desc.mappings):
        raise HTTPException(409, f"{c.item_no} is already mapped to this description")
    previous = m.item_no
    fresh = jobs.mapping_from_master(c, m.confidence, body.note or f"Replaced {previous} manually")
    for field in ("item_no", "item_brief", "cost_sheet_type", "class_name", "cost", "reason", "flags", "source",
                  "status", "master_cost_sheet_type", "ai_cost_sheet_type", "classification_source",
                  "classification_note", "evidence"):
        setattr(m, field, getattr(fresh, field))
    m.scope_label = m.scope_label or fresh.scope_label
    _audit(db, desc, "replace", user, m, previous=previous, note=body.note)
    knowledge.sync_feedback(db, desc)
    _save(db, desc.job_id, user)
    return m


@router.post("/descriptions/{did}/mappings", response_model=s.MappingOut)
def add_mapping(did: int, body: s.AddMapping, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    desc = description_for(db, user, did)
    _lock(db, desc.job_id)
    _require_eligible(desc)
    job = db.get(ProcessingHistory, desc.job_id)
    c = _master(job, body.item_no)
    if any(m.item_no == c.item_no for m in desc.mappings) or \
            any(e["item_no"] == c.item_no for e in desc.existing_children):
        raise HTTPException(409, f"{c.item_no} is already mapped to this description")
    m = jobs.mapping_from_master(c, 100, "Added manually by an engineer")
    desc.mappings.append(m)
    _settle(desc)
    db.flush()
    _audit(db, desc, "add", user, m)
    knowledge.sync_feedback(db, desc)
    _save(db, desc.job_id, user)
    return m


@router.post("/descriptions/{did}/approve-all", response_model=s.DescriptionOut)
def approve_all(did: int, db: Session = Depends(get_db), user: User = Depends(require("mapping:approve"))):
    """Approves 'pending' only: 'review' items must each be looked at individually."""
    desc = description_for(db, user, did)
    _lock(db, desc.job_id)
    _require_eligible(desc)
    blocked = jobs.excluded_items(db.get(ProcessingHistory, desc.job_id).item_master_upload_id)
    for m in desc.mappings:
        if m.status == "pending" and m.item_no not in blocked:  # an excluded one is never approved in bulk
            m.status, m.approval = "approved", "manual"
            _audit(db, desc, "approve", user, m, bulk=True)
        elif m.status == "approved" and m.approval == "auto":  # the line was checked as a whole
            m.approval = "manual"
            _audit(db, desc, "confirm_auto", user, m, bulk=True)
    knowledge.sync_feedback(db, desc)
    _save(db, desc.job_id, user)
    return desc


@router.post("/mappings/{mid}/cost-sheet-type", response_model=s.MappingOut)
def reclassify(mid: int, body: s.Reclassify, db: Session = Depends(get_db), user: User = Depends(require("mapping:approve"))):
    """Correct the Cost Sheet Type of one suggestion. The correction is approved, exported, and
    remembered as feedback for future runs; the Item Master's own value is kept alongside."""
    m = mapping_for(db, user, mid)
    _lock(db, m.description.job_id)
    _refuse_excluded(db, m)
    job = db.get(ProcessingHistory, m.description.job_id)
    if body.cost_sheet_type not in REGISTRY or body.cost_sheet_type not in job.config["cost_sheet_types"]:
        raise HTTPException(400, f"'{body.cost_sheet_type}' is not one of this run's Cost Sheet Types. "
                                 "Remove the component if it belongs to another scope.")
    previous = m.cost_sheet_type
    if previous != body.cost_sheet_type:
        m.cost_sheet_type = body.cost_sheet_type
        m.classification_source = "manual"
        m.classification_note = (f"Corrected from {previous} by an engineer" + (f": {body.note}" if body.note else ""))
    m.status, m.approval = "approved", "manual"
    _audit(db, m.description, "reclassify", user, m, before=previous, after=body.cost_sheet_type, note=body.note)
    knowledge.sync_feedback(db, m.description)
    _save(db, m.description.job_id, user)
    return m


@router.post("/descriptions/{did}/regenerate", response_model=s.DescriptionOut)
def regenerate(did: int, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    desc = description_for(db, user, did)
    _lock(db, desc.job_id)
    _require_eligible(desc)
    try:
        jobs.regenerate(db, desc, user.id)
    except ValueError as e:
        raise HTTPException(409, str(e))
    _save(db, desc.job_id, user)
    return desc


@router.post("/descriptions/{did}/flag", response_model=s.DescriptionOut)
def flag(did: int, body: s.FlagRequest, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    desc = description_for(db, user, did)
    _lock(db, desc.job_id)
    _require_eligible(desc)
    desc.flagged, desc.flag_note = body.flagged, body.note
    _audit(db, desc, "flag" if body.flagged else "unflag", user, note=body.note)
    _save(db, desc.job_id, user)
    return desc


@router.patch("/descriptions/{did}/requirements", response_model=s.DescriptionOut)
def edit_requirements(did: int, body: s.RequirementsEdit, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    desc = description_for(db, user, did)
    _lock(db, desc.job_id)
    _require_eligible(desc)
    before = dict(desc.requirements)
    desc.requirements = {**before, **body.model_dump()}
    desc.requirements_edited = True
    _audit(db, desc, "edit_requirements", user, before={k: before.get(k) for k in body.model_dump()},
           after=body.model_dump())
    _save(db, desc.job_id, user)
    return desc


class LineEdit(BaseModel):
    description: str | None = Field(None, min_length=1, max_length=4000)
    uom: str | None = Field(None, max_length=20)
    quantity: float | None = Field(None, ge=0)


@router.patch("/descriptions/{did}", response_model=s.DescriptionOut)
def edit_line(did: int, body: LineEdit, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    """Correct a BOQ line's text, unit or quantity for matching and review. The values as read
    from the workbook are kept alongside, and the workbook itself is never changed (upload a
    revised BOQ for that). Use regenerate or rerun to match the line again with the edit."""
    desc = description_for(db, user, did)
    _lock(db, desc.job_id)
    _require_eligible(desc)
    edits = dict(desc.edits or {})
    original = dict(edits.get("original", {}))
    changed = {}
    for field in ("description", "uom", "quantity"):
        value = getattr(body, field)
        if value is None:
            continue
        value = value.strip() if isinstance(value, str) else value
        if value != getattr(desc, field):
            original.setdefault(field, getattr(desc, field))
            changed[field] = {"before": getattr(desc, field), "after": value}
            setattr(desc, field, value)
    if changed:
        edits.update(original=original, by=user.id, at=projects.now().isoformat())
        desc.edits = edits
        _audit(db, desc, "edit_line", user, changes=changed)
        _save(db, desc.job_id, user)
    return desc


class RerunIn(BaseModel):
    description_ids: list[int] = Field(min_length=1, max_length=2000)


@router.post("/jobs/{jid}/rerun", response_model=s.JobOut)
def rerun(jid: int, body: RerunIn, db: Session = Depends(get_db), user: User = Depends(require("mapping:edit"))):
    """Match selected lines again, in the background. Approved and manually added components on
    those lines are kept; everything else in the run is left as it is."""
    job = job_for(db, user, jid)
    project = _lock(db, job.id)
    if job.status != "completed":
        raise HTTPException(409, f"Mapping is {job.status}; wait for it to finish first")
    if project is not None and project.current_job_id != job.id:
        raise HTTPException(409, "Only the project's current run can be re-run")
    ids = set(db.scalars(select(BOQDescription.id).where(
        BOQDescription.job_id == job.id, BOQDescription.id.in_(body.description_ids),
        BOQDescription.status.notin_(("incomplete", "zero")))))
    if not ids:
        raise HTTPException(404, "None of these lines can be matched again in this run")
    job.status = "running"
    job.summary = {**(job.summary or {}), "rerun": {"total": len(ids), "done": 0, "failed": 0}}
    try:
        _save(db, job.id, user)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Mapping is already running for this project")
    jobs.executor.submit(jobs.rerun_lines, job.id, sorted(ids), user.id)
    return job


# ---- export ----
@router.post("/jobs/{jid}/export", response_model=s.ExportOut)
def export(jid: int, db: Session = Depends(get_db), user: User = Depends(require("export:run"))):
    job = job_for(db, user, jid)
    _lock(db, job.id)
    if job.status != "completed":
        raise HTTPException(409, f"Job is {job.status}")
    record = jobs.run_export(db, job)
    _save(db, job.id, user)
    return record


@router.get("/jobs/{jid}/exports", response_model=list[s.ExportOut])
def job_exports(jid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    job_for(db, user, jid)
    return db.scalars(select(ExportRecord).where(ExportRecord.job_id == jid).order_by(ExportRecord.id.desc())).all()


@router.get("/exports", response_model=list[s.ExportOut])
def all_exports(project_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(current_user)):
    stmt = select(ExportRecord).join(ProcessingHistory, ProcessingHistory.id == ExportRecord.job_id)
    stmt = _scoped(stmt, user, ProcessingHistory.project_id)
    if project_id is not None:
        stmt = stmt.where(ProcessingHistory.project_id == project_id)
    return db.scalars(stmt.order_by(ExportRecord.id.desc()).limit(100)).all()


@router.get("/exports/{eid}/download/{kind}")
def download(eid: int, kind: str, db: Session = Depends(get_db), user: User = Depends(require("export:run"))):
    rec = export_for(db, user, eid)
    path = {"boq": rec.boq_path, "mapping": rec.mapping_report_path, "unmatched": rec.unmatched_report_path}.get(kind)
    if not path:
        raise HTTPException(404, "This export has no such file; verification may have failed")
    # Only ever serve files the application wrote into its own storage folder.
    resolved, storage = Path(path).resolve(), get_settings().storage_dir.resolve()
    if not resolved.is_relative_to(storage) or not resolved.is_file():
        raise HTTPException(404, "Export file not found")
    return FileResponse(resolved, filename=resolved.name, headers={"Cache-Control": "no-store"})



# ---- final BOQ in the Kytes BOQ Import template ----
@router.get("/kytes/template")
def kytes_template():
    return kytes_service.template_status()


@router.post("/kytes/template")
async def upload_kytes_template(file: UploadFile = File(...), user: User = Depends(require("settings:manage"))):
    content, name = await read_excel(file, (".xlsm", ".xlsx"))
    try:
        return kytes_service.save_template(content, name, user.id)
    except kytes.KytesError as e:
        raise HTTPException(422, str(e))


@router.get("/jobs/{jid}/kytes/options")
def kytes_options(jid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The floors / levels the run's BOQ is split by, for the separate-or-combined choice."""
    return kytes_service.floor_options(job_for(db, user, jid))


@router.post("/jobs/{jid}/kytes", response_model=s.KytesExportOut)
def generate_kytes(jid: int, body: s.KytesRequest | None = None, db: Session = Depends(get_db),
                   user: User = Depends(require("export:run"))):
    job = job_for(db, user, jid)
    _lock(db, job.id)
    if job.status != "completed":
        raise HTTPException(409, f"Mapping is {job.status}; the Kytes BOQ is generated from a completed run")
    return kytes_service.generate(db, job, user.id, (body or s.KytesRequest()).floors)


@router.get("/jobs/{jid}/kytes", response_model=list[s.KytesExportOut])
def kytes_exports(jid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    job_for(db, user, jid)
    return db.scalars(select(KytesExport).where(KytesExport.job_id == jid).order_by(KytesExport.id.desc())).all()


def _kytes_file(db, user: User, kid: int) -> Path:
    rec = db.get(KytesExport, kid)
    if rec is None:
        raise HTTPException(404, "Kytes BOQ not found")
    job_for(db, user, rec.job_id)  # 404 unless the user may open the project
    if rec.status != "verified" or not rec.path:
        raise HTTPException(404, "This Kytes BOQ failed validation and has no file")
    resolved, storage = Path(rec.path).resolve(), get_settings().storage_dir.resolve()
    if not resolved.is_relative_to(storage) or not resolved.is_file():
        raise HTTPException(404, "Kytes BOQ file not found")
    return resolved


@router.get("/kytes-exports/{kid}/preview")
def kytes_preview(kid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return kytes_service.preview(_kytes_file(db, user, kid))


@router.get("/kytes-exports/{kid}/download")
def kytes_download(kid: int, db: Session = Depends(get_db), user: User = Depends(require("export:run"))):
    path = _kytes_file(db, user, kid)
    return FileResponse(path, filename=path.name, headers={"Cache-Control": "no-store"})

# ---- workflow progress (sidebar) ----
@router.get("/progress")
def progress(boq: int | None = None, master: int | None = None, job: int | None = None, db: Session = Depends(get_db),
             user: User = Depends(current_user)):
    """Where the user is in the workflow, in one small request instead of five large ones."""
    # Ids of projects this user may not open count as absent (a remembered id from another account).
    boq_row = db.get(BOQUpload, boq) if boq else None
    boq = boq if boq_row is not None and can_open_boq(db, user, boq_row) else None
    run = db.get(ProcessingHistory, job) if job else None
    if run is not None and not can_open_boq(db, user, run.boq):
        run, job = None, None
    approved = bool(job and db.scalar(
        select(func.count(ComponentMapping.id)).join(BOQDescription, BOQDescription.id == ComponentMapping.description_id)
        .where(BOQDescription.job_id == job, ComponentMapping.status == "approved")))
    im = db.get(ItemMasterUpload, master) if master else None
    return {"boqReady": bool(boq), "masterReady": bool(im and im.status == "ready"),
            "runStatus": run.status if run else None, "hasApprovals": approved,
            "exported": bool(job and db.scalar(select(func.count(ExportRecord.id)).where(
                ExportRecord.job_id == job, ExportRecord.status == "verified")))}


# ---- dashboard ----
@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Figures for the projects this user may open (every project for administrators)."""
    threshold = get_settings().default_confidence_threshold
    ids = visible_project_ids(user)
    jobs_q = select(ProcessingHistory.id) if ids is None else \
        select(ProcessingHistory.id).where(ProcessingHistory.project_id.in_(ids))
    m = db.execute(select(
        func.count(ComponentMapping.id),
        func.sum(case((ComponentMapping.status == "approved", 1), else_=0)),
        func.sum(case((ComponentMapping.status.in_(("pending", "review")), 1), else_=0)),
        func.sum(case((ComponentMapping.confidence < threshold, 1), else_=0)),
    ).join(BOQDescription, BOQDescription.id == ComponentMapping.description_id)
        .where(BOQDescription.job_id.in_(jobs_q))).one()
    recent = db.scalars(_scoped(select(ProcessingHistory), user, ProcessingHistory.project_id)
                        .options(selectinload(ProcessingHistory.boq)).order_by(ProcessingHistory.id.desc()).limit(8)).all()
    return {
        "knowledge": knowledge.stats(db) if can(user, "knowledge:view") else None,
        "boq_files": db.scalar(_scoped(select(func.count(BOQUpload.id)), user, BOQUpload.project_id)) or 0,
        "parent_descriptions": db.scalar(select(func.count(BOQDescription.id)).where(
            BOQDescription.job_id.in_(jobs_q), BOQDescription.status.notin_(("skipped", "mapped", "incomplete", "zero", "non_billable")))) or 0,
        "skipped_unit_qty": db.scalar(select(func.count(BOQDescription.id)).where(
            BOQDescription.job_id.in_(jobs_q), BOQDescription.status == "incomplete")) or 0,
        "components_mapped": m[0] or 0, "approved": m[1] or 0, "pending": m[2] or 0, "low_confidence": m[3] or 0,
        "recent": [{"id": j.id, "filename": j.boq.filename, "status": j.status, "mode": j.mode, "total": j.total,
                    "processed": j.processed, "created_at": j.created_at} for j in recent],
    }



# ---- historical BOQs and the knowledge base ----
def _historical(db, hid: int) -> HistoricalBOQ:
    h = db.get(HistoricalBOQ, hid)
    if h is None:
        raise HTTPException(404, "Historical BOQ not found")
    return h


@router.post("/historical", response_model=s.HistoricalOut)
async def upload_historical(file: UploadFile = File(...), db: Session = Depends(get_db),
                            user: User = Depends(require("knowledge:manage"))):
    """Add a completed, verified BOQ to the knowledge base. It is only read, never mapped.
    Processing starts automatically in the background."""
    content, name = await _read_excel(file, (".xlsx", ".xlsm"))
    digest = knowledge.sha256(content)
    twin = db.scalar(select(HistoricalBOQ).where(
        HistoricalBOQ.sha256 == digest, HistoricalBOQ.status.in_(knowledge.STORED + knowledge.BUSY + ("no_mappings",))))
    if twin is not None:
        raise HTTPException(409, f"This file is already in the knowledge base as '{twin.filename}' (#{twin.id}).")
    path = knowledge.store_copy(content, name)
    row = HistoricalBOQ(filename=name, stored_path=str(path), size_bytes=len(content), sha256=digest,
                        uploaded_by=user.id, origin="upload")
    db.add(row)
    db.commit()
    knowledge.submit(row.id)
    return row


@router.get("/historical", response_model=list[s.HistoricalOut], dependencies=[Depends(require("knowledge:view"))])
def list_historical(q: str = "", status: str = "", scan_id: int | None = None, limit: int = Query(1000, le=5000),
                    db: Session = Depends(get_db)):
    stmt = select(HistoricalBOQ).order_by(HistoricalBOQ.id.desc())
    if q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(HistoricalBOQ.filename.ilike(pattern), HistoricalBOQ.relative_path.ilike(pattern)))
    if status == "pending":
        stmt = stmt.where(HistoricalBOQ.status.in_(knowledge.BUSY))
    elif status == "stored":
        stmt = stmt.where(HistoricalBOQ.status.in_(knowledge.STORED))
    elif status:
        stmt = stmt.where(HistoricalBOQ.status == status)
    if scan_id is not None:
        stmt = stmt.where(HistoricalBOQ.scan_id == scan_id)
    return db.scalars(stmt.limit(limit)).all()


# ---- folder ingestion (declared before /historical/{hid} so "scans" is not read as an id) ----
@router.post("/historical/scans", response_model=s.ScanOut, dependencies=[Depends(require("knowledge:manage"))])
def start_scan(body: s.ScanIn, db: Session = Depends(get_db)):
    """Scan a folder (and every subfolder) on the server for historical BOQs. New files are
    ingested, unchanged files are skipped, changed files are reprocessed (or flagged when
    reprocess_changed is false). The folder is only read."""
    running = db.scalar(select(HistoricalScan).where(HistoricalScan.status.in_(("scanning", "processing"))))
    if running is not None:
        raise HTTPException(409, f"A folder scan is already running (#{running.id}); wait for it to finish")
    try:
        return knowledge.start_scan(db, body.root_path, body.reprocess_changed)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/historical/scans", response_model=list[s.ScanOut], dependencies=[Depends(require("knowledge:view"))])
def list_scans(db: Session = Depends(get_db)):
    return db.scalars(select(HistoricalScan).order_by(HistoricalScan.id.desc()).limit(50)).all()


@router.get("/historical/scans/{sid}", dependencies=[Depends(require("knowledge:view"))])
def get_scan(sid: int, status: str = "", db: Session = Depends(get_db)):
    """A scan with its complete file inventory (filename, folder, format, status, reason)."""
    scan = db.get(HistoricalScan, sid)
    if scan is None:
        raise HTTPException(404, "Scan not found")
    inv = scan.inventory or []
    ids = [e["historical_id"] for e in inv if e.get("historical_id")]
    live = {h.id: (h.status, h.error) for h in db.scalars(select(HistoricalBOQ).where(HistoricalBOQ.id.in_(ids or [-1])))}
    out = []
    for e in inv:
        e = dict(e)
        if e.get("historical_id") in live:
            e["status"], e["reason"] = live[e["historical_id"]][0], live[e["historical_id"]][1] or e.get("reason", "")
        if not status or e["status"] == status:
            out.append(e)
    return {**s.ScanOut.model_validate(scan).model_dump(mode="json"), "inventory": out}


@router.post("/historical/retry-failed", dependencies=[Depends(require("knowledge:manage"))])
def retry_failed(db: Session = Depends(get_db)):
    """Queue every failed file again (re-reading folder files from their original location)."""
    return {"queued": len(knowledge.retry_failed(db))}


@router.post("/historical/reprocess-all", dependencies=[Depends(require("knowledge:manage"))])
def reprocess_all(db: Session = Depends(get_db)):
    """Re-extract every historical BOQ, for example after the extraction logic improved."""
    rows = db.scalars(select(HistoricalBOQ).where(HistoricalBOQ.status.notin_(knowledge.BUSY + ("duplicate",)),
                                                  HistoricalBOQ.stored_path != "")).all()
    for h in rows:
        h.status, h.error = "queued", None
    db.commit()
    for h in rows:
        knowledge.submit(h.id)
    return {"queued": len(rows)}


@router.get("/historical/{hid}", response_model=s.HistoricalOut, dependencies=[Depends(require("knowledge:view"))])
def get_historical(hid: int, db: Session = Depends(get_db)):
    return _historical(db, hid)


@router.get("/historical/{hid}/mappings", dependencies=[Depends(require("knowledge:view"))])
def historical_mappings(hid: int, q: str = "", scope: str = "enabled", limit: int = Query(50, le=500), offset: int = 0,
                        db: Session = Depends(get_db)):
    """The parent descriptions and components extracted from one historical BOQ.
    scope=enabled (default; "highside" is accepted as before) lists mappings of the enabled Cost
    Sheet Types only; scope=all includes the
    out-of-scope ones kept for classification checks."""
    _historical(db, hid)
    stmt = select(KnowledgeParent).where(KnowledgeParent.historical_id == hid)
    if scope != "all":
        stmt = stmt.where(KnowledgeParent.in_scope.is_(True))
    if q.strip():
        stmt = stmt.where(KnowledgeParent.description.ilike(f"%{q.strip()}%"))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.options(selectinload(KnowledgeParent.components)).order_by(KnowledgeParent.id)
                      .limit(limit).offset(offset)).all()
    return {"total": total, "items": [s.KnowledgeParentOut.model_validate(r).model_dump(mode="json") for r in rows]}


@router.post("/historical/{hid}/reprocess", response_model=s.HistoricalOut, dependencies=[Depends(require("knowledge:manage"))])
def reprocess_historical(hid: int, db: Session = Depends(get_db)):
    """Extract one file again (also the way to apply a change a folder scan detected). Its
    previous mappings are replaced, never duplicated."""
    h = _historical(db, hid)
    if h.status in knowledge.BUSY:
        raise HTTPException(409, "This file is already being processed")
    if h.status == "duplicate" and h.duplicate_of:
        raise HTTPException(409, f"This file is a copy of #{h.duplicate_of}; reprocess that one instead")
    if not h.stored_path:
        raise HTTPException(409, "This file could not be read when it was found; use Retry failed instead")
    h.status, h.error = "queued", None
    db.commit()
    knowledge.submit(h.id)
    return h


@router.put("/historical/{hid}/file", response_model=s.HistoricalOut, dependencies=[Depends(require("knowledge:manage"))])
async def replace_historical(hid: int, file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Replace a historical BOQ with a corrected version; its old knowledge is removed first."""
    h = _historical(db, hid)
    if h.status in knowledge.BUSY:
        raise HTTPException(409, "This file is being processed; try again when it finishes")
    content, name = await _read_excel(file, (".xlsx", ".xlsm"))
    old = Path(h.stored_path) if h.stored_path else None
    path = knowledge.store_copy(content, name)
    h.filename, h.stored_path, h.size_bytes, h.sha256 = name, str(path), len(content), knowledge.sha256(content)
    h.status, h.error, h.fingerprint, h.duplicate_of = "queued", None, "", None
    db.commit()
    if old is not None and knowledge._owned(old) and not knowledge._shared(db, old, h.id):
        jobs.delete_upload_folder(old)
    knowledge.submit(h.id)
    return h


@router.delete("/historical/{hid}", dependencies=[Depends(require("knowledge:manage"))])
def delete_historical(hid: int, db: Session = Depends(get_db)):
    """Remove a file and the knowledge learned from it. An original in a scanned folder is
    never touched; only the application's own copy is deleted."""
    h = _historical(db, hid)
    if h.status in knowledge.BUSY:
        raise HTTPException(409, "This file is being processed; try again when it finishes")
    path = Path(h.stored_path) if h.stored_path else None
    shared = path is not None and knowledge._shared(db, path, h.id)
    knowledge.delete_historical(db, h)
    if path is not None and knowledge._owned(path) and not shared:
        jobs.delete_upload_folder(path)
    return {"ok": True}


# ---- knowledge base ----
@router.get("/knowledge/stats", dependencies=[Depends(require("knowledge:view"))])
def knowledge_stats(db: Session = Depends(get_db)):
    return knowledge.stats(db)


@router.post("/knowledge/index/rebuild", dependencies=[Depends(require("knowledge:manage"))])
def rebuild_index():
    """Build the vector index now (it is otherwise rebuilt on the next mapping run)."""
    return knowledge.warm_index()


@router.get("/knowledge/mappings", dependencies=[Depends(require("knowledge:view"))])
def knowledge_mappings(q: str = "", item_no: str = "", cost_sheet_type: str = "", folder: str = "",
                       limit: int = Query(25, le=200), offset: int = 0, db: Session = Depends(get_db)):
    """Search every stored historical mapping by description words, Item Number, Cost Sheet
    Type or project folder. Each result names its source file, worksheet and rows."""
    stmt = (select(KnowledgeParent).join(HistoricalBOQ, HistoricalBOQ.id == KnowledgeParent.historical_id)
            .where(KnowledgeParent.source == "historical", KnowledgeParent.in_scope.is_(True),
                   HistoricalBOQ.status.in_(knowledge.STORED)))
    for word in q.split():
        stmt = stmt.where(KnowledgeParent.description.ilike(f"%{word}%"))
    if item_no.strip() or cost_sheet_type:
        sub = select(KnowledgeComponent.parent_id).where(KnowledgeComponent.in_scope.is_(True))
        if item_no.strip():
            sub = sub.where(KnowledgeComponent.item_no.ilike(f"%{item_no.strip()}%"))
        if cost_sheet_type:
            sub = sub.where(KnowledgeComponent.resolved_cost_sheet_type == cost_sheet_type)
        stmt = stmt.where(KnowledgeParent.id.in_(sub))
    if folder.strip():
        stmt = stmt.where(HistoricalBOQ.relative_path.ilike(f"%{folder.strip()}%"))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.options(selectinload(KnowledgeParent.components)).order_by(KnowledgeParent.id.desc())
                      .limit(limit).offset(offset)).all()
    files = {h.id: h for h in db.scalars(select(HistoricalBOQ).where(
        HistoricalBOQ.id.in_({r.historical_id for r in rows} or {-1})))}
    items = []
    for r in rows:
        h = files.get(r.historical_id)
        items.append({**s.KnowledgeParentOut.model_validate(r).model_dump(mode="json"),
                      "source": {"historical_id": r.historical_id, "filename": h.filename if h else r.filename,
                                 "relative_path": h.relative_path if h else "", "source_path": h.source_path if h else "",
                                 "folder": h.folder if h else "", "status": h.status if h else ""}})
    return {"total": total, "items": items}


@router.get("/knowledge/parents/{pid}", dependencies=[Depends(require("knowledge:view"))])
def knowledge_parent(pid: int, db: Session = Depends(get_db)):
    """One stored mapping with full source traceability."""
    p = db.get(KnowledgeParent, pid)
    if p is None:
        raise HTTPException(404, "Mapping not found")
    h = db.get(HistoricalBOQ, p.historical_id) if p.historical_id else None
    return {**s.KnowledgeParentOut.model_validate(p).model_dump(mode="json"), "attrs": p.attrs,
            "source": None if h is None else {
                "historical_id": h.id, "filename": h.filename, "source_path": h.source_path,
                "relative_path": h.relative_path, "folder": h.folder, "status": h.status, "sha256": h.sha256,
                "extracted_at": (h.summary or {}).get("extracted_at"), "processed_at": h.processed_at}}


@router.get("/knowledge/search", dependencies=[Depends(require("knowledge:view"))])
def knowledge_search(q: str = Query(..., min_length=2), limit: int = Query(10, le=50)):
    """What the knowledge base would offer for a description: similar verified examples whose
    technical attributes are compatible with it."""
    from app.services.ai_matching.requirements import build_requirement
    from app.services.boq_parser.parser import BoqRow, SalesLine

    kb = knowledge.snapshot()
    if kb.empty:
        return {"items": []}
    req = build_requirement(SalesLine(BoqRow(0, "", "", "", "", q, "Y", "", 0, "", 0, "", "")))
    known = {c.item_no for p in kb.parents for c in p.components}
    ev = kb.evidence(q, [], req.attrs, known, get_settings().enabled_types)
    return {"items": ev.payload(limit)}
