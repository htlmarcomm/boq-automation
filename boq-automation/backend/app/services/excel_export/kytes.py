"""Final BOQ in the Kytes Sales BOM format (the sheet the Kytes BOQ Import reads).

The completed BOQ is the source of truth for content, the uploaded workbook for structure: its
Sales BOM sheet, found by its headers (Unique No, ParentUniqueNo, Item Brief, Description, Sales
Item, Cost Sheet Type, Billable Qty, Qty UOM, ClassName, Item No. ...). Nothing here maps, rewrites
or recalculates: it places what the run already holds. Other sheets of the workbook are left as
they are.

Rows, in BOQ order: one root Section (the project), the BOQ's sections and sub-sections, each BOQ
item, and under each item its components (those already in the workbook, then the approved ones).
Unique No, ParentUniqueNo and Internal Ref No. are left empty; the Item Brief cell of each component
row is filled yellow (the rest of the row keeps the template's style).
The workbook package is edited directly (see ooxml.py), so macros, buttons, data validations,
conditional formats and sheet protection are carried over byte for byte. The written file is read
back and checked against the rows before it can be downloaded.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import warnings
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import openpyxl
from lxml import etree
from openpyxl.utils import column_index_from_string, get_column_letter

from app.core.config import get_settings
from app.core.cost_sheets import REGISTRY, type_for
from app.services.boq_parser.categories import same_name
from app.services.boq_parser.layout import ABOVE_HEADER, norm_header, rate_columns
from app.services.boq_parser.parser import CHILD_CLASSES, ParsedBoq, component_class, derive_parent, parse_boq
from app.services.excel_processor.ooxml import (
    CELL_RE, Formula, RawRow, SharedStrings, SheetDoc, StyleSheet, XlsxPackage, add_override_format, cell_styles,
    render_row_body,
)
from app.services.excel_processor.workbook import open_values

warnings.filterwarnings("ignore", module="openpyxl")

COMPONENT_FILL = "FFFFFF00"  # yellow, as on the components the regular export inserts
PARENT_FILL = "FFF8CBAD"  # orange/peach: the Item Brief of every BOQ description (item), mapped or not
SECTION_FILL = "FF92D050"  # light green (Excel standard): the Item Brief of every section / heading (the "super parents")
# Left empty on every row (the user's choice): the order of the rows carries the hierarchy, and Kytes
# numbers the tree itself. The tree is still built here, for the order and the checks.
BLANK_KEYS = ("unique_no", "parent_no", "internal_ref")

SALES_BOM = "Sales BOM"
DATA_CELL = "Data Cell"
EXCEL_CELL_LIMIT = 32767

# Sales BOM columns: (key, header as normalised by _hnorm, required). Found by header, wherever they are.
SB_FIELDS: list[tuple[str, str, bool]] = [
    ("unique_no", "unique no", True), ("parent_no", "parentuniqueno", True), ("cust_ref", "cust ref no", False),
    ("item_brief", "item brief", True), ("description", "description", True), ("sales_item", "sales item", True),
    ("cost_sheet_type", "cost sheet type", True), ("billable_qty", "billable qty", True),
    ("design_qty", "design qty", False), ("non_billable_qty", "non billable qty", False), ("qty", "qty", False),
    ("uom", "qty uom", True), ("cost", "cost", False), ("selling_rate", "selling rate", False),
    ("internal_ref", "internal ref no", False), ("markup", "markup", False), ("markup_value", "markup value", False),
    ("total_cost", "total cost", False), ("total_selling", "total selling price", False),
    ("class_name", "classname", True), ("item_no", "item no", True), ("item_type", "item type", False),
    ("payment_term", "payment term", False),
]
# Where each Sales BOM value comes from, shown with the result.
FIELD_SOURCES = {
    "unique_no": "BOQ hierarchy as a dotted tree (the workbook's Unique No when it already is one)",
    "parent_no": "Unique No of the row above it in the hierarchy",
    "cust_ref": "BOQ serial / Cust Ref No. of the line",
    "item_brief": "Item Brief of the line (its description when it has none); Item Master brief for components",
    "description": "BOQ description exactly as in the workbook (with its specification rows); "
                   "components carry their BOQ item's description",
    "sales_item": "Y for BOQ items, N for sections and components",
    "cost_sheet_type": "Section for headings; the line's Cost Sheet Type; each component's reviewed type",
    "billable_qty": "BOQ quantity as in the workbook; components carry their line's quantity as mapped",
    "design_qty": "Design Qty of the source row (Kytes workbooks), else 0",
    "non_billable_qty": "Non Billable Qty of the source row (Kytes workbooks), else 0",
    "qty": "Template formula (Design + Non Billable)",
    "uom": "Unit as in the workbook, matched to the Kytes UOM list when it is the same unit; SECTION for headings",
    "cost": "Components: the BOQ item's OC rate (OC supply rate on its supply component, OC installation rate "
            "on its installation component, an undivided OC rate on its first component), when the BOQ has one; "
            "else the Item Master cost. 0 on items and sections",
    "selling_rate": "The BOQ item's CC rate (CC supply + CC installation, or an undivided CC rate), when the BOQ "
                    "has one; else the Rate / Selling Rate column of the BOQ, when it has a value; else 0",
    "internal_ref": "Same as Unique No",
    "markup": "Template formula", "markup_value": "Template formula", "total_cost": "Template formula",
    "total_selling": "Template formula",
    "class_name": "Component / Installation, from the Item Master",
    "item_no": "Item No. of the component, from the Item Master",
    "item_type": "Section for headings, Item otherwise (or the source row's own Kytes Item Type)",
    "payment_term": "Payment Term of the source row (Kytes workbooks)",
}
# Kytes' lists (Data Cell of BOQ_IMPORT_REST_PROD_V15), used when the workbook has no Data Cell sheet.
DEFAULT_LISTS = {
    "uom": ["ACRE", "BAR", "BOX", "BTU/HR", "CFM", "CMH", "CMS", "CUM", "EACH", "FOOT", "GPM", "HP", "INCH", "INWC",
            "KCAL/HR", "KG", "KPA", "KW", "LB", "LOT", "LPM", "LPS", "LS", "LTR", "MM", "MMWC", "MT", "MTR", "NOS",
            "PA", "PKT", "PSI", "PT", "RFT", "RMT", "ROLL", "SECTION", "SET", "SQCM", "SQFT", "SQIN", "SQMM", "SQMT",
            "TON", "TR", "UNIT", "WATT"],
    "cost sheet type": ["Highside Supply", "Lowside Supply", "Highside Installation", "Lowside Installation",
                        "Equipment Rentals", "Lifting Shifting", "Scaffolfing Charges", "Power & Fuel", "Housekeeping",
                        "Mathadi", "Stores Fabrication", "Contingency", "Section", "Safety Items",
                        "Miscellaneous Items"],
    "item type": ["Item", "Section", "Overheads", "Variation", "Non-Tender", "Non-Billable"],
}
REMARK_HEADERS = {"remarks", "remark", "notes", "note", "comments", "comment"}

# Spellings of a Kytes UOM, compared without case, spaces or dots. Only the same unit, never a conversion.
UOM_ALIASES = {
    "NO": "NOS", "NUMBER": "NOS", "NUMBERS": "NOS", "NUM": "NOS", "NUMS": "NOS", "EA": "EACH",
    "RM": "RMT", "RMTR": "RMT", "RUNNINGMETER": "RMT", "RUNNINGMETRE": "RMT", "RUNNINGMTR": "RMT",
    "SQM": "SQMT", "SQMTR": "SQMT", "SQMETER": "SQMT", "SQMETRE": "SQMT", "M2": "SQMT",
    "CUMT": "CUM", "M3": "CUM", "CUMTR": "CUM", "KGS": "KG", "LTRS": "LTR", "LITRE": "LTR", "LITER": "LTR",
    "LITRES": "LTR", "LITERS": "LTR", "METER": "MTR", "METRE": "MTR", "METERS": "MTR", "METRES": "MTR",
    "RUNNINGFEET": "RFT", "RUNNINGFOOT": "RFT", "SFT": "SQFT", "LUMPSUM": "LS", "FEET": "FOOT",
}

# What a BOQ writes in the unit column of an item that has none.
NO_UNIT = re.compile(r"^\s*(?:[-–—_.]+|n\s*/?\s*a|nil)\s*$", re.I)

_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class KytesError(Exception):
    """The template or the BOQ cannot be converted; the message says why."""


def _hnorm(value) -> str:
    text = str(value or "").replace("₹", " ").replace("*", " ")
    text = re.sub(r"\(.*?\)", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def _clean(text: str) -> str:
    """Characters XML cannot hold at all; everything else is kept exactly."""
    return _ILLEGAL_XML.sub("", text or "")


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if float(v).is_integer() else float(v)
    try:
        f = float(str(v).replace(",", "").strip())
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


# ---------------------------------------------------------------- template

@dataclass
class Template:
    path: Path
    header_row: int  # Sales BOM header row; data starts below it
    cols: dict[str, str]  # key -> column letter
    headers: dict[str, str]  # column letter -> header exactly as in the workbook
    uoms: list[str]
    cost_sheet_types: list[str]
    item_types: list[str]
    has_macros: bool
    sha256: str
    warnings: list[str] = field(default_factory=list)

    @property
    def first_row(self) -> int:
        return self.header_row + 1


def load_template(path: str | Path) -> Template:
    """Check the workbook has a Kytes Sales BOM sheet and read what the conversion needs."""
    path = Path(path)
    if not path.is_file():
        raise KytesError("The Kytes template file is missing. Upload it again.")
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
    except zipfile.BadZipFile:
        raise KytesError("The Kytes template is not a readable Excel workbook.")
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    except Exception as e:  # noqa: BLE001 - any read failure is a template problem
        raise KytesError(f"The Kytes template cannot be read: {e}")
    warn: list[str] = []
    try:
        if SALES_BOM not in wb.sheetnames:
            raise KytesError(f"The workbook has no '{SALES_BOM}' sheet (sheets: {', '.join(wb.sheetnames)})")
        top = [tuple(r) for r in wb[SALES_BOM].iter_rows(min_row=1, max_row=10, values_only=True)]
        header_row, letters, headers = 0, {}, {}
        for n, row in enumerate(top, start=1):
            found = {}
            for i, h in enumerate(row, start=1):
                if h is not None and str(h).strip():
                    found.setdefault(_hnorm(h), get_column_letter(i))
            if "unique no" in found and "item brief" in found:
                header_row, letters = n, found
                headers = {get_column_letter(i): str(h) for i, h in enumerate(row, start=1)
                           if h is not None and str(h).strip()}
                break
        if not header_row:
            raise KytesError("Sales BOM has no header row with 'Unique No' and 'Item Brief' in its first 10 rows")
        cols = {key: letters[name] for key, name, _req in SB_FIELDS if name in letters}
        absent = [name for key, name, req in SB_FIELDS if req and key not in cols]
        if absent:
            raise KytesError(f"Sales BOM is missing required columns: {', '.join(absent)}")
        lists = {}
        if DATA_CELL in wb.sheetnames:
            dc = wb[DATA_CELL]
            first = next(dc.iter_rows(min_row=1, max_row=1, values_only=True), ())
            for i, h in enumerate(first):
                if h:
                    lists[_hnorm(h)] = [str(r[i]).strip() for r in dc.iter_rows(min_row=2, values_only=True)
                                        if i < len(r) and r[i] is not None and str(r[i]).strip()]
    finally:
        wb.close()
    for need in ("uom", "cost sheet type", "item type"):
        if not lists.get(need):
            lists[need] = DEFAULT_LISTS[need]
    tpl = Template(path, header_row, cols, headers, lists["uom"], lists["cost sheet type"], lists["item type"],
                   "xl/vbaProject.bin" in names, hashlib.sha256(path.read_bytes()).hexdigest(), warn)
    for t in ("Section", "Item"):
        if t not in tpl.item_types:
            tpl.item_types = tpl.item_types + [t]
    return tpl


def match_uom(raw: str, allowed: list[str]) -> tuple[str, bool]:
    """(value to write, is a Kytes UOM). The same unit only: 'Nos.' -> NOS, 'Sets' -> SET.
    Anything else is written as it is and reported."""
    text = (raw or "").strip()
    if not text or NO_UNIT.match(text):
        return "", False
    if text in allowed:
        return text, True
    by_key = {re.sub(r"[\s.]+", "", u).upper(): u for u in allowed}
    key = re.sub(r"[\s.]+", "", text).upper()
    if key in by_key:
        return by_key[key], True
    alias = UOM_ALIASES.get(key)
    if alias and alias in by_key:
        return by_key[alias], True
    if key.endswith("S") and key[:-1] in by_key:  # plural: SETS, LOTS, UNITS, ROLLS
        return by_key[key[:-1]], True
    return text, False


# ---------------------------------------------------------------- rows

@dataclass
class KRow:
    kind: str  # section | item | component
    origin: str  # project | boq | existing | approved | placeholder | category | location (a floor / level group heading)
    text: str  # section text, item description, component description
    ref: str = ""
    parent: int | None = None  # index of the parent row
    parent_ref: str = ""
    client_ref: str = ""
    item_name: str = ""
    work_type: str = ""
    qty: float | int | None = None
    qty_raw: str = ""  # the quantity cell as written, when it is not a number
    item_type: str = ""  # Kytes Item Type; "" = Section for sections, Item otherwise
    design_qty: float | int | None = None  # Sales BOM sources only
    nb_qty: float | int | None = None  # Non Billable Qty, Sales BOM sources only
    uom: str = ""
    uom_written: str = ""
    selling_rate: float | int | None = None
    cost: float | int | None = None
    remarks: str = ""
    item_no: str = ""
    class_name: str = ""
    sb_brief: str = ""  # Sales BOM Item Brief
    sb_description: str = ""  # Sales BOM Description
    payment_term: str = ""
    source_row: int = 0
    source_ref: str = ""  # Unique No in the workbook
    line_row: int = 0  # for components: the sheet row of their BOQ item
    section_name: str = ""
    location: str = ""  # the floor / level group the row is written in ("" = not location-wise)
    category: bool = False  # the heading of a category of a BOQ processed as several worksheets
    side: str = ""  # supply | installation: the Supply or Installation group the row is written in
    rate_supply: float | int | None = None  # the BOQ item's CC supply rate, when the BOQ divides its CC rate
    rate_install: float | int | None = None  # the BOQ item's CC installation rate, likewise
    ph_side: str = ""  # a placeholder component: the Supply / Installation group it belongs to (see placeholders)


@dataclass
class LineData:
    """What the run holds for one BOQ item, read from the database by the caller."""
    row: int
    status: str
    description: str
    uom: str
    quantity: float
    edited: set[str]
    approved: list[dict]  # {item_no, item_brief, cost_sheet_type, class_name, cost}
    pending: int


TYPE_ORDER = ("highside supply", "lowside supply", "highside installation", "lowside installation")


def _type_rank(cost_sheet_type: str) -> int:
    """Order of a component under its BOQ item: high side supply, low side supply, high side
    installation, low side installation; any other type after them (the sort is stable)."""
    t = " ".join((cost_sheet_type or "").lower().split())
    return TYPE_ORDER.index(t) if t in TYPE_ORDER else len(TYPE_ORDER)


def _order_items_by_type(rows: list[KRow]) -> None:
    """Within a heading, run of consecutive BOQ items (each with its components) is put in the order
    Highside Supply, Lowside Supply, Highside Installation, Lowside Installation. An item ranks by its
    best-ranked component (its own Cost Sheet Type when it has none); the sort is stable, headings
    never move and no item leaves its heading. Rows are modified in place."""
    n = len(rows)
    blocks: list[tuple[int, int]] = []  # (start, end) of each item with its components
    i = 0
    while i < n:
        j = i + 1
        if rows[i].kind == "item":
            while j < n and rows[j].kind == "component" and rows[j].parent == i:
                j += 1
        blocks.append((i, j))
        i = j

    def rank(b: tuple[int, int]) -> int:
        comps = [_type_rank(r.work_type) for r in rows[b[0] + 1:b[1]]]
        return min(comps) if comps else _type_rank(rows[b[0]].work_type)

    order: list[tuple[int, int]] = []
    k = 0
    while k < len(blocks):
        if rows[blocks[k][0]].kind != "item":
            order.append(blocks[k])
            k += 1
            continue
        run = [blocks[k]]
        k += 1
        while k < len(blocks) and rows[blocks[k][0]].kind == "item" and rows[blocks[k][0]].parent == rows[run[0][0]].parent:
            run.append(blocks[k])
            k += 1
        order.extend(sorted(run, key=rank))
    new_index = {}
    for s, e in order:
        for old in range(s, e):
            new_index[old] = len(new_index)
    old_rows = list(rows)
    rows[:] = [dataclasses.replace(old_rows[old], parent=None if old_rows[old].parent is None
                                   else new_index[old_rows[old].parent])
               for s, e in order for old in range(s, e)]


def _extra_cells(path: str | Path, sheet: str, header_row: int, layout: dict | None) -> dict[int, dict]:
    """Per sheet row: rate, remarks, payment term, OC / CC supply rates, when the BOQ has those columns."""
    first = max(1, header_row - ABOVE_HEADER)
    wb = open_values(path)
    try:
        ws = wb[sheet]
        near = list(ws.iter_rows(min_row=first, values_only=True))
    finally:
        wb.close()
    rows = near[header_row - first:]
    if not rows:
        return {}
    heads = [norm_header(h) for h in rows[0]]
    cols = {}
    for i, h in enumerate(heads):
        if h in REMARK_HEADERS:
            cols.setdefault("remarks", i)
        if h == "payment term":
            cols.setdefault("payment_term", i)
        if h == "selling rate":
            cols.setdefault("rate", i)
        if h in ("item type", "design qty", "non billable qty"):
            cols.setdefault(h.replace(" ", "_"), i)
    if layout and layout.get("format") == "generic" and (layout.get("columns") or {}).get("rate") is not None:
        cols["rate"] = int(layout["columns"]["rate"])
    # OC / CC rates of internal costing BOQs (supply / installation / overall), however worded.
    cols.update(rate_columns(near[:header_row - first + 2], header_row - first))
    out = {}
    for n, values in enumerate(rows[1:], start=header_row + 1):
        d = {k: values[i] if i < len(values) else None for k, i in cols.items()}
        if any(v not in (None, "") for v in d.values()):
            out[n] = d
    return out


def _is_supply(cost_sheet_type: str) -> bool:
    """A Supply Cost Sheet Type (Highside Supply, Lowside Supply ...)."""
    t = (cost_sheet_type or "").strip()
    return REGISTRY[t].activity == "supply" if t in REGISTRY else "supply" in t.lower()


def _is_installation(cost_sheet_type: str, class_name: str = "") -> bool:
    """An Installation Cost Sheet Type, or an Installation component when it has no type."""
    t = (cost_sheet_type or "").strip()
    if t in REGISTRY:
        return REGISTRY[t].activity == "installation"
    return "install" in t.lower() or (not t and class_name == "Installation")


def _usable_type(value: str) -> str:
    t = (value or "").strip()
    return "" if t.lower() == "section" else t


def _non_billable_types(parsed: ParsedBoq, lines: dict[int, "LineData"]) -> dict[int, str]:
    """Cost Sheet Type of every non-billable row (sheet row -> type, "" when nothing says).

    A non-billable row takes the type of what it belongs to: its own when the BOQ states one, else
    that of the BASIC items and main item above it (the type of their components, high side supply
    first), else of the same description mapped elsewhere in the BOQ, else of a heading above it."""
    by_row = {x.row: x for x in parsed.rows}
    items = {l.row.row: l for l in parsed.lines}

    def key(row: int) -> str:
        return " ".join(by_row[row].text.lower().split())

    def of_items(*rows: int) -> str:
        """The leading type of these BOQ items' components, else the type the BOQ gives one of them."""
        found = [items[r] for r in rows if r in items]
        types = [c.cost_sheet_type for line in found for c in line.children]
        types += [m["cost_sheet_type"] for line in found if line.row.row in lines for m in lines[line.row.row].approved]
        types = [t for t in map(_usable_type, types) if t]
        if types:
            return min(types, key=_type_rank)
        return next((t for line in found if (t := _usable_type(line.row.cost_sheet_type))), "")

    alike: dict[str, str] = {}
    for r, line in items.items():
        if not line.row.non_billable and (t := of_items(r)):
            alike.setdefault(key(r), t)

    out: dict[int, str] = {}
    for x in parsed.rows:
        if not x.non_billable:
            continue
        owners = [r for r in x.nb_owners if r in items]
        found = _usable_type(x.cost_sheet_type)
        found = found or of_items(*owners)
        found = found or next((alike[key(r)] for r in owners if key(r) in alike), "")
        cur, seen = x, set()
        while not found and cur.parent_row in by_row and cur.parent_row not in seen:
            seen.add(cur.parent_row)
            cur = by_row[cur.parent_row]
            found = _usable_type(cur.cost_sheet_type)
        out[x.row] = found
    return out


