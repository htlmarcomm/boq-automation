"""Evidence-based confidence and the auto-approval decision for each selected component.

The confidence is built from evidence the engine actually has, never taken from a model's own
percentage: which of the line's technical requirements the component is verified to meet, how
well it matches the line, verified historical use, approvals of the same line, and how clearly it
beats the next candidate. Each factor is recorded so an engineer can see why.

Hard constraints are not part of the score. A wrong size, material, model, service or excluded
brand never reaches this point (the scorer and validator remove it); anything that is uncertain
(a requirement the component does not state, an equal alternative, a disputed or wording-based
Cost Sheet Type, a component the line does not name, an AI that asked for review) blocks
auto-approval whatever the score, and the reason is kept for the review queue.

Weights and the threshold are configuration (CONFIDENCE_WEIGHTS_JSON, AUTO_APPROVE_THRESHOLD,
per run: auto_approve / auto_approve_threshold) so they can be calibrated against real results.
"""
import json
from dataclasses import dataclass, field

from app.core.config import get_settings
from app.services.item_master.normalize import Attrs, common_sizes

from .scorer import STRONG_HISTORY, history_strength

DEFAULT_WEIGHTS = {
    # Item Master evidence alone can reach 85: every stated requirement verified, a strong match,
    # clearly ahead of the next candidate. Verified history and precedent add to it.
    "technical": 40,  # share of the line's stated requirements the component is verified to meet
    "technical_unstated": 12,  # the line states no technical requirement: wording and history must carry it
    "match": 30,  # rule match quality (identity, wording, specification points)
    "distinct": 15,  # how clearly it beats the next compatible candidate
    "history": 20,  # verified historical BOQs / approved reviews for compatible descriptions
    "precedent": 10,  # approved by an engineer for this very line before
    "ai_agrees": 5,  # the AI chose the rule engine's top candidate
    "warning": 4,  # deducted per unresolved concern (at most 4 of them)
}
TIE_MARGIN = 3
DISTINCT_MARGIN = 15
# Flags that inform but never need a human decision.
# A duplicate record under another Item No. is the same item, not an alternative to choose between.
BENIGN_FLAGS = ("Item Master cost", "Item does not state", "Same brief under other Item Nos")


def weights() -> dict[str, float]:
    w = dict(DEFAULT_WEIGHTS)
    raw = get_settings().confidence_weights_json.strip()
    if raw:
        try:
            w.update({k: float(v) for k, v in json.loads(raw).items() if k in w})
        except (ValueError, AttributeError, TypeError):
            pass  # a malformed override never stops matching; the defaults apply
    return w


@dataclass
class Assessment:
    confidence: int
    auto_approve: bool
    factors: list[dict] = field(default_factory=list)  # {"factor", "points", "detail"}
    review_reasons: list[str] = field(default_factory=list)


# Requirements a labour record does not need to state (see assess).
SIZE_LIKE = ("diameter/size", "dimensions", "thickness", "capacity", "cable size", "core count", "gauge")
LABOUR_UNSTATED = SIZE_LIKE + ("material", "equipment type")


def _labour(c) -> bool:
    """An installation record: filed under an installation type, or worded as installation work."""
    from app.core.cost_sheets import REGISTRY
    t = REGISTRY.get(c.cost_sheet_type)
    return (t.activity == "installation") if t else bool(getattr(c, "install_like", False))


def technical_check(req: Attrs | None, has: Attrs, model_hit: bool) -> tuple[list[str], list[str]]:
    """(verified, unverified) critical requirements of the line. Conflicts never get here; what is
    left is whether the component itself states what the line asks for."""
    if req is None:
        return [], []
    verified, missing = [], []

    def check(label: str, wanted: bool, stated: bool, ok: bool = True) -> None:
        if not wanted:
            return
        (verified if stated and ok else missing).append(label)

    if req.models:
        check("model", True, model_hit)
    sizes = req.sizes | req.soft_sizes
    # The exact model fixes size, capacity and form; otherwise each must be stated on the component.
    check("diameter/size", bool(sizes), model_hit or bool(common_sizes(sizes, has.sizes | has.soft_sizes)))
    check("dimensions", bool(req.dims), model_hit or bool(req.dims & has.dims))
    check("thickness", bool(req.thickness), bool(common_sizes(req.thickness, has.thickness)))
    check("material", bool(req.materials), bool(has.materials))
    check("service", bool(req.services), bool(req.services & has.service_fit))
    for key in req.capacity:
        check(f"capacity ({key.upper()})", True, model_hit or key in has.capacity)
    check("cable size", bool(req.sqmm), bool(req.sqmm & has.sqmm))
    check("core count", bool(req.core), bool(req.core & has.core))
    check("gauge", bool(req.gauge), bool(req.gauge & has.gauge))
    check("equipment type", bool(req.forms), model_hit or bool(has.forms))
    check("refrigerant", bool(req.refrigerants) and bool(has.refrigerants), True)
    return verified, missing


