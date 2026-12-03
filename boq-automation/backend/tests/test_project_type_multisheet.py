"""HVAC / MEP project type, and a client BOQ's relevant worksheets processed together by category."""
import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.services.boq_parser.categories import categorise
from app.services.boq_parser.combine import COMBINED_SHEET, auto_combine
from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from app.services.excel_processor.workbook import inspect_boq

HEAD = ["Sr No", "Description", "Unit", "Qty"]


def book(sheets: dict[str, list]) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


MEP = {
    "Summary": [HEAD, ["1", "Electrical works", "LS", 1]],
    "Plumbing Block A": [HEAD, ["1", "CPVC pipe 25 mm", "RMT", 40]],
    "Electrical": [HEAD, ["1", "MCB 32A", "Nos", 5]],
    "Plumbing Block B": [HEAD, ["1", "CPVC pipe 25 mm", "RMT", 40]],
    "Sheet5": [HEAD, ["1", "SPRINKLER SYSTEM", None, None], ["1.1", "Pendent sprinkler", "Nos", 20],
               ["1.2", "Upright sprinkler", "Nos", 4]],
    "Make List": [["Item", "Make"], ["Pipe", "Astral"]],
    "Pumps": [["Sr No", "Description", "Qty"], ["1", "Transfer pump", 2]],  # no unit: to be confirmed
}


@pytest.mark.parametrize("name,texts,kind,expected", [
    ("Chillers", [], "HVAC", "Chillers"),
    ("AHU", [], "HVAC", "AHUs"),
    ("Fire Fighting Piping", [], "MEP", "Firefighting"),
    ("Chiller Piping", [], "HVAC", "Chiller Piping"),
    ("Civil Works", ["Copper pipe", "Drain pipe"], "MEP", "Civil Works"),
    ("Sheet1", ["Supply air duct", "Return air duct"], "HVAC", "Ducting"),
    ("Sheet2", ["Miscellaneous"], "MEP", "MEP Works"),
])
def test_category_from_name_then_contents(name, texts, kind, expected):
    assert categorise(name, texts, kind) == expected


def combined(tmp_path, sheets, kind="MEP"):
    path = tmp_path / "boq.xlsx"
    path.write_bytes(book(sheets))
    info = inspect_boq(path)
    entries, selected = auto_combine(path, info["sheets"], info["selected_sheet"], kind)
    entry = next(s for s in entries if s["name"] == selected)
    return path, entries, selected, entry


def test_relevant_sheets_are_combined_and_the_rest_explained(tmp_path):
    _, entries, selected, entry = combined(tmp_path, MEP)
    assert selected == COMBINED_SHEET
    # Both plumbing sheets together; the unnamed sheet read from its contents.
    assert entry["combined_from"] == ["Plumbing Block A", "Plumbing Block B", "Electrical", "Sheet5"]
    assert entry["layout"]["categories"]["Sheet5"] == "Firefighting"
    left = {s["name"]: s["review"] for s in entries if "review" in s and not s["review"]["relevant"]}
    assert set(left) == {"Summary", "Make List", "Pumps"}
    assert left["Pumps"]["confirm"] and not left["Summary"]["confirm"]
    parsed = parse_boq(tmp_path / entry["file"], COMBINED_SHEET, entry["layout"])
    assert len(parsed.lines) == 5  # every item once, identical blocks both kept


def convert(tmp_path, entry, sample_boq):
    source = tmp_path / entry["file"]
    parsed = parse_boq(source, COMBINED_SHEET, entry["layout"])
    lines = {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(), [], 0)
             for l in parsed.lines}
    tpl = kytes.load_template(sample_boq)
    rows, info = kytes.build_rows(parsed, source, lines, "Tower", {}, tpl)
    written = kytes.write_workbook(tpl, rows, tmp_path / "k.xlsm")
    result = kytes.verify(tpl, tmp_path / "k.xlsm", rows, parsed, lines, written)
    assert result["ok"], result["errors"]
    return rows, written


