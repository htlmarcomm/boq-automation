"""A fragment line ("Air Qty: 6000 CFM", "11.0 TR") borrows the item described by the line above it."""
from app.services.ai_matching.requirements import borrowed_context, build_requirement, is_fragment, label_value
from app.services.boq_parser.parser import BoqRow, SalesLine, link_siblings


def line(text, uno):
    row = BoqRow(1, uno, "", "", text, text, "Y", "Highside Supply", 1, "NOS", 0, "", "")
    return SalesLine(row, [])


def test_label_value_fragments():
    assert label_value("Air Qty: 6000 CFM") == "6000 CFM"
    assert label_value("Static pressure = 25 mm") == "25 mm"
    assert label_value("Ductable unit: 4 TR") == ""  # names an item, so it is not a fragment
    assert is_fragment("11.0 TR") and not is_fragment("Supply of 4 TR ductable unit")


def test_fragment_borrows_the_item_above():
    lines = [line("Supply of ductable unit", "1"), line("Air Qty: 6000 CFM", "2"), line("Static pressure: 25 mm", "3")]
    link_siblings(lines)
    assert borrowed_context(lines[1]) == ["Supply of ductable unit"]
    assert borrowed_context(lines[2]) == ["Supply of ductable unit"]  # looks back over the other fragment
    assert borrowed_context(lines[0]) == []
    req = build_requirement(lines[1])
    assert req.context == ["Supply of ductable unit"]
    assert "DUCTABLE" in req.head and req.text == "Air Qty: 6000 CFM"


def test_a_real_item_never_borrows():
    lines = [line("Supply of ductable unit", "1"), line("Supply of MS stand", "2")]
    link_siblings(lines)
    assert borrowed_context(lines[1]) == []
