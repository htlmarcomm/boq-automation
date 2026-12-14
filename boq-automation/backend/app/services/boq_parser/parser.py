"""Parse a Sales BOM worksheet into its real hierarchy.

Observed structure (BOQ_IMPORT_REST_PROD_V15):
  Section     G=N, H=Section, no ClassName        groups lines; may carry the scope text
  Sales line  G=Y                                 the billable "parent description"
  Child       ClassName Component|Installation    Item Master selection under a sales line

A sales line's meaning often sits in its ancestors: section "Supply & Installation of PVC
Drain Piping with Insulation" > sales line "40mm". So each line carries its ancestor chain.
"""
from dataclasses import dataclass, field
from pathlib import Path

import re

from app.services.boq_parser import billing
from app.services.boq_parser.eligibility import quantity_state
from app.services.boq_parser.layout import detect_layout, rate_key, role_score, srm_irm_key, validate_layout
from app.services.boq_parser.locations import Location, LocationPlan, find_plan
from app.services.boq_parser.units import UnitQty, interpret, learnable_unit
from app.services.excel_processor.workbook import BOQ_REQUIRED, WorkbookError, find_header, open_values

CHILD_CLASSES = {"Component", "Installation"}


def _unit_qty(unit_cell, qty_cell, learned, detect: bool = True) -> dict:
    """BoqRow fields for one row's unit and quantity, a clear Unit/Qty interchange corrected."""
    u = interpret(unit_cell, qty_cell, learned) if detect else UnitQty(unit_cell, qty_cell)
    q = u.qty
    return {"uom": u.unit, "billable_qty": _num(q) or 0.0, "qty_raw": _s(q), "qty_state": quantity_state(q)[0],
            "source_unit": _s(unit_cell), "source_qty": _s(qty_cell),
            "unit_qty_fix": "" if u.status == "ok" else u.status, "unit_qty_note": u.note}


def _learned_units(rows, unit_of, qty_of) -> frozenset[str]:
    """Units this BOQ already writes correctly: text in the Unit column beside a numeric quantity."""
    return frozenset(k for v in rows if (k := learnable_unit(unit_of(v), qty_of(v))))


def _unit_qty_warnings(rows: list["BoqRow"], lines_only: bool = True) -> list[str]:
    """One message for corrected rows and one for rows to check, so they are seen at upload."""
    pick = [r for r in rows if r.unit_qty_fix and (r.sales_item == "Y" or not lines_only)]
    out = []
    swapped = [r.row for r in pick if r.unit_qty_fix == "swapped"]
    review = [r.row for r in pick if r.unit_qty_fix == "review"]
    lines = sum(1 for r in rows if r.sales_item == "Y" or not lines_only)

    def listing(nums):
        return ", ".join(map(str, nums[:12])) + (f" and {len(nums) - 12} more" if len(nums) > 12 else "")
    if swapped:
        whole = " Every BOQ item is affected: the Unit and Qty column headings may be the wrong way round." \
            if len(swapped) == lines and lines > 2 else ""
        out.append(f"Unit and Qty were interchanged on {len(swapped)} BOQ item(s) (rows {listing(swapped)}); "
                   f"the number was read as the quantity and the text as the unit.{whole}")
    if review:
        out.append(f"{len(review)} BOQ item(s) may have Unit and Qty interchanged but were not changed "
                   f"(rows {listing(review)}); check them.")
    return out


