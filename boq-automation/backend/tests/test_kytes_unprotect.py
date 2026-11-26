"""The Kytes template ships with password-protected sheets; the exported file must be editable."""
import zipfile

import openpyxl

from app.services.excel_processor.ooxml import XlsxPackage


def _protected_workbook(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales BOM"
    ws["A1"] = "keep me"
    ws.protection.sheet = True
    ws.protection.password = "secret"
    wb.create_sheet("Other")
    wb.security.lockStructure = True
    wb.save(path)


def test_protection_is_removed_and_data_is_kept(tmp_path):
    src = tmp_path / "t.xlsx"
    _protected_workbook(src)
    with zipfile.ZipFile(src) as z:
        assert b"<sheetProtection" in z.read("xl/worksheets/sheet1.xml")
        assert b"<workbookProtection" in z.read("xl/workbook.xml")
    pkg = XlsxPackage(src)
    changed = pkg.drop_protection()
    assert "xl/worksheets/sheet1.xml" in changed and "xl/workbook.xml" in changed
    out = tmp_path / "out.xlsx"
    pkg.save(out)
    with zipfile.ZipFile(out) as z:
        assert all(b"<sheetProtection" not in z.read(n) for n in z.namelist() if n.startswith("xl/worksheets/"))
        assert b"<workbookProtection" not in z.read("xl/workbook.xml")
    wb = openpyxl.load_workbook(out)
    assert wb["Sales BOM"]["A1"].value == "keep me"
    assert not wb["Sales BOM"].protection.sheet and (wb.security is None or not wb.security.lockStructure)


def test_an_unprotected_workbook_is_left_alone(tmp_path):
    src = tmp_path / "plain.xlsx"
    openpyxl.Workbook().save(src)
    # openpyxl writes an empty workbookProtection element; removing it changes nothing
    assert not [n for n in XlsxPackage(src).drop_protection() if n.startswith("xl/worksheets/")]
