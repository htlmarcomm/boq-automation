"""Stage 1: turn a sales line and its ancestor sections into a structured requirement.

The line's own text always stays in the main scope item: it is what distinguishes one line
from its neighbours ("2.01 TR FXKQ63ARV16" under a shared heading). Only clause markers
("including", "with", "+") split off further components, and each scope item carries its own
attributes, so a size mentioned for sleeves never becomes a size requirement for the pipe.
"""
import re
from dataclasses import dataclass, field

from app.core.cost_sheets import REGISTRY
from app.services.boq_parser.parser import SalesLine
from app.services.item_master.normalize import Attrs, canon, extract_attrs, tokens

from .rules import names_no_object

CLAUSE_RE = re.compile(
    r"\b(?:ALONG\s*WITH|COMPLETE\s+WITH|COMPLETE\s+IN\s+ALL|INCLUSIVE\s+OF|INCLUDING|INCL\.?|WITH(?!OUT)"
    r"|CONSISTING\s+OF|CONSISTS\s+OF|COMPRISING(?:\s+OF)?|COMPRISES)\b"
    r"|(?<![\d.])\s\+\s(?![\d.])|;")
INCLUDED_RE = re.compile(r"([A-Z][A-Z ]{2,40}?)\s+INCLUDED\b")
SUPPLY_RE = re.compile(r"\bSUPPLY(ING)?\b|\bPROVIDING\b|\bFURNISHING\b|\bPROCUREMENT\b")
# "Providing and fixing", "laying", "erection": how Indian BOQs often say installation.
INSTALL_RE = re.compile(r"\bINSTALL(?:ATION|ING|ED)?\b|\bFIXING\b|\bLAYING\b|\bERECT(?:ION|ING)\b")
# Clause wording that describes workmanship, not a selectable component.
PROCESS_RE = re.compile(
    r"\b(CLAMPS?|SUPPORTS?|HANGERS?|PAINT|PRIMER|COATS?|TESTING|VACCUM\w*|VACUUM\w*|CHARGING|WORKS?|"
    r"LABOU?RS?|HELP|ETC|ACCESSORIES|HARDWARE|CONSUMABLES?|ADHESIVES?|COMPOUNDS?|GLASS CLOTH|CLOTH|SEALANTS?|TAPES?)\b")
# "...shall be properly clamped along with refrigerant piping": a fixing reference, not a component.
FIXING_BEFORE_RE = re.compile(r"\b(CLAMP\w*|SUPPORT\w*|FIXED|ROUTED|LAID|RUN|TIED|SECURED|ALIGNED)\W*$")
ACTIVITY_WORDS = re.compile(r"\b(SUPPLY(ING)?|INSTALL(ATION|ING|ED)?|FIXING|LAYING|ERECT(ION|ING)|TESTING|COMMISSIONING"
                            r"|PROVIDING|FURNISHING|OF|AND)\b|&")
WITHOUT_RE = re.compile(r"\bWITHOUT\b.*?(?=\s-\s|-\s*\d|$)")
# Scope the line itself excludes: "installation of client supplied units", "supply only".
_BY_OTHERS = r"BY (?:THE )?(?:CLIENT|OWNER|OTHERS?|EMPLOYER|CUSTOMER|MAIN CONTRACTOR)"
NO_SUPPLY_RE = re.compile(
    rf"\bSUPPLY\b[^.;,()]{{0,25}}\b{_BY_OTHERS}\b|\bSUPPLIED {_BY_OTHERS}\b|\b(?:CLIENT|OWNER)[- ]SUPPLIED\b"
    r"|\bFREE[- ]ISSUE\b|\b(?:EXCLUDING|EXCLUDES|WITHOUT|EXCEPT) SUPPLY\b|\bSUPPLY (?:IS |SHALL BE )?EXCLUDED\b"
    r"|\bINSTALLATION ONLY\b|\bONLY INSTALLATION\b")
NO_INSTALL_RE = re.compile(
    rf"\bINSTALLATION\b[^.;,()]{{0,25}}\b{_BY_OTHERS}\b|\bSUPPLY ONLY\b|\bONLY SUPPLY\b"
    r"|\b(?:EXCLUDING|EXCLUDES|WITHOUT|EXCEPT) INSTALLATION\b|\bINSTALLATION (?:IS |SHALL BE )?EXCLUDED\b")