FLOOR_MODES = ("separate", "combined")


def build_rows(parsed: ParsedBoq, source: str | Path, lines: dict[int, LineData], project_name: str,
               master: dict, tpl: Template, floors: str = "separate") -> tuple[list[KRow], dict]:
    """The final BOQ as ordered rows. Returns (rows, info) where info holds problems and facts.

    floors: what the client wants when the BOQ gives quantities per floor / level / block
    (boq_parser/locations.py). "separate" (the default) writes one group per floor with that floor's
    quantities; "combined" writes each item once, in its own section, with its total quantity (all floors
    together), exactly as an item of a BOQ without floors."""
    if floors not in FLOOR_MODES:
        raise KytesError(f"Unknown floor option '{floors}': choose {' or '.join(FLOOR_MODES)}")
    errors: list[str] = []
    warnings_: list[str] = []
    generic = (parsed.layout or {}).get("format") == "generic"
    extra = _extra_cells(source, parsed.sheet, parsed.header_row, parsed.layout)
    line_rows = {l.row.row: l for l in parsed.lines}
    # Floor / level / block / zone quantities of a client BOQ, read by the parser over the whole sheet
    # (boq_parser/locations.py). Items that have them are grouped by location after everything else.
    found_plan = parsed.locations if generic else None
    plan = found_plan if floors == "separate" else None
    split_lines: list[int] = []
    for r in lines:
        if r not in line_rows:
            errors.append(f"Row {r} of the run is no longer a BOQ item in the workbook (was the layout changed?)")
    for r in line_rows:
        if r not in lines:
            errors.append(f"BOQ item at row {r} has no record in this run")

    rows: list[KRow] = []
    index_of: dict[int, int] = {}  # sheet row -> index in rows
    by_no: dict[str, int] = {}
    for x in parsed.rows:
        by_no.setdefault(x.unique_no, x.row)
    attached = {c.row for l in parsed.lines for c in l.children}
    source_rows = {x.row: x for x in parsed.rows}

    def kept_parent(x) -> int | None:
        """Index of the nearest ancestor that is written: a heading or BOQ item, never a component."""
        if generic:
            return index_of.get(x.parent_row) if x.parent_row else None
        seen, cur = set(), x
        while cur.parent_no and cur.parent_no in by_no and by_no[cur.parent_no] not in seen:
            r = by_no[cur.parent_no]
            seen.add(r)
            if r in index_of:
                if r != by_no[x.parent_no]:
                    warnings_.append(f"BOQ row {x.row}: its parent row {by_no[x.parent_no]} is a component; "
                                     f"placed under row {r}")
                return index_of[r]
            cur = source_rows[r]
        return None

    def remarks_of(r: int) -> str:
        v = (extra.get(r) or {}).get("remarks")
        return _clean(str(v).strip()) if v not in (None, "") else ""

    def oc_cc(r: int, key: str):
        """An OC / CC rate of a BOQ item (layout.RATE_KEYS), when it is above 0."""
        v = _num((extra.get(r) or {}).get(key))
        return v if v and v > 0 else None

    def rate_of(r: int):
        """Selling Rate of a BOQ item: its CC rate (supply + installation, else the undivided CC rate),
        else its Rate column."""
        parts = [v for v in (oc_cc(r, "cc_supply"), oc_cc(r, "cc_install")) if v]
        if parts:
            return sum(parts)
        if (cc := oc_cc(r, "cc_total")) is not None:
            return cc
        v = _num((extra.get(r) or {}).get("rate"))
        return v if v else None

    oc_notes: dict[str, list[int]] = {"unplaced": [], "shared": [], "undivided": []}

    def apply_oc(kids: list[KRow], r: int) -> None:
        """The item's own cost (OC) as the Cost of its components. OC supply rate -> its supply component,
        OC installation rate -> its installation component; an undivided OC rate -> its first component
        (a supply one first). Each rate is written once, on the first component of its kind, and the
        others of that kind get 0, so Total Cost is the OC amount and never counted twice. Components
        with no OC rate of their kind keep their Item Master cost."""
        if not kids:
            return
        supply_oc, install_oc, total_oc = oc_cc(r, "oc_supply"), oc_cc(r, "oc_install"), oc_cc(r, "oc_total")
        if supply_oc is None and install_oc is None and total_oc is None:
            return
        supply = [k for k in kids if _is_supply(k.work_type)]
        install = [k for k in kids if _is_installation(k.work_type, k.class_name)]

        def place(group: list[KRow], value) -> None:
            if value is None:
                return
            if not group:
                oc_notes["unplaced"].append(r)
                return
            group[0].cost = value
            for k in group[1:]:
                k.cost = 0
            if len(group) > 1:
                oc_notes["shared"].append(r)

        if supply_oc is not None or install_oc is not None:
            place(supply, supply_oc)
            place(install, install_oc)
            return
        ordered = supply + [k for k in kids if k not in supply]
        place(ordered, total_oc)
        if supply and len(ordered) > len(supply):
            oc_notes["undivided"].append(r)

    def source_item_type(r: int) -> str:
        t = str((extra.get(r) or {}).get("item_type") or "").strip()
        if t and t not in tpl.item_types:
            warnings_.append(f"BOQ row {r}: Item Type '{t}' is not in the Kytes list; written as Item")
            return ""
        return t

    def existing_component(c, parent_index: int, line_row: int, item: KRow | None) -> KRow:
        """A component already in the workbook, as it is."""
        if generic:
            qty, uom = item.qty, item.uom
        else:
            qty, uom = (_num(c.billable_qty) if c.qty_state in ("valid", "zero") else None), c.uom
        no = c.item_no
        if no and no not in master:
            warnings_.append(f"BOQ row {c.row}: component {no} is not in the Item Master; kept as in the BOQ")
        e = extra.get(c.row) or {}
        return KRow("component", "existing", _clean(c.item_brief or c.description), parent=parent_index,
                    item_name=_clean(c.item_brief or c.description), work_type=c.cost_sheet_type,
                    qty=qty, uom=uom, cost=c.cost or 0, item_no=no,
                    class_name=c.class_name if c.class_name in CHILD_CLASSES else component_class(no),
                    sb_brief=_clean(c.item_brief or c.description),
                    # Under a BOQ item: the item's description, exactly, never the component's own.
                    sb_description=item.text if item is not None
                    else (_clean(c.description) if not generic and c.description else _clean(c.item_brief)),
                    item_type="" if generic else source_item_type(c.row),
                    design_qty=None if generic else _num(e.get("design_qty")),
                    nb_qty=None if generic else _num(e.get("non_billable_qty")),
                    source_row=c.row, source_ref=c.unique_no, line_row=line_row)

    ph_notes: dict[str, list[int]] = {"rows": [], "with_oc": []}

    def placeholders(line, item_index: int, item: KRow) -> list[KRow]:
        """Space for the component(s) of a BOQ item that has none mapped, for the user to fill in later.

        Only a BOQ item that has a quantity and a rate (its CC / Rate column, or an OC rate) gets it: one
        empty component row, in yellow like any component, with the item's description, quantity and unit,
        and no Item No. or Cost Sheet Type. The item's OC rate is its Cost, as for any component: OC
        supply rate on a Supply row, OC installation rate on an Installation row (so when the BOQ has
        both, there is one row of each); an undivided OC rate on the first row, a Supply one. With no OC
        rate the Cost is 0. A cost build-up row (part_of, never mapped by design), a non-billable row and a
        BOQ of the Kytes Sales BOM format get none."""
        r, x = line.row.row, line.row
        if not generic or getattr(x, "part_of", 0) or getattr(x, "non_billable", ""):
            return []
        if not isinstance(item.qty, (int, float)) or item.qty <= 0:
            return []
        s_oc, i_oc, t_oc = oc_cc(r, "oc_supply"), oc_cc(r, "oc_install"), oc_cc(r, "oc_total")
        if not (item.selling_rate or s_oc or i_oc or t_oc):
            return []
        if s_oc is not None or i_oc is not None:
            plan_ = [(s, c) for s, c in (("supply", s_oc), ("installation", i_oc)) if c is not None]
        else:
            sides = [s for s, c in (("supply", item.rate_supply), ("installation", item.rate_install)) if c]
            plan_ = [(s, t_oc if n == 0 else None) for n, s in enumerate(sides or ["supply"])]
        out = [KRow("component", "placeholder", "", parent=item_index, work_type="", qty=item.qty, uom=item.uom,
                    cost=round(c, 6) if c else 0, sb_description=item.text, line_row=r, ph_side=s)
               for s, c in plan_]
        ph_notes["rows"].append(r)
        if any(c for _, c in plan_):
            ph_notes["with_oc"].append(r)
        return out

    def add_line_components(line, item_index: int, data: LineData | None, item: KRow) -> None:
        seen = set()
        kids: list[KRow] = []
        for c in line.children:
            kids.append(existing_component(c, item_index, line.row.row, item))
            seen.add(c.item_no)
        for m in (data.approved if data else []):
            if m["item_no"] in seen:
                errors.append(f"Row {line.row.row}: component {m['item_no']} appears twice under the same BOQ item")
                continue
            seen.add(m["item_no"])
            kids.append(KRow("component", "approved", _clean(m["item_brief"]), parent=item_index,
                             item_name=_clean(m["item_brief"]), work_type=m["cost_sheet_type"], qty=item.qty,
                             uom=item.uom, cost=m["cost"] if m["cost"] and m["cost"] > 0 else 0,
                             item_no=m["item_no"], class_name=m["class_name"], sb_brief=_clean(m["item_brief"]),
                             sb_description=item.text, line_row=line.row.row))
        kids.sort(key=lambda k: _type_rank(k.work_type))
        if not kids:
            kids = placeholders(line, item_index, item)  # their Cost is the OC rate already
        else:
            apply_oc(kids, line.row.row)
        rows.extend(kids)
        r = line.row.row
        if plan is None:
            return
        if r in plan.quantities and data is not None and "quantity" in data.edited:
            warnings_.append(f"BOQ row {r}: its quantity was edited in review, so its location-wise quantities "
                             "were not used; it stays in its section with the edited total. Review it.")
        elif r in plan.quantities:
            split_lines.append(r)
        elif r in plan.unsplit:
            warnings_.append(f"BOQ row {r}: {plan.unsplit[r]}; it stays in its section with its total quantity, "
                             "not grouped by location. Review it.")

    # Several worksheets processed together: each one's heading (a top-level row named after it) goes
    # under its category's heading, or is that heading when it has the category's name and no other sheet.
    categories = ((parsed.layout or {}).get("categories") or {}) if generic else {}
    sheets_in = {c: list(categories.values()).count(c) for c in categories.values()}
    open_category: tuple[str, int | None] = ("", None)

    def category_of(x) -> tuple[int | None, bool]:
        """(parent index, whether the sheet's own row is the category heading) of a worksheet row."""
        nonlocal open_category
        label = categories[x.description]
        if sheets_in[label] == 1 and same_name(x.description, label):
            return None, True
        if open_category[0] != label:
            open_category = (label, len(rows))
            rows.append(KRow("section", "category", _clean(label), work_type="Section", sb_brief=_clean(label),
                             sb_description=_clean(label), category=True))
        return open_category[1], False

    nb_types = _non_billable_types(parsed, lines)

    for x in parsed.rows:
        line = line_rows.get(x.row) if x.sales_item == "Y" else None
        is_child = (not generic) and (x.class_name in CHILD_CLASSES or x.item_no)
        if is_child:
            if x.row not in attached:  # no BOQ item above it: kept where it is, under its heading
                warnings_.append(f"BOQ row {x.row}: component {x.item_no or x.item_brief} is not under a BOQ item; "
                                 "kept under its section")
                rows.append(existing_component(x, kept_parent(x), 0, None))
            continue  # otherwise written under its BOQ item, with the run's approved components
        parent_index = kept_parent(x)
        if line is None:
            text = _clean(x.description or x.item_brief)
            heads = False
            if not x.parent_row and x.description in categories:
                parent_index, heads = category_of(x)
            k = KRow("section", "boq", text, parent=parent_index, client_ref=x.cust_ref,
                     work_type=nb_types.get(x.row, "Section"), sb_brief=text, sb_description=text, source_row=x.row,
                     item_type="" if generic else source_item_type(x.row),
                     source_ref=x.unique_no, remarks=remarks_of(x.row),
                     payment_term=str((extra.get(x.row) or {}).get("payment_term") or ""), category=heads)
            index_of[x.row] = len(rows)
            rows.append(k)
            continue
        data = lines.get(x.row)
        edited = data.edited if data else set()
        base = x.description or x.item_brief
        text = data.description if "description" in edited else "\n".join([base, *x.specs]) if x.specs else base
        if "quantity" in edited:
            qty = _num(data.quantity)
        elif x.qty_state in ("valid", "zero"):
            qty = _num(x.billable_qty)
        else:
            qty = None
        uom = data.uom if "uom" in edited else x.uom
        text = _clean(text)
        item = KRow("item", "boq", text, parent=parent_index, client_ref=x.cust_ref,
                    item_name=_clean(x.item_brief) if (not generic and x.item_brief) else text,
                    work_type=nb_types.get(x.row, x.cost_sheet_type), qty=qty, qty_raw=x.qty_raw if qty is None else "", uom=uom, selling_rate=rate_of(x.row),
                    cost=x.cost if not generic and x.cost else 0, remarks=remarks_of(x.row),
                    sb_brief=_clean(x.item_brief) if (not generic and x.item_brief) else text, sb_description=text,
                    payment_term=str((extra.get(x.row) or {}).get("payment_term") or ""),
                    item_type="" if generic else source_item_type(x.row),
                    design_qty=None if generic else _num((extra.get(x.row) or {}).get("design_qty")),
                    nb_qty=None if generic else _num((extra.get(x.row) or {}).get("non_billable_qty")),
                    source_row=x.row, source_ref=x.unique_no,
                    rate_supply=oc_cc(x.row, "cc_supply"), rate_install=oc_cc(x.row, "cc_install"))
        index_of[x.row] = len(rows)
        rows.append(item)
        add_line_components(line, index_of[x.row], data, item)

    def listing(nums: list[int]) -> str:
        return ", ".join(map(str, nums[:12])) + (f" and {len(nums) - 12} more" if len(nums) > 12 else "")
    if ph_notes["rows"]:
        found = sorted(set(ph_notes["rows"]))
        with_oc = len(set(ph_notes["with_oc"]))
        warnings_.append(f"{len(found)} BOQ item(s) have a quantity and a rate but no mapped component: an empty "
                         f"component row (yellow, no Item No. or Cost Sheet Type) is left under each for you to fill in "
                         f"Kytes; {with_oc} of them carry the OC rate as Cost (BOQ rows {listing(found)}). "
                         "Fill or delete these rows before importing.")
    if oc_notes["unplaced"]:
        found = sorted(set(oc_notes["unplaced"]))
        warnings_.append(f"{len(found)} BOQ item(s) have an OC supply or installation rate but no component of that "
                         f"kind to carry it (BOQ rows {listing(found)}); those rates are not in the Cost column")
    if oc_notes["shared"]:
        found = sorted(set(oc_notes["shared"]))
        warnings_.append(f"{len(found)} BOQ item(s) have more than one component of one kind: the OC rate is the Cost "
                         f"of the first, the others are 0 (BOQ rows {listing(found)}). Review them.")
    if oc_notes["undivided"]:
        found = sorted(set(oc_notes["undivided"]))
        warnings_.append(f"{len(found)} BOQ item(s) have one undivided OC rate but supply and installation components: "
                         f"it is the Cost of the supply component, the rest are 0 (BOQ rows {listing(found)}). "
                         "Review them.")

    untyped = sorted(r for r, t in nb_types.items() if not t)
    if untyped:
        listed = ", ".join(map(str, untyped[:12])) + (f" and {len(untyped) - 12} more" if len(untyped) > 12 else "")
        warnings_.append(f"{len(untyped)} non-billable row(s) have no Cost Sheet Type: nothing they belong to has one "
                         f"(BOQ rows {listed}); fill it in Kytes")
    _order_items_by_type(rows)
    if plan is not None and split_lines:
        rows[:] = _by_location(rows, plan.names, {r: plan.quantities[r] for r in split_lines},
                               {x.row: x.breakdown_of for x in parsed.rows if getattr(x, "breakdown_of", 0)})
    split_activity = get_settings().kytes_split_supply_installation
    if split_activity:
        rows[:] = _by_activity(rows, {x.row: x.part_of for x in parsed.rows if getattr(x, "part_of", 0)})
    numbering = _number(rows, project_name, generic, parsed, line_rows)
    for i, r in enumerate(rows):  # the heading each row sits under (a location group is not a heading)
        if r.kind == "section" and r.origin not in ("location", "activity"):
            r.section_name = r.text
            continue
        p = r.parent
        while p is not None and (rows[p].kind != "section" or rows[p].origin in ("location", "activity")):
            p = rows[p].parent
        r.section_name = rows[p].text if p is not None else ""
    uom_changes: dict[tuple[str, str], int] = {}
    unknown_uoms: dict[str, int] = {}
    no_unit: dict[str, int] = {}
    for r in rows:
        if r.kind == "section":
            continue
        written, ok = match_uom(r.uom, tpl.uoms)
        r.uom_written = written
        if ok and written != r.uom:
            uom_changes[(r.uom, written)] = uom_changes.get((r.uom, written), 0) + 1
        elif r.uom and NO_UNIT.match(r.uom):
            no_unit[r.uom] = no_unit.get(r.uom, 0) + 1
        elif r.uom and not ok:
            unknown_uoms[r.uom] = unknown_uoms.get(r.uom, 0) + 1
    floor_names = ([n for k, n in enumerate(found_plan.names) if any(f[k] > 0 for f in found_plan.quantities.values())]
                   if found_plan else [])
    if floors == "combined" and len(floor_names) > 1:
        warnings_.append(f"All floors combined, as chosen: each item is written once with its total quantity "
                         f"({', '.join(floor_names)} together), not grouped by floor.")
    info = {"errors": errors, "warnings": warnings_, "numbering": numbering,
            "activity_split": split_activity, "floors": floors, "floor_names": floor_names,
            "locations": {"names": [n for k, n in enumerate(plan.names)
                                    if any(plan.quantities[r][k] > 0 for r in split_lines)] if plan else [],
                          "source": plan.describe() if plan else "",
                          "items_split": len(split_lines),
                          "items_not_split": sorted(r for r in (plan.unsplit if plan else {}) if r in lines)},
            "uom_changes": [{"from": a, "to": b, "rows": n} for (a, b), n in sorted(uom_changes.items())],
            "unknown_uoms": [{"uom": u, "rows": n} for u, n in sorted(unknown_uoms.items())]}
    return rows, info


