"""BOQ rows whose Unit and Quantity cells were filled the wrong way round (units.py).

A clear interchange (a number under Unit, a recognised unit under Qty) is read correctly and
the item is mapped and exported like any other; anything less clear is left as written and
flagged for review; correctly filled rows are never touched."""
import openpyxl
import pytest

from app.services.boq_parser import eligibility as E
from app.services.boq_parser.parser import parse_boq
from app.services.boq_parser.units import interpret, is_unit, unit_key
from app.services.excel_export.exporter import ChildPlan, export_boq
from app.services.excel_export.verifier import verify_export


# ---------------- recognising units ----------------

@pytest.mark.parametrize("text", [
    "RM", "rm", "R.M.", "Rmt", "RMT.", "M", "Mtr", "mtrs", "Meter", "metres", "Running Metre", "Sq.M", "SQM",
    "sq mt", "m²", "M2", "Sq.Ft", "sft", "Cu.M", "cum", "m³", "CFT", "Nos", "No.", "No's", "NOS.", "Each",
    "Pcs", "Set", "Sets", "Pair", "Lot", "LS", "Lump Sum", "Job", "Kg", "kgs", "Ton", "Tonnes", "MT", "Ltr",
    "Litres", "Point", "Pts", "Bags", "per m", "TR", "Days",
])
def test_common_units_in_any_spelling(text):
    assert is_unit(text)


@pytest.mark.parametrize("text", ["", "-", "25", "1,250.5", "as reqd", "Daikin", "see drawing", "abc", "12 Nos"])
def test_non_units(text):
    assert not is_unit(text)


def test_units_this_boq_already_uses_are_learned():
    assert not is_unit("Brl")
    assert is_unit("Brl", {unit_key("Brl")})
    assert is_unit("BRLS", {unit_key("Brl")})  # plural of a learned unit


# ---------------- deciding on one row ----------------

@pytest.mark.parametrize("unit,qty,want_unit,want_qty", [
    (25, "RM", "RM", 25), ("100", "MTR", "MTR", "100"), (500, "SQM", "SQM", 500), (12.5, "Sq.Ft", "Sq.Ft", 12.5),
    ("1,250", "Nos.", "Nos.", "1,250"), (1, "LS", "LS", 1), (3, "sets", "sets", 3), (0, "RM", "RM", 0),
])
def test_clear_interchange_is_corrected(unit, qty, want_unit, want_qty):
    u = interpret(unit, qty)
    assert u.status == "swapped" and u.unit == want_unit and u.qty == want_qty
    assert "interchanged" in u.note


@pytest.mark.parametrize("unit,qty", [
    ("RM", 25), ("Nos", 2), ("Set", 1.5), ("Nos", "1,250"), ("Nos", "LS"), ("Nos", None), (None, 2),
    (None, None), ("", ""), ("-", 2), (0, 5), ("Nos", 0), ("Rmt", "-"),
])
def test_correct_or_merely_incomplete_rows_are_untouched(unit, qty):
    u = interpret(unit, qty)
    assert u.status == "ok" and u.note == "" and u.qty == qty


@pytest.mark.parametrize("unit,qty,why", [
    (25, "as reqd", "not a recognised unit"),  # numeric unit, unrecognisable text: never guessed
    (25, "XYZ", "not a recognised unit"),
    (25, 30, "both numbers"),  # which one is the quantity?
    (None, "RM", "Unit column is blank"),  # a unit with no number beside it
    (-5, "RM", "not a valid quantity"),
])
def test_ambiguous_rows_are_flagged_not_changed(unit, qty, why):
    u = interpret(unit, qty)
    assert u.status == "review" and why in u.note
    assert u.unit == ("" if unit is None else str(unit)) and u.qty == qty  # left exactly as written


# ---------------- parsing a BOQ ----------------

def boq(path, rows, header=("Sl. No.", "Description of Work", "Unit", "Qty", "Rate")):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Price Schedule"
    ws["A1"] = "Bill of Quantities - HVAC"
    for c, h in enumerate(header, start=1):
        ws.cell(3, c, h)
    for r, row in enumerate(rows, start=4):
        for c, v in enumerate(row, start=1):
            ws.cell(r, c, v)
    wb.save(path)
    return path


