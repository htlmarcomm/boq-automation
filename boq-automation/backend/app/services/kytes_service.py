"""Generate the final BOQ in the Kytes BOQ Import template from a run's reviewed data.

The template is uploaded once on the Export page (or set with KYTES_TEMPLATE_PATH) and stored in
the application's storage folder; the uploaded file itself is never written to.
"""
import json
import logging
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.core.config import get_settings
from app.models.tables import BOQDescription, KytesExport, ProcessingHistory
from app.services import projects
from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from app.services.validation import validator

log = logging.getLogger(__name__)


def _template_dir() -> Path:
    return get_settings().storage_dir / "templates" / "kytes"


def current_template() -> dict | None:
    """{filename, path, sha256, size_bytes, uploaded_at, source} of the template in use, or None."""
    pointer = _template_dir() / "current.json"
    if pointer.is_file():
        try:
            info = json.loads(pointer.read_text(encoding="utf-8"))
            if Path(info["path"]).is_file():
                return {**info, "source": "upload"}
        except (ValueError, KeyError):
            log.warning("Unreadable Kytes template pointer %s", pointer)
    configured = get_settings().kytes_template_path.strip()
    if configured and Path(configured).is_file():
        p = Path(configured)
        return {"filename": p.name, "path": str(p), "size_bytes": p.stat().st_size, "uploaded_at": None,
                "source": "setting"}
    return None


def template_status() -> dict:
    """What the Export page shows: the template, whether it is usable and why not."""
    info = current_template()
    if info is None:
        return {"available": False, "error": "No Kytes Sales BOM template has been uploaded yet."}
    try:
        tpl = kytes.load_template(info["path"])
    except kytes.KytesError as e:
        return {"available": False, "filename": info["filename"], "error": str(e)}
    return {"available": True, "filename": info["filename"], "uploaded_at": info.get("uploaded_at"),
            "source": info["source"], "has_macros": tpl.has_macros, "warnings": tpl.warnings,
            "header_row": tpl.header_row,
            "columns": [tpl.headers[c].strip() for c in sorted(tpl.headers, key=lambda c: (len(c), c))]}


def save_template(content: bytes, filename: str, user_id: int | None) -> dict:
    """Store an uploaded template after checking it is one. A rejected file is not kept."""
    folder = _template_dir() / uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / Path(filename).name
    path.write_bytes(content)
    try:
        tpl = kytes.load_template(path)
    except kytes.KytesError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    info = {"filename": path.name, "path": str(path), "sha256": tpl.sha256, "size_bytes": len(content),
            "uploaded_at": datetime.now(timezone.utc).isoformat(), "uploaded_by": user_id}
    (_template_dir() / "current.json").write_text(json.dumps(info), encoding="utf-8")
    return template_status()


def _line_data(db, job: ProcessingHistory, by_no: dict, enabled: list[str]) -> tuple[dict, list[str], int]:
    """The reviewed state of every BOQ item of the run: (lines by sheet row, blocking errors, pending)."""
    descs = db.scalars(select(BOQDescription).where(BOQDescription.job_id == job.id)
                       .order_by(BOQDescription.row_number)).all()
    lines, errors, pending = {}, [], 0
    for d in descs:
        approved, waiting = [], 0
        for m in d.mappings:
            if m.status == "approved":
                problems = validator.validate_for_export(m.item_no, m.cost_sheet_type, by_no, enabled)
                if problems:
                    errors.extend(f"Row {d.row_number}: {p}" for p in problems)
                    continue
                master = by_no[m.item_no]  # number, brief, class and cost from the master, as on export
                approved.append({"item_no": master.item_no, "item_brief": master.item_brief,
                                 "cost_sheet_type": m.cost_sheet_type, "class_name": master.class_name,
                                 "cost": master.cost})
            elif m.status != "incorrect":
                waiting += 1
        pending += waiting
        edited = set(((d.edits or {}).get("original") or {}).keys())
        lines[d.row_number] = kytes.LineData(d.row_number, d.status, d.description, d.uom, d.quantity,
                                             edited, approved, waiting)
    return lines, errors, pending


def floor_options(job: ProcessingHistory) -> dict:
    """The floors / levels / blocks the run's BOQ gives quantities for (each with at least one item), so
    the Export page can ask whether the client wants them separately or all together. Fewer than two:
    there is nothing to choose."""
    from app.services.jobs import boq_layout, sheet_path
    try:
        parsed = parse_boq(sheet_path(job.boq, job.sheet), job.sheet, boq_layout(job.boq, job.sheet))
    except Exception:  # the choice is optional; generating reports any real problem with the workbook
        log.exception("Floors of run %s could not be read", job.id)
        return {"floors": [], "items_with_floors": 0}
    plan = parsed.locations if (parsed.layout or {}).get("format") == "generic" else None
    if plan is None:
        return {"floors": [], "items_with_floors": 0}
    names = [n for k, n in enumerate(plan.names) if any(f[k] > 0 for f in plan.quantities.values())]
    return {"floors": names, "items_with_floors": len(plan.quantities)}