def _by_location(rows: list[KRow], names: list[str], figures: dict[int, list[float]],
                 breakdown: dict[int, int] | None = None) -> list[KRow]:
    """Regroup the final BOQ by location.

    First everything that has no location-wise quantities, exactly as it was (its headings, items and
    components, in order). Then one group per location, in the BOQ's own order of locations: every
    item that has a quantity for that location, wherever it sits in the BOQ, under its own headings,
    with that location's quantity and all its mapped components carrying the same quantity. An item
    is repeated only under the locations it has a quantity for; a location no item uses gets no group.
    A BOQ whose rows all sit under one title keeps that title as the single root.

    An item's cost breakdown (breakdown: source row -> source row of its item; its BASIC / NON BILLABLE
    blocks with every row in them, billable or not, see parser.CostBreakdown) goes with the item: right
    after it in each of its locations, its quantities in the item's proportion for that location
    (item 30 Rmt, 10 on a floor: a breakdown row of 30 is 10 there)."""
    split = {i for i, r in enumerate(rows) if r.kind == "item" and r.source_row in figures}
    children: dict[int | None, list[int]] = {}
    for i, r in enumerate(rows):
        children.setdefault(r.parent, []).append(i)
    owner = {i: r.parent for i, r in enumerate(rows) if r.kind == "component"}
    # Breakdown rows of split items: row -> the item's index. A breakdown item's components go with it.
    item_at = {r.source_row: i for i, r in enumerate(rows) if r.kind == "item" and r.source_row}
    of_item: dict[int, int] = {}
    for i, r in enumerate(rows):
        main = item_at.get((breakdown or {}).get(r.source_row or 0, 0))
        if r.kind != "component" and main in split:
            of_item[i] = main
    for i, r in enumerate(rows):
        if r.kind == "component" and owner[i] in of_item:
            of_item[i] = of_item[owner[i]]
    tops: dict[int, list[int]] = {}  # item -> its breakdown rows whose heading is not in the breakdown
    for i, r in enumerate(rows):
        if i in of_item and r.kind != "component" and of_item.get(r.parent) != of_item[i]:
            tops.setdefault(of_item[i], []).append(i)

    memo: dict[tuple[str, int], bool] = {}

    def holds(i: int, test, key: str = "") -> bool:
        """Whether row i or anything under it passes test (cached under key when one is given)."""
        if key and (key, i) in memo:
            return memo[(key, i)]
        got = test(i) or any(holds(c, test, key) for c in children.get(i, []))
        if key:
            memo[(key, i)] = got
        return got

    roots = children.get(None, [])
    title = roots[0] if len(roots) == 1 and rows[roots[0]].kind == "section" else None
    out: list[KRow] = []

    def copy(i: int, parent: int | None, keep, location: str = "", k: int = -1, qty=None) -> None:
        r = rows[i]
        if r.kind == "item" and location:
            qty = figures[r.source_row][k]
        new = dataclasses.replace(r, parent=parent, location=location,
                                  **({"qty": qty} if location and r.kind in ("item", "component") else {}))
        at = len(out)
        out.append(new)
        for c in children.get(i, []):
            if keep(c) and c not in of_item:
                copy(c, at, keep, location, k, qty)
        if r.kind == "item" and location and i in tops:
            total = sum(figures[r.source_row])
            share = qty / total if total else 0
            for t in tops[i]:
                copy_breakdown(t, parent, i, location, share)

    def copy_breakdown(i: int, parent: int | None, main: int, location: str, share: float, qty=None) -> None:
        """A row of an item's breakdown, and the rows under it, into one location of the item."""
        r = rows[i]
        if r.kind == "item":
            qty = round(r.qty * share, 6) if isinstance(r.qty, (int, float)) else r.qty
        new = dataclasses.replace(r, parent=parent, location=location,
                                  **({"qty": qty} if r.kind in ("item", "component") else {}))
        at = len(out)
        out.append(new)
        for c in children.get(i, []):
            if of_item.get(c) == main:
                copy_breakdown(c, at, main, location, share, qty)

    top = None
    if title is not None:
        out.append(dataclasses.replace(rows[title]))
        top = 0
    starts = children.get(title, []) if title is not None else roots

    # 1. No location: items (and their components) that are not split, and headings with no item under
    #    them at all (notes such as "Scope includes unloading..."), each under its own headings. A note
    #    has no location, so it stays here once, even when every item around it is location-wise.
    def unsplit(i: int) -> bool:
        r = rows[i]
        if i in of_item:
            return False  # goes with its item into the item's locations
        return (r.kind == "item" and i not in split) or (r.kind == "component" and owner[i] not in split)

    def note(i: int) -> bool:
        return rows[i].kind == "section" and i not in of_item and not holds(i, lambda j: rows[j].kind == "item", "item")

    def keep_rest(i: int) -> bool:
        return i not in of_item and (holds(i, unsplit, "unsplit") or holds(i, note, "note"))
    for i in starts:
        if keep_rest(i):
            copy(i, top, keep_rest)

    # 2. Each location in turn, with only the items that have a quantity there.
    for k, name in enumerate(names):
        members = {i for i in split if figures[rows[i].source_row][k] > 0}
        if not members:
            continue
        at = len(out)
        out.append(KRow("section", "location", name, parent=top, work_type="Section", sb_brief=name,
                        sb_description=name, location=name))

        def keep(i: int, members=members, k=k) -> bool:
            if i in of_item:
                return False  # copied right after its item
            if rows[i].kind == "component":
                return owner[i] in members
            return holds(i, lambda j: j in members, f"location{k}")
        for i in starts:
            if keep(i):
                copy(i, at, keep, name, k)
    return out


