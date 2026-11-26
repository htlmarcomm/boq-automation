"""Business mapping rules: what a BOQ line's work is, when its wording does not say it plainly.

Each rule recognises a kind of work from the parent description ("Dismantling of existing VRV
hi-wall unit", "Loading / unloading", "Copper pipe") and tells the existing pipeline how to look
for it: which activity it is, what wording the Item Master and verified BOQs use for that work
("Installation of dismantling work", "Lifting & shifting"), which records can represent it at all,
and which technical service it implies. Rules never select a component themselves and never
relax a technical check: retrieval, scoring, classification and confidence stay as they are, and
every candidate still has to pass them.

Rules are data. The defaults below can be replaced, disabled or extended without code changes
through MAPPING_RULES_JSON, a JSON list of rule objects; an entry whose "id" matches a default
replaces it, {"id": "...", "enabled": false} switches one off, and any other id adds a rule. All
patterns are regular expressions applied to canonical text (upper case, see normalize.canon:
"dismantle" reads DISMANTLING, "SITC" reads SUPPLY INSTALLATION TESTING COMMISSIONING,
"piping" reads PIPE, "Cu" reads COPPER).
"""
import json
import logging
import re
from dataclasses import dataclass, field, fields
from functools import lru_cache

from app.core.config import get_settings
from app.services.item_master.normalize import canon

from . import logic_doc

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class MappingRule:
    id: str
    name: str
    # The rule applies when the line's own head phrase (before "including / with / along with"
    # clauses) matches `trigger`, and does not match `unless`.
    trigger: str
    unless: str = ""
    # Matched against the line and its section headings: `blocked_by` stops the rule (copper water
    # piping is not refrigerant piping); `confirmed_by` establishes the context. When a rule has
    # `confirmed_by` and it does not match, the rule still applies but `assumed_note` is raised on
    # every component it leads to, so an engineer confirms the assumption.
    blocked_by: str = ""
    confirmed_by: str = ""
    assumed_note: str = ""
    # Activities for a line whose Cost Sheet Type is not stated. `activities` always applies;
    # `default_activities` only when the line's wording names no activity of its own.
    activities: tuple[str, ...] = ()
    default_activities: tuple[str, ...] = ()
    # Extra retrieval wording (Stage 2 functional matching). {object} is what the line names once
    # the rule's own words are removed, {sizes} its diameters. Installation searches are prefixed
    # "INSTALLATION OF " automatically.
    queries: tuple[str, ...] = ()
    # Words the line is taken to name (they count when comparing a record's wording with the line);
    # `implies` also become part of the component noun ("MS ERW 500 mm" asks for a PIPE).
    words: tuple[str, ...] = ()
    implies: tuple[str, ...] = ()
    # Services the work implies, checked by the scorer like any stated service.
    services: tuple[str, ...] = ()
    # Candidate filters: a record must match `require`; one matching `forbid` is rejected unless
    # the line itself matches `forbid_unless_line`.
    require: str = ""
    forbid: str = ""
    forbid_unless_line: str = ""
    # Records whose brief matches `require` are installation work (labour), whatever supply type the
    # Item Master files them under; records filed under a type outside the registry ("Miscellaneous
    # Items") are filed under `work_type`. Both are flagged for an engineer to confirm.
    work: bool = False
    work_type: str = ""
    enabled: bool = True


# Generic wording that names no equipment or system: "SITC of the above", "Supply of equipment".
GENERIC_OBJECT_WORDS = {
    "EQUIPMENT", "EQUIPMENTS", "ITEM", "ITEMS", "MATERIAL", "MATERIALS", "SYSTEM", "SYSTEMS", "WORK",
    "WORKS", "ABOVE", "SAME", "SAID", "MENTIONED", "THE", "ALL", "ACCESSORIES", "ACCESSORY", "LOT", "JOB",
    "SCOPE", "PROJECT", "SITE", "HVAC", "MEP", "COMPLETE", "RELATED", "NECESSARY", "VARIOUS", "OTHER",
    "THESE", "THIS", "THAT", "SPECIFIED", "DESCRIBED", "LISTED", "BELOW", "SPECIFICATION", "SPEC",
    "EXECUTION", "JOB", "PART", "PARTS", "UNIT", "UNITS",
}