SCOPE_NOTE_RE = re.compile(rf"\b{_BY_OTHERS}\b|\b(?:CLIENT|OWNER)[- ]SUPPLIED\b|\bFREE[- ]ISSUE\b")
# Words in a clause that only describe the main item: "with capacity 2.56 TR / 794 CFM",
# "with model no. FXFQ71ARV16, 4 way cassette type". Such a clause is not another component.
# Words of a "with ..." clause that only gives the main item's size ("with 600 mm in length").
DIMENSION_WORDS = {"LENGTH", "LONG", "WIDTH", "WIDE", "HEIGHT", "HIGH", "DEPTH", "DEEP", "DIAMETER", "THICK",
                   "THICKNESS", "OVERALL", "APPROX", "APPROXIMATELY", "MTR", "METER", "METRE", "M"}
SPEC_CLAUSE_WORDS = {
    "CAPACITY", "COOLING", "HEATING", "AIRFLOW", "AIR", "FLOW", "RATED", "NOMINAL", "MODEL", "STATIC",
    "PRESSURE", "ESP", "TSP", "MEDIUM", "HIGH", "LOW", "CASSETTE", "WAY", "HIWALL", "DUCTABLE", "TOWER",
    "CEILING", "SUSPENDED", "MOUNTED", "CONCEALED", "FLOOR", "STANDING", "WALL", "ROUND", "CORNER", "IDU",
    "ODU", "VRV", "DX", "INVERTER", "SPLIT", "UNIT", "HEAT", "PUMP", "DISCHARGE", "TOP", "SIDE", "REFRIGERANT",
    "MMWG", "MMWC", "WC", "PHASE", "VOLT", "RPM", "ROW", "FPI",
}
# Units of a specification: they never name a component.
SPEC_UNIT_WORDS = {"MMWG", "MMWC", "WC", "RPM", "SQM", "ROW", "FPI", "TSP", "ESP", "CKT", "PA", "STATIC"}
# Also location words: a line made of these and figures is a specification of the heading's item.
NOISE_WORDS = SPEC_UNIT_WORDS | {"TOP", "SIDE", "DISCHARGE", "FLOOR", "AREA", "ZONE", "BLOCK", "ROOM", "LEVEL", "WING"}
BULK_UOM_RE = re.compile(r"^(?:R?MTR?S?|RM|RFT|M|LM|RMT|SQM|SQMT|SQFT|SQ|SQRM|KG|KGS|MT)$")
LEADING_SPEC_RE =re.compile(r"^(?:CAPACITY\s*[:\-]?\s*)?\d+(?:[.,]\d+)?\s*(?:TR|HP|CFM|KW|LPS|CMH)\b")
EQUIPMENT_NOUNS = {"UNIT", "AHU", "FCU", "ODU", "IDU", "CHILLER", "FAN", "PUMP", "DUCTABLE", "CASSETTE", "HIWALL",
                   "VRV", "COMPRESSOR", "CONDENSER", "BLOWER", "DEHUMIDIFIER", "HRV", "ERV", "SPLIT", "PACKAGE",
                   "TFA", "FAU", "ECU", "HRW", "PAU", "CSU", "AC", "MACHINE", "TOWER"}


@dataclass
class ScopeItem:
    """One selectable thing a line asks for, for one activity."""
    label: str
    query: str
    activity: str  # supply | installation
    selection_type: str = "Explicit"  # Explicit | Inferred
    head_tokens: list[str] = field(default_factory=list)  # the noun phrase being asked for
    line_tokens: set[str] = field(default_factory=set)  # every word the line and section use
    attrs: Attrs | None = None  # this item's own technical requirements
    is_head: bool = False  # the line's main component (model rules apply to it)
    combined: bool = False  # searches records that are supply and installation in one (SITC)
    rules: object = None  # rules.LineRules recognised for the line, when the item answers them
    line_canon: str = ""  # the line's canonical text, for rule filters that look at it