@dataclass
class BoqRow:
    row: int
    unique_no: str
    parent_no: str
    cust_ref: str
    item_brief: str
    description: str
    sales_item: str
    cost_sheet_type: str
    billable_qty: float
    uom: str
    cost: float
    class_name: str
    item_no: str
    extra: str = ""  # specification rows under a line in a generic BOQ ("Make: Daikin")
    qty_raw: str = ""  # the quantity cell exactly as written, for messages
    qty_state: str = "valid"  # valid | zero | missing | invalid (see eligibility.py)
    # Generic BOQs only: the sheet row of the heading this row sits under (0: top level), and the
    # specification rows folded into a line, each exactly as written.
    parent_row: int = 0
    specs: list[str] = field(default_factory=list)
    # Unit / Quantity cells exactly as written in the source, and whether they were read the other
    # way round (see units.py): "" as written | "swapped" corrected | "review" possibly swapped.
    source_unit: str = ""
    source_qty: str = ""
    unit_qty_fix: str = ""
    unit_qty_note: str = ""
    # True when the item's quantity is the sum of its location columns (a BOQ with no total column, see
    # locations.py); column_qty is then the figure in the layout's quantity column itself (None: blank).
    qty_from_locations: bool = False
    column_qty: float | None = None
    # A rate or amount above 0 on the row (generic BOQs). With the cost column of the Kytes template,
    # this lets a quantity of "RO" (rate only) or 0 still be mapped (see eligibility.check_row).
    priced: bool = False
    # Why the row is marked non-billable ("" = it is not): a BOQ item so marked, itself or by a
    # heading above it, is never mapped (see billing.py).
    non_billable: str = ""
    # For a non-billable row: sheet rows of the BOQ items it belongs to, the likeliest first (those
    # under "BASIC", then the main item). The final BOQ takes its Cost Sheet Type from them.
    nb_owners: list[int] = field(default_factory=list)
    # Generic costing BOQs: the sheet row of the numbered BOQ item this row is part of the cost
    # breakdown of (its BASIC / NON BILLABLE blocks and the notes before them), else 0. The final BOQ
    # keeps these rows with their item when it is regrouped by location (see CostBreakdown).
    breakdown_of: int = 0
    # Generic costing BOQs: the sheet row of the numbered BOQ item whose cost build-up this unnumbered row
    # is ("2.3 TR Hiwall" / "Hiwall Unit Rate", "Drain Pump", "Copper Pipe" ...), else 0. Such a row is a
    # component of the item already, so it is never mapped (see mark_build_up). part_of_ref: that item's
    # serial number, for messages.
    part_of: int = 0
    part_of_ref: str = ""
    # A client price (a rate or amount above 0) in the BOQ's rate / amount / CC rate columns.
    client_priced: bool = False

    @property
    def text(self) -> str:
        """Description is authoritative; Item Brief is the fallback when it is blank."""
        base = (self.description or self.item_brief).strip()
        return f"{base}; {self.extra}" if self.extra else base


@dataclass
class SalesLine:
    row: BoqRow
    ancestors: list[BoqRow] = field(default_factory=list)  # nearest first, project root excluded
    children: list[BoqRow] = field(default_factory=list)
    last_row: int = 0  # last sheet row belonging to this line
    previous: "SalesLine | None" = None  # the line just above it under the same heading

    @property
    def context(self) -> list[str]:
        return [a.text for a in self.ancestors]

    @property
    def is_mapped(self) -> bool:
        return bool(self.children)


def mark_non_billable(lines: list["SalesLine"], by_heading: bool = True) -> None:
    """Settle which BOQ items are non-billable: marked themselves or, where headings state the
    hierarchy (by_heading: the Sales BOM template), under a heading that is. A client BOQ's
    non-billable headings are followed row by row instead (NonBillableBlocks)."""
    before: SalesLine | None = None
    for line in lines:
        x = line.row
        if not x.non_billable and any(billing.in_text(t) for t in [x.description or x.item_brief, *x.specs]):
            x.non_billable = f"{billing.LABEL}: its description says so"
        if by_heading:
            if not x.non_billable:
                head = next((a for a in line.ancestors
                             if a.non_billable or billing.in_heading(a.description or a.item_brief)), None)
                if head is not None:
                    x.non_billable = billing.under(head.description or head.item_brief)
            for r in [x, *line.ancestors]:
                if before is not None and not r.nb_owners and (r.non_billable or billing.in_heading(r.description)):
                    r.nb_owners = [before.row.row]
        if not x.non_billable:
            before = line


class NonBillableBlocks:
    """The non-billable headings of a client BOQ, followed down the sheet.

    Such BOQs repeat "main item / BASIC / item / NON BILLABLE / items / blank row / next item".
    A block opened by a non-billable heading ends when another heading takes its place, at the next
    numbered row outside it and, for a heading with no number of its own, at the blank row after
    its items: what follows is billable again, wherever it sits under the headings."""

    def __init__(self):
        self.head: BoqRow | None = None
        self.serial = ""
        self.owners: list[int] = []
        self.items = 0
        self.group: list[tuple[int, bool]] = []  # billable items since the last numbered one: (row, under BASIC)

    def _close(self) -> None:
        if self.head is not None:
            self.head, self.group = None, []

    def _owners(self) -> list[int]:
        basic = [r for r, b in reversed(self.group) if b]
        return basic + [r for r, b in reversed(self.group) if not b]

    def blank(self) -> None:
        if self.head is not None and not self.serial and self.items:
            self._close()

    def new_sheet(self) -> None:
        self._close()
        self.group = []

    def row(self, row: "BoqRow", serial: str, is_line: bool, headings: list["BoqRow"]) -> None:
        """Called for each heading and item with the headings now open above it."""
        numbered = bool(DOTTED_RE.match(serial))
        if self.head is not None and self.head is not row:
            left = not any(h is self.head for h in headings) and not is_line
            outside = numbered and not (self.serial and serial.startswith(self.serial.rstrip(".") + "."))
            if left or outside:
                self._close()
        if self.head is None and not is_line and (row.non_billable or billing.in_heading(row.description)):
            self.head, self.serial, self.items = row, serial if numbered else "", 0
            self.owners = [] if self.serial else self._owners()
            row.non_billable = row.non_billable or f"{billing.LABEL}: its heading says so"
            row.nb_owners = list(self.owners)
            return
        if self.head is not None:
            row.non_billable = row.non_billable or billing.under(self.head.description)
            row.nb_owners = list(self.owners)
            self.items += is_line
            return
        if numbered or (not is_line and _is_title(row.description) and not BASIC_RE.match(row.description)):
            self.group = []
        if is_line:
            if row.non_billable or billing.in_text(row.description):
                row.nb_owners = self._owners()
            else:
                self.group.append((row.row, any(BASIC_RE.match(h.description) for h in headings)))


