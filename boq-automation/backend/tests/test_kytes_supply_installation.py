"""Kytes export in two groups: every BOQ item with its supply components under "Supply", and again with
its installation components under "Installation" (KYTES_SPLIT_SUPPLY_INSTALLATION, on by default).

An item with both kinds is in both groups, one with a single kind only in that group, and each group
repeats the BOQ's own structure, location groups included. The CC rate is never counted twice."""
import openpyxl
import pytest

from app.core.config import Settings
from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes

HEAD = ["Unique No", "ParentUniqueNo", "Cust Ref No", "Item Brief", "Description", "Sales Item", "Cost Sheet Type",
        "Billable Qty", "Design Qty", "Non Billable Qty", "Qty", "Qty UOM", "Cost", "Selling Rate", "Internal Ref No.",
        "Markup", "Markup Value", "Total Cost", "Total Selling Price", "ClassName", "Item No.", "Item Type",
        "Payment Term"]


@pytest.fixture(autouse=True)
def split_on(monkeypatch):
    monkeypatch.setattr(kytes, "get_settings", lambda: Settings(kytes_split_supply_installation=True))


@pytest.fixture
def template(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales BOM"
    ws["A1"] = "Kytes"
    for c, h in enumerate(HEAD, 1):
        ws.cell(2, c, h)
    wb.save(tmp_path / "template.xlsx")
    return kytes.load_template(tmp_path / "template.xlsx")


def client_boq(path, header, body):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BOQ"
    ws["A1"] = "Tower 2 HVAC - Bill of Quantities"
    for c, h in enumerate(header, 1):
        ws.cell(3, c, h)
    for r, row in enumerate(body, 4):
        for c, v in enumerate(row, 1):
            ws.cell(r, c, v)
    wb.save(path)
    return path


def comp(no, brief, cost_sheet_type, cost=0):
    return {"item_no": no, "item_brief": brief, "cost_sheet_type": cost_sheet_type, "cost": cost,
            "class_name": "Installation" if "Installation" in cost_sheet_type else "Component"}


def convert(source, template, out, approved_by_text):
    parsed = parse_boq(source, "BOQ")
    approved = {l.row.row: v for l in parsed.lines for k, v in approved_by_text.items() if l.row.text.startswith(k)}
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       approved.get(l.row.row, []), 0) for l in parsed.lines}
    rows, info = kytes.build_rows(parsed, source, lines, "Test Project", {}, template)
    written = kytes.write_workbook(template, rows, out)
    return rows, info, kytes.verify(template, out, rows, parsed, lines, written)


def group(rows, name):
    at = next(i for i, r in enumerate(rows) if r.origin == "activity" and r.text == name)
    inside = set()
    for i, r in enumerate(rows):
        p = r.parent
        while p is not None and p != at:
            p = rows[p].parent
        if p == at:
            inside.add(i)
    return [rows[i] for i in sorted(inside)]


RATES = ["S.No", "Description", "Unit", "Qty", "OC Rate Supply", "OC Rate Installation", "CC Rate Supply",
         "CC Rate Installation"]
RATE_ROWS = [
    ("A", "HVAC WORKS"),
    ("1", "VRV indoor unit 2 TR", "Nos", 3, 800, 100, 1000, 150),
    ("2", "Cable 4C x 6 sqmm", "MTR", 10, 90, None, 120, None),
    ("3", "Testing and commissioning", "LS", 1, None, 500, None, 800),
    ("4", "Item not mapped", "Nos", 2, None, None, None, None),
]
RATE_MAP = {"VRV": [comp("S1", "VRV IDU", "Highside Supply", 700), comp("I1", "IDU install", "Highside Installation")],
            "Cable": [comp("S3", "Cable", "Lowside Supply")],
            "Testing": [comp("I4", "T&C", "Highside Installation")]}


def test_supply_and_installation_groups(template, tmp_path):
    rows, info, result = convert(client_boq(tmp_path / "b.xlsx", RATES, RATE_ROWS), template, tmp_path / "o.xlsx",
                                 RATE_MAP)
    assert result["ok"], result["errors"]
    assert info["activity_split"]
    assert [r.text for r in rows if r.parent == 0] == ["Supply", "Installation"]
    supply, install = group(rows, "Supply"), group(rows, "Installation")
    items = lambda g: [r.text for r in g if r.kind == "item"]
    assert items(supply) == ["VRV indoor unit 2 TR", "Cable 4C x 6 sqmm", "Item not mapped"]
    assert items(install) == ["VRV indoor unit 2 TR", "Testing and commissioning"]
    assert all(kytes.component_side(r) == "supply" for r in supply if r.kind == "component")
    assert all(kytes.component_side(r) == "installation" for r in install if r.kind == "component")
    assert [r.text for r in supply if r.kind == "section"] == ["HVAC WORKS"]  # the BOQ's headings, in each group