@dataclass
class Requirement:
    text: str
    specification: str
    context: list[str]
    component: str
    activities: list[str]
    attrs: Attrs
    additional: list[str]
    included: list[str]
    scope_items: list[ScopeItem] = field(default_factory=list)
    head: str = ""  # canonical subject of the line (what its main scope item searches for)
    line_tokens: set[str] = field(default_factory=set)
    stated_activities: list[str] = field(default_factory=list)  # what the wording itself says
    rules: list[str] = field(default_factory=list)  # business rules applied (rules.py ids)
    generic_object: bool = False  # the line names no equipment or system ("SITC of the above")

    def as_dict(self) -> dict:
        out = {
            "component": self.component, "specification": self.specification,
            "activities": self.activities, "additional_requirements": self.additional,
            "included_in_line": self.included, **self.attrs.as_dict(),
        }
        if self.rules:
            out["mapping_rules"] = list(self.rules)
        return out


def strip_activity(text: str) -> str:
    t = NO_INSTALL_RE.sub(" ", NO_SUPPLY_RE.sub(" ", text))
    t = SCOPE_NOTE_RE.sub(" ", t)
    t = ACTIVITY_WORDS.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip(" -,:.")


# Words that say a line is "work" without naming what it is done to ("charges", "works", "labour").
GENERIC_WORK_WORDS = {"CHARGE", "COST", "WORK", "LABOUR", "LABOR", "JOB", "SERVICE", "RATE", "PROVISION",
                      "ARRANGEMENT", "ITEM", "ACTIVITY",
                      # "Full set of MERV 8 filters": the quantity wording, not the item
                      "FULL", "SET", "LOT", "COMPLETE"}
_SPLIT_RE = re.compile(r"\b(?:FOR|OF|TO|FROM|AT|ON)\b")


def split_work_target(text: str) -> tuple[str, str] | None:
    """(work, target) for "MS stand for VRV 18 HP ODU", "Leak testing of 18 HP VRV system",
    "Dismantling charges of existing hi-wall unit": the work or item the line prices, and the equipment it
    serves. Matching looks for the work; the target stays a qualifier (capacity, unit type, refrigerant).
    None when nothing precedes the split word but activity wording ("Supply and installation of cable
    tray"), or when what precedes it only says "charges / works" ("Installation charges of new ODU": the
    equipment is the item)."""
    for m in _SPLIT_RE.finditer(text):
        left = strip_activity(text[:m.start()])
        words = [t for t in tokens(left) if t not in GENERIC_WORK_WORDS and not t[0].isdigit()]
        if words:
            return left, text[m.end():].strip()
    return None


def lead_sentence(text: str) -> str:
    """The first sentence of a long specification paragraph ("Insulated flexible ducts of 100 mm dia. The
    flexible duct shall have an inner core made of ..."): it names the item; the rest says how it is made.
    The whole text still feeds sizes, materials and models. Kept whole when the first sentence is too thin."""
    parts = re.split(r"\.\s+(?=[A-Z])", text, maxsplit=1)
    if len(parts) == 2 and len([t for t in tokens(parts[0]) if len(t) >= 3 and not t[0].isdigit()]) >= 2:
        return parts[0]
    return text


# "As per above item / as per drawings" is how item headings point at a drawing, not a note.
NOTE_RE = re.compile(r"\b(?:SHALL|SHOULD|MUST|TO BE|WILL BE)\b")
# A heading that only describes how the items below are made ("In extruded aluminium construction, powder
# coated. One way / 2 way fixed deflection"): the item itself is named by the heading above it.
DESCRIPTION_OPENING_RE = re.compile(r"^\W*(?:IN\s+(?:EXTRUDED|ALUMINIUM|ALUMINUM|GI|G\s?I|MS|SS|STEEL|COPPER|PVC|CPVC|HDPE)\b"
                                    r"|MADE (?:OF|FROM|OUT OF)\b|CONSTRUCTED\b|CONSTRUCTION\b|FINISH(?:ED)?\b)")
OWN_NOTE_OPENING_RE = re.compile(r"^\W*(?:THE|EACH|ALL|ANY|EVERY|THESE|THIS|IT|THEY)\b")
NOTE_OPENING_RE = re.compile(r"^\W*(?:[A-Z]{1,4}\)\s*)?(?:SUPPLY|SUPPLYING|INSTALLATION|PROVIDING|PROVISION|SITC|DESIGN|"
                             r"FABRICATION|LIFTING|DISMANTLING|TESTING)\b")


