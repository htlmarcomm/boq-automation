"""Business mapping rules (services/ai_matching/rules.py) inside the existing pipeline: dismantling,
installation-only, loading / unloading, copper refrigerant piping, supply + installation, SITC,
exact diameters, the Daikin / Multikit exclusion of parents and components, historical evidence,
duplicates, Cost Sheet Type validation, engineer corrections, configuration and run metrics.

The Item Master below mirrors how the company master words these records (checked against the
real one): dismantling and lifting are filed under supply or "Miscellaneous Items", SITC records
exist for some items only, and ERW pipes come in many diameters."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import routes
from app.core.config import get_settings
from app.core.cost_sheets import REGISTRY
from app.services import metrics
from app.services.ai_matching import rules
from app.services.ai_matching.engine import MatchConfig, MatchingEngine
from app.services.ai_matching.requirements import precedent_key
from app.services.ai_matching.retrieval import MasterIndexes
from app.services.boq_parser.parser import BoqRow, SalesLine
from app.services.item_master import exclusions
from app.services.item_master.processor import build_component
from app.services.knowledge.index import KnowledgeSnapshot, KnownComponent, KnownParent, parent_attrs

ALL = list(REGISTRY)

MASTER = [
    # dismantling: work filed under supply, as the company master does
    ("CO-D01", "DISMANTLING WORK", "Lowside Supply"),
    ("CO-D02", "DISMANTLING OF IDU", "Highside Supply"),
    ("CO-D03", "DISMANTLING OF ODU", "Highside Supply"),
    ("CO-D04", "INSTALLATION OF DISMANTLING AND REINSTALLATION", "Lowside Installation"),
    ("CO-H01", "HI WALL UNIT 1.5 TR", "Highside Supply"),
    ("CO-H02", "INSTALLATION OF HI WALL UNIT", "Highside Installation"),
    # handling
    ("CO-L01", "LIFTING AND SHIFTING", "Miscellaneous Items"),
    ("CO-L02", "UNLOADING POINT ASSEMBLY", "Lowside Supply"),
    # piping
    ("CO-R01", "INSTALLATION OF REFRIGERANT PIPING 12.7 MM", "Lowside Installation"),
    ("CO-R02", "INSTALLATION OF REFRIGERANT PIPING 15.88 MM", "Lowside Installation"),
    ("CO-R03", "INSTALLATION OF DRAIN PIPING 32 MM", "Lowside Installation"),
    ("CO-R04", "COPPER PIPE 12.7 MM", "Lowside Supply"),
    ("CO-R05", "COPPER PIPE INSULATION 12.7 MM - 19 THICK", "Lowside Supply"),
    ("CO-R06", "DISMANTLING & REINSTALLATION PIPE", "Lowside Supply"),
    # dampers: separate supply + installation for collar dampers, a SITC record for fire dampers
    ("CO-C01", "COLLAR DAMPER", "Lowside Supply"),
    ("CO-C02", "INSTALLATION OF COLLAR DAMPER", "Lowside Installation"),
    ("CO-C03", "COLLAR - DAMPER", "Lowside Supply"),
    ("CO-C04", "SITC COLLAR DAMPER", "Lowside Supply"),
    ("CO-F01", "FIRE DAMPER", "Lowside Supply"),
    ("CO-F02", "SITC FIRE DAMPER", "Lowside Supply"),
    # MS ERW piping
    ("CO-M45", "MS ERW PIPE 450 MM", "Lowside Supply"),
    ("CO-M50", "MS ERW PIPE 500 MM", "Lowside Supply"),
    ("CO-M60", "MS ERW PIPE 600 MM", "Lowside Supply"),
    ("CO-M51", "MS TEE 500 MM", "Lowside Supply"),
    ("CO-M52", "MS ELBOW 500 MM", "Lowside Supply"),
    ("CO-M53", "HUME PIPE 500 MM", "Lowside Supply"),
    ("CO-M54", "MS ERW PIPE 50 x 25 MM", "Lowside Supply"),
    # excluded: Daikin, and Multikit in any spelling; and an eligible alternative
    ("CO-K01", "MULTI KIT", "Highside Supply"),
    ("CO-K02", "DAIKIN RXQ18BRY16 ODU", "Highside Supply"),
    ("CO-K03", "VRF OUTDOOR UNIT 18 HP", "Highside Supply"),
    ("CO-K04", "BRANCH MULTI-KIT FOR VRF", "Highside Supply"),
    # equipment and its installation
    ("CO-A01", "INSTALLATION OF AHU", "Highside Installation"),
    ("CO-A02", "AIR HANDLING UNIT 5100 CFM", "Highside Supply"),
]


def comps(extra=()):
    out = [build_component({"Item No": n, "Item Brief": b, "Cost Sheet Type": t, "QuantityUom": "Nos", "Cost": 100})
           for n, b, t in MASTER]
    return out + [build_component(r) for r in extra]


def line(text, cst="", uom="Nos", context=()):
    ancestors = [BoqRow(5 + i, f"1.{i}", "", "", "", c, "N", "", 0, "", 0, "", "") for i, c in enumerate(context)]
    return SalesLine(BoqRow(10, "1.1.1", "", "", "", text, "Y", cst, 2, uom, 0, "", ""), ancestors)


@pytest.fixture
def excluded_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "excluded_brands", "Daikin")
    monkeypatch.setattr(get_settings(), "excluded_terms", "Multikit")


@pytest.fixture(scope="module")
def idx():
    return MasterIndexes(comps())


def engine(idx, **kw):
    return MatchingEngine(idx, MatchConfig(ALL, **kw))


def picks(r):
    return [s.component.item_no for s in r.selections]


def candidate(r, item_no):
    return next((c for c in r.candidates if c["item_no"] == item_no), None)


# ---- 1. dismantling ----
def test_dismantling_maps_to_dismantling_work_never_to_new_equipment(idx):
    r = engine(idx).match_line(line("Dismantling of Existing VRV Hi-Wall Unit"))
    assert picks(r) == ["CO-D02"]  # dismantling of the indoor unit a hi-wall is
    assert "dismantling" in r.rules and r.requirement.activities == ["installation"]
    assert r.selections[0].component.cost_sheet_type == "Highside Installation"  # labour, not supply
    assert "CO-H01" not in picks(r)  # never the new hi-wall unit
    assert "Not dismantling" in candidate(r, "CO-H02")["conflicts"][0]
    assert "IDU requirement" in " ".join(candidate(r, "CO-D03")["conflicts"])  # not the outdoor unit


def test_dismantling_on_a_lowside_installation_row_gets_the_generic_work_record(idx):
    r = engine(idx).match_line(line("Dismantling of Existing VRV Hi-Wall Unit", "Lowside Installation"))
    assert picks(r) == ["CO-D01"]
    # reinstallation is a wider scope than the line asks for
    assert any("Covers more" in c for c in candidate(r, "CO-D04")["conflicts"])


def test_dismantling_and_reinstallation_may_use_the_combined_work_record(idx):
    r = engine(idx).match_line(line("Dismantling and reinstallation of existing ducting", "Lowside Installation"))
    assert picks(r) == ["CO-D04"]


def test_dismantling_together_with_new_supply_is_not_forced_into_labour_only(idx):
    r = engine(idx).match_line(line("Dismantling of old unit and supply of new hi wall unit 1.5 TR"))
    assert "dismantling" not in r.rules


# ---- 2. installation of XYZ ----
def test_installation_of_xyz_maps_the_installation_component_only(idx):
    r = engine(idx).match_line(line("Installation of AHU"))
    assert picks(r) == ["CO-A01"]
    assert r.requirement.activities == ["installation"]


# ---- 3. loading / unloading ----
@pytest.mark.parametrize("text", ["Loading / Unloading", "Loading and unloading of equipment",
                                  "Shifting of HVAC equipment", "Hoisting of machinery to terrace"])
def test_loading_unloading_maps_to_lifting_and_shifting(idx, text):
    r = engine(idx).match_line(line(text))
    assert picks(r) == ["CO-L01"], text
    s = r.selections[0]
    # filed as "Miscellaneous Items" in the master: used as Lowside Installation, but confirmed by a human
    assert s.component.cost_sheet_type == "Lowside Installation"
    assert s.component.original_cost_sheet_type == "Miscellaneous Items"
    assert s.classification.source == "context"
    assert candidate(r, "CO-L02") is None or candidate(r, "CO-L02")["decision"] == "rejected"


def test_handling_words_inside_a_supply_line_do_not_turn_it_into_lifting(idx):
    r = engine(idx).match_line(line("Supply, loading, unloading of MS ERW pipe 500 mm", "Lowside Supply", "Rmt"))
    assert "lifting_shifting" not in r.rules
    assert picks(r) == ["CO-M50"]


# ---- 4. copper pipe ----
def test_copper_pipe_in_refrigerant_context_maps_to_refrigerant_piping_installation(idx):
    r = engine(idx).match_line(line("Copper pipe 12.7 mm", uom="Rmt", context=["VRV system refrigerant piping"]))
    assert picks(r) == ["CO-R01"]
    assert not [f for f in r.selections[0].flags if "read as HVAC refrigerant" in f]  # context was stated


def test_bare_copper_pipe_assumes_refrigerant_and_says_so(idx):
    r = engine(idx).match_line(line("Copper Pipe 12.7 mm", uom="Rmt"))
    assert picks(r) == ["CO-R01"]
    assert any("read as HVAC refrigerant" in f for f in r.selections[0].flags)


def test_copper_pipe_for_condensate_drain_is_not_refrigerant_piping(idx):
    r = engine(idx).match_line(line("Installation of copper pipe for condensate drain 12.7 mm", uom="Rmt"))
    assert "refrigerant_copper_pipe" not in r.rules
    assert "CO-R01" not in picks(r)


def test_copper_pipe_without_a_diameter_is_never_given_one(idx):
    r = engine(idx).match_line(line("Copper Pipe", uom="Rmt"))
    assert picks(r) == []
    assert r.unmatched and candidate(r, "CO-R01")["decision"] == "candidate"  # left for the engineer
    assert any("states no size" in w for w in candidate(r, "CO-R01")["warnings"])


def test_copper_pipe_is_not_its_insulation_nor_dismantling_work(idx):
    r = engine(idx).match_line(line("Copper pipe 12.7 mm", "Lowside Supply", "Rmt"))
    assert picks(r) == ["CO-R04"]
    assert "Insulation item" in " ".join(candidate(r, "CO-R05")["conflicts"])


# ---- 5. supply + installation ----
def test_supply_and_installation_maps_both_when_separately_represented(idx):
    r = engine(idx).match_line(line("Supply and Installation of Collar Damper"))
    assert sorted(picks(r)) == ["CO-C01", "CO-C02"]
    assert "CO-C04" not in picks(r)  # the SITC record would duplicate the pair


# ---- 6-8. SITC ----
def test_sitc_with_individual_components_maps_them(idx):
    r = engine(idx).match_line(line("SITC of collar damper"))
    assert sorted(picks(r)) == ["CO-C01", "CO-C02"]


def test_sitc_with_a_combined_record_uses_it_instead_of_half_the_scope(idx):
    r = engine(idx).match_line(line("SITC of fire damper"))
    assert picks(r) == ["CO-F02"]
    assert not r.unmatched  # the combined record covers the installation part too
    assert any("combined record" in n for n in r.notes)


@pytest.mark.parametrize("text", ["SITC of the above", "SITC of equipment", "Supply and installation of the same"])
def test_sitc_of_an_unidentified_system_goes_to_manual_review(idx, text):
    r = engine(idx).match_line(line(text))
    assert r.status == "scope_review" and picks(r) == []
    assert "does not say which equipment or system" in r.scope_note


def test_sitc_of_the_above_reads_the_section_heading(idx):
    r = engine(idx).match_line(line("SITC of the above", context=["Fire damper"]))
    assert picks(r) == ["CO-F02"]


# ---- 9-10. diameter ----
@pytest.mark.parametrize("text", ["MS ERW 500 mm Dia", "M.S. ERW pipe 500 mm dia", "Mild steel ERW 500mm diameter"])
def test_exact_diameter_is_inherited_from_the_parent(idx, text):
    r = engine(idx).match_line(line(text, "Lowside Supply", "Rmt"))
    assert picks(r) == ["CO-M50"], text
    reasons = {c["item_no"]: c["conflicts"] for c in r.candidates if c["decision"] == "rejected"}
    assert "fitting" in " ".join(reasons.get("CO-M51", ["fitting"]))  # never the 500 mm tee
    assert "CO-M53" not in picks(r)  # nor a concrete (Hume) pipe


def test_a_different_diameter_is_rejected_and_nothing_is_guessed(idx):
    r = engine(idx).match_line(line("MS ERW 550 mm Dia", "Lowside Supply", "Rmt"))
    assert picks(r) == []
    for no in ("CO-M45", "CO-M50", "CO-M60"):
        c = candidate(r, no)
        assert c is None or c["decision"] == "rejected"
    m54 = candidate(r, "CO-M54")
    assert m54 is None or m54["decision"] == "rejected"  # 50 x 25 is not a 550 mm diameter


def test_size_column_states_the_diameter_a_brief_leaves_out():
    c = build_component({"Item No": "CO-S01", "Item Brief": "MS PIPE", "Size": "40", "Cost Sheet Type": "Lowside Supply"})
    assert c.attrs.sizes == {40}
    i = MasterIndexes(comps([{"Item No": "CO-S01", "Item Brief": "MS PIPE", "Size": "40",
                              "Cost Sheet Type": "Lowside Supply"}]))
    assert picks(engine(i).match_line(line("MS pipe 40 mm dia", "Lowside Supply", "Rmt"))) == ["CO-S01"]


def test_a_figure_after_a_component_word_is_a_size_not_a_model():
    c = build_component({"Item No": "X", "Item Brief": "CU PIPING-12.7 MM", "Cost Sheet Type": "Lowside Supply"})
    assert not c.attrs.models and c.attrs.sizes == {12.7}


# ---- 11-12. functional retrieval and ranking ----
def test_functional_match_with_no_shared_words_is_retrieved(idx):
    r = engine(idx).match_line(line("Loading / Unloading"))
    s = r.selections[0]
    assert "Represents the line's work" in s.reason
    assert s.confidence > 0 and s.assessment is not None


def test_several_candidates_are_ranked_by_technical_evidence(idx):
    r = engine(idx).match_line(line("Copper pipe 15.88 mm", uom="Rmt", context=["Refrigerant piping"]))
    assert picks(r) == ["CO-R02"]
    assert candidate(r, "CO-R01")["decision"] == "rejected"  # 12.7 mm is a different pipe


# ---- 13-15. exclusion ----
@pytest.mark.parametrize("text", ["Supply of Daikin VRV outdoor unit 18 HP", "DAIKIN make refnet joint",
                                  "Multikit for VRV", "Multi Kit BHFP22P100", "MULTI-KIT for 3 IDUs",
                                  "Supply of multikits"])
def test_a_parent_naming_an_excluded_term_gets_no_mapping(idx, excluded_on, text):
    r = engine(idx).match_line(line(text, "Highside Supply"))
    assert r.status == "skipped" and r.selections == [] and r.candidates == []
    assert r.skip_reason.startswith("Excluded:")


def test_components_naming_an_excluded_term_are_never_suggested(excluded_on):
    i = MasterIndexes(comps())
    assert {"CO-K01", "CO-K02", "CO-K04"} <= set(i.excluded)
    assert "CO-K03" in i.eligible
    r = MatchingEngine(i, MatchConfig(ALL)).match_line(line("VRF outdoor unit 18 HP", "Highside Supply"))
    assert picks(r) == ["CO-K03"]
    assert not {c["item_no"] for c in r.candidates} & {"CO-K01", "CO-K02", "CO-K04"}


def test_excluded_terms_match_any_spelling(excluded_on):
    for text in ("multikit", "Multi Kit", "MULTI-KIT", "multi_kits", "Daikin"):
        assert exclusions.term_in(text), text
    assert not exclusions.term_in("multiple kitchen exhaust fans")


def test_a_manual_mapping_on_an_excluded_parent_is_refused(excluded_on):
    with pytest.raises(HTTPException) as e:
        routes._require_eligible(SimpleNamespace(description="Supply of Multi-Kit", status="unmatched", skip_reason=""))
    assert e.value.status_code == 409
    routes._require_eligible(SimpleNamespace(description="Supply of collar damper", status="unmatched", skip_reason=""))


# ---- 16-17. historical evidence, used in context ----
def _kb(text, item_no, brief, cst, n=5):
    return KnowledgeSnapshot([KnownParent(i, "historical", f"v{i}.xlsm", "Sales BOM", i, text, [],
                                          [KnownComponent(item_no, brief, cst, "Component", cst)], parent_attrs(text, []))
                              for i in range(1, n + 1)])


def test_verified_history_is_used_as_evidence(idx):
    kb = _kb("Lifting shifting of all the outdoor units", "CO-L01", "LIFTING AND SHIFTING", "Lowside Installation")
    r = engine(idx, knowledge=kb).match_line(line("Lifting shifting of all the outdoor units manually"))
    assert picks(r) == ["CO-L01"]
    assert r.selections[0].evidence and r.selections[0].scored.history is not None


def test_a_wrong_historical_mapping_is_not_repeated(idx):
    kb = _kb("MS ERW 500 mm dia", "CO-M45", "MS ERW PIPE 450 MM", "Lowside Supply")  # verified, but 450 mm
    r = engine(idx, knowledge=kb).match_line(line("MS ERW 500 mm dia", "Lowside Supply", "Rmt"))
    assert picks(r) == ["CO-M50"]
    assert candidate(r, "CO-M45")["decision"] == "rejected"


# ---- 18-20. scope discipline and duplicates ----
def test_supply_only_does_not_add_installation(idx):
    r = engine(idx).match_line(line("Supply of collar damper"))
    assert picks(r) in (["CO-C01"], ["CO-C03"])
    assert any("this is the supply part only" in x for x in candidate(r, "CO-C04")["conflicts"])


def test_installation_only_does_not_add_supply(idx):
    r = engine(idx).match_line(line("Installation of collar damper"))
    assert picks(r) == ["CO-C02"]


def test_near_identical_records_are_one_choice_not_two(idx):
    r = engine(idx).match_line(line("Supply of collar damper"))
    assert len(picks(r)) == 1
    s = r.selections[0]
    assert not any(f.startswith("Equally relevant alternative") for f in s.flags)
    assert any("Same brief under other Item Nos" in f for f in s.flags)


def test_a_component_already_under_the_line_is_not_added_again(idx):
    ln = line("Supply of collar damper")
    ln.children = [BoqRow(11, "1.1.1.1", "1.1.1", "", "", "COLLAR DAMPER", "N", "Lowside Supply", 2, "Nos", 0,
                          "Component", "CO-C01"),
                   BoqRow(12, "1.1.1.2", "1.1.1", "", "", "COLLAR - DAMPER", "N", "Lowside Supply", 2, "Nos", 0,
                          "Component", "CO-C03")]
    r = engine(idx).match_line(ln)
    assert not {"CO-C01", "CO-C03"} & set(picks(r))


# ---- 21. Cost Sheet Type validation ----
def test_work_filed_under_supply_is_reclassified_and_kept_for_review(idx):
    r = engine(idx, auto_approve=True, auto_approve_threshold=1).match_line(
        line("Dismantling of Existing VRV Hi-Wall Unit", "Lowside Installation"))
    s = r.selections[0]
    assert s.component.cost_sheet_type == "Lowside Installation"
    assert s.component.original_cost_sheet_type == "Lowside Supply"  # the master's value is kept
    assert not s.assessment.auto_approve
    assert any("dismantling work" in x.lower() for x in s.assessment.review_reasons)


# ---- 22. engineer corrections ----
def test_engineer_corrections_steer_the_next_run(idx):
    text = "Dismantling of Existing VRV Hi-Wall Unit"
    wrong = {precedent_key(text, []): {"CO-D02": -1}}
    r = engine(idx, precedents=wrong).match_line(line(text))
    assert "CO-D02" not in picks(r)
    approved = {precedent_key(text, []): {"CO-D02": 1}}
    r = engine(idx, precedents=approved).match_line(line(text))
    assert picks(r) == ["CO-D02"]
    assert "Approved by an engineer" in r.selections[0].reason


# ---- configuration ----
def test_rules_can_be_disabled_and_added_by_configuration(monkeypatch, idx):
    monkeypatch.setattr(get_settings(), "mapping_rules_json", '[{"id": "lifting_shifting", "enabled": false}]')
    assert "lifting_shifting" not in [r.id for r in rules.active_rules()]
    assert "lifting_shifting" not in engine(idx).match_line(line("Loading / Unloading")).rules
    custom = ('[{"id": "cartage", "name": "Cartage", "trigger": "\\\\bCARTAGE\\\\b", "activities": ["installation"],'
              ' "queries": ["LIFTING SHIFTING"], "require": "\\\\bLIFTING\\\\b"}]')
    monkeypatch.setattr(get_settings(), "mapping_rules_json", custom)
    assert [r.id for r in rules.active_rules()][-1] == "cartage"


def test_a_malformed_rule_configuration_keeps_the_defaults(monkeypatch):
    monkeypatch.setattr(get_settings(), "mapping_rules_json", '[{"id": "x", "trigger": "("}]')
    assert [r.id for r in rules.active_rules()] == [r.id for r in rules.DEFAULT_RULES]


def test_applied_rules_are_recorded_with_the_requirements(idx):
    r = engine(idx).match_line(line("Loading / Unloading"))
    assert r.requirement.as_dict()["mapping_rules"] == ["lifting_shifting"]
    assert any(n.startswith("Mapping rule applied") for n in r.notes)


# ---- metrics ----
def _m(status="review", approval="", source="rule", id=1):
    return SimpleNamespace(status=status, approval=approval, source=source, id=id)


def test_metrics_keep_coverage_and_accuracy_apart():
    descs = [
        SimpleNamespace(status="matched", skip_reason="", mappings=[_m("approved", "manual", id=1)],
                        requirements={"mapping_rules": ["dismantling"]}),
        SimpleNamespace(status="partial", skip_reason="", mappings=[_m("incorrect", id=2), _m("approved", "auto", id=3)],
                        requirements={}),
        SimpleNamespace(status="unmatched", skip_reason="", mappings=[], requirements={"mapping_rules": ["dismantling"]}),
        SimpleNamespace(status="unmatched", skip_reason="", mappings=[_m("approved", "manual", "manual", 4)],
                        requirements={}),
        SimpleNamespace(status="skipped", skip_reason="Excluded: the description names Daikin.", mappings=[],
                        requirements={}),
        SimpleNamespace(status="scope_review", skip_reason="", mappings=[], requirements={}),
    ]
    audits = [SimpleNamespace(action="mark_incorrect", mapping_id=2), SimpleNamespace(action="add", mapping_id=4)]
    d = metrics._description_counts(descs)
    assert (d["eligible"], d["mapped"], d["unmatched"], d["excluded"], d["manual_scope_review"]) == (5, 3, 1, 1, 1)
    assert d["coverage"] == 0.6
    c = metrics._component_counts(descs, audits)
    assert (c["suggested_by_engine"], c["auto_approved"], c["approved_by_engineer"], c["marked_incorrect"],
            c["added_manually"]) == (3, 1, 1, 1, 1)
    assert c["accuracy"] == 0.5  # an unconfirmed auto-approval is not counted as correct
    assert metrics._rule_counts(descs)["dismantling"] == {"descriptions": 2, "mapped": 1, "unmatched": 1,
                                                          "manual_scope_review": 0, "components": 1, "corrected": 0}
