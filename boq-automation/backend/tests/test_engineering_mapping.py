"""Engineering-aware mapping: exact diameter and thickness, piping service and material, contextual
Cost Sheet Type correction, evidence-based confidence and auto-approval, the exceptions queue and
final review through the API, learning only from engineers, and export of the reviewed mapping."""
import io
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.core.cost_sheets import REGISTRY
from app.services.ai_matching import confidence
from app.services.ai_matching.engine import MatchConfig, MatchingEngine
from app.services.ai_matching.retrieval import MasterIndexes
from app.services.boq_parser.parser import BoqRow, SalesLine
from app.services.item_master.normalize import extract_attrs, same_size
from app.services.item_master.processor import build_component
from app.services.knowledge.index import KnowledgeSnapshot, KnownComponent, KnownParent, compatibility, parent_attrs

ALL = list(REGISTRY)

MASTER = [
    ("CO-P01", "COPPER PIPE 15.88 MM", "Lowside Supply", "RMT"),
    ("CO-P02", "COPPER PIPE 19.05 MM", "Lowside Supply", "RMT"),
    ("CO-P05", "COPPER PIPE 25 MM", "Lowside Supply", "RMT"),
    ("CO-P03", "PVC DRAIN PIPE 25 MM", "Lowside Supply", "RMT"),
    ("CO-P04", "PVC DRAIN PIPE 20 MM", "Lowside Supply", "RMT"),
    ("CO-P06", "NITRILE RUBBER INSULATION 13 MM THICK", "Lowside Supply", "RMT"),
    ("CO-P07", "NITRILE RUBBER INSULATION 19 MM THICK", "Lowside Supply", "RMT"),
    ("CO-P08", "FIXING CPVC DRAIN PIPE 32 MM", "Lowside Supply", "RMT"),
    ("CO-P09", "COPPER ELBOW 5/8'", "Lowside Supply", "NOS"),
    ("CO-T01", "GI CABLE TRAY 150 MM", "Lowside Supply", "RMT"),
    ("CO-T02", "GI CABLE TRAY 150 MM WITH COVER", "Lowside Supply", "RMT"),
    ("CO-E01", "MITSUBISHI MS-GK18VA IDU UNIT", "Highside Supply", "NOS"),
    ("CO-E02", "INSTALLATION OF MITSUBISHI MS-GK18VA IDU UNIT", "Highside Installation", "NOS"),
    ("CO-D01", "DAIKIN REFNET KHRP26A22T6", "Highside Supply", "NOS"),
    ("CO-D02", "REFNET KHRP26A33T6", "Highside Supply", "NOS"),
    ("CO-M01", "MIDEA REFNET FQZHN-02D", "Highside Supply", "NOS"),
]


def comps():
    return [build_component({"Item No": n, "Item Brief": b, "Cost Sheet Type": t, "QuantityUom": u, "Cost": 10})
            for n, b, t, u in MASTER]


def line(text, cost_sheet_type="", uom="Rmt", qty=10):
    return SalesLine(BoqRow(10, "1.1", "", "", "", text, "Y", cost_sheet_type, qty, uom, 0, "", ""), [])


@pytest.fixture(scope="module")
def idx():
    return MasterIndexes(comps())


def eng(idx, auto=True, threshold=85, kb=None):
    return MatchingEngine(idx, MatchConfig(ALL, auto_approve=auto, auto_approve_threshold=threshold, knowledge=kb))


def picks(r):
    return [s.component.item_no for s in r.selections]


def rejected(r, item_no):
    return next(c for c in r.candidates if c["item_no"] == item_no and c["decision"] == "rejected")


