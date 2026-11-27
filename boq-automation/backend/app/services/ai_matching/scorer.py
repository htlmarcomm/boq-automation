"""Stage 5 scoring. Technical compatibility decides; text similarity only ranks what survives.

A hard conflict (wrong model, size, material, make, capacity, equipment form or indoor/outdoor
side) removes a candidate whatever its wording. The score is a deterministic heuristic, not a
calibrated probability.

Priority, highest first: exact model, equipment type, material, size, other specifications,
activity, then wording. When the line has no model, model points simply do not apply.
"""
import re
from dataclasses import dataclass, field

from app.services.item_master.normalize import (
    MATERIAL_FAMILIES, NOMINAL_TOLERANCE, Attrs, common_sizes, forms_conflict, model_base,
)
from app.services.item_master.processor import Component

from . import rules as mapping_rules
from .requirements import ScopeItem

MISSING_SIZE = "Item does not state a size"
MISSING_THICKNESS = "Item does not state the required thickness"
CAPACITY_UNSTATED_CAP = 44  # just below engine.MIN_SELECT_SCORE
SIZE_UNSTATED_CAP = 44  # a record of one size for a line that states none: a candidate, never a pick
FUNCTION_BONUS = 22  # the record represents the work a business rule recognised (rules.py)
PRECEDENT_BONUS = 12
HISTORY_BONUS = 24  # verified historical / approved use for a similar, compatible description
STRONG_HISTORY = 0.75  # history strength at which verified practice decides among compatible items
# Words that mark an item as equipment, whose price follows its stated capacity.
EQUIPMENT_WORDS = {"UNIT", "AHU", "FCU", "ODU", "IDU", "CHILLER", "FAN", "PUMP", "DUCTABLE", "CASSETTE",
                   "HIWALL", "VRV", "TOWER", "COMPRESSOR", "CONDENSER", "BLOWER", "DEHUMIDIFIER", "HRV",
                   "ERV", "SPLIT", "PACKAGE", "PACKAGED"}
# What a unit type means in words, so "DAIKIN FXFSQ50ARV16 IDU UNIT" reads as a 4-way cassette.
FORM_WORDS = {"CASSETTE_4WAY": {"CASSETTE", "WAY"}, "CASSETTE_2WAY": {"CASSETTE", "WAY"},
              "CASSETTE_1WAY": {"CASSETTE", "WAY"}, "CASSETTE_CORNER": {"CASSETTE", "CORNER"},
              "CASSETTE": {"CASSETTE"}, "HIWALL": {"HIWALL", "WALL"}, "DUCTABLE": {"DUCTABLE"},
              "TOWER": {"TOWER", "FLOOR", "STANDING"}, "CEILING_SUSPENDED": {"CEILING", "SUSPENDED"}}


@dataclass
class Scored:
    component: Component
    score: int
    reasons: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    model_hit: bool = False  # exact model, or the same model family when the exact one is absent
    model_exact: bool = False
    precedent: int = 0  # +1 approved before for this exact line, -1 marked wrong before
    history: object = None  # knowledge.index.ItemEvidence when verified BOQs used this item for similar lines
    identity_exact: bool = False  # the record's own words are exactly what the line names
    coverage: float = 0.0  # share of the words naming the line's item that the record also names
    functional: str = ""  # the work (business rule) the record was verified to represent

    @property
    def rejected(self) -> bool:
        return bool(self.conflicts)


PIPE_WORDS = {"PIPE", "TUBE", "TUBING"}
# Parts that are bought and priced apart from the pipe they join or hold.
FITTING_WORDS = {"TEE", "ELBOW", "BEND", "REDUCER", "FLANGE", "COUPLING", "COUPLER", "UNION", "NIPPLE", "SOCKET",
                 "CAP", "PLUG", "VALVE", "CLAMP", "SUPPORT", "SLEEVE", "HANGER", "FITTING", "WYE", "CROSS"}
# Materials sold by size: a record of one size is a guess for a line that states none.
SIZE_GRADED = PIPE_WORDS | {"DUCT", "CABLE", "INSULATION"}
NEGATED_RE = re.compile(r"\bNON[\s-]?([A-Z]{4,})\b")


def _close(a: float, b: float, tol: float = 0.05) -> bool:
    return abs(a - b) <= tol * max(a, b)


def _same_family(a: set[str], b: set[str]) -> bool:
    return any(a & f and b & f for f in MATERIAL_FAMILIES)


