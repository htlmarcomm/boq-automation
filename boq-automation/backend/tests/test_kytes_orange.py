"""Colour format of the Kytes export's Item Brief: sections green, every BOQ description orange/peach
(mapped or not), components yellow."""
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
    items = [i for i, r in enumerate(rows) if r.kind == "item"]
    sections = [i for i, r in enumerate(rows) if r.kind == "section"]
    assert result["checks"]["descriptions_marked_orange"] == len(items) > 1
    assert result["checks"]["sections_marked_green"] == len(sections) >= 1

    ws = openpyxl.load_workbook(out)["Sales BOM"]
    want = {"section": kytes.SECTION_FILL, "item": kytes.PARENT_FILL, "component": kytes.COMPONENT_FILL}
    for i, r in enumerate(rows):
        cell = ws.cell(tpl.first_row + i, 4)
        assert cell.fill.fgColor.rgb == want[r.kind], (r.kind, r.text)
    assert any(r.kind == "item" and not any(c.parent == i for c in rows if c.kind == "component")
               for i, r in enumerate(rows)), "the sample should include a description with nothing mapped"