def assess(sel, threshold: int, enabled: bool, line_concerns: list[str] | None = None,
           add_all: bool = False) -> Assessment:
    """Score one validated selection and decide whether it may be approved without a human."""
    w = weights()
    scored = sel.scored
    factors: list[dict] = []
    reasons: list[str] = []

    def add(name: str, points: float, detail: str) -> None:
        factors.append({"factor": name, "points": round(points, 1), "detail": detail})

    if scored is None:  # nothing to measure it against (should not happen for engine selections)
        add("Evidence", 0, "No rule evaluation was recorded for this component")
        return Assessment(0, False, factors, ["No evidence was recorded for this component"])

    verified, missing = technical_check(sel.req_attrs, sel.component.attrs, scored.model_hit)
    if _labour(sel.component):
        # An installation (labour) record such as "INSTALLATION OF COPPER ARMOURED CABLE" serves every
        # size, material and unit type of the item; what it does not state is not a gap. What it does
        # state was already checked against the line (a different size is a conflict and never gets here).
        missing = [m for m in missing if not m.startswith(LABOUR_UNSTATED)]
    # What the component is counts as evidence of fit, never as a verified technical attribute: on its
    # own it does not open auto-approval (see the reasons below).
    identity = []
    if getattr(scored, "functional", ""):
        identity.append(f"work type ({scored.functional})")
    if getattr(scored, "identity_exact", False):
        identity.append("component named exactly")
    if verified or missing or identity:
        share = (len(verified) + len(identity)) / (len(verified) + len(identity) + len(missing))
        shown = verified + identity
        add("Technical match", w["technical"] * share,
            ("Verified: " + ", ".join(shown) if shown else "Nothing verified")
            + (f"; not stated on the component: {', '.join(missing)}" if missing else ""))
    else:
        # Nothing technical to verify ("Installation of BACnet router"): how fully the record names the
        # line's item is the evidence there is. It never opens auto-approval on its own (see below).
        cov = min(max(getattr(scored, "coverage", 0.0), 0.0), 1.0)
        points = w["technical_unstated"] + (w["technical"] - w["technical_unstated"]) * cov
        add("Technical match", points, "The line states no size, material, model or capacity to verify"
            + (f"; the component names {cov:.0%} of the item's words" if cov else ""))
    add("Match quality", w["match"] * min(scored.score, 95) / 95, f"Rule score {scored.score}")

    strength = history_strength(scored.history)
    if strength:
        add("Historical BOQs", w["history"] * strength, scored.history.summary())
    else:
        add("Historical BOQs", 0, "No verified or approved use for a compatible description")
    if scored.precedent > 0:
        add("Engineer precedent", w["precedent"], "Approved by an engineer for this same BOQ line before")

    margin = sel.margin
    if margin is None:
        add("Distinctness", w["distinct"], "The only compatible candidate")
    else:
        add("Distinctness", w["distinct"] * min(max(margin, 0), DISTINCT_MARGIN) / DISTINCT_MARGIN,
            f"{margin:g} points ahead of the next compatible candidate")
    if sel.source not in ("rule", "mock"):
        if sel.ai_top_pick:
            add("AI agreement", w["ai_agrees"], "The AI chose the rule engine's best-supported candidate")
        else:
            add("AI agreement", 0, "The AI chose a candidate the rules ranked lower")
        if sel.ai_confidence is not None:
            add("AI stated confidence", 0, f"{sel.ai_confidence}% (recorded only; not used in the score)")

    concerns = [f for f in sel.flags if not f.startswith(BENIGN_FLAGS)]
    if concerns:
        add("Unresolved concerns", -w["warning"] * min(len(concerns), 4), "; ".join(concerns[:4]))

    confidence = max(0, min(99, round(sum(f["points"] for f in factors))))

    # ---- what must go to a human, whatever the score ----
    if sel.selection_type == "Inferred":
        reasons.append("Not named in the BOQ line; suggested because similar verified BOQs include it")
    reasons += concerns
    if missing:
        reasons.append("Not verified on the component: " + ", ".join(missing))
    cls = sel.classification
    if cls is not None and (cls.conflict or cls.source == "context"):
        reasons.append(cls.note or "Cost Sheet Type is uncertain")
    if margin is not None and margin <= TIE_MARGIN:
        reasons.append("Another candidate is about as relevant; choose between them")
    if not verified and strength < STRONG_HISTORY and scored.precedent <= 0:
        reasons.append("Neither a verified technical attribute nor strong verified history supports it")
    if sel.ai_review:
        reasons.append(sel.ai_review)
    reasons += line_concerns or []
    if confidence < threshold:
        reasons.append(f"Confidence {confidence}% is below the auto-approval threshold of {threshold}%")
    if add_all:
        # Every component that passed the hard checks is added; what would have sent it to review is
        # kept as a note to check in the final review. A rule score below the floor never got here.
        reasons = [r for r in reasons if not r.startswith("Confidence ")]
        return Assessment(confidence, True, factors, list(dict.fromkeys(r for r in reasons if r)))
    if not enabled:
        reasons.append("Auto-approval is off for this run")
    reasons = list(dict.fromkeys(r for r in reasons if r))
    return Assessment(confidence, enabled and not reasons, factors, reasons)


def assess_line(result, threshold: int, enabled: bool, add_all: bool = False) -> None:
    """Assess every selection of a finalised line in place."""
    line_concerns = []
    if result.scope_note:
        line_concerns.append(result.scope_note)
    kept = []
    floor = get_settings().add_min_confidence
    for s in result.selections:
        a = assess(s, threshold, enabled, line_concerns, add_all)
        s.confidence, s.assessment = a.confidence, a
        if add_all and a.confidence < floor:
            # Too weak to add on its own: an unmatched gap with its closest candidate, not a guess.
            result.unmatched.append(f"{s.scope_label}: no reliable match (closest {s.component.item_no} "
                                    f"{s.component.item_brief}, confidence {a.confidence}%)")
            continue
        kept.append(s)
    result.selections = kept
