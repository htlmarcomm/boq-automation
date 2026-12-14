"""Rows under a numbered BOQ item that are its cost build-up (components it is made of, with HTL's own cost
and no client price) are not mapped (boq_parser.parser.mark_build_up, eligibility.check_row). Nothing
depends on cell colours."""
from openpyxl import Workbook

from app.services.boq_parser.eligibility import check_row
from app.services.boq_parser.layout import detect_layout
from app.services.boq_parser.parser import parse_generic

HEAD = ["Sr. No.", "Description of Item", "Unit", "Qty", "Rate Supply", "Rate Installation", "Amount", "SR", "IR"]


def parse(body):
    wb = Workbook()
    ws = wb.active
    ws.append(HEAD)
    for r in body:
        ws.append(r)
    return parse_generic(ws, detect_layout(ws))


def by_text(p):
    return {l.row.text: l.row for l in p.lines}


BODY = [
    [1, "SPLIT AC UNITS", None, None, None, None, None, None, None],
    [1.1, "2.3 TR Hiwall", "Nos", 2, 100000, 5000, 210000, None, None],
    [None, "Hiwall Unit Rate", "Nos", 2, None, None, None, 80000, 2000],
    [None, "Drain Pump", "Nos", 2, None, None, None, 3000, 500],
    [None, "Copper Pipe", "Rmt", 25, None, None, None, 900, 150],
    [1.2, "2.0 TR Hiwall", "Nos", 1, 90000, 5000, 95000, None, None],
    [None, "Stand", "Nos", 1, None, None, None, 1500, 300],
]


def test_serial_column_is_sr_no_not_the_sr_rate():
    p = parse(BODY)
    assert p.layout["columns"]["serial"] == 0


def test_build_up_rows_are_not_mapped():
    rows = by_text(parse(BODY))
    for name, ref in [("Hiwall Unit Rate", "1.1"), ("Drain Pump", "1.1"), ("Copper Pipe", "1.1"), ("Stand", "1.2")]:
        assert rows[name].part_of_ref == ref
        ok = check_row(rows[name])
        assert not ok.eligible and ok.part_of
    for name in ("2.3 TR Hiwall", "2.0 TR Hiwall"):
        assert not rows[name].part_of and check_row(rows[name]).eligible


def test_an_unnumbered_row_with_its_own_client_price_is_an_item():
    body = BODY[:3] + [[None, "Extra Drain Pump", "Nos", 2, 4000, 500, 9000, 3000, 500]] + BODY[3:]
    rows = by_text(parse(body))
    assert rows["Hiwall Unit Rate"].part_of
    assert not rows["Extra Drain Pump"].part_of
    assert not rows["Drain Pump"].part_of  # the run of build-up rows ended at the priced row


def test_an_unpriced_boq_is_left_as_it_is():
    body = [[c if i not in (4, 5, 6, 7, 8) else None for i, c in enumerate(r)] for r in BODY]
    assert not any(l.row.part_of for l in parse(body).lines)


def test_build_up_stops_at_a_new_heading():
    body = BODY[:2] + [[None, "PIPING", None, None, None, None, None, None, None],
                       [None, "Copper Pipe 12 mm", "Rmt", 25, None, None, None, 900, 150]]
    assert not by_text(parse(body))["Copper Pipe 12 mm"].part_of


# A costing BOQ as clients send it: Sr. No., floor quantities, client rates and amounts, then HTL's SR / IR
# rates. The rows under "1.2 Thickness 0.80 mm sheet" (Ducting with Freight, Acce & supporting, Paint) are
# its cost build-up: kept in the final BOQ, never mapped. Only the numbered items are mapped.
COSTING_HEAD = ["Sr. No.", "Description of item", "Unit", "Qty. Ground Floor", "Qty. Mezzanine", "Qty (Total).",
                "Rate Supply", "Rate Installation", "Amount Supply", "Amount Installation", None, "Remarks",
                "HTL Remarks", None, "SR", "IR", None, None]
COSTING = [
    [1, "Rectangular Ducting"] + [None] * 16,
    [1.1, "Thickness 0.63 mm sheet (24 G)", "Sqm.", 1225, 305, 1530, 1560, 360, 2386800, 550800, None, None, 653,
     None, 1129.6, 247.48, None, None],
    [None, "Ducting with Freight", "Sqm.", None, None, 1530, None, None, None, None, None, None, None, None, 703,
     247.48, 1075590, 378644],
    [None, "Acce & supporting", "Sqm.", None, None, 1530] + [None] * 8 + [50, None, 76500, 0],
    [None, "Paint", "Sqm.", None, None, 1530] + [None] * 8 + [376.6, 0, 576198, 0],
    [1.2, "Thickness 0.80 mm sheet (22 g)", "Sqm.", 150, 85, 235, 1740, 360, 408900, 84600, None, None, 779,
     None, 1255.6, 247.48, None, None],
    [None, "Ducting with Freight", "Sqm.", None, None, 235] + [None] * 8 + [829, 247.48, 194815, 58157],
    [None, "Acce & supporting", "Sqm.", None, None, 235] + [None] * 8 + [50, None, 11750, 0],
    [None, "Paint", "Sqm.", None, None, 235] + [None] * 8 + [376.6, 0, 88501, 0],
]


def costing_sheet():
    wb = Workbook()
    ws = wb.active
    ws.title = "HVAC BOQ"
    ws.append(COSTING_HEAD)
    for r in COSTING:
        ws.append(r)
    return ws


def test_costing_boq_maps_numbered_items_only():
    ws = costing_sheet()
    p = parse_generic(ws, detect_layout(ws))
    got = [(l.row.cust_ref, l.row.description, check_row(l.row).eligible) for l in p.lines]
    assert got == [("1.1", "Thickness 0.63 mm sheet (24 G)", True), ("", "Ducting with Freight", False),
                   ("", "Acce & supporting", False), ("", "Paint", False),
                   ("1.2", "Thickness 0.80 mm sheet (22 g)", True), ("", "Ducting with Freight", False),
                   ("", "Acce & supporting", False), ("", "Paint", False)]
    assert all(l.row.part_of_ref in ("1.1", "1.2") for l in p.lines if not l.row.cust_ref)


def test_a_layout_saved_with_the_sr_rate_as_serial_is_read_with_sr_no():
    """Layouts stored before SR was known to be a rate took column O for the serial number, so every
    build-up row looked numbered (its SR rate read as its serial) and was mapped. They are repaired when read."""
    from app.services.boq_parser.layout import repair_serial
    ws = costing_sheet()
    stored = detect_layout(ws)
    stored["columns"] = {**stored["columns"], "serial": 14}  # as saved by the earlier version
    fixed = repair_serial(stored)
    assert fixed["columns"]["serial"] == 0 and stored["columns"]["serial"] == 14  # the stored one is not changed
    p = parse_generic(ws, fixed)
    assert [l.row.description for l in p.lines if check_row(l.row).eligible] == [
        "Thickness 0.63 mm sheet (24 G)", "Thickness 0.80 mm sheet (22 g)"]
    # A layout whose serial column is a real one is left as it is.
    assert repair_serial(detect_layout(ws)) == detect_layout(ws)