def test_the_cc_rate_is_divided_never_counted_twice(template, tmp_path):
    rows, _, result = convert(client_boq(tmp_path / "b.xlsx", RATES, RATE_ROWS), template, tmp_path / "o.xlsx",
                              RATE_MAP)
    assert result["ok"], result["errors"]
    vrv = [r for r in rows if r.kind == "item" and r.text.startswith("VRV")]
    assert [(r.side, r.selling_rate) for r in vrv] == [("supply", 1000), ("installation", 150)]
    one_kind = {r.text: r.selling_rate for r in rows if r.kind == "item" and not r.text.startswith("VRV")}
    assert one_kind["Cable 4C x 6 sqmm"] == 120 and one_kind["Testing and commissioning"] == 800
    costs = {r.item_no: r.cost for r in rows if r.kind == "component"}
    assert costs == {"S1": 800, "I1": 100, "S3": 90, "I4": 500}  # OC rates on the components, as before


def test_an_undivided_rate_stays_with_supply(template, tmp_path):
    src = client_boq(tmp_path / "b.xlsx", ["S.No", "Description", "Unit", "Qty", "Rate"],
                     [("A", "WORKS"), ("1", "Chiller 200 TR", "Nos", 2, 9000)])
    rows, _, result = convert(src, template, tmp_path / "o.xlsx",
                              {"Chiller": [comp("S", "Chiller", "Highside Supply"),
                                           comp("I", "Chiller install", "Highside Installation")]})
    assert result["ok"], result["errors"]
    assert [(r.side, r.selling_rate) for r in rows if r.kind == "item"] == [("supply", 9000), ("installation", 0)]


def test_each_group_keeps_the_location_groups(template, tmp_path):
    src = client_boq(tmp_path / "b.xlsx", ["S.No", "Description", "Unit", "L1", "L2", "Total Qty", "Rate"],
                     [("A", "PIPING"), ("1", "Copper piping 15.88 mm", "RM", 25, 40, 65, 400),
                      ("2", "Duct installation", "SQM", 5, 15, 20, 1200)])
    rows, _, result = convert(src, template, tmp_path / "o.xlsx",
                              {"Copper": [comp("S1", "Copper pipe", "Highside Supply"),
                                          comp("I1", "Copper laying", "Highside Installation")],
                               "Duct": [comp("I3", "Duct fixing", "Lowside Installation")]})
    assert result["ok"], result["errors"]
    supply, install = group(rows, "Supply"), group(rows, "Installation")
    located = lambda g: [(r.location, r.text[:6], r.qty) for r in g if r.kind == "item"]
    assert located(supply) == [("L1", "Copper", 25), ("L2", "Copper", 40)]
    assert located(install) == [("L1", "Copper", 25), ("L1", "Duct i", 5), ("L2", "Copper", 40), ("L2", "Duct i", 15)]


def test_off_keeps_one_tree(template, tmp_path, monkeypatch):
    monkeypatch.setattr(kytes, "get_settings", lambda: Settings(kytes_split_supply_installation=False))
    rows, info, result = convert(client_boq(tmp_path / "b.xlsx", RATES, RATE_ROWS), template, tmp_path / "o.xlsx",
                                 RATE_MAP)
    assert result["ok"], result["errors"]
    assert not info["activity_split"] and not any(r.origin == "activity" for r in rows)
    assert sum(1 for r in rows if r.kind == "item") == 4


def test_cost_build_up_rows_are_written_under_their_item_in_both_groups(tmp_path, template):
    """Rows under a numbered item that are its cost build-up are not mapped, but they stay in the final BOQ,
    below their item in each group the item is in."""
    src = client_boq(tmp_path / "b.xlsx", ["Sr. No.", "Description", "Unit", "Qty", "Rate", "Amount", "SR", "IR"], [
        [1, "SPLIT AC UNITS", None, None, None, None, None, None],
        [1.1, "2.3 TR Hiwall", "Nos", 2, 105000, 210000, None, None],
        [None, "Hiwall Unit Rate", "Nos", 2, None, None, 80000, 2000],
        [None, "Drain Pump", "Nos", 2, None, None, 3000, 500],
    ])
    rows, info, result = convert(src, template, tmp_path / "out.xlsx", {
        "2.3 TR": [comp("C-1", "Hiwall unit", "Highside Supply"), comp("IN-1", "Hiwall install", "Highside Installation")]})
    assert result["ok"], result["errors"]
    for side in ("supply", "installation"):
        texts = [r.text for r in rows if r.side == side and r.kind == "item"]
        assert texts == ["2.3 TR Hiwall", "Hiwall Unit Rate", "Drain Pump"]
    built = [r for r in rows if r.text in ("Hiwall Unit Rate", "Drain Pump")]
    assert not any(r.kind == "component" for r in rows if r.parent is not None and rows[r.parent] in built)


