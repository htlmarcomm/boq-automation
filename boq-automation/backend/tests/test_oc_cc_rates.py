"""OC / CC rates of an internal costing BOQ in the Kytes final BOQ, however the columns are worded.
OC (our own cost) -> Cost of the item's components: supply rate on its supply component, installation rate
on its installation component. CC (client cost) -> the item's Selling Rate (supply + installation)."""
import os
from pathlib import Path

import openpyxl
import pytest

from app.services.boq_parser.combine import combine_sheets
from app.services.boq_parser.layout import detect_layout, rate_columns, rate_key
from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from tests.conftest import SAMPLE

TEMPLATE = Path(os.environ.get("KYTES_TEMPLATE") or SAMPLE / "sample_boq.xlsm")


@pytest.mark.parametrize("header,key", [
    ("Oc Rate Supply", "oc_supply"), ("OC Supply Rate", "oc_supply"), ("CC Rate - Supply", "cc_supply"),
    ("OC Rate Lab", "oc_install"), ("CC Rate Lab", "cc_install"), ("OC Installation Rate", "oc_install"),
    ("OC RATE", "oc_total"), ("CC Rate", "cc_total"), ("OC Unit Rate", "oc_total"), ("OC Rate SITC", "oc_total"),
    ("OC RATE SUPPLY", "oc_supply"), ("CC RATE INSTALLATION", "cc_install"),
    ("OC Amount", None), ("OC RATE Supply Amount", None), ("OC RATE SM", None), ("CC RATE SAM", None),
    ("OC", None), ("Supply Rate", None), ("Rate", None), ("Total Qty", None), (None, None)])
def test_rate_headers(header, key):
    assert rate_key(header) == key


def test_labels_on_a_row_above_the_header_are_found():
    rows = [[None, None, None, "Oc Rate Supply", "CC Rate Supply", "OC Rate Lab", "CC Rate Lab"],
            ["Sno", "Description", "UOM", "Supply", "Supply", "Inst", "Inst"]]
    assert rate_columns(rows, 1) == {"oc_supply": 3, "cc_supply": 4, "oc_install": 5, "cc_install": 6}


@pytest.mark.parametrize("header_index", [0, 1])
def test_a_merged_heading_over_supply_and_installation_is_split(header_index):
    # JPMC bifurcation sheet: "OC RATE" / "CC RATE" merged over "SUPPLY | INSTALLATION", margins beside.
    rows = [[None, None, "OC RATE", None, None, None, "CC RATE", None],
            ["Sr. No.", "Description of Work", "SUPPLY", "INSTALLATION", "Supply Amount", "SM", "SUPPLY",
             "INSTALLATION"]]
    assert rate_columns(rows, header_index) == {"oc_supply": 2, "oc_install": 3, "cc_supply": 6, "cc_install": 7}


def test_an_undivided_rate_is_used_only_when_there_are_no_parts():
    assert rate_columns([["Description", "OC Rate", "CC Rate"]], 0) == {"oc_total": 1, "cc_total": 2}
    both = [["Description", "OC Rate Supply", "OC Rate Lab", "OC Unit Rate", "CC Unit Rate"]]
    assert rate_columns(both, 0) == {"oc_supply": 1, "oc_install": 2, "cc_total": 4}


