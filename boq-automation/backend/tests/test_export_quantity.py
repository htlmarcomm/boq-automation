"""Inserted component rows carry their parent item's quantity and unit, in whichever columns the
BOQ's own layout uses for them, without touching the parent or the formatting."""
import re
import zipfile

import openpyxl
import pytest

from app.services.boq_parser.parser import parse_boq
from app.services.excel_export.exporter import ChildPlan, export_boq
from app.services.excel_export.verifier import verify_export
from app.services.excel_processor.workbook import inspect_boq

YELLOW = "FFFFFF00"


def plan(indexes, row, item_no, cost_sheet_type=None):
    m = indexes.by_no[item_no]
    return ChildPlan(row, m.item_no, m.item_brief, cost_sheet_type or m.cost_sheet_type, m.class_name, m.cost)


def exported(src, sheet, plans, tmp_path, indexes):
    parsed = parse_boq(src, sheet)
    out = tmp_path / "out.xlsx"
    info = export_boq(src, sheet, [p(parsed) if callable(p) else p for p in plans], out, parsed.layout)
    result = verify_export(src, out, sheet, info, indexes.by_no)
    assert result["ok"], result["errors"]
    return out, info, parsed


def layout_boq(path, header, columns, rows, sheet="Price Schedule", number_format=None):
    """A client BOQ with the given header row; `columns` maps each header's position to a row field."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    for c, h in enumerate(header, start=1):
        ws.cell(3, c, h)
    for r, row in enumerate(rows, start=4):
        for field, c in columns.items():
            ws.cell(r, c, row.get(field))
        if number_format and row.get("qty") is not None:
            ws.cell(r, columns["qty"]).number_format = number_format
    wb.save(path)
    return path


ROWS = [
    {"sl": "1", "desc": "Supply of VRV outdoor units"},
    {"sl": "1.1", "desc": "38 HP RXQ38BRY16", "unit": "Set", "qty": 12.5},
    {"sl": "1.2", "desc": "2.01 TR FXKQ63ARV16", "unit": "Nos", "qty": 7},
]


def test_every_component_of_a_parent_gets_the_parents_quantity_and_unit(tmp_path, indexes):
    src = layout_boq(tmp_path / "a.xlsx", ["Sl. No.", "Description of Work", "Unit", "Qty"],
                     {"sl": 1, "desc": 2, "unit": 3, "qty": 4}, ROWS, number_format="0.00")
    parsed = parse_boq(src, "Price Schedule")
    odu, idu = (l.row.row for l in parsed.lines)
    out, info, _ = exported(src, "Price Schedule", [
        plan(indexes, odu, "CO-21405"), plan(indexes, odu, "CO-16001", "Highside Installation"),
        plan(indexes, idu, "CO-01383")], tmp_path, indexes)
    ws = openpyxl.load_workbook(out)["Price Schedule"]
    qty = lambda r: ws.cell(r, 4).value  # noqa: E731
    # Rows: 5 = ODU line, 6-7 its two components, 8 = IDU line, 9 its component.
    assert [ws.cell(r, 2).value for r in (5, 8)] == ["38 HP RXQ38BRY16", "2.01 TR FXKQ63ARV16"]
    assert qty(5) == 12.5 and qty(6) == 12.5 and qty(7) == 12.5  # copied, never multiplied or summed
    assert qty(8) == 7 and qty(9) == 7
    for r in (6, 7, 9):
        assert isinstance(qty(r), (int, float))  # a real number, not text
        assert ws.cell(r, 3).value == ws.cell(5 if r < 8 else 8, 3).value  # the parent's unit, as written
        assert ws.cell(r, 4).number_format == "0.00"  # displays like the parent's quantity
        assert ws.cell(r, 2).fill.fgColor.rgb == YELLOW  # the Item Brief cell only
        assert not any(ws.cell(r, c).fill.fgColor.rgb == YELLOW for c in range(1, 7) if c != 2)
    assert ws.cell(5, 4).fill.fgColor.rgb != YELLOW  # the parent keeps its own look
    assert info["columns"]["quantity"] == "D" and info["columns"]["unit"] == "C"
    assert [ws.cell(r, 3).value for r in (6, 7, 9)] == ["Set", "Set", "Nos"]


@pytest.mark.parametrize("header,columns", [
    (["Item", "Qty", "Description", "UOM"], {"sl": 1, "qty": 2, "desc": 3, "unit": 4}),  # quantity first
    (["Sr", "Particulars", "Unit", "Rate", "Quantity", "Remarks"], {"sl": 1, "desc": 2, "unit": 3, "qty": 5}),
    (["Description of Works", "Nos", "Unit"], {"desc": 1, "qty": 2, "unit": 3}),  # no serial column at all
])
def test_quantity_column_is_found_from_the_layout_not_hardcoded(tmp_path, indexes, header, columns):
    src = layout_boq(tmp_path / "b.xlsx", header, columns, ROWS)
    parsed = parse_boq(src, "Price Schedule")
    want_col = columns["qty"]
    assert parsed.layout["columns"]["quantity"] == want_col - 1
    out, info, _ = exported(src, "Price Schedule", [plan(indexes, parsed.lines[0].row.row, "CO-21405"),
                                                    plan(indexes, parsed.lines[0].row.row, "CO-16001")],
                            tmp_path, indexes)
    ws = openpyxl.load_workbook(out)["Price Schedule"]
    assert [ws.cell(r, want_col).value for r in (5, 6, 7)] == [12.5, 12.5, 12.5]
    assert ws.cell(8, want_col).value == 7  # the next item is untouched
    # Besides the columns the app owns, only quantity and unit are filled on the component rows.
    letter = openpyxl.utils.get_column_letter
    owned = {info["columns"][k] for k in ("description", "mapped_item_no", "cost_sheet_type")}
    for r in (6, 7):
        filled = {letter(c) for c in range(1, ws.max_column + 1) if ws.cell(r, c).value is not None}
        assert filled == owned | {letter(want_col), letter(columns["unit"])}
        assert ws.cell(r, columns["unit"]).value == "Set"


def test_google_sheets_split_quantity_columns(tmp_path, indexes):
    """The quantity sits under a merged "Quantity" heading with Level 7 / Level 13 / Total below it:
    the component takes the parent's Total figure and lands in that same column."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Part1-VRF System"
    for c, h in enumerate(["Sr. No.", "Description of Works", "Quantity", None, None, "Unit", "Supply\nRate"], start=1):
        ws.cell(7, c, h)
    for c, h in zip((3, 4, 5), ("Level 7", "Level 13", "Total")):
        ws.cell(8, c, h)
    ws.merge_cells("C7:E7")
    data = [("1.0", "VRF / VRV SYSTEM (HI SIDE)"), (None, "Supply of Outdoor Units suitable for R410A"),
            (None, "Top Discharge type Air-cooled Outdoor unit"),
            ("1.1.1", "20 HP VRF ODU", 0, 0, 0, "Set"), ("1.1.2", "18 HP VRF ODU", 9, 7, 16, "Sets"),
            ("2.0", "INDOOR UNITS")]
    for r, row in enumerate(data, start=10):
        for c, v in enumerate(row, start=1):
            ws.cell(r, c, v)
    src = tmp_path / "gsheet.xlsx"
    wb.save(src)
    with zipfile.ZipFile(src) as z:  # drop <dimension>, as Google Sheets does
        parts = {n: z.read(n) for n in z.namelist()}
    parts["xl/worksheets/sheet1.xml"] = re.sub(rb"<dimension[^>]*/>", b"", parts["xl/worksheets/sheet1.xml"])
    with zipfile.ZipFile(src, "w") as z:
        for n, d in parts.items():
            z.writestr(n, d)

    lay = inspect_boq(src)["sheets"][0]["layout"]
    parsed = parse_boq(src, "Part1-VRF System", lay)
    row = next(l.row.row for l in parsed.lines if l.row.text == "18 HP VRF ODU")
    out = tmp_path / "g_out.xlsx"
    info = export_boq(src, "Part1-VRF System", [plan(indexes, row, "CO-21405"), plan(indexes, row, "CO-16001")],
                      out, parsed.layout)
    assert verify_export(src, out, "Part1-VRF System", info, indexes.by_no)["ok"]
    sheet = openpyxl.load_workbook(out)["Part1-VRF System"]
    assert info["columns"]["quantity"] == "E"
    parent = next(r for r in range(1, sheet.max_row + 1) if sheet.cell(r, 2).value == "18 HP VRF ODU")
    assert [sheet.cell(parent + k, 5).value for k in (0, 1, 2)] == [16, 16, 16]
    assert [sheet.cell(parent, c).value for c in (3, 4)] == [9, 7]  # the parent's level figures are untouched
    assert all(sheet.cell(parent + 1, c).value is None for c in (3, 4))  # the level figures are not copied
    assert [sheet.cell(parent + k, 6).value for k in (0, 1, 2)] == ["Sets"] * 3  # unit: the parent's, as written
    assert sheet.cell(parent + 1, 2).fill.fgColor.rgb == YELLOW and sheet.cell(parent + 1, 5).fill.fgColor.rgb != YELLOW


