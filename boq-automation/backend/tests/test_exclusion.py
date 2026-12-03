"""The Daikin exclusion: one rule, enforced everywhere, never overridden by similarity, history,
approvals or the AI. The general suite runs with the rule off (see conftest); here it is on."""
import copy
import io
import re
from collections import Counter

import openpyxl
import pytest
from fastapi.testclient import TestClient

from sqlalchemy import func, select

from app.core.config import get_settings
from app.database.session import SessionLocal
from app.models.tables import ItemMasterComponent, KnowledgeComponent
from app.core.cost_sheets import REGISTRY
from app.services.ai_matching import providers
from app.services.ai_matching.claude_evaluator import ClaudeLineResult, ClaudeRequirements, ClaudeSelection
from app.services.ai_matching.engine import MatchConfig, MatchingEngine
from app.services.ai_matching.retrieval import MasterIndexes
from app.services.boq_parser.parser import BoqRow, SalesLine, parse_boq
from app.services.item_master import exclusions
from app.services.ai_matching.requirements import precedent_key
from app.services.item_master.processor import build_component, read_item_master
from app.services.knowledge.index import KnowledgeSnapshot, KnownComponent, KnownParent, parent_attrs
from tests.conftest import signed_in
from tests.test_api_flow import wait

ALL = list(REGISTRY)
DAIKIN_ODU_18HP = "CO-15674"  # DAIKIN RXQ18BRY16 ODU, the example from the review screenshot


@pytest.fixture
def rule_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "excluded_brands", "Daikin")
    monkeypatch.setattr(get_settings(), "excluded_model_prefixes", "")


def comp(no, brief="", cst="Highside Supply", **cols):
    """An Item Master record; `cols` are extra or overriding columns (Make, Family, Description, "Item Brief"...)."""
    raw = {"Item No": no, "Item Brief": brief, "Cost Sheet Type": cst, "QuantityUom": "Nos", "Cost": 1000, **cols}
    return build_component(raw)


def line(text, cst="Highside Supply", uom="Nos", qty=2):
    return SalesLine(BoqRow(10, "1.1", "", "", "", text, "Y", cst, qty, uom, 0, "", ""))


# ---- detection ----
@pytest.mark.parametrize("cols", [
    {"Item Brief": "DAIKIN RXQ18BRY16 ODU"},                              # in the brief
    {"Item Brief": "OUTDOOR UNIT 18 HP", "Make": "DAIKIN"},                # only in Make
    {"Item Brief": "OUTDOOR UNIT 18 HP", "Family": "Daikin"},              # only in Family, any case
    {"Item Brief": "OUTDOOR UNIT 18 HP", "Description": "Daikin VRV IV"},  # only in Description
    {"Item Brief": "OUTDOOR UNIT 18 HP", "Model": "DAIKIN RXYQ18"},        # only in Model
])
def test_brand_is_found_in_any_column(rule_on, cols):
    c = comp("CO-1", **cols)
    assert list(exclusions.find([c])) == ["CO-1"]
    assert "Daikin" in exclusions.find([c])["CO-1"]


def test_series_without_the_brand_word_is_found_from_the_data(rule_on):
    named = comp("CO-1", "DAIKIN FXMQ63PBV36 DUCTABLE UNIT")
    accessory = comp("CO-2", "FILTER CHAMBER FOR DUCTABLE FXMQ100PBV36")   # never says Daikin
    unrelated = comp("CO-3", "MITSUBISHI PUHY-P450YKB ODU", Make="MITSUBISHI")
    found = exclusions.find([named, accessory, unrelated])
    assert set(found) == {"CO-1", "CO-2"} and "model series FXMQ" in found["CO-2"]


def test_another_brand_is_never_excluded_by_series(rule_on):
    """RXQ is Daikin's; a record that names Mitsubishi and carries RXQ-looking text stays eligible, and
    the series stops counting as Daikin-only for everything else."""
    named = comp("CO-1", "DAIKIN RXQ18BRY16 ODU")
    foreign = comp("CO-2", "MITSUBISHI RXQ99XYZ ODU", Make="MITSUBISHI")
    bare = comp("CO-3", "RXQ20BRY16 ODU")
    found = exclusions.find([named, foreign, bare])
    assert set(found) == {"CO-1"}  # the series is no longer Daikin's alone, so the bare one stays


