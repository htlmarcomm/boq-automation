"""Background processing, review operations and export orchestration."""
import logging
import shutil
import threading
import uuid
from collections import defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, or_, select

from app.core.config import get_settings
from app.database.session import SessionLocal
from app.models.tables import (
    BOQDescription, ComponentMapping, ExportRecord, ItemMasterComponent, ItemMasterUpload, MappingApproval,
    ProcessingHistory, now,
)
from app.services import projects
from app.services.item_master import exclusions
from app.services.item_master import store as item_master_store
from app.services.ai_matching.engine import LineResult, MatchConfig, MatchingEngine, Selection
from app.services.ai_matching import logic_doc
from app.services.ai_matching import rules as mapping_rules
from app.services.ai_matching.providers import AI_MODES
from app.services import gaps as gap_causes
from app.services.ai_matching.requirements import build_requirement, precedent_key
from app.services.ai_matching.retrieval import MasterIndexes
from app.services.boq_parser import eligibility
from app.services.boq_parser.layout import repair_serial
from app.services.boq_parser.parser import SalesLine, parse_boq
from app.services.excel_export import reports
from app.services.excel_export.exporter import ChildPlan, export_boq
from app.services.excel_export.verifier import verify_export
from app.services.item_master.processor import Component, build_component, data_quality, read_item_master
from app.services.knowledge import service as knowledge
from app.services.validation import validator

log = logging.getLogger(__name__)
# Runs of different projects go side by side up to MAX_CONCURRENT_JOBS; the rest wait queued.
executor = ThreadPoolExecutor(max_workers=max(1, get_settings().max_concurrent_jobs), thread_name_prefix="boq-job")
_index_lock = threading.Lock()


@lru_cache(maxsize=3)
def _load_components(upload_id: int, rule: tuple) -> tuple[Component, ...]:
    """Every record of one Item Master, each stamped with its exclusion (see exclusions.py). The
    rule is part of the cache key, so a changed configuration is never served from an old build."""
    with SessionLocal() as db:
        rows = db.scalars(select(ItemMasterComponent).where(ItemMasterComponent.upload_id == upload_id)).all()
        return tuple(exclusions.mark([build_component(r.raw) for r in rows]))


def _rule_signature() -> tuple:
    """Exclusions and business rules both shape how records are built and filed."""
    return exclusions.signature(), mapping_rules.signature()


def components_for(upload_id: int) -> tuple[Component, ...]:
    return _load_components(upload_id, _rule_signature())


def excluded_items(upload_id: int) -> dict[str, str]:
    """Item No. -> reason, for the records of this Item Master that may never be used."""
    return {c.item_no: c.excluded for c in components_for(upload_id) if c.excluded}


@lru_cache(maxsize=3)
def _load_indexes(upload_id: int, overrides: frozenset, rule: tuple) -> MasterIndexes:
    return MasterIndexes(list(_load_components(upload_id, rule)), dict(overrides))


def indexes_for(upload_id: int, kb=None) -> MasterIndexes:
    """Search indexes for one Item Master, with records filed under the Cost Sheet Type that
    verified knowledge gives them. Rebuilt only when such a classification changes."""
    kb = kb if kb is not None else knowledge.snapshot()
    with _index_lock:
        components = components_for(upload_id)
        overrides = kb.classifier.overrides({c.item_no: c.cost_sheet_type for c in components}) if not kb.empty else {}
        return _load_indexes(upload_id, frozenset(overrides.items()), _rule_signature())


def warm_indexes(indexes: MasterIndexes, cost_sheet_types: list[str]) -> None:
    """Build the search index for each type up front (the slow part of a first run)."""
    for t in cost_sheet_types:
        indexes.index(t)


def ingest_item_master(upload_id: int) -> None:
    """Parse a stored Item Master into the database, off the request thread."""
    with SessionLocal() as db:
        upload = db.get(ItemMasterUpload, upload_id)
        try:
            components = read_item_master(upload.stored_path)
            seen: set[str] = set()
            batch = []
            for c in components:
                if c.item_no in seen:
                    continue
                seen.add(c.item_no)
                batch.append({"upload_id": upload_id, "item_no": c.item_no, "item_brief": c.item_brief,
                              "cost_sheet_type": c.cost_sheet_type, "uom": c.uom, "cost": c.cost,
                              "family": c.family, "raw": c.raw})
            db.bulk_insert_mappings(ItemMasterComponent, batch)
            upload.record_count = len(batch)
            upload.quality = data_quality(components)
            upload.status = "ready"
            item_master_store.make_current(db, upload)  # the newest Item Master is the one every BOQ uses
        except Exception as e:  # surfaced to the user on the upload record
            log.exception("Item Master ingest failed")
            db.rollback()
            upload = db.get(ItemMasterUpload, upload_id)
            upload.status, upload.error = "failed", str(e)
        db.commit()
        ready = upload.status == "ready"
    if ready:
        with SessionLocal() as db:  # older copies no run uses are not kept
            stale = item_master_store.unused(db, upload_id)
            if stale:
                gone = item_master_store.remove(db, stale, get_settings().storage_dir)
                log.info("Removed %d unused Item Master upload(s), %d records", len(gone["uploads"]), gone["records"])
        with SessionLocal() as db:  # historical BOQs that were waiting for an Item Master
            for hid in knowledge.stale_after_new_master(db):
                knowledge.submit(hid)
        # Build the search indexes now, while the user is still setting up the run, so the
        # first job does not wait for them. A failure here only means the job builds them.
        try:
            warm_indexes(indexes_for(upload_id), get_settings().enabled_types)
        except Exception:
            log.exception("Pre-building search indexes for Item Master %s failed", upload_id)