_REFRIGERANT_CONTEXT = (r"\bREFRIGERA|\bVRV\b|\bODU\b|\bIDU\b|\bSPLIT\b|\bDX\b|\bACR\b|\bGAS\b|\bLIQUID\b|\bSUCTION\b"
                        r"|\bHIWALL\b|\bCASSETTE\b|\bDUCTABLE\b|\bAIR ?CONDITION|\bHVAC\b|\bR410A\b|\bR32\b|\bR22\b")
_NOT_REFRIGERANT = (r"\bDRAIN\w*|\bCONDENSATE\b|\bWATER\b|\bPLUMB\w*|\bSANITARY\b|\bMEDICAL\b|\bOXYGEN\b|\bLPG\b|\bPNG\b"
                    r"|\bFIRE\b|\bSPRINKLER\b|\bHYDRANT\b|\bCHW\b|\bEARTH\w*|\bCABLE\b|\bWIRE\b|\bBUS ?BAR\b|\bSTRIP\b")

DEFAULT_RULES: tuple[MappingRule, ...] = (
    MappingRule(
        id="dismantling", name="Dismantling work",
        trigger=r"\bDISMANTLING\b|\bDISMENTAL\w*|\bDIS-?MANTLING\b|\bDECOMMISSIONING OF EXISTING\b"
                r"|\bREMOV(?:AL|ING|E) OF (?:THE )?EXISTING\b|\bUNINSTALL\w*",
        # "Dismantling of the old unit and supply of a new one" asks for more than labour.
        unless=r"\bSUPPLY\b",
        activities=("installation",),
        queries=("DISMANTLING WORK", "DISMANTLING {object}", "DISMANTLING OF EXISTING {object}"),
        words=("DISMANTLING", "DISMENTALING", "EXISTING"),
        require=r"\bDISMANTLING\b|\bDISMENTAL",
        # Dismantling and putting back is a different scope from dismantling alone.
        forbid=r"\bRE-?INSTALL\w*|\bREASSEMBL\w*|\bRE-?FIX\w*|\bREFIXING\b|\bRE-?ERECT\w*",
        forbid_unless_line=r"\bRE-?INSTALL\w*|\bREASSEMBL\w*|\bRE-?FIX\w*|\bREFIXING\b|\bRE-?ERECT\w*|\bRELOCAT\w*",
        work=True,
    ),
    MappingRule(
        id="lifting_shifting", name="Loading, unloading, lifting and shifting",
        trigger=r"\b(?:UN)?LOADING\b|\bLIFTING\b|\bSHIFTING\b|\bHOISTING\b|\bHANDLING\b|\bCARTAGE\b"
                r"|\bTRANSPORTATION WITHIN\b|\bTRANSPORTATION OF\b.*\bWITHIN\b",
        # "Supply, loading, unloading ... of MS pipes" is a supply line; handling is incidental to it.
        unless=r"\bSUPPLY\b|\bINSTALLATION\b|\bDISMANTLING\b|\bAIR HANDLING\b|\bAHU\b(?!.*\bSHIFTING\b)",
        activities=("installation",),
        queries=("LIFTING SHIFTING", "LIFTING AND SHIFTING {object}", "SHIFTING", "LOADING UNLOADING",
                 "LOADING UNLOADING CHARGES"),
        words=("LIFTING", "SHIFTING", "LOADING", "UNLOADING", "HANDLING", "HOISTING"),
        # Loading / unloading and lifting / shifting are one family of work; the line's own words choose
        # between them, so a loading line can reach LOADING & UNLOADING records.
        require=r"\bLIFTING\b|\bSHIFTING\b|\bHOISTING\b|\bHANDLING CHARGE|\b(?:UN)?LOADING\b(?!\s+(?:POINT|ASSEMBLY|BAY|DOCK|ARM|PLATFORM|RAMP|PUMP|VALVE))",
        work=True, work_type="Lowside Installation",
    ),
    MappingRule(
        id="refrigerant_copper_pipe", name="Copper refrigerant piping",
        trigger=r"\bCOPPER\b.*\b(?:PIPE|TUBE|TUBING)\b|\b(?:PIPE|TUBE|TUBING)\b.*\bCOPPER\b|\bREFRIGERANT PIPE\b"
                r"|\bACR\b.*\b(?:PIPE|TUBE)\b",
        unless=r"\bCABLE\b|\bWIRE\b|\bEARTH\w*|\bBUS ?BAR\b|\bINSULATION\b(?!.*\b(?:PIPE|TUBE)\b)",
        blocked_by=_NOT_REFRIGERANT,
        confirmed_by=_REFRIGERANT_CONTEXT,
        assumed_note="Copper piping is read as HVAC refrigerant piping; the line does not state its service. "
                     "Confirm it is not water, drain or gas piping.",
        default_activities=("installation",),
        queries=("REFRIGERANT PIPE {sizes}", "COPPER PIPE {sizes}", "REFRIGERANT COPPER PIPE {object} {sizes}"),
        words=("REFRIGERANT", "COPPER", "PIPE", "ACR"),
        services=("REFRIGERANT",),
        require=r"\bPIPE\b|\bTUBE\b|\bTUBING\b",
    ),
    MappingRule(
        id="erw_pipe", name="ERW / seamless pipe",
        trigger=r"\bERW\b|\bSEAMLESS\b|\bHUME\b",
        unless=r"\bPIPE\b|\bTUBE\b|\bFITTING\w*|\bELBOW\b|\bTEE\b|\bBEND\b|\bFLANGE\b|\bREDUCER\b",
        queries=("{object} PIPE {sizes}",),
        words=("PIPE",), implies=("PIPE",),
    ),
)


