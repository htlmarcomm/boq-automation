"""Location-wise quantities of a client BOQ (floors, levels, basements, blocks, wings, towers, zones).

Detection is driven by the sheet itself, never by project names or a fixed number of floors:

  * the quantity column the layout found is the anchor;
  * a heading merged over it ("Quantity", "As per Approved Qty") with labels below it ("Level 7 |
    Level 13 | Total", "3rd Floor | 4th Floor | 5th Floor") makes those labels the locations;
  * without such a heading, adjacent columns whose own header names a location ("L39 | L40 | QTY",
    "Basement 2 | Ground Floor | Total Qty") are the locations.

A "Total" column in the block (or a plain quantity column beside the locations) is the item's total
and the locations must add up to it. With no total at all ("Level 1 Qty | Level 2 Qty"), the item's
quantity is the sum of its locations.

Only the block of adjacent columns that holds the quantity column is read, so amount columns split
by the same floors are never taken for quantities. Nothing is guessed: repeated location headers or
more than one total give no locations and say why; a line whose figures are not numbers, or do not
add up to its total, keeps its total quantity, is not grouped by location and is named for review.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.boq_parser.layout import combined_headers

LOCATION_RE = re.compile(
    r"\b(?:FLOORS?|FLR|FL|LEVELS?|LVL|LEV|BASEMENTS?|BSMT|CELLAR|GROUND|STILT|PODIUM|TERRACE|ROOF|MEZZ\w*|"
    r"LOWER|UPPER|TOWERS?|BLOCKS?|BLDG|BUILDINGS?|WINGS?|ZONES?|PHASES?|SECTORS?|PLANT ROOM|"
    r"UNIT ?[A-Z0-9]+|CLUB ?HOUSE|AMENITY|PARKING|LOBBY|PENTHOUSE|ANNEX\w*)\b"
    r"|^(?:[LBGPTUW]|LG|UG|GF|FF|SF|TF|UB|LB)[- ]?\d{0,3}$|^\d{1,3}(?:ST|ND|RD|TH)\b|^(?:GF|FF|SF|TF)\b")
TOTAL_RE = re.compile(r"^\s*(?:TOTAL|TOTAL QTY|TOTAL QUANTITY|QTY TOTAL|QUANTITY TOTAL|TOTAL NOS|GRAND TOTAL|"
                      r"OVERALL|OVERALL QTY|SUM)\.?\s*$")
EXCLUDE_RE = re.compile(r"\b(?:UNIT|UOM|RATE|AMOUNT|PRICE|COST|VALUE|REMARKS?|DESCRIPTION|MAKE|MODEL|SUPPLY|"
                        r"INSTALL\w*|S ?NO|SR|HSN|SAC|GST|TAX)\b")
QTY_WORDS = re.compile(r"\b(?:QUANTITY|QUANTITIES|QTY|QTYS|QNTY|NOS)\b\.?", re.I)
_BLANK = {"", "-", "--", "—", "–", "nil", "na", "n/a"}


@dataclass
class Location:
    column: int  # 0-based
    name: str


@dataclass
class LocationPlan:
    """The locations of a sheet and each BOQ line's figures for them."""
    group: str  # the heading over the location columns, "" when there is none
    locations: list[Location]
    total_column: int | None  # None: no total, the item's quantity is the sum of its locations
    quantities: dict[int, list[float]] = field(default_factory=dict)  # sheet row -> figure per location
    unsplit: dict[int, str] = field(default_factory=dict)  # sheet row -> why its figures were not used

    @property
    def names(self) -> list[str]:
        return [x.name for x in self.locations]

    def describe(self) -> str:
        from openpyxl.utils import get_column_letter
        cols = ", ".join(f"{x.name} ({get_column_letter(x.column + 1)})" for x in self.locations)
        total = (f"; total in column {get_column_letter(self.total_column + 1)}" if self.total_column is not None
                 else "; no total column, so an item's quantity is the sum of its locations")
        return cols + total + (f" under '{self.group}'" if self.group else "")

    def figures(self, values) -> tuple[list[float] | None, str]:
        """(figure per location, problem) of one sheet row; (None, '') when it has no location figures."""
        out, problem = [], ""
        for loc in self.locations:
            v = values[loc.column] if loc.column < len(values) else None
            n = _num(v)
            if n is None and _text(v).lower() in _BLANK:
                n = 0.0
            elif n is None:
                problem = f"a location quantity ('{_text(v)}' under {loc.name}) is not a number"
            elif n < 0:
                problem = f"a location quantity ({n:g} under {loc.name}) is negative"
            out.append(n or 0.0)
        if problem:
            return None, problem
        return (out, "") if any(out) else (None, "")


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return re.sub(r"\s+", " ", str(v)).strip()


