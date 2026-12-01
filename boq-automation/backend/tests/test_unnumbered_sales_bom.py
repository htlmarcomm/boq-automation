"""A working copy of the Sales BOM template whose Unique No / ParentUniqueNo columns are still blank
(not yet numbered by Kytes): its lines are read from row order instead of being dropped."""
import openpyxl

from app.services.boq_parser.parser import parse_boq

HEADER = ["Unique No", "ParentUniqueNo", "Cust Ref No.", "Item Brief", "Description", "Working", "Sales Item",
          "Cost Sheet Type", "Billable Qty", "Design Qty", "Non Billable Qty", "QTY", "Qty UOM", "Cost",
          "Selling Rate", "Internal Ref No.", "Markup %", "Markup Value", "Total Cost", "Total Selling Price",
          "ClassName", "Item No.", "Item Type", "Payment Term"]


def row(ref, brief, sales, ctype, qty=None, uom="NOS", cls=None, item=None):
    v = [None] * len(HEADER)
    v[2], v[3], v[6], v[7], v[8], v[12], v[20], v[21] = ref, brief, sales, ctype, qty, uom, cls, item
    return v


def test_unnumbered_sales_bom_is_read_by_row_order(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales BOM"
    ws.append([None] * 11 + ["Do Not Edit"])
    ws.append(HEADER)
    for v in [
        row(None, "PROJECT", "N", "Section", uom="SECTION"),
        row("1", "VARIABLE REFRIGERANT VOLUME SYSTEM", "N", "Section", uom="SECTION"),
        row("1.1", "VRV/VRF OUTDOOR UNITS", "N", "Section", uom="SECTION"),
        row("a )", "26 HP Outdoor Unit", "Y", "Highside Supply", 2),
        row("a )", None, "N", "Highside Supply", 2),  # empty placeholder row of the template
        row("1.2", "HI-WALL INDOOR UNIT", "N", "Section", uom="SECTION"),
        row(None, "Supply installation testing and commissioning of hi-wall units", "N", "Section", uom="SECTION"),
        row("a )", "1.5 TR", "Y", "Highside Supply", 2),
        row(None, "1.5 TR hi wall", "N", "Highside Supply", 2, cls="Component", item="CO-12345"),
        row("2", "DUCTING", "N", "Section", uom="SECTION"),
        row("2.1", "GI sheet ducting", "Y", "Lowside Supply", 100, uom="SQM"),
    ]:
        ws.append(v)
    wb.save(tmp_path / "boq.xlsx")

    parsed = parse_boq(tmp_path / "boq.xlsx", "Sales BOM")
    assert [l.row.text for l in parsed.lines] == ["26 HP Outdoor Unit", "1.5 TR", "GI sheet ducting"]
    outdoor, hiwall, duct = parsed.lines
    assert outdoor.context == ["VRV/VRF OUTDOOR UNITS", "VARIABLE REFRIGERANT VOLUME SYSTEM"]
    assert hiwall.context == ["Supply installation testing and commissioning of hi-wall units",
                              "HI-WALL INDOOR UNIT", "VARIABLE REFRIGERANT VOLUME SYSTEM"]
    assert duct.context == ["DUCTING"]
    assert not outdoor.is_mapped and not duct.is_mapped
    assert [c.item_no for c in hiwall.children] == ["CO-12345"]
    assert len({r.unique_no for r in parsed.rows}) == len(parsed.rows)
    assert any("row order" in w for w in parsed.warnings)
