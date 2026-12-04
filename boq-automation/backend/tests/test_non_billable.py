"""BOQ items marked "non-billable" or "NB" stay in the BOQ and are never mapped to components."""
import io
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.services.boq_parser import billing, eligibility
from app.services.boq_parser.combine import COMBINED_SHEET, auto_combine
from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from app.services.excel_processor.workbook import inspect_boq


@pytest.mark.parametrize("text", [
    "Clamps and supports - Non-Billable", "non billable drain piping", "NONBILLABLE ITEMS", "Cable tray (NB)",
    "Testing of existing panel [N.B.]", "Isolator - NB", "NB items", "NB",
])
def test_descriptions_that_are_marked(text):
    assert billing.in_text(text)


@pytest.mark.parametrize("text", [
    "MS pipe 100 NB", "100 NB pipe class C", "Butterfly valve 25 mm (NB)", "Pipe 150mm - NB", 'Valve 2" (NB)',
    "Pipe of following dia (NB)", "N.B.: rates include all taxes", "Fill the non-billable rate column",
    "Billable cabling", "NBR insulation 19 mm",
])
def test_descriptions_that_are_not(text):
    assert not billing.in_text(text)


@pytest.mark.parametrize("value,marked", [("NB", True), ("(nb)", True), ("Non Billable", True), ("NB item", True),
                                          ("NON-BILLABLE RATE ", False), ("100 NB", False), (1, False), ("Nos", False)])
def test_cells(value, marked):
    assert billing.in_cell(value) is marked


HEAD = ["Sr No", "Description", "Unit", "Qty", "HTL Remark"]
SHEETS = {
    "Electrical": [HEAD, ["1", "WIRING", None, None, None], ["1.1", "Light point wiring", "Nos", 5, None],
                   ["1.2", "Existing point testing (NB)", "Nos", 2, None],
                   ["1.3", "Socket wiring", "Nos", 3, "NB"],
                   ["2", "NON-BILLABLE ITEMS", None, None, None], ["2.1", "Cable ties", "Nos", 100, None],
                   ["3", "CABLES", None, None, None], ["3.1", "Cable 4C x 6 sqmm", "RMT", 50, None]],
    "Plumbing": [HEAD, ["1", "MS pipe 100 NB", "RMT", 40, None], ["2", "Valve non billable", "Nos", 1, None]],
}
EXPECTED = ["Existing point testing (NB)", "Socket wiring", "Cable ties", "Valve non billable"]


def book() -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in SHEETS.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_marks_survive_combining_sheets(tmp_path):
    path = tmp_path / "boq.xlsx"
    path.write_bytes(book())
    info = inspect_boq(path)
    sheets, selected = auto_combine(path, info["sheets"], info["selected_sheet"], "MEP")
    entry = next(s for s in sheets if s["name"] == selected)
    assert selected == COMBINED_SHEET
    for source, sheet, layout in [(tmp_path / entry["file"], selected, entry["layout"])]:
        lines = parse_boq(source, sheet, layout).lines
        assert [l.row.text for l in lines if not eligibility.check_row(l.row).eligible] == EXPECTED
        assert all(eligibility.check_row(l.row).non_billable for l in lines if l.row.text in EXPECTED)


def test_non_billable_items_get_no_components(sample_master):
    from app.main import app
    from tests.conftest import signed_in
    with TestClient(app) as c:
        c = signed_in(c)
        master = c.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
        for _ in range(240):
            state = next(m for m in c.get("/api/uploads/item-master").json() if m["id"] == master["id"])
            if state["status"] != "processing":
                break
            time.sleep(0.5)
        up = c.post("/api/uploads/boq", files={"file": ("nb.xlsx", book())}, data={"project_type": "MEP"}).json()
        job = c.post("/api/jobs", json={"boq_upload_id": up["id"], "item_master_upload_id": master["id"],
                                         "cost_sheet_types": ["Highside Supply", "Lowside Supply"]})
        assert job.status_code in (200, 201, 202), job.text
        jid = job.json()["id"]
        for _ in range(240):
            if c.get(f"/api/jobs/{jid}").json()["status"] in ("completed", "failed"):
                break
            time.sleep(0.5)
        lines = c.get(f"/api/jobs/{jid}/descriptions").json()
        skipped = [d for d in lines if d["status"] == "non_billable"]
        assert [d["description"] for d in skipped] == EXPECTED
        assert all(not d["mappings"] and "Non-billable" in d["skip_reason"] for d in skipped)
        assert all(d["status"] != "non_billable" for d in lines if d not in skipped) and len(lines) == 7
        info = c.get(f"/api/jobs/{jid}").json()["summary"]["eligibility"]
        assert info["skipped_non_billable"] == 4 and info["eligible"] == 3
        # Nor can a component be added by hand.
        item = c.get(f"/api/item-master/{master['id']}/search", params={"q": "cable"}).json()
        item = (item.get("items") if isinstance(item, dict) else item)[0]
        r = c.post(f"/api/descriptions/{skipped[0]['id']}/mappings", json={"item_no": item["item_no"]})
        assert r.status_code == 409 and "non-billable" in r.text.lower()


# ---------------- "main item / BASIC / NON BILLABLE / blank / next item" blocks ----------------

