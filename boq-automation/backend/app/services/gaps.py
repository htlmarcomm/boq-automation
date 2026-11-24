"""Why a line got no suggestion, in words an engineer can act on.

Read only from what the run already stored on each line, so it works for finished runs too.
"""
import re

CAUSES = {
    "unit_qty_missing": ("Unit or quantity missing",
                         "A line is mapped only with its own valid unit and quantity. Fill them in the BOQ and upload it again."),
    "unclear_description": ("Description names no item",
                            "The line does not say what it covers (for example \"SITC of the above\"). "
                            "Edit its description in Review, or map it by hand."),
    "scope_review": ("Outside this run's scope",
                     "The line looks like a scope this run does not map. Map it by hand, or run it with that scope enabled."),
    "weak_match": ("Closest records are not close enough",
                   "Item Master records exist but none fits well enough to suggest. Open the line in Review and "
                   "pick one of the closest, or search the Item Master."),
    "no_master_record": ("Nothing like it in the Item Master",
                         "No record resembles this line. Add the item to the Item Master, then run mapping again."),
}
ORDER = list(CAUSES)
_CLOSEST = re.compile(r"\(closest:")


def _gap_cause(gap: str) -> str:
    return "weak_match" if _CLOSEST.search(gap) else "no_master_record"


def classify(desc) -> list[str]:
    """Causes behind a line's missing components, most important first; [] when nothing is missing."""
    if desc.status == "incomplete":
        return ["unit_qty_missing"]
    notes = " ".join(desc.notes or [])
    if desc.status == "scope_review":
        return ["unclear_description"] if "does not say which equipment" in notes else ["scope_review"]
    if desc.status not in ("unmatched", "partial"):
        return []
    causes = [_gap_cause(g) for g in (desc.unmatched or [])]
    if not causes:  # unmatched without a recorded gap: look at what was shortlisted
        shortlisted = any(c.get("decision") in ("candidate", "rejected") for c in (desc.candidates or []))
        causes = ["weak_match" if shortlisted else "no_master_record"]
    return sorted(set(causes), key=ORDER.index)


def summarize(descs, examples: int = 6) -> dict:
    """Lines with a gap, grouped by their main cause."""
    groups = {c: {"code": c, "label": CAUSES[c][0], "advice": CAUSES[c][1], "count": 0, "lines": []} for c in ORDER}
    total = 0
    for d in descs:
        causes = classify(d)
        if not causes:
            continue
        total += 1
        g = groups[causes[0]]
        g["count"] += 1
        if len(g["lines"]) < examples:
            closest = next((x for x in (d.unmatched or []) if _CLOSEST.search(x)), "")
            g["lines"].append({"id": d.id, "row": d.row_number, "description": d.description,
                               "closest": closest.split("(closest:", 1)[1].rstrip(")").strip() if closest else ""})
    return {"total": total, "groups": [g for g in groups.values() if g["count"]]}