ROWS = [
    ("1", "Refrigerant piping"),
    ("1.1", "Copper piping 12.7 mm", 25, "RM", 450),       # interchanged
    ("1.2", "Copper piping 15.88 mm", "RM", 40, 520),      # correct
    ("1.3", "Cable laying 4C x 2.5 sqmm", 100, "MTR", 90),  # interchanged
    ("1.4", "GI duct installation", 500, "SQM", 1200),       # interchanged
    ("1.5", "Drain piping", 30, "as reqd", 300),           # ambiguous: flagged
    ("1.6", "Insulation", None, None, 80),                  # blank: the existing rule
]


@pytest.fixture
def swapped_boq(tmp_path):
    return boq(tmp_path / "swap.xlsx", ROWS)


def test_parser_reads_interchanged_rows_correctly_and_keeps_the_source(swapped_boq):
    parsed = parse_boq(swapped_boq, "Price Schedule")
    rows = {l.row.text: l.row for l in parsed.lines}
    assert len(rows) == 6
    pipe = rows["Copper piping 12.7 mm"]
    assert (pipe.uom, pipe.billable_qty, pipe.qty_state, pipe.qty_raw) == ("RM", 25, "valid", "25")
    assert (pipe.source_unit, pipe.source_qty, pipe.unit_qty_fix) == ("25", "RM", "swapped")
    assert (rows["Cable laying 4C x 2.5 sqmm"].uom, rows["Cable laying 4C x 2.5 sqmm"].billable_qty) == ("MTR", 100)
    assert (rows["GI duct installation"].uom, rows["GI duct installation"].billable_qty) == ("SQM", 500)
    ok = rows["Copper piping 15.88 mm"]
    assert (ok.uom, ok.billable_qty, ok.unit_qty_fix, ok.unit_qty_note) == ("RM", 40, "", "")
    drain = rows["Drain piping"]
    assert (drain.uom, drain.qty_raw, drain.unit_qty_fix) == ("30", "as reqd", "review")
    assert rows["Insulation"].unit_qty_fix == ""
    assert any("interchanged on 3 BOQ item(s) (rows 5, 7, 8)" in w for w in parsed.warnings)
    assert any("1 BOQ item(s) may have Unit and Qty interchanged" in w and "rows 9" in w for w in parsed.warnings)


def test_interchanged_items_are_eligible_and_flagged(swapped_boq):
    rows = {l.row.text: l.row for l in parse_boq(swapped_boq, "Price Schedule").lines}
    got = {t: E.check_row(r) for t, r in rows.items()}
    for t in ("Copper piping 12.7 mm", "Cable laying 4C x 2.5 sqmm", "GI duct installation"):
        assert got[t].eligible and "interchanged" in got[t].flag  # mapped, with the note on its suggestions
    assert got["Copper piping 15.88 mm"].eligible and got["Copper piping 15.88 mm"].flag == ""
    drain = got["Drain piping"]
    assert not drain.eligible and drain.reason.startswith(E.SKIP_LABEL) and "check this row" in drain.reason
    blank = got["Insulation"]
    assert not blank.eligible and "interchanged" not in blank.reason


def test_zero_in_the_unit_column_with_a_unit_in_qty_is_a_zero_quantity(tmp_path):
    path = boq(tmp_path / "z.xlsx", [("1", "Copper piping 12.7 mm", 0, "RM"), ("2", "Cable", "MTR", 5)])
    row = parse_boq(path, "Price Schedule").lines[0].row
    ok = E.check_row(row)
    assert row.uom == "RM" and row.qty_state == "zero"
    assert not ok.eligible and ok.zero == "quantity" and "interchanged" in ok.reason


def test_headings_swapped_for_every_item_are_reported(tmp_path):
    path = boq(tmp_path / "h.xlsx", [("1", "Piping", 25, "RM"), ("2", "Cable", 100, "MTR"), ("3", "Duct", 50, "SQM")])
    parsed = parse_boq(path, "Price Schedule")
    assert [(l.row.billable_qty, l.row.uom) for l in parsed.lines] == [(25, "RM"), (100, "MTR"), (50, "SQM")]
    assert any("column headings may be the wrong way round" in w for w in parsed.warnings)