ACTIVITY_HEADINGS = {"supply": "Supply", "installation": "Installation"}


def component_side(r: KRow) -> str:
    """The group a component is written in: Installation for an installation type, Supply otherwise. A
    placeholder (an empty component row, no type yet) is in the group of the cost it stands for."""
    if r.origin == "placeholder":
        return r.ph_side or "supply"
    return "installation" if _is_installation(r.work_type, r.class_name) else "supply"


def item_sides(item: KRow, kinds: list[str]) -> list[str]:
    """The groups a BOQ item is written in, from the kinds of its components (component_side): Supply,
    Installation or both. An item with no component goes by its own Cost Sheet Type, Supply when it
    has none."""
    if kinds:
        return [s for s in ("supply", "installation") if s in kinds]
    return ["installation" if _is_installation(item.work_type) else "supply"]


def _by_activity(rows: list[KRow], part_of: dict[int, int] | None = None) -> list[KRow]:
    """Write the final BOQ twice over: a "Supply" group with only the supply components, then an
    "Installation" group with only the installation ones.

    Each group repeats the whole BOQ as it stands (headings, items, location groups and quantities),
    keeping only the items that have a component of its kind: an item with both kinds is in both
    groups, an item with one kind only in that group (with no component, by its own type, see
    item_sides). An item's own Cost Sheet Type follows its group (Highside Supply under Supply is
    Highside Installation under Installation). Headings with no BOQ item under them at all (notes)
    are in both groups; a heading or location group left with no item is dropped. The item's Selling Rate is not counted twice: in
    both groups it is the CC supply rate under Supply and the CC installation rate under
    Installation when the BOQ divides it, else the whole rate under Supply and 0 under Installation
    (its own Cost likewise). An item in one group only keeps its whole rate.

    A cost build-up row of an item (part_of: its source row -> the item's source row; "Hiwall Unit Rate",
    "Drain Pump" under "2.3 TR Hiwall", not mapped) is written in every group its item is in, right
    below it, so the final BOQ keeps the item's whole description in Supply and in Installation."""
    children: dict[int | None, list[int]] = {}
    for i, r in enumerate(rows):
        children.setdefault(r.parent, []).append(i)
    sides_of: dict[int, list[str]] = {}
    for i, r in enumerate(rows):
        if r.kind == "item":
            kinds = [component_side(rows[c]) for c in children.get(i, []) if rows[c].kind == "component"]
            sides_of[i] = item_sides(r, kinds)
    if part_of:
        owner_at: dict[int, int] = {}  # the item's source row -> its latest copy (one per location)
        for i, r in enumerate(rows):
            if r.kind != "item":
                continue
            own = part_of.get(r.source_row or 0)
            if own and own in owner_at:
                sides_of[i] = list(sides_of[owner_at[own]])
            else:
                owner_at[r.source_row or 0] = i

    memo: dict[tuple[str, int], bool] = {}

    def holds(i: int, test, key: str) -> bool:
        if (key, i) in memo:
            return memo[(key, i)]
        got = test(i) or any(holds(c, test, key) for c in children.get(i, []))
        memo[(key, i)] = got
        return got

    def is_item(j: int) -> bool:
        return rows[j].kind == "item"

    out: list[KRow] = []

    def copy(i: int, parent: int, side: str, keep) -> None:
        r = rows[i]
        change: dict = {"parent": parent, "side": side}
        if r.kind == "item" and r.work_type in REGISTRY and REGISTRY[r.work_type].activity != side:
            # A "Highside Supply" item written under Installation is a "Highside Installation" one there.
            change["work_type"] = type_for(REGISTRY[r.work_type].group, side) or r.work_type
        if r.kind == "item" and len(sides_of[i]) == 2:
            if r.rate_supply is not None or r.rate_install is not None:
                change["selling_rate"] = (r.rate_supply if side == "supply" else r.rate_install) or 0
            elif side == "installation":
                change["selling_rate"] = 0
            if side == "installation":
                change["cost"] = 0
        at = len(out)
        out.append(dataclasses.replace(r, **change))
        for c in children.get(i, []):
            if keep(c):
                copy(c, at, side, keep)

    for side in ("supply", "installation"):
        if not any(side in s for s in sides_of.values()):
            continue

        def keep(i: int, side=side) -> bool:
            r = rows[i]
            if r.kind == "component":
                return component_side(r) == side
            if r.kind == "item":
                return side in sides_of[i]
            return (holds(i, lambda j, side=side: is_item(j) and side in sides_of[j], side)
                    or not holds(i, is_item, "item"))
        at = len(out)
        name = ACTIVITY_HEADINGS[side]
        out.append(KRow("section", "activity", name, work_type="Section", sb_brief=name, sb_description=name,
                        side=side, category=True))
        for i in children.get(None, []):
            if keep(i):
                copy(i, at, side, keep)
    return out


