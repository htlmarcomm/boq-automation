"""How lines of a client's Sales BOM are read when the AI is unavailable (rule matching): size-only lines,
VAV airflow ranges, note lines, description headings, typos and acronym plurals (Vodafone BOQ, 2026-11-28)."""
from app.services.ai_matching.requirements import build_requirement, is_note
from app.services.ai_matching.retrieval import MasterIndexes
from app.services.item_master.normalize import canon, extract_attrs
from app.services.item_master.processor import build_component

from test_mapping_rules import engine, line, picks

MASTER = [
    ("CO-G18", "L BAR CONTINUOUS GRILL 1800 X 450 MM", "Lowside Supply"),
    ("CO-G15", "L BAR CONTINUOUS GRILL 1500 X 450 MM", "Lowside Supply"),
    ("CO-V70", "VAV BOXE RECTANGULAR ( 70-360 )", "Lowside Supply"),
    ("CO-V29", "VAV BOXE RECTANGULAR ( 290-1450 )", "Lowside Supply"),
    ("CO-T15", "GI PERFORATED CABLE TRAY 150 MM X 50", "Lowside Supply"),
    ("CO-T30", "GI PERFORATED CABLE TRAY 300 X 50 MM", "Lowside Supply"),
]


def idx():
    return MasterIndexes([build_component({"Item No": n, "Item Brief": b, "Cost Sheet Type": t, "QuantityUom": "Nos",
                                           "Cost": 100}) for n, b, t in MASTER])


def test_a_line_of_only_dimensions_is_a_size_of_the_heading_item():
    r = engine(idx()).match_line(line("150 x 50 x 1.6 mm thickness", "Lowside Supply", context=[
        "Providing and Fixing of Covered GI Perforated cable / pipe tray for running refrigerant piping", "CABLE TRAY"]))
    assert picks(r) == ["CO-T15"], (r.unmatched, r.candidates[:4])


def test_a_construction_description_is_not_the_item_heading():
    assert is_note(canon("In extruded aluminium construction, powder coated. One way/ 2 way fixed deflection - 15deg."))
    r = engine(idx()).match_line(line("1800 x 450 mm wide", "Lowside Supply", context=[
        "In extruded aluminium construction, powder coated. One way/ 2 way fixed deflection - 15deg.",
        "SUPPLY / RETURN AIR L-BAR CONTINOUS GRILL SUPPLY"]))
    assert picks(r) == ["CO-G18"], (r.unmatched, r.candidates[:4])


def test_a_vav_box_is_matched_by_its_airflow_range_not_its_height():
    a = extract_attrs("70-360 (Minimum VAV height 150mm)")
    assert a.models == {"70-360"} and not a.sizes
    r = engine(idx()).match_line(line("70-360 (Minimum VAV height 150mm)", "Lowside Supply", context=[
        "PRESSURE INDEPENDENT RECTANGULAR SUITE TO DUCT TYPE VAV BOXES SITC of factory-calibrated, pressure "
        "independent variable air volume (VAV) boxes"]))
    assert picks(r) == ["CO-V70"], (r.unmatched, r.candidates[:4])


def test_a_note_priced_as_a_line_takes_its_item_from_the_heading():
    req = build_requirement(line(
        "The torque rating of the actuator shall exceed at least by 15% over torque required to open / close the damper.",
        "Lowside Supply", context=["MOTORISED ACTUATOR WITH CONTROL PANEL FOR ABOVE ITEM The Actuator shall be direct "
                                   "coupled spring return type", "FIRE / SMOKE DAMPERS"]))
    assert "ACTUATOR" in req.head and "TORQUE" not in req.head


def test_a_line_naming_its_gauge_keeps_its_own_item():
    req = build_requirement(line("0.63 mm (24 SWG) GSS ducting (601mm-750mm)", "Lowside Supply", context=[
        "SHEET METAL DUCTING - SQUARE SMACNA FACTORY FABRICATED Supply, fabrication of GSS metal ducts as per IS-277"]))
    assert req.head.startswith("0.63 MM") and "SMACNA" not in req.head


def test_charges_wording_and_typos_are_not_the_item():
    assert "CHARGE" not in build_requirement(line("Charges for Duct Leak Pressure Testing for 50% of duct")).head
    assert canon("Suppy and installation of DDCs") == "SUPPLY AND INSTALLATION OF DDC"
    assert "CABLE TRAY" in canon("GI perforated type cable rack system")