def test_configured_series_are_added(rule_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "excluded_model_prefixes", "ZZXQ, kkrp")
    found = exclusions.find([comp("CO-1", "SPECIAL KIT ZZXQ55A"), comp("CO-2", "KKRP12 JOINT"), comp("CO-3", "PVC TEE")])
    assert set(found) == {"CO-1", "CO-2"}


def test_rule_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(get_settings(), "excluded_brands", "")
    assert exclusions.find([comp("CO-1", "DAIKIN RXQ18BRY16 ODU")]) == {}


def test_marking_never_changes_the_original_records(rule_on, components):
    before = [(c.item_no, c.item_brief, c.cost_sheet_type, c.excluded) for c in components]
    marked = exclusions.mark(components)
    assert len(marked) == len(components) and [c.item_no for c in marked] == [c.item_no for c in components]
    assert [(c.item_no, c.item_brief, c.cost_sheet_type, c.excluded) for c in components] == before
    assert sum(bool(c.excluded) for c in marked) > 500


def test_sample_master_detection(rule_on, components):
    marked = {c.item_no: c for c in exclusions.mark(components)}
    assert marked[DAIKIN_ODU_18HP].excluded and marked["CO-01383"].excluded            # named Daikin
    assert marked["CO-05621"].excluded and "model series KHRP" in marked["CO-05621"].excluded  # hidden: REFNET KHRP...
    assert not marked["CO-21975"].excluded                                               # PVC drain tee
    # No eligible record mentions Daikin anywhere, and no Mitsubishi record was caught.
    for c in marked.values():
        if not c.excluded:
            assert not re.search(r"daikin", " ".join(str(v) for v in c.raw.values()), re.I)
    assert not any(c.excluded for c in marked.values() if "MITSUBISHI" in c.item_brief.upper())


# ---- retrieval and ranking ----
def engine_for(components, rule=True, knowledge=None, mode="mock"):
    return MatchingEngine(MasterIndexes(components), MatchConfig(ALL, knowledge=knowledge, mode=mode))


def test_the_screenshot_example_is_no_longer_mapped_to_daikin(rule_on, components):
    """Before: 18 HP VRF ODU -> DAIKIN RXQ18BRY16 ODU. Now: not suggested; nothing forced."""
    r = engine_for(components).match_line(line("18 HP VRF ODU"))
    assert DAIKIN_ODU_18HP not in [s.component.item_no for s in r.selections]
    assert r.selections == [] and r.status == "unmatched" and r.unmatched  # flagged for review, not forced


def test_the_rule_is_what_changed_it(monkeypatch, components):
    monkeypatch.setattr(get_settings(), "excluded_brands", "")
    r = engine_for(components).match_line(line("18 HP VRF ODU"))
    assert [s.component.item_no for s in r.selections] == [DAIKIN_ODU_18HP]


def test_an_eligible_alternative_is_found_when_one_exists(rule_on, components):
    other = comp("CO-90018", "BLUESTAR 18 HP VRF ODU", Make="BLUESTAR", Family="BLUESTAR")
    r = engine_for(list(components) + [other]).match_line(line("18 HP VRF ODU"))
    assert [s.component.item_no for s in r.selections] == ["CO-90018"]
    assert all(not s.component.excluded for s in r.selections)


def test_a_line_naming_a_daikin_model_is_flagged_not_forced(rule_on, components):
    r = engine_for(components).match_line(line("2.01 TR FXKQ63ARV16"))
    assert r.selections == [] and any("excluded component" in n for n in r.notes)
    assert any("FXFSQ50" in n for n in engine_for(components).match_line(line("1.59 TR - Model: FXFSQ50")).notes)