def initial_status(confidence: int, flags: list[str], selection_type: str, threshold: int, require_manual: bool,
                   assessment=None) -> str:
    """'approved' only when the evidence-based assessment auto-approves it (confidence.py); every
    other component goes to the review queue. 'review' marks what must not be bulk-approved."""
    if assessment is not None:
        if assessment.auto_approve:
            return "approved"
        if require_manual and confidence < threshold:
            return "review"
        # Only reasons that need a decision block bulk approval; a score below the auto-approval
        # threshold alone leaves it 'pending' (a quick check, approvable in bulk).
        hard = [r for r in assessment.review_reasons if not r.startswith(("Confidence ", "Auto-approval is off"))]
        return "review" if hard else "pending"
    blocking = [f for f in flags if not f.startswith(("Item Master cost", "Item does not state"))]
    if blocking or selection_type == "Inferred":
        return "review"
    if require_manual and confidence < threshold:
        return "review"
    return "pending"


def mapping_from_selection(s: Selection, threshold: int, require_manual: bool) -> ComponentMapping:
    c, cls = s.component, s.classification
    return ComponentMapping(
        item_no=c.item_no, item_brief=c.item_brief, cost_sheet_type=c.cost_sheet_type, class_name=c.class_name,
        cost=c.cost, confidence=s.confidence, selection_type=s.selection_type, reason=s.reason,
        scope_label=s.scope_label, flags=s.flags, source=s.source,
        status=initial_status(s.confidence, s.flags, s.selection_type, threshold, require_manual, s.assessment),
        master_cost_sheet_type=c.original_cost_sheet_type, ai_cost_sheet_type=c.cost_sheet_type,
        classification_source=cls.source if cls else "item_master", classification_note=cls.note if cls else "",
        evidence=s.evidence, approval="auto" if s.assessment is not None and s.assessment.auto_approve else "",
        confidence_factors=s.assessment.factors if s.assessment is not None else [],
        review_reasons=s.assessment.review_reasons if s.assessment is not None else [])


def audit_auto(db, desc: BOQDescription) -> None:
    """Record each auto-approval with the evidence behind it, as an engineer's approval would be."""
    db.flush()
    for m in desc.mappings:
        if m.approval == "auto" and m.status == "approved":
            db.add(MappingApproval(job_id=desc.job_id, description_id=desc.id, mapping_id=m.id, action="auto_approve",
                                   item_no=m.item_no, user_id=None,
                                   detail={"confidence": m.confidence, "factors": m.confidence_factors,
                                           "cost_sheet_type": m.cost_sheet_type,
                                           "master_cost_sheet_type": m.master_cost_sheet_type}))


def _store_result(db, job: ProcessingHistory, line: SalesLine, result: LineResult, threshold: int,
                  require_manual: bool) -> BOQDescription:
    desc = BOQDescription(
        job_id=job.id, row_number=line.row.row, unique_no=line.row.unique_no, description=line.row.text,
        context=line.context, cost_sheet_type=line.row.cost_sheet_type, uom=line.row.uom,
        quantity=line.row.billable_qty, status=result.status, skip_reason=result.skip_reason,
        requirements={**result.requirement.as_dict(), "historical_examples": result.history},
        candidates=result.candidates, unmatched=result.unmatched,
        notes=result.notes, engine=result.engine, flagged=bool(result.scope_note), flag_note=result.scope_note,
        existing_children=[{"item_no": c.item_no, "item_brief": c.item_brief, "cost_sheet_type": c.cost_sheet_type,
                            "class_name": c.class_name, "unique_no": c.unique_no} for c in line.children],
    )
    for s in result.selections:
        desc.mappings.append(mapping_from_selection(s, threshold, require_manual))
    db.add(desc)
    audit_auto(db, desc)
    return desc