BLOCKS = [["Sr. No.", "Description", "Unit", "Qty"],
          ["1", "TFAHU -01", "Nos", 1], [None, "BASIC", None, None], [None, "TFA", "Nos", 1],
          [None, "NON BILLABLE", None, None], [None, "Transport", None, None], [None, "Canvass", "RMT", 6],
          [None, "Rubber Pad", "Nos", 16], [None, None, None, None],
          ["2", "TFAHU -02", "Nos", 1], [None, "BASIC", None, None], [None, "Cable Tray", "RMT", 4],
          [None, "NON BILLABLE", None, None], [None, "Tray support", "Nos", 8], [None, None, None, None],
          [None, "Loose item after the block", "Nos", 2]]


def block_book(path, sheets=("BOQ",)):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name in sheets:
        ws = wb.create_sheet(name)
        for row in BLOCKS:
            ws.append(row)
    wb.save(path)
    return path


@pytest.mark.parametrize("sheets", [("BOQ",), ("Chillers", "AHU")])
def test_a_block_ends_before_the_next_item(tmp_path, sheets):
    path = block_book(tmp_path / "b.xlsx", sheets)
    info = inspect_boq(path)
    entries, selected = auto_combine(path, info["sheets"], info["selected_sheet"], "HVAC")
    entry = next(s for s in entries if s["name"] == selected)
    source = tmp_path / entry["file"] if entry.get("file") else path
    lines = parse_boq(source, selected, entry["layout"]).lines
    assert [l.row.text for l in lines if l.row.non_billable] == ["Canvass", "Rubber Pad", "Tray support"] * len(sheets)
    assert len(lines) == 8 * len(sheets)


def test_non_billable_rows_take_their_owners_cost_sheet_type(tmp_path, sample_boq):
    path = block_book(tmp_path / "b.xlsx")
    parsed = parse_boq(path, "BOQ")
    mapped = {"TFA": "Highside Supply", "Cable Tray": "Lowside Supply"}

    def approved(text):
        return [{"item_no": f"CO-{text}", "item_brief": text, "cost_sheet_type": mapped[text],
                 "class_name": "Component", "cost": 1}] if text in mapped else []
    lines = {l.row.row: kytes.LineData(l.row.row, "", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                       approved(l.row.text), 0) for l in parsed.lines}
    tpl = kytes.load_template(sample_boq)
    rows, info = kytes.build_rows(parsed, path, lines, "Job", {}, tpl)
    written = kytes.write_workbook(tpl, rows, tmp_path / "k.xlsm")
    result = kytes.verify(tpl, tmp_path / "k.xlsm", rows, parsed, lines, written)
    assert result["ok"], result["errors"]
    got = [(r.text, r.work_type) for r in rows if r.text in
           ("NON BILLABLE", "Transport", "Canvass", "Rubber Pad", "Tray support")]
    assert sorted(set(got)) == [("Canvass", "Highside Supply"), ("NON BILLABLE", "Highside Supply"),
                                ("NON BILLABLE", "Lowside Supply"), ("Rubber Pad", "Highside Supply"),
                                ("Transport", "Highside Supply"), ("Tray support", "Lowside Supply")]
    assert all(r.work_type == "Section" for r in rows if r.kind == "section" and r.text == "BASIC")
    head, data = kytes.read_back(tmp_path / "k.xlsm", tpl.header_row)
    cells = [(kytes._at(g, tpl.cols["item_brief"]), kytes._at(g, tpl.cols["cost_sheet_type"])) for g in data]
    assert ("NON BILLABLE", "Highside Supply") in cells and ("NON BILLABLE", "Section") not in cells


def test_the_next_numbered_item_is_not_under_the_previous_items_non_billable_block(tmp_path):
    # JPMC costing BOQ: "2 Supply ... cable tray / 2.01 item / BASIC / NON BILLABLE / 2.02 item ...".
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BOQ"
    for row in [["Sr. No.", "Description of Work", "Unit", "Total Qty"],
                ["2", "Supply and installation of pre-galvanised cable tray", None, None],
                ["2.01", "750 x 75 mm (1.6 mm Thickness)", "Rmt", 30], [None, "BASIC", None, None],
                [None, "Cable Tray", "Rmt", 30], [None, "NON BILLABLE", None, None],
                [None, "Fittings & Support", "Rmt", 30], [None, "Transport", "Rmt", 30], [None, None, None, None],
                ["2.02", "600 x 75 mm (1.6 mm Thickness)", "Rmt", 125], [None, "BASIC", None, None],
                [None, "Cable Tray", "Rmt", 125], [None, "NON BILLABLE", None, None],
                [None, "Fittings & Support", "Rmt", 125], [None, None, None, None],
                ["2.03", "500 x 75 mm (1.6 mm Thickness)", "Rmt", 210]]:
        ws.append(row)
    wb.save(tmp_path / "jpmc.xlsx")
    parsed = parse_boq(tmp_path / "jpmc.xlsx", "BOQ")
    heads = {r.row: r.description for r in parsed.rows}
    items = [l for l in parsed.lines if l.row.cust_ref]
    assert [l.row.cust_ref for l in items] == ["2.01", "2.02", "2.03"]
    for l in items:
        assert not l.row.non_billable
        assert heads[l.row.parent_row] == "Supply and installation of pre-galvanised cable tray"
        assert all(a.description not in ("BASIC", "NON BILLABLE") for a in l.ancestors)
    assert [l.row.text for l in parsed.lines if l.row.non_billable] == ["Fittings & Support", "Transport",
                                                                       "Fittings & Support"]
    assert {heads[l.row.parent_row] for l in parsed.lines if l.row.text == "Cable Tray"} == {"BASIC"}
