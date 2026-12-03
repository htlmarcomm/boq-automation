"""Lowside Supply and Lowside Installation, alongside Highside, in the one matching engine:
typed and client lines, mixed lines, classification priority, knowledge re-scoping and export."""
import copy
import io
from collections import Counter

import openpyxl
import pytest

from app.core.cost_sheets import REGISTRY
from app.services.ai_matching.engine import MatchConfig, MatchingEngine
from app.services.ai_matching.retrieval import MasterIndexes
from app.services.boq_parser.parser import BoqRow, SalesLine
from app.services.knowledge.index import KnowledgeSnapshot, KnownComponent, KnownParent, parent_attrs

ALL = list(REGISTRY)
HIGHSIDE = ["Highside Supply", "Highside Installation"]


def row(text, cost_sheet_type="", uom="Nos", qty=4, r=10):
    return BoqRow(r, "1.1", "", "", "", text, "Y", cost_sheet_type, qty, uom, 0, "", "")


def line(text, cost_sheet_type="", uom="Nos", qty=4, context=()):
    return SalesLine(row(text, cost_sheet_type, uom, qty), [row(c) for c in context])


@pytest.fixture(scope="module")
def all_types(indexes):
    return MatchingEngine(indexes, MatchConfig(ALL))


def picks(result):
    return [(s.component.item_no, s.component.cost_sheet_type) for s in result.selections]


# ---- one category at a time ----
def test_highside_supply_only(all_types):
    r = all_types.match_line(line("Supply of Daikin FXFSQ125ARV16 IDU unit", "Highside Supply"))
    assert picks(r) == [("CO-01354", "Highside Supply")]


def test_highside_installation_only(indexes, parsed):
    typed = [l for l in parsed.lines if l.row.cost_sheet_type == "Highside Installation"]
    assert typed
    e = MatchingEngine(indexes, MatchConfig(ALL))
    for l in typed:
        l = copy.deepcopy(l)
        l.children = []
        assert all(t == "Highside Installation" for _, t in picks(e.match_line(l)))


def test_lowside_supply_only(all_types):
    r = all_types.match_line(line("PVC drain tee 75 mm", "Lowside Supply"))
    assert picks(r) == [("CO-21975", "Lowside Supply")]


def test_lowside_installation_only(all_types):
    r = all_types.match_line(line("Installation of brass ball valve 50 mm", "Lowside Installation"))
    assert picks(r) == [("CO-13138", "Lowside Installation")]


def test_typed_lowside_row_gets_its_own_type_only(all_types):
    """Worded "supply and installation", but a Lowside Supply row: Lowside Supply items only."""
    r = all_types.match_line(line("Supply and installation of PVC drain tee 75 mm", "Lowside Supply"))
    assert r.requirement.activities == ["supply"]
    assert {t for _, t in picks(r)} == {"Lowside Supply"}


# ---- several components and groups ----
def test_multiple_lowside_components(all_types):
    r = all_types.match_line(line("Supply of PVC drain tee 75 mm along with ball valve insulation 32 mm", uom="Set"))
    assert sorted(picks(r)) == [("CO-11939", "Lowside Supply"), ("CO-21975", "Lowside Supply")]


def test_line_needing_highside_and_lowside(all_types):
    r = all_types.match_line(line("Supply of Daikin FXFSQ125ARV16 IDU unit along with PVC drain tee 75 mm"))
    assert picks(r) == [("CO-01354", "Highside Supply"), ("CO-21975", "Lowside Supply")]
    assert any("more than one group" in n for n in r.notes)


def test_main_item_never_leaves_its_group(all_types):
    r = all_types.match_line(line("Supply of Daikin FXFSQ125ARV16 IDU unit"))
    assert picks(r) == [("CO-01354", "Highside Supply")]


def test_supply_and_installation_wording(all_types):
    """A client line asking for both: the supply item is chosen; no installation record exists,
    so that gap is reported instead of a supply item standing in for it."""
    r = all_types.match_line(line("Providing and fixing copper shielded control cable 3 core x 1.5 sqmm", uom="Mtr"))
    assert set(r.requirement.activities) == {"supply", "installation"}
    assert picks(r) == [("CO-21943", "Lowside Supply")]
    assert any("[Lowside Installation]" in u for u in r.unmatched)