def load_precedents(db) -> dict[str, dict[str, int]]:
    """Engineers' decisions on identical BOQ lines: +1 approved, -1 marked wrong or replaced.

    Keyed by the exact line text and its section, never fuzzily, because the right component
    can depend on size, model or project. A precedent adds weight; it never bypasses the
    technical checks, so an approved item that conflicts with the line is still rejected.
    Similar (not identical) lines learn through the knowledge base instead.
    """
    votes: dict[str, dict[str, int]] = {}

    def vote(desc: str, ctx: list, item_no: str | None, value: int) -> None:
        if item_no:
            bucket = votes.setdefault(precedent_key(desc, ctx or []), {})
            bucket[item_no] = bucket.get(item_no, 0) + value

    rows = db.execute(select(BOQDescription.description, BOQDescription.context, ComponentMapping.item_no,
                             ComponentMapping.status)
                      .join(ComponentMapping, ComponentMapping.description_id == BOQDescription.id)
                      .where(ComponentMapping.status.in_(("approved", "incorrect")))
                      .where(or_(ComponentMapping.approval.is_(None), ComponentMapping.approval != "auto")))  # the engine's own approvals teach nothing
    for desc, ctx, item_no, status in rows:
        vote(desc, ctx, item_no, 1 if status == "approved" else -1)
    replaced = db.execute(select(BOQDescription.description, BOQDescription.context, MappingApproval.previous_item_no)
                          .join(MappingApproval, MappingApproval.description_id == BOQDescription.id)
                          .where(MappingApproval.action == "replace"))
    for desc, ctx, item_no in replaced:
        vote(desc, ctx, item_no, -1)
    return {k: {n: (1 if v > 0 else -1) for n, v in b.items() if v} for k, b in votes.items()}


def boq_layout(boq, sheet: str) -> dict | None:
    """The confirmed or detected layout of one worksheet of an upload (None: detect from the file)."""
    entry = next((x for x in boq.sheets or [] if x.get("name") == sheet), None)
    return repair_serial(entry.get("layout")) if entry else None


def sheet_path(boq, sheet: str) -> Path:
    """The file holding a worksheet of an upload: the upload itself, or for several worksheets
    combined into one (boq_parser/combine.py) the combined workbook written beside it."""
    entry = next((x for x in boq.sheets or [] if x.get("name") == sheet), None)
    if entry and entry.get("file"):
        return Path(boq.stored_path).parent / entry["file"]
    return Path(boq.stored_path)


def _engine(db, job: ProcessingHistory, ai_client=None, failure_limit: int = 0) -> MatchingEngine:
    cfg = job.config
    # Translate the engineers' mapping logic document into search rules if it changed (one AI call,
    # then cached). Before the indexes are built: the rules decide how records are filed.
    warning = logic_doc.ensure_compiled(job.mode)
    if warning:
        log.warning("job %s: %s", job.id, warning)
    kb = knowledge.snapshot()
    return MatchingEngine(indexes_for(job.item_master_upload_id, kb), MatchConfig(
        selected_types=cfg["cost_sheet_types"], max_candidates=cfg["max_candidates"],
        suggest_inferred=cfg["suggest_inferred"], mode=job.mode, precedents=load_precedents(db),
        knowledge=None if kb.empty else kb, auto_approve=bool(cfg.get("auto_approve", False)),
        auto_approve_threshold=int(cfg.get("auto_approve_threshold") or get_settings().auto_approve_threshold),
        add_all_matches=bool(cfg.get("add_all_matches", False))),
        ai_client=ai_client, ai_failure_limit=failure_limit)


# Fields of a mapping copied forward to the next version of a project.
_MAPPING_FIELDS = ("item_no", "item_brief", "cost_sheet_type", "class_name", "cost", "confidence", "selection_type",
                   "reason", "scope_label", "flags", "source", "status", "master_cost_sheet_type", "ai_cost_sheet_type",
                   "classification_source", "classification_note", "evidence", "approval", "confidence_factors",
                   "review_reasons")


def _carry_line(db, job: ProcessingHistory, line: SalesLine, old: BOQDescription, version: int | None) -> BOQDescription:
    """Continue an unchanged line from the previous version: its components, every review
    decision on them (approved, rejected, manual) and the engineer's notes. Nothing is re-matched."""
    notes = list(old.notes or [])
    if (old.quantity or 0) != (line.row.billable_qty or 0):
        notes.append(f"Quantity changed from {old.quantity:g} to {line.row.billable_qty:g} in this version; "
                     "components and decisions kept")
    desc = BOQDescription(
        job_id=job.id, row_number=line.row.row, unique_no=line.row.unique_no, description=old.description,
        context=line.context, cost_sheet_type=line.row.cost_sheet_type, uom=old.uom, quantity=line.row.billable_qty,
        status=old.status, skip_reason=old.skip_reason, requirements=old.requirements,
        requirements_edited=old.requirements_edited, candidates=old.candidates, unmatched=old.unmatched, notes=notes,
        existing_children=[{"item_no": c.item_no, "item_brief": c.item_brief, "cost_sheet_type": c.cost_sheet_type,
                            "class_name": c.class_name, "unique_no": c.unique_no} for c in line.children],
        flagged=old.flagged, flag_note=old.flag_note, engine=old.engine, carried_from_id=old.id, edits=old.edits or {})
    for m in old.mappings:
        desc.mappings.append(ComponentMapping(**{f: getattr(m, f) for f in _MAPPING_FIELDS}))
    db.add(desc)
    db.flush()
    db.add(MappingApproval(job_id=job.id, description_id=desc.id, action="carried_over",
                           detail={"from_job": old.job_id, "from_description": old.id, "version": version,
                                   "approved": [m.item_no for m in old.mappings if m.status == "approved"]}))
    return desc


