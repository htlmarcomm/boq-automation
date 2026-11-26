"""Colour format of the Kytes export's Item Brief: the head of a numbered hierarchy (10 above 10.1, 10.1.1)
green, every BOQ description orange/peach (mapped or not), components yellow; other sections unfilled."""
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
    supers = kytes.super_parents(rows)
    assert result["checks"]["descriptions_marked_orange"] == len(items) > 1
    assert result["checks"]["sections_marked_green"] == len(supers)

    ws = openpyxl.load_workbook(out)["Sales BOM"]
    want = {"section": kytes.SECTION_FILL, "item": kytes.PARENT_FILL, "component": kytes.COMPONENT_FILL}
    for i, r in enumerate(rows):
        cell = ws.cell(tpl.first_row + i, 4)
        if r.kind == "section" and i not in supers:
            assert cell.fill.fgColor.rgb != kytes.SECTION_FILL, ("not a super parent", r.text)
        else:
            assert cell.fill.fgColor.rgb == want[r.kind], (r.kind, r.text)
    assert any(r.kind == "item" and not any(c.parent == i for c in rows if c.kind == "component")
               for i, r in enumerate(rows)), "the sample should include a description with nothing mapped"


def test_only_the_head_of_a_numbered_hierarchy_is_a_super_parent():
    K = kytes.KRow
    rows = [K("section", "project", "Project"),
            K("section", "boq", "HVAC", client_ref="10"),            # 10 > 10.1 > 10.1.1: green
            K("section", "boq", "Ducting", client_ref="10.1"),       # under 10: not green
            K("item", "boq", "GI duct", client_ref="10.1.1"),
            K("section", "boq", "Notes", client_ref="11"),           # nothing numbered below it: not green
            K("item", "boq", "Standalone", client_ref="12"),
            K("section", "boq", "Plumbing", client_ref="20."),       # "20." with 20.1 below: green
            K("item", "boq", "Pipe", client_ref="20.1"),
            K("section", "boq", "Unnumbered heading")]               # no number: not green
    assert kytes.super_parents(rows) == {1, 6}
