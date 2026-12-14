"""SRM / IRM columns are the CC supply / installation rates (the Kytes Selling Rate) when a BOQ has no
CC rate heading of its own (boq_parser.layout.rate_columns / srm_irm_key)."""
import pytest

from app.services.boq_parser.layout import rate_columns, srm_irm_key


@pytest.mark.parametrize("header, key", [
    ("SRM", "cc_supply"), ("IRM", "cc_install"), ("S.R.M.", "cc_supply"), ("I R M (Rs)", "cc_install"),
    ("SRM Rate", "cc_supply"), ("SRM Amount", None), ("IRM Amt", None), ("SRM Total", None), ("OC SRM", None),
    ("Remarks", None),
])
def test_srm_irm_headings(header, key):
    assert srm_irm_key(header) == key


def test_srm_irm_are_the_cc_rates_when_there_is_no_cc_rate():
    rows = [["S.No", "Description", "Unit", "Qty", "OC Rate Supply", "OC Rate Installation", "SRM", "IRM",
             "SRM Amount"]]
    assert rate_columns(rows, 0) == {"oc_supply": 4, "oc_install": 5, "cc_supply": 6, "cc_install": 7}


def test_a_cc_rate_heading_wins_over_srm_irm():
    rows = [["S.No", "Description", "Unit", "Qty", "CC Rate Supply", "CC Rate Installation", "SRM", "IRM"]]
    assert rate_columns(rows, 0) == {"cc_supply": 4, "cc_install": 5}