def test_no_duplicate_components(all_types):
    r = all_types.match_line(line("Supply of PVC drain tee 75 mm along with PVC drain tee 75 mm", uom="Set"))
    nos = [n for n, _ in picks(r)]
    assert nos == ["CO-21975"]


# ---- exact sizes, near descriptions, no match ----
@pytest.mark.parametrize("text,item", [("PVC drain tee 75 mm", "CO-21975"), ("PVC drain tee 110 mm", "CO-10260"),
                                       ("Ball valve insulation 32 mm", "CO-11939"),
                                       ("GI perforated cable tray 450 mm x 50 mm", "CO-19152")])
def test_exact_size_matching(all_types, text, item):
    assert [n for n, _ in picks(all_types.match_line(line(text, "Lowside Supply")))] == [item]


def test_no_match_is_not_forced(all_types):
    r = all_types.match_line(line("Supply of flux capacitor 88 mph"))
    assert r.selections == [] and r.status == "unmatched" and r.unmatched


# ---- Highside-only runs keep their behaviour ----
def test_highside_only_run_flags_lowside_work(indexes):
    e = MatchingEngine(indexes, MatchConfig(HIGHSIDE))
    r = e.match_line(line("PVC drain tee 75 mm"))
    assert r.status == "scope_review" and r.selections == []
    assert "outside this run's Cost Sheet Types" in r.scope_note
    assert not e.match_line(line("PVC drain tee 75 mm", "Lowside Supply")).in_scope


# ---- classification priority ----
def _kb(item_no: str, uses: dict[str, int], text="PVC drain tee 75 mm", source="historical") -> KnowledgeSnapshot:
    parents, n = [], 0
    for t, count in uses.items():
        for _ in range(count):
            n += 1
            parents.append(KnownParent(n, source, f"verified{n}.xlsm", "Sales BOM", n, text, [],
                                       [KnownComponent(item_no, "", t, "Component", t)], parent_attrs(text, [])))
    return KnowledgeSnapshot(parents)


def _engine_with(components, kb, types=ALL):
    master = {c.item_no: c.cost_sheet_type for c in components}
    return MatchingEngine(MasterIndexes(components, kb.classifier.overrides(master)), MatchConfig(types, knowledge=kb))


def test_verified_history_overrides_wrong_item_master_type(components):
    """The Item Master files the tee under Lowside Supply; verified BOQs consistently use it as
    Lowside Installation. The verified type is recommended and the master's kept alongside."""
    e = _engine_with(components, _kb("CO-21975", {"Lowside Installation": 3}))
    r = e.match_line(line("PVC drain tee 75 mm", "Lowside Installation"))
    s = next(s for s in r.selections if s.component.item_no == "CO-21975")
    assert s.component.cost_sheet_type == "Lowside Installation"
    assert s.component.original_cost_sheet_type == "Lowside Supply"
    assert s.classification.source == "historical" and not s.classification.conflict


def test_reclassified_item_under_a_row_of_another_type_is_flagged(components):
    """Verified BOQs say the tee is Lowside Installation; on a Lowside Supply row that mismatch is
    shown for review instead of passing silently."""
    e = _engine_with(components, _kb("CO-21975", {"Lowside Installation": 3}))
    r = e.match_line(line("PVC drain tee 75 mm", "Lowside Supply"))
    for s in r.selections:
        if s.component.cost_sheet_type != "Lowside Supply":
            assert any("this BOQ row is Lowside Supply" in f for f in s.flags)


def test_conflicting_history_is_flagged_for_review(components):
    e = _engine_with(components, _kb("CO-21975", {"Lowside Supply": 2, "Lowside Installation": 2}))
    r = e.match_line(line("PVC drain tee 75 mm", "Lowside Supply"))
    s = next(s for s in r.selections if s.component.item_no == "CO-21975")
    assert s.classification.conflict
    assert any("disagree" in f for f in s.flags)


