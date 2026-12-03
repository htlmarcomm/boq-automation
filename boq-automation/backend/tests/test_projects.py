"""BOQ projects: independent projects, pause/resume at checkpoints, save and resume, revisions
with carry-over, version comparison, isolation, concurrency and the dashboard contract."""
import io
import threading
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from tests.conftest import signed_in
from tests.test_api_flow import wait

HEADER = ("Sl. No.", "Description of Work", "Unit", "Qty", "Rate", "Amount")
V1 = [
    ("A", "HVAC WORKS", None, None, None),
    ("1", "Supply of VRV indoor One way Cassette units of the following capacities including all accessories", None, None, None),
    ("1.1", "2.01 TR FXKQ63ARV16", "Nos", 2, 85000),
    ("1.2", "1.59 TR FXKQ50ARV16", "Nos", 3, 76000),
    ("2", "Supply of VRV outdoor units", None, None, None),
    ("2.1", "38 HP RXQ38BRY16", "Set", 1, 950000),
]
# Version 2: 1.1 quantity changed, 1.2 text changed, 2.1 unchanged, 2.2 added.
V2 = [
    V1[0], V1[1],
    ("1.1", "2.01 TR FXKQ63ARV16", "Nos", 4, 85000),
    ("1.2", "1.59 TR FXKQ50ARV16 with wired remote controller", "Nos", 3, 76000),
    V1[4], V1[5],
    ("2.2", "40 HP RXQ40BRY16", "Set", 1, 990000),
]