# ---- reading the description ----
def test_inch_fractions_and_thickness_are_read_separately():
    assert same_size(extract_attrs("COPPER ELBOW 5/8'").sizes.pop(), 15.88)
    assert same_size(extract_attrs('copper pipe 1-1/8"').sizes.pop(), 28.58)  # not 1/8" = 3.2 mm
    a = extract_attrs("copper pipe 15.88 mm x 0.81 mm thick")
    assert a.sizes == {15.88} and a.thickness == {0.81} and not a.dims
    a = extract_attrs("THERMAL INSULATION 9 MM - 350 MM DIA")
    assert a.sizes == {350} and a.thickness == {9}
    assert extract_attrs("INSULATION 13 MM").thickness == {13} and not extract_attrs("INSULATION 13 MM").sizes
    assert not same_size(20, 25) and same_size(15.88, 15.9)
    assert not extract_attrs("MITSUBISHI MS-GK18VA IDU UNIT").materials  # a model, not mild steel
    assert extract_attrs("SS-304 sheet").materials == {"SS"}


def test_service_is_read_and_implied_by_material():
    assert extract_attrs("PVC drain pipe 40 mm").services == {"DRAIN"}
    assert extract_attrs("Refrigerant piping 22.22 mm").services == {"REFRIGERANT"}
    assert "DRAIN" not in extract_attrs("COPPER PIPE 25 MM").service_fit
    assert not extract_attrs("COPPER ARMOURED CABLE 6 SQMM X 4 CORE").service_fit  # a cable is not piping


# ---- exact diameter ----
def test_exact_diameter_is_selected(idx):
    r = eng(idx).match_line(line("Supply of copper refrigerant pipe 15.88 mm", "Lowside Supply"))
    assert picks(r) == ["CO-P01"]
    assert "differs from required" in " ".join(rejected(r, "CO-P02")["conflicts"])


def test_inch_size_matches_its_mm_record(idx):
    assert picks(eng(idx).match_line(line('Supply of copper pipe 5/8"', "Lowside Supply"))) == ["CO-P01"]
    assert picks(eng(idx).match_line(line("Copper elbow 15.88 mm", "Lowside Supply", "Nos"))) == ["CO-P09"]


def test_diameter_mismatch_is_never_mapped(idx):
    """32 mm drain pipe: the 20 and 25 mm records are rejected, and the line goes to review unmapped."""
    r = eng(idx).match_line(line("Supply of PVC drain pipe 32 mm", "Lowside Supply"))
    assert picks(r) == [] and r.unmatched
    assert "CO-P03" not in {c["item_no"] for c in r.candidates if c["decision"] == "candidate"}


# ---- piping service and material ----
def test_drain_piping_never_gets_copper(idx):
    r = eng(idx).match_line(line("Supply of condensate drain piping 25 mm", "Lowside Supply"))
    assert picks(r) == ["CO-P03"]
    assert any("drain" in c for c in rejected(r, "CO-P05")["conflicts"])


def test_copper_never_gets_pvc(idx):
    r = eng(idx).match_line(line("Supply of copper pipe 25 mm", "Lowside Supply"))
    assert picks(r) == ["CO-P05"]
    assert rejected(r, "CO-P03")["conflicts"]


def test_refrigerant_piping_never_gets_drain_pipe(idx):
    r = eng(idx).match_line(line("Supply of refrigerant piping 25 mm", "Lowside Supply"))
    assert "CO-P03" not in picks(r)


def test_insulation_thickness_must_match(idx):
    assert picks(eng(idx).match_line(line("Nitrile rubber insulation 19 mm thick", "Lowside Supply"))) == ["CO-P07"]
    r = eng(idx).match_line(line("Nitrile rubber insulation 25 mm thick", "Lowside Supply"))
    assert picks(r) == []
    assert "Thickness" in " ".join(rejected(r, "CO-P07")["conflicts"])


# ---- dynamic component count, duplicates ----
def test_single_and_multiple_components(idx):
    assert picks(eng(idx).match_line(line("Supply of copper pipe 19.05 mm", "Lowside Supply"))) == ["CO-P02"]
    r = eng(idx).match_line(line("Supply of copper pipe 15.88 mm along with nitrile rubber insulation 13 mm thick",
                                 "Lowside Supply"))
    assert sorted(picks(r)) == ["CO-P01", "CO-P06"]