def _field_names() -> set[str]:
    return {f.name for f in fields(MappingRule)}


def _from_dict(d: dict, base: MappingRule | None = None) -> MappingRule:
    names = _field_names()
    values = {f.name: getattr(base, f.name) for f in fields(MappingRule)} if base else {}
    for k, v in d.items():
        if k in names:
            values[k] = tuple(v) if isinstance(v, list) else v
    values.setdefault("name", values.get("id", "rule"))
    values.setdefault("trigger", "")
    rule = MappingRule(**values)
    for attr in ("trigger", "unless", "blocked_by", "confirmed_by", "require", "forbid", "forbid_unless_line"):
        re.compile(getattr(rule, attr))  # a broken pattern is refused here, not mid-run
    return rule


@lru_cache(maxsize=8)
def _load(raw: str, doc_raw: str = "") -> tuple[MappingRule, ...]:
    rules = {r.id: r for r in DEFAULT_RULES}
    order = [r.id for r in DEFAULT_RULES]
    # Rules the engineers' mapping logic document was translated into (logic_doc.py): added after the
    # built-in ones, never replacing one. A rule that cannot be built is skipped, not the document.
    for d in json.loads(doc_raw) if doc_raw else []:
        try:
            rule = _from_dict(d)
        except (ValueError, TypeError, re.error) as e:
            log.error("mapping logic rule %s skipped: %s", d.get("id") if isinstance(d, dict) else d, e)
            continue
        if rule.id.startswith("doc_") and rule.id not in rules:
            order.append(rule.id)
            rules[rule.id] = rule
    if raw.strip():
        base_rules, base_order = dict(rules), list(order)
        try:
            entries = json.loads(raw)
            for d in entries if isinstance(entries, list) else []:
                if not isinstance(d, dict) or not d.get("id"):
                    continue
                rule = _from_dict(d, rules.get(d["id"]))
                if rule.id not in rules:
                    order.append(rule.id)
                rules[rule.id] = rule
        except (ValueError, TypeError, re.error) as e:
            # A malformed override never stops matching; the rules before it apply and the log says why.
            log.error("MAPPING_RULES_JSON ignored: %s", e)
            rules, order = base_rules, base_order
    return tuple(rules[i] for i in order if rules[i].enabled and rules[i].trigger)


def active_rules() -> tuple[MappingRule, ...]:
    return _load(get_settings().mapping_rules_json, logic_doc.compiled_json())


def signature() -> tuple:
    """Changes when the rules do, so indexes filed under other rules are not reused."""
    return tuple((r.id, r.require, r.work, r.work_type) for r in active_rules())


@dataclass
class RuleHit:
    rule: MappingRule
    assumed: bool = False  # the rule's context was assumed, not stated (raises assumed_note)
    object_text: str = ""  # what the line names, without the rule's own words

    @property
    def id(self) -> str:
        return self.rule.id


@dataclass
class LineRules:
    hits: list[RuleHit] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.hits)

    @property
    def ids(self) -> list[str]:
        return [h.id for h in self.hits]

    def activities(self, stated: list[str]) -> list[str] | None:
        """The activities the work needs, or None to keep what the wording says."""
        for h in self.hits:
            if h.rule.activities:
                return list(h.rule.activities)
            if h.rule.default_activities and not stated:
                return list(h.rule.default_activities)
        return None

    def notes(self) -> list[str]:
        return [h.rule.assumed_note for h in self.hits if h.assumed and h.rule.assumed_note]


