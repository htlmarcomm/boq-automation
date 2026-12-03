"""Several worksheets of one client BOQ processed as one, one below the other."""
import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.services.boq_parser.combine import COMBINED_SHEET, combine_sheets, combined_entry
from app.services.boq_parser.parser import parse_boq
from app.services.excel_processor.workbook import WorkbookError, inspect_boq


def _workbook() -> bytes:
    wb = openpyxl.Workbook()
    el = wb.active
    el.title = "Electrical"
    el.append(["Electrical package"])
    el.append(["Sr No", "Description", "Unit", "Qty", "Rate", "Remarks"])
    el.append(["1", "POINT WIRING", None, None, None, None])
    el.append(["1.1", "MCB controlled primary point", "Pt", 50, 1200, "as per drawing"])
    el.append(["1.2", "Secondary point", "Pt", 25, 300, None])
    el.append([None, "Total", None, None, None, None])
    ff = wb.create_sheet("Firefighting")
    ff.append(["Item", "Item Description", "Qty", "UOM"])  # other column order, no rate
    ff.append(["1", "SPRINKLER SYSTEM", None, None])
    ff.append(["1.1", "Pendent sprinkler 68 deg C", 120, "Nos"])
    ff.append(["2", "HYDRANT SYSTEM", None, None])
    ff.append(["2.1", "Landing valve 63mm", 4, "Nos"])
    wb.create_sheet("Summary").append(["Package", "Amount"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def source(tmp_path):
    p = tmp_path / "multi.xlsx"
    p.write_bytes(_workbook())
    return p


def _entries(path, names):
    by = {s["name"]: s for s in inspect_boq(path)["sheets"]}
    return [by[n] for n in names]


def test_sheets_one_below_the_other_each_under_its_name(source, tmp_path):
    layout = combine_sheets(source, _entries(source, ["Electrical", "Firefighting"]), tmp_path / "c.xlsx")
    entry = combined_entry(layout)
    assert entry["combined_from"] == ["Electrical", "Firefighting"] and entry["file"]
    p = parse_boq(tmp_path / "c.xlsx", COMBINED_SHEET, entry["layout"])
    got = [([a.text for a in reversed(l.ancestors)], l.row.text, l.row.billable_qty, l.row.uom) for l in p.lines]
    assert got == [
        (["Electrical", "POINT WIRING"], "MCB controlled primary point", 50, "Pt"),
        (["Electrical", "POINT WIRING"], "Secondary point", 25, "Pt"),
        # Firefighting's "1" starts under its own sheet, not inside Electrical's section 1.
        (["Firefighting", "SPRINKLER SYSTEM"], "Pendent sprinkler 68 deg C", 120, "Nos"),
        (["Firefighting", "HYDRANT SYSTEM"], "Landing valve 63mm", 4, "Nos"),
    ]
    # Each sheet alone gives the same items: nothing lost or added by combining.
    alone = sum(len(parse_boq(source, n, e["layout"]).lines)
                for n, e in zip(["Electrical", "Firefighting"], _entries(source, ["Electrical", "Firefighting"])))
    assert alone == len(p.lines)


def test_rates_and_remarks_are_carried(source, tmp_path):
    combine_sheets(source, _entries(source, ["Electrical", "Firefighting"]), tmp_path / "c.xlsx")
    ws = openpyxl.load_workbook(tmp_path / "c.xlsx")[COMBINED_SHEET]
    head = [c.value for c in ws[1]]
    rows = [dict(zip(head, (c.value for c in r))) for r in ws.iter_rows(min_row=2)]
    first = next(r for r in rows if r["Description"] == "MCB controlled primary point")
    assert (first["Rate"], first["Remarks"], first["Source Row"]) == (1200, "as per drawing", "Electrical!4")


def test_unready_sheets_are_refused(source, tmp_path):
    with pytest.raises(WorkbookError, match="at least two"):
        combine_sheets(source, _entries(source, ["Electrical"]), tmp_path / "c.xlsx")
    bad = _entries(source, ["Electrical", "Summary"])
    with pytest.raises(WorkbookError, match="Summary"):
        combine_sheets(source, bad, tmp_path / "c.xlsx")


def test_combine_through_the_api():
    from app.main import app
    from tests.conftest import signed_in
    with TestClient(app) as c:
        c = signed_in(c)
        up = c.post("/api/uploads/boq", files={"file": ("multi.xlsx", _workbook())}, data={"project_type": "HVAC"}).json()
        r = c.post(f"/api/uploads/boq/{up['id']}/combine", json={"sheets": ["Electrical", "Firefighting"]})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["upload"]["selected_sheet"] == COMBINED_SHEET and body["summary"]["lines"] == 4
        prev = c.get(f"/api/uploads/boq/{up['id']}/preview").json()
        assert prev["sheet"] == COMBINED_SHEET and prev["rows"][1][1] == "Electrical"
        # Choosing one original worksheet again still works.
        r = c.put(f"/api/uploads/boq/{up['id']}/layout", json={"sheet": "Firefighting", "header_row": 1,
                                                                "columns": {"serial": 0, "description": 1,
                                                                            "quantity": 2, "unit": 3}})
        assert r.status_code == 200 and r.json()["summary"]["lines"] == 2
        r = c.put(f"/api/uploads/boq/{up['id']}/layout", json={"sheet": COMBINED_SHEET, "header_row": 1, "columns": {}})
        assert r.status_code == 200 and r.json()["upload"]["selected_sheet"] == COMBINED_SHEET
        assert c.post(f"/api/uploads/boq/{up['id']}/combine", json={"sheets": ["Electrical"]}).status_code == 422
