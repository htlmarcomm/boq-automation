"""Floor / level / location-wise BOQs: detection over the whole sheet and grouping in the Kytes export.

Items without location quantities stay as they are, first; then one group per location holding every
item that has a quantity there (wherever it sits in the BOQ), with that quantity and all its mapped
components. Unclear figures are never guessed: the item keeps its total and is named for review."""
import openpyxl
import pytest

from app.services.boq_parser.locations import find_plan
from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from app.services.excel_export.exporter import ChildPlan, export_boq
from app.services.excel_export.verifier import verify_export


# ---------------- finding location columns ----------------

@pytest.mark.parametrize("header,q,names,total", [
    (["S.No", "Description", "Unit", "L1", "L2", "L3", "Total Qty"], 6, ["L1", "L2", "L3"], 6),
    (["S.No", "Description", "Unit", "Basement 2", "Ground Floor", "Qty"], 5, ["Basement 2", "Ground Floor"], 5),
    (["S.No", "Description", "Unit", "Level 1 Qty", "Level 2 Qty"], 3, ["Level 1", "Level 2"], None),
    (["S.No", "Description", "UOM", "3rd Floor", "4th Floor", "5th Floor", "Total"], 6,
     ["3rd Floor", "4th Floor", "5th Floor"], 6),
    (["S.No", "Description", "Unit", "Tower A", "Tower B", "Qty"], 5, ["Tower A", "Tower B"], 5),
])
def test_location_columns_are_found_from_their_headers(header, q, names, total):
    plan, note = find_plan([header], 1, q)
    assert note == "" and plan.names == names and plan.total_column == total


def test_a_merged_heading_over_location_labels():
    head = [["S.No", "Description", "Unit", "Quantity", None, None, "Rate"],
            [None, None, None, "Level 7", "Level 13", "Total", None]]
    plan, note = find_plan(head, 1, 5)
    assert plan.names == ["Level 7", "Level 13"] and plan.total_column == 5 and plan.group == "Quantity"


@pytest.mark.parametrize("header,q", [
    (["S.No", "Description", "Unit", "Qty", "Rate", "Amount"], 3),  # an ordinary BOQ
    (["S.No", "Description", "Unit", "Level 1", "Qty"], 4),  # one location is not a split
    (["S.No", "Description", "Qty", "Rate", "Amount L1", "Amount L2"], 2),  # amounts are never quantities
])
def test_ordinary_boqs_have_no_locations(header, q):
    assert find_plan([header], 1, q) == (None, "")


def test_unclear_location_headers_are_reported_not_guessed():
    plan, note = find_plan([["Description", "Unit", "L1", "L1", "Qty"]], 1, 4)
    assert plan is None and "repeat" in note
    plan, note = find_plan([["Description", "Unit", "L1", "L2", "Total", "Qty"]], 1, 5)
    assert plan is None and "More than one total" in note


# ---------------- a BOQ with a total column ----------------

def sheet(path, header, rows, sub=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BOQ"
    ws["A1"] = "Tower 2 HVAC - Bill of Quantities"
    for c, h in enumerate(header, start=1):
        ws.cell(3, c, h)
    start = 4
    if sub:
        for c, h in enumerate(sub, start=1):
            ws.cell(4, c, h)
        start = 5
    for r, row in enumerate(rows, start=start):
        for c, v in enumerate(row, start=1):
            ws.cell(r, c, v)
    wb.save(path)
    return path


TOTAL_HEADER = ["S.No", "Description", "Unit", "L1", "L2", "L3", "Total Qty", "Rate", "Amount L1", "Amount L2"]
TOTAL_ROWS = [
    ("A", "REFRIGERANT PIPING"),
    ("1", "Copper piping 15.88 mm", "RM", 25, 40, 0, 65, 400),
    ("2", "Chiller 200 TR", "Nos", None, None, None, 2, 9e6),  # no location: stays as it is
    ("B", "ELECTRICAL AND DUCTING"),
    ("3", "Cable laying 4C x 6 sqmm", "MTR", 10, "-", 0, 10, 90),
    ("4", "Duct installation", "SQM", 0, 15, 5, 20, 1200),
    ("5", "Copper piping 15.88 mm", "RM", 3, None, None, 3, 400),  # same text as row 5, another section
    ("6", "Drain piping", "RM", 1, 1, 0, 5, 300),  # 1 + 1 is not 5: not split, flagged
    ("7", "Grille", "Nos", 0, 0, 0, 0, 500),  # zero: the existing zero rule
]


@pytest.fixture(scope="module")
def template(sample_boq):
    return kytes.load_template(sample_boq)


def comp(no, brief, cst="Highside Supply"):
    return {"item_no": no, "item_brief": brief, "cost_sheet_type": cst, "class_name": "Component", "cost": 10}


def convert(source, template, out, approved):
    parsed = parse_boq(source, "BOQ")
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       approved.get(l.row.text, []), 0) for l in parsed.lines}
    rows, info = kytes.build_rows(parsed, source, lines, "Test Project", {}, template)
    written = kytes.write_workbook(template, rows, out)
    result = kytes.verify(template, out, rows, parsed, lines, written)
    return parsed, rows, info, result, lines, written


