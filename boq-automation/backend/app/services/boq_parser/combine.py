"""Several worksheets of one BOQ workbook, one below the other, as a single BOQ.

Client BOQs often split the scope over sheets (Electrical, Firefighting, Plumbing, ELV ...). The
engineer picks the sheets; each must have its columns known (detected or confirmed, see layout.py).
A new workbook is written next to the upload with one worksheet, COMBINED_SHEET:

  row 1         the headings below (one column per role any of the sheets has)
  per sheet     a group row holding the sheet's name (the top-level heading of everything under it),
                then the sheet's rows below its own heading row, cell for cell in each role's column

The original file is never changed. Everything downstream (matching, review, the Kytes export)
reads the combined worksheet like any generic BOQ: parse_generic treats a group row as a heading
above every heading of that sheet, so each sheet becomes one section of the final BOQ.
"""
from __future__ import annotations

from pathlib import Path

import openpyxl

from app.services.boq_parser.layout import ROLES, norm_header, validate_layout
from app.services.excel_processor.workbook import WorkbookError, open_values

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
                 "non_billable_qty": ("Non Billable Qty", {"non billable qty"})}
GROUP_HEADER = "Source Sheet"
ROW_HEADER = "Source Row"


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


def combine_sheets(path: str | Path, entries: list[dict], out_path: str | Path) -> dict:
    """Write the combined workbook. entries: upload.sheets entries, in the order wanted.
    Returns the layout of the combined worksheet."""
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
            head = next(ws.iter_rows(min_row=hr, max_row=hr, values_only=True), ())
            heads = [norm_header(h) for h in head]
            role_cols = {r: c for r, c in (lay.get("columns") or {}).items() if c is not None and r in ROLE_HEADERS}
            extra = {}
            for key, (_, names) in EXTRA_HEADERS.items():
                i = next((i for i, h in enumerate(heads) if h in names and i not in role_cols.values()), None)
                if i is not None:
                    extra[key] = i
            data = list(ws.iter_rows(min_row=hr + 1, values_only=True))
            sheets.append((e["name"], hr, role_cols, extra, data))
    finally:
        src.close()
    extras = [k for k in EXTRA_HEADERS if any(k in s[3] for s in sheets)]

    headers = [ROLE_HEADERS[r] for r in roles] + [EXTRA_HEADERS[k][0] for k in extras] + [GROUP_HEADER, ROW_HEADER]
    col = {name: i for i, name in enumerate(roles + extras + ["group", "source_row"])}
    wb = openpyxl.Workbook()
    out = wb.active
    out.title = COMBINED_SHEET
    out.append(headers)
    written = 1
    for name, hr, role_cols, extra, data in sheets:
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
            if all(x in (None, "") for x in row):
                continue
            row[col["source_row"]] = f"{name}!{r}"
            out.append(row)
            written += 1
    out.column_dimensions["B" if roles[0] == "serial" else "A"].width = 80
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return {"format": "generic", "sheet": COMBINED_SHEET, "header_row": 1, "headers": headers,
            "columns": {r: col[r] for r in roles} | {"group": col["group"]},
            "confidence": "confirmed", "needs_mapping": False, "notes": [],
            "combined_from": [s[0] for s in sheets], "rows": written}


def combined_entry(layout: dict) -> dict:
    """The upload.sheets entry of a combined worksheet. Its file sits beside the upload."""
    return {"name": COMBINED_SHEET, "state": "visible", "is_sales_bom": False, "header_row": 1,
            "rows": layout.pop("rows", 0), "layout": layout, "file": COMBINED_FILE,
            "combined_from": list(layout["combined_from"])}