def generate(db, job: ProcessingHistory, user_id: int | None, floors: str = "separate") -> KytesExport:
    """Write, read back and validate the Kytes workbook. Always returns a record; only a
    verified one has a file. floors: "separate" (one group per floor / level) or "combined" (each item
    once with its total quantity), see kytes.build_rows."""
    from app.services.jobs import boq_layout, components_for, sheet_path  # jobs imports heavy matching code

    settings = get_settings()
    record = KytesExport(job_id=job.id, status="failed", created_by=user_id, summary={}, validation={})
    db.add(record)
    db.flush()
    errors: list[str] = []
    try:
        info = current_template()
        if info is None:
            raise kytes.KytesError("No Kytes Sales BOM template has been uploaded. Upload it on this page first.")
        record.template_name = info["filename"]
        tpl = kytes.load_template(info["path"])
        record.template_sha256 = tpl.sha256
        by_no = {c.item_no: c for c in components_for(job.item_master_upload_id)}
        enabled = job.config["cost_sheet_types"]
        lines, errors, pending = _line_data(db, job, by_no, enabled)
        source = sheet_path(job.boq, job.sheet)
        parsed = parse_boq(source, job.sheet, boq_layout(job.boq, job.sheet))
        project = projects.project_of_job(db, job)
        title = (project.name if project else "") or (project.client_name if project else "") or Path(job.boq.stored_path).stem
        rows, built = kytes.build_rows(parsed, source, lines, title, by_no, tpl, floors)
        errors += built["errors"]
        warn = list(tpl.warnings) + built["warnings"]
        if pending:
            warn.insert(0, f"{pending} component(s) are not approved and are left out; only approved "
                           "components are written")
        for u in built["unknown_uoms"]:
            warn.append(f"UOM '{u['uom']}' ({u['rows']} row(s)) is not in the Kytes UOM list; written as it is")
        built["warnings"] = warn
        counts = {"pending_components": pending, "edited_lines": sum(1 for l in lines.values() if l.edited),
                  "floors": floors, "floor_names": built.get("floor_names", [])}
        if errors:
            record.validation = {"ok": False, "errors": errors[:200], "warnings": warn, "checks": {},
                                 "stage": "source"}
            record.summary = counts
            db.commit()
            return record
        folder = settings.storage_dir / "kytes_exports" / str(record.id)
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / f"{_safe_stem(title)}_Kytes_BOQ{tpl.path.suffix}"
        try:
            written = kytes.write_workbook(tpl, rows, out)
            result = kytes.verify(tpl, out, rows, parsed, lines, written)
            record.validation = {**result, "warnings": warn + result["warnings"], "stage": "output"}
            record.summary = {**kytes.summarise(tpl, rows, out, built, result), **counts}
            if result["ok"]:
                record.status = "verified"
                record.path = str(out)
            else:
                out.unlink(missing_ok=True)
        except Exception:
            out.unlink(missing_ok=True)
            raise
    except kytes.KytesError as e:
        record.validation = {"ok": False, "errors": [str(e)], "warnings": [], "checks": {}, "stage": "template"}
    except Exception as e:  # never leave a half-written workbook available
        log.exception("Kytes BOQ generation failed")
        record.validation = {"ok": False, "errors": [f"Workbook generation failed: {e}"], "warnings": [],
                             "checks": {}, "stage": "output"}
    db.commit()
    return record


def _safe_stem(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in " -_" else "_" for c in name).strip()
    return (keep or "BOQ")[:80]


def preview(path: str | Path, limit: int = 5000) -> dict:
    """The Sales BOM rows of the generated workbook exactly as stored."""
    tpl = kytes.load_template(path)
    head, data = kytes.read_back(path, tpl.header_row)
    letters = sorted(tpl.headers, key=lambda c: (len(c), c))
    rows = []
    for r in data[:limit]:
        rows.append({"cells": [_plain(kytes._at(r, c)) for c in letters],
                     "item_no": _plain(kytes._at(r, tpl.cols["item_no"])),
                     "class_name": _plain(kytes._at(r, tpl.cols["class_name"]))})
    return {"sheet": kytes.SALES_BOM, "columns": [tpl.headers[c].strip() for c in letters], "rows": rows,
            "total": len(data), "truncated": len(data) > limit}


def _plain(v):
    if v is None or isinstance(v, (int, float, str)):
        return v
    return str(v)
