"""Read the Item Master and build searchable component records."""
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

import pandas as pd

from app.services.excel_processor.workbook import ITEM_MASTER_REQUIRED, WorkbookError, open_values

from app.services.ai_matching import rules

from .normalize import Attrs, canon, extract_attrs, infer_from_models, is_deprecated, looks_like_installation, tokens


@dataclass
class Component:
    item_no: str
    item_brief: str
    cost_sheet_type: str  # "" when blank in the master; such items are never auto-selected
    uom: str
    cost: float
    family: str = ""
    description: str = ""
    raw: dict = field(default_factory=dict)  # the original record: the source of truth
    attrs: Attrs = field(default_factory=Attrs)
    canon_brief: str = ""
    token_set: set[str] = field(default_factory=set)
    deprecated: bool = False
    install_like: bool = False
    # Set when verified knowledge gives this record a different Cost Sheet Type than the master.
    master_cost_sheet_type: str | None = None
    # Why this record may never be suggested or used ("" = eligible). Set by exclusions.mark.
    excluded: str = ""
    # Set when the record's own wording contradicts its master Cost Sheet Type and it is filed under
    # the type its function says instead (see contextual_type). Never set over verified knowledge.
    type_note: str = ""
    # Supply and installation in one record ("SITC COLLAR DAMPER"): it answers a line asking for
    # both, never a line asking for one of them.
    combined: bool = False
    # The business rule whose work this record is ("dismantling"): it answers only lines of that work.
    work: str = ""

    @property
    def original_cost_sheet_type(self) -> str:
        """The Item Master's own classification, kept for traceability."""
        return self.cost_sheet_type if self.master_cost_sheet_type is None else self.master_cost_sheet_type

    @property
    def class_name(self) -> str:
        """All 33 mapped rows in the source BOQ follow CO- = Component, IN- = Installation."""
        return "Installation" if self.item_no.upper().startswith("IN-") else "Component"

    @property
    def search_text(self) -> str:
        parts = [self.canon_brief]
        d = canon(self.description)
        if d and d != self.canon_brief and not d.replace(".", "").isdigit():
            parts.append(d)
        return " ".join(parts)


