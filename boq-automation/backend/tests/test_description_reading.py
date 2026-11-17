"""How a BOQ description is read: models, capacities, unit types, supply/installation scope,
and which clauses are further components. Wording taken from verified project BOQs."""
import pytest

from app.services.ai_matching.engine import MatchConfig, MatchingEngine
from app.services.ai_matching.requirements import build_requirement
from app.services.boq_parser.parser import BoqRow, SalesLine
from app.services.item_master.normalize import extract_attrs, model_specs


def make_line(text: str, *sections: str, uom: str = "NOS", cst: str = "Highside Supply") -> SalesLine:
    row = lambda uno, t, y, h, u: BoqRow(1, uno, "", "", t, t, y, h, 1, u, 0, "", "")  # noqa: E731
    return SalesLine(row("1.1.1", text, "Y", cst, uom),
                     [row(f"1.{i}", s, "N", "Section", "") for i, s in enumerate(sections)])


@pytest.mark.parametrize("text,form", [
    ("1.59 TR / 530 CFM - H.W.U", "HIWALL"), ("Supply of HWU 2.0TR", "HIWALL"),
    ("3.18 TR / 1183 CFM - 4way C.U. with grill", "CASSETTE_4WAY"), ("2.5 TR casette unit", "CASSETTE"),
    ("Round flow unit 2 TR", "CASSETTE_4WAY"), ("Ceiling concealed unit 4 TR", "DUCTABLE"),
])
def test_unit_type_abbreviations(text, form):
    assert form in extract_attrs(text).forms


@pytest.mark.parametrize("text,key,value", [
    ("Supply of 1.5 T hiwall unit", "tr", 1.5), ("2.5 T.R. cassette", "tr", 2.5), ("Capacity (TR): 2.56", "tr", 2.56),
    ("AHU 10600 LPS", "cfm", 22461), ("2.56 TR / 794 CFM", "cfm", 794),
])
def test_capacity_spellings(text, key, value):
    assert extract_attrs(text).capacity[key] == pytest.approx(value, rel=0.01)


def test_short_t_is_not_read_without_a_unit():
    assert "tr" not in extract_attrs("GI pipe 2 T joint").capacity


@pytest.mark.parametrize("model,tr,form,side", [
    ("FXFSQ50ARV16", 1.59, "CASSETTE_4WAY", "IDU"), ("FXMQ250NVE6", 7.96, "DUCTABLE", "IDU"),
    ("FXAQ32ARVE6", 1.02, "HIWALL", "IDU"), ("FDMF36CRV16", 3.0, "DUCTABLE", "IDU"),
])
def test_model_number_states_capacity_and_type(model, tr, form, side):
    cap, forms, sides = model_specs(model)
    assert cap["tr"] == pytest.approx(tr, abs=0.01) and form in forms and side in sides


def test_model_capacity_only_where_the_naming_is_certain():
    assert model_specs("FDR130FRV16")[0] == {}  # 130 = 130,000 BTU/h here, not a kW class
    assert model_specs("RXYQ18BRY16")[0] == {"hp": 18.0}


def test_stated_values_win_over_the_model_number():
    a = extract_attrs("DAIKIN RXQ8BRY16 ODU UNIT - 16 HP")
    assert a.capacity["hp"] == 16 and "hp" not in a.inferred


def test_an_accessory_does_not_take_its_units_capacity():
    a = extract_attrs("FILTER FOR DUCTABLE FXMQ50PBV36")
    assert "tr" not in a.capacity


def test_specification_clause_stays_with_the_main_item():
    req = build_requirement(make_line("Supply of cassette unit with capacity 2.56 TR / 794 CFM"))
    assert req.attrs.capacity == {"tr": 2.56, "cfm": 794}
    assert len([i for i in req.scope_items if i.selection_type == "Explicit"]) == 1


def test_model_clause_is_not_a_second_unit():
    req = build_requirement(make_line("Supply of indoor unit with model no. FXFQ71ARV16, 4 way cassette type"))
    explicit = [i for i in req.scope_items if i.selection_type == "Explicit"]
    assert len(explicit) == 1 and "FXFQ71ARV16" in explicit[0].attrs.models


@pytest.mark.parametrize("text,activities", [
    ("Supply only of VRV outdoor unit 12 HP, installation by others", ["supply"]),
    ("Installation of client supplied hi-wall units 1.5 TR", ["installation"]),
    ("Supply by client; installation and testing of ductable unit", ["installation"]),
    ("SITC of hi-wall unit 1.5 TR", ["supply", "installation"]),
])
def test_supply_and_installation_scope(text, activities):
    """Wording decides for a client line (no Cost Sheet Type); a typed Sales BOM row uses its type."""
    assert build_requirement(make_line(text, cst="")).activities == activities
    assert build_requirement(make_line(text, cst="Highside Installation")).activities == ["installation"]


def test_scope_words_do_not_become_component_words():
    item = build_requirement(make_line("Installation of client supplied hi-wall units 1.5 TR")).scope_items[0]
    assert "CLIENT" not in item.head_tokens and "SUPPLIED" not in item.head_tokens


def test_unit_accessories_are_optional_candidates():
    req = build_requirement(make_line("Supply of ductable unit 4 TR complete with drain pan and vibration isolators"))
    assert not req.additional
    assert any("Drain Pan" in i.label and i.selection_type == "Inferred" for i in req.scope_items)


def test_piping_with_insulation_is_two_items():
    req = build_requirement(make_line("Supply of copper pipe 12.7 mm with 19 mm nitrile insulation", uom="RMT"))
    assert any("INSULATION" in a for a in req.additional)


@pytest.mark.parametrize("text", ["18 HP (Top Discharge) for 5th Floor - 1 ckt",
                                  "22 TR, 4717 lps (10000 cfm), 6 rows, 35mmwg - Admin, Auditorium, Open office"])
def test_a_bare_specification_takes_its_subject_from_the_heading(text):
    req = build_requirement(make_line(text, "VRV outdoor units and air handling units"))
    assert {"ODU", "AHU"} & set(req.scope_items[0].head_tokens)


def test_heading_accessories_are_not_added_to_every_capacity_line():
    req = build_requirement(make_line("6 TR", "Supply of outdoor units; thermostat"))
    assert not req.additional


def test_model_base_finds_the_full_model(components):
    from app.services.ai_matching.retrieval import MasterIndexes
    full = next(c for c in components if "FXKQ63ARV16" in c.attrs.models)
    e = MatchingEngine(MasterIndexes(components), MatchConfig(["Highside Supply"]))
    r = e.match_line(make_line("2.01 TR - Model: FXKQ63", "Supply of VRV indoor One way Cassette units"))
    assert full.item_no in [c["item_no"] for c in r.candidates if c["decision"] == "candidate"]


def test_capacity_only_line_finds_equipment_known_only_by_model(components):
    from app.services.ai_matching.retrieval import MasterIndexes
    idx = MasterIndexes(components).index("Highside Supply")
    found = idx.by_spec(extract_attrs("One way cassette indoor unit 2.01 TR"))
    assert any("FXKQ63" in c.item_brief for c in found)
