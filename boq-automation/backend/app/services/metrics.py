"""Mapping performance, measured from what engineers did with the engine's output.

Coverage and accuracy are reported apart, because they fail for different reasons: a run can map
more descriptions and be worse. Coverage asks how many eligible BOQ descriptions received
components; accuracy asks, of the engine's components an engineer has looked at, how many were
kept. Only reviewed components count towards accuracy: auto-approved ones that nobody confirmed
are reported separately, never assumed correct.

Per run (job), so a run before and a run after an engine change can be compared, and per business
rule (rules.py), so each rule's effect on coverage and corrections is visible.
"""
from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models.tables import BOQDescription, MappingApproval, ProcessingHistory

NOT_ELIGIBLE = ("skipped", "mapped", "zero", "incomplete", "non_billable")  # out of scope, already mapped, nothing to map
MAPPED = ("matched", "partial")


def _description_counts(descs: list[BOQDescription]) -> dict:
    status = Counter(d.status for d in descs)
    eligible = [d for d in descs if d.status not in NOT_ELIGIBLE]
    mapped = [d for d in eligible if d.mappings or d.status in MAPPED]
    excluded = sum(d.status == "skipped" and (d.skip_reason or "").startswith("Excluded:") for d in descs)
    return {
        "total": len(descs),
        "eligible": len(eligible),
        "mapped": len(mapped),
        "fully_mapped": sum(d.status == "matched" for d in eligible),
        "partially_mapped": sum(d.status == "partial" for d in eligible),
        "unmatched": sum(d.status == "unmatched" and not d.mappings for d in eligible),
        "manual_scope_review": status.get("scope_review", 0),
        "excluded": excluded,
        "coverage": round(len(mapped) / len(eligible), 4) if eligible else None,
    }


def _component_counts(descs: list[BOQDescription], audits: list[MappingApproval]) -> dict:
    maps = [m for d in descs for m in d.mappings]
    engine = [m for m in maps if m.source != "manual"]
    actions = Counter(a.action for a in audits)
    replaced = {a.mapping_id for a in audits if a.action == "replace"}
    # Reviewed engine output: confirmed by an engineer, or corrected by one.
    kept = sum(m.status == "approved" and m.approval == "manual" and m.id not in replaced for m in engine)
    wrong = sum(m.status == "incorrect" for m in engine) + len(replaced) + actions.get("remove", 0)
    return {
        "suggested_by_engine": len(engine),
        "auto_approved": sum(m.approval == "auto" for m in engine),
        "auto_approved_then_confirmed": actions.get("confirm_auto", 0),
        "manual_review": sum(m.status in ("review", "pending") for m in engine),
        "approved_by_engineer": kept,
        "marked_incorrect": sum(m.status == "incorrect" for m in engine),
        "replaced": len(replaced),
        "removed_as_unnecessary": actions.get("remove", 0),
        "added_manually": sum(m.source == "manual" for m in maps),  # components the engine missed
        "cost_sheet_type_corrected": actions.get("reclassify", 0),
        "corrections": len(replaced) + actions.get("remove", 0) + actions.get("add", 0)
        + actions.get("mark_incorrect", 0) + actions.get("reclassify", 0),
        "reviewed": kept + wrong,
        "accuracy": round(kept / (kept + wrong), 4) if kept + wrong else None,
    }


def _rule_counts(descs: list[BOQDescription]) -> dict:
    out: dict[str, Counter] = defaultdict(Counter)
    for d in descs:
        for rule in (d.requirements or {}).get("mapping_rules", []):
            c = out[rule]
            c["descriptions"] += 1
            c["mapped"] += bool(d.mappings)
            c["unmatched"] += d.status == "unmatched" and not d.mappings
            c["manual_scope_review"] += d.status == "scope_review"
            c["components"] += len(d.mappings)
            c["corrected"] += sum(m.status == "incorrect" or m.source == "manual" for m in d.mappings)
    return {k: dict(v) for k, v in sorted(out.items())}


def job_metrics(db, job: ProcessingHistory) -> dict:
    descs = db.scalars(select(BOQDescription).where(BOQDescription.job_id == job.id)
                       .options(selectinload(BOQDescription.mappings))).all()
    audits = db.scalars(select(MappingApproval).where(MappingApproval.job_id == job.id)).all()
    return {
        "job_id": job.id, "created_at": job.created_at, "mode": job.mode, "status": job.status,
        "cost_sheet_types": (job.config or {}).get("cost_sheet_types", []),
        "descriptions": _description_counts(descs),
        "components": _component_counts(descs, audits),
        "rules": _rule_counts(descs),
    }


def mapping_metrics(db, job_ids: list[int]) -> dict:
    """Each run's metrics, newest first, plus totals over all of them."""
    runs = [job_metrics(db, j) for j in db.scalars(
        select(ProcessingHistory).where(ProcessingHistory.id.in_(job_ids)).order_by(ProcessingHistory.id.desc()))]
    total_d, total_c = Counter(), Counter()
    rules: dict[str, Counter] = defaultdict(Counter)
    for r in runs:
        total_d.update({k: v for k, v in r["descriptions"].items() if isinstance(v, int)})
        total_c.update({k: v for k, v in r["components"].items() if isinstance(v, int)})
        for k, v in r["rules"].items():
            rules[k].update(v)
    totals = {"descriptions": dict(total_d), "components": dict(total_c),
              "rules": {k: dict(v) for k, v in sorted(rules.items())}}
    totals["descriptions"]["coverage"] = (round(total_d["mapped"] / total_d["eligible"], 4)
                                          if total_d["eligible"] else None)
    totals["components"]["accuracy"] = (round(total_c["approved_by_engineer"] / total_c["reviewed"], 4)
                                        if total_c["reviewed"] else None)
    return {"runs": runs, "totals": totals}
