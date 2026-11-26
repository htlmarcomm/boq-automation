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