APPROVED = {"Copper piping 15.88 mm": [comp("CO-1", "Copper pipe 5/8"), comp("CO-2", "Insulation 19mm")],
            "Chiller 200 TR": [comp("CO-3", "Chiller")], "Cable laying 4C x 6 sqmm": [comp("CO-4", "Cable 4C")],
            "Duct installation": [comp("CO-5", "GI sheet", "Highside Installation")],
            "Drain piping": [comp("CO-6", "PVC pipe")]}


def outline(rows):
    """(kind, text, location, qty) of every heading and item, and components as (item_no, qty)."""
    return [(r.kind, r.text, r.location, r.qty) if r.kind != "component" else ("component", r.item_no, r.qty)
            for r in rows]


def test_parser_reads_every_items_location_figures(tmp_path):
    parsed = parse_boq(sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS), "BOQ")
    plan = parsed.locations
    assert plan.names == ["L1", "L2", "L3"] and plan.total_column == 6
    assert plan.quantities == {5: [25, 40, 0], 8: [10, 0, 0], 9: [0, 15, 5], 10: [3, 0, 0]}
    assert list(plan.unsplit) == [11] and "1 + 1 + 0 = 2" in plan.unsplit[11] and "total 5" in plan.unsplit[11]
    assert [l.row.billable_qty for l in parsed.lines] == [65, 2, 10, 20, 3, 5, 0]  # totals, as before
    assert any("Location-wise quantities found for 4 BOQ item(s)" in w for w in parsed.warnings)
    assert any("unclear (rows 11)" in w for w in parsed.warnings)


def test_kytes_groups_items_by_location_after_the_unchanged_ones(tmp_path, template):
    src = sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS)
    parsed, rows, info, result, *_ = convert(src, template, tmp_path / "k.xlsm", APPROVED)
    assert result["ok"], result["errors"]
    assert outline(rows) == [
        ("section", "Test Project", "", None),
        # 1. no location: as they were, in their headings
        ("section", "REFRIGERANT PIPING", "", None),
        ("item", "Chiller 200 TR", "", 2), ("component", "CO-3", 2),
        ("section", "ELECTRICAL AND DUCTING", "", None),
        ("item", "Drain piping", "", 5), ("component", "CO-6", 5),
        ("item", "Grille", "", 0),
        # 2. each location, every item with a quantity there, from all over the BOQ
        ("section", "L1", "L1", None),
        ("section", "REFRIGERANT PIPING", "L1", None),
        ("item", "Copper piping 15.88 mm", "L1", 25), ("component", "CO-1", 25), ("component", "CO-2", 25),
        ("section", "ELECTRICAL AND DUCTING", "L1", None),
        ("item", "Cable laying 4C x 6 sqmm", "L1", 10), ("component", "CO-4", 10),
        ("item", "Copper piping 15.88 mm", "L1", 3), ("component", "CO-1", 3), ("component", "CO-2", 3),
        ("section", "L2", "L2", None),
        ("section", "REFRIGERANT PIPING", "L2", None),
        ("item", "Copper piping 15.88 mm", "L2", 40), ("component", "CO-1", 40), ("component", "CO-2", 40),
        ("section", "ELECTRICAL AND DUCTING", "L2", None),
        ("item", "Duct installation", "L2", 15), ("component", "CO-5", 15),
        ("section", "L3", "L3", None),
        ("section", "ELECTRICAL AND DUCTING", "L3", None),
        ("item", "Duct installation", "L3", 5), ("component", "CO-5", 5),
    ]
    assert info["locations"]["names"] == ["L1", "L2", "L3"] and info["locations"]["items_split"] == 4
    assert any("BOQ row 11" in w and "not grouped by location" in w for w in info["warnings"])