class CostBreakdown:
    """Which rows are the cost breakdown of a numbered BOQ item: "2.01 item / (notes) / BASIC / rows /
    NON BILLABLE / rows". After a numbered item, its notes are held until a BASIC or NON BILLABLE
    heading shows they open its breakdown; from that heading on, every row under such a heading
    belongs to the item. The breakdown ends at the next numbered row, a title, or the first row
    outside the blocks. An item with no BASIC / NON BILLABLE block has no breakdown."""

    def __init__(self):
        self.owner = 0
        self.inside = False
        self.pending: list[BoqRow] = []

    def _stop(self) -> None:
        self.owner, self.inside, self.pending = 0, False, []

    def _under_block(self, ancestors: list[BoqRow]) -> bool:
        return any(a.breakdown_of == self.owner and _is_cost_block(a.description) for a in ancestors)

    def line(self, row: BoqRow, numbered: bool, ancestors: list[BoqRow]) -> None:
        if numbered:
            self._stop()
            self.owner = row.row
        elif self.owner and self.inside and self._under_block(ancestors):
            row.breakdown_of = self.owner
        elif self.owner:
            self._stop()  # an item of its own beside the numbered one: no breakdown here

    def heading(self, row: BoqRow, numbered: bool, ancestors: list[BoqRow]) -> None:
        if not self.owner:
            return
        if numbered or (_is_title(row.description) and not _is_cost_block(row.description)):
            self._stop()
        elif _is_cost_block(row.description):
            self.inside = True
            for p in self.pending:
                p.breakdown_of = self.owner
            self.pending = []
            row.breakdown_of = self.owner
        elif self.inside:
            if self._under_block(ancestors):
                row.breakdown_of = self.owner
            else:
                self._stop()
        else:
            self.pending.append(row)


def _is_cost_block(text: str) -> bool:
    """A BASIC or NON BILLABLE heading of an item's cost breakdown."""
    return bool(BASIC_RE.match(text or "") or billing.in_heading(text))


def _cost_block_level(stack: list) -> int:
    """Depth of a BASIC / NON BILLABLE heading: beside the breakdown heading already open for the
    item (NON BILLABLE after BASIC), else one below the open heading, so it never closes the
    numbered heading the items sit in ("2 Supply and installation ..."), even when written in capitals."""
    for level, head, _ in reversed(stack):
        if DOTTED_RE.match(head.cust_ref or ""):
            break
        if _is_cost_block(head.description):
            return level
    return stack[-1][0] + 1 if stack else 1


def _close_cost_blocks(stack: list) -> None:
    """A numbered BOQ item ends the previous item's cost breakdown. Costing BOQs repeat "2.01 item /
    BASIC / rows / NON BILLABLE / rows / 2.02 item": 2.02 sits beside 2.01, never under 2.01's BASIC or
    NON BILLABLE heading, a row filed under them, or a note of 2.01's breakdown. Of the headings open
    above the last numbered one,
    the lowest BASIC / non-billable one, or breakdown note, is closed with everything opened after it. Numbered
    headings, and anything opened before them, are never closed here."""
    cut = None
    for i in range(len(stack) - 1, -1, -1):
        if DOTTED_RE.match(stack[i][1].cust_ref or ""):
            break
        if _is_cost_block(stack[i][1].description) or stack[i][1].breakdown_of:
            cut = i
    if cut is not None:
        del stack[cut:]