def workbook(rows) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Price Schedule"
    ws["A1"] = "ABC Hospital, Pune"
    for i, h in enumerate(HEADER, start=1):
        ws.cell(3, i, h)
    for r, (sl, desc, unit, qty, rate) in enumerate(rows, start=4):
        for c, v in enumerate((sl, desc, unit, qty, rate), start=1):
            ws.cell(r, c, v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class Gate:
    """Holds the matching of chosen runs' lines until released, and counts every match by run."""

    def __init__(self):
        self.held: set[int] = set()
        self.fail: set[int] = set()
        self.sem: dict[int, threading.Semaphore] = {}
        self.calls: dict[int, int] = {}
        self.lock = threading.Lock()

    @staticmethod
    def job_of_thread() -> int | None:
        name = threading.current_thread().name  # "job<id>-line_<n>"
        return int(name[3:name.index("-")]) if name.startswith("job") and "-" in name else None

    def hold(self, jid):
        self.held.add(jid)
        self.sem.setdefault(jid, threading.Semaphore(0))

    def release(self, jid, n=1):
        for _ in range(n):
            self.sem[jid].release()

    def open(self, jid):
        self.held.discard(jid)
        self.release(jid, 1000)


@pytest.fixture
def gate(monkeypatch):
    from app.services.ai_matching.engine import MatchingEngine
    g = Gate()
    original = MatchingEngine.match_line

    def match_line(self, line):
        jid = g.job_of_thread()
        if jid is not None:
            with g.lock:
                g.calls[jid] = g.calls.get(jid, 0) + 1
            if jid in g.fail:
                raise RuntimeError("Simulated provider failure")
            if jid in g.held:
                assert g.sem[jid].acquire(timeout=30), "gate never released"
        return original(self, line)

    monkeypatch.setattr(MatchingEngine, "match_line", match_line)
    return g


@pytest.fixture(scope="module")
def admin():
    from app.main import app
    return signed_in(TestClient(app), "proj-admin", "admin")


@pytest.fixture(scope="module")
def master(admin, sample_master):
    m = admin.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
    wait(lambda: next(x for x in admin.get("/api/uploads/item-master").json() if x["id"] == m["id"]),
         lambda r: r["status"] == "ready")
    return m["id"]


def user(name, role="boq_user"):
    from app.main import app
    return signed_in(TestClient(app), name, role)


def new_project(c, name, content, filename="boq.xlsx", client=""):
    r = c.post("/api/projects", data={"name": name, "client_name": client, "project_type": "MEP"}, files={"file": (filename, content)})
    assert r.status_code == 201, r.text
    return r.json()


def start(c, p, master, types=("Highside Supply", "Highside Installation")):
    r = c.post("/api/jobs", json={"boq_upload_id": p["current_upload_id"], "item_master_upload_id": master,
                                  "cost_sheet_types": list(types)})
    assert r.status_code == 200, r.text
    return r.json()


def job(c, jid):
    return c.get(f"/api/jobs/{jid}").json()


def finished(c, jid, states=("completed", "failed", "paused")):
    return wait(lambda: job(c, jid), lambda r: r["status"] in states)


def descs(c, jid):
    return c.get(f"/api/jobs/{jid}/descriptions").json()


def matched(c, jid):
    return [d for d in descs(c, jid) if d["status"] not in ("skipped", "mapped", "incomplete")]


def project(c, pid):
    return c.get(f"/api/projects/{pid}").json()


# ---- creating projects ----
def test_create_projects_and_draft(admin):
    a = new_project(admin, "Hospital Block A", workbook(V1), client="ABC Hospital")
    b = new_project(admin, "", workbook(V1), filename="Mall_Tower.xlsx")
    draft = admin.post("/api/projects", data={"name": "Tender later"}).json()
    assert a["status"] == "uploaded" and a["client_name"] == "ABC Hospital" and a["current_version"]["version"] == 1
    assert b["name"] == "Mall Tower"  # from the file name
    assert draft["status"] == "draft" and draft["current_version"] is None
    assert len({a["id"], b["id"], draft["id"]}) == 3
    assert a["current_upload_id"] != b["current_upload_id"]


def test_every_plain_upload_is_its_own_project(admin):
    r1 = admin.post("/api/uploads/boq", files={"file": ("x.xlsx", workbook(V1))}, data={"project_type": "HVAC"}).json()
    r2 = admin.post("/api/uploads/boq", files={"file": ("x.xlsx", workbook(V1))}, data={"project_type": "HVAC"}).json()
    assert r1["project_id"] and r2["project_id"] and r1["project_id"] != r2["project_id"]


# ---- the save / pause / switch / resume scenario ----
def test_pause_switch_resume_keeps_everything(admin, master, gate, sample_boq):
    from app.services import jobs
    a = new_project(admin, "Project A", sample_boq.read_bytes(), "sample_boq.xlsm")
    ja = start(admin, a, master)
    gate.hold(ja["id"])
    gate.release(ja["id"], 3)
    wait(lambda: len(matched(admin, ja["id"])), lambda n: n >= 3)
    assert project(admin, a["id"])["status"] == "processing"

    # Review some suggestions while mapping is still going.
    first = next(d for d in matched(admin, ja["id"]) if d["mappings"])
    assert admin.post(f"/api/mappings/{first['mappings'][0]['id']}/approve").status_code == 200
    manual_line = next(d for d in matched(admin, ja["id"]) if d["id"] != first["id"])
    assert admin.post(f"/api/descriptions/{manual_line['id']}/flag", json={"flagged": True, "note": "check site"}).status_code == 200

    # Pause: no new lines start; the line being matched finishes and is saved.
    p = admin.post(f"/api/projects/{a['id']}/pause").json()
    assert p["paused"] and p["current_job"]["status"] == "pausing"
    gate.release(ja["id"], 1)  # the line already being matched finishes and is kept
    paused = finished(admin, ja["id"])
    assert paused["status"] == "paused"
    wait(lambda: jobs.busy(ja["id"]), lambda b: not b)
    kept = len(matched(admin, ja["id"]))
    assert kept == 4 and gate.calls[ja["id"]] == 4
    assert project(admin, a["id"])["status"] == "paused"
    calls_at_pause = gate.calls[ja["id"]]
    time.sleep(0.5)
    assert gate.calls[ja["id"]] == calls_at_pause  # nothing more is scheduled while paused

    # A paused project refuses changes (backend enforced, not just the page).
    other = next(d for d in matched(admin, ja["id"]) if d["mappings"] and d["id"] != first["id"])
    r = admin.post(f"/api/mappings/{other['mappings'][0]['id']}/approve")
    assert r.status_code == 409 and "paused" in r.json()["detail"]

    # Work on Project B meanwhile.
    b = new_project(admin, "Project B", workbook(V1))
    jb = start(admin, b, master)
    assert finished(admin, jb["id"])["status"] == "completed"
    assert all(d["job_id"] == jb["id"] for d in descs(admin, jb["id"]))

    # "Refresh the browser": everything is read back from the server.
    again = project(admin, a["id"])
    assert again["status"] == "paused" and again["current_job"]["processed"] == paused["processed"]

    # Resume A: only the lines without a result are matched; earlier decisions are intact.
    gate.open(ja["id"])
    r = admin.post(f"/api/projects/{a['id']}/resume")
    assert r.status_code == 200
    done = finished(admin, ja["id"], ("completed", "failed"))
    assert done["status"] == "completed" and done["summary"]["resumed"] == 1
    lines = matched(admin, ja["id"])
    eligible = done["summary"]["eligibility"]["eligible"]
    went_to_engine = [d for d in descs(admin, ja["id"]) if d["status"] not in ("mapped", "incomplete")]
    assert len(went_to_engine) == eligible
    assert gate.calls[ja["id"]] == eligible  # each line matched exactly once, across the pause
    rows = [d["row_number"] for d in descs(admin, ja["id"])]
    assert len(rows) == len(set(rows)) == done["total"]
    approved = next(d for d in lines if d["id"] == first["id"])
    assert approved["mappings"][0]["status"] == "approved"
    assert next(d for d in lines if d["id"] == manual_line["id"])["flagged"]
    final = project(admin, a["id"])
    assert final["status"] == "under_review" and not final["paused"]


def test_pause_during_review_stage_and_resume(admin, master):
    p = new_project(admin, "Review pause", workbook(V1))
    j = start(admin, p, master)
    finished(admin, j["id"])
    assert project(admin, p["id"])["status"] == "in_progress"
    admin.post(f"/api/projects/{p['id']}/pause")
    assert project(admin, p["id"])["status"] == "paused"
    line = next(d for d in matched(admin, j["id"]) if d["mappings"])
    assert admin.post(f"/api/mappings/{line['mappings'][0]['id']}/approve").status_code == 409
    admin.post(f"/api/projects/{p['id']}/resume")
    assert admin.post(f"/api/mappings/{line['mappings'][0]['id']}/approve").status_code == 200
    assert project(admin, p["id"])["status"] == "under_review"


def test_server_restart_leaves_run_resumable(admin, master, gate, sample_boq):
    from app.services import jobs
    p = new_project(admin, "Restart", sample_boq.read_bytes(), "sample_boq.xlsm")
    j = start(admin, p, master)
    gate.hold(j["id"])
    gate.release(j["id"], 2)
    wait(lambda: len(matched(admin, j["id"])), lambda n: n >= 2)
    # The process "stops": recover_interrupted runs at the next start.
    assert jobs.recover_interrupted() >= 1
    # In this test the "stopped" worker is still alive: it must stop by itself, keep what it
    # finished, leave the recovered status alone, and block a resume until it is gone.
    assert admin.post(f"/api/projects/{p['id']}/resume").status_code == 409
    gate.release(j["id"], 1)
    wait(lambda: jobs.busy(j["id"]), lambda b: not b)
    after = job(admin, j["id"])
    assert after["status"] == "paused" and "server restart" in after["error"]
    assert project(admin, p["id"])["status"] == "paused"
    gate.open(j["id"])
    admin.post(f"/api/projects/{p['id']}/resume")
    done = finished(admin, j["id"], ("completed", "failed"))
    assert done["status"] == "completed"
    rows = [d["row_number"] for d in descs(admin, j["id"])]
    assert len(rows) == len(set(rows)) == done["total"]


# ---- concurrency and failures ----
def test_projects_process_side_by_side_and_one_failure_stays_local(admin, master, gate):
    c = new_project(admin, "Concurrent C", workbook(V1))
    d = new_project(admin, "Concurrent D", workbook(V1))
    jc, jd = start(admin, c, master), start(admin, d, master)
    gate.hold(jc["id"])
    gate.hold(jd["id"])
    # Both runs are going at the same time (MAX_CONCURRENT_JOBS defaults to 2).
    wait(lambda: (job(admin, jc["id"])["status"], job(admin, jd["id"])["status"]),
         lambda s: s == ("running", "running"))
    # No second run of the same project while one is active.
    dup = admin.post("/api/jobs", json={"boq_upload_id": c["current_upload_id"], "item_master_upload_id": master,
                                        "cost_sheet_types": ["Highside Supply"]})
    assert dup.status_code == 409
    gate.fail.add(jc["id"])
    gate.open(jc["id"])
    gate.open(jd["id"])
    assert finished(admin, jc["id"])["status"] == "failed"
    assert finished(admin, jd["id"])["status"] == "completed"
    assert project(admin, c["id"])["status"] == "failed"
    assert project(admin, d["id"])["status"] == "in_progress"
    # Retry the failed one: it continues and completes.
    gate.fail.discard(jc["id"])
    assert admin.post(f"/api/projects/{c['id']}/resume").status_code == 200
    assert finished(admin, jc["id"], ("completed", "failed"))["status"] == "completed"


# ---- status through the workflow ----
def test_status_follows_the_workflow(admin, master):
    p = new_project(admin, "Status flow", workbook(V1))
    assert p["status"] == "uploaded" and p["progress"] == 0
    j = start(admin, p, master)
    finished(admin, j["id"])
    st = project(admin, p["id"])
    assert st["status"] == "in_progress" and st["progress"] == 0
    live = [m for d in matched(admin, j["id"]) for m in d["mappings"] if m["status"] != "incorrect"]
    admin.post(f"/api/mappings/{live[0]['id']}/approve")
    st = project(admin, p["id"])
    assert st["status"] == "under_review" and 0 < st["progress"] < 100
    for m in live[1:]:
        admin.post(f"/api/mappings/{m['id']}/approve")
    assert project(admin, p["id"])["status"] == "approved"
    assert admin.post(f"/api/jobs/{j['id']}/export").json()["status"] == "verified"
    st = project(admin, p["id"])
    assert st["status"] == "completed" and st["progress"] == 100
    admin.post(f"/api/mappings/{live[0]['id']}/incorrect", json={"note": ""})
    assert project(admin, p["id"])["status"] != "completed"  # changed after the export
    hist = admin.get(f"/api/projects/{p['id']}/history").json()
    seen = [h["to"] for h in reversed(hist)]
    for s in ("draft", "uploaded", "processing", "in_progress", "under_review", "approved", "completed"):
        assert s in seen, (s, seen)


# ---- updating a project ----
def test_edit_line_and_rerun_selected(admin, master):
    p = new_project(admin, "Edits", workbook(V1))
    j = start(admin, p, master)
    finished(admin, j["id"])
    line = next(d for d in matched(admin, j["id"]) if "FXKQ50" in d["description"])
    r = admin.patch(f"/api/descriptions/{line['id']}", json={"quantity": 5, "description": "1.59 TR FXKQ50ARV16 cassette"})
    assert r.status_code == 200
    body = r.json()
    assert body["quantity"] == 5 and body["edits"]["original"]["quantity"] == 3
    assert body["edits"]["original"]["description"] == "1.59 TR FXKQ50ARV16"
    keep = next(d for d in matched(admin, j["id"]) if "FXKQ63" in d["description"])
    approved_id = keep["mappings"][0]["id"]
    admin.post(f"/api/mappings/{approved_id}/approve")
    r = admin.post(f"/api/jobs/{j['id']}/rerun", json={"description_ids": [line["id"], keep["id"]]})
    assert r.status_code == 200 and r.json()["status"] == "running"
    done = finished(admin, j["id"], ("completed", "failed"))
    assert done["summary"]["rerun"]["done"] == 2
    again = next(d for d in descs(admin, j["id"]) if d["id"] == keep["id"])
    assert any(m["id"] == approved_id and m["status"] == "approved" for m in again["mappings"])
    actions = [a["action"] for a in admin.get(f"/api/jobs/{j['id']}/audit").json()]
    assert "edit_line" in actions and actions.count("regenerate") == 2


def test_revised_version_keeps_decisions_and_rematches_only_changes(admin, master, gate):
    original = workbook(V1)
    p = new_project(admin, "Revisions", original)
    j1 = start(admin, p, master)
    finished(admin, j1["id"])
    v1_lines = {d["unique_no"]: d for d in matched(admin, j1["id"])}
    approved_63 = v1_lines["1.1"]["mappings"][0]
    admin.post(f"/api/mappings/{approved_63['id']}/approve")
    outdoor = v1_lines["2.1"]
    removed = outdoor["mappings"][0] if outdoor["mappings"] else None
    if removed:
        admin.post(f"/api/mappings/{removed['id']}/incorrect", json={"note": "wrong"})
    v1_audit = admin.get(f"/api/jobs/{j1['id']}/audit").json()

    r = admin.post(f"/api/projects/{p['id']}/versions", files={"file": ("rev2.xlsx", workbook(V2))})
    assert r.status_code == 201, r.text
    rev = r.json()
    assert rev["current_version"]["version"] == 2 and rev["started_job_id"]
    assert rev["change_summary"]["counts"] == {"unchanged": 1, "quantity_changed": 1, "modified": 1, "added": 1, "removed": 0}
    j2 = finished(admin, rev["started_job_id"], ("completed", "failed"))
    assert j2["status"] == "completed" and j2["carried_from_job_id"] == j1["id"]
    assert j2["summary"]["revision"] == {"from_job": j1["id"], "carried_over": 2, "matched_again": 2}
    assert gate.calls.get(j2["id"], 0) == 2  # only the modified and the added line went to the engine

    v2 = {d["unique_no"]: d for d in matched(admin, j2["id"])}
    assert v2["1.1"]["carried_from_id"] == v1_lines["1.1"]["id"] and v2["1.1"]["quantity"] == 4
    assert v2["1.1"]["mappings"][0]["item_no"] == approved_63["item_no"]
    assert v2["1.1"]["mappings"][0]["status"] == "approved"
    assert any("Quantity changed" in n for n in v2["1.1"]["notes"])
    if removed:
        assert any(m["status"] == "incorrect" for m in v2["2.1"]["mappings"])  # the rejection is kept too
    assert v2["1.2"]["carried_from_id"] is None and v2["2.2"]["carried_from_id"] is None

    # The earlier version, its run and its review history stay as they were.
    assert admin.get(f"/api/jobs/{j1['id']}/audit").json() == v1_audit
    assert admin.get(f"/api/projects/{p['id']}/versions/1/file").content == original  # byte for byte
    versions = admin.get(f"/api/projects/{p['id']}/versions").json()
    assert [v["version"] for v in versions] == [2, 1] and versions[0]["current"]
    assert versions[1]["runs"][0]["id"] == j1["id"]
    cmp = admin.get(f"/api/projects/{p['id']}/compare", params={"from_version": 1, "to_version": 2}).json()
    kinds = {i["change"]: i for i in cmp["items"]}
    assert kinds["modified"]["new"]["description"].endswith("wired remote controller")
    assert kinds["quantity_changed"]["old"]["quantity"] == 2 and kinds["quantity_changed"]["new"]["quantity"] == 4
    assert kinds["added"]["new"]["unique_no"] == "2.2"

    # A run on an old version is refused; the current one is used.
    old = admin.post("/api/jobs", json={"boq_upload_id": p["current_upload_id"], "item_master_upload_id": master,
                                        "cost_sheet_types": ["Highside Supply", "Highside Installation"]})
    assert old.status_code == 409 and "current BOQ version" in old.json()["detail"]

    # The export is built from version 2's own workbook.
    line = next(d for d in matched(admin, j2["id"]) if d["unique_no"] == "2.2")
    if line["mappings"]:
        admin.post(f"/api/mappings/{line['mappings'][0]['id']}/approve")
    rec = admin.post(f"/api/jobs/{j2['id']}/export").json()
    assert rec["status"] == "verified", rec["verification"]
    out = openpyxl.load_workbook(io.BytesIO(admin.get(f"/api/exports/{rec['id']}/download/boq").content))
    texts = [str(c.value) for row in out["Price Schedule"].iter_rows() for c in row if c.value]
    assert any("RXQ40BRY16" in t for t in texts) and any("wired remote controller" in t for t in texts)


def test_revision_while_running_is_refused(admin, master, gate):
    p = new_project(admin, "Busy", workbook(V1))
    j = start(admin, p, master)
    gate.hold(j["id"])
    wait(lambda: job(admin, j["id"])["status"], lambda s: s == "running")
    r = admin.post(f"/api/projects/{p['id']}/versions", files={"file": ("rev.xlsx", workbook(V2))})
    assert r.status_code == 409
    gate.open(j["id"])
    finished(admin, j["id"])


# ---- isolation and permissions ----
def test_project_isolation_and_assignment(admin, master):
    owner = user("proj-owner")
    stranger = user("proj-stranger")
    p = new_project(owner, "Owner's BOQ", workbook(V1))
    j = start(owner, p, master)
    finished(owner, j["id"])
    assert stranger.get(f"/api/projects/{p['id']}").status_code == 404
    for path in (f"/api/projects/{p['id']}/versions", f"/api/projects/{p['id']}/versions/1/file",
                 f"/api/projects/{p['id']}/compare", f"/api/projects/{p['id']}/history"):
        assert stranger.get(path).status_code == 404, path
    for path in (f"/api/projects/{p['id']}/pause", f"/api/projects/{p['id']}/resume", f"/api/projects/{p['id']}/archive"):
        assert stranger.post(path).status_code == 404, path
    assert stranger.post(f"/api/projects/{p['id']}/versions", files={"file": ("x.xlsx", workbook(V2))}).status_code == 404
    assert all(x["id"] != p["id"] for x in stranger.get("/api/projects").json()["items"])
    assert stranger.get("/api/jobs", params={"project_id": p["id"]}).json() == []
    # Other projects' mappings never show up in this project's run.
    mine = new_project(stranger, "Stranger's BOQ", workbook(V1))
    assert stranger.get("/api/jobs", params={"project_id": mine["id"]}).json() == []

    sid = next(u["id"] for u in admin.get("/api/users").json() if u["username"] == "proj-stranger")
    assert admin.post(f"/api/projects/{p['id']}/members", json={"user_id": sid}).status_code == 201
    shared = stranger.get("/api/projects").json()["items"]
    entry = next(x for x in shared if x["id"] == p["id"])
    assert stranger.get(f"/api/jobs/{j['id']}").status_code == 200
    # Assigned BOQ User can work but not rename or archive someone else's project.
    assert stranger.patch(f"/api/projects/{p['id']}", json={"name": "Mine now"}).status_code == 403
    assert stranger.post(f"/api/projects/{p['id']}/archive").status_code == 403
    assert owner.patch(f"/api/projects/{p['id']}", json={"name": "Renamed by owner"}).json()["name"] == "Renamed by owner"
    owners_view = owner.get("/api/projects").json()["items"]
    assert any(a["full_name"] for a in next(x for x in owners_view if x["id"] == p["id"])["assignees"])
    assert entry["name"]


def test_archive_and_restore(admin):
    p = new_project(admin, "To archive", workbook(V1))
    assert admin.post(f"/api/projects/{p['id']}/archive").json()["archived"]
    lst = admin.get("/api/projects").json()
    assert all(x["id"] != p["id"] for x in lst["items"])
    assert any(x["id"] == p["id"] for x in admin.get("/api/projects", params={"status": "archived"}).json()["items"])
    assert admin.post(f"/api/projects/{p['id']}/versions", files={"file": ("x.xlsx", workbook(V2))}).status_code == 409
    admin.post(f"/api/projects/{p['id']}/restore")
    assert any(x["id"] == p["id"] for x in admin.get("/api/projects").json()["items"])


# ---- dashboard contract ----
def test_dashboard_list_is_minimal_with_three_counts(admin):
    new_project(admin, "Searchable Tower", workbook(V1), client="Client X")
    data = admin.get("/api/projects").json()
    assert set(data["summary"]) >= {"total", "in_progress", "paused"}
    item = data["items"][0]
    # What a card shows, plus ids to open it. No creator, creation date or technical detail.
    assert set(item) == {"id", "name", "client_name", "project_type", "status", "progress", "updated_at", "archived", "assignees",
                         "current_upload_id", "current_job_id", "can_manage"}
    found = admin.get("/api/projects", params={"q": "searchable"}).json()["items"]
    assert [x["name"] for x in found] == ["Searchable Tower"]
    assert all(x["status"] == "uploaded" for x in admin.get("/api/projects", params={"status": "uploaded"}).json()["items"])
    # The detail view (workspace) keeps the rest.
    full = project(admin, found[0]["id"])
    assert full["created_by"] and full["created_at"] and full["version_count"] == 1


# ---- earlier data ----
def test_backfill_links_old_uploads_without_changing_them(admin):
    from sqlalchemy import select

    from app.database.session import SessionLocal
    from app.models.tables import BOQProject, BOQUpload, ProcessingHistory
    from app.services import projects
    with SessionLocal() as db:
        up = BOQUpload(filename="legacy.xlsx", stored_path="x", size_bytes=1, selected_sheet="S", sheets=[], has_macros=False)
        db.add(up)
        db.flush()
        run = ProcessingHistory(boq_upload_id=up.id, item_master_upload_id=1, sheet="S", config={}, status="completed",
                                total=0, processed=0)
        db.add(run)
        db.commit()
        uid, rid = up.id, run.id
    with SessionLocal() as db:
        assert projects.backfill(db) >= 1
        assert projects.backfill(db) == 0  # idempotent
        up = db.get(BOQUpload, uid)
        p = db.get(BOQProject, up.project_id)
        assert p.name == "legacy" and up.version == 1 and p.current_job_id == rid
        assert db.get(ProcessingHistory, rid).project_id == p.id
        assert up.filename == "legacy.xlsx" and up.stored_path == "x"
        assert db.scalar(select(BOQProject.status).where(BOQProject.id == p.id)) == "in_progress"


def test_identical_revision_rematches_only_unresolved_lines(admin, master, gate, sample_boq):
    """Re-uploading the same workbook keeps every mapped line's components and decisions, zero-quantity
    lines included. Only lines left unmatched or partly matched, and never reviewed, go to the engine again."""
    p = new_project(admin, "Same again", sample_boq.read_bytes(), "sample_boq.xlsm")
    j1 = finished(admin, start(admin, p, master)["id"])
    unresolved = [d for d in descs(admin, j1["id"]) if d["status"] in ("unmatched", "partial")]
    assert unresolved  # the sample BOQ has some, so the check below means something
    reviewed = unresolved[0]
    assert admin.post(f"/api/descriptions/{reviewed['id']}/flag", json={"note": "check"}).status_code == 200
    rev = admin.post(f"/api/projects/{p['id']}/versions", files={"file": ("again.xlsm", sample_boq.read_bytes())}).json()
    assert rev["change_summary"]["counts"]["unchanged"] == j1["total"]
    j2 = finished(admin, rev["started_job_id"], ("completed", "failed"))
    again = len(unresolved) - 1  # the reviewed one is kept
    assert j2["summary"]["revision"]["matched_again"] == again
    assert j2["summary"]["revision"]["carried_over"] == j1["summary"]["eligibility"]["eligible"] - again
    assert gate.calls.get(j2["id"], 0) == again


# ---- deleting a BOQ uploaded by mistake ----
def _rows(model, **where):
    from sqlalchemy import select
    from app.database.session import SessionLocal
    with SessionLocal() as db:
        stmt = select(model)
        for k, v in where.items():
            col = getattr(model, k)
            stmt = stmt.where(col.in_(v) if isinstance(v, (list, tuple, set)) else col == v)
        return db.scalars(stmt).all()


def test_delete_project_removes_everything(admin, master):
    from pathlib import Path
    from app.models.tables import (BOQDescription, BOQUpload, ExportRecord, KnowledgeParent, MappingApproval,
                                   ProcessingHistory)
    p = new_project(admin, "Wrong file", workbook(V1))
    j = start(admin, p, master)
    finished(admin, j["id"])
    live = [m for d in matched(admin, j["id"]) for m in d["mappings"] if m["status"] != "incorrect"]
    for m in live:
        admin.post(f"/api/mappings/{m['id']}/approve")
    export = admin.post(f"/api/jobs/{j['id']}/export").json()
    assert export["status"] == "verified"
    stored = Path(_rows(BOQUpload, id=p["current_upload_id"])[0].stored_path)
    export_file = Path(_rows(ExportRecord, id=export["id"])[0].boq_path)
    assert stored.exists() and export_file.exists()
    assert _rows(KnowledgeParent, source="feedback", job_id=j["id"])  # the approvals were learnt

    other = new_project(admin, "Keep me", workbook(V1))
    assert admin.delete(f"/api/projects/{p['id']}").json() == {"ok": True}

    assert admin.get(f"/api/projects/{p['id']}").status_code == 404
    assert all(x["id"] != p["id"] for x in admin.get("/api/projects").json()["items"])
    assert admin.get(f"/api/jobs/{j['id']}").status_code == 404
    assert not _rows(BOQUpload, id=p["current_upload_id"]) and not _rows(ProcessingHistory, id=j["id"])
    assert not _rows(BOQDescription, job_id=j["id"]) and not _rows(MappingApproval, job_id=j["id"])
    assert not _rows(ExportRecord, job_id=j["id"])
    assert not _rows(KnowledgeParent, source="feedback", job_id=j["id"])  # no longer teaches the matcher
    assert not stored.parent.exists() and not export_file.parent.exists()
    assert project(admin, other["id"])["name"] == "Keep me"  # other projects are untouched


def test_delete_project_permissions_and_running(admin, master, gate):
    owner = user("del-owner")
    helper = user("del-helper")
    p = new_project(owner, "Owner's upload", workbook(V1))
    assert helper.delete(f"/api/projects/{p['id']}").status_code == 404  # cannot even see it
    hid = next(u["id"] for u in admin.get("/api/users").json() if u["username"] == "del-helper")
    admin.post(f"/api/projects/{p['id']}/members", json={"user_id": hid})
    assert helper.delete(f"/api/projects/{p['id']}").status_code == 403  # assigned, but not the creator

    j = start(owner, p, master)
    gate.hold(j["id"])
    wait(lambda: job(owner, j["id"])["status"], lambda s: s == "running")
    r = owner.delete(f"/api/projects/{p['id']}")
    assert r.status_code == 409 and "running" in r.json()["detail"].lower()
    gate.open(j["id"])
    finished(owner, j["id"])
    assert owner.delete(f"/api/projects/{p['id']}").status_code == 200


def test_delete_latest_version_restores_previous(admin, master):
    from pathlib import Path
    from app.models.tables import BOQUpload, ProcessingHistory
    p = new_project(admin, "Revision mistake", workbook(V1))
    j1 = start(admin, p, master)
    finished(admin, j1["id"])
    first = next(m for d in matched(admin, j1["id"]) for m in d["mappings"] if m["status"] != "incorrect")
    admin.post(f"/api/mappings/{first['id']}/approve")
    assert admin.delete(f"/api/projects/{p['id']}/versions/latest").status_code == 409  # only version

    rev = admin.post(f"/api/projects/{p['id']}/versions", files={"file": ("wrong.xlsx", workbook(V2))})
    assert rev.status_code == 201, rev.text
    v2 = rev.json()["current_upload_id"]
    j2 = rev.json()["current_job"] or start(admin, project(admin, p["id"]), master)  # a revision run starts itself
    finished(admin, j2["id"])
    stored = Path(_rows(BOQUpload, id=v2)[0].stored_path)

    after = admin.delete(f"/api/projects/{p['id']}/versions/latest").json()
    assert after["current_version"]["version"] == 1 and after["version_count"] == 1
    assert after["current_job_id"] == j1["id"]
    assert not _rows(BOQUpload, id=v2) and not _rows(ProcessingHistory, id=j2["id"]) and not stored.parent.exists()
    kept = next(m for d in matched(admin, j1["id"]) for m in d["mappings"] if m["id"] == first["id"])
    assert kept["status"] == "approved"  # version 1's review is untouched
    assert any("Version 2 deleted" in (h["note"] or "") for h in admin.get(f"/api/projects/{p['id']}/history").json())
