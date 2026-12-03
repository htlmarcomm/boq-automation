"""One Item Master for every BOQ: uploaded once, never stored twice, older unused copies removed."""
import io
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client():
    from app.main import app
    from tests.conftest import signed_in
    with TestClient(app) as c:
        yield signed_in(c)


def wait_ready(client, uid, timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        rows = {r["id"]: r for r in client.get("/api/uploads/item-master").json()}
        cur = client.get("/api/item-master/current").json()
        if (cur or {}).get("id") == uid and uid not in {r["id"] for r in rows.values() if r["status"] == "processing"}:
            return cur
        time.sleep(0.3)
    raise AssertionError("Item Master was not read in time")


def counts():
    from sqlalchemy import func, select

    from app.database.session import SessionLocal
    from app.models.tables import ItemMasterComponent, ItemMasterUpload
    with SessionLocal() as db:
        return (db.scalar(select(func.count(ItemMasterUpload.id))),
                db.scalar(select(func.count(ItemMasterComponent.id))))


def changed_copy(sample_master) -> bytes:
    """The same Item Master with one description edited: a new version of the file."""
    wb = openpyxl.load_workbook(sample_master)
    ws = wb.active
    ws.cell(2, 2).value = f"{ws.cell(2, 2).value} (rev)"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_same_file_is_stored_once_and_is_current(client, sample_master):
    first = client.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
    wait_ready(client, first["id"])
    before = counts()
    again = client.post("/api/uploads/item-master", files={"file": ("copy.xlsx", sample_master.read_bytes())}).json()
    assert again["duplicate"] and again["id"] == first["id"]
    assert counts() == before  # no new upload row, no new records
    assert client.get("/api/item-master/current").json()["id"] == first["id"]


def test_run_without_choosing_uses_the_current_item_master(client, sample_boq):
    cur = client.get("/api/item-master/current").json()
    b = client.post("/api/uploads/boq", files={"file": ("sample_boq.xlsm", sample_boq.read_bytes())}, data={"project_type": "HVAC"}).json()
    j = client.post("/api/jobs", json={"boq_upload_id": b["id"], "cost_sheet_types": ["Highside Supply"]})
    assert j.status_code == 200, j.text
    assert j.json()["item_master_upload_id"] == cur["id"]


def test_new_version_replaces_it_and_unused_copies_go(client, sample_master):
    used = client.get("/api/item-master/current").json()  # the previous test made a run with it
    r = client.post("/api/uploads/item-master", files={"file": ("m2.xlsx", changed_copy(sample_master))}).json()
    assert not r["duplicate"]
    cur = wait_ready(client, r["id"])
    assert cur["id"] == r["id"] and cur["is_current"]
    listed = client.get("/api/uploads/item-master").json()
    assert [x["id"] for x in listed] == [r["id"]]  # only the one in use is offered
    # The old one is kept because a run was made with it, so there is nothing to clean up.
    unused = client.get("/api/item-master/unused").json()
    assert used["id"] not in [u["id"] for u in unused["uploads"]]


def test_cleanup_removes_only_unused_uploads(client, sample_master):
    from app.database.session import SessionLocal
    from app.models.tables import ItemMasterUpload
    with SessionLocal() as db:  # an old stray copy that nothing uses (as older databases have)
        stray = ItemMasterUpload(filename="old.xlsx", stored_path="missing/old.xlsx", size_bytes=1, status="ready",
                                 record_count=0, sha256="x" * 64)
        db.add(stray)
        db.commit()
        stray_id = stray.id
    cur = client.get("/api/item-master/current").json()
    unused = client.get("/api/item-master/unused").json()
    assert stray_id in [u["id"] for u in unused["uploads"]] and cur["id"] not in [u["id"] for u in unused["uploads"]]
    done = client.post("/api/item-master/cleanup").json()
    assert stray_id in [u["id"] for u in done["uploads"]]
    assert client.get("/api/item-master/unused").json()["uploads"] == []
    assert client.get("/api/item-master/current").json()["id"] == cur["id"]