def test_exported_file_reads_back_with_components_as_children(tmp_path, indexes):
    """A component row that now has a quantity is still a component, not a new BOQ item."""
    src = layout_boq(tmp_path / "c.xlsx", ["Sl. No.", "Description of Work", "Unit", "Qty"],
                     {"sl": 1, "desc": 2, "unit": 3, "qty": 4}, ROWS)
    parsed = parse_boq(src, "Price Schedule")
    out, _, _ = exported(src, "Price Schedule", [plan(indexes, parsed.lines[0].row.row, "CO-21405"),
                                                 plan(indexes, parsed.lines[0].row.row, "CO-16001")],
                         tmp_path, indexes)
    again = parse_boq(out, "Price Schedule")
    assert [l.row.text for l in again.lines] == ["38 HP RXQ38BRY16", "2.01 TR FXKQ63ARV16"]
    assert [c.item_no for c in again.lines[0].children] == ["CO-21405", "CO-16001"]
    assert again.lines[1].children == []
    assert [l.row.billable_qty for l in again.lines] == [12.5, 7]  # quantities counted once


def test_verification_rejects_a_wrong_component_quantity(tmp_path, indexes):
    src = layout_boq(tmp_path / "d.xlsx", ["Sl. No.", "Description of Work", "Unit", "Qty"],
                     {"sl": 1, "desc": 2, "unit": 3, "qty": 4}, ROWS)
    parsed = parse_boq(src, "Price Schedule")
    out = tmp_path / "d_out.xlsx"
    info = export_boq(src, "Price Schedule", [plan(indexes, parsed.lines[0].row.row, "CO-21405")], out, parsed.layout)
    wb = openpyxl.load_workbook(out)
    wb["Price Schedule"].cell(6, 4).value = 99  # someone (or a bug) changes the component's quantity
    wb.save(out)
    result = verify_export(src, out, "Price Schedule", info, indexes.by_no)
    assert not result["ok"] and any("quantity" in e for e in result["errors"])


