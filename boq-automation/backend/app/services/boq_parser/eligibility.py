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
"""
import re
from dataclasses import dataclass

SKIP_LABEL = "Skipped – Unit/Quantity Missing"
ZERO_RULES = ("review", "skip")  # kept for older run settings; zero is always skipped now
_BLANK = {"", "-", "--", "—", "–", "na", "n/a", "nil", "none", "null", "."}
# A number, optionally followed by a word that only names the column ("0 Qty", "0 Units").
_NUMBER_WORD = re.compile(r"^\s*([+-]?\d+(?:[.,]\d+)*|[+-]?\.\d+)\s*(qty|qtys|quantity|quantities|units?|nos?|no\.)?\.?\s*$",
                          re.IGNORECASE)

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


def check(unit: str, qty_state: str, qty_raw: str, zero_rule: str = "skip") -> Eligibility:
    """zero_rule is accepted for older callers and ignored: a zero quantity is always skipped."""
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
    ok = check(row.uom, row.qty_state, row.qty_raw)
    note = getattr(row, "unit_qty_note", "")
    fix = getattr(row, "unit_qty_fix", "")
    if not note:
        return ok
    if ok.eligible and fix == "swapped":
        ok.flag = note
    elif not ok.eligible:
        ok.reason = f"{ok.reason} {note}" if fix == "review" else f"{ok.reason} ({note})"
    return ok
