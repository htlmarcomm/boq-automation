"""OC / CC supply rates of an internal costing BOQ in the Kytes final BOQ:
OC Rate Supply -> Cost of the item's supply component (our own cost), CC Rate Supply -> Selling Rate."""
import os
from pathlib import Path

import openpyxl
import pytest

from app.services.boq_parser.combine import combine_sheets
from app.services.boq_parser.layout import detect_layout, supply_rate_columns, supply_rate_key
from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from tests.conftest import SAMPLE

TEMPLATE = Path(os.environ.get("KYTES_TEMPLATE") or SAMPLE / "sample_boq.xlsm")


@pytest.mark.parametrize("header,key", [
    ("Oc Rate Supply", "oc_rate_supply"), ("CC Rate Supply", "cc_rate_supply"), ("OC Supply Rate", "oc_rate_supply"),
    ("CC Rate - Supply", "cc_rate_supply"), ("OC Rate Lab", None), ("OC Unit Rate", None), ("OC Amount", None),
    ("Supply Rate", None), ("Rate", None), (None, None)])
def test_supply_rate_headers(header, key):
    assert supply_rate_key(header) == key


def test_labels_on_a_row_above_the_header_are_found():
    rows = [[None, None, None, "Oc Rate Supply", "CC Rate Supply", "OC Rate Lab"],
            ["Sno", "Description", "UOM", "Supply", "Supply", "Inst"]]
    assert supply_rate_columns(rows, 1) == {"oc_rate_supply": 3, "cc_rate_supply": 4}


def test_a_merged_heading_over_supply_and_installation_is_found():
    # JPMC bifurcation sheet: "OC RATE" / "CC RATE" merged over "SUPPLY | INSTALLATION".
    rows = [[None, None, "OC RATE", None, None, "CC RATE", None],
            ["Sr. No.", "Description of Work", "SUPPLY", "INSTALLATION", "Supply Amount", "SUPPLY", "INSTALLATION"]]
    assert supply_rate_columns(rows, 0) == {"oc_rate_supply": 2, "cc_rate_supply": 5}
    assert supply_rate_columns(rows, 1) == {"oc_rate_supply": 2, "cc_rate_supply": 5}


def costing_boq(path, above=False):
    """A client BOQ with OC / CC supply rate columns (on the header row, or on the row above it)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Electrical BOQ"
    head = ["Item", "Description", "Unit", "Qty", "Rate", "SITC Amount", "Oc Rate Supply", "CC Rate Supply",
            "OC Rate Lab", "CC Rate Lab"]
    if above:
        ws.append(["Electrical Works - BOQ"])
        ws.append([None] * 6 + head[6:])
        ws.append(head[:6] + ["Supply", "Supply", "Lab", "Lab"])
    else:
        ws.append(["Electrical Works - BOQ"])
        ws.append([])
        ws.append(head)
    ws.append(["A", "LIGHTING", None, None, None, None, None, None, None, None])
    ws.append(["1", "6A switch with plate", "Nos", 10, 150, 1500, 90, 120, 20, 30])
    ws.append(["2", "16A socket outlet", "Nos", 4, 300, 1200, None, None, 40, 60])
    ws.append(["3", "3C x 2.5 sqmm cable", "Mtr", 100, 250, 25000, 180, 210, 25, 40])
    wb.save(path)
    return path


@pytest.fixture(scope="module")
def template():
    if not TEMPLATE.exists():
        pytest.skip("no Kytes template workbook (set KYTES_TEMPLATE or BOQ_SAMPLE_DIR)")
    return kytes.load_template(TEMPLATE)


def export(src, template, out, approved_by_index, sheet=None):
    parsed = parse_boq(src, sheet) if sheet else parse_boq(src)
    approved = {parsed.lines[i].row.row: comps for i, comps in approved_by_index.items()}
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       approved.get(l.row.row, []), 0) for l in parsed.lines}
    rows, info = kytes.build_rows(parsed, src, lines, "Test Project", {}, template)
    written = kytes.write_workbook(template, rows, out)
    result = kytes.verify(template, out, rows, parsed, lines, written)
    assert result["ok"], result["errors"]
    return rows, info


def comp(no, kind, cost):
    return {"item_no": no, "item_brief": f"{no} brief", "class_name": "Component", "cost_sheet_type": kind,
            "cost": cost}


@pytest.mark.parametrize("above", [False, True])
def test_oc_is_component_cost_and_cc_is_selling_rate(tmp_path, template, above):
    src = costing_boq(tmp_path / "oc.xlsx", above)
    assert detect_layout(openpyxl.load_workbook(src)["Electrical BOQ"])["format"] == "generic"
    rows, info = export(src, template, tmp_path / "out.xlsm", sheet="Electrical BOQ", approved_by_index={
        0: [comp("SW-1", "Lowside Supply", 55), comp("IN-1", "Lowside Installation", 11)],
        1: [comp("SK-1", "Lowside Supply", 77)],
        2: [comp("CB-1", "Lowside Supply", 160), comp("CB-2", "Lowside Supply", 5)],
    })
    by = {r.item_no or r.text: r for r in rows}
    # Switch: CC -> selling rate on the item; OC -> cost on the supply component only.
    assert by["6A switch with plate"].selling_rate == 120 and by["6A switch with plate"].cost == 0
    assert by["SW-1"].cost == 90 and by["SW-1"].selling_rate in (None, 0)
    assert by["IN-1"].cost == 11  # installation component keeps its Item Master cost
    # Socket: no OC / CC value -> the Rate column and the Item Master cost, as before.
    assert by["16A socket outlet"].selling_rate == 300 and by["SK-1"].cost == 77
    # Cable: two supply components -> OC once, on the first, so Total Cost is not counted twice.
    assert by["3C x 2.5 sqmm cable"].selling_rate == 210
    assert by["CB-1"].cost == 180 and by["CB-2"].cost == 0
    assert any("first of its 2 supply components" in w for w in info["warnings"])


def test_oc_cc_survive_combining_sheets(tmp_path, template):
    src = costing_boq(tmp_path / "two.xlsx", above=True)
    wb = openpyxl.load_workbook(src)
    second = wb.copy_worksheet(wb["Electrical BOQ"])
    second.title = "ELV BOQ"
    wb.save(src)
    wb = openpyxl.load_workbook(src)
    entries = [{"name": n, "layout": detect_layout(wb[n])} for n in ("Electrical BOQ", "ELV BOQ")]
    out = tmp_path / "combined.xlsx"
    layout = combine_sheets(src, entries, out)
    heads = [c.value for c in openpyxl.load_workbook(out).active[1]]
    assert "OC Rate Supply" in heads and "CC Rate Supply" in heads
    parsed = parse_boq(out, layout["sheet"], layout)
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       [comp(f"C{l.row.row}", "Lowside Supply", 1)], 0) for l in parsed.lines}
    rows, info = kytes.build_rows(parsed, out, lines, "Test Project", {}, template)
    switch = [r for r in rows if r.text == "6A switch with plate"]
    assert len(switch) == 2 and all(r.selling_rate == 120 for r in switch)
    assert sorted(r.cost for r in rows if r.kind == "component" and r.line_row in {s.source_row for s in switch}) == [90, 90]