def _carry_pool(db, job: ProcessingHistory) -> dict:
    """Lines of the run this revision continues, by identity, oldest first."""
    pool = defaultdict(list)
    if not job.carried_from_job_id:
        return pool
    old = db.scalars(select(BOQDescription).where(BOQDescription.job_id == job.carried_from_job_id)
                     .order_by(BOQDescription.row_number)).all()
    excluded = excluded_items(job.item_master_upload_id)
    reviewed = _reviewed_lines(db, old)
    for d in old:
        if any(m.item_no in excluded for m in d.mappings):
            continue  # an excluded component is never carried forward; the line is matched afresh
        if d.status in RETRY_STATUSES and d.id not in reviewed:
            # A line the engine could not (fully) map and nobody has reviewed is matched again: the engine,
            # the Item Master or the AI's availability may have changed since (an AI quota outage once left
            # a whole run on rule matching). Fully mapped lines and every engineer's decision are kept.
            continue
        if d.status not in ("mapped", "incomplete", "zero", "non_billable"):  # decided before matching; worked out again cheaply
            pool[projects.line_key(d)].append(d)
    return pool


RETRY_STATUSES = ("unmatched", "partial")
# Audit actions the app records by itself, not an engineer's review.
_SYSTEM_ACTIONS = ("auto_approve", "carried_over", "regenerate")


def _reviewed_lines(db, lines: list[BOQDescription]) -> set[int]:
    """Ids of lines an engineer acted on: a component approved, added, replaced, removed or marked wrong, the
    line edited or flagged, in this version or in the earlier version it was carried from."""
    chain: dict[int, list[int]] = {}
    for d in lines:
        ids, cur, seen = [d.id], d.carried_from_id, {d.id}
        while cur and cur not in seen:
            seen.add(cur)
            ids.append(cur)
            cur = db.scalar(select(BOQDescription.carried_from_id).where(BOQDescription.id == cur))
        chain[d.id] = ids
    every = {i for ids in chain.values() for i in ids}
    acted = set(db.scalars(select(MappingApproval.description_id).where(
        MappingApproval.description_id.in_(every), MappingApproval.action.not_in(_SYSTEM_ACTIONS))))
    out = set()
    for d in lines:
        by_hand = any(m.source == "manual" or m.approval == "manual" or m.status == "incorrect" for m in d.mappings)
        if by_hand or d.edits or d.flagged or acted & set(chain[d.id]):
            out.add(d.id)
    return out


def _pause_requested(db, job_id: int) -> bool:
    return bool(db.scalar(select(ProcessingHistory.pause_requested).where(ProcessingHistory.id == job_id)))


# In-process signals, so a line that has not started yet never starts once a pause is asked for
# (the database flag is the durable record of the same request).
_signals: dict[int, threading.Event] = {}
_threads: set[int] = set()  # runs a worker thread is still inside
_threads_lock = threading.Lock()


def _signal(job_id: int) -> threading.Event:
    with _threads_lock:
        return _signals.setdefault(job_id, threading.Event())


def busy(job_id: int) -> bool:
    """A worker is still finishing this run (saving its last lines)."""
    with _threads_lock:
        return job_id in _threads


def _should_stop(db, job_id: int) -> bool:
    """Asked to pause, or taken over (marked paused by recovery while this thread still ran)."""
    row = db.execute(select(ProcessingHistory.pause_requested, ProcessingHistory.status)
                     .where(ProcessingHistory.id == job_id)).one()
    return bool(row[0]) or row[1] not in ("running", "pausing")


def _sync_project(job_id: int, note: str = "") -> None:
    try:
        with SessionLocal() as db:
            job = db.get(ProcessingHistory, job_id)
            if job is not None:
                projects.sync(db, projects.project_of_job(db, job), note=note)
                db.commit()
    except Exception:  # status display only; never fail a run over it
        log.exception("Updating the project status of run %s failed", job_id)


def run_job(job_id: int, ai_client=None) -> None:
    """Map one run, line by line. Every line's result is committed as soon as it is ready, which
    makes each line a checkpoint: a pause (or a crash) loses nothing finished, and a resumed run
    only matches the lines it has no result for yet."""
    with SessionLocal() as db:
        job = db.get(ProcessingHistory, job_id)
        if job is None or job.status != "queued":  # paused before it started, or already taken
            return
        with _threads_lock:
            if job_id in _threads:
                return
            _threads.add(job_id)
        job.status, job.error, job.finished_at = "running", None, None
        db.commit()
    try:
        _run(job_id, ai_client)
    finally:
        with _threads_lock:
            _threads.discard(job_id)


