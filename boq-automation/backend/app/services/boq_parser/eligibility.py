"""Which BOQ lines may be mapped to Item Master components.

Mandatory rule: a line is mapped only when it has BOTH a valid unit and a valid quantity,
checked on that line's own cells. Nothing is assumed or filled in from other rows.

  unit      blank, "-", "NA", "nil"                     -> missing
            0, "0.00", "0 Unit(s)", "0 Qty"             -> zero
            any other bare number                       -> not a unit (missing)
  quantity  blank or "-"                                -> missing
            text such as "LS", "Lot", "as reqd"         -> invalid (not a number)
            negative                                    -> invalid
            0, "0.00", "0 Qty", "0 Quantity", "0 Nos"   -> zero
            positive number                             -> valid

A line whose quantity or unit is zero is skipped entirely (status "zero"): it is not matched,
gets no suggestions or historical examples, never enters the review queue and is not a
mapping failure. Blank and missing values are not zero; they follow the missing-value rule.

A line marked non-billable (billing.py) is never mapped, whatever its unit and quantity: status
"non_billable". It stays in the BOQ and the final export, without components.

A line that is the cost build-up of the numbered item above it ("Hiwall Unit Rate", "Drain Pump" under
"2.3 TR Hiwall"; see parser.mark_build_up) is already a component of that item and is never mapped:
status "skipped", with the item it belongs to as the reason. It stays in the BOQ and the final export.

Exception: a line whose quantity is 0 or "RO" (rate only) but which carries a price (a rate,
amount or cost above 0) is mapped. Only a 0 / RO quantity with no price is skipped.
"""
import re
from dataclasses import dataclass

SKIP_LABEL = "Skipped – Unit/Quantity Missing"
ZERO_RULES = ("review", "skip")  # kept for older run settings; zero is always skipped now
_BLANK = {"", "-", "--", "—", "–", "na", "n/a", "nil", "none", "null", "."}
# A number, optionally followed by a word that only names the column ("0 Qty", "0 Units").
_NUMBER_WORD = re.compile(r"^\s*([+-]?\d+(?:[.,]\d+)*|[+-]?\.\d+)\s*(qty|qtys|quantity|quantities|units?|nos?|no\.)?\.?\s*$",
                          re.IGNORECASE)
_RATE_ONLY = re.compile(r"^\s*(r\s*\.?\s*o\s*\.?|rate\s*only)\s*$", re.IGNORECASE)

ZERO_MESSAGES = {
    "quantity": "No components could be added because the quantity is 0.",
    "unit": "No components could be added because the unit is 0.",
    "both": "No components could be added because both quantity and unit are 0.",
}


def _number(text: str) -> float | None:
    """The numeric value of a cell written as a number (optionally with a column word), else None."""
    m = _NUMBER_WORD.match(text or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def unit_is_zero(unit) -> bool:
    """The unit cell holds zero: numeric 0, "0", "0.00", "0 Unit", "0 Units", "0 Qty"."""
    if isinstance(unit, bool) or unit is None:
        return False
    if isinstance(unit, (int, float)):
        return float(unit) == 0
    value = _number(str(unit))
    return value is not None and value == 0


def unit_valid(unit: str) -> bool:
    t = (unit or "").strip()
    if t.lower() in _BLANK:
        return False
    try:
        float(t.replace(",", ""))
        return False  # a number in the unit column is not a unit
    except ValueError:
        return True


def quantity_state(raw) -> tuple[str, float]:
    """(state, value) with state one of valid | zero | missing | invalid."""
    if raw is None or isinstance(raw, bool):
        return "missing", 0.0
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        text = str(raw).strip()
        if text.lower() in _BLANK:
            return "missing", 0.0
        try:
            value = float(text.replace(",", ""))
        except ValueError:
            # "0 Qty", "0 Quantity": zero with the column's name written next to it. Other
            # numbers with words stay invalid, exactly as before.
            if _number(text) == 0:
                return "zero", 0.0
            return "invalid", 0.0
    if value < 0:
        return "invalid", value
    return ("zero" if value == 0 else "valid"), value


@dataclass
class Eligibility:
    eligible: bool
    reason: str = ""  # why it was skipped, shown to the engineer
    flag: str = ""  # added to every suggestion when the line is mapped with a caveat (none at present)
    zero: str = ""  # "quantity" | "unit" | "both" when skipped because of a zero
    non_billable: bool = False
    part_of: bool = False  # the cost build-up of the numbered item above it (parser.mark_build_up)


def is_rate_only(qty_raw) -> bool:
    """The quantity cell says "RO" / "R.O." / "Rate Only": the client wants a price, not a quantity."""
    return bool(_RATE_ONLY.match(str(qty_raw or "")))


def check(unit: str, qty_state: str, qty_raw: str, zero_rule: str = "skip", priced: bool = False) -> Eligibility:
    """zero_rule is accepted for older callers and ignored: a zero quantity is always skipped,
    unless the line is priced (a rate, amount or cost above 0): a quantity of 0 or "RO" (rate only)
    on a priced line is mapped. With no price it is skipped exactly as before."""
    if priced and (qty_state == "zero" or (qty_state == "invalid" and is_rate_only(qty_raw))):
        qty_state = "valid"  # the quantity check is passed; the unit is still checked as usual
    zero_unit = unit_is_zero(unit)
    zero_qty = qty_state == "zero"
    problems = []
    if not zero_unit and not unit_valid(unit):
        problems.append("unit is blank" if not (unit or "").strip() else f"unit \"{unit.strip()}\" is not a unit")
    if qty_state == "missing":
        problems.append("quantity is blank")
    elif qty_state == "invalid":
        problems.append(f"quantity \"{qty_raw}\" is not a valid number")
    if problems:  # blank or invalid values: the existing missing-value rule, whatever else is zero
        return Eligibility(False, f"{SKIP_LABEL}: {'; '.join(problems)}")
    if zero_unit or zero_qty:
        which = "both" if zero_unit and zero_qty else "unit" if zero_unit else "quantity"
        return Eligibility(False, ZERO_MESSAGES[which], zero=which)
    return Eligibility(True)


def check_row(row) -> Eligibility:
    """check() for a parsed BoqRow, carrying its Unit/Qty interchange note (see units.py).

    A corrected interchange is checked on the corrected values and, when mapped, every suggestion
    carries the note so the engineer sees where the quantity came from. A possible interchange
    that was not corrected keeps the existing rule, and the skip reason says what to check."""
    if getattr(row, "non_billable", ""):
        return Eligibility(False, row.non_billable, non_billable=True)
    if getattr(row, "part_of", 0):
        ref = getattr(row, "part_of_ref", "") or f"row {row.part_of}"
        return Eligibility(False, f"Part of BOQ item {ref}: one of the components it is built from, "
                                  "so it is not mapped on its own", part_of=True)
    priced = bool(getattr(row, "priced", False) or (getattr(row, "cost", 0) or 0) > 0)
    ok = check(row.uom, row.qty_state, row.qty_raw, priced=priced)
    note = getattr(row, "unit_qty_note", "")
    fix = getattr(row, "unit_qty_fix", "")
    if not note:
        return ok
    if ok.eligible and fix == "swapped":
        ok.flag = note
    elif not ok.eligible:
        ok.reason = f"{ok.reason} {note}" if fix == "review" else f"{ok.reason} ({note})"
    return ok