def _number(rows: list[KRow], project_name: str, generic: bool, parsed: ParsedBoq, line_rows: dict) -> str:
    """Give every row its Internal Ref No. Returns how: 'preserved' or 'generated'."""
    roots = [i for i, r in enumerate(rows) if r.parent is None]
    if not generic:
        refs = [r.source_ref for r in rows if r.origin in ("boq", "existing")]
        tree = (len(roots) == 1 and roots[0] == 0 and len(set(refs)) == len(refs)
                and all(r.parent is None or rows[r.parent].source_ref == derive_parent(r.source_ref)
                        for r in rows if r.origin in ("boq", "existing")))
        if tree:
            for r in rows:
                if r.origin != "approved":
                    r.ref = r.source_ref
            # Approved components follow the numbers already used under their item.
            for i, r in enumerate(rows):
                if r.origin == "approved":
                    item = rows[r.parent]
                    prefix = item.ref + "."
                    used = [int(x.ref[len(prefix):]) for x in rows
                            if x.ref.startswith(prefix) and x.ref[len(prefix):].isdigit()]
                    r.ref = f"{prefix}{max(used, default=0) + 1}"
            for r in rows:
                r.parent_ref = rows[r.parent].ref if r.parent is not None else ""
            return "preserved"
    # Generated: a single root (the BOQ's own title when it has exactly one, else the project).
    if not (len(roots) == 1 and rows[roots[0]].kind == "section"):
        title = _clean(project_name.strip()) or "BOQ"
        rows.insert(0, KRow("section", "project", title, work_type="Section", sb_brief=title, sb_description=title))
        for r in rows[1:]:
            r.parent = 0 if r.parent is None else r.parent + 1
    counters: dict[int, int] = {}
    for i, r in enumerate(rows):
        if r.parent is None:
            r.ref = "1"
        else:
            counters[r.parent] = counters.get(r.parent, 0) + 1
            r.ref = f"{rows[r.parent].ref}.{counters[r.parent]}"
    for r in rows:
        r.parent_ref = rows[r.parent].ref if r.parent is not None else ""
    return "generated"