def test_item_with_quantity_and_rate_but_no_component_gets_an_empty_component_row(tmp_path, template):
    """Space for the component of an unmapped item: one empty yellow row, the OC rate as its Cost. Items
    without a quantity or a rate, and cost build-up rows, get none."""
    src = client_boq(tmp_path / "b.xlsx",
                     ["Sr. No.", "Description", "Unit", "Qty", "OC Rate Supply", "OC Rate Installation",
                      "CC Rate Supply", "CC Rate Installation"], [
        [1, "AC UNITS", None, None, None, None, None, None],
        [1.1, "Unmapped, both OC rates", "Nos", 2, 400, 50, 500, 80],
        [1.2, "Unmapped, CC rate only", "Nos", 3, None, None, 700, None],
        [1.3, "Unmapped, no quantity", "Nos", None, 100, 10, 120, 20],
        [1.4, "Unmapped, no rate at all", "Nos", 4, None, None, None, None],
        [1.5, "Mapped", "Nos", 1, 90, 5, 100, 10],
    ])
    rows, info, result = convert(src, template, tmp_path / "out.xlsx", {
        "Mapped": [comp("C-1", "Unit", "Highside Supply"), comp("IN-1", "Install", "Highside Installation")]})
    assert result["ok"], result["errors"]
    empty = [r for r in rows if r.origin == "placeholder"]
    by_item = {}
    for r in empty:
        by_item.setdefault(rows[r.parent].text, []).append((r.side or r.ph_side, r.cost, r.qty, r.item_no, r.work_type))
    # both OC rates: one empty row of each kind, each with its own OC rate as Cost, the item's quantity
    assert sorted(by_item["Unmapped, both OC rates"]) == [("installation", 50, 2, "", ""), ("supply", 400, 2, "", "")]
    # a CC rate only: one empty row, Cost 0
    assert by_item["Unmapped, CC rate only"] == [("supply", 0, 3, "", "")]
    assert "Unmapped, no quantity" not in by_item and "Unmapped, no rate at all" not in by_item
    assert "Mapped" not in by_item
    assert any("empty component row" in w for w in info["warnings"])
    # the Supply group has the empty Supply row, the Installation group the empty Installation row
    for side, cost in (("supply", 400), ("installation", 50)):
        g = group(rows, "Supply" if side == "supply" else "Installation")
        mine = [r for r in g if r.origin == "placeholder" and rows[r.parent].text == "Unmapped, both OC rates"]
        assert [(r.cost) for r in mine] == [cost]


def test_items_stay_in_the_boqs_own_order_whatever_their_components(tmp_path, template):
    """An item with a Lowside Supply component is not moved ahead of the items above it that have none."""
    src = client_boq(tmp_path / "b.xlsx", ["Sr. No.", "Description", "Unit", "Qty", "Rate"], [
        [1, "PIPING", None, None, None],
        ["e", "19.1 mm insulation", "Rm", 100, 10],
        ["f", "15.9 mm insulation", "Rm", 200, 10],
        ["g", "12.7 mm insulation", "Rm", 400, 10],
        ["h", "9.5 mm insulation", "Rm", 300, 10],
        ["i", "6 mm insulation", "Rm", 200, 10],
        [9, "Control wiring", "Lot", 1, 10],
        [10, "MS stand support", "Set", 9, 10],
    ])
    rows, info, result = convert(src, template, tmp_path / "out.xlsx", {
        "19.1 mm": [comp("C-1", "Piping", "Lowside Supply")], "15.9 mm": [comp("C-2", "Piping", "Lowside Supply")],
        "6 mm": [comp("C-3", "Piping", "Lowside Supply")], "MS stand": [comp("C-4", "Support", "Lowside Supply")]})
    assert result["ok"], result["errors"]
    items = [r.text for r in rows if r.kind == "item"]
    assert items == ["19.1 mm insulation", "15.9 mm insulation", "12.7 mm insulation", "9.5 mm insulation",
                     "6 mm insulation", "Control wiring", "MS stand support"]