def test_a_unit_the_boq_uses_elsewhere_is_recognised(tmp_path):
    """'Brl' is in no vocabulary, but the BOQ writes it correctly on another row."""
    path = boq(tmp_path / "l.xlsx", [("1", "Oil", "Brl", 4), ("2", "Coolant", 6, "Brl"), ("3", "Grease", 6, "Tub")])
    rows = {l.row.text: l.row for l in parse_boq(path, "Price Schedule").lines}
    assert (rows["Coolant"].uom, rows["Coolant"].billable_qty, rows["Coolant"].unit_qty_fix) == ("Brl", 6, "swapped")
    assert rows["Grease"].unit_qty_fix == "review" and rows["Grease"].uom == "6"  # unknown, not learned: not guessed


def test_detection_follows_the_layout_not_column_positions(tmp_path):
    path = boq(tmp_path / "o.xlsx", [("1", 25, "Copper piping", "RM"), ("2", "RM", "Cable", 7)],
               header=("Item", "Qty", "Description", "UOM"))
    rows = [l.row for l in parse_boq(path, "Price Schedule").lines]
    # Quantity before Unit here: row 1 is filled correctly, row 2 has "RM" under Qty and 7 under UOM.
    assert [(r.billable_qty, r.uom, r.unit_qty_fix) for r in rows] == [(25, "RM", ""), (7, "RM", "swapped")]


def test_correct_boq_parses_exactly_as_before(tmp_path):
    rows = [("1", "VRV", None, None), ("1.1", "ODU 38 HP", "Set", 1), ("1.2", "IDU 2 TR", "Nos", "1,250"),
            ("1.3", "Copper", "Rmt", 12.5), ("1.4", "Bad", "Nos", "LS"), ("1.5", "Zero", "Nos", 0)]
    parsed = parse_boq(boq(tmp_path / "c.xlsx", rows), "Price Schedule")
    assert [(l.row.uom, l.row.billable_qty, l.row.qty_state, l.row.unit_qty_fix) for l in parsed.lines] == [
        ("Set", 1, "valid", ""), ("Nos", 1250, "valid", ""), ("Rmt", 12.5, "valid", ""),
        ("Nos", 0, "invalid", ""), ("Nos", 0, "zero", "")]
    assert not any("interchanged" in w for w in parsed.warnings)


def test_sales_bom_template_rows_are_corrected_too(tmp_path):
    from app.services.excel_processor.workbook import BOQ_REQUIRED
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales BOM"
    header = list(BOQ_REQUIRED) + [h for h in ("Cost Sheet Type", "Billable Qty", "Qty UOM") if h not in BOQ_REQUIRED]
    for c, h in enumerate(header, start=1):
        ws.cell(1, c, h)
    col = {h: i + 1 for i, h in enumerate(header)}
    for r, (uno, brief, sales, qty, uom) in enumerate([("1", "Project", "N", None, None),
                                                       ("1.1", "Copper piping", "Y", "RM", 25),
                                                       ("1.2", "Cable", "Y", 10, "MTR")], start=2):
        for h, v in (("Unique No", uno), ("Item Brief", brief), ("Description", brief), ("Sales Item", sales),
                     ("Billable Qty", qty), ("Qty UOM", uom)):
            if h in col:
                ws.cell(r, col[h], v)
    path = tmp_path / "sb.xlsx"
    wb.save(path)
    parsed = parse_boq(path, "Sales BOM")
    assert parsed.layout["format"] == "sales_bom"
    assert [(l.row.billable_qty, l.row.uom, l.row.unit_qty_fix) for l in parsed.lines] == [
        (25, "RM", "swapped"), (10, "MTR", "")]


# ---------------- export ----------------

def _plan(indexes, row, item_no):
    m = indexes.by_no[item_no]
    return ChildPlan(row, m.item_no, m.item_brief, m.cost_sheet_type, m.class_name, m.cost)