def test_no_line_of_the_sample_boq_gets_an_excluded_component(rule_on, components, sample_boq):
    e = engine_for(components)
    excluded = e.indexes.excluded
    assert excluded
    for l in parse_boq(sample_boq).lines:
        for variant in (l, _untyped(l)):  # typed Sales BOM row and a client-style line
            r = e.match_line(copy.deepcopy(variant))
            assert not [s.component.item_no for s in r.selections if s.component.item_no in excluded]
            assert not [c["item_no"] for c in r.candidates if c["item_no"] in excluded]  # not even a candidate


def test_lines_that_never_involved_daikin_keep_their_mapping(components, sample_boq, monkeypatch):
    """The rule removes Daikin and nothing else. Wherever the unrestricted result held no excluded
    component, everything chosen before is still chosen. Removing records re-fits the shared search
    index, which can nudge a near-threshold candidate over the line; such an addition must be a
    flagged, eligible suggestion and stay rare."""
    lines = [v for l in parse_boq(sample_boq).lines for v in (l, _untyped(l))]
    monkeypatch.setattr(get_settings(), "excluded_brands", "")
    off = engine_for(components)
    before = [[(s.component.item_no, s.component.cost_sheet_type) for s in off.match_line(copy.deepcopy(v)).selections]
              for v in lines]
    monkeypatch.setattr(get_settings(), "excluded_brands", "Daikin")
    on = engine_for(components)
    excluded = on.indexes.excluded
    kept = involved = 0
    added = []
    for v, was in zip(lines, before):
        r = on.match_line(copy.deepcopy(v))
        now = [(s.component.item_no, s.component.cost_sheet_type) for s in r.selections]
        if any(no in excluded for no, _ in was):
            involved += 1
            assert not any(no in excluded for no, _ in now)
            continue
        kept += 1
        assert set(was) <= set(now), v.row.text  # nothing chosen before is lost or swapped
        for s in r.selections:
            if (s.component.item_no, s.component.cost_sheet_type) not in was:
                added.append(v.row.text)
                assert s.flags and not s.component.excluded  # a flagged, eligible suggestion
    assert kept > 10 and involved > 10  # the sample has plenty of both
    assert len(added) <= 2, added


def _untyped(l):
    c = copy.deepcopy(l)
    c.row.cost_sheet_type = ""
    return c


def test_lowside_and_other_highside_mapping_is_unaffected(rule_on, components):
    e = engine_for(components)
    assert [s.component.item_no for s in e.match_line(line("PVC drain tee 75 mm", "Lowside Supply")).selections] == ["CO-21975"]
    assert [s.component.item_no for s in e.match_line(line("Supply of PVC drain tee 75 mm", "")).selections] == ["CO-21975"]


# ---- history, approvals and the AI cannot override it ----
def test_verified_history_does_not_override_the_rule(rule_on, components):
    parents = [KnownParent(i, "historical", f"verified{i}.xlsm", "Sales BOM", i, "18 HP VRF ODU", [],
                           [KnownComponent(DAIKIN_ODU_18HP, "DAIKIN RXQ18BRY16 ODU", "Highside Supply", "Component",
                                           "Highside Supply")], parent_attrs("18 HP VRF ODU", []))
               for i in range(1, 8)]  # seven verified BOQs, the closest possible match
    kb = KnowledgeSnapshot(parents)
    e = engine_for(components, knowledge=kb)
    r = e.match_line(line("18 HP VRF ODU"))
    assert DAIKIN_ODU_18HP not in [s.component.item_no for s in r.selections]
    assert DAIKIN_ODU_18HP not in r.evidence.items  # a verified use of an excluded record counts for nothing
    assert r.selections == []


def test_approved_feedback_does_not_override_the_rule(rule_on, components):
    parents = [KnownParent(1, "feedback", "Review of run #1", "", 1, "18 HP VRF ODU", [],
                           [KnownComponent(DAIKIN_ODU_18HP, "", "Highside Supply", "Component", "Highside Supply")],
                           parent_attrs("18 HP VRF ODU", []))]
    approved_before = {precedent_key("18 HP VRF ODU", []): {DAIKIN_ODU_18HP: 1}}  # an engineer approved it before
    e = MatchingEngine(MasterIndexes(components), MatchConfig(
        ALL, knowledge=KnowledgeSnapshot(parents), precedents=approved_before))
    r = e.match_line(line("18 HP VRF ODU"))
    assert r.selections == []