def _run(job_id: int, ai_client=None) -> None:
    _sync_project(job_id)
    stop = _signal(job_id)
    stop.clear()
    paused = taken_over = False
    with SessionLocal() as db:
        job = db.get(ProcessingHistory, job_id)
        try:
            cfg = job.config
            settings = get_settings()
            parsed = parse_boq(sheet_path(job.boq, job.sheet), job.sheet, boq_layout(job.boq, job.sheet))
            done = set(db.scalars(select(BOQDescription.row_number).where(BOQDescription.job_id == job.id)))
            engine = _engine(db, job, ai_client, settings.ai_failure_limit)
            kb = engine.config.knowledge
            job.total = len(parsed.lines)
            job.processed = len(done)
            summary = dict(job.summary or {})
            summary.update(warnings=parsed.warnings, knowledge={
                "historical_descriptions": sum(p.source == "historical" for p in kb.parents) if kb else 0,
                "approved_descriptions": sum(p.source != "historical" for p in kb.parents) if kb else 0})
            if done:
                summary["resumed"] = summary.get("resumed", 0) + 1
            job.summary = summary
            db.commit()
            warm_indexes(engine.indexes, cfg["cost_sheet_types"])
            threshold = cfg["confidence_threshold"]
            carry = _carry_pool(db, job)
            version = job.boq.version

            def store(line: SalesLine, result: LineResult, status: str = "", manual: bool | None = None) -> None:
                desc = _store_result(db, job, line, result, threshold,
                                     cfg["manual_low_confidence"] if manual is None else manual)
                if status:
                    desc.status = status
                job.processed += 1
                db.commit()

            to_match, flags = [], {}
            skipped_unit_qty = skipped_non_billable = skipped_part_of = carried = eligible = 0
            skipped_zero = {"quantity": 0, "unit": 0, "both": 0}
            for line in parsed.lines:
                # Counted over the whole BOQ, also for lines a resumed run already has.
                finished_line = line.row.row in done
                if line.is_mapped and not cfg.get("reprocess_mapped"):
                    if not finished_line:
                        req = build_requirement(line)
                        store(line, LineResult(req, in_scope=False, skip_reason="Already has components; preserved"),
                              "mapped", True)
                    continue
                # Mandatory: unit AND quantity on this line itself, or it is never matched.
                # A zero quantity or unit is skipped entirely: status "zero", not a mapping failure.
                ok = eligibility.check_row(line.row)
                if not ok.eligible:
                    if ok.non_billable:
                        skipped_non_billable += 1
                    elif ok.part_of:
                        skipped_part_of += 1
                    elif ok.zero:
                        skipped_zero[ok.zero] += 1
                    else:
                        skipped_unit_qty += 1
                    if not finished_line:
                        store(line, LineResult(build_requirement(line), in_scope=False, skip_reason=ok.reason),
                              "non_billable" if ok.non_billable else "skipped" if ok.part_of
                              else "zero" if ok.zero else "incomplete", True)
                    continue
                eligible += 1
                if finished_line:
                    continue
                bucket = carry.get(projects._key(line))
                if bucket:
                    _carry_line(db, job, line, bucket.pop(0), version)
                    carried += 1
                    job.processed += 1
                    db.commit()
                    continue
                if ok.flag:
                    flags[line.row.row] = ok.flag
                to_match.append(line)
            summary = dict(job.summary)
            summary["eligibility"] = {
                "identified": len(parsed.lines), "eligible": eligible, "skipped_unit_qty": skipped_unit_qty,
                "skipped_non_billable": skipped_non_billable, "skipped_part_of": skipped_part_of,
                "skipped_zero": sum(skipped_zero.values()), "skipped_zero_by": skipped_zero}
            if job.carried_from_job_id:
                prev = summary.get("revision", {})
                summary["revision"] = {"from_job": job.carried_from_job_id,
                                       "carried_over": prev.get("carried_over", 0) + carried,
                                       "matched_again": prev.get("matched_again", 0) + len(to_match)}
            job.summary = summary
            db.commit()
            # Each AI call is mostly waiting on the network, so lines run side by side. The
            # database is only touched from this thread; rows are listed by row number, so the
            # order they finish in does not matter.
            workers = max(1, settings.ai_concurrency) if job.mode in AI_MODES else 1

            def match(line):
                if stop.is_set():  # paused: lines that have not started yet do not start
                    raise CancelledError()
                return engine.match_line(line)

            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"job{job_id}-line") as pool:
                futures = {pool.submit(match, line): line for line in to_match}
                for fut in as_completed(futures):
                    try:
                        line, result = futures[fut], fut.result()
                    except CancelledError:
                        continue
                    if line.row.row in flags:
                        for sel in result.selections:
                            sel.flags.append(flags[line.row.row])
                        result.notes.append(flags[line.row.row])
                    store(line, result)  # also the checkpoint for lines already being matched
                    if not paused and (stop.is_set() or _should_stop(db, job_id)):
                        paused = True  # no new lines start; the ones in flight finish and are kept
                        stop.set()
                        for f in futures:
                            f.cancel()
            counts = {f"{st}:{t}": n for st, t, n in db.execute(
                select(BOQDescription.status, BOQDescription.cost_sheet_type, func.count())
                .where(BOQDescription.job_id == job.id).group_by(BOQDescription.status, BOQDescription.cost_sheet_type))}
            job.summary = {**job.summary, "counts": counts}
            status_now = db.scalar(select(ProcessingHistory.status).where(ProcessingHistory.id == job_id))
            if status_now not in ("running", "pausing"):
                taken_over = True  # recovery already marked it; leave its status alone
            elif paused or (_pause_requested(db, job_id) and job.processed < job.total):
                job.status, paused = "paused", True
            else:
                job.status = "completed"
            job.pause_requested = False
        except Exception as e:
            log.exception("Job %s failed", job_id)
            db.rollback()
            job = db.get(ProcessingHistory, job_id)
            if job.status in ("running", "pausing"):  # not when recovery already took the run over
                job.status, job.error, job.pause_requested = "failed", str(e), False
            else:
                taken_over = True
        if not taken_over:
            job.finished_at = now()
        db.commit()
    _sync_project(job_id, "Paused at a checkpoint" if paused and not taken_over else "")


