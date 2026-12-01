"""Cust Ref No. reaches Kytes as a clean number, not text like 1.20000000000000."""
from app.services.boq_parser.parser import _s
from app.services.excel_export.kytes import _ref_value


def test_float_noise_in_a_serial_is_read_as_typed():
    assert _s(1.2000000000000002) == "1.2"
    assert _s(1.3) == "1.3"
    assert _s(2.0) == "2"


def test_plain_number_refs_are_written_as_numbers():
    assert _ref_value("1") == 1
    assert _ref_value(_s(1.2000000000000002)) == 1.2
    assert isinstance(_ref_value("1.5"), float)


def test_refs_a_number_would_change_stay_text():
    for ref in ("1.10", "1.2.3", "A", "A.1", "01", ""):
        assert _ref_value(ref) == ref