def test_every_component_row_keeps_its_item_and_description(tmp_path, template):
    src = sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS)
    _, rows, _, result, *_ = convert(src, template, tmp_path / "k.xlsm", APPROVED)
    assert result["ok"]
    for r in rows:
        if r.kind == "component":
            item = rows[r.parent]
            assert item.kind == "item" and r.sb_description == item.text and r.qty == item.qty
            assert r.location == item.location
    duct = [r for r in rows if r.item_no == "CO-5"]
    assert [r.work_type for r in duct] == ["Highside Installation"] * 2  # Cost Sheet Type kept
    # Quantities are neither lost nor duplicated: per BOQ row, the copies add up to its total.
    for line in [5, 8, 9, 10]:
        assert sum(r.qty for r in rows if r.kind == "item" and r.source_row == line) == \
            {5: 65, 8: 10, 9: 20, 10: 3}[line]


def test_verification_catches_a_quantity_moved_between_locations(tmp_path, template):
    src = sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS)
    parsed, rows, _, _, lines, written = convert(src, template, tmp_path / "k.xlsm", APPROVED)
    l1, l2 = [r for r in rows if r.kind == "item" and r.source_row == 5]
    l1.qty, l2.qty = l2.qty, l1.qty
    result = kytes.verify(template, tmp_path / "k.xlsm", rows, parsed, lines, written)
    assert not result["ok"] and any("location quantities" in e for e in result["errors"])


def test_a_quantity_edited_in_review_is_not_split(tmp_path, template):
    src = sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS)
    parsed = parse_boq(src, "BOQ")
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty,
                                       {"quantity"} if l.row.row == 9 else set(), APPROVED.get(l.row.text, []), 0)
             for l in parsed.lines}
    lines[9].quantity = 22
    rows, info = kytes.build_rows(parsed, src, lines, "Test Project", {}, template)
    duct = [r for r in rows if r.kind == "item" and r.source_row == 9]
    assert [(r.location, r.qty) for r in duct] == [("", 22)]
    assert any("BOQ row 9" in w and "edited in review" in w for w in info["warnings"])


def test_notes_under_a_heading_of_location_wise_items_are_kept(tmp_path, template):
    """A note row (a heading with no item under it) has no location: it stays once, with its heading,
    in the unchanged part, even when every item of that heading is location-wise. (Seen on a VRF BOQ
    with Level 7 / Level 13 quantities, where such notes were dropped and the export was refused.)"""
    rows_in = [
        ("1", "Supply installation, testing and commissioning of VRF indoor units"),
        ("1.1", "Cassette units"),
        ("1.1.1", "Cassette unit 2 TR", "Nos", 4, 6, 10, 85000),
        ("1.1.2", "Cassette unit 1.5 TR", "Nos", 2, 0, 2, 76000),
        ("", "Scope under HVAC vendor includes unloading, shifting to site"),
        ("", "The Connectivity kits / Distribution Kit are in the vendor's scope"),
    ]
    src = sheet(tmp_path / "v.xlsx", ["S.No", "Description", "Unit", "Level 7", "Level 13", "Total Qty", "Rate"],
                rows_in)
    parsed, rows, _, result, *_ = convert(src, template, tmp_path / "k.xlsm",
                                          {"Cassette unit 2 TR": [comp("CO-1", "Cassette 2 TR")]})
    assert result["ok"], result["errors"]
    heading = "Supply installation, testing and commissioning of VRF indoor units"
    assert outline(rows) == [
        ("section", heading, "", None),  # the BOQ's single title stays the root
        # unchanged part: the notes, once, under their own heading
        ("section", "Scope under HVAC vendor includes unloading, shifting to site", "", None),
        ("section", "The Connectivity kits / Distribution Kit are in the vendor's scope", "", None),
        ("section", "Level 7", "Level 7", None),
        ("section", "Cassette units", "Level 7", None),
        ("item", "Cassette unit 2 TR", "Level 7", 4), ("component", "CO-1", 4),
        ("item", "Cassette unit 1.5 TR", "Level 7", 2),
        ("section", "Level 13", "Level 13", None),
        ("section", "Cassette units", "Level 13", None),
        ("item", "Cassette unit 2 TR", "Level 13", 6), ("component", "CO-1", 6),
    ]


def test_a_boq_without_locations_is_exported_exactly_as_before(tmp_path, template):
    rows_in = [("A", "PIPING"), ("1", "Copper piping", "RM", 25, 400), ("2", "Chiller", "Nos", 2, 9e6)]
    src = sheet(tmp_path / "p.xlsx", ["S.No", "Description", "Unit", "Qty", "Rate"], rows_in)
    parsed, rows, info, result, *_ = convert(src, template, tmp_path / "k.xlsm",
                                             {"Copper piping": [comp("CO-1", "Copper pipe")]})
    assert result["ok"] and parsed.locations is None and info["locations"]["names"] == []
    assert outline(rows) == [("section", "PIPING", "", None), ("item", "Copper piping", "", 25),
                             ("component", "CO-1", 25), ("item", "Chiller", "", 2)]