def _object(head: str, rule: MappingRule) -> str:
    t = re.split(r"\.\s|\(|\bMANUALLY\b|\bWITH THE HELP\b", head)[0]  # what follows is how, not what
    t = re.sub(rule.trigger, " ", t)
    t = re.sub(r"\b(?:OF|THE|ALL|EXISTING|AND|FOR|CHARGES?|WORKS?|COST|PROVISION|SUPPLY|INSTALLATION|TESTING"
               r"|COMMISSIONING|DIA|DIAMETER)\b|&|(?<![\d.])\d+(?:\.\d+)?\s*MM\b", " ", t)
    return re.sub(r"[\s,/-]+", " ", t).strip()


def find(own_head: str, own: str, context: list[str]) -> LineRules:
    """The rules that apply to a line. Texts are canonical: the line's head phrase, the whole line,
    and its section headings (nearest first)."""
    out = LineRules()
    around = " ".join([own, *context[:2]])
    for rule in active_rules():
        if not re.search(rule.trigger, own_head):
            continue
        if rule.unless and re.search(rule.unless, own_head):
            continue
        if rule.blocked_by and re.search(rule.blocked_by, around):
            continue
        assumed = bool(rule.confirmed_by) and not re.search(rule.confirmed_by, around)
        out.hits.append(RuleHit(rule, assumed, _object(own_head, rule)))
    return out


def candidate_conflicts(rules: LineRules, brief_canon: str, line_canon: str) -> list[str]:
    """Why a record cannot represent the work the rules recognised (empty when it can)."""
    out = []
    for h in rules.hits:
        r = h.rule
        if r.require and not re.search(r.require, brief_canon):
            out.append(f"Not {r.name.lower()}: the line is {r.name.lower()} ({r.id} rule)")
        if r.forbid and re.search(r.forbid, brief_canon) and not (
                r.forbid_unless_line and re.search(r.forbid_unless_line, line_canon)):
            out.append(f"Covers more than the line's {r.name.lower()} ({r.id} rule)")
    return out


def work_type_for(brief: str, cost_sheet_type: str, registry: dict) -> tuple[str, str] | None:
    """(type, note) for a record a rule identifies as installation work filed under a supply type or
    under a type outside the registry. None when the rules say nothing about it."""
    from app.core.cost_sheets import type_for

    text = canon(brief)
    for rule in active_rules():
        if not rule.work or not rule.require or not re.search(rule.require, text):
            continue
        t = registry.get(cost_sheet_type)
        if t is not None:
            if t.activity != "supply":
                return None
            target = type_for(t.group, "installation")
        else:
            target = rule.work_type
        if not target or target == cost_sheet_type:
            return None
        return target, (f"The Item Master files it as {cost_sheet_type or 'blank'}, but it is "
                        f"{rule.name.lower()} (installation work); treated as {target} for this mapping. "
                        "Confirm before approving.")
    return None


def work_rule(brief: str) -> str:
    """The id of the rule whose work (dismantling, lifting & shifting...) the record is, or ""."""
    text = canon(brief)
    return next((r.id for r in active_rules() if r.work and r.require and re.search(r.require, text)), "")


def asks_for_work(rules: LineRules, brief_canon: str) -> bool:
    """Whether a rule the line triggered stands for the work this record is. A rule written by the
    engineers ("hauling means lifting and shifting") reaches the same records as the built-in one."""
    return any(h.rule.work and h.rule.require and re.search(h.rule.require, brief_canon) for h in rules.hits)


def is_work(brief: str) -> bool:
    return bool(work_rule(brief))


# ---------------------------------------------------------------- combined scope (SITC, S & I)

# A record that is supply and installation in one: "SITC COLLAR DAMPER", "SUPPLY & INSTALLATION OF ...".
COMBINED_RECORD_RE = re.compile(r"\bSUPPLY\b[\s,&/]*(?:AND\s+)?INSTALLATION\b|\bS\s*&\s*I\b|\bS/I\b")


def is_combined(brief: str) -> bool:
    return bool(COMBINED_RECORD_RE.search(canon(brief)))


def names_no_object(head_words: list[str]) -> bool:
    """True when the line's component words are all generic ("SITC of equipment", "the above")."""
    return not [w for w in head_words if w not in GENERIC_OBJECT_WORDS and not w[0].isdigit()]