def is_note(heading: str) -> bool:
    """A canonical heading that is a specification note ("Ducts shall be fully sealed...") rather
    than the name of the item group below it. A heading that opens with the work is never a note."""
    # Only the first sentence counts: "Drain piping in CPVC with all fittings... The piping shall be
    # insulated..." names its item first and adds its specification after.
    lead = lead_sentence(heading)
    if DESCRIPTION_OPENING_RE.match(lead):
        return True
    return bool(NOTE_RE.search(lead)) and len(tokens(lead)) >= 6 and not NOTE_OPENING_RE.match(lead)


def _is_spec_clause(clause: str) -> bool:
    """True when a "with ..." clause only adds figures or the unit type of the main item."""
    a = extract_attrs(clause)
    words = {t for t in tokens(strip_activity(clause)) if not t[0].isdigit()}
    if (a.sizes or a.soft_sizes or a.dims or a.thickness) and words <= DIMENSION_WORDS:
        # "Aircurtain with 1200 mm length": the length is the size of the air curtain itself.
        return True
    if not (a.capacity or a.models or a.forms or a.sides or a.refrigerants):
        return False
    return not (words - SPEC_CLAUSE_WORDS - a.models - a.brands)


def _fold_specs(head: str, extras: list[tuple[str, str]]) -> tuple[str, list[tuple[str, str]]]:
    """Read the whole line: a clause that only states the capacity, model or unit type of the
    main item ("with capacity 2.56 TR / 794 CFM") belongs to it, not to a second component."""
    specs = [e for _, e in extras if _is_spec_clause(e)]
    if not specs:
        return head, extras
    return " ".join([head, *specs]), [(k, e) for k, e in extras if e not in specs]


def _names_no_component(own_head: str, attrs: Attrs) -> bool:
    """True for "18 HP (Top Discharge) for 5th floor" or "Capacity: 2.6 TR": a specification
    whose subject is the heading above it, even though it carries a few words of its own
    ("Plant Room 15 mm thick" under "Duct acoustical insulation")."""
    # A thickness alone ("Plant Room 15 mm thick") points at the heading; with a gauge or material
    # ("0.63 mm (24 SWG) GSS ducting") the line names its own item.
    thickness_only = bool(attrs.thickness) and not (attrs.gauge or attrs.materials)
    if not (attrs.capacity or attrs.models or attrs.sizes or thickness_only):
        return False
    words = [t for t in head_noun_tokens(strip_activity(own_head)) if not t[0].isdigit()
             and t not in NOISE_WORDS and t not in attrs.models]
    if set(words) & EQUIPMENT_NOUNS or attrs.forms or attrs.sides:
        return False
    if words and attrs.gauge:  # "0.63 mm (24 SWG) GSS ducting": a sheet gauge names its own item
        return False
    # "MS stand for 18 HP VRV ODU", "Gas charging R-410 for 18 HP system": the words before "for"
    # name the component; the capacity belongs to the equipment it serves, not to a heading above.
    before_for = re.split(r"\bFOR\b", strip_activity(own_head), maxsplit=1)
    if len(before_for) == 2:
        named = [t for t in tokens(before_for[0]) if not t[0].isdigit() and t not in NOISE_WORDS
                 and t not in attrs.models and t not in {"HP", "TR", "TON", "TONS", "CFM", "KW", "LPS", "CMH", "NOS", "MM"}]
        if named:
            return False
    # Few words, or a line that opens with its figures ("22 TR, 4717 lps ... - Admin, Auditorium"):
    # what follows the figures says where the item goes, not what it is.
    return len(words) <= 3 or bool(LEADING_SPEC_RE.match(own_head.strip()))


SEPARATE_MARK_RE = re.compile(r"ALONG\s*WITH|\+|;")