# Items that serve equipment without being it: they carry no capacity of their own ("MS STAND - VRV").
ACCESSORY_WORDS = {"STAND", "STANDS", "FRAME", "BRACKET", "SUPPORT", "SUPPORTS", "CHARGING", "COATING", "SLEEVE",
                   "SLEEVES", "PAINTING", "ANTI", "TESTING", "LEAK", "VACUUMING", "NITROGEN", "CANVAS", "CANVASS"}


def is_equipment(c: Component) -> bool:
    a = c.attrs
    if c.token_set & ACCESSORY_WORDS and not (a.models or a.capacity):
        return False
    return bool(a.models or a.forms or a.sides or a.capacity or (c.token_set & EQUIPMENT_WORDS))


def family_match(required: set[str], offered: set[str]) -> set[str]:
    """Offered models of the family a BOQ names by its base only: "FXFSQ50" (as BOQs often
    write it) is FXFSQ50ARV16. A full model with another series suffix (FXKQ40ARV16 vs
    FXKQ40VE) is a different product and price, and is never matched this way."""
    hits = set()
    for r in required:
        if model_base(r) != r:
            continue
        hits |= {o for o in offered if model_base(o) == r}
    return hits


def identity_tokens(c: Component) -> set[str]:
    """What the record is, in words: model numbers and makes are checked separately, and a
    unit type known only from the model number is spelled out."""
    a = c.attrs
    skip = {m for m in a.models} | a.brands
    own = {t for t in c.token_set if not t[0].isdigit() and t not in skip}
    for f in a.forms:
        own |= FORM_WORDS.get(f, set())
    return own | a.sides


def history_strength(ev) -> float:
    """0..1: how closely and how consistently verified BOQs used this item for such a line."""
    if ev is None:
        return 0.0
    return ev.best_similarity * min(1.0, 0.4 + ev.support)