def costing_boq(path, above=False):
    """A client BOQ with OC / CC supply and labour rate columns (on the header row, or on the row above)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Electrical BOQ"
    head = ["Item", "Description", "Unit", "Qty", "Rate", "SITC Amount", "Oc Rate Supply", "CC Rate Supply",
            "OC Rate Lab", "CC Rate Lab"]
    ws.append(["Electrical Works - BOQ"])
    if above:
        ws.append([None] * 6 + head[6:])
        ws.append(head[:6] + ["Supply", "Supply", "Lab", "Lab"])
    else:
        ws.append([])
        ws.append(head)
    ws.append(["A", "LIGHTING", None, None, None, None, None, None, None, None])
    ws.append(["1", "6A switch with plate", "Nos", 10, 150, 1500, 90, 120, 20, 30])
    ws.append(["2", "16A socket outlet", "Nos", 4, 300, 1200, None, None, None, None])
    ws.append(["3", "3C x 2.5 sqmm cable", "Mtr", 100, 250, 25000, 180, 210, 25, 40])
    ws.append(["4", "Fixing of light fixture", "Nos", 8, 70, 560, None, None, 50, 70])
    wb.save(path)
    return path


@pytest.fixture(scope="module")
def template():
    if not TEMPLATE.exists():
        pytest.skip("no Kytes template workbook (set KYTES_TEMPLATE or BOQ_SAMPLE_DIR)")
    return kytes.load_template(TEMPLATE)


def export(src, template, out, approved_by_index, sheet=None, layout=None):
    parsed = parse_boq(src, sheet, layout) if sheet else parse_boq(src)
    approved = {parsed.lines[i].row.row: comps for i, comps in approved_by_index.items()}
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       approved.get(l.row.row, []), 0) for l in parsed.lines}
    rows, info = kytes.build_rows(parsed, src, lines, "Test Project", {}, template)
    if out is not None:
        written = kytes.write_workbook(template, rows, out)
        result = kytes.verify(template, out, rows, parsed, lines, written)
        assert result["ok"], result["errors"]
    return rows, info


def comp(no, kind, cost, cls="Component"):
    return {"item_no": no, "item_brief": f"{no} brief", "class_name": cls, "cost_sheet_type": kind, "cost": cost}


@pytest.mark.parametrize("above", [False, True])
def test_oc_goes_to_components_by_kind_and_cc_is_the_selling_rate(tmp_path, template, above):
    src = costing_boq(tmp_path / "oc.xlsx", above)
    rows, info = export(src, template, tmp_path / "out.xlsm", sheet="Electrical BOQ", approved_by_index={
        0: [comp("SW-1", "Lowside Supply", 55), comp("IN-1", "Lowside Installation", 11, "Installation")],
        1: [comp("SK-1", "Lowside Supply", 77)],
        2: [comp("CB-1", "Lowside Supply", 160), comp("CB-2", "Lowside Supply", 5)],
        3: [comp("LF-1", "Lowside Installation", 9, "Installation")],
    })
    by = {r.item_no or r.text: r for r in rows}
    # Switch: CC supply + CC lab on the item; OC supply / OC lab on the matching component.
    assert by["6A switch with plate"].selling_rate == 150 and by["6A switch with plate"].cost == 0
    assert by["SW-1"].cost == 90 and by["IN-1"].cost == 20
    # Socket: no OC / CC value -> the Rate column and the Item Master cost, as before.
    assert by["16A socket outlet"].selling_rate == 300 and by["SK-1"].cost == 77
    # Cable: two supply components -> OC supply once, on the first. Its OC lab has no installation component.
    assert by["3C x 2.5 sqmm cable"].selling_rate == 250
    assert by["CB-1"].cost == 180 and by["CB-2"].cost == 0
    # Fixing only: CC lab is its selling rate, OC lab the cost of its installation component.
    assert by["Fixing of light fixture"].selling_rate == 70 and by["LF-1"].cost == 50
    assert any("more than one component of one kind" in w for w in info["warnings"])
    assert any("no component of that kind" in w for w in info["warnings"])


def test_undivided_oc_and_cc_rates(tmp_path, template):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BOQ"
    ws.append(["S No", "Description", "Unit", "Qty", "OC Rate", "CC Rate"])
    ws.append(["1", "Cassette AC 2 TR", "Nos", 2, 40000, 52000])
    wb.save(tmp_path / "u.xlsx")
    rows, info = export(tmp_path / "u.xlsx", template, None, sheet="BOQ", approved_by_index={
        0: [comp("IN-9", "Highside Installation", 3, "Installation"), comp("CO-9", "Highside Supply", 30000)]})
    by = {r.item_no or r.text: r for r in rows}
    assert by["Cassette AC 2 TR"].selling_rate == 52000
    assert by["CO-9"].cost == 40000 and by["IN-9"].cost == 0
    assert any("undivided OC rate" in w for w in info["warnings"])


def test_oc_cc_survive_combining_sheets(tmp_path, template):
    src = costing_boq(tmp_path / "two.xlsx", above=True)
    wb = openpyxl.load_workbook(src)
    wb.copy_worksheet(wb["Electrical BOQ"]).title = "ELV BOQ"
    wb.save(src)
    wb = openpyxl.load_workbook(src)
    entries = [{"name": n, "layout": detect_layout(wb[n])} for n in ("Electrical BOQ", "ELV BOQ")]
    out = tmp_path / "combined.xlsx"
    layout = combine_sheets(src, entries, out)
    heads = [c.value for c in openpyxl.load_workbook(out).active[1]]
    for h in ("OC Rate Supply", "OC Rate Installation", "CC Rate Supply", "CC Rate Installation"):
        assert h in heads
    parsed = parse_boq(out, layout["sheet"], layout)
    switch_rows = [l.row.row for l in parsed.lines if l.row.description == "6A switch with plate"]
    idx = {i: [comp(f"S{i}", "Lowside Supply", 1), comp(f"I{i}", "Lowside Installation", 1, "Installation")]
           for i, l in enumerate(parsed.lines) if l.row.row in switch_rows}
    rows, info = export(out, template, None, sheet=layout["sheet"], layout=layout, approved_by_index=idx)
    switch = [r for r in rows if r.text == "6A switch with plate"]
    assert len(switch) == 2 and all(r.selling_rate == 150 for r in switch)
    costs = sorted(r.cost for r in rows if r.kind == "component")
    assert costs == [20, 20, 90, 90]