def test_the_ai_cannot_bring_back_an_excluded_component(rule_on, components, monkeypatch):
    seen = {}

    def fake(mode, payload, client=None):
        seen["shortlist"] = {c["item_no"] for g in payload["shortlist"] for c in g["candidates"]}
        return ClaudeLineResult(
            requirements=ClaudeRequirements(equipment_or_component="ODU", activities=["supply"], additional_requirements=[]),
            selections=[ClaudeSelection(item_no=DAIKIN_ODU_18HP, selection_type="Explicit", confidence=99,
                                        reason="verified 12 times")],
            unresolved=[], needs_review=False)
    monkeypatch.setattr(providers, "evaluate", fake)
    r = engine_for(components, mode="claude").match_line(line("18 HP VRF ODU"))
    assert DAIKIN_ODU_18HP not in seen["shortlist"]  # never shown to the AI
    assert r.selections == [] and any("not shortlisted" in n for n in r.notes)  # and refused when named anyway


def test_the_last_line_of_defence_drops_an_excluded_pick(rule_on, components):
    """Even if something upstream handed one over, validation refuses it."""
    from app.services.ai_matching.engine import LineResult, Selection
    from app.services.ai_matching.requirements import build_requirement
    from app.services.validation import validator
    idx = MasterIndexes(components)
    l = line("18 HP VRF ODU")
    res = LineResult(build_requirement(l), in_scope=True)
    res.selections.append(Selection(idx.by_no[DAIKIN_ODU_18HP], 99, "Explicit", "forced", "ODU"))
    validator.finalize_line(res, idx, l, ALL)
    assert res.selections == [] and any("excluded" in n for n in res.notes) and res.unmatched


def test_export_validation_blocks_an_excluded_component(rule_on, components):
    from app.services.validation import validator
    by_no = {c.item_no: c for c in exclusions.mark(components)}
    errs = validator.validate_for_export(DAIKIN_ODU_18HP, "Highside Supply", by_no, ALL)
    assert errs and "excluded" in errs[0] and "cannot be exported" in errs[0]
    assert validator.validate_for_export("CO-21975", "Lowside Supply", by_no, ALL) == []


def _plant_historical_daikin_mapping() -> int:
    """A verified historical BOQ line whose component is Daikin, to prove history is left alone."""
    from app.models.tables import HistoricalBOQ, KnowledgeParent
    from app.services.knowledge import service as ks
    with SessionLocal() as db:
        h = HistoricalBOQ(filename="planted_daikin.xlsm", stored_path="x", size_bytes=1, sha256="dk" * 32,
                          status="ingested", summary={})
        db.add(h)
        db.flush()
        p = KnowledgeParent(source="historical", historical_id=h.id, filename=h.filename,
                            description="ZZ PLANTED DAIKIN TEST LINE", in_scope=True)
        p.components.append(KnowledgeComponent(item_no=DAIKIN_ODU_18HP, cost_sheet_type="Highside Supply",
                                               resolved_cost_sheet_type="Highside Supply", type_source="historical",
                                               in_scope=True, item_brief="DAIKIN RXQ18BRY16 ODU"))
        db.add(p)
        db.commit()
        ks.cache.bump(historical=True)
        return h.id


def _historical_snapshot(db, hist_id: int):
    from app.models.tables import KnowledgeParent
    rows = db.execute(select(KnowledgeParent.description, KnowledgeComponent.item_no,
                             KnowledgeComponent.resolved_cost_sheet_type, KnowledgeComponent.in_scope)
                      .join(KnowledgeComponent, KnowledgeComponent.parent_id == KnowledgeParent.id)
                      .where(KnowledgeParent.historical_id == hist_id)).all()
    return (hist_id, tuple(tuple(r) for r in rows))


def _remove_historical(hist_id: int) -> None:
    from app.models.tables import HistoricalBOQ
    from app.services.knowledge import service as ks
    with SessionLocal() as db:
        db.delete(db.get(HistoricalBOQ, hist_id))
        db.commit()
    ks.cache.bump(historical=True)