def test_approved_correction_is_reused(components):
    """An engineer's earlier correction (feedback) decides when no verified BOQ covers the item."""
    e = _engine_with(components, _kb("CO-21975", {"Lowside Installation": 2}, source="feedback"))
    r = e.match_line(line("PVC drain tee 75 mm", "Lowside Installation"))
    s = next(s for s in r.selections if s.component.item_no == "CO-21975")
    assert s.component.cost_sheet_type == "Lowside Installation" and s.classification.source == "feedback"


def test_history_for_different_size_is_not_copied(components):
    """Similar wording, different requirement: a verified 110 mm line is no evidence for 75 mm."""
    from app.services.ai_matching.requirements import build_requirement
    kb = _kb("CO-10260", {"Lowside Supply": 5}, text="PVC drain tee 110 mm")
    known = {c.item_no for c in components}

    def evidence(text):
        return kb.evidence(text, [], build_requirement(line(text)).attrs, known, ALL)
    assert "CO-10260" not in evidence("PVC drain tee 75 mm").items
    assert "CO-10260" in evidence("PVC drain tee 110 mm").items


# ---- knowledge follows the enabled types ----
def test_rescope_revives_lowside_only_files_and_is_idempotent(monkeypatch):
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.database.session import SessionLocal, ensure_schema
    from app.models.tables import HistoricalBOQ, KnowledgeComponent, KnowledgeParent
    from app.services.knowledge import service as ks

    ensure_schema()
    with SessionLocal() as db:
        h = HistoricalBOQ(filename="lowside_only.xlsm", stored_path="x", size_bytes=1, sha256="ls" * 32,
                          status="no_mappings", error="none in scope", summary={})
        db.add(h)
        db.flush()
        p = KnowledgeParent(source="historical", historical_id=h.id, filename=h.filename, description="GI DUCTING 24 G",
                            in_scope=False)
        p.components.append(KnowledgeComponent(item_no="CO-11686", cost_sheet_type="Lowside Supply",
                                               master_cost_sheet_type="Lowside Installation",
                                               resolved_cost_sheet_type="Lowside Supply", type_source="historical",
                                               in_scope=False))
        db.add(p)
        db.commit()
        hid = h.id
    try:
        monkeypatch.setattr(get_settings(), "enabled_cost_sheet_types", "Highside Supply,Highside Installation")
        with SessionLocal() as db:
            ks.rescope(db)
            assert db.get(HistoricalBOQ, hid).status == "no_mappings"
        monkeypatch.setattr(get_settings(), "enabled_cost_sheet_types", ",".join(ALL))
        with SessionLocal() as db:
            out = ks.rescope(db)
            assert out["files_changed"] >= 1
            h = db.get(HistoricalBOQ, hid)
            assert h.status == "ingested" and h.error is None
            assert (h.parents_count, h.lowside_supply_count, h.components_count) == (1, 1, 1)
            assert db.scalar(select(KnowledgeParent.in_scope).where(KnowledgeParent.historical_id == hid))
        with SessionLocal() as db:
            again = ks.rescope(db)
            assert db.get(HistoricalBOQ, hid).status == "ingested"
        assert (again["files_changed"], again["rows_changed"]) == (0, 0)
        with SessionLocal() as db:  # and back again when Lowside is switched off
            monkeypatch.setattr(get_settings(), "enabled_cost_sheet_types", "Highside Supply,Highside Installation")
            ks.rescope(db)
            assert db.get(HistoricalBOQ, hid).status == "no_mappings"
    finally:
        with SessionLocal() as db:
            db.delete(db.get(HistoricalBOQ, hid))
            db.commit()
        monkeypatch.undo()
        with SessionLocal() as db:
            ks.rescope(db)