def test_kytes_boq_has_a_heading_for_each_category(tmp_path, sample_boq):
    *_, entry = combined(tmp_path, MEP)
    rows, written = convert(tmp_path, entry, sample_boq)

    def path_of(i):
        out = []
        while i is not None:
            out.insert(0, rows[i].text)
            i = rows[i].parent
        return out
    assert [path_of(i) for i, r in enumerate(rows) if r.kind == "item"] == [
        ["Tower", "Plumbing", "Plumbing Block A", "CPVC pipe 25 mm"],
        ["Tower", "Plumbing", "Plumbing Block B", "CPVC pipe 25 mm"],
        ["Tower", "Electrical", "MCB 32A"],  # the sheet is the category: no second level
        ["Tower", "Firefighting", "Sheet5", "SPRINKLER SYSTEM", "Pendent sprinkler"],
        ["Tower", "Firefighting", "Sheet5", "SPRINKLER SYSTEM", "Upright sprinkler"],
    ]
    assert [r.text for r in rows if r.category] == ["Plumbing", "Electrical", "Firefighting"]
    assert len(written["green_rows"]) >= 3


def test_floor_quantities_survive_combining(tmp_path, sample_boq):
    floors = ["Sr No", "Description", "Unit", "Level 1 Quantity", "Level 2 Quantity"]
    totals = ["Sr No", "Description", "Unit", "Level 2", "Level 3", "Total Qty"]
    *_, entry = combined(tmp_path, {"Ducting": [floors, ["1", "GI duct", "SQM", 10, 15]],
                                    "Piping": [totals, ["1", "Copper pipe", "RMT", 4, 6, 10],
                                               ["2", "Drain pipe", "RMT", None, None, 7]]}, "HVAC")
    parsed = parse_boq(tmp_path / entry["file"], COMBINED_SHEET, entry["layout"])
    assert [l.row.billable_qty for l in parsed.lines] == [25, 10, 7]
    assert parsed.locations.names == ["Level 1", "Level 2", "Level 3"]
    assert list(parsed.locations.quantities.values()) == [[10, 15, 0], [0, 4, 6]] and not parsed.locations.unsplit
    rows, _ = convert(tmp_path, entry, sample_boq)
    assert [r.qty for r in rows if r.kind == "item"] == [7, 10, 15, 4, 6]


def test_project_type_is_required_and_every_sheet_is_processed():
    from app.main import app
    from tests.conftest import signed_in
    with TestClient(app) as c:
        c = signed_in(c)
        files = {"file": ("multi.xlsx", book(MEP))}
        assert c.post("/api/uploads/boq", files=files).status_code == 422
        assert c.post("/api/projects", files=files, data={"project_type": "Civil"}).status_code == 422
        p = c.post("/api/projects", files=files, data={"project_type": "hvac"}).json()
        assert p["project_type"] == "HVAC" and p["current_version"]["selected_sheet"] == COMBINED_SHEET
        assert c.patch(f"/api/projects/{p['id']}", json={"project_type": "MEP"}).json()["project_type"] == "MEP"
        # A revision with a new worksheet processes it with the others.
        more = {**MEP, "ELV": [HEAD, ["1", "CCTV camera", "Nos", 8]]}
        r = c.post(f"/api/projects/{p['id']}/versions", files={"file": ("multi2.xlsx", book(more))})
        assert r.status_code == 201, r.text
        up = c.get("/api/uploads/boq", params={"project_id": p["id"]}).json()[0]
        entry = next(s for s in up["sheets"] if s["name"] == up["selected_sheet"])
        assert "ELV" in entry["combined_from"] and len(entry["combined_from"]) == 5
        draft = c.post("/api/projects", data={"name": "Later"}).json()
        assert c.post(f"/api/projects/{draft['id']}/versions", files=files).status_code == 422
        r = c.post(f"/api/projects/{draft['id']}/versions", files=files, data={"project_type": "MEP"})
        assert r.status_code == 201 and r.json()["project_type"] == "MEP"
