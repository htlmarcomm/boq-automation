"""Several worksheets of one BOQ workbook, one below the other, as a single BOQ.

Client BOQs often split the scope over sheets (Electrical, Firefighting, Plumbing, ELV ...). The
engineer picks the sheets; each must have its columns known (detected or confirmed, see layout.py).
A new workbook is written next to the upload with one worksheet, COMBINED_SHEET:

  row 1         the headings below (one column per role any of the sheets has)
  per sheet     a group row holding the sheet's name (the top-level heading of everything under it),
                then the sheet's rows below its own heading row, cell for cell in each role's column

Sheets of one category (categories.py) are placed together; the final BOQ heads each category.
Floor / level quantities keep a column per location, and the quantity column holds each item's total.

A newly uploaded client BOQ has all its relevant sheets combined without being asked (see
review_sheets and auto_combine); every sheet left out is recorded with the reason.

The original file is never changed. Everything downstream (matching, review, the Kytes export)
reads the combined worksheet like any generic BOQ: parse_generic treats a group row as a heading
above every heading of that sheet, so each sheet becomes one section of the final BOQ.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import openpyxl

from app.services.boq_parser import billing
from app.services.boq_parser.categories import categorise
from app.services.boq_parser.layout import (
    ABOVE_HEADER as ABOVE, ROLES, SUPPLY_RATE_HEADERS, norm_header, supply_rate_columns, validate_layout,
)
from app.services.boq_parser.locations import find_plan
from app.services.boq_parser.parser import parse_boq
from app.services.excel_processor.workbook import WorkbookError, open_values

log = logging.getLogger(__name__)

COMBINED_SHEET = "Combined BOQ"
COMBINED_FILE = "combined_boq.xlsx"

# Written in this order; header text chosen so detect_layout and the Kytes export recognise them.
ROLE_HEADERS = {"serial": "Sr No", "description": "Description", "unit": "Unit", "quantity": "Qty",
                "rate": "Rate", "amount": "Amount", "cost_sheet_type": "Cost Sheet Type",
                "mapped_item_no": "Component Item No"}
# Further columns the Kytes export reads by heading (kytes._extra_cells), copied when a sheet has them.
EXTRA_HEADERS = {"remarks": ("Remarks", {"remarks", "remark", "notes", "note", "comments", "comment"}),
                 "payment_term": ("Payment Term", {"payment term"}),
                 "item_type": ("Item Type", {"item type"}),
                 "design_qty": ("Design Qty", {"design qty"}),
                 "non_billable_qty": ("Non Billable Qty", {"non billable qty"}),
                 # OC / CC supply rates, found by layout.supply_rate_columns (also on a row above the header).
                 "oc_rate_supply": (SUPPLY_RATE_HEADERS["oc_rate_supply"], set()),
                 "cc_rate_supply": (SUPPLY_RATE_HEADERS["cc_rate_supply"], set())}
BILLING_HEADER = "Billing"  # keeps a row's non-billable mark, whichever column of its sheet held it
GROUP_HEADER = "Source Sheet"
ROW_HEADER = "Source Row"
# Sheets that restate or accompany the BOQ: combining them would count the scope twice.
NOT_SCOPE = re.compile(r"\b(summary|abstract|recap\w*|cover|index|contents|instructions?|terms|conditions|"
                       r"(make|vendor)s?\s*list|list\s*of\s*(approved\s*)?(makes|vendors)|approved\s*makes)\b", re.I)


def sheet_problems(entry: dict | None, name: str) -> list[str]:
    """Why a worksheet cannot be combined yet ([] when it can)."""
    if entry is None:
        return [f"{name}: worksheet not found"]
    layout = entry.get("layout") or {}
    if entry.get("combined_from"):
        return [f"{name}: is itself a combination of sheets"]
    if layout.get("format") != "generic":
        return [f"{name}: only client BOQ layouts can be combined, not a Sales BOM template"]
    if layout.get("needs_mapping"):
        return [f"{name}: confirm its columns first"]
    return [f"{name}: {p}" for p in validate_layout(layout)]


def review_sheets(path: str | Path, entries: list[dict]) -> list[dict]:
    """Which worksheets of a client BOQ hold scope of their own. Returns the entries, each with
    "review": {"relevant", "reason", "confirm"}; confirm marks a sheet that looks like a BOQ but
    whose columns an engineer has to confirm before it can be read."""
    out = []
    for e in entries:
        lay = e.get("layout") or {}
        cols = lay.get("columns") or {}
        relevant, confirm, reason = False, False, ""
        if e.get("combined_from"):
            out.append(e)
            continue
        if lay.get("format") != "generic":
            reason = "Sales BOM template"
        elif e.get("state", "visible") != "visible":
            reason = "Hidden sheet"
        elif NOT_SCOPE.search(e["name"].replace("_", " ")):
            reason = "Looks like a summary or information sheet"
        elif (e.get("rows") or 0) <= 1 or cols.get("description") is None or not lay.get("header_row"):
            reason = "No BOQ table found"
        elif cols.get("unit") is None and cols.get("quantity") is None:
            reason = "No unit or quantity column"
        elif lay.get("needs_mapping") or validate_layout(lay):
            confirm, reason = True, "Confirm its columns to include it"
        else:
            try:
                lines = parse_boq(path, e["name"], lay).lines
            except WorkbookError as err:
                lines, reason = [], str(err)
            if any(l.row.uom or l.row.qty_state != "missing" for l in lines):
                relevant = True
            else:
                reason = reason or "No BOQ items found"
        out.append({**e, "review": {"relevant": relevant, "reason": reason, "confirm": confirm}})
    return out


def auto_combine(path: str | Path, sheets: list[dict], selected: str, project_type: str = "") -> tuple[list[dict], str]:
    """The sheets entries and selected sheet of a newly stored workbook: every relevant sheet of a
    client BOQ processed together. A workbook with a Sales BOM sheet is the company's own template
    and is left as detected."""
    if any(s.get("is_sales_bom") for s in sheets):
        return sheets, selected
    sheets = review_sheets(path, sheets)
    relevant = [s for s in sheets if (s.get("review") or {}).get("relevant")]
    if len(relevant) < 2:
        if relevant and not any(s["name"] == selected for s in relevant):
            selected = relevant[0]["name"]
        return sheets, selected
    try:
        layout = combine_sheets(path, relevant, Path(path).parent / COMBINED_FILE, project_type)
    except WorkbookError:
        log.exception("The worksheets of %s could not be combined", Path(path).name)
        return sheets, selected
    return sheets + [combined_entry(layout)], COMBINED_SHEET


def combine_sheets(path: str | Path, entries: list[dict], out_path: str | Path, project_type: str = "") -> dict:
    """Write the combined workbook. entries: upload.sheets entries, in the order wanted (sheets of
    one category are brought together). Returns the layout of the combined worksheet."""
    if len(entries) < 2:
        raise WorkbookError("Choose at least two worksheets to combine.")
    problems = [p for e in entries for p in sheet_problems(e, e.get("name", "?"))]
    if problems:
        raise WorkbookError(" ".join(problems))
    roles = [r for r in ROLE_HEADERS if any((e["layout"].get("columns") or {}).get(r) is not None for e in entries)]
    src = open_values(path)
    try:
        sheets = []
        for e in entries:
            if e["name"] not in src.sheetnames:
                raise WorkbookError(f"Worksheet not found: {e['name']}")
            lay = e["layout"]
            hr = int(lay["header_row"])
            ws = src[e["name"]]
            near = [list(x) for x in ws.iter_rows(min_row=max(1, hr - ABOVE), max_row=hr + 1, values_only=True)]
            head = near[hr - max(1, hr - ABOVE)] if len(near) > hr - max(1, hr - ABOVE) else []
            heads = [norm_header(h) for h in head]
            role_cols = {r: c for r, c in (lay.get("columns") or {}).items() if c is not None and r in ROLE_HEADERS}
            extra = {}
            for key, (_, names) in EXTRA_HEADERS.items():
                i = next((i for i, h in enumerate(heads) if h in names and i not in role_cols.values()), None)
                if i is not None:
                    extra[key] = i
            extra.update(supply_rate_columns(near, hr - max(1, hr - ABOVE)))
            data = list(ws.iter_rows(min_row=hr + 1, values_only=True))
            plan = None
            if "quantity" in role_cols:
                top = [list(x) for x in ws.iter_rows(min_row=1, max_row=hr + 1, values_only=True)]
                plan, _ = find_plan(top, hr, role_cols["quantity"])
            sheets.append((e["name"], hr, role_cols, extra, data, plan))
    finally:
        src.close()
    extras = [k for k in EXTRA_HEADERS if any(k in s[3] for s in sheets)]

    categories = {}
    for name, _, role_cols, _, data, _ in sheets:
        i = role_cols.get("description")
        texts = [str(v[i]) for v in data if i is not None and i < len(v) and v[i] not in (None, "")]
        categories[name] = categorise(name, texts, project_type)
    first = {}
    for n, s in enumerate(sheets):
        first.setdefault(categories[s[0]], n)
    sheets.sort(key=lambda s: first[categories[s[0]]])  # stable: one category's sheets keep their order

    places: dict[str, str] = {}  # location name, case-folded -> as first written
    for s in sheets:
        for place in (s[5].names if s[5] else []):
            places.setdefault(place.lower(), place)

    headers = ([ROLE_HEADERS[r] for r in roles] + [EXTRA_HEADERS[k][0] for k in extras]
               + [f"Location: {p}" for p in places.values()] + [BILLING_HEADER, GROUP_HEADER, ROW_HEADER])
    col = {name: i for i, name in enumerate(roles + extras + [f"@{p}" for p in places]
                                            + ["billing", "group", "source_row"])}
    wb = openpyxl.Workbook()
    out = wb.active
    out.title = COMBINED_SHEET
    out.append(headers)
    written = 1
    for name, hr, role_cols, extra, data, plan in sheets:
        group = [None] * len(headers)
        group[col["description"]] = name
        group[col["group"]] = name
        out.append(group)
        written += 1
        for r, v in enumerate(data, start=hr + 1):
            row = [None] * len(headers)
            for key, i in list(role_cols.items()) + list(extra.items()):
                if key in col and i < len(v):
                    row[col[key]] = v[i]
            if plan is not None:
                for place in plan.locations:
                    if place.column < len(v):
                        row[col[f"@{place.name.lower()}"]] = v[place.column]
                figures, _ = plan.figures(v)
                if plan.total_column is None:  # no total column: the item's quantity is its locations' sum
                    if figures:
                        row[col["quantity"]] = sum(figures)
                elif plan.total_column < len(v):
                    row[col["quantity"]] = v[plan.total_column]
            if all(x in (None, "") for x in row):
                if all(x in (None, "") for x in v):  # a blank row can end a non-billable block
                    out.append(row)
                    written += 1
                continue
            described = role_cols.get("description")
            if any(billing.in_cell(x) for i, x in enumerate(v) if i != described):
                row[col["billing"]] = "Non-Billable"
            row[col["source_row"]] = f"{name}!{r}"
            out.append(row)
            written += 1
    out.column_dimensions["B" if roles[0] == "serial" else "A"].width = 80
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    layout = {"format": "generic", "sheet": COMBINED_SHEET, "header_row": 1, "headers": headers,
              "columns": {r: col[r] for r in roles} | {"group": col["group"]},
              "confidence": "confirmed", "needs_mapping": False, "notes": [],
              "combined_from": [s[0] for s in sheets], "categories": categories, "rows": written}
    if places:
        layout["locations"] = [{"column": col[f"@{k}"], "name": p} for k, p in places.items()]
    return layout


def combined_entry(layout: dict) -> dict:
    """The upload.sheets entry of a combined worksheet. Its file sits beside the upload."""
    return {"name": COMBINED_SHEET, "state": "visible", "is_sales_bom": False, "header_row": 1,
            "rows": layout.pop("rows", 0), "layout": layout, "file": COMBINED_FILE,
            "combined_from": list(layout["combined_from"])}