def test_export_carries_the_corrected_quantity_and_unit(swapped_boq, tmp_path, indexes):
    parsed = parse_boq(swapped_boq, "Price Schedule")
    pipe = next(l for l in parsed.lines if l.row.text == "Copper piping 12.7 mm")
    ok = next(l for l in parsed.lines if l.row.text == "Copper piping 15.88 mm")
    out = tmp_path / "out.xlsx"
    info = export_boq(swapped_boq, "Price Schedule", [_plan(indexes, pipe.row.row, "CO-21405"),
                                                      _plan(indexes, ok.row.row, "CO-01383")], out, parsed.layout)
    result = verify_export(swapped_boq, out, "Price Schedule", info, indexes.by_no)
    assert result["ok"], result["errors"]
    ws = openpyxl.load_workbook(out)["Price Schedule"]
    assert [ws.cell(pipe.row.row, c).value for c in (3, 4)] == [25, "RM"]  # the source row as written
    assert [ws.cell(pipe.row.row + 1, c).value for c in (3, 4)] == ["RM", 25]  # its component, corrected

    again = {l.row.text: l for l in parse_boq(out, "Price Schedule").lines}  # reads back the same way
    assert [c.item_no for c in again["Copper piping 12.7 mm"].children] == ["CO-21405"]
    assert (again["Copper piping 12.7 mm"].row.billable_qty, again["Copper piping 12.7 mm"].row.uom) == (25, "RM")


def test_end_to_end_an_interchanged_item_is_mapped_not_skipped(tmp_path, sample_master):
    """Upload, run, approve and export: the corrected item flows through with its note."""
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.conftest import signed_in
    from tests.test_api_flow import wait

    path = boq(tmp_path / "e2e.xlsx", [("1", "2.01 TR FXKQ63ARV16", 2, "Nos"), ("2", "1.59 TR FXKQ50ARV16", "Nos", 3),
                                       ("3", "1.02 TR FXAQ32ARV16", 4, "see note")],
               header=("S.No", "Description", "Unit", "Qty"))
    with TestClient(app) as c:
        signed_in(c)
        b = c.post("/api/uploads/boq", files={"file": ("e2e.xlsx", path.read_bytes())}, data={"project_type": "HVAC"}).json()
        m = c.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
        wait(lambda: next(x for x in c.get("/api/uploads/item-master").json() if x["id"] == m["id"]),
             lambda r: r["status"] == "ready")
        j = c.post("/api/jobs", json={"boq_upload_id": b["id"], "item_master_upload_id": m["id"],
                                      "cost_sheet_types": ["Highside Supply"]}).json()
        j = wait(lambda: c.get(f"/api/jobs/{j['id']}").json(), lambda r: r["status"] in ("completed", "failed"))
        assert j["summary"]["eligibility"]["eligible"] == 2 and j["summary"]["eligibility"]["skipped_unit_qty"] == 1
        descs = {d["description"]: d for d in c.get(f"/api/jobs/{j['id']}/descriptions").json()}
        fixed = descs["2.01 TR FXKQ63ARV16"]
        assert fixed["status"] != "incomplete" and (fixed["uom"], fixed["quantity"]) == ("Nos", 2)
        assert fixed["mappings"] and all(any("interchanged" in f for f in x["flags"]) for x in fixed["mappings"])
        review = descs["1.02 TR FXAQ32ARV16"]
        assert review["status"] == "incomplete" and "check this row" in review["skip_reason"]
        for d in descs.values():
            for x in d["mappings"]:
                c.post(f"/api/mappings/{x['id']}/approve")
        rec = c.post(f"/api/jobs/{j['id']}/export").json()
        assert rec["status"] == "verified", rec["verification"]


def test_verification_still_catches_a_wrong_quantity_under_a_corrected_item(swapped_boq, tmp_path, indexes):
    parsed = parse_boq(swapped_boq, "Price Schedule")
    pipe = next(l for l in parsed.lines if l.row.text == "Copper piping 12.7 mm")
    out = tmp_path / "bad.xlsx"
    info = export_boq(swapped_boq, "Price Schedule", [_plan(indexes, pipe.row.row, "CO-21405")], out, parsed.layout)
    wb = openpyxl.load_workbook(out)
    wb["Price Schedule"].cell(pipe.row.row + 1, 4).value = 99
    wb.save(out)
    result = verify_export(swapped_boq, out, "Price Schedule", info, indexes.by_no)
    assert not result["ok"] and any("quantity" in e for e in result["errors"])
