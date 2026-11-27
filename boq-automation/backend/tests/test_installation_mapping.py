"""Installation (labour) records are mapped wherever the line asks for installation: a record that names
the work and the item serves every capacity and size of it."""
from app.services.ai_matching.retrieval import MasterIndexes
from app.services.item_master.processor import build_component

from test_mapping_rules import ALL, engine, line, picks

MASTER = [
    ("CO-O06", "VRF OUTDOOR UNIT 6 HP", "Highside Supply"),
    ("IN-O01", "INSTALLATION OF VRF OUTDOOR UNIT", "Highside Installation"),
    ("IN-O02", "INSTALLATION OF ANTI CORROSIVE TREATMENT 16 HP ODU", "Highside Installation"),
    ("CO-C06", "COPPER ARMOURED CABLE 4C X 6 SQ MM", "Lowside Supply"),
    ("IN-C01", "INSTALLATION OF COPPER ARMOURED CABLE", "Lowside Installation"),
]


def idx():
    return MasterIndexes([build_component({"Item No": n, "Item Brief": b, "Cost Sheet Type": t, "QuantityUom": "Nos",
                                           "Cost": 100}) for n, b, t in MASTER])


def test_a_capacity_less_installation_record_installs_a_unit_of_any_capacity():
    r = engine(idx(), add_all_matches=True).match_line(
        line("6 HP VRF ODU", context=["Supply, installation, testing and commissioning of VRF outdoor units"]))
    assert "IN-O01" in picks(r), (r.unmatched, r.candidates[:4])
    assert "IN-O02" not in picks(r)  # anti-corrosive treatment is other work


def test_an_installation_record_is_not_doubted_for_not_stating_the_cable_size():
    r = engine(idx(), add_all_matches=True).match_line(
        line("Supply and laying of 4C X 6 sq.mm Cu. armoured cable", uom="Mtr"))
    assert "IN-C01" in picks(r), (r.unmatched, r.candidates[:4])
    s = next(s for s in r.selections if s.component.item_no == "IN-C01")
    assert not any("cable size" in x for x in s.assessment.review_reasons)


def test_a_supply_record_must_still_state_its_capacity():
    r = engine(idx(), add_all_matches=True).match_line(line("12 HP VRF ODU", "Highside Supply"))
    assert "CO-O06" not in picks(r)  # 6 HP is not 12 HP: the capacity check is unchanged


# ---- installation and SITC of accessories under an equipment heading (2026-11-27) ----
CASSETTE_HEADINGS = ["One way Ceiling Cassette Type Indoor Units",
                     "Lifting Shifting, Erection, Positioned, Installation, Testing and Commissioning of Indoor Units "
                     "suitable for VRF / VRV System.", "VRV / VRF SYSTEM (LOW SIDE)"]
ACCESSORIES = [
    ("CO-K01", "DAIKIN FXKQ40ARV16 IDU UNIT", "Highside Supply"),
    ("IN-K01", "INSTALLATION OF ONE WAY CASSETTE UNIT", "Highside Installation"),
    ("IN-B01", "INSTALLATION OF BACNET", "Lowside Installation"),
    ("IN-B02", "INSTALLATION OF ROUTER", "Lowside Installation"),
    ("IN-T01", "INSTALLATION OF I TOUCH MANAGER", "Highside Installation"),
    ("CO-R01", "REFNET JOINTS", "Highside Supply"),
    ("IN-R01", "INSTALLATION OF REFNET JOINTS", "Highside Installation"),
    ("CO-A01", "AIR CURTAIN", "Lowside Supply"),
    ("CO-A02", "AIR CURTAIN - 1200 MM", "Lowside Supply"),
    ("IN-A01", "INTALLATION OF AIR CURTAIN", "Lowside Installation"),  # misspelt as in the real Item Master
    ("CO-L01", "FRESH AIR LOUVERS", "Lowside Supply"),
    ("IN-L01", "INSTALLATION OF FRESH AIR LOUVERS", "Lowside Installation"),
]


def accessories():
    return MasterIndexes([build_component({"Item No": n, "Item Brief": b, "Cost Sheet Type": t, "QuantityUom": "Nos",
                                           "Cost": 100}) for n, b, t in ACCESSORIES])


def test_a_cassette_heading_does_not_make_a_bacnet_router_a_cassette():
    from app.services.ai_matching.requirements import build_requirement
    l = line("Installation, testing and commissioning of BACnet router", context=CASSETTE_HEADINGS)
    req = build_requirement(l)
    assert not req.attrs.forms and not req.attrs.sides
    r = engine(accessories(), add_all_matches=True).match_line(l)
    # Both name the line's item; with no approval history either is a fair pick (verified use decides).
    assert picks(r) and picks(r)[0] in ("IN-B01", "IN-B02"), (r.unmatched, r.candidates[:4])


def test_installation_of_a_named_controller_is_mapped_under_an_equipment_heading():
    r = engine(accessories(), add_all_matches=True).match_line(
        line("Installation, testing and commissioning of I Touch Controller / I Touch Manager", context=CASSETTE_HEADINGS))
    assert "IN-T01" in picks(r), (r.unmatched, r.candidates[:4])


def test_the_heading_still_describes_a_line_that_names_the_unit_itself():
    from app.services.ai_matching.requirements import build_requirement
    req = build_requirement(line("Installation of indoor unit", context=CASSETTE_HEADINGS))
    assert req.attrs.forms == {"CASSETTE_1WAY"}


def test_sitc_of_refnuts_maps_supply_and_installation_of_refnet_joints():
    r = engine(accessories(), add_all_matches=True).match_line(line(
        "Supply, installation, testing and commissioning of Refnuts / Y Joints including brazing",
        context=CASSETTE_HEADINGS))
    assert {"CO-R01", "IN-R01"} <= set(picks(r)), (r.unmatched, r.candidates[:6])


def test_one_word_and_misspelt_names_still_match():
    r = engine(accessories(), add_all_matches=True).match_line(line(
        "Aircurtain with 1200mm length", context=["Supply, installation, testing and commissioning of Air Curtains"]))
    assert "CO-A02" in picks(r) and "IN-A01" in picks(r), (r.unmatched, r.candidates[:6])
    assert "CO-A01" not in picks(r)  # the size the line states picks the 1200 mm air curtain


def test_an_installation_record_need_not_state_the_material():
    r = engine(accessories(), add_all_matches=True).match_line(line(
        "Supply, installation, testing & commissioning of Fresh Air Louvers in extruded aluminium", uom="Sqm"))
    assert "IN-L01" in picks(r), (r.unmatched, r.candidates[:6])
    s = next(s for s in r.selections if s.component.item_no == "IN-L01")
    assert not any("material" in x for x in s.assessment.review_reasons)


def test_a_note_between_headings_is_not_the_item():
    from app.services.ai_matching.requirements import build_requirement, is_note
    from app.services.item_master.normalize import canon
    assert is_note(canon("Fan locations shall be to suit the fitout requirements & Model selection to be done accordingly."))
    assert not is_note(canon("Supply, installation of ducts which shall be fully sealed"))
    req = build_requirement(line("450 CFM Fan", context=[
        "Fan locations shall be to suit the fitout requirements & Model selection to be done accordingly.",
        "Destratification Fans"]))
    assert "LOCATION" not in req.scope_items[0].head_tokens