# ---- export ----
def test_lowside_export_inserts_typed_yellow_rows_below_parents(sample_master, tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.conftest import signed_in
    from tests.test_api_flow import wait

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "HVAC"
    for c, h in enumerate(["Sl. No.", "Description of Work", "Unit", "Qty"], start=1):
        ws.cell(1, c, h)
    body = [("1", "Supply of Daikin FXFSQ125ARV16 IDU unit along with PVC drain tee 75 mm", "Nos", 2),
            ("2", "Supply of ball valve insulation 32 mm", "Nos", 6),
            ("3", "Supply of PVC drain tee 110 mm", "Nos", 0),
            ("4", "Installation of brass ball valve 50 mm", "Nos", 3)]
    for r, vals in enumerate(body, start=2):
        for c, v in enumerate(vals, start=1):
            ws.cell(r, c, v)
    ws.cell(6, 2, "Total")
    path = tmp_path / "lowside.xlsx"
    wb.save(path)

    with TestClient(app) as c:
        signed_in(c)
        m = c.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
        wait(lambda: next(x for x in c.get("/api/uploads/item-master").json() if x["id"] == m["id"]),
             lambda r: r["status"] == "ready")
        b = c.post("/api/uploads/boq", files={"file": ("lowside.xlsx", path.read_bytes())}, data={"project_type": "HVAC"}).json()
        j = c.post("/api/jobs", json={"boq_upload_id": b["id"], "item_master_upload_id": m["id"], "cost_sheet_types": ALL})
        assert j.status_code == 200, j.text
        j = wait(lambda: c.get(f"/api/jobs/{j.json()['id']}").json(), lambda r: r["status"] in ("completed", "failed"))
        assert j["status"] == "completed", j["error"]
        descs = {d["row_number"]: d for d in c.get(f"/api/jobs/{j['id']}/descriptions").json()}
        assert descs[4]["status"] == "zero" and descs[4]["mappings"] == []
        got = {r: [(x["item_no"], x["cost_sheet_type"]) for x in d["mappings"]] for r, d in descs.items()}
        assert got[2] == [("CO-01354", "Highside Supply"), ("CO-21975", "Lowside Supply")]
        assert got[3] == [("CO-11939", "Lowside Supply")]
        assert got[5] == [("CO-13138", "Lowside Installation")]
        # Correct one classification, then approve everything.
        fix = descs[3]["mappings"][0]["id"]
        r = c.post(f"/api/mappings/{fix}/cost-sheet-type", json={"cost_sheet_type": "Lowside Installation", "note": "test"})
        assert r.status_code == 200 and r.json()["classification_source"] == "manual"
        assert r.json()["master_cost_sheet_type"] == "Lowside Supply"
        for d in descs.values():
            for x in d["mappings"]:
                c.post(f"/api/mappings/{x['id']}/approve")
        rec = c.post(f"/api/jobs/{j['id']}/export").json()
        assert rec["status"] == "verified", rec["verification"]
        out = openpyxl.load_workbook(io.BytesIO(c.get(f"/api/exports/{rec['id']}/download/boq").content))
    ws = out["HVAC"]
    header = [ws.cell(1, i).value for i in range(1, ws.max_column + 1)]
    item_col, type_col = header.index("Component Item No.") + 1, header.index("Cost Sheet Type") + 1
    rows = [(ws.cell(r, 2).value, ws.cell(r, item_col).value, ws.cell(r, type_col).value,
             ws.cell(r, 2).fill.fgColor.rgb) for r in range(2, ws.max_row + 1)]  # the Item Brief cell
    texts = [x[0] for x in rows]
    # Both components of line 1 sit directly below it, one after the other, highlighted.
    i = texts.index(body[0][1])
    assert [(x[1], x[2]) for x in rows[i + 1:i + 3]] == [("CO-01354", "Highside Supply"), ("CO-21975", "Lowside Supply")]
    assert all(x[3] == "FFFFFF00" for x in rows[i + 1:i + 3]) and rows[i][3] != "FFFFFF00"
    j2 = texts.index(body[1][1])
    assert (rows[j2 + 1][1], rows[j2 + 1][2]) == ("CO-11939", "Lowside Installation")  # the corrected type
    k = texts.index(body[2][1])
    assert rows[k + 1][0] == body[3][1]  # the zero-quantity line got nothing
    n = texts.index(body[3][1])
    assert (rows[n + 1][1], rows[n + 1][2]) == ("CO-13138", "Lowside Installation")
    assert texts[-1] == "Total" or "Total" in texts
    assert Counter(x[3] == "FFFFFF00" for x in rows)[True] == 4
