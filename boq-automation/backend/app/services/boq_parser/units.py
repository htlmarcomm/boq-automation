"""Units of measurement, and BOQ rows whose Unit and Quantity cells were filled the wrong way round.

Some client BOQs carry the quantity in the Unit column and the unit in the Quantity column:

    Description        Unit   Qty
    Copper piping      25     RM      -> read as 25 RM
    Cable laying       100    MTR     -> read as 100 MTR

`interpret` reads one row's two cells and decides:

  ok        the cells are as they should be (or simply incomplete): nothing changes.
  swapped   the Unit cell holds a number and the Quantity cell a recognised unit: the number is
            the quantity and the text the unit. Only this exact pattern is corrected.
  review    the cells look interchanged but the text is not a recognised unit (or both cells hold
            numbers, or the unit sits in the Quantity column with no number beside it). Nothing is
            guessed: the row keeps its values and the note says what to check.

A unit is recognised when it is in the vocabulary below (after normalising case, dots, spaces,
superscripts, "per", plurals) or when the same BOQ's Unit column already uses it on rows whose
quantity is a number. So a BOQ that writes "Rmt." or "Cu.M" or a trade unit of its own is
understood from the sheet itself, not from a fixed list.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.boq_parser.eligibility import quantity_state

# Normalised spellings (upper case, no spaces, dots, hyphens, apostrophes). Plurals ending in S
# are recognised from their singular, so "SETS", "BAGS", "KGS" need not be listed.
KNOWN_UNITS = frozenset("""
NO NOS NUMBER NUM NR EA EACH PC PCE PCS PIECE UNIT SET PAIR PR LOT JOB LS LUMPSUM LUMP POINT PT
BAG BOX ROLL COIL LENGTH BUNDLE PKT PACKET DOZ DOZEN KIT MODULE CIRCUIT ITEM SHEET PANEL CARTON DRUM
CAN TIN BOTTLE TUBE PLATE STRIP CYLINDER ASSEMBLY ASSY LOOP RUN WAY
M MTR METER METRE MT RM RMT RMTR RUNNINGMETER RUNNINGMETRE RUNNINGMTR LM LMT LINEARMETER LINEARMETRE
RFT FT FOOT FEET RUNNINGFEET RUNNINGFOOT LF LFT MM CM KM INCH YD YARD
SQM SQMT SQMTR SQMETER SQMETRE SQRM SQRMT M2 SM SQ SQFT SFT SQF SQFEET SQFOOT SQYD SQUAREMETER
SQUAREMETRE SQUAREFEET SQUAREFOOT
CUM CUMT CUMTR CUMETER CUMETRE M3 CFT CUFT CUBICMETER CUBICMETRE CUBICFEET CUBICFOOT
L LTR LT LITRE LITER ML KL GAL GALLON
KG KILOGRAM KILO G GM GMS GRAM TON TONNE TONNES QTL QUINTAL LB LBS
DAY HR HOUR WEEK MONTH MTH YEAR YR VISIT SHIFT MANDAY MANHOUR
TR KW KVA HP KWH CFM RT BTU
""".split())

# A number as written in a cell: "25", "1,250.5", "  3 ".
_NUMBER = re.compile(r"^\s*[+-]?(\d+(,\d{2,3})*(\.\d*)?|\.\d+)\s*$")
_LETTERS = re.compile(r"[A-Z]")
_SUPERSCRIPT = str.maketrans({"²": "2", "³": "3"})


def unit_key(text) -> str:
    """'Sq. M' -> 'SQM', 'R.M.' -> 'RM', 'per m²' -> 'M2', "No's" -> 'NOS'."""
    t = str(text or "").translate(_SUPERSCRIPT).upper().strip()
    t = re.sub(r"^PER\s+", "", t)
    return re.sub(r"[\s.\-_'’`]+", "", t)


def is_unit(text, learned: frozenset[str] | set[str] = frozenset()) -> bool:
    """Whether text names a unit of measurement (vocabulary or a unit this BOQ already uses)."""
    key = unit_key(text)
    if not key or not _LETTERS.search(key) or len(key) > 20:
        return False
    for k in (key, key[:-1] if key.endswith("S") and len(key) > 2 else None,
              key[:-2] if key.endswith("ES") and len(key) > 3 else None):
        if k and (k in KNOWN_UNITS or k in learned):
            return True
    return False


def learnable_unit(unit_cell, qty_cell) -> str:
    """The unit key a correctly filled row teaches (text unit beside a numeric quantity), else ''."""
    if not isinstance(unit_cell, str) or _number(unit_cell) is not None:
        return ""
    if quantity_state(qty_cell)[0] != "valid":
        return ""
    key = unit_key(unit_cell)
    return key if key and _LETTERS.search(key) and len(key) <= 10 else ""


def _number(v) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and _NUMBER.match(v):
        return float(v.replace(",", ""))
    return None


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


@dataclass
class UnitQty:
    unit_cell: object  # the cell under the Unit heading, exactly as read
    qty_cell: object  # the cell under the Quantity heading, exactly as read
    status: str = "ok"  # ok | swapped | review
    note: str = ""

    @property
    def unit(self) -> str:
        """The unit to use: the Quantity cell's text when swapped, else the Unit cell."""
        return _text(self.qty_cell if self.status == "swapped" else self.unit_cell)

    @property
    def qty(self):
        """The quantity cell to use: the Unit cell's number when swapped, else the Quantity cell."""
        return self.unit_cell if self.status == "swapped" else self.qty_cell


