"""In the Kytes export, the Item Brief of a BOQ description that has components mapped is orange; its
components stay yellow, and descriptions with nothing mapped keep the template's own look."""
import openpyxl

from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from tests.test_generic_boq import client_boq

HEADERS = ["Unique No", "ParentUniqueNo", "Cust Ref No.", "Item Brief", "Description", "Working", "Sales Item",
           "Cost Sheet Type", "Billable Qty", "Design Qty", "Non Billable Qty", "QTY", "Qty UOM", "Cost",
           "Selling Rate", "Internal Ref No.", "Markup %", "Markup Value", "Total Cost", "Total Selling Price",
           "ClassName", "Item No.", "Item Type", "Payment Term"]


def make_template(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales BOM"
    ws.append([None] * 24)
    ws.append(HEADERS)
    wb.save(path)
    return kytes.load_template(path)


def test_mapped_descriptions_are_orange_and_components_yellow(tmp_path):
    tpl = make_template(tmp_path / "template.xlsx")
    src = client_boq(tmp_path / "client.xlsx")
    parsed = parse_boq(src, "Price Schedule")
    mapped = parsed.lines[1]
    approved = {mapped.row.row: [{"item_no": "CO-1", "item_brief": "CASSETTE 1.59 TR", "class_name": "Component",
                                  "cost_sheet_type": "Highside Supply", "cost": 0}]}
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       approved.get(l.row.row, []), 0) for l in parsed.lines}
    master = {"CO-1": type("C", (), {"item_no": "CO-1", "item_brief": "CASSETTE 1.59 TR", "uom": "NOS", "cost": 0,
                                     "cost_sheet_type": "Highside Supply", "family": ""})()}
    rows, info = kytes.build_rows(parsed, src, lines, "Test Project", master, tpl)
    out = tmp_path / "out.xlsx"
    written = kytes.write_workbook(tpl, rows, out)
    result = kytes.verify(tpl, out, rows, parsed, lines, written)
    assert result["ok"], result["errors"]
    assert result["checks"]["descriptions_marked_orange"] == 1

    ws = openpyxl.load_workbook(out)["Sales BOM"]
    fills = {}
    for i, r in enumerate(rows):
        cell = ws.cell(tpl.first_row + i, 4)
        fills[i] = cell.fill.fgColor.rgb if cell.fill.fill_type else None
    parent_index = next(i for i, r in enumerate(rows) if r.kind == "component") and rows[
        next(i for i, r in enumerate(rows) if r.kind == "component")].parent
    assert fills[parent_index] == kytes.PARENT_FILL
    for i, r in enumerate(rows):
        if r.kind == "component":
            assert fills[i] == kytes.COMPONENT_FILL
        elif i != parent_index:
            assert fills[i] not in (kytes.PARENT_FILL, kytes.COMPONENT_FILL)