def test_sales_bom_components_carry_the_parents_billable_qty(tmp_path, indexes, sample_boq):
    parsed = parse_boq(sample_boq)
    line = next(l for l in parsed.lines if l.row.billable_qty > 1 and not l.children)
    out = tmp_path / "bom_out.xlsm"
    info = export_boq(sample_boq, "Sales BOM", [plan(indexes, line.row.row, "CO-21405"),
                                                plan(indexes, line.row.row, "CO-16001")], out)
    assert verify_export(sample_boq, out, "Sales BOM", info, indexes.by_no)["ok"]
    again = parse_boq(out, "Sales BOM")
    mine = next(l for l in again.lines if l.row.unique_no == line.row.unique_no)
    assert len(mine.children) == 2
    assert [c.billable_qty for c in mine.children] == [line.row.billable_qty] * 2 and mine.row.billable_qty == line.row.billable_qty
    assert [c.uom for c in mine.children] == [line.row.uom] * 2


def test_verification_rejects_a_wrong_component_unit(tmp_path, indexes):
    src = layout_boq(tmp_path / "u.xlsx", ["Sl. No.", "Description of Work", "Unit", "Qty"],
                     {"sl": 1, "desc": 2, "unit": 3, "qty": 4}, ROWS)
    parsed = parse_boq(src, "Price Schedule")
    out = tmp_path / "u_out.xlsx"
    info = export_boq(src, "Price Schedule", [plan(indexes, parsed.lines[0].row.row, "CO-21405")], out, parsed.layout)
    wb = openpyxl.load_workbook(out)
    wb["Price Schedule"].cell(6, 3).value = "Mtr"
    wb.save(out)
    result = verify_export(src, out, "Price Schedule", info, indexes.by_no)
    assert not result["ok"] and any("unit" in e for e in result["errors"])


def test_a_real_item_with_its_own_serial_is_not_mistaken_for_a_component(tmp_path):
    """Two consecutive items with the same quantity and unit, each already carrying an Item Master
    number of its own, stay two items: only a row with no serial number of its own repeats a parent."""
    rows = [{"sl": "1", "desc": "PVC drain tee 75 mm", "unit": "Nos", "qty": 5, "item": "CO-21975"},
            {"sl": "2", "desc": "PVC drain tee 110 mm", "unit": "Nos", "qty": 5, "item": "CO-10260"}]
    src = layout_boq(tmp_path / "s.xlsx", ["Sl. No.", "Description of Work", "Unit", "Qty", "Component Item No."],
                     {"sl": 1, "desc": 2, "unit": 3, "qty": 4, "item": 5}, rows)
    parsed = parse_boq(src, "Price Schedule")
    assert [l.row.text for l in parsed.lines] == ["PVC drain tee 75 mm", "PVC drain tee 110 mm"]
    # Each keeps exactly the number on its own row; the second is not swallowed as the first's component.
    assert [[c.item_no for c in l.children] for l in parsed.lines] == [["CO-21975"], ["CO-10260"]]
