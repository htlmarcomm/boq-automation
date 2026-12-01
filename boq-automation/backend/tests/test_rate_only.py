"""A quantity of "RO" (rate only) or 0 is mapped when the line carries a price, skipped otherwise."""
from types import SimpleNamespace

import pytest

from app.services.boq_parser import eligibility as E


@pytest.mark.parametrize("qty_raw,state", [("RO", "invalid"), ("R.O.", "invalid"), ("Rate Only", "invalid"),
                                           ("0", "zero")])
def test_priced_rate_only_or_zero_is_mapped(qty_raw, state):
    assert E.check("Rmt", state, qty_raw, priced=True).eligible


@pytest.mark.parametrize("qty_raw,state", [("RO", "invalid"), ("0", "zero")])
def test_unpriced_rate_only_or_zero_is_skipped(qty_raw, state):
    assert not E.check("Rmt", state, qty_raw).eligible


def test_other_text_quantity_still_skipped_when_priced():
    assert not E.check("Nos", "invalid", "LS", priced=True).eligible


def test_priced_rate_only_still_needs_a_unit():
    assert not E.check("", "invalid", "RO", priced=True).eligible


def _row(qty_raw, state, **kw):
    base = dict(uom="Nos", qty_state=state, qty_raw=qty_raw, unit_qty_note="", unit_qty_fix="", priced=False, cost=0.0)
    base.update(kw)
    return SimpleNamespace(**base)


def test_check_row_reads_rate_amount_or_cost():
    assert E.check_row(_row("RO", "invalid", priced=True)).eligible
    assert E.check_row(_row("0", "zero", cost=1500.0)).eligible
    assert not E.check_row(_row("RO", "invalid")).eligible
    assert E.check_row(_row("0", "zero")).zero == "quantity"
