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
