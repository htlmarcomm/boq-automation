"""The Item Master is the Components and Installation workbooks used together."""
import openpyxl
import pytest

from app.services.item_master import bundle
from app.services.item_master.processor import read_item_master

COMP = ["Sr No", "Item No", "Item Brief", "Cost Sheet Type", "QuantityUom", "Cost"]
INST = ["Sr No", "Item No", "Item Brief", "Cost Sheet Type", "Quantity UOM", "Cost"]  # spelled differently


def _book(path, header, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(header)
    for r in rows:
        ws.append(r)
    wb.save(path)
    return path


@pytest.fixture()
def files(tmp_path):
    c = _book(tmp_path / "c.xlsx", COMP, [[1, "CO-1", "COPPER PIPE 12.7 MM", "Lowside Supply", "RMT", 0],
                                          [2, "CO-2", "DAIKIN FXFQ IDU UNIT", "Highside Supply", "NOS", 0]])
    i = _book(tmp_path / "i.xlsx", INST, [[1, "IN-1", "INSTALLATION OF COPPER PIPE 12.7 MM", "Lowside Supply", "RMT", 0],
                                          [2, "IN-2", "INSTALLATION OF DAIKIN IDU UNIT", "Highside Installation", "NOS", 0],
                                          [3, "IN-3", "INSTALLATION OF CRANE", "Miscellaneous Items", "DAY", 0]])
    return c, i


def test_kind_is_recognised_from_the_item_codes(files):
    c, i = files
    assert bundle.detect_kind(c) == "components"
    assert bundle.detect_kind(i) == "installation"


def test_both_files_are_combined_and_installation_records_are_filed_as_installation(files):
    c, i = files
    bundle.save_source("components", c.read_bytes(), "Components.xlsx")
    bundle.save_source("installation", i.read_bytes(), "Installation.xlsx")
    out = c.parent / "merged.xlsx"
    counts = bundle.merge(out)
    assert counts["records"] == 5 and counts["refiled"] == 1
    by = {x.item_no: x for x in read_item_master(out)}
    assert set(by) == {"CO-1", "CO-2", "IN-1", "IN-2", "IN-3"}
    assert by["IN-1"].cost_sheet_type == "Lowside Installation"  # filed as supply in the source
    assert by["CO-1"].cost_sheet_type == "Lowside Supply"  # components are never refiled
    assert by["IN-3"].cost_sheet_type == "Miscellaneous Items"  # outside the registry: left alone
    assert by["IN-1"].uom == "RMT"  # "Quantity UOM" read as QuantityUom


def test_replacing_one_file_keeps_the_other(files):
    c, i = files
    bundle.save_source("components", c.read_bytes(), "Components.xlsx")
    bundle.save_source("installation", i.read_bytes(), "Installation.xlsx")
    before = bundle.digest()
    newer = _book(c.parent / "c2.xlsx", COMP, [[1, "CO-9", "GI PIPE 20 MM", "Lowside Supply", "RMT", 0]])
    bundle.save_source("components", newer.read_bytes(), "Components v2.xlsx")
    assert bundle.digest() != before
    assert bundle.sources()["installation"]["filename"] == "Installation.xlsx"
    out = c.parent / "merged2.xlsx"
    bundle.merge(out)
    assert {x.item_no for x in read_item_master(out)} == {"CO-9", "IN-1", "IN-2", "IN-3"}