def _clean(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return str(v).strip()


def build_component(raw: dict) -> Component:
    try:
        cost = float(raw.get("Cost") or 0)
    except ValueError:
        cost = 0.0
    brief = _clean(raw.get("Item Brief"))
    c = Component(item_no=_clean(raw.get("Item No")), item_brief=brief,
                  cost_sheet_type=_clean(raw.get("Cost Sheet Type")),
                  uom=_clean(raw.get("QuantityUom")), cost=cost, family=_clean(raw.get("Family")),
                  description=_clean(raw.get("Description")), raw=raw)
    enrich(c)
    return c


def enrich(c: Component) -> None:
    c.canon_brief = canon(c.item_brief)
    c.attrs = extract_attrs(c.item_brief)
    # A short brief may omit the model or form that the Description or Model column states.
    extra = " ".join(v for v in (c.description, c.raw.get("Model", "")) if v)
    if extra:
        more = extract_attrs(extra)
        c.attrs.models |= more.models
        c.attrs.forms |= more.forms
        c.attrs.sides |= more.sides
        c.attrs.brands |= more.brands
        if not re.search(r"\bFOR\b", c.canon_brief):  # "FILTER FOR <model>" is an accessory
            infer_from_models(c.attrs)  # a model found only in the Description / Model column
    if not (c.attrs.sizes or c.attrs.soft_sizes or c.attrs.dims) and re.search(r"\b(?:PIPE|TUBE|DUCT|CABLE)", c.canon_brief):
        # A pipe brief that repeats no diameter ("MS PIPE"): the structured Size column may state it.
        # Only for such items: elsewhere the column holds slot counts and other figures.
        size = _clean(c.raw.get("Size"))
        if re.fullmatch(r"\d+(?:\.\d+)?", size) and float(size) > 0:
            c.attrs.sizes.add(float(size))
        elif size:
            c.attrs.sizes |= extract_attrs(size).sizes
    c.token_set = set(tokens(c.canon_brief))
    c.deprecated = is_deprecated(c.item_brief)
    c.combined = rules.is_combined(c.item_brief)
    c.work = rules.work_rule(c.item_brief)
    # Dismantling or lifting & shifting is labour, whatever the record's wording.
    c.install_like = (looks_like_installation(c.item_brief) or bool(c.work)) and not c.combined


def reclassified(c: Component, cost_sheet_type: str) -> Component:
    """A copy of c filed under another Cost Sheet Type; the master's value is remembered."""
    return replace(c, cost_sheet_type=cost_sheet_type, master_cost_sheet_type=c.original_cost_sheet_type)


# Wording that makes a record installation work: "FIXING CPVC DRAIN PIPE 25 MM", "INSTALLATION OF
# FCU", "LAYING CHARGES". Not "FIXING CLAMP" or "INSTALLATION KIT": those are things one supplies.
# (Canonical text: FIXING and ERECTION already read as INSTALLATION.)
_INSTALL_WORK_RE = re.compile(
    r"^(?:INSTALLATION|LAYING)\b(?!\s+(?:CLAMPS?|KITS?|ACCESSOR\w*|MATERIALS?|HARDWARE|BOLTS?|"
    r"SCREWS?|BRACKETS?|SUPPORTS?|STANDS?|FRAMES?|PLATES?)\b)"
    r"|\b(?:INSTALLATION|LAYING) (?:OF|CHARGES?|WORK|LABOU?R)\b")


def contextual_type(c: Component) -> tuple[str, str] | None:
    """(type, note) when the record's function contradicts its master Cost Sheet Type: installation
    work filed under a supply type is the same group's installation type. None when it agrees."""
    from app.core.cost_sheets import REGISTRY, type_for

    if c.combined:
        return None  # supply and installation in one record stays where the master files it
    found = rules.work_type_for(c.item_brief, c.cost_sheet_type, REGISTRY)
    if found is not None:
        return found
    t = REGISTRY.get(c.cost_sheet_type)
    if t is None or t.activity != "supply" or not _INSTALL_WORK_RE.search(c.canon_brief):
        return None
    target = type_for(t.group, "installation")
    if not target:
        return None
    return target, (f"The Item Master files it as {c.cost_sheet_type}, but it is installation work "
                    f"(\"{c.item_brief}\"); treated as {target} for this mapping. Confirm before approving.")


def contextually_reclassified(c: Component) -> Component:
    found = contextual_type(c)
    if found is None:
        return c
    return replace(reclassified(c, found[0]), type_note=found[1])


def read_item_master(path: str | Path, sheet: str | None = None) -> list[Component]:
    wb = open_values(path)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [str(c).strip() if c is not None else "" for c in next(rows)]
    missing = [c for c in ITEM_MASTER_REQUIRED if c not in header]
    if missing:
        wb.close()
        raise WorkbookError("Item Master is missing columns: " + ", ".join(missing))
    out = []
    for values in rows:
        raw = {h: _clean(v) for h, v in zip(header, values) if h}
        if raw.get("Item No"):
            out.append(build_component(raw))
    wb.close()
    return out


def data_quality(components: list[Component]) -> dict:
    briefs: dict[str, list[Component]] = {}
    for c in components:
        briefs.setdefault(c.canon_brief, []).append(c)
    dup = [v for v in briefs.values() if len(v) > 1]
    conflicting = [v for v in dup if len({x.cost_sheet_type for x in v}) > 1]
    counts: dict[str, int] = {}
    for c in components:
        counts[c.cost_sheet_type or "(blank)"] = counts.get(c.cost_sheet_type or "(blank)", 0) + 1
    return {
        "total": len(components), "by_cost_sheet_type": counts,
        "blank_cost_sheet_type": counts.get("(blank)", 0),
        "duplicate_brief_groups": len(dup), "conflicting_cost_sheet_groups": len(conflicting),
        "deprecated": sum(c.deprecated for c in components),
        "zero_cost": sum(c.cost == 0 for c in components),
        "supply_items_worded_as_installation": sum(
            c.install_like and c.cost_sheet_type.endswith("Supply") for c in components),
    }