# ---------------------------------------------------------------- cell values

def item_type_of(r: KRow) -> str:
    return r.item_type or ("Section" if r.kind == "section" else "Item")


def _ref_value(ref: str):
    """A Cust Ref No. that is a plain number ("1", "1.2") is written as a number, not text;
    "1.10", "1.2.3" or "A" stay text, since as a number they would change or cannot be one."""
    text = (ref or "").strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        f = float(text)
        n = int(f) if f.is_integer() else f
        if str(n) == text:
            return n
    return ref


def sales_bom_values(r: KRow, n: int, cols: dict[str, str]) -> dict[str, object]:
    """Sales BOM cells of one row, by column letter. Formulas only where every column they use exists."""
    section = r.kind == "section"
    qty = r.qty if r.qty is not None else 0
    v: dict[str, object] = {
        "unique_no": "", "parent_no": "", "cust_ref": _ref_value(r.client_ref), "item_brief": r.sb_brief,
        "description": r.sb_description, "sales_item": "Y" if r.kind == "item" else "N",
        # A heading's type is "Section", except a non-billable one's: that of what it belongs to.
        "cost_sheet_type": r.work_type, "billable_qty": 0 if section else qty,
        "design_qty": r.design_qty or 0, "non_billable_qty": r.nb_qty or 0,
        "uom": "SECTION" if section else r.uom_written, "cost": 0 if section else (r.cost or 0),
        "selling_rate": 0 if section else (r.selling_rate or 0), "internal_ref": "",
        "class_name": r.class_name if r.kind == "component" else "",
        "item_no": r.item_no if r.kind == "component" else "", "item_type": item_type_of(r),
        "payment_term": r.payment_term,
    }
    c = cols
    formulas = {
        "qty": (("design_qty", "non_billable_qty"), "IFERROR({design_qty}{n}+{non_billable_qty}{n},0)"),
        "markup": (("selling_rate", "cost"), "IFERROR(({selling_rate}{n}/{cost}{n}-1)*100,0)"),
        "markup_value": (("cost", "markup"), "IFERROR({cost}{n}*{markup}{n}/100,0)"),
        "total_cost": (("cost", "qty"), "IFERROR(ROUND({cost}{n}*{qty}{n},2),0)"),
        "total_selling": (("selling_rate", "billable_qty"), "IFERROR(ROUND({selling_rate}{n}*{billable_qty}{n},2),0)"),
    }
    out = {c[k]: val for k, val in v.items() if k in c}
    for key, (uses, text) in formulas.items():
        if key in c and all(u in c for u in uses):
            out[c[key]] = Formula(text.format(n=n, **{u: c[u] for u in uses}))
    return out


# ---------------------------------------------------------------- writing

def _strip_values(row: RawRow) -> RawRow:
    """The row's cells with their styles only."""
    if row.body is None:
        return row
    cells = []
    for m in CELL_RE.finditer(row.body):
        s = re.search(r'\bs="(\d+)"', m.group(3))
        cells.append(f'<c r="{m.group(1)}{m.group(2)}"{f" s=\"{s.group(1)}\"" if s else ""}/>')
    return RawRow(row.number, row.attrs, "".join(cells))


def _col_styles(doc: SheetDoc) -> dict[str, str]:
    out = {}
    for m in re.finditer(r'<col\b([^>]*)/>', doc.head):
        a = m.group(1)
        lo, hi, st = (re.search(rf'\b{k}="([^"]*)"', a) for k in ("min", "max", "style"))
        if lo and hi and st:
            for i in range(int(lo.group(1)), min(int(hi.group(1)), 60) + 1):
                out[get_column_letter(i)] = st.group(1)
    return out


def _replace_data(doc: SheetDoc, first: int, rendered: list[RawRow], template_last: int) -> None:
    """Rows before `first` stay; rendered rows take first..; the template's own rows below them
    stay, emptied of values when they were data rows."""
    last = first + len(rendered) - 1
    kept_after = []
    for row in doc.rows:
        if row.number < first or row.number <= last:
            continue
        kept_after.append(_strip_values(row) if row.number <= template_last else row)
    doc.rows = [r for r in doc.rows if r.number < first] + rendered + kept_after
    doc.shared = {}


def _last_data_row(doc: SheetDoc, first: int) -> int:
    last = first - 1
    for row in doc.rows:
        if row.number >= first and row.body and re.search(r"<v>|<f\b|<is>", row.body):
            last = max(last, row.number)
    return last


def _set_ranges(pkg: XlsxPackage, doc: SheetDoc, sheet: str, last_row: int) -> None:
    def dim(m):
        end = max(int(m.group(4)), last_row)
        return f'<dimension ref="{m.group(1)}{m.group(2)}:{m.group(3)}{end}"/>'
    doc.head = re.sub(r'<dimension ref="([A-Z]+)(\d+):([A-Z]+)(\d+)"/>', dim, doc.head)
    new_end = {}

    def flt(m):
        new_end["v"] = last_row
        return f'{m.group(1)}{m.group(2)}:{m.group(3)}{last_row}{m.group(5)}'
    doc.tail = re.sub(r'(<autoFilter ref="[A-Z]+)(\d+):([A-Z]+)(\d+)(")', flt, doc.tail)
    if "v" in new_end:
        quoted = re.escape(f"'{sheet}'!")
        wb = pkg.text("xl/workbook.xml")
        wb = re.sub(rf"(_FilterDatabase\"[^>]*>{quoted}\$[A-Z]+\$\d+:\$[A-Z]+\$)(\d+)",
                    lambda m: f"{m.group(1)}{new_end['v']}", wb)
        pkg.set_text("xl/workbook.xml", wb)


def _exemplars(tpl: Template, doc: SheetDoc) -> dict[str, RawRow | None]:
    """Style rows of the template's Sales BOM: root, section, item, component."""
    rows = doc.row_map()
    found: dict[str, RawRow | None] = {"root": None, "section": None, "item": None, "component": None}
    try:
        parsed = parse_boq(tpl.path, SALES_BOM, {"format": "sales_bom"})
        for r in parsed.rows:
            kind = ("component" if r.class_name in CHILD_CLASSES else "item" if r.sales_item == "Y"
                    else "root" if not r.parent_no else "section")
            if found[kind] is None and r.row in rows:
                found[kind] = rows[r.row]
    except Exception:  # noqa: BLE001 - a template without sample rows falls back below
        pass
    blank = next((r for r in doc.rows if r.number >= tpl.first_row and r.body and "<v>" not in r.body), None)
    for k in ("section", "root", "item", "component"):
        found[k] = found[k] or found["section"] or found["item"] or blank
    return found


def super_parents(rows: list[KRow]) -> set[int]:
    """Indexes of the section rows that head a numbered hierarchy: "10" above "10.1", "10.1.1"...
    A section whose BOQ number has no numbered rows below it, or that sits under another numbered
    row ("10.1"), is not one."""
    def num(r: KRow) -> str:
        return (r.client_ref or "").strip().rstrip(".")
    refs = {num(r) for r in rows if r.kind != "component"} - {""}
    out = set()
    for i, r in enumerate(rows):
        ref = num(r)
        if r.category:  # the heading of a category of a multi-sheet BOQ
            out.add(i)
            continue
        if r.kind != "section" or not ref:
            continue
        parts = ref.split(".")
        has_parent = any(".".join(parts[:k]) in refs for k in range(1, len(parts)))
        has_child = any(o.startswith(ref + ".") for o in refs)
        if has_child and not has_parent:
            out.add(i)
    return out


def write_workbook(tpl: Template, rows: list[KRow], destination: str | Path) -> dict:
    """Fill the Sales BOM sheet below its headers. Every other part of the workbook stays as it is."""
    pkg = XlsxPackage(tpl.path)
    sst = SharedStrings(pkg)
    part = pkg.sheet_part(SALES_BOM)
    sb = SheetDoc.parse(pkg.text(part))
    ex = _exemplars(tpl, sb)
    base = _col_styles(sb)
    template_last = _last_data_row(sb, tpl.first_row)
    stylesheet = StyleSheet(pkg)
    last_col = max(column_index_from_string(c) for c in tpl.headers)
    brief_col = tpl.cols["item_brief"]
    yellow: set[str] = set()
    orange: set[str] = set()
    green: set[str] = set()
    highlighted: list[int] = []
    parents_marked: list[int] = []
    sections_marked: list[int] = []
    rendered = []
    supers = super_parents(rows)
    for i, r in enumerate(rows):
        n = tpl.first_row + i
        exemplar = ex.get("root" if r.parent is None else r.kind)
        styles = cell_styles(exemplar) if exemplar else {}
        values = sales_bom_values(r, n, tpl.cols)
        styles = {**{c: base[c] for c in values if c in base}, **styles}
        if r.kind == "component":  # only the Item Brief cell is filled yellow
            styles = dict(styles)
            styles[brief_col] = stylesheet.filled(styles.get(brief_col, base.get(brief_col, "0")), COMPONENT_FILL)
            yellow.add(styles[brief_col])
            highlighted.append(n)
        elif r.kind == "item":  # a BOQ description, whether or not components are mapped: orange/peach
            styles = dict(styles)
            styles[brief_col] = stylesheet.filled(styles.get(brief_col, base.get(brief_col, "0")), PARENT_FILL)
            orange.add(styles[brief_col])
            parents_marked.append(n)
        elif r.kind == "section" and i in supers:  # only the head of a numbered hierarchy: green
            styles = dict(styles)
            styles[brief_col] = stylesheet.filled(styles.get(brief_col, base.get(brief_col, "0")), SECTION_FILL)
            green.add(styles[brief_col])
            sections_marked.append(n)
        attrs = re.sub(r'\s(?:hidden|outlineLevel|collapsed)="[^"]*"', "", exemplar.attrs) if exemplar else ""
        rendered.append(RawRow(n, attrs, render_row_body(values, n, styles, sst)))
    _replace_data(sb, tpl.first_row, rendered, template_last)
    _set_ranges(pkg, sb, SALES_BOM, tpl.header_row + len(rows))
    if highlighted:  # outranks the sheet's own conditional formats on those rows
        from app.services.excel_export.exporter import _runs
        add_override_format(sb, " ".join(f"{brief_col}{a}:{brief_col}{b}" for a, b in _runs(highlighted)),
                            stylesheet.fill_dxf(COMPONENT_FILL))
    if parents_marked:
        from app.services.excel_export.exporter import _runs
        add_override_format(sb, " ".join(f"{brief_col}{a}:{brief_col}{b}" for a, b in _runs(parents_marked)),
                            stylesheet.fill_dxf(PARENT_FILL))
    if sections_marked:
        from app.services.excel_export.exporter import _runs
        add_override_format(sb, " ".join(f"{brief_col}{a}:{brief_col}{b}" for a, b in _runs(sections_marked)),
                            stylesheet.fill_dxf(SECTION_FILL))
    pkg.set_text(part, sb.serialize())
    sst.flush()
    stylesheet.flush()
    pkg.drop_calc_chain()
    pkg.force_full_recalc()
    # The Kytes template ships with password-protected sheets; carried over, the downloaded file
    # could not be edited at all. The lock is removed (never the data), unless asked to keep it.
    unprotected = pkg.drop_protection() if get_settings().kytes_unprotect else []
    pkg.save(destination)
    return {"sales_bom_part": part, "unprotected_parts": unprotected, "highlighted_rows": highlighted, "yellow_styles": sorted(yellow),
            "orange_rows": parents_marked, "orange_styles": sorted(orange),
            "green_rows": sections_marked, "green_styles": sorted(green),
            "last_column": get_column_letter(last_col), "highlight_column": brief_col}