def recover_interrupted() -> int:
    """At startup: a run that was going when the process stopped is paused, not lost. Every
    line it finished is already saved, and resuming it matches only the rest."""
    with SessionLocal() as db:
        rows = db.scalars(select(ProcessingHistory).where(
            ProcessingHistory.status.in_(("queued", "running", "pausing")))).all()
        for job in rows:
            _signal(job.id).set()  # a worker of this process that is somehow still going stops too
            job.status, job.pause_requested, job.finished_at = "paused", False, now()
            job.error = "Interrupted by a server restart. Resume the project to continue; finished lines are kept."
            projects.sync(db, projects.project_of_job(db, job), note="Interrupted by a server restart", touched=False)
        db.commit()
        return len(rows)


def submit(job_id: int) -> None:
    executor.submit(run_job, job_id)


def create_run(db, project, boq, item_master_upload_id: int, config: dict, sheet: str, user_id: int | None,
               carried_from: int | None = None) -> ProcessingHistory:
    """A queued run for a project (the caller commits, then submit()s). The database refuses a
    second active run of the same project (IntegrityError)."""
    job = ProcessingHistory(boq_upload_id=boq.id, item_master_upload_id=item_master_upload_id, sheet=sheet,
                            config=config, mode=get_settings().resolved_ai_mode, created_by=user_id,
                            project_id=project.id, carried_from_job_id=carried_from)
    db.add(job)
    db.flush()
    project.current_job_id, project.paused = job.id, False
    note = f"Mapping started (version {boq.version})"
    if carried_from:
        note += "; unchanged lines keep their components and decisions"
    projects.sync(db, project, user_id, note)
    return job


def request_pause(db, job: ProcessingHistory) -> str:
    """Stop scheduling new lines. A queued run pauses at once; a running one at its next
    checkpoint (lines already being matched finish and are saved). Returns the new status."""
    if job.status == "queued":
        job.status = "paused"
    elif job.status == "running":
        job.status, job.pause_requested = "pausing", True
        _signal(job.id).set()
    return job.status


def resume(db, job: ProcessingHistory) -> bool:
    """Queue a paused, interrupted or failed run again. Finished lines are kept and skipped."""
    if job.status not in ("paused", "failed") or busy(job.id):
        return False
    job.status, job.error, job.pause_requested = "queued", None, False
    return True


def rerun_lines(job_id: int, description_ids: list[int], user_id: int | None, ai_client=None) -> None:
    """Match selected lines again in the background. Approved and manual components are kept."""
    with SessionLocal() as db:
        job = db.get(ProcessingHistory, job_id)
        done = failed = 0
        for did in description_ids:
            if _pause_requested(db, job_id):
                break
            desc = db.get(BOQDescription, did)
            if desc is None or desc.job_id != job_id or desc.status in ("incomplete", "zero"):
                continue
            try:
                regenerate(db, desc, user_id, ai_client)
                db.commit()
                done += 1
            except Exception:
                log.exception("Re-running line %s failed", did)
                db.rollback()
                failed += 1
            job.summary = {**(job.summary or {}), "rerun": {"total": len(description_ids), "done": done, "failed": failed}}
            db.commit()
        job.status, job.pause_requested = "completed", False
        db.commit()
    _sync_project(job_id)