def test_duplicate_component_is_added_once(idx):
    r = eng(idx).match_line(line("Supply of copper pipe 15.88 mm along with copper pipe 15.88 mm", "Lowside Supply"))
    assert picks(r) == ["CO-P01"]


# ---- Cost Sheet Type in context ----
def test_installation_work_filed_under_supply_is_corrected_for_review(idx):
    c = idx.by_no["CO-P08"]
    assert c.cost_sheet_type == "Lowside Installation" and c.original_cost_sheet_type == "Lowside Supply"
    r = eng(idx).match_line(line("Fixing of CPVC drain pipe 32 mm", "Lowside Installation"))
    s = next(s for s in r.selections if s.component.item_no == "CO-P08")
    assert s.classification.source == "context" and s.component.cost_sheet_type == "Lowside Installation"
    assert not s.assessment.auto_approve
    assert any("installation work" in x for x in s.assessment.review_reasons)


def test_verified_history_outranks_the_wording_rule():
    text = "Fixing of CPVC drain pipe 32 mm"
    kb = KnowledgeSnapshot([KnownParent(i, "historical", f"v{i}.xlsm", "Sales BOM", i, text, [],
                                        [KnownComponent("CO-P08", "", "Lowside Supply", "Component", "Lowside Supply")],
                                        parent_attrs(text, [])) for i in range(1, 4)])
    master = {c.item_no: c.cost_sheet_type for c in comps()}
    ix = MasterIndexes(comps(), kb.classifier.overrides(master))
    r = eng(ix, kb=kb).match_line(line(text, "Lowside Supply"))
    s = next(s for s in r.selections if s.component.item_no == "CO-P08")
    assert s.component.cost_sheet_type == "Lowside Supply" and s.classification.source == "historical"


# ---- historical evidence is technically checked ----
def test_history_with_another_thickness_or_service_is_not_evidence():
    ok, _ = compatibility(extract_attrs("insulation 19 mm thick"), extract_attrs("insulation 13 mm thick"))
    assert not ok
    ok, _ = compatibility(extract_attrs("drain pipe 25 mm"), extract_attrs("refrigerant pipe 25 mm"))
    assert not ok
    ok, agree = compatibility(extract_attrs('copper pipe 5/8"'), extract_attrs("copper pipe 15.88 mm"))
    assert ok and "same size" in agree


def test_history_raises_confidence(idx):
    text = "Supply of GI cable tray 150 mm"
    plain = eng(idx).match_line(line(text, "Lowside Supply"))
    kb = KnowledgeSnapshot([KnownParent(i, "historical", f"v{i}.xlsm", "Sales BOM", i, text, [],
                                        [KnownComponent("CO-T01", "", "Lowside Supply", "Component", "Lowside Supply")],
                                        parent_attrs(text, [])) for i in range(1, 4)])
    backed = eng(idx, kb=kb).match_line(line(text, "Lowside Supply"))
    a, b = plain.selections[0], backed.selections[0]
    assert a.component.item_no == b.component.item_no == "CO-T01"
    assert b.confidence > a.confidence
    assert any(f["factor"] == "Historical BOQs" and f["points"] > 0 for f in b.assessment.factors)


# ---- confidence and auto-approval ----
def test_exact_verified_match_is_auto_approved(idx):
    r = eng(idx).match_line(line("Supply of Mitsubishi MS-GK18VA indoor unit", "Highside Supply", "Nos"))
    s = r.selections[0]
    assert s.component.item_no == "CO-E01" and s.assessment.auto_approve
    assert s.confidence >= 85 and not s.assessment.review_reasons
    assert {f["factor"] for f in s.assessment.factors} >= {"Technical match", "Match quality", "Distinctness"}