def score_candidate(item: ScopeItem, req: Attrs, c: Component, sim: float, precedent: int = 0,
                    history=None) -> Scored:
    out = Scored(c, 0, precedent=precedent, history=history)
    has = c.attrs
    points = 0.0
    capacity_unstated = False

    if precedent < 0:
        out.conflicts.append("An engineer marked this wrong for this same BOQ line before")

    # Supply and installation must not be crossed, whatever the Cost Sheet Type says.
    if item.activity == "supply" and c.install_like:
        out.conflicts.append("Worded as installation but searched as supply")
    # A record that is supply and installation in one answers only a line that asks for both.
    if c.combined and not item.combined:
        out.conflicts.append(f"Covers supply and installation together; this is the {item.activity} part only")
    elif item.combined and not c.combined:
        out.conflicts.append("Not a combined supply-and-installation record")
    if c.work and not (item.rules and mapping_rules.asks_for_work(item.rules, c.canon_brief)):
        # A dismantling or lifting & shifting record is that work, whatever else it names.
        out.conflicts.append(f"{c.work.replace('_', ' ').title()} work; the line does not ask for it")
    if item.rules:
        rule_conflicts = mapping_rules.candidate_conflicts(item.rules, c.canon_brief, item.line_canon)
        out.conflicts += rule_conflicts
        filters = [h.rule.name.lower() for h in item.rules.hits if h.rule.require]
        if filters and not rule_conflicts:
            out.functional = ", ".join(filters)

    exact = bool(req.models & has.models)
    family = set() if exact else family_match(req.models, has.models)
    model_hit = exact or bool(family)
    out.model_hit, out.model_exact = model_hit, exact
    if req.models:
        if exact:
            points += 40
            out.reasons.append(f"Exact model {', '.join(sorted(req.models & has.models))}")
        elif family:
            points += 36
            out.reasons.append(f"Model {', '.join(sorted(family))} (the BOQ gives {', '.join(sorted(req.models))})")
        elif has.models:
            out.conflicts.append(f"Model {', '.join(sorted(has.models))} differs from required "
                                 f"{', '.join(sorted(req.models))}")
        else:
            points -= 20
            out.warnings.append("Required model is not stated on this item")

    # Equipment type and indoor/outdoor side. An exact model outranks a BOQ's loose wording.
    if not model_hit:
        if forms_conflict(req.forms, has.forms):
            out.conflicts.append(f"Equipment type {', '.join(sorted(has.forms))} differs from required "
                                 f"{', '.join(sorted(req.forms))}")
        elif req.forms and has.forms:
            points += 8
            out.reasons.append("Equipment type " + ", ".join(sorted(req.forms & has.forms) or sorted(has.forms)))
        if req.sides and has.sides and not (req.sides & has.sides):
            out.conflicts.append(f"{'/'.join(sorted(has.sides))} item for an {'/'.join(sorted(req.sides))} requirement")
        elif req.sides & has.sides:
            points += 6
            out.reasons.append("Indoor unit" if "IDU" in req.sides & has.sides else "Outdoor unit")

    if req.brands:
        if req.brands & has.brands:
            points += 6
            out.reasons.append(f"Make {', '.join(sorted(req.brands & has.brands))}")
        elif has.brands:
            out.conflicts.append(f"Make {', '.join(sorted(has.brands))} differs from required {', '.join(sorted(req.brands))}")

    if req.refrigerants and has.refrigerants:
        if req.refrigerants & has.refrigerants:
            points += 10
            out.reasons.append(f"Refrigerant {', '.join(sorted(req.refrigerants & has.refrigerants))}")
        else:
            out.conflicts.append(f"Refrigerant {', '.join(sorted(has.refrigerants))} differs from required "
                                 f"{', '.join(sorted(req.refrigerants))}")

    req_mat = req.materials
    if req_mat and has.materials:
        if req_mat & has.materials:
            points += 8
            out.reasons.append(f"Material {', '.join(sorted(req_mat & has.materials))}")
        elif _same_family(req_mat, has.materials):
            points += 2
            out.warnings.append(f"Material {', '.join(sorted(has.materials))} is close to required {', '.join(sorted(req_mat))}")
        else:
            out.conflicts.append(f"Material {', '.join(sorted(has.materials))} differs from required {', '.join(sorted(req_mat))}")

    # Service: refrigerant, drain and water piping are different systems, whatever the wording.
    if req.services and has.service_fit and not (req.services & has.service_fit):
        out.conflicts.append(f"{'/'.join(sorted(has.service_fit)).title()} item for "
                             f"{'/'.join(sorted(req.services)).lower()} piping")
    elif has.services and req.service_fit and not (has.services & req.service_fit):
        out.conflicts.append(f"{'/'.join(sorted(has.services)).title()} item; the BOQ's "
                             f"{'/'.join(sorted(req.materials)) or 'piping'} cannot serve that")
    elif req.services & has.service_fit:
        points += 4
        out.reasons.append(f"{'/'.join(sorted(req.services & has.service_fit)).title()} service")

    # Gas and liquid lines of a refrigerant pair are different pipes.
    if req.roles and has.roles and not (req.roles & has.roles):
        out.conflicts.append(f"{'/'.join(sorted(has.roles)).title()} line for a "
                             f"{'/'.join(sorted(req.roles)).lower()} line requirement")
    elif req.roles & has.roles:
        points += 4
        out.reasons.append(f"{'/'.join(sorted(req.roles & has.roles)).title()} line")

    # Diameter is exact: 20 mm is never 25 mm (inch figures match their mm equivalents).
    req_sizes = req.sizes | req.soft_sizes
    has_sizes = has.sizes | has.soft_sizes
    if req_sizes and not model_hit:
        same = common_sizes(req_sizes, has_sizes)
        if same:
            points += 16
            out.reasons.append(f"Size {max(same):g} mm")
            if req.sizes and has.sizes and not common_sizes(has.sizes, req_sizes):
                out.warnings.append(f"Also states size {sorted(has.sizes)} not in the BOQ line")
        elif has_sizes:
            out.conflicts.append(f"Size {sorted(has_sizes)} differs from required {sorted(req_sizes)}")
        elif has.dims and req.sizes and not any(common_sizes(req.sizes, d) for d in has.dims):
            # "MS ERW PIPE 50 x 25 MM" states its size as dimensions: none of them is a 500 mm diameter.
            out.conflicts.append(f"Dimensions {sorted(has.dims)} do not include the required size "
                                 f"{sorted(req.sizes)} mm")
        else:
            points -= 4
            out.warnings.append(MISSING_SIZE)

    if req.thickness:
        same = common_sizes(req.thickness, has.thickness)
        if same:
            points += 10
            out.reasons.append(f"Thickness {max(same):g} mm")
        elif has.thickness:
            out.conflicts.append(f"Thickness {sorted(has.thickness)} mm differs from required {sorted(req.thickness)} mm")
        else:
            out.warnings.append(MISSING_THICKNESS)

    if req.dims and has.dims and not (req.dims & has.dims):
        out.conflicts.append(f"Dimensions {sorted(has.dims)} differ from required {sorted(req.dims)}")
    elif req.dims and req.dims & has.dims:
        points += 16
        out.reasons.append("Dimensions match")

    equipment = is_equipment(c)
    capacity_matched = False
    for key, label in (("tr", "TR"), ("hp", "HP"), ("cfm", "CFM"), ("kw", "kW")):
        if key in req.capacity:
            if key in has.capacity:
                want, got = req.capacity[key], has.capacity[key]
                nominal = key == "tr" and (key in has.inferred or key in req.inferred)
                if _close(want, got):
                    points += 16
                    capacity_matched = True
                    out.reasons.append(f"Capacity {got:g} {label}" + (" (from the model number)" if key in has.inferred else ""))
                elif nominal and _close(want, got, NOMINAL_TOLERANCE):
                    # The nearest nominal size scores higher than a farther one.
                    points += 16 * (1 - abs(want - got) / max(want, got) / NOMINAL_TOLERANCE * 0.5)
                    capacity_matched = True
                    out.reasons.append(f"Nominal capacity {got:g} {label} (from the model number) for {want:g} {label}")
                elif not model_hit:
                    out.conflicts.append(f"Capacity {got:g} {label} differs from required {want:g} {label}")
            elif not model_hit and equipment:
                # Gas or piping for a 38 HP system does not state HP; equipment must.
                capacity_unstated = True
                out.warnings.append(f"Item does not state {label}")
    if capacity_matched:
        # "AHU 5100 CFM" for "6 TR, 5,100 CFM": one stated capacity that matches is enough.
        capacity_unstated = False

    if req.sqmm and has.sqmm:
        if req.sqmm & has.sqmm:
            points += 10
            out.reasons.append("Cable size matches")
        else:
            out.conflicts.append(f"Cable size {sorted(has.sqmm)} differs from required {sorted(req.sqmm)}")
    if req.core and has.core:
        if req.core & has.core:
            points += 6
            out.reasons.append(f"{sorted(req.core & has.core)[0]:g} core")
        else:
            out.conflicts.append(f"Core count {sorted(has.core)} differs from required {sorted(req.core)}")
    if req.gauge and has.gauge:
        if req.gauge & has.gauge:
            points += 8
            out.reasons.append(f"Gauge {sorted(req.gauge & has.gauge)[0]}")
        else:
            out.conflicts.append(f"Gauge {sorted(has.gauge)} differs from required {sorted(req.gauge)}")

    # Component identity runs both ways. Engineers pick short master names ("LINEAR GRILLE")
    # for long BOQ wording, so the item's own words matter more than the BOQ's word count.
    head = [t for t in item.head_tokens if not t[0].isdigit() and t not in req.models]
    own = identity_tokens(c)

    # A pipe is not its fittings: "MS ERW 500 mm" is never an MS tee or elbow of 500 mm, and an
    # elbow line is never answered by the pipe itself.
    # Only when the line clearly asks for one of them: a heading that lists "pipe, elbow, tee and
    # supports" names both, and engineers map either.
    head_set, own_fit = set(head), own & FITTING_WORDS
    if head_set & PIPE_WORDS and not head_set & FITTING_WORDS and own_fit and "INSULATION" not in own | head_set:
        out.conflicts.append(f"{'/'.join(sorted(own_fit)).title()} is a fitting; the line asks for the pipe")
    elif head_set & FITTING_WORDS and not head_set & PIPE_WORDS and own & PIPE_WORDS and not own_fit             and "INSULATION" not in own | head_set:
        out.conflicts.append(f"Plain pipe; the line asks for {'/'.join(sorted(head_set & FITTING_WORDS)).lower()}")
    # "Non insulated flexible duct" is not "insulated flexible duct", whatever else they share.
    line_text = f"{item.query} {item.line_canon}"
    for word in set(NEGATED_RE.findall(line_text)):
        if re.search(rf"\b{word}\b", c.canon_brief) and not re.search(rf"\bNON[\s-]?{word}\b", c.canon_brief):
            out.conflicts.append(f"{word.title()} item; the line asks for non-{word.lower()}")
    for word in set(NEGATED_RE.findall(c.canon_brief)):
        if re.search(rf"\b{word}\b", line_text) and not re.search(rf"\bNON[\s-]?{word}\b", line_text):
            out.conflicts.append(f"Non-{word.lower()} item; the line asks for {word.lower()}")
    # Insulation is bought apart from the pipe or duct it covers, and the reverse.
    if head_set & (PIPE_WORDS | {"DUCT"}) and "INSULATION" not in head_set and "INSULATION" in own:
        out.conflicts.append("Insulation item; the line asks for the pipe or duct itself")
    elif "INSULATION" in head_set and not head_set & (PIPE_WORDS | {"DUCT"}) and "INSULATION" not in own             and own & (PIPE_WORDS | {"DUCT"}):
        out.conflicts.append("Pipe or duct item; the line asks for its insulation")
    size_unstated = bool(not req_sizes and has.sizes and not model_hit and head_set & SIZE_GRADED
                         and own & SIZE_GRADED)
    if size_unstated:
        out.warnings.append(f"Item is for size {', '.join(f'{x:g}' for x in sorted(has.sizes))} mm; "
                            "the BOQ line states no size")
    if head and own:
        item_cov = len(own & item.line_tokens) / len(own)
        head_cov = len(own & set(head)) / len(set(head))
        identity = 0.65 * item_cov + 0.35 * head_cov
        points += 46 * (identity if not model_hit else max(identity, 0.7))
        if item_cov == 1:
            points += 3
        # The last word of "indoor machine bracket" is the thing; "installation of indoor unit" shares a
        # modifier with it but is not a bracket.
        # A labour record that names only words of the line's item ("INSTALLATION OF BACNET" for a
        # BACnet router) adds nothing the line lacks: it is not a different item that shares a word.
        part_of_item = (c.install_like or c.work) and own <= set(head)
        if len(head) >= 2 and not model_hit and not out.functional and not (part_of_item and head[-1] not in own):
            if head[-1] in own:
                points += 6
            else:
                points -= 6
        # "COLLAR DAMPER" for a FIRE DAMPER line: each side has a qualifier the other lacks, so they
        # are different items that merely share a noun.
        if (own - item.line_tokens) and (set(head) - own) and not model_hit and not out.functional:
            points -= 8
        named = sorted(own & set(head))
        out.identity_exact = own == set(head)
        out.coverage = head_cov
        if named:
            out.reasons.append("Names " + ", ".join(w.title() for w in named[:5]))
        elif not model_hit and not out.functional:
            points -= 20
    elif not head and equipment and capacity_matched:
        # A bare specification ("3 TR, 1200 cfm") with no heading to name the item: the matching
        # capacity is the only identity there is, so the item is neither credited nor penalised.
        points += 23
        out.warnings.append("The BOQ line does not name the item; matched on capacity only")
    if out.functional:
        # "Loading / unloading" shares no word with "LIFTING & SHIFTING", yet it is that work.
        points += FUNCTION_BONUS
        out.reasons.append(f"Represents the line's work: {out.functional}")
    if item.activity == "installation" and not c.install_like:
        points -= 15  # validator.component_flags raises the review flag for this
    points += 24 * min(sim * 1.6, 1.0)

    # One word is generic only when nothing else pins the record down: "OUTDOOR UNIT 12 HP" states its
    # capacity, and "INSTALLATION OF BACNET" is the labour for exactly the item the line names.
    pinned = bool(has.capacity or has.sizes or has.dims or has.gauge or has.sqmm or has.forms)
    names_line_item = bool(c.token_set) and c.token_set <= set(head)
    if len(c.token_set) <= 1 and not model_hit and not pinned and not (names_line_item and (c.install_like or c.work)):
        points -= 10
        out.warnings.append("Very generic Item Master entry")
    if c.deprecated:
        points -= 25
        out.warnings.append("Marked NA/N-A in the Item Master (retired)")
    if precedent > 0:
        points += PRECEDENT_BONUS
        out.reasons.append("Approved by an engineer for this same BOQ line before")

    strength = history_strength(history)
    if strength:
        points += HISTORY_BONUS * strength
        out.reasons.append(history.summary())
    out.score = max(0, min(99, round(points)))
    if strength >= STRONG_HISTORY and not out.conflicts:
        # Verified practice outranks wording among technically compatible items.
        out.score = max(out.score, min(97, round(70 + 25 * strength)))
    if size_unstated and strength < STRONG_HISTORY:
        # Rule 7 from the other side: the diameter is never guessed for the line.
        out.score = min(out.score, SIZE_UNSTATED_CAP)
    if capacity_unstated and (c.work or c.install_like) and item.activity == "installation":
        # Installing (or dismantling, or lifting) a VRF outdoor unit is one labour record whatever the
        # unit's capacity; a record that names the work and the unit type but no capacity stays a normal
        # choice. A record that states the matching capacity still ranks above it.
        out.score = max(0, out.score - 4)
    elif capacity_unstated and strength < STRONG_HISTORY:
        # Price follows capacity, so a capacity-less record stays a candidate an engineer can
        # pick but is never auto-selected for a line that states one.
        out.score = min(out.score, CAPACITY_UNSTATED_CAP)
    return out