# ---------------------------------------------------------------- reading back and checking

def read_back(path: str | Path, header_row: int) -> tuple[list[tuple], list[tuple]]:
    """(Sales BOM rows up to its header, Sales BOM data rows), as stored."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        sb = [tuple(r) for r in wb[SALES_BOM].iter_rows(values_only=True)]
    finally:
        wb.close()
    data = sb[header_row:]
    while data and not any(v not in (None, "") for v in data[-1]):
        data.pop()
    return sb[:header_row], data


def _same(a, b) -> bool:
    if a in (None, "") and b in (None, ""):
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) < 1e-9
    return str(a) == str(b)


def _at(row: tuple, letter: str):
    i = column_index_from_string(letter) - 1
    return row[i] if i < len(row) else None


def verify(tpl: Template, output: str | Path, rows: list[KRow], parsed: ParsedBoq, lines: dict[int, LineData],
           written: dict) -> dict:
    """Read the written workbook back and check it against the rows and the source BOQ."""
    errors: list[str] = []
    warnings_: list[str] = []
    checks: dict[str, object] = {}

    def err(msg: str) -> None:
        if len(errors) < 200:
            errors.append(msg)

    # The package: everything but the Sales BOM sheet and its bookkeeping is byte for byte the template's.
    unprotected = set(written.get("unprotected_parts") or [])
    allowed = {written["sales_bom_part"], "xl/sharedStrings.xml", "xl/styles.xml", "xl/workbook.xml",
               "[Content_Types].xml", "xl/_rels/workbook.xml.rels"} | unprotected
    with zipfile.ZipFile(tpl.path) as a, zipfile.ZipFile(output) as b:
        na, nb = set(a.namelist()), set(b.namelist())
        lost = na - nb - {"xl/calcChain.xml"}
        if lost:
            err(f"Template parts lost: {sorted(lost)}")
        if nb - na - {"xl/sharedStrings.xml"}:  # created when the template had none
            err(f"Unexpected parts: {sorted(nb - na)}")
        changed = sorted(n for n in na & nb if a.read(n) != b.read(n))
        if set(changed) - allowed:
            err(f"Template parts changed unexpectedly: {sorted(set(changed) - allowed)}")
        checks["template_parts_unchanged"] = len(na & nb) - len(changed)
        for name in sorted((nb - na) | set(changed)):
            if name.endswith((".xml", ".rels")):
                try:
                    etree.fromstring(b.read(name))
                except etree.XMLSyntaxError as e:
                    err(f"{name} is not well-formed XML: {e}")
        if "xl/vbaProject.bin" in na:
            checks["macros_identical"] = "xl/vbaProject.bin" in nb and a.read("xl/vbaProject.bin") == b.read("xl/vbaProject.bin")
            if not checks["macros_identical"]:
                err("The template's macros were not preserved")
        before = a.read(written["sales_bom_part"]).decode("utf-8")
        after = b.read(written["sales_bom_part"]).decode("utf-8")
        for marker in ("<sheetProtection", "x14:dataValidation", "<dataValidation ", "<drawing ",
                       "<conditionalFormatting", "<autoFilter"):
            if marker == "<sheetProtection" and get_settings().kytes_unprotect:
                continue  # removed on purpose, so the file can be edited
            if marker in before and marker not in after:
                err(f"Sales BOM lost its {marker.strip('< ')}")
        if get_settings().kytes_unprotect:
            still = [n for n in nb if n.startswith(("xl/worksheets/", "xl/chartsheets/")) and n.endswith(".xml")
                     and b"<sheetProtection" in b.read(n)]
            if still or b"<workbookProtection" in b.read("xl/workbook.xml"):
                err(f"The export is still protected: {sorted(still) or 'workbook structure'}")
        checks["editable"] = bool(get_settings().kytes_unprotect)
        checks["sales_bom_validations_kept"] = after.count("<x14:dataValidation ") + after.count("<dataValidation ")
    tpl_head, _ = read_back(tpl.path, tpl.header_row)
    head, got_rows = read_back(output, tpl.header_row)
    if head != tpl_head:
        err("Sales BOM header rows differ from the template")

    # Every row, every column, as written.
    if len(got_rows) != len(rows):
        err(f"Sales BOM has {len(got_rows)} rows, expected {len(rows)}")
    mismatched = 0
    for i, r in enumerate(rows):
        n = tpl.first_row + i
        got = got_rows[i] if i < len(got_rows) else ()
        for letter, val in sales_bom_values(r, n, tpl.cols).items():
            if isinstance(val, Formula):
                if str(_at(got, letter) or "").lstrip("=") != val.text:
                    err(f"Sales BOM row {n}, column {letter}: formula missing")
            elif not _same(_at(got, letter), val):
                mismatched += 1
                err(f"Sales BOM row {n}, column {letter}: expected {val!r}, found {_at(got, letter)!r}")
    checks["cells_mismatched"] = mismatched

    # Unique No, ParentUniqueNo and Internal Ref No. are left empty on every row.
    for key in BLANK_KEYS:
        letter = tpl.cols.get(key)
        if letter and any(_at(g, letter) not in (None, "") for g in got_rows):
            err(f"Sales BOM column {letter} ({tpl.headers[letter].strip()}) must be empty")

    # The Item Brief cell of every component row, and nothing else, is yellow.
    with zipfile.ZipFile(output) as b:
        doc = SheetDoc.parse(b.read(written["sales_bom_part"]).decode("utf-8"))
    yellow = set(written.get("yellow_styles", []))
    want = set(written.get("highlighted_rows", []))
    expected_rows = {tpl.first_row + i for i, r in enumerate(rows) if r.kind == "component"}
    if want != expected_rows:
        err("Not every component row was highlighted")
    brief_col = written.get("highlight_column", tpl.cols["item_brief"])
    by_number = doc.row_map()
    for i in range(len(rows)):
        n = tpl.first_row + i
        cells = cell_styles(by_number[n]) if n in by_number else {}
        if n in expected_rows and cells.get(brief_col) not in yellow:
            err(f"Sales BOM row {n}: component Item Brief is not highlighted")
        others = [c for c, st in cells.items() if st in yellow and not (n in expected_rows and c == brief_col)]
        if others:
            err(f"Sales BOM row {n}: {', '.join(others[:3])} highlighted; only a component's Item Brief may be")
    checks["components_highlighted"] = len(expected_rows)

    # The Item Brief of every description (item) is orange/peach and of every section green; no other cell is.
    for name, kind, styles_key, rows_key, label in (("orange", "item", "orange_styles", "orange_rows", "description"),
                                                    ("green", "section", "green_styles", "green_rows", "section")):
        fill_styles = set(written.get(styles_key, []))
        want_rows = ({tpl.first_row + i for i in super_parents(rows)} if kind == "section"
                     else {tpl.first_row + i for i, r in enumerate(rows) if r.kind == kind})
        if set(written.get(rows_key, [])) != want_rows:
            err(f"Not every {label} was marked {name}")
        for n in want_rows:
            cells = cell_styles(by_number[n]) if n in by_number else {}
            if cells.get(brief_col) not in fill_styles:
                err(f"Sales BOM row {n}: the Item Brief of a {label} is not {name}")
        for i in range(len(rows)):
            n = tpl.first_row + i
            cells = cell_styles(by_number[n]) if n in by_number else {}
            stray = [c for c, st in cells.items() if st in fill_styles and not (n in want_rows and c == brief_col)]
            if stray:
                err(f"Sales BOM row {n}: {', '.join(stray[:3])} is {name}; only a {label}'s Item Brief may be")
        checks[f"{label}s_marked_{name}"] = len(want_rows)

    # Structure: unique tree numbers, one root, every parent above its children.
    refs = [r.ref for r in rows]
    if len(set(refs)) != len(refs):
        dup = sorted({x for x in refs if refs.count(x) > 1})[:10]
        err(f"Duplicate Unique No: {', '.join(dup)}")
    seen: set[str] = set()
    for i, r in enumerate(rows):
        n = tpl.first_row + i
        if i == 0 and r.parent_ref:
            err("The first row must be the root section")
        if i > 0 and (not r.parent_ref or r.parent_ref not in seen):
            err(f"Row {n}: parent {r.parent_ref!r} of {r.ref} is not above it")
        if r.parent_ref != derive_parent(r.ref):
            err(f"Row {n}: {r.ref} is not numbered under its parent {r.parent_ref}")
        seen.add(r.ref)
        for name, text in (("Description", r.sb_description), ("Item Brief", r.sb_brief)):
            if len(text or "") > EXCEL_CELL_LIMIT:
                err(f"Row {n}: {name} is longer than an Excel cell can hold")
    roots = sum(1 for r in rows if not r.parent_ref)
    if roots != 1:
        err(f"{roots} root rows; Kytes needs exactly one")

    # Content: every heading, BOQ item and component of the completed BOQ is there, under its item.
    generic = (parsed.layout or {}).get("format") == "generic"
    by_source: dict[int, list[int]] = {}  # sheet row -> its rows (an item is repeated once per location)
    for i, r in enumerate(rows):
        if r.origin == "boq":
            by_source.setdefault(r.source_row, []).append(i)
    existing_rows = {r.source_row for r in rows if r.origin == "existing"}
    for x in parsed.rows:
        if not generic and (x.class_name in CHILD_CLASSES or x.item_no):
            if x.row not in existing_rows:
                err(f"BOQ row {x.row}: component {x.item_no} is missing")
            continue
        copies = by_source.get(x.row)
        if not copies:
            err(f"BOQ row {x.row} ({(x.description or x.item_brief)[:60]!r}) is missing")
        elif rows[copies[0]].kind == "section" and any(rows[i].text != _clean(x.description or x.item_brief)
                                                       for i in copies):
            err(f"BOQ row {x.row}: heading text changed")

    def group_of(i: int) -> str:
        """The location group a row is written in ('' outside them)."""
        p = rows[i].parent
        while p is not None and rows[p].origin != "location":
            p = rows[p].parent
        return rows[p].text if p is not None else ""

    plan = parsed.locations if generic else None
    kids_of: dict[int, list[KRow]] = {}
    comps_of_line: dict[int, list[KRow]] = {}
    for r in rows:
        if r.kind == "component":
            kids_of.setdefault(r.parent, []).append(r)
            comps_of_line.setdefault(r.line_row, []).append(r)
    def side_of(cost_sheet_type: str, class_name: str = "") -> str:
        return "installation" if _is_installation(cost_sheet_type, class_name) else "supply"

    for line in parsed.lines:
        all_copies = by_source.get(line.row.row) or []
        if not all_copies:
            continue
        d = lines.get(line.row.row)
        base = line.row.description or line.row.item_brief
        expected = (d.description if d and "description" in d.edited
                    else "\n".join([base, *line.row.specs]) if line.row.specs else base)
        if any(rows[i].text != _clean(expected) for i in all_copies):
            err(f"BOQ row {line.row.row}: description changed")
        ordered_all = sorted(line.children, key=lambda c: _type_rank(c.cost_sheet_type))
        approved_all = d.approved if d else []
        # Supply / Installation groups: the item is in the group of each kind of component it has
        # (by its own type when it has none), and each group holds only that kind.
        if any(rows[i].side for i in all_copies):
            kinds = ([side_of(c.cost_sheet_type, c.class_name) for c in line.children]
                     + [side_of(m["cost_sheet_type"], m["class_name"]) for m in approved_all]
                     + [component_side(r) for r in comps_of_line.get(line.row.row, []) if r.origin == "placeholder"])
            want_sides = item_sides(rows[all_copies[0]], kinds)
            if getattr(line.row, "part_of", 0):  # a cost build-up row is in its item's groups (_by_activity)
                want_sides = [s for s in ("supply", "installation")
                              if any(r.kind == "item" and r.source_row == line.row.part_of and r.side == s
                                     for r in rows)]
            got_sides = [s for s in ("supply", "installation") if any(rows[i].side == s for i in all_copies)]
            if got_sides != want_sides:
                err(f"BOQ row {line.row.row}: written under {', '.join(got_sides) or 'no group'}, "
                    f"expected {', '.join(want_sides)}")
            groups = [(s, [i for i in all_copies if rows[i].side == s]) for s in want_sides]
        else:
            groups = [("", all_copies)]
        for side, copies in groups:
            if not copies:
                continue
            under = f" under {ACTIVITY_HEADINGS[side]}" if side else ""
            # Where the item is written: once as it is, or once per location it has a quantity for, with
            # that quantity, the figures adding up to its total and never moved to another location.
            located = [rows[i].location for i in copies]
            if any(located):
                figs = (plan.quantities.get(line.row.row) if plan else None) or []
                want = [(n, f) for n, f in zip(plan.names if plan else [], figs) if f > 0]
                main = getattr(line.row, "breakdown_of", 0)
                if not figs and main and plan and plan.quantities.get(main):
                    # A row of an item's cost breakdown: in the item's locations, in the item's proportions.
                    mf = plan.quantities[main]
                    total = sum(mf)
                    own = _num(line.row.billable_qty) or 0
                    want = [(n, round(own * f / total, 6) if total else 0) for n, f in zip(plan.names, mf) if f > 0]
                got = [(rows[i].location, rows[i].qty) for i in copies]
                if len(got) != len(want) or any(a != c or not _same(b, e) for (a, b), (c, e) in zip(got, want)):
                    err(f"BOQ row {line.row.row}{under}: location quantities {got} are not the BOQ's {want}")
                total_here = sum(rows[i].qty or 0 for i in copies)
                # a breakdown row's shares are rounded to 6 decimals each (build_rows), so their sum may be
                # a few millionths off its own quantity
                if not (_same(total_here, line.row.billable_qty)
                        or (not figs and main and isinstance(line.row.billable_qty, (int, float))
                            and abs(total_here - line.row.billable_qty) < 1e-5 * max(1, len(copies)))):
                    err(f"BOQ row {line.row.row}{under}: location quantities do not add up to the item's quantity")
                if any(group_of(i) != rows[i].location for i in copies):
                    err(f"BOQ row {line.row.row}{under}: an item is not in its location's group")
            elif len(copies) != 1:
                err(f"BOQ row {line.row.row} is written {len(copies)} times{under}")
            ordered_children = [c for c in ordered_all
                                if not side or side_of(c.cost_sheet_type, c.class_name) == side]
            want_existing = [c.item_no for c in ordered_children]
            want_approved = sorted(set(m["item_no"] for m in approved_all
                                       if not side or side_of(m["cost_sheet_type"], m["class_name"]) == side))
            for at in copies:
                k = rows[at]
                kids = kids_of.get(at, [])
                got_existing = [r for r in kids if r.origin == "existing"]
                if [r.item_no for r in got_existing] != want_existing:
                    err(f"BOQ row {line.row.row}{under}: components already in the BOQ are not all kept")
                for c, r in zip(ordered_children, got_existing):
                    if not generic and c.qty_state in ("valid", "zero") and not _same(r.qty, _num(c.billable_qty)):
                        err(f"BOQ row {c.row}: quantity of component {c.item_no} changed")
                if sorted(r.item_no for r in kids if r.origin == "approved") != want_approved:
                    err(f"BOQ row {line.row.row}{under}: approved components are not all written")
                for r in kids:
                    if r.sb_description != k.sb_description:
                        err(f"BOQ row {line.row.row}: component {r.item_no} does not carry its BOQ item's description")
                    if (r.origin == "approved" or (generic and k.location)) and not _same(r.qty, k.qty):
                        err(f"Component {r.item_no}: quantity differs from its BOQ item"
                            + (f" under {k.location}" if k.location else ""))
                    if side and component_side(r) != side:
                        err(f"Component {r.item_no} is written{under}, which is not its kind")
                    if r.origin == "approved":
                        m = next(m for m in d.approved if m["item_no"] == r.item_no)
                        if r.work_type != m["cost_sheet_type"]:
                            err(f"Component {r.item_no}: Cost Sheet Type changed")
        for r in comps_of_line.get(line.row.row, []):
            if r.parent not in all_copies:
                err(f"Component {r.item_no} is not under BOQ row {line.row.row}")

    # Kytes' own validation rules (validateData), so the import does not fail on them.
    for r in rows:
        if r.kind == "component":
            at = f"BOQ row {r.line_row}: component {r.item_no or r.item_name[:40]!r}"
            if r.origin == "placeholder":  # empty on purpose: filled in Kytes later
                if not r.uom_written:
                    err(f"{at} (empty component row) has no UOM")
                continue
            if not r.item_no:
                err(f"{at} has no Item No.")
            if not r.work_type:
                err(f"{at} has no Cost Sheet Type")
            elif r.work_type not in tpl.cost_sheet_types:
                err(f"{at}: Cost Sheet Type '{r.work_type}' is not in the Kytes list")
            if not r.uom_written:
                err(f"{at} has no UOM")
        elif r.kind == "item":
            if r.work_type and r.work_type not in tpl.cost_sheet_types:
                warnings_.append(f"BOQ row {r.source_row}: Cost Sheet Type '{r.work_type}' is not in the Kytes list")
            missing = []
            if r.qty is None:
                missing.append(f"quantity ('{r.qty_raw}')" if r.qty_raw else "quantity")
            if not r.uom_written:
                missing.append(f"unit ('{r.uom}')" if r.uom else "unit")
            if missing:
                warnings_.append(f"BOQ row {r.source_row}: no {' and no '.join(missing)} in the BOQ; left blank")
    no_type = sum(1 for r in rows if r.kind == "item" and not r.work_type)
    if no_type:
        warnings_.append(f"{no_type} BOQ item(s) have no Cost Sheet Type in the BOQ; fill it in Kytes before import")
    return {"ok": not errors, "errors": errors, "warnings": warnings_, "checks": checks}


def summarise(tpl: Template, rows: list[KRow], output: str | Path, info: dict, result: dict) -> dict:
    _, got = read_back(output, tpl.header_row)
    per_col = []
    filled = blank = 0
    for key, _name, _req in SB_FIELDS:
        letter = tpl.cols.get(key)
        if not letter:
            continue
        n = sum(1 for r in got if _at(r, letter) not in (None, ""))
        filled += n
        blank += len(got) - n
        per_col.append({"column": letter, "header": tpl.headers.get(letter, "").strip(), "populated": n,
                        "blank": len(got) - n, "source": FIELD_SOURCES.get(key, "")})
    components = [r for r in rows if r.kind == "component"]
    warn = info["warnings"] + result["warnings"]
    status = "failed" if not result["ok"] else ("passed_with_warnings" if warn else "passed")
    return {
        "sections": sum(1 for r in rows if r.kind == "section" and r.origin not in ("location", "activity")),
        "location_groups": sum(1 for r in rows if r.origin == "location"),
        "activity_groups": [r.text for r in rows if r.origin == "activity"],
        "locations": info.get("locations", {}).get("names", []),
        "floors": info.get("floors", "separate"), "floor_names": info.get("floor_names", []),
        "categories": list(dict.fromkeys(r.text for r in rows if r.category and r.origin != "activity")),
        "parent_items": sum(1 for r in rows if r.kind == "item"),
        "components": sum(1 for r in components if r.origin != "placeholder"),
        "components_empty": sum(1 for r in components if r.origin == "placeholder"),
        "components_existing": sum(1 for r in components if r.origin == "existing"),
        "components_approved": sum(1 for r in components if r.origin == "approved"),
        "rows": len(rows), "fields_populated": filled, "fields_blank": blank,
        "numbering": info["numbering"], "uom_changes": info["uom_changes"], "unknown_uoms": info["unknown_uoms"],
        "columns": per_col, "validation_status": status, "sheet": SALES_BOM,
    }