def regenerate(db, desc: BOQDescription, user_id: int | None, ai_client=None) -> None:
    """Re-run one line, honouring engineer-edited requirements and edited line fields."""
    job = db.get(ProcessingHistory, desc.job_id)
    parsed = parse_boq(sheet_path(job.boq, job.sheet), job.sheet, boq_layout(job.boq, job.sheet))
    line = next(l for l in parsed.lines if l.row.row == desc.row_number)
    edited = (desc.edits or {}).get("original", {})
    if "description" in edited:
        line.row.description = desc.description
    if "uom" in edited:
        line.row.uom = desc.uom
    if "quantity" in edited:
        line.row.billable_qty, line.row.qty_state, line.row.qty_raw = desc.quantity, \
            ("valid" if desc.quantity else "zero"), f"{desc.quantity:g}"
    if "uom" in edited or "quantity" in edited:  # the engineer's values replace the BOQ's, and its note
        line.row.unit_qty_fix = line.row.unit_qty_note = ""
    cfg = job.config
    engine = _engine(db, job, ai_client)
    if desc.requirements_edited:
        note = desc.requirements.get("engineer_note") or ""
        if desc.requirements.get("specification"):
            note = f"{note} {desc.requirements['specification']}"
        if note.strip():
            # Leading, so an engineer's figure wins over the one in the BOQ. Local to this
            # parse: the workbook's description is never changed.
            line.row.description = f"{note.strip()} {line.row.text}"
    ok = eligibility.check_row(line.row)
    if not ok.eligible:  # the BOQ is the same file, so this only guards against a changed rule
        raise ValueError(ok.reason)
    result = engine.match_line(line)
    if ok.flag:
        for sel in result.selections:
            sel.flags.append(ok.flag)
    excluded = excluded_items(job.item_master_upload_id)
    kept = {m.item_no for m in desc.mappings
            if (m.source == "manual" or (m.status == "approved" and m.approval != "auto"))
            and m.item_no not in excluded}  # auto-approvals are the engine's own and are worked out again
    dropped = sorted({m.item_no for m in desc.mappings if m.item_no in excluded})
    db.add(MappingApproval(job_id=job.id, description_id=desc.id, action="regenerate", user_id=user_id,
                           detail={"previous": [m.item_no for m in desc.mappings], "kept": sorted(kept),
                                   **({"dropped_excluded": dropped} if dropped else {})}))
    desc.mappings = [m for m in desc.mappings if m.item_no in kept]
    # Delete the dropped suggestions before inserting new ones: the same item suggested again
    # would otherwise collide with its old row (unique per line and item).
    db.flush()
    for s in result.selections:
        if s.component.item_no not in kept:
            desc.mappings.append(mapping_from_selection(s, cfg["confidence_threshold"], cfg["manual_low_confidence"]))
    audit_auto(db, desc)
    if not desc.requirements_edited:
        desc.requirements = {**result.requirement.as_dict(), "historical_examples": result.history}
    desc.candidates, desc.unmatched, desc.notes = result.candidates, result.unmatched, result.notes
    desc.status = result.status
    if result.scope_note:
        desc.flagged, desc.flag_note = True, result.scope_note
    desc.processed_at = now()


def mapping_from_master(c: Component, confidence: int, reason: str) -> ComponentMapping:
    """A component an engineer chose by hand, classified by the same priority rule."""
    c, cls = validator.classify(c, knowledge.snapshot())
    return ComponentMapping(item_no=c.item_no, item_brief=c.item_brief, cost_sheet_type=c.cost_sheet_type,
                            class_name=c.class_name, cost=c.cost, confidence=confidence, selection_type="Explicit",
                            reason=reason, scope_label="Manual selection", flags=validator.component_flags(c),
                            source="manual", status="approved", approval="manual",
                            master_cost_sheet_type=c.original_cost_sheet_type,
                            ai_cost_sheet_type=c.cost_sheet_type, classification_source=cls.source,
                            classification_note=cls.note, evidence=[])


def _report_row(d: BOQDescription, m: ComponentMapping) -> dict:
    refs = "; ".join(f"{e.get('file')} row {e.get('row')}" for e in (m.evidence or [])[:3])
    return {"row": d.row_number, "unique_no": d.unique_no, "description": d.description,
            "context": " > ".join(d.context), "item_no": m.item_no, "item_brief": m.item_brief,
            "cost_sheet_type": m.cost_sheet_type, "master_cost_sheet_type": m.master_cost_sheet_type,
            "classification_source": m.classification_source, "class_name": m.class_name,
            "confidence": m.confidence, "selection_type": m.selection_type, "status": m.status,
            "approval": {"auto": "Auto-approved", "manual": "Engineer"}.get(m.approval or "", ""),
            "confidence_factors": "; ".join(f"{f.get('factor')} {f.get('points'):+g}" for f in (m.confidence_factors or [])),
            "review_reasons": "; ".join(m.review_reasons or []),
            "source": m.source, "reason": m.reason, "evidence": refs, "flags": "; ".join(m.flags)}