def split_clauses_typed(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Head phrase, plus its clauses, each marked:
    'separate'  "along with", "+", ";": another item the line asks for;
    'included'  "with", "including", "complete with": part of the main item and its price.
    Verified BOQs bear this out: every unit-priced line (NOS, SET) worded "complete with /
    including / with ..." carries at most one supply component. Lines sold by length or area
    are the exception (see BULK_UOM_RE in build_requirement)."""
    marks = list(CLAUSE_RE.finditer(text))
    if not marks:
        return text, []
    extras = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        if FIXING_BEFORE_RE.search(text[:m.start()]):
            continue
        kind = "separate" if SEPARATE_MARK_RE.search(m.group(0)) else "included"
        extras.append((kind, text[m.end():end]))
    return text[:marks[0].start()], extras


def split_clauses(text: str) -> tuple[str, list[str]]:
    """Head phrase, plus the 'including / with / +' clauses that may name further components."""
    head, typed = split_clauses_typed(text)
    return head, [c for _, c in typed]


def precedent_key(text: str, context: list[str]) -> str:
    """Identity of a BOQ line for learning from engineers' earlier decisions."""
    return f"{canon(text)}|{canon(context[0]) if context else ''}"


def stated_activities(own: str, context: list[str]) -> list[str]:
    """Activities the wording names, nearest text first; empty when none does."""
    for text in [own, *context]:
        no_supply, no_install = bool(NO_SUPPLY_RE.search(text)), bool(NO_INSTALL_RE.search(text))
        found = []
        if SUPPLY_RE.search(NO_SUPPLY_RE.sub(" ", text)) and not no_supply:
            found.append("supply")
        if (INSTALL_RE.search(NO_INSTALL_RE.sub(" ", text)) or no_supply) and not no_install:
            found.append("installation")
        if not found and no_install:
            found.append("supply")
        if found:
            return found
    return []


def _activities(own: str, context: list[str], cost_sheet_type: str) -> list[str]:
    """Supply and/or installation. A line that states its own Cost Sheet Type (a Sales BOM
    parent row) needs that type's activity only: verified BOQs keep supply and installation on
    separate rows, even when both rows are worded "supply and installation of ...". Otherwise
    from the nearest text that says so, without scope the text excludes ("supply by client",
    "installation by others", "supply only")."""
    stated = REGISTRY.get(cost_sheet_type)
    if stated is not None:
        return [stated.activity]
    own_stated = stated_activities(own, [])
    if own_stated:
        return own_stated
    inherited = stated_activities("", context)
    # A line that names a material or item but no activity under an "Installation works" heading
    # ("Copper pipe with 19mm insulation", "MS stand", "Communication cable") is priced as supplied
    # and installed: the Item Master holds the item itself as a supply record, and has few
    # installation records for it. Both are searched; the engineer sees whichever fits.
    if inherited == ["installation"]:
        return ["supply", "installation"]
    return inherited or ["supply"]


def head_noun_tokens(subject: str) -> list[str]:
    """Words that name the thing: 'CANVAS CONNECTION FOR DUCTABLE MACHINE' is a canvas connection."""
    t = WITHOUT_RE.sub(" ", subject)
    before_for = re.split(r"\bFOR\b", t, maxsplit=1)[0]
    words = tokens(before_for) or tokens(t)
    return [w for w in words if w not in SPEC_UNIT_WORDS]


# Words that only say which dimension a figure is: "1800 x 450 mm wide", "9 mm thk.", "300 x 300 (Neck size)".
SIZE_ONLY_WORDS = DIMENSION_WORDS | {"X", "THK", "HT", "NECK", "SIZE", "DIA", "OD", "ID", "MIN", "MINIMUM", "MAX",
                                     "MAXIMUM", "NOMINAL", "SWG", "GAUGE", "G", "SQ", "L", "W", "H", "D"}


def _is_spec_only(own: str) -> bool:
    """True for lines like '40mm', '11.0 Tr' or '1800 x 450 mm wide' that carry no component words themselves."""
    return not [t for t in tokens(re.sub(r"\d+(\.\d+)?\s*[A-Z]{0,3}\b", " ", own)) if t not in SIZE_ONLY_WORDS]


# Words that make a line's own item a piece of equipment, so a heading's unit type and capacity apply to it.
EQUIPMENT_NOUNS = {"IDU", "ODU", "UNIT", "AHU", "FCU", "CASSETTE", "HIWALL", "DUCTABLE", "TOWER", "CHILLER", "SPLIT",
                   "PACKAGE", "PACKAGED", "CONDENSER", "COMPRESSOR", "HRV", "ERV", "DEHUMIDIFIER"}
OWN_OVERRIDES = ("sizes", "dims", "models", "gauge", "sqmm", "core", "refrigerants", "forms", "sides")


# "Air Qty: 6000 CFM", "Static pressure = 25 mm": a label and a figure, naming no item.
LABEL_VALUE_RE = re.compile(r"^\s*([A-Za-z][A-Za-z .()/&-]{1,34}?)\s*[:=]\s*(\d[^:=]*)$")


def label_value(text: str) -> str:
    """The value of a "Label: 6000 CFM" fragment, else ''."""
    m = LABEL_VALUE_RE.match(text or "")
    label = tokens(canon(m.group(1))) if m else []
    if not m or len(label) > 3 or set(label) & EQUIPMENT_NOUNS:
        return ""
    return m.group(2).strip()


def is_fragment(text: str) -> bool:
    """A line that cannot be matched by itself: only figures, or a label and its figure."""
    if label_value(text):
        return True
    head = strip_activity(split_clauses_typed(canon(text))[0])
    return _is_spec_only(head)


def borrowed_context(line: SalesLine) -> list[str]:
    """For a fragment under no heading, the item it describes: the nearest line above it that
    names something (looking back over other fragments). Shown to the engineer as the line's context."""
    if line.context or not is_fragment(line.row.text):
        return []
    prev, steps = line.previous, 0
    while prev is not None and steps < 4:
        if not is_fragment(prev.row.text):
            return [prev.row.text]
        prev, steps = prev.previous, steps + 1
    return []


def build_requirement(line: SalesLine) -> Requirement:
    own_raw = line.row.text
    value = label_value(own_raw)
    if value:  # "Air Qty: 6000 CFM": only the figure describes the item
        own_raw = value
    own = canon(own_raw)
    borrowed = borrowed_context(line)
    line_context = line.context or borrowed
    ctx = [canon(c) for c in line_context]
    activities = _activities(own, ctx, line.row.cost_sheet_type)
    # The item a line belongs to comes from headings that name it, not from notes between them
    # ("Fan locations shall be to suit the fitout..." above "450 CFM Fan" under "Destratification Fans").
    item_ctx = [c for c in ctx if not is_note(c)] or ctx

    included = [strip_activity(m.group(1)) for m in INCLUDED_RE.finditer(own)]
    cleaned_own = INCLUDED_RE.sub(" ", own)
    own_head, own_extras = _fold_specs(*split_clauses_typed(cleaned_own))
    attrs_own = extract_attrs(own_head)
    # "150 CFM with 10 mm static pressure inline circular fan": the figures are the first clause and the
    # item is named in the clause after "with". The line's own noun beats the heading above it.
    if _is_spec_only(strip_activity(own_head)):
        for kind, extra in own_extras:
            nouns = [t for t in head_noun_tokens(strip_activity(extra)) if not t[0].isdigit() and t not in NOISE_WORDS]
            if nouns and not PROCESS_RE.search(extra):
                own_head = f"{strip_activity(own_head)} {extra}".strip()
                own_extras = [x for x in own_extras if x[1] != extra]
                attrs_own = extract_attrs(own_head)
                break
    lead = lead_sentence(own_head)

    # The nearest section supplies the subject when the line is only a specification ("40mm",
    # "18 HP (Top Discharge)") or a model under an equipment heading ("2.01 TR FXKQ63ARV16").
    spec_only = _is_spec_only(strip_activity(own_head))
    # "SITC of the above", "Supply of equipment": the line names no equipment or system of its own.
    generic = not spec_only and not (attrs_own.models or attrs_own.capacity or attrs_own.sizes or attrs_own.dims)         and names_no_object(head_noun_tokens(strip_activity(own_head)))
    parent = item_ctx[0] if item_ctx else ""
    # "The torque rating of the actuator shall exceed ...", "Each FSD shall be supplied with ...": a
    # specification note priced as its own line. The item is the heading's; the note only qualifies it.
    # Only a line that opens like a note: "Full set of MERV filters ... to be installed after flush out"
    # still names its own item.
    own_note = bool(ctx) and bool(OWN_NOTE_OPENING_RE.match(own_head)) and bool(NOTE_RE.search(lead_sentence(own_head)))
    if own_note:  # the heading right above, even one worded as a specification ("Motorised actuator ... shall")
        parent = ctx[0]
    own_object = not (parent and (spec_only or generic or own_note or attrs_own.models
                                  or _names_no_component(own_head, attrs_own)))
    if not own_object:
        # A long specification paragraph as heading: its first sentence names the item
        # ("Ventilation & exhaust fans. All fans to have TEFC motors ...").
        parent_head, parent_extras = _fold_specs(*split_clauses_typed(lead_sentence(parent)))
        own_part = "" if own_note else strip_activity(own_head)
        head = f"{strip_activity(parent_head)} {own_part}".strip()
        # A heading's accessories ("...; with thermostat") describe the whole group of units
        # below it, not a further component on each capacity line: optional candidates only.
        extras = [("included", e) for _, e in parent_extras] + own_extras
    else:
        head = strip_activity(lead)
        extras = own_extras
        split = split_work_target(lead)
        if split:
            head = split[0]
            # "Charges for duct leak pressure testing for 50 ...": the charges are not the item.
            words = head.split()
            while len(words) > 1 and words[0] in GENERIC_WORK_WORDS | {"CHARGES", "WORKS", "NEW", "FOR", "OF"}:
                words.pop(0)
            head = " ".join(words)
        else:  # "Installation charges of new 18 HP ODU": "charges" and "new" say nothing about the item
            words = [w for w in head.split() if w not in GENERIC_WORK_WORDS | {"CHARGES", "WORKS", "NEW"}]
            if words and len(words) < len(head.split()):
                head = " ".join(words)
    if BULK_UOM_RE.match(re.sub(r"[.\s]", "", (line.row.uom or "").upper())):
        # Piping, ducting, insulation by length or area: "pipe with insulation" is two items
        # (verified BOQs list pipe, fittings and insulation separately); a unit's accessories are not.
        extras = [("separate", e) for _, e in extras]
    extras = [(kind, strip_activity(e)) for kind, e in extras]
    extras = [(kind, e) for kind, e in extras if tokens(e) and not PROCESS_RE.search(e)]
    additional = list(dict.fromkeys(e for kind, e in extras if kind == "separate"))
    # Accessories a "with / including / complete with" clause names are part of the main item's
    # price: listed for the engineer as optional candidates, never added on their own.
    included += [e for kind, e in extras if kind == "included" and e not in included]

    # Head attributes come from head phrases only: the line, then its section headings.
    section_heads = [split_clauses(c)[0] for c in item_ctx[:2]]
    attrs = extract_attrs(" ".join([own_head, *section_heads]))
    if own_object and parent and not set(tokens(own_head)) & EQUIPMENT_NOUNS:
        # "BACnet router" under a "One way Ceiling Cassette Type Indoor Units" heading is a router: the
        # heading's unit type, side, models and capacity describe the units, not this item. Make,
        # material and service still apply to everything under the heading.
        attrs.forms, attrs.sides, attrs.models = set(), set(), set()
        attrs.capacity, attrs.inferred = {}, set()
    for key in OWN_OVERRIDES:  # a line's own figures override anything in its ancestors
        own_value = getattr(attrs_own, key)
        if own_value:
            setattr(attrs, key, set(own_value))
    attrs.capacity.update(attrs_own.capacity)

    req = Requirement(text=line.row.text, specification=own_raw if spec_only else "", context=line_context,
                      component=head.title(), activities=activities, attrs=attrs,
                      additional=additional, included=included, head=head,
                      stated_activities=stated_activities(own, ctx))
    # SITC / supply / installation "of the above" with no heading to say of what: nothing to search for.
    figures = attrs_own.models or attrs_own.capacity or attrs_own.sizes or attrs_own.dims
    req.generic_object = not parent and not figures and (generic or spec_only) \
        and bool(stated_activities(own, []))
    req.line_tokens = set(tokens(WITHOUT_RE.sub(" ", head))) | set(tokens(WITHOUT_RE.sub(" ", own_head)))
    rebuild_scope_items(req)
    return req


def rebuild_scope_items(req: Requirement) -> None:
    """(Re)derive the scope items from the requirement, after its activities changed."""
    req.scope_items = _scope_items(req, req.head, req.additional)
    for item in req.scope_items:
        item.line_tokens = req.line_tokens | set(item.head_tokens)


_PIPE_CONTEXT_RE = re.compile(r"\bPIPE\b|\bTUBE\b|\bGAS\b.*\bLIQUID\b|\bLIQUID\b.*\bGAS\b")
_REFRIGERANT_CONTEXT_RE = re.compile(r"\bREFRIGERA|\bCOPPER\b|\bACR\b|\bVRV\b|\bGAS\b.*\bLIQUID\b|\bLIQUID\b.*\bGAS\b")
_SIZE_TEXT_RE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*(?:MM\b\.?|M\.M\b)?\s*(?:DIA\b\.?|DIAMETER\b|OD\b)?|\bDIA\b\.?")


def _pipe_pair(req: Requirement, head: str) -> list[tuple[str, Attrs, str]] | None:
    """A piping line that states several diameters ("41.3 mm dia 19.1 mm dia" under "Gas Liquid")
    asks for one pipe per diameter: verified BOQs map it to a gas pipe and a liquid pipe. Returns
    (subject, attrs, label) per diameter, or None for an ordinary line."""
    a = req.attrs
    if len(a.sizes) < 2 or a.dims or a.models or a.capacity:
        return None
    around = " ".join(canon(t) for t in [req.text, *req.context[:2]])
    if not _PIPE_CONTEXT_RE.search(around):
        return None
    refrigerant = bool(_REFRIGERANT_CONTEXT_RE.search(around)) and "DRAIN" not in a.services
    paired = refrigerant and len(a.sizes) == 2 and re.search(r"\bGAS\b", around) and re.search(r"\bLIQUID\b", around)
    base = _SIZE_TEXT_RE.sub(" ", re.sub(r"\b(?:GAS|LIQUID)\b", " ", head))
    base = re.sub(r"\s+", " ", base).strip(" -,/")
    if not re.search(r"\bPIPE|\bTUBE", base):
        base = f"{'REFRIGERANT ' if refrigerant else ''}PIPE {base}".strip()
    out = []
    for size in sorted(a.sizes, reverse=True):
        attrs = Attrs.load(a.dump())
        attrs.sizes, attrs.soft_sizes = {size}, set()
        role = ("GAS" if size == max(a.sizes) else "LIQUID") if paired else ""
        if role:
            attrs.roles = {role}
        if refrigerant and not attrs.services:
            attrs.services = attrs.service_fit = {"REFRIGERANT"}
        subject = f"{base} {role} {size:g} MM".replace("  ", " ")
        out.append((subject, attrs, f"{role.title() + ' pipe' if role else 'Pipe'} {size:g} mm"))
    return out


def _scope_items(req: Requirement, head: str, additional: list[str]) -> list[ScopeItem]:
    spec = strip_activity(canon(req.specification)) if req.specification else ""
    items: list[ScopeItem] = []
    pair = _pipe_pair(req, head)
    if pair:
        for subject, attrs, label in pair:
            for activity in req.activities:
                query = f"INSTALLATION OF {subject}" if activity == "installation" else subject
                items.append(ScopeItem(label=label, query=query, activity=activity, selection_type="Explicit",
                                       head_tokens=head_noun_tokens(subject), attrs=attrs, is_head=True))
        subjects = []
    else:
        subjects = [(head, "Explicit", req.attrs, True)]
    for extra in additional:
        text = f"{extra} {spec}".strip() if spec and spec not in extra else extra
        subjects.append((text, "Explicit", extract_attrs(text), False))
    for subject, kind, attrs, is_head in subjects:
        for activity in req.activities:
            query = f"INSTALLATION OF {subject}" if activity == "installation" else subject
            items.append(ScopeItem(label=subject.title(), query=query, activity=activity, selection_type=kind,
                                   head_tokens=head_noun_tokens(subject), attrs=attrs, is_head=is_head))
    for inc in req.included:
        # "Remote Controller Included" / "complete with drain pan" is part of the unit price; real
        # BOQs do not add a child. Listed as a candidate the engineer can still pick.
        text = f"{inc} {spec}".strip() if spec and spec not in inc else inc
        items.append(ScopeItem(label=inc.title(), query=text, activity="supply", selection_type="Inferred",
                               head_tokens=head_noun_tokens(inc), attrs=extract_attrs(text)))
    return items
