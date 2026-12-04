"""BOQ items marked non-billable: they stay in the BOQ but are never mapped to components.

An item is non-billable when it is marked "non-billable" or "NB":

  in words      "Non-Billable", "non billable", "Nonbillable" in its description, a specification
                row, or a short heading above it
  as an NB tag  in a description or short heading: "(NB)", "[NB]", "... - NB", "NB item"
  in a cell     a cell of the row (quantity, unit, rate, remarks ...) holding just "NB" or
                saying non-billable

"NB" is also nominal bore in piping ("100 NB pipe", "25 mm (NB)"), so a bare NB inside a
description never counts, nor a tag that follows a size. A column heading such as "Non-Billable
Rate" is not a mark.
"""
import re

LABEL = "Non-billable item"
HEADING_LIMIT = 80  # a longer paragraph that mentions the words is a note, not a mark on what follows

_WORDS = re.compile(r"\bnon[\s\-–_]*bill?able\b(?![\s\-]*(?:rate|amount|amt|qty|quantity|price|column|value)s?\b)",
                    re.I)
_NB = r"N\.?\s?B\.?"
# After a size, NB is nominal bore: "100 (NB)", "25mm - NB", '2" (NB)', "dia (NB)".
_NOT_A_SIZE = r"(?<![\d\"”'])(?<![\d\"”'] )(?<!mm)(?<!mm )(?<!MM)(?<!MM )(?<!(?i:dia))(?<!(?i:dia) )"
_TAG = re.compile(rf"{_NOT_A_SIZE}(?:\(\s*{_NB}\s*\)|\[\s*{_NB}\s*\])"
                  rf"|{_NOT_A_SIZE}\s[-–—/]\s*{_NB}\s*$"
                  rf"|^\s*{_NB}\s*$"
                  rf"|{_NOT_A_SIZE}(?<![A-Za-z])NB\s+(?i:items?)\b")
_CELL = re.compile(rf"^\s*[(\[]?\s*{_NB}\s*[)\]]?(?:\s+items?)?\s*$", re.I)
_CELL_LIMIT = 60


def in_text(text: str) -> bool:
    """A description or heading that marks itself non-billable."""
    t = " ".join(str(text or "").split())
    return bool(_WORDS.search(t) or _TAG.search(t))


def in_heading(text: str) -> bool:
    return len(" ".join(str(text or "").split())) <= HEADING_LIMIT and in_text(text)


def under(heading: str) -> str:
    name = " ".join(str(heading or "").split())[:60]
    return f"{LABEL}: it is under \"{name}\", which is marked non-billable"


def in_cell(value) -> bool:
    """A cell other than the description that marks its row non-billable."""
    if not isinstance(value, str):
        return False
    t = " ".join(value.split())
    return bool(_CELL.match(t) or (len(t) <= _CELL_LIMIT and _WORDS.search(t)))