def _num(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).replace(",", "").strip()
    try:
        return float(t)
    except ValueError:
        return None


def _is_location(label: str) -> bool:
    core = QTY_WORDS.sub(" ", label.upper())
    core = re.sub(r"[^A-Z0-9 ]+", " ", core)
    return bool(LOCATION_RE.search(re.sub(r"\s+", " ", core).strip()))


def _name(label: str) -> str:
    """'Level 1 Qty' -> 'Level 1'; 'Qty - 3rd Floor' -> '3rd Floor'."""
    t = QTY_WORDS.sub(" ", label)
    t = re.sub(r"\s+", " ", t).strip(" -:/|()")
    return t or label.strip()


def _bands(head: list[list], header_row: int) -> list[tuple[list[str], list[str]]]:
    """(full header, own label) per column, for each reading of the header rows: the header row
    with a sub-header below it, or a heading merged in the row above it."""
    idx = header_row - 1
    plain = [_text(c) for c in head[idx]] if idx < len(head) else []
    out = []
    below = combined_headers(head, idx) if idx < len(head) else []
    if below and below != plain[:len(below)]:
        labels = [_text(c) for c in head[idx + 1]] if idx + 1 < len(head) else []
        out.append((below, [labels[i] if i < len(labels) and labels[i] else below[i] for i in range(len(below))]))
    if idx >= 1:
        above = combined_headers(head, idx - 1)
        top = [_text(c) for c in head[idx - 1]]
        if above and above != top[:len(above)]:
            out.append((above, [plain[i] if i < len(plain) and plain[i] else above[i] for i in range(len(above))]))
    out.append((plain, plain))
    return out


def find_plan(head: list[list], header_row: int, q: int) -> tuple[LocationPlan | None, str]:
    """The location columns around quantity column q, from the header rows (sheet rows 1..header_row+1).
    Returns (plan, note): no plan and no note for an ordinary BOQ; no plan and a note when location
    columns are there but cannot be used safely."""
    for full, label in _bands(head, header_row):
        if q >= len(full):
            continue

        def kind(c: int) -> str:
            lab = label[c] if c < len(label) else ""
            parent = full[c][:max(0, len(full[c]) - len(lab))] if full[c].endswith(lab) else ""
            if not lab:
                return "other"
            if EXCLUDE_RE.search(parent.upper()) or EXCLUDE_RE.search(LOCATION_RE.sub(" ", lab.upper())):
                return "excluded"
            if TOTAL_RE.match(re.sub(r"[^A-Z ]+", " ", lab.upper()).strip()) or \
                    TOTAL_RE.match(QTY_WORDS.sub(" ", lab.upper()).strip() or "-"):
                return "total"
            return "location" if _is_location(lab) else "other"

        lo = hi = q
        while lo - 1 >= 0 and kind(lo - 1) in ("location", "total"):
            lo -= 1
        while hi + 1 < len(full) and kind(hi + 1) in ("location", "total"):
            hi += 1
        run = range(lo, hi + 1)
        locs = [c for c in run if kind(c) == "location"]
        if len(locs) < 2:
            continue
        totals = [c for c in run if kind(c) == "total"]
        if kind(q) == "other":  # a plain quantity column beside the locations is their total
            totals = sorted(set(totals) | {q})
        group = full[q][:len(full[q]) - len(label[q])].strip() if full[q].endswith(label[q]) else ""
        if len(totals) > 1:
            return None, (f"More than one total column beside the location quantities ("
                          f"{', '.join(label[c] for c in totals)}); location-wise quantities were not used. "
                          "Review the BOQ layout.")
        names = [_name(label[c]) for c in locs]
        if len({n.lower() for n in names}) != len(names):
            return None, (f"Location headers repeat ({', '.join(names)}); location-wise quantities were not "
                          "used. Review the BOQ layout.")
        return LocationPlan(group, [Location(c, n) for c, n in zip(locs, names)],
                            totals[0] if totals else None), ""
    return None, ""