def run_export(db, job: ProcessingHistory) -> ExportRecord:
    settings = get_settings()
    descs = db.scalars(select(BOQDescription).where(BOQDescription.job_id == job.id)
                       .order_by(BOQDescription.row_number)).all()
    by_no = {c.item_no: c for c in components_for(job.item_master_upload_id)}
    enabled = job.config["cost_sheet_types"]
    errors: list[str] = []
    plans: list[ChildPlan] = []
    report_rows: list[dict] = []
    unmatched_rows: list[dict] = []
    approved = pending = 0

    def gap_row(d: BOQDescription, gap: str) -> dict:
        return {"row": d.row_number, "unique_no": d.unique_no, "description": d.description,
                "context": " > ".join(d.context), "cost_sheet_type": d.cost_sheet_type, "status": d.status, "gap": gap,
                "cause": next(iter(gap_causes.classify(d)), "")}

    for d in descs:
        if d.status in ("incomplete", "zero"):  # no (or a zero) unit or quantity: never gets components
            unmatched_rows.append(gap_row(d, d.skip_reason))
            continue
        for m in d.mappings:
            report_rows.append(_report_row(d, m))
            if m.status == "approved":
                approved += 1
                errors.extend(validator.validate_for_export(m.item_no, m.cost_sheet_type, by_no, enabled))
                master = by_no.get(m.item_no)
                if master:  # number, brief and class from the master; type is the reviewed recommendation
                    plans.append(ChildPlan(d.row_number, master.item_no, master.item_brief, m.cost_sheet_type,
                                           master.class_name, master.cost))
            elif m.status != "incorrect":
                pending += 1
        gaps = list(d.unmatched)
        if d.flagged:
            gaps.append(f"Flagged for manual review: {d.flag_note}".rstrip(": "))
        if d.status not in ("skipped", "mapped", "incomplete", "zero", "non_billable") and not d.mappings and not gaps:
            gaps.append("No components selected")
        unmatched_rows.extend(gap_row(d, gap) for gap in gaps)

    summary = {
        "descriptions_identified": len(descs),
        "descriptions_processed": sum(d.status not in ("skipped", "mapped", "incomplete", "zero", "non_billable") for d in descs),
        "descriptions_skipped_unit_qty": sum(d.status == "incomplete" for d in descs),
        "descriptions_skipped_zero": sum(d.status == "zero" for d in descs),
        "descriptions_skipped_non_billable": sum(d.status == "non_billable" for d in descs),
        "descriptions_skipped": sum(d.status == "skipped" for d in descs),
        "descriptions_preserved": sum(d.status == "mapped" for d in descs),
        "descriptions_scope_review": sum(d.status == "scope_review" for d in descs),
        "components_selected": len(report_rows), "approved_mappings": approved, "pending_mappings": pending,
        "unmatched_descriptions": len({r["row"] for r in unmatched_rows}),
    }
    record = ExportRecord(job_id=job.id, status="failed", summary=summary)
    db.add(record)
    db.flush()
    folder = settings.storage_dir / "exports" / str(record.id)
    folder.mkdir(parents=True, exist_ok=True)
    source = sheet_path(job.boq, job.sheet)
    out = folder / f"{Path(job.boq.stored_path).stem}_mapped{source.suffix}"
    if errors:
        record.verification = {"ok": False, "errors": errors, "checks": {}}
    else:
        try:
            info = export_boq(source, job.sheet, plans, out, boq_layout(job.boq, job.sheet))
            result = verify_export(source, out, job.sheet, info, by_no, enabled)
            record.verification = result
            if result["ok"]:
                record.status = "verified"
                record.boq_path = str(out)
            else:
                out.unlink(missing_ok=True)
        except Exception as e:  # never leave a half-written workbook available
            log.exception("Export failed")
            out.unlink(missing_ok=True)
            record.verification = {"ok": False, "errors": [str(e)], "checks": {}}
    map_path, gap_path = folder / "component_mapping_report.xlsx", folder / "unmatched_components_report.xlsx"
    reports.mapping_report(map_path, report_rows)
    reports.unmatched_report(gap_path, unmatched_rows)
    record.mapping_report_path, record.unmatched_report_path = str(map_path), str(gap_path)
    db.commit()
    return record


def store_upload(content: bytes, kind: str, filename: str) -> Path:
    """Uploads go to a fresh folder, so an original is never overwritten."""
    folder = get_settings().storage_dir / "uploads" / kind / uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / Path(filename).name
    path.write_bytes(content)
    return path


def delete_upload_folder(path: Path) -> None:
    shutil.rmtree(path.parent, ignore_errors=True)