def mark_build_up(lines: list["SalesLine"]) -> None:
    """Rows that are the cost build-up of the numbered BOQ item above them, not BOQ items of their own:

        1.2  2.3 TR - Hiwall      Nos  2   rate 1,57,190   amount 3,14,380
             Hiwall Unit Rate     Nos  2   (HTL's own cost only)
             Drain Pump           Nos  2
             Copper Pipe          Rmt  25
        1.3  2.0 TR - Hiwall      ...

    Such a row is already one of the item's components, so it is never mapped. It is recognised by what
    it says, not by how it looks (a coloured fill is not a rule): it has no serial number, it follows a
    numbered item directly (or another such row of it) under the same heading, and the item carries a
    client price (a rate or amount in the BOQ's rate / amount / CC rate columns) while the row carries
    none. An unpriced BOQ, or an unnumbered row with a client price of its own, is left as it is: there
    such a row may well be an item of its own. The rows also travel with their item when the final BOQ
    is regrouped by location (breakdown_of)."""
    owner: SalesLine | None = None
    for line in lines:
        x = line.row
        if x.cust_ref:  # a numbered item: it may open a build-up
            owner = line if (x.client_priced and x.qty_state == "valid" and not x.non_billable) else None
            continue
        if owner is None:
            continue
        same_heading = [a.row for a in line.ancestors] == [a.row for a in owner.ancestors]
        if not same_heading or x.client_priced or x.non_billable or x.breakdown_of:
            owner = None
            continue
        x.part_of, x.part_of_ref = owner.row.row, owner.row.cust_ref
        x.breakdown_of = owner.row.row


def link_siblings(lines: list["SalesLine"]) -> None:
    """Remember each line's neighbour above it under the same heading, so a fragment such as
    "Air Qty: 6000 CFM" can borrow the item it describes."""
    for before, line in zip(lines, lines[1:]):
        same = [a.unique_no for a in line.ancestors[:1]] == [a.unique_no for a in before.ancestors[:1]]
        line.previous = before if same else None


@dataclass
class ParsedBoq:
    sheet: str
    header_row: int
    rows: list[BoqRow]
    lines: list[SalesLine]
    warnings: list[str]
    layout: dict | None = None
    locations: object = None  # LocationPlan of a generic BOQ with floor / level quantities, else None