# ---- the whole workflow through the API ----
def test_workflow_review_replace_remap_and_export(sample_boq, sample_master, tmp_path, monkeypatch):
    from app.main import app
    c = signed_in(TestClient(app), "excl-admin", "admin")
    # 1. Map with the rule OFF, as an older run would have been: Daikin suggestions exist and some are approved.
    monkeypatch.setattr(get_settings(), "excluded_brands", "")
    m = c.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
    wait(lambda: next(x for x in c.get("/api/uploads/item-master").json() if x["id"] == m["id"]),
         lambda r: r["status"] == "ready")
    b = c.post("/api/uploads/boq", files={"file": ("sample_boq.xlsm", sample_boq.read_bytes())}, data={"project_type": "HVAC"}).json()
    j = c.post("/api/jobs", json={"boq_upload_id": b["id"], "item_master_upload_id": m["id"],
                                  "cost_sheet_types": ALL}).json()
    j = wait(lambda: c.get(f"/api/jobs/{j['id']}").json(), lambda r: r["status"] in ("completed", "failed"))
    assert j["status"] == "completed", j["error"]
    descs = c.get(f"/api/jobs/{j['id']}/descriptions").json()
    assert all(x["excluded"] == "" for d in descs for x in d["mappings"])  # nothing is marked while the rule is off
    # The master is searchable for Daikin while the rule is off.
    assert c.get(f"/api/item-master/{m['id']}/search", params={"q": "daikin"}).json()["total"] > 100
    daikin_lines = [d for d in descs if any(x["item_no"].startswith("CO-") and "DAIKIN" in x["item_brief"].upper()
                                            for x in d["mappings"])]
    assert len(daikin_lines) >= 3
    first, second, third = daikin_lines[:3]
    approved_id = first["mappings"][0]["id"]
    assert c.post(f"/api/mappings/{approved_id}/approve").status_code == 200
    db_count = c.get(f"/api/item-master/{m['id']}/search", params={"limit": 1}).json()["total"]
    hist_id = _plant_historical_daikin_mapping()
    with SessionLocal() as db:
        rows_before = db.scalar(select(func.count(ItemMasterComponent.id)).where(ItemMasterComponent.upload_id == m["id"]))
        hist_before = _historical_snapshot(db, hist_id)

    # 2. Turn the rule ON.
    monkeypatch.setattr(get_settings(), "excluded_brands", "Daikin")

    # Item Master search and manual picking no longer offer Daikin.
    assert c.get(f"/api/item-master/{m['id']}/search", params={"q": "daikin"}).json()["total"] == 0
    assert c.get(f"/api/item-master/{m['id']}/search", params={"q": "KHRP"}).json()["total"] == 0  # the hidden series too
    assert c.get(f"/api/item-master/{m['id']}/search", params={"limit": 1}).json()["total"] < db_count
    detail = c.get(f"/api/item-master/{m['id']}/items/{DAIKIN_ODU_18HP}").json()
    assert "Daikin" in detail["excluded"] and detail["raw"]["Item Brief"]  # the record is still there, flagged
    assert c.post(f"/api/descriptions/{third['id']}/mappings", json={"item_no": DAIKIN_ODU_18HP}).status_code == 400
    plain = next(d for d in descs if d["mappings"] and not any("DAIKIN" in x["item_brief"].upper() for x in d["mappings"]))
    r = c.post(f"/api/mappings/{plain['mappings'][0]['id']}/replace", json={"item_no": "CO-01383"})
    assert r.status_code == 400 and "excluded" in r.json()["detail"]

    # Existing suggestions are marked, cannot be approved singly or in bulk, and cannot be re-typed.
    now = {d["id"]: d for d in c.get(f"/api/jobs/{j['id']}/descriptions").json()}
    mark = now[second["id"]]["mappings"]
    assert any(x["excluded"] for x in mark)
    ex = next(x for x in mark if x["excluded"])
    assert c.post(f"/api/mappings/{ex['id']}/approve").status_code == 409
    assert c.post(f"/api/mappings/{ex['id']}/cost-sheet-type", json={"cost_sheet_type": "Highside Supply"}).status_code == 409
    c.post(f"/api/descriptions/{second['id']}/approve-all")
    after = next(d for d in c.get(f"/api/jobs/{j['id']}/descriptions").json() if d["id"] == second["id"])["mappings"]
    assert all(x["status"] != "approved" for x in after if x["excluded"])  # skipped by the bulk approval

    # The approved Daikin component blocks the export, and says why.
    rec = c.post(f"/api/jobs/{j['id']}/export").json()
    assert rec["status"] == "failed" and any("excluded" in e for e in rec["verification"]["errors"])

    # Re-mapping drops the approved excluded component and never brings an excluded one back.
    assert c.post(f"/api/descriptions/{first['id']}/regenerate").status_code == 200
    redone = next(d for d in c.get(f"/api/jobs/{j['id']}/descriptions").json() if d["id"] == first["id"])
    assert all(not x["excluded"] for x in redone["mappings"]) and approved_id not in [x["id"] for x in redone["mappings"]]
    audit = [a for a in c.get(f"/api/jobs/{j['id']}/audit").json() if a["action"] == "regenerate"]
    assert audit and audit[0]["detail"].get("dropped_excluded")

    # An engineer clears the remaining excluded suggestions; the rest is approved and exported.
    for d in c.get(f"/api/jobs/{j['id']}/descriptions").json():
        for x in d["mappings"]:
            if x["excluded"]:
                assert c.delete(f"/api/mappings/{x['id']}").status_code == 200
    for d in c.get(f"/api/jobs/{j['id']}/descriptions").json():
        for x in d["mappings"]:
            if x["status"] != "incorrect":
                assert c.post(f"/api/mappings/{x['id']}/approve").status_code == 200
    rec = c.post(f"/api/jobs/{j['id']}/export").json()
    assert rec["status"] == "verified", rec["verification"]
    out = tmp_path / "out.xlsm"
    out.write_bytes(c.get(f"/api/exports/{rec['id']}/download/boq").content)
    # Rows the workbook already had are the client's own and stay as they were; only what the export
    # added is checked.
    had = Counter((l.row.unique_no, ch.item_no) for l in parse_boq(sample_boq).lines for ch in l.children)
    now_has = Counter((l.row.unique_no, ch.item_no) for l in parse_boq(out, "Sales BOM").lines for ch in l.children)
    inserted = now_has - had
    blocked = MasterIndexes(read_item_master(sample_master)).excluded
    assert inserted and not [no for (_, no) in inserted if no in blocked]
    assert all(now_has[k] >= v for k, v in had.items())  # nothing the workbook had was removed
    report = openpyxl.load_workbook(io.BytesIO(c.get(f"/api/exports/{rec['id']}/download/mapping").content))
    cells = {str(v) for ws in report for row in ws.iter_rows(values_only=True) for v in row if v}
    assert not (cells & set(blocked))  # the mapping report lists no excluded component either

    # 3. Nothing stored was deleted or changed by any of this.
    try:
        with SessionLocal() as db:
            assert db.scalar(select(func.count(ItemMasterComponent.id)).where(ItemMasterComponent.upload_id == m["id"]))                 == rows_before  # Item Master rows: none deleted, none added
            now = _historical_snapshot(db, hist_id)
            assert now == hist_before and now[1]  # the verified Daikin mapping is exactly as it was
    finally:
        _remove_historical(hist_id)


# ---- original data is preserved ----
def test_excluded_records_stay_in_the_master_unchanged(rule_on, sample_master):
    original = read_item_master(sample_master)
    marked = exclusions.mark(original)
    idx = MasterIndexes(original)
    assert len(idx.by_no) == len(original)  # excluded records stay findable by Item No. for traceability
    assert set(idx.excluded) < set(idx.by_no) and not (set(idx.excluded) & set(idx.eligible))
    assert all(a.item_brief == b.item_brief and a.raw == b.raw and a.cost_sheet_type == b.cost_sheet_type
               and a.item_no == b.item_no for a, b in zip(original, marked))
    assert all(not c.excluded for c in original)  # the loaded records themselves were not modified
