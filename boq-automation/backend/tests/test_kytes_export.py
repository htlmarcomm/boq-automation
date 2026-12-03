"""Final BOQ in the Kytes Sales BOM format: structure, content preservation and the API."""
import io
import time
import zipfile

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.services.boq_parser.parser import parse_boq
from app.services.excel_export import kytes
from tests.test_generic_boq import client_boq

# The sample Sales BOM workbook is the Kytes BOQ Import template (BOQ_IMPORT_REST_PROD_V15).
UOMS = ["NOS", "SET", "LOT", "RMT", "SQMT", "CUM", "KG", "LTR", "MTR", "EACH", "LS", "SECTION"]


@pytest.fixture(scope="module")
def template(sample_boq):
    return kytes.load_template(sample_boq)


def lines_for(parsed, approved=None):
    approved = approved or {}
    return {l.row.row: kytes.LineData(l.row.row, "matched", l.row.text, l.row.uom, l.row.billable_qty, set(),
                                      approved.get(l.row.row, []), 0) for l in parsed.lines}


def convert(source, template, out, approved=None, sheet=None):
    parsed = parse_boq(source, sheet) if sheet else parse_boq(source)
    lines = lines_for(parsed, approved)
    master = {c.item_no: c for l in parsed.lines for c in l.children}
    rows, info = kytes.build_rows(parsed, source, lines, "Test Project", master, template)
    written = kytes.write_workbook(template, rows, out)
    result = kytes.verify(template, out, rows, parsed, lines, written)
    convert.written = written
    return parsed, rows, info, result


def test_template_columns_found_by_header(template):
    assert template.header_row == 2 and template.cols["unique_no"] == "A" and template.cols["item_no"] == "V"
    assert "Section" in template.item_types and "NOS" in template.uoms and template.has_macros


def sales_bom_only(sample_boq, path):
    """A workbook with nothing but a Sales BOM sheet, its text stored inline (no shared strings)."""
    wb = openpyxl.load_workbook(sample_boq)
    for name in list(wb.sheetnames):
        if name != "Sales BOM":
            del wb[name]
    wb.save(path)
    return path


def test_a_sales_bom_sheet_alone_is_a_template(sample_boq, tmp_path):
    tpl = kytes.load_template(sales_bom_only(sample_boq, tmp_path / "sb.xlsx"))
    assert tpl.cols["class_name"] == "U" and "SET" in tpl.uoms and "Highside Supply" in tpl.cost_sheet_types


