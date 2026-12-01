"""A component whose Item Master unit differs from its BOQ line's unit is highlighted in review."""
import pytest

from app.services.boq_parser.units import units_differ


@pytest.mark.parametrize("line, comp", [
    ("Nos.", "NOS"), ("No.", "EACH"), ("Sets", "NOS"), ("Sq.M.", "SQMT"), ("RMT", "MTR"),
    ("Rmt.", "RMT"), ("Lots", "LOT"), ("Kg", "KG"), ("Cu.M", "CUM"),
])
def test_spellings_of_one_unit_are_the_same(line, comp):
    assert not units_differ(line, comp)


@pytest.mark.parametrize("line, comp", [
    ("Nos.", "SQMT"), ("RMT", "NOS"), ("Sq.M.", "SQFT"), ("RMT", "RFT"), ("Lot", "NOS"), ("RMT", "KG"),
])
def test_different_units_are_reported(line, comp):
    assert units_differ(line, comp)


@pytest.mark.parametrize("line, comp", [("", "NOS"), ("NOS", ""), (None, None)])
def test_a_missing_unit_is_never_reported(line, comp):
    assert not units_differ(line, comp)