def _s(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        # Float noise from Excel (1.2000000000000002) is read back as the number typed (1.2).
        return str(int(v)) if v.is_integer() else f"{v:.12g}"
    return str(v).strip()


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def derive_parent(unique_no: str) -> str:
    return unique_no.rsplit(".", 1)[0] if "." in unique_no else ""


LETTER_REF_RE = re.compile(r"^[A-Z][.)]?$")


def _number_by_order(rows: list[BoqRow]) -> None:
    """Give every row of an unnumbered Sales BOM a dotted Unique No / ParentUniqueNo from row order.

    Sections nest by their Cust Ref No. ("1" > "1.2"); a capital letter ("A") opens a top-level
    group; an unnumbered section right below another section is a note of it, and one below a line
    a note of the innermost numbered section. The first row, when it is a section, is the project
    root. Lines sit under the innermost open section; components and other rows under the line
    above them."""
    stack: list[tuple[float, BoqRow]] = []  # open sections, outermost first
    counts: dict[str, int] = {}
    line: BoqRow | None = None
    prev_section = False

    def place(x: BoqRow, parent: BoqRow | None) -> None:
        p = parent.unique_no if parent else ""
        counts[p] = counts.get(p, 0) + 1
        x.parent_no, x.unique_no = p, f"{p}.{counts[p]}" if p else str(counts[p])

    for i, x in enumerate(rows):
        section = x.sales_item != "Y" and "section" in (x.cost_sheet_type.lower(), x.uom.lower())
        if section:
            if i == 0:
                level = -1.0
            else:
                lvl = _serial_level(x.cust_ref)
                if lvl is not None:
                    level = float(lvl)
                elif LETTER_REF_RE.match(x.cust_ref.strip()):
                    level = 0.0
                elif prev_section and stack:
                    level = stack[-1][0] + 0.5
                else:
                    level = max((lv for lv, _ in stack if lv.is_integer()), default=-1.0) + 0.5
                while stack and stack[-1][0] >= level and stack[-1][0] > -1:
                    stack.pop()
            place(x, stack[-1][1] if stack else None)
            stack.append((level, x))
            line, prev_section = None, True
            continue
        prev_section = False
        if x.sales_item == "Y":
            place(x, stack[-1][1] if stack else None)
            line = x
        else:
            place(x, line or (stack[-1][1] if stack else None))


def parse_boq(path: str | Path, sheet: str = "Sales BOM", layout: dict | None = None) -> ParsedBoq:
    """Parse one worksheet. Without a layout, the format is detected from the sheet itself."""
    wb = open_values(path)
    if sheet not in wb.sheetnames:
        wb.close()
        raise WorkbookError(f"Worksheet not found: {sheet}")
    ws = wb[sheet]
    if layout is None:
        layout = detect_layout(ws)
    if layout.get("format") == "generic":
        try:
            return parse_generic(ws, layout)
        finally:
            wb.close()
    found = find_header(ws, BOQ_REQUIRED)
    if not found:
        wb.close()
        raise WorkbookError(f"{sheet}: required columns are missing")
    header_row, header = found
    col = {name: i for i, name in enumerate(header) if name}

    def at(values, name):
        i = col.get(name)
        return values[i] if i is not None and i < len(values) else None

    rows: list[BoqRow] = []
    warnings: list[str] = []
    data = list(ws.iter_rows(min_row=header_row + 1, values_only=True))
    wb.close()
    learned = _learned_units(data, lambda v: at(v, "Qty UOM"), lambda v: at(v, "Billable Qty"))
    # A working copy of the template: Kytes has not numbered it yet, so no row has a Unique No.
    # Its hierarchy is then read from row order and Cust Ref No. (see _number_by_order).
    by_order = not any(_s(at(v, "Unique No")) for v in data)
    for r, v in enumerate(data, start=header_row + 1):
        uno = _s(at(v, "Unique No"))
        if not uno and by_order:
            if not (_s(at(v, "Item Brief")) or _s(at(v, "Description")) or _s(at(v, "Item No."))
                    or _s(at(v, "ClassName")) in CHILD_CLASSES):
                continue  # an empty placeholder row of the template
        elif not uno:
            if _s(at(v, "Item Brief")):
                warnings.append(f"Row {r}: Item Brief present but Unique No is blank; row ignored")
            continue
        rows.append(BoqRow(
            row=r, unique_no=uno,
            parent_no=_s(at(v, "ParentUniqueNo")) or derive_parent(uno),
            cust_ref=_s(at(v, "Cust Ref No.")), item_brief=_s(at(v, "Item Brief")),
            description=_s(at(v, "Description")), sales_item=_s(at(v, "Sales Item")).upper(),
            cost_sheet_type=_s(at(v, "Cost Sheet Type")), cost=_f(at(v, "Cost")),
            class_name=_s(at(v, "ClassName")), item_no=_s(at(v, "Item No.")),
            **_unit_qty(at(v, "Qty UOM"), at(v, "Billable Qty"), learned),
        ))
        if any(billing.in_cell(at(v, n)) for n in ("Item Type", "Qty UOM", "Billable Qty", "Cost Sheet Type",
                                                   "Remarks", "Cust Ref No.")):
            rows[-1].non_billable = f"{billing.LABEL}: its row is marked non-billable"
    if by_order and rows:
        _number_by_order(rows)
        warnings.append("Unique No is blank on every row (not yet numbered by Kytes); the BOQ hierarchy "
                        "was read from row order and Cust Ref No.")
    warnings.extend(_unit_qty_warnings(rows))

    by_no: dict[str, BoqRow] = {}
    for x in rows:
        if x.unique_no in by_no:
            warnings.append(f"Row {x.row}: duplicate Unique No {x.unique_no}")
        by_no.setdefault(x.unique_no, x)

    def chain(x: BoqRow) -> list[BoqRow]:
        out, seen, cur = [], {x.unique_no}, x.parent_no
        while cur and cur in by_no and cur not in seen:
            seen.add(cur)
            out.append(by_no[cur])
            cur = by_no[cur].parent_no
        return out

    lines: list[SalesLine] = []
    line_by_no: dict[str, SalesLine] = {}
    for x in rows:
        if x.sales_item == "Y":
            # The root row (no parent) is the project/site title, not a scope description. Headings
            # directly under it ("36  Ductable Ceiling Suspended FCU") are, and so are Section rows
            # some templates mark as Sales Item = Y.
            anc = [a for a in chain(x) if a.parent_no and (a.sales_item != "Y" or a.cost_sheet_type == "Section")]
            line = SalesLine(row=x, ancestors=anc, last_row=x.row)
            lines.append(line)
            line_by_no[x.unique_no] = line

    for x in rows:
        if x.class_name in CHILD_CLASSES or x.item_no:
            owner = next((line_by_no[a.unique_no] for a in chain(x) if a.unique_no in line_by_no), None)
            if owner is None:
                warnings.append(f"Row {x.row}: component {x.item_no or x.item_brief} has no parent sales line")
                continue
            owner.children.append(x)
            owner.last_row = max(owner.last_row, x.row)
    link_siblings(lines)
    mark_non_billable(lines)
    return ParsedBoq(sheet, header_row, rows, lines, warnings, {"format": "sales_bom", "sheet": sheet,
                                                                "header_row": header_row})


# ---------------- any other BOQ layout ----------------

TOTAL_RE = re.compile(r"^\s*(grand\s+|sub[\s-]*|page\s+)?total\b|carried\s+(forward|over)|brought\s+forward|"
                      r"^\s*[cb]\s*/\s*f\b", re.I)
SPEC_RE = re.compile(r"^\s*([-•*>]|(make|model|brand|capacity|size|rating|type|note|nb|remarks?|refrigerant|"
                     r"power\s+supply|airflow|warranty)\b\s*[:\-])", re.I)
DOTTED_RE = re.compile(r"^\d+(\.\d+)*\.?$")
BASIC_RE = re.compile(r"^\s*basic\b.{0,25}$", re.I)


def _num(v) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        t = v.replace(",", "").strip()
        try:
            return float(t)
        except ValueError:
            return None
    return None


def _serial_level(serial: str) -> int | None:
    """'2' -> 1, '2.3' -> 2, '2.3.1' -> 3; letters and roman numerals have no level of their own."""
    s = serial.strip().rstrip(".")
    if not s or not DOTTED_RE.match(s):
        return None
    while s.endswith(".0") and s.count(".") > 0:  # "2.0" is section 2
        s = s[:-2]
    return s.count(".") + 1


def _is_title(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(text) <= 80 and len(letters) >= 3 and all(c.isupper() for c in letters)


def component_class(item_no: str) -> str:
    """Item Master convention: IN- numbers are installation items, everything else a component."""
    return "Installation" if item_no.upper().startswith("IN-") else "Component"


def parse_generic(ws, layout: dict, require_unit_qty: bool = True) -> ParsedBoq:
    """Lines are rows with a description and a quantity (or unit/rate); rows with a description
    and no quantity are headings that give the following lines their context, or, directly
    under a line, specifications of that line. A row with an Item Master number in the
    component column (written by this app's export, or present in a historical BOQ) is a
    component of the line above it. Nothing is assumed about row positions.

    require_unit_qty=False reads historical BOQs, where only the hierarchy matters."""
    problems = validate_layout(layout, require_unit_qty)
    if problems:
        raise WorkbookError(" ".join(problems))
    cols = {k: v for k, v in (layout.get("columns") or {}).items() if v is not None}
    header_row = int(layout["header_row"])

    def at(values, role):
        i = cols.get(role)
        return values[i] if i is not None and i < len(values) else None

    rows: list[BoqRow] = []
    lines: list[SalesLine] = []
    warnings: list[str] = []
    stack: list[tuple[int, BoqRow, bool]] = []  # open headings: (level, row, numbered or a TITLE)
    prev_kind = ""
    blocks = NonBillableBlocks()
    breakdown = CostBreakdown()
    last_line: SalesLine | None = None
    has_qty = "quantity" in cols
    data = list(ws.iter_rows(min_row=header_row + 1, values_only=True))
    learned = _learned_units(data, lambda v: at(v, "unit"), lambda v: at(v, "quantity")) \
        if "unit" in cols and has_qty else frozenset()
    # Floor / level / block quantities beside the quantity column (locations.py), read for every row of
    # the sheet so items of one level are found wherever they sit.
    plan = None
    if has_qty and require_unit_qty and layout.get("locations"):
        # A combined BOQ names its location columns itself; its quantity column is each item's total.
        plan = LocationPlan("", [Location(x["column"], x["name"]) for x in layout["locations"]], cols["quantity"])
    elif has_qty and require_unit_qty:
        head = [list(x) for x in ws.iter_rows(min_row=1, max_row=header_row + 1, values_only=True)]
        plan, note = find_plan(head, header_row, cols["quantity"])
        if note:
            warnings.append(note)
    row_figures: dict[int, list[float]] = {}
    figure_problems: dict[int, str] = {}
    # Columns holding the client's price: rate / amount headings and the CC (or SRM / IRM) rates (see
    # mark_build_up). HTL's own cost columns (OC, SR / IR) are not among them.
    price_cols = {i for i, h in enumerate(layout.get("headers") or [])
                  if role_score(h, "rate") > 0 or role_score(h, "amount") > 0
                  or (rate_key(h) or "").startswith("cc_") or srm_irm_key(h)}
    for i in (cols.get("rate"), cols.get("amount")):
        if i is not None:
            price_cols.add(i)
    for r, v in enumerate(data, start=header_row + 1):
        desc = _s(at(v, "description"))
        mapped = _s(at(v, "mapped_item_no"))
        # A component row under its item: no quantity and no unit, or (as exported by this app) the
        # item's own quantity and unit repeated, with no serial number of its own.
        unit_here = _s(at(v, "unit"))
        # (In a BOQ whose quantity is the sum of its location columns, the quantity column's own figure.)
        want_qty = None if last_line is None else (
            last_line.row.column_qty if last_line.row.qty_from_locations else last_line.row.billable_qty)
        here = quantity_state(at(v, "quantity"))[0]
        repeats_parent = (last_line is not None and not _s(at(v, "serial"))
                          and unit_here.lower() in ("", last_line.row.uom.lower())
                          and ((here in ("valid", "zero") and _num(at(v, "quantity")) == want_qty)
                               or (here == "missing" and want_qty is None)))
        below = layout.get("components_below") or repeats_parent or (
            quantity_state(at(v, "quantity"))[0] == "missing" and not _s(at(v, "unit")))
        if mapped and last_line is not None and below:
            # A component row under its BOQ item: one Item Master number, its brief, its type.
            for no in [x.strip() for x in mapped.splitlines() if x.strip()]:
                last_line.children.append(BoqRow(
                    r, f"{last_line.row.unique_no}.{len(last_line.children) + 1}", last_line.row.unique_no, "",
                    desc, "", "N", _s(at(v, "cost_sheet_type")), 0, "", 0, component_class(no), no))
            last_line.last_row = r
            prev_kind = "component"
            continue
        if all(x in (None, "") or (isinstance(x, str) and not x.strip()) for x in v):
            blocks.blank()
        if not desc or desc.replace(".", "").isdigit():
            continue
        if _s(at(v, "group")):
            # A worksheet of a combined BOQ (combine.py): the heading above everything of that sheet.
            row = BoqRow(row=r, unique_no=f"R{r}", parent_no="", cust_ref="", item_brief="", description=desc,
                         sales_item="N", cost_sheet_type="", billable_qty=0.0, uom="", cost=0.0, class_name="",
                         item_no="")
            rows.append(row)
            stack[:] = [(-1, row, True)]
            blocks.new_sheet()
            last_line, prev_kind = None, "heading"
            continue
        if TOTAL_RE.search(desc):
            prev_kind = "total"
            continue
        serial = _s(at(v, "serial"))
        # Unit and quantity, a clear interchange of the two cells corrected (units.py). Only when
        # both columns are known: with one of them missing there is nothing to interchange.
        qty_cell, column_qty, from_locations = at(v, "quantity"), None, False
        if plan is not None:
            figs, problem = plan.figures(v)
            if problem:
                figure_problems[r] = problem
            elif figs:
                row_figures[r] = figs
                if plan.total_column is None:  # no total column: the item's quantity is its locations' sum
                    column_qty, qty_cell, from_locations = _num(qty_cell), sum(figs), True
            if plan.total_column not in (None, cols["quantity"]):  # the total sits beside the quantity column
                qty_cell = v[plan.total_column] if plan.total_column < len(v) else None
        uq = _unit_qty(at(v, "unit"), qty_cell, learned, detect="unit" in cols and has_qty)
        qty_state, unit = uq["qty_state"], uq["uom"]
        rate, amount = _num(at(v, "rate")), _num(at(v, "amount"))
        # Headings never carry a unit, quantity or price; an item does even when its quantity is 0
        # (not required in this revision of the BOQ, but still a line the client prices).
        # A row with any of these is a BOQ item, even if its unit or quantity is missing: it is then
        # listed as skipped, not taken for a heading. Headings have none of them.
        is_line = bool(qty_state != "missing" or unit or (rate and rate > 0) or (amount and amount > 0))
        row = BoqRow(row=r, unique_no=serial or f"R{r}", parent_no="", cust_ref=serial, item_brief="",
                     description=desc, sales_item="Y" if is_line else "N",
                     cost_sheet_type=_s(at(v, "cost_sheet_type")), cost=0.0, class_name="", item_no="", **uq)
        if any(billing.in_cell(x) for i, x in enumerate(v) if i != cols["description"]):
            row.non_billable = f"{billing.LABEL}: its row is marked non-billable"
        row.qty_from_locations, row.column_qty = from_locations, column_qty
        row.priced = bool((rate and rate > 0) or (amount and amount > 0))
        row.client_priced = any((_num(v[i]) or 0) > 0 for i in price_cols if i < len(v))
        rows.append(row)
        if is_line:
            if DOTTED_RE.match(serial):
                _close_cost_blocks(stack)
            breakdown.line(row, bool(DOTTED_RE.match(serial)), [a for _, a, _ in stack])
            row.parent_row = stack[-1][1].row if stack else 0
            line = SalesLine(row=row, ancestors=[a for _, a, _ in reversed(stack)], last_row=r)
            # Older exports listed the components in cells on the item's own row.
            for no in [x.strip() for x in mapped.splitlines() if x.strip()]:
                line.children.append(BoqRow(r, f"{row.unique_no}.*", row.unique_no, "", "", "", "N",
                                            _s(at(v, "cost_sheet_type")).splitlines()[0] if _s(at(v, "cost_sheet_type")) else "",
                                            0, unit, 0, component_class(no), no))
            blocks.row(row, serial, True, [a for _, a, _ in stack])
            lines.append(line)
            last_line, prev_kind = line, "line"
            continue
        if last_line is not None and prev_kind in ("line", "spec") and SPEC_RE.match(desc):
            last_line.row.extra = f"{last_line.row.extra}; {desc}".strip("; ")
            last_line.row.specs.append(desc)
            last_line.last_row = r  # components go below the item's specification rows
            prev_kind = "spec"
            continue
        # A heading: its depth comes from the serial number when it has one, else from the order.
        level = _serial_level(serial)
        if level is None and _is_cost_block(desc):
            level = _cost_block_level(stack)
        if level is None:
            if _is_title(desc):
                level = 0
            elif prev_kind == "heading" and stack and not stack[-1][2]:
                level = stack[-1][0]  # paragraph after paragraph: the next note, not a deeper one
            elif prev_kind == "heading" and stack:
                level = stack[-1][0] + 1
            else:
                level = stack[-1][0] if stack else 1
        level = max(level, 0)  # only a combined BOQ's worksheet row (level -1) sits above titles
        while stack and stack[-1][0] >= level:
            stack.pop()
        row.parent_row = stack[-1][1].row if stack else 0
        blocks.row(row, serial, False, [a for _, a, _ in stack])
        breakdown.heading(row, bool(DOTTED_RE.match(serial)), [a for _, a, _ in stack])
        stack.append((level, row, _serial_level(serial) is not None or _is_title(desc)))
        prev_kind = "heading"

    if not lines:
        unit_hint = "quantity" if has_qty else "unit, rate or amount"
        warnings.append(f"No BOQ items were found: no row below the headings has a {unit_hint} value.")
    warnings.extend(_unit_qty_warnings(rows))
    mark_build_up(lines)
    if plan is not None:
        plan = _assign_figures(plan, lines, row_figures, figure_problems, warnings)
    link_siblings(lines)
    mark_non_billable(lines, by_heading=False)
    return ParsedBoq(ws.title, header_row, rows, lines, warnings, layout, locations=plan)


def _assign_figures(plan, lines: list[SalesLine], figures: dict[int, list[float]], problems: dict[int, str],
                    warnings: list[str]):
    """Each BOQ item's location figures, used only when they are clear (see locations.py)."""
    for line in lines:
        x = line.row
        if x.row in problems:
            plan.unsplit[x.row] = problems[x.row]
            continue
        figs = figures.get(x.row)
        if not figs:
            continue  # no location figures: the item stays as it is
        if plan.total_column is not None:
            total = x.billable_qty if x.qty_state in ("valid", "zero") else None
            if total is None:
                plan.unsplit[x.row] = f"its total quantity ('{x.qty_raw}') is not a number"
                continue
            if abs(sum(figs) - total) > 1e-6 * max(1.0, abs(total)):
                plan.unsplit[x.row] = (f"its location quantities ({' + '.join(f'{f:g}' for f in figs)} = "
                                       f"{sum(figs):g}) do not add up to its total {total:g}")
                continue
        plan.quantities[x.row] = figs
    if not plan.quantities and not plan.unsplit:
        return None
    if plan.quantities:
        warnings.append(f"Location-wise quantities found for {len(plan.quantities)} BOQ item(s): "
                        f"{plan.describe()}. The Kytes export groups these items by location.")
    if plan.unsplit:
        rows = sorted(plan.unsplit)
        listed = ", ".join(map(str, rows[:12])) + (f" and {len(rows) - 12} more" if len(rows) > 12 else "")
        warnings.append(f"Location-wise quantities of {len(rows)} BOQ item(s) are unclear (rows {listed}); they keep "
                        "their total quantity and are not grouped by location. Check them.")
    return plan