def test_rejects_a_workbook_without_a_sales_bom(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.title = "BOQ"
    wb.save(tmp_path / "x.xlsx")
    with pytest.raises(kytes.KytesError, match="Sales BOM"):
        kytes.load_template(tmp_path / "x.xlsx")


def test_rejects_a_sales_bom_without_a_required_column(sample_boq, tmp_path):
    wb = openpyxl.load_workbook(sample_boq, keep_vba=True)
    wb["Sales BOM"]["V2"] = "Notes"
    wb.save(tmp_path / "t.xlsm")
    with pytest.raises(kytes.KytesError, match="item no"):
        kytes.load_template(tmp_path / "t.xlsm")


@pytest.mark.parametrize("raw,expected", [("Nos", ("NOS", True)), ("Nos.", ("NOS", True)), ("No.", ("NOS", True)),
                                          ("Sets", ("SET", True)), ("Rmt", ("RMT", True)), ("Sq.m", ("SQMT", True)),
                                          ("R.M.", ("RMT", True)), ("Job", ("Job", False)), ("-", ("", False))])
def test_uom_matched_only_to_the_same_unit(raw, expected):
    assert kytes.match_uom(raw, UOMS) == expected


def test_sales_bom_source_keeps_numbers_lines_and_components(sample_boq, template, tmp_path):
    out = tmp_path / "out.xlsm"
    first = parse_boq(sample_boq).lines[1]
    approved = {first.row.row: [{"item_no": "CO-99999", "item_brief": "TEST COMPONENT", "class_name": "Component",
                                 "cost_sheet_type": "Highside Installation", "cost": 12.5}]}
    parsed, rows, info, result = convert(sample_boq, template, out, approved)
    assert result["ok"], result["errors"]
    assert info["numbering"] == "preserved" and result["checks"]["macros_identical"]
    assert result["checks"]["cells_mismatched"] == 0
    # Every BOQ item once, with its description exactly as in the workbook.
    items = [r for r in rows if r.kind == "item"]
    assert [r.source_row for r in items] == [l.row.row for l in parsed.lines]
    assert all(r.text == (l.row.description or l.row.item_brief) for r, l in zip(items, parsed.lines))
    # The approved component follows the components already under its item.
    added = next(r for r in rows if r.origin == "approved")
    assert added.parent_ref == first.row.unique_no
    assert added.ref == f"{first.row.unique_no}.{len(first.children) + 1}"
    assert added.qty == first.row.billable_qty and added.work_type == "Highside Installation"
    wb = openpyxl.load_workbook(out, read_only=True)
    data = [r for r in wb["Sales BOM"].iter_rows(min_row=3, values_only=True) if r[3]]
    sb = {k.ref: v for k, v in zip(rows, data)}  # rows are written in order; the numbers are not
    untouched = [tuple(r) for r in wb["Project Items"].iter_rows(values_only=True)]
    wb.close()
    assert sb[added.ref][21] == "CO-99999" and sb[added.ref][20] == "Component"
    assert all(v[0] is None and v[1] is None and v[15] is None for v in data)  # Unique No, Parent, Internal Ref
    assert sb[added.ref][3] == "TEST COMPONENT" and sb[added.ref][7] == "Highside Installation"
    assert sb[added.ref][22] == "Item" and sb[added.ref][6] == "N"
    assert len(sb) == len(rows)
    t = openpyxl.load_workbook(sample_boq, read_only=True)
    assert untouched == [tuple(r) for r in t["Project Items"].iter_rows(values_only=True)]  # other sheets as they were
    t.close()


def test_every_component_row_carries_its_parent_description_exactly(sample_boq, template, tmp_path):
    out = tmp_path / "out.xlsm"
    parsed = parse_boq(sample_boq)
    line = next(l for l in parsed.lines if l.children)  # components already in the BOQ, plus two new ones
    approved = {line.row.row: [
        {"item_no": "CO-99991", "item_brief": "FIRST NEW COMPONENT", "class_name": "Component",
         "cost_sheet_type": "Highside Supply", "cost": 1},
        {"item_no": "CO-99992", "item_brief": "SECOND NEW COMPONENT", "class_name": "Component",
         "cost_sheet_type": "Highside Installation", "cost": 1}]}
    parsed, rows, info, result = convert(sample_boq, template, out, approved)
    assert result["ok"], result["errors"]
    wb = openpyxl.load_workbook(out, read_only=True)
    data = [r for r in wb["Sales BOM"].iter_rows(min_row=3, values_only=True) if r[3]]
    wb.close()
    col = ord(template.cols["description"]) - ord("A")
    checked = 0
    for k, cells in zip(rows, data):
        if k.kind != "component" or k.parent is None or rows[k.parent].kind != "item":
            continue
        parent = data[k.parent]
        assert cells[col] == parent[col], (k.item_no, cells[col], parent[col])  # word for word, not the brief
        checked += 1
    kids = [r for r in rows if r.kind == "component" and r.line_row == line.row.row]
    assert len(kids) == len(line.children) + 2 and checked >= len(kids)
    assert all(r.sb_description == rows[kids[0].parent].sb_description for r in kids)
    assert all(r.sb_description != r.sb_brief for r in kids)  # never the component's own wording
    # The verifier refuses a component row whose description differs from its item's.
    kids[0].sb_description = "COMPONENT OWN DESCRIPTION"
    again = kytes.verify(template, out, rows, parsed, lines_for(parsed, approved), convert.written)
    assert any("does not carry its BOQ item's description" in e for e in again["errors"])


def test_sales_bom_only_workbook_is_filled(sample_boq, tmp_path):
    tpl = kytes.load_template(sales_bom_only(sample_boq, tmp_path / "sb.xlsx"))
    parsed, rows, info, result = convert(sample_boq, tpl, tmp_path / "out.xlsx")
    assert result["ok"], result["errors"]
    wb = openpyxl.load_workbook(tmp_path / "out.xlsx", read_only=True)
    assert wb.sheetnames == ["Sales BOM"]
    data = [r for r in wb["Sales BOM"].iter_rows(min_row=3, values_only=True) if r[3]]
    wb.close()
    assert len(data) == len(rows) and data[0][3] == rows[0].sb_brief
    full = openpyxl.load_workbook(tmp_path / "out.xlsx")["Sales BOM"]
    brief = openpyxl.utils.column_index_from_string(tpl.cols["item_brief"])
    for i, r in enumerate(rows):
        others = {full.cell(3 + i, c).fill.fgColor.rgb for c in range(1, 25) if c != brief}
        assert "FFFFFF00" not in others  # never the whole row
        assert (full.cell(3 + i, brief).fill.fgColor.rgb == "FFFFFF00") == (r.kind == "component")
    assert result["checks"]["components_highlighted"] == sum(r.kind == "component" for r in rows)


def test_generic_boq_gets_one_root_a_tree_and_its_own_text(tmp_path, template):
    src = client_boq(tmp_path / "client.xlsx")
    out = tmp_path / "out.xlsm"
    parsed = parse_boq(src, "Price Schedule")
    line = parsed.lines[1]
    approved = {line.row.row: [{"item_no": "CO-1", "item_brief": "CASSETTE 1.59 TR", "class_name": "Component",
                                "cost_sheet_type": "Highside Supply", "cost": 0}]}
    parsed, rows, info, result = convert(src, template, out, approved, sheet="Price Schedule")
    assert result["ok"], result["errors"]
    assert info["numbering"] == "generated"
    assert rows[0].ref == "1" and all(r.ref.startswith("1.") for r in rows[1:])
    by_text = {r.text: r for r in rows}
    assert by_text["HVAC WORKS"].kind == "section" and by_text["HVAC WORKS"].client_ref == "A"
    # The specification row stays with its item, word for word.
    assert by_text["1.59 TR FXKQ50ARV16\nMake: Daikin"].qty == 3
    assert by_text["2.01 TR FXKQ63ARV16"].selling_rate == 85000 and by_text["2.01 TR FXKQ63ARV16"].uom_written == "NOS"
    comp = next(r for r in rows if r.kind == "component")
    assert comp.parent_ref == by_text["1.59 TR FXKQ50ARV16\nMake: Daikin"].ref and comp.qty == 3
    assert not any("Sub Total" in r.text for r in rows)


def test_verify_catches_a_changed_cell(sample_boq, template, tmp_path):
    out = tmp_path / "out.xlsm"
    parsed, rows, info, result = convert(sample_boq, template, out)
    assert result["ok"]
    item = next(r for r in rows if r.kind == "item")
    original = item.text
    item.text = original + " (edited)"  # what the file should hold no longer matches what is in it
    again = kytes.verify(template, out, rows, parsed, lines_for(parsed), convert.written)
    assert not again["ok"] and any("description changed" in e or "expected" in e for e in again["errors"])


# ---- through the API ----

@pytest.fixture(scope="module")
def client():
    from app.main import app
    from tests.conftest import signed_in
    with TestClient(app) as c:
        yield signed_in(c)


def wait(fn, done, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        r = fn()
        if done(r):
            return r
        time.sleep(0.2)
    raise AssertionError("timed out")


@pytest.fixture(scope="module")
def job(client, sample_boq, sample_master):
    b = client.post("/api/uploads/boq", files={"file": ("sample_boq.xlsm", sample_boq.read_bytes())}, data={"project_type": "HVAC"}).json()
    m = client.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
    wait(lambda: next(x for x in client.get("/api/uploads/item-master").json() if x["id"] == m["id"]),
         lambda r: r["status"] == "ready")
    j = client.post("/api/jobs", json={"boq_upload_id": b["id"], "item_master_upload_id": m["id"],
                                       "cost_sheet_types": ["Highside Supply", "Highside Installation"]}).json()
    wait(lambda: client.get(f"/api/jobs/{j['id']}").json(), lambda r: r["status"] in ("completed", "failed"))
    return client.get(f"/api/jobs/{j['id']}").json()


def test_generation_needs_a_template(client, job):
    if client.get("/api/kytes/template").json()["available"]:
        pytest.skip("a template is already stored")
    rec = client.post(f"/api/jobs/{job['id']}/kytes").json()
    assert rec["status"] == "failed" and "template" in rec["validation"]["errors"][0]


def test_template_upload_is_checked(client, sample_master):
    r = client.post("/api/kytes/template", files={"file": ("m.xlsx", sample_master.read_bytes())})
    assert r.status_code == 422


def test_generate_preview_and_download(client, job, sample_boq):
    r = client.post("/api/kytes/template", files={"file": ("BOQ_IMPORT.xlsm", sample_boq.read_bytes())})
    assert r.status_code == 200 and r.json()["available"], r.text
    descs = client.get(f"/api/jobs/{job['id']}/descriptions").json()
    d = next(x for x in descs if x["mappings"])
    m = d["mappings"][0]
    client.post(f"/api/mappings/{m['id']}/approve")
    rec = client.post(f"/api/jobs/{job['id']}/kytes").json()
    assert rec["status"] == "verified", rec["validation"]
    s = rec["summary"]
    assert s["validation_status"] in ("passed", "passed_with_warnings")
    assert s["components_approved"] >= 1 and s["pending_components"] > 0
    assert s["rows"] == s["sections"] + s["parent_items"] + s["components"]
    preview = client.get(f"/api/kytes-exports/{rec['id']}/preview").json()
    assert preview["total"] == s["rows"] and preview["columns"][0] == "Unique No"
    row = next(x for x in preview["rows"] if x["item_no"] == m["item_no"])
    assert row["class_name"] in ("Component", "Installation")
    data = client.get(f"/api/kytes-exports/{rec['id']}/download").content
    with zipfile.ZipFile(io.BytesIO(data)) as z, zipfile.ZipFile(sample_boq) as t:
        assert z.read("xl/vbaProject.bin") == t.read("xl/vbaProject.bin")
    listed = client.get(f"/api/jobs/{job['id']}/kytes").json()
    assert listed[0]["id"] == rec["id"]