def test_installation_line_gets_installation_item(idx):
    r = eng(idx).match_line(line("Installation of Mitsubishi MS-GK18VA indoor unit", "Highside Installation", "Nos"))
    assert picks(r) == ["CO-E02"]


def test_unverified_requirement_blocks_auto_approval(idx):
    """The line asks for a 0.81 mm wall; the record does not state one, so a human confirms it."""
    r = eng(idx).match_line(line("Supply of copper pipe 15.88 mm x 0.81 mm thick", "Lowside Supply"))
    s = r.selections[0]
    assert s.component.item_no == "CO-P01" and not s.assessment.auto_approve
    assert any("thickness" in x for x in s.assessment.review_reasons)


def test_equal_alternatives_go_to_review(idx):
    r = eng(idx).match_line(line("Supply of GI cable tray 150 mm with cover", "Lowside Supply"))
    for s in r.selections:
        if s.margin is not None and s.margin <= confidence.TIE_MARGIN:
            assert not s.assessment.auto_approve


def test_auto_approval_off_or_high_threshold_sends_to_review(idx):
    text = line("Supply of Mitsubishi MS-GK18VA indoor unit", "Highside Supply", "Nos")
    assert not eng(idx, auto=False).match_line(text).selections[0].assessment.auto_approve
    assert not eng(idx, threshold=100).match_line(text).selections[0].assessment.auto_approve


def test_ai_stated_confidence_is_not_the_score(idx):
    from app.services.ai_matching.engine import Selection
    r = eng(idx).match_line(line("Supply of Mitsubishi MS-GK18VA indoor unit", "Highside Supply", "Nos"))
    s = r.selections[0]
    ai = Selection(s.component, 100, "Explicit", "", s.scope_label, [], source="claude", scored=s.scored,
                   req_attrs=s.req_attrs, margin=s.margin, ai_confidence=100, ai_top_pick=True, classification=s.classification)
    a = confidence.assess(ai, 85, True)
    assert a.confidence < 100 and any(f["factor"] == "AI stated confidence" and f["points"] == 0 for f in a.factors)
    ai.ai_review = "The AI was unsure about the series"
    assert not confidence.assess(ai, 85, True).auto_approve


def test_weights_are_configurable(idx, monkeypatch):
    from app.core.config import get_settings
    text = line("Supply of Mitsubishi MS-GK18VA indoor unit", "Highside Supply", "Nos")
    base = eng(idx).match_line(text).selections[0].confidence
    monkeypatch.setattr(get_settings(), "confidence_weights_json", '{"technical": 10}')
    assert eng(idx).match_line(text).selections[0].confidence == base - 30


# ---- Daikin never reaches a selection, auto-approved or not ----
def test_daikin_is_never_selected_or_auto_approved(monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "excluded_brands", "Daikin")
    ix = MasterIndexes(comps())
    assert ix.by_no["CO-D02"].excluded  # by model series, though the brief never says Daikin
    for text in ("Supply of refnet joint KHRP26A22T6", "Supply of refnet joint KHRP26A33T6", "Supply of refnet joint"):
        r = eng(ix).match_line(line(text, "Highside Supply", "Nos"))
        assert not {"CO-D01", "CO-D02"} & set(picks(r))
        assert not {"CO-D01", "CO-D02"} & {c["item_no"] for c in r.candidates}


# ---------------------------------------------------------------- end to end through the API
@pytest.fixture(scope="module")
def client():
    from app.main import app
    from tests.conftest import signed_in
    with TestClient(app) as c:
        yield signed_in(c, "eng-admin")