# ---------------- a BOQ with no total column ----------------

NO_TOTAL = [
    ("1", "Copper piping", "RM", 25, 40),
    ("2", "Cable laying", "MTR", 10, 0),
    ("3", "Duct installation", "SQM", 0, 15),  # 0 under the quantity column: still an item, of 15
]


def test_without_a_total_an_items_quantity_is_its_locations_sum(tmp_path):
    src = sheet(tmp_path / "n.xlsx", ["S.No", "Description", "Unit", "Quantity", None], NO_TOTAL,
                sub=[None, None, None, "Level 1", "Level 2"])
    parsed = parse_boq(src, "BOQ")
    assert parsed.locations.names == ["Level 1", "Level 2"] and parsed.locations.total_column is None
    got = [(l.row.text, l.row.billable_qty, l.row.qty_state) for l in parsed.lines]
    assert got == [("Copper piping", 65, "valid"), ("Cable laying", 10, "valid"),
                   ("Duct installation", 15, "valid")]  # not skipped as a zero quantity under Level 1
    # The quantity column the layout chose keeps its own figure, for the client-format export.
    q = parsed.layout["columns"]["quantity"]
    assert [l.row.column_qty for l in parsed.lines] == [row[q] for row in NO_TOTAL]


def test_the_example_of_the_specification(tmp_path, template):
    src = sheet(tmp_path / "n.xlsx", ["S.No", "Description", "Unit", "Quantity", None], NO_TOTAL,
                sub=[None, None, None, "Level 1", "Level 2"])
    approved = {"Copper piping": [comp("CO-1", "Copper pipe")], "Cable laying": [comp("CO-4", "Cable")],
                "Duct installation": [comp("CO-5", "GI sheet")]}
    _, rows, _, result, *_ = convert(src, template, tmp_path / "k.xlsm", approved)
    assert result["ok"], result["errors"]
    assert outline(rows) == [
        ("section", "Test Project", "", None),
        ("section", "Level 1", "Level 1", None),
        ("item", "Copper piping", "Level 1", 25), ("component", "CO-1", 25),
        ("item", "Cable laying", "Level 1", 10), ("component", "CO-4", 10),
        ("section", "Level 2", "Level 2", None),
        ("item", "Copper piping", "Level 2", 40), ("component", "CO-1", 40),
        ("item", "Duct installation", "Level 2", 15), ("component", "CO-5", 15),
    ]


def test_client_format_export_of_a_boq_without_a_total(tmp_path, indexes):
    """The client-format export copies the quantity column's own figure, and reads back the same."""
    src = sheet(tmp_path / "n.xlsx", ["S.No", "Description", "Unit", "Quantity", None], NO_TOTAL,
                sub=[None, None, None, "Level 1", "Level 2"])
    parsed = parse_boq(src, "BOQ")
    m = indexes.by_no["CO-21405"]
    plans = [ChildPlan(l.row.row, m.item_no, m.item_brief, m.cost_sheet_type, m.class_name, m.cost)
             for l in parsed.lines]
    out = tmp_path / "out.xlsx"
    info = export_boq(src, "BOQ", plans, out, parsed.layout)
    result = verify_export(src, out, "BOQ", info, indexes.by_no)
    assert result["ok"], result["errors"]
    again = parse_boq(out, "BOQ")
    assert [(l.row.text, l.row.billable_qty, [c.item_no for c in l.children]) for l in again.lines] == [
        ("Copper piping", 65, ["CO-21405"]), ("Cable laying", 10, ["CO-21405"]),
        ("Duct installation", 15, ["CO-21405"])]



# ---------------- a costing BOQ: each item's BASIC / NON BILLABLE breakdown goes with it ----------------