def interpret(unit_cell, qty_cell, learned: frozenset[str] | set[str] = frozenset()) -> UnitQty:
    """Read one row's Unit and Quantity cells, correcting only a clear interchange."""
    out = UnitQty(unit_cell, qty_cell)
    unit_num, qty_num = _number(unit_cell), _number(qty_cell)
    unit_txt, qty_txt = _text(unit_cell), _text(qty_cell)
    qty_is_unit = qty_num is None and is_unit(qty_txt, learned)
    if unit_num is not None and qty_is_unit and unit_num >= 0:
        out.status = "swapped"
        out.note = (f"Unit and Qty were interchanged in the BOQ (Unit \"{unit_txt}\", Qty \"{qty_txt}\"); "
                    f"read as quantity {unit_num:g} {qty_txt}.")
    elif unit_num is not None and qty_is_unit:
        out.status = "review"
        out.note = (f"Unit \"{unit_txt}\" and Qty \"{qty_txt}\" look interchanged, but {unit_txt} is not a valid "
                    "quantity; check this row.")
    elif unit_num is not None and qty_txt and qty_num is None and quantity_state(qty_cell)[0] == "invalid":
        out.status = "review"
        out.note = (f"Unit \"{unit_txt}\" is a number and Qty \"{qty_txt}\" is not a recognised unit, so the two may "
                    "be interchanged; check this row.")
    elif unit_num is not None and qty_num is not None and unit_num != 0:
        out.status = "review"
        out.note = f"Unit \"{unit_txt}\" and Qty \"{qty_txt}\" are both numbers; check which is the quantity and add the unit."
    elif not unit_txt and qty_is_unit:
        out.status = "review"
        out.note = f"Qty \"{qty_txt}\" is a unit and the Unit column is blank; check the quantity of this row."
    return out


# Spellings of one unit, so "Nos." and "EACH", or "RMT" and "Mtr", are not reported as different.
# Units that measure the same thing on different scales (RMT and RFT, SQMT and SQFT) stay different:
# the quantity would need converting. A Set is counted like Nos (a set is one countable item).
_SAME_UNIT = {
    "count": "NO NOS NUMBER NUM NR EA EACH PC PCE PCS PIECE UNIT SET ITEM",
    "pair": "PAIR PR",
    "lumpsum": "LOT JOB LS LUMPSUM LUMP",
    "point": "POINT PT",
    "metre": "M MTR METER METRE RM RMT RMTR RUNNINGMETER RUNNINGMETRE RUNNINGMTR LM LMT LINEARMETER LINEARMETRE",
    "feet": "RFT FT FOOT FEET RUNNINGFEET RUNNINGFOOT LF LFT",
    "sqm": "SQM SQMT SQMTR SQMETER SQMETRE SQRM SQRMT M2 SM SQUAREMETER SQUAREMETRE",
    "sqft": "SQFT SFT SQF SQFEET SQFOOT SQUAREFEET SQUAREFOOT",
    "cum": "CUM CUMT CUMTR CUMETER CUMETRE M3 CUBICMETER CUBICMETRE",
    "cft": "CFT CUFT CUBICFEET CUBICFOOT",
    "litre": "L LTR LT LITRE LITER",
    "kg": "KG KILOGRAM KILO",
}
_UNIT_OF = {k: name for name, keys in _SAME_UNIT.items() for k in keys.split()}


def same_unit_key(text) -> str:
    """One key per unit, whatever its spelling: 'Nos.', 'EACH', 'Sets' -> 'count'; 'Rmt' -> 'metre'.
    An unlisted unit is its normalised spelling (plural S dropped). '' when blank."""
    key = unit_key(text)
    if not key:
        return ""
    for k in (key, key[:-1] if key.endswith("S") and len(key) > 2 else None):
        if k and k in _UNIT_OF:
            return _UNIT_OF[k]
    return key[:-1] if key.endswith("S") and len(key) > 2 else key


def units_differ(line_unit, component_unit) -> bool:
    """Whether a component's Item Master unit is a different unit from the BOQ line's.
    Never when either side has no unit: nothing to compare."""
    a, b = same_unit_key(line_unit), same_unit_key(component_unit)
    return bool(a and b and a != b)