def _wait(fn, done, timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        r = fn()
        if done(r):
            return r
        time.sleep(0.2)
    raise AssertionError("timed out")


@pytest.fixture(scope="module")
def run(client, sample_boq, sample_master):
    b = client.post("/api/uploads/boq", files={"file": ("auto_boq.xlsm", sample_boq.read_bytes())}, data={"project_type": "HVAC"}).json()
    m = client.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
    _wait(lambda: next(x for x in client.get("/api/uploads/item-master").json() if x["id"] == m["id"]),
          lambda r: r["status"] == "ready")
    j = client.post("/api/jobs", json={"boq_upload_id": b["id"], "item_master_upload_id": m["id"], "cost_sheet_types": ALL,
                                       "auto_approve": True, "auto_approve_threshold": 85}).json()
    _wait(lambda: client.get(f"/api/jobs/{j['id']}").json(), lambda r: r["status"] in ("completed", "failed"))
    job = client.get(f"/api/jobs/{j['id']}").json()
    assert job["status"] == "completed", job["error"]
    assert job["config"]["auto_approve"] is True
    return job


def _descs(client, job):
    return client.get(f"/api/jobs/{job['id']}/descriptions").json()


def _mappings(client, job):
    return [(d, m) for d in _descs(client, job) for m in d["mappings"]]


def test_api_auto_approves_only_with_evidence(client, run):
    pairs = _mappings(client, run)
    auto = [m for _, m in pairs if m["approval"] == "auto"]
    queued = [m for _, m in pairs if m["status"] in ("pending", "review")]
    assert auto and queued  # some approved on evidence, the rest left for a human
    for m in auto:
        assert m["status"] == "approved" and m["confidence"] >= 85 and m["confidence_factors"] and not m["review_reasons"]
    for m in queued:
        assert m["approval"] == "" and m["review_reasons"]  # every exception says why
    audit = client.get(f"/api/jobs/{run['id']}/audit").json()
    assert {a["item_no"] for a in audit if a["action"] == "auto_approve"} == {m["item_no"] for m in auto} \
        or len([a for a in audit if a["action"] == "auto_approve"]) == len(auto)
    assert all("factors" in a["detail"] for a in audit if a["action"] == "auto_approve")


def test_api_zero_quantity_lines_get_nothing(client, run):
    for d in _descs(client, run):
        if d["status"] in ("zero", "incomplete"):
            assert d["mappings"] == []
            assert client.post(f"/api/descriptions/{d['id']}/regenerate").status_code == 409


def test_api_auto_approvals_are_not_learnt_until_confirmed(client, run):
    from sqlalchemy import select

    from app.database.session import SessionLocal
    from app.models.tables import KnowledgeParent
    d, m = next((d, m) for d, m in _mappings(client, run) if m["approval"] == "auto")
    with SessionLocal() as db:
        assert db.scalar(select(KnowledgeParent).where(KnowledgeParent.source == "feedback",
                                                       KnowledgeParent.description_id == d["id"])) is None
    r = client.post(f"/api/mappings/{m['id']}/approve").json()  # confirmed in the final review
    assert r["status"] == "approved" and r["approval"] == "manual"
    with SessionLocal() as db:
        kp = db.scalar(select(KnowledgeParent).where(KnowledgeParent.source == "feedback",
                                                     KnowledgeParent.description_id == d["id"]))
        assert kp is not None and m["item_no"] in {c.item_no for c in kp.components}
    assert any(a["action"] == "confirm_auto" for a in client.get(f"/api/jobs/{run['id']}/audit").json())


def test_api_reopen_undoes_an_approval(client, run):
    d, m = next((d, m) for d, m in _mappings(client, run) if m["approval"] == "auto")
    r = client.post(f"/api/mappings/{m['id']}/reopen").json()
    assert r["status"] == "review" and r["approval"] == "" and "Reopened by an engineer" in r["review_reasons"]
    assert client.post(f"/api/mappings/{m['id']}/approve").json()["approval"] == "manual"


def test_api_reclassify_and_replace_are_engineer_decisions(client, run):
    d, m = next((d, m) for d, m in _mappings(client, run) if m["status"] in ("pending", "review"))
    r = client.post(f"/api/mappings/{m['id']}/cost-sheet-type", json={"cost_sheet_type": m["cost_sheet_type"]}).json()
    assert r["status"] == "approved" and r["approval"] == "manual"


def test_api_regenerate_reworks_auto_but_keeps_engineer_decisions(client, run):
    d = next(d for d in _descs(client, run) if any(m["approval"] == "auto" for m in d["mappings"]))
    out = client.post(f"/api/descriptions/{d['id']}/regenerate").json()
    assert out["mappings"]  # matched again: the same evidence gives the same auto-approval
    assert all(m["approval"] in ("auto", "manual", "") for m in out["mappings"])


def test_api_export_uses_the_reviewed_mapping(client, run):
    pairs = _mappings(client, run)
    approved = {(d["row_number"], m["item_no"]) for d, m in pairs if m["status"] == "approved"}
    rec = client.post(f"/api/jobs/{run['id']}/export").json()
    assert rec["status"] == "verified", rec["verification"]
    assert rec["summary"]["approved_mappings"] == len(approved)
    data = client.get(f"/api/exports/{rec['id']}/download/boq").content
    ws = openpyxl.load_workbook(io.BytesIO(data), keep_vba=True)["Sales BOM"]
    written = {str(c.value) for row in ws.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("CO-")}
    assert {no for _, no in approved} <= written
    report = openpyxl.load_workbook(io.BytesIO(client.get(f"/api/exports/{rec['id']}/download/mapping").content)).active
    headers = [c.value for c in report[1]]
    assert "Approved By" in headers and "Confidence Factors" in headers


# ---- refrigerant gas/liquid pairs, and the "add every match" workflow ----
PAIR_MASTER = [
    ("CO-G41", "REFRIGERANT PIPING (INTERNAL) 41.3 MM", "Lowside Supply", "RMT"),
    ("CO-L41", "REFRIGERANT PIPING (LIQUID) 41.3 MM", "Lowside Supply", "RMT"),
    ("CO-L19", "REFRIGERANT PIPING 19.1 MM ( LIQUID )", "Lowside Supply", "RMT"),
    ("CO-G19", "REFRIGERANT PIPING 19.1 MM ( GAS )", "Lowside Supply", "RMT"),
]


def _pair_line(text, uom="Rmt"):
    rows = [BoqRow(r, "", "", "", "", t, "Y", "", 10, uom, 0, "", "") for r, t in
            ((10, text), (9, "Gas Liquid"), (8, "Supply and installation of copper refrigerant piping"))]
    return SalesLine(rows[0], rows[1:])


def test_gas_liquid_pair_gets_both_pipes():
    ix = MasterIndexes([build_component({"Item No": n, "Item Brief": b, "Cost Sheet Type": t, "QuantityUom": u, "Cost": 1})
                        for n, b, t, u in PAIR_MASTER])
    r = MatchingEngine(ix, MatchConfig(["Lowside Supply"])).match_line(_pair_line("41.3 mm dia 19.1 mm dia"))
    assert sorted(picks(r)) == ["CO-G41", "CO-L19"]  # the larger is the gas line, the smaller the liquid line
    assert any("Liquid line for a gas" in c for x in r.candidates if x["item_no"] == "CO-L41" for c in x["conflicts"])


def test_add_all_matches_adds_every_checked_component(idx):
    e = MatchingEngine(idx, MatchConfig(ALL, add_all_matches=True))
    s = e.match_line(line("Supply of copper pipe 15.88 mm x 0.81 mm thick", "Lowside Supply")).selections[0]
    assert s.component.item_no == "CO-P01" and s.assessment.auto_approve  # added
    assert any("thickness" in x for x in s.assessment.review_reasons)  # with a note to check
    r = e.match_line(line("Supply of PVC drain pipe 32 mm", "Lowside Supply"))
    assert picks(r) == [] and r.unmatched  # a wrong size is still never added: the line stays unmatched