def test_an_items_breakdown_moves_with_it_into_its_locations(tmp_path):
    import os
    from pathlib import Path
    from tests.conftest import SAMPLE
    path = Path(os.environ.get("KYTES_TEMPLATE") or SAMPLE / "sample_boq.xlsm")
    if not path.exists():
        pytest.skip("no Kytes template workbook")
    tpl = kytes.load_template(path)
    source = sheet(tmp_path / "jpmc.xlsx", ["Sr. No.", "Description of Work", "Unit", "10th floor", "11th floor",
                                            "Total Qty"], [
        ("2", "Supply and installation of pre-galvanised cable tray"),
        ("2.01", "750 x 75 mm (1.6 mm Thickness)", "Rmt", 10, 20, 30),
        (None, "BASIC"), (None, "Cable Tray", "Rmt", None, None, 30),
        (None, "NON BILLABLE"), (None, "Fittings & Support", "Rmt", None, None, 30),
        (None, "Transport", "Rmt", None, None, 30),
        ("2.02", "600 x 75 mm (1.6 mm Thickness)", "Rmt", 0, 125, 125),
        (None, "BASIC"), (None, "Cable Tray", "Rmt", None, None, 125),
        (None, "NON BILLABLE"), (None, "Fittings & Support", "Rmt", None, None, 125),
    ])
    parsed, rows, info, result, *_ = convert(source, tpl, tmp_path / "out.xlsm", {
        "Cable Tray": [comp("CO-7", "Cable tray 750")]})
    assert result["ok"], result["errors"]
    got = [(r.location, r.text, r.qty) for r in rows if r.kind == "item"]
    assert got == [
        ("10th floor", "750 x 75 mm (1.6 mm Thickness)", 10), ("10th floor", "Cable Tray", 10),
        ("10th floor", "Fittings & Support", 10), ("10th floor", "Transport", 10),
        ("11th floor", "750 x 75 mm (1.6 mm Thickness)", 20), ("11th floor", "Cable Tray", 20),
        ("11th floor", "Fittings & Support", 20), ("11th floor", "Transport", 20),
        ("11th floor", "600 x 75 mm (1.6 mm Thickness)", 125), ("11th floor", "Cable Tray", 125),
        ("11th floor", "Fittings & Support", 125)]
    # Non-billable rows are all there, under their item's NON BILLABLE heading, and never mapped.
    nb = [r for r in rows if r.kind == "item" and r.text in ("Fittings & Support", "Transport")]
    assert len(nb) == 5 and all(rows[r.parent].text == "NON BILLABLE" for r in nb)
    assert all(r.kind != "component" or rows[r.parent].text == "Cable Tray" for r in rows)
    # Nothing is left behind outside the floors.
    assert all(r.location for r in rows if r.kind == "item")


# ---------------- all floors combined, when the client wants one BOQ ----------------

def convert_combined(source, template, out, approved):
    parsed = parse_boq(source, "BOQ")
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       approved.get(l.row.text, []), 0) for l in parsed.lines}
    rows, info = kytes.build_rows(parsed, source, lines, "Test Project", {}, template, floors="combined")
    written = kytes.write_workbook(template, rows, out)
    return rows, info, kytes.verify(template, out, rows, parsed, lines, written)


def test_floors_combined_writes_each_item_once_with_its_total(tmp_path, template):
    src = sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS)
    rows, info, result = convert_combined(src, template, tmp_path / "k.xlsm", APPROVED)
    assert result["ok"], result["errors"]
    assert not any(r.origin == "location" or r.location for r in rows)  # no floor groups at all
    assert outline(rows) == [
        ("section", "Test Project", "", None),
        ("section", "REFRIGERANT PIPING", "", None),
        ("item", "Copper piping 15.88 mm", "", 65), ("component", "CO-1", 65), ("component", "CO-2", 65),
        ("item", "Chiller 200 TR", "", 2), ("component", "CO-3", 2),
        ("section", "ELECTRICAL AND DUCTING", "", None),
        ("item", "Cable laying 4C x 6 sqmm", "", 10), ("component", "CO-4", 10),
        ("item", "Copper piping 15.88 mm", "", 3), ("component", "CO-1", 3), ("component", "CO-2", 3),
        ("item", "Drain piping", "", 5), ("component", "CO-6", 5),
        ("item", "Duct installation", "", 20), ("component", "CO-5", 20),  # installation after supply, as always
        ("item", "Grille", "", 0),
    ]
    assert info["floors"] == "combined" and info["floor_names"] == ["L1", "L2", "L3"]
    assert any("All floors combined" in w for w in info["warnings"])


def test_floors_separate_stays_the_default(tmp_path, template):
    src = sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS)
    *_, info, result, _, _ = convert(src, template, tmp_path / "k.xlsm", APPROVED)
    assert result["ok"] and info["floors"] == "separate" and info["locations"]["items_split"] == 4


def test_an_unknown_floor_option_is_refused(tmp_path, template):
    src = sheet(tmp_path / "t.xlsx", TOTAL_HEADER, TOTAL_ROWS)
    with pytest.raises(kytes.KytesError):
        kytes.build_rows(parse_boq(src, "BOQ"), src, {}, "P", {}, template, floors="per tower")
