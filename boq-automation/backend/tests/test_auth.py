"""Authentication, sessions, role-based access and project isolation through the HTTP API."""
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

from tests.conftest import TEST_PASSWORD, make_user, signed_in
from tests.test_api_flow import wait

NEW_PASSWORD = "Another-pass-77"


@pytest.fixture(autouse=True)
def _fresh_limits():
    from app.core.rate_limit import login_limiter
    login_limiter.reset()
    yield
    login_limiter.reset()


def new_client():
    from app.main import app
    return TestClient(app)


def login(c, ident, password=TEST_PASSWORD, remember=False):
    return c.post("/api/auth/login", json={"identifier": ident, "password": password, "remember": remember})


def bearer(c, token):
    c.headers["Authorization"] = f"Bearer {token}"
    return c


# ---- sign in ----
def test_login_with_username_or_email_returns_token_and_cookie():
    make_user("alice", "boq_user")
    for ident in ("alice", "ALICE@example.com"):
        c = new_client()
        r = login(c, ident)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["token_type"] == "bearer" and body["expires_in"] > 0
        assert body["user"]["username"] == "alice" and body["user"]["role"] == "boq_user"
        assert "password_hash" not in body["user"]
        cookie = r.headers["set-cookie"].lower()
        assert "boq_refresh=" in cookie and "httponly" in cookie and "path=/api/auth" in cookie
        assert "samesite=strict" in cookie
        assert "max-age" not in cookie  # browser-session cookie unless "keep me signed in"
        me = bearer(c, body["access_token"]).get("/api/auth/me")
        assert me.status_code == 200 and me.json()["email"] == "alice@example.com"


def test_remember_me_sets_persistent_cookie_and_records_last_login():
    make_user("remy", "boq_user")
    c = new_client()
    r = login(c, "remy", remember=True)
    assert "max-age" in r.headers["set-cookie"].lower()
    assert r.json()["user"]["last_login_at"] is not None


def test_password_is_hashed_with_argon2():
    from sqlalchemy import select

    from app.database.session import SessionLocal
    from app.models.tables import User
    make_user("hashy", "boq_user")
    with SessionLocal() as db:
        h = db.scalar(select(User).where(User.name == "hashy")).password_hash
    assert h.startswith("$argon2id$") and TEST_PASSWORD not in h


@pytest.mark.parametrize("ident,password", [("alice", "wrong-password-1"), ("nobody", TEST_PASSWORD), ("", "x")])
def test_invalid_login_is_refused_without_revealing_which_part(ident, password):
    make_user("alice", "boq_user")
    r = login(new_client(), ident, password)
    assert r.status_code in (401, 422)
    if r.status_code == 401:
        assert r.json()["detail"] == "Incorrect email/username or password"
        assert r.headers["x-auth-error"] == "invalid_credentials"
        assert "set-cookie" not in r.headers


def test_login_is_rate_limited_per_account():
    from app.core.config import get_settings
    make_user("target", "boq_user")
    c = new_client()
    for _ in range(get_settings().login_max_attempts):
        assert login(c, "target", "wrong-password-1").status_code == 401
    r = login(c, "target")  # even the right password is refused while locked
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    make_user("bystander", "boq_user")
    assert login(c, "bystander").status_code == 200  # other accounts unaffected below the address limit


def test_disabled_user_cannot_sign_in_and_is_signed_out():
    make_user("dora", "boq_user")
    c = new_client()
    token = login(c, "dora").json()["access_token"]
    admin = signed_in(new_client())
    uid = next(u["id"] for u in admin.get("/api/users").json() if u["username"] == "dora")
    assert admin.patch(f"/api/users/{uid}", json={"status": "disabled"}).status_code == 200
    # Existing access token stops working at once, refresh fails, new sign-in refused.
    r = bearer(c, token).get("/api/auth/me")
    assert r.status_code == 401 and r.headers["x-auth-error"] in ("session_revoked", "account_disabled")
    assert c.post("/api/auth/refresh").status_code == 401
    r = login(new_client(), "dora")
    assert r.status_code == 403 and "disabled" in r.json()["detail"]
    admin.patch(f"/api/users/{uid}", json={"status": "active"})
    assert login(new_client(), "dora").status_code == 200


# ---- tokens ----
def _token(**overrides):
    from app.core.config import get_settings
    from app.core.security import _secret
    cfg = get_settings()
    at = datetime.now(timezone.utc)
    claims = {"sub": "1", "sid": 1, "type": "access", "iss": cfg.jwt_issuer, "iat": at, "exp": at + timedelta(minutes=5)}
    claims.update(overrides)
    return jwt.encode(claims, _secret(), algorithm=cfg.jwt_algorithm)


def test_expired_access_token_is_rejected_with_reason():
    make_user("eve", "boq_user")
    c = new_client()
    real = jwt.decode(login(c, "eve").json()["access_token"], options={"verify_signature": False})
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    expired = _token(sub=real["sub"], sid=real["sid"], iat=past - timedelta(minutes=15), exp=past)
    r = bearer(c, expired).get("/api/auth/me")
    assert r.status_code == 401 and r.headers["x-auth-error"] == "token_expired"
    assert r.headers["www-authenticate"] == "Bearer"
    # The refresh cookie still restores the session.
    r = c.post("/api/auth/refresh")
    assert r.status_code == 200
    assert bearer(c, r.json()["access_token"]).get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("bad", ["not-a-jwt", "Bearer", "", "forged"])
def test_invalid_or_forged_tokens_are_rejected(bad):
    c = new_client()
    if bad == "forged":
        bad = jwt.encode({"sub": "1", "sid": 1, "type": "access", "iss": "boq-automation",
                          "iat": datetime.now(timezone.utc), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                         "attacker-key-that-is-long-enough-123456", algorithm="HS256")
    r = bearer(c, bad).get("/api/jobs")
    assert r.status_code == 401
    assert r.headers["x-auth-error"] in ("invalid_token", "not_authenticated")


def test_unsigned_alg_none_token_is_rejected():
    tok = jwt.encode({"sub": "1", "sid": 1, "type": "access"}, key=None, algorithm="none") \
        if "none" in jwt.algorithms.get_default_algorithms() else "eyJhbGciOiJub25lIn0.eyJzdWIiOiIxIn0."
    assert bearer(new_client(), tok).get("/api/jobs").status_code == 401


def test_refresh_rotates_token_and_detects_reuse():
    make_user("rory", "boq_user")
    c = new_client()
    login(c, "rory")
    first = c.cookies.get("boq_refresh")
    r = c.post("/api/auth/refresh")
    assert r.status_code == 200 and r.json()["access_token"]
    second = c.cookies.get("boq_refresh")
    assert second and second != first
    # Within the grace period a second tab presenting the replaced token still gets an access token.
    other = new_client()
    other.cookies.set("boq_refresh", first, path="/api/auth")
    assert other.post("/api/auth/refresh").status_code == 200

    # After the grace period an old token means a stolen copy: the whole session is ended.
    from sqlalchemy import update

    from app.database.session import SessionLocal
    from app.models.tables import AuthSession
    from app.services.auth import ROTATION_GRACE_SECONDS, hash_token
    with SessionLocal() as db:
        db.execute(update(AuthSession).where(AuthSession.token_hash == hash_token(second)).values(
            last_used_at=datetime.now(timezone.utc) - timedelta(seconds=ROTATION_GRACE_SECONDS + 5)))
        db.commit()
    thief = new_client()
    thief.cookies.set("boq_refresh", first, path="/api/auth")
    r = thief.post("/api/auth/refresh")
    assert r.status_code == 401 and r.headers["x-auth-error"] == "session_revoked"
    assert c.post("/api/auth/refresh").status_code == 401  # the legitimate holder is signed out too


def test_refresh_without_cookie_or_with_garbage_fails():
    assert new_client().post("/api/auth/refresh").status_code == 401
    c = new_client()
    c.cookies.set("boq_refresh", "garbage", path="/api/auth")
    r = c.post("/api/auth/refresh")
    assert r.status_code == 401 and r.headers["x-auth-error"] == "invalid_token"


def test_expired_refresh_session_cannot_be_used():
    from sqlalchemy import update

    from app.database.session import SessionLocal
    from app.models.tables import AuthSession
    from app.services.auth import hash_token
    make_user("old", "boq_user")
    c = new_client()
    login(c, "old")
    with SessionLocal() as db:
        db.execute(update(AuthSession).where(AuthSession.token_hash == hash_token(c.cookies.get("boq_refresh")))
                   .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        db.commit()
    r = c.post("/api/auth/refresh")
    assert r.status_code == 401 and r.headers["x-auth-error"] == "token_expired"


def test_logout_revokes_refresh_and_access_tokens():
    make_user("lou", "boq_user")
    c = new_client()
    token = login(c, "lou").json()["access_token"]
    refresh_token = c.cookies.get("boq_refresh")
    r = c.post("/api/auth/logout")
    assert r.status_code == 200 and "boq_refresh=" in r.headers["set-cookie"]
    assert bearer(c, token).get("/api/auth/me").status_code == 401
    replay = new_client()
    replay.cookies.set("boq_refresh", refresh_token, path="/api/auth")
    assert replay.post("/api/auth/refresh").status_code == 401


def test_logout_all_ends_every_device():
    make_user("multi", "boq_user")
    a, b = new_client(), new_client()
    ta = login(a, "multi").json()["access_token"]
    tb = login(b, "multi").json()["access_token"]
    assert bearer(a, ta).post("/api/auth/logout-all").json()["sessions_ended"] >= 2
    assert bearer(b, tb).get("/api/auth/me").status_code == 401
    assert b.post("/api/auth/refresh").status_code == 401


def test_change_password_requires_current_and_signs_out_other_devices():
    make_user("pat", "boq_user")
    a, b = new_client(), new_client()
    ta = login(a, "pat").json()["access_token"]
    tb = login(b, "pat").json()["access_token"]
    bearer(a, ta)
    assert a.post("/api/auth/change-password", json={"current_password": "nope-nope-1",
                                                      "new_password": NEW_PASSWORD}).status_code == 400
    assert a.post("/api/auth/change-password", json={"current_password": TEST_PASSWORD,
                                                      "new_password": "short"}).status_code == 422
    r = a.post("/api/auth/change-password", json={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD})
    assert r.status_code == 200
    assert a.get("/api/auth/me").status_code == 200  # this device stays signed in
    assert bearer(b, tb).get("/api/auth/me").status_code == 401
    assert login(new_client(), "pat").status_code == 401
    assert login(new_client(), "pat", NEW_PASSWORD).status_code == 200


# ---- no public registration; admin-managed accounts ----
@pytest.mark.parametrize("path", ["/api/auth/register", "/api/auth/signup", "/api/register", "/api/users/register"])
def test_there_is_no_public_registration(path):
    r = new_client().post(path, json={"username": "intruder", "email": "x@evil.com", "password": "Intruder-2026!"})
    assert r.status_code in (401, 404, 405)


def test_creating_users_requires_admin():
    body = {"username": "sneaky", "full_name": "Sneaky", "email": "sneaky@example.com", "role": "admin",
            "password": "Sneaky-pass-2026"}
    assert new_client().post("/api/users", json=body).status_code == 401
    for role in ("boq_user",):
        c = signed_in(new_client(), f"not-admin-{role}", role)
        assert c.post("/api/users", json=body).status_code == 403
        assert c.get("/api/users").status_code == 403
    assert login(new_client(), "sneaky", "Sneaky-pass-2026").status_code == 401


def test_admin_creates_user_who_must_change_password(monkeypatch):
    admin = signed_in(new_client())
    body = {"username": "newbie", "full_name": "New Engineer", "email": "Newbie@Example.com", "role": "boq_user",
            "password": "Temporary-pass-1"}
    r = admin.post("/api/users", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["must_change_password"] and r.json()["email"] == "newbie@example.com"
    assert admin.post("/api/users", json=body).status_code == 409
    assert admin.post("/api/users", json={**body, "username": "x2", "role": "superuser"}).status_code == 422
    assert admin.post("/api/users", json={**body, "username": "x3", "email": "x3@example.com",
                                          "password": "short"}).status_code == 422
    r = login(new_client(), "newbie", "Temporary-pass-1")
    assert r.status_code == 200 and r.json()["user"]["must_change_password"]

    # Restricted to company domains when configured.
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "allowed_email_domains", "company.com")
    r = admin.post("/api/users", json={**body, "username": "outsider", "email": "outsider@gmail.com"})
    assert r.status_code == 422 and "company.com" in r.json()["detail"]
    assert admin.post("/api/users", json={**body, "username": "insider", "email": "insider@company.com"}).status_code == 201


def test_admin_cannot_lock_themselves_out():
    admin = signed_in(new_client(), "solo-admin", "admin")
    me = admin.get("/api/auth/me").json()
    assert admin.patch(f"/api/users/{me['id']}", json={"role": "boq_user"}).status_code == 409
    assert admin.patch(f"/api/users/{me['id']}", json={"status": "disabled"}).status_code == 409


def test_role_change_applies_immediately():
    make_user("promo", "boq_user")
    c = new_client()
    bearer(c, login(c, "promo").json()["access_token"])
    assert c.get("/api/users/directory").status_code == 403
    admin = signed_in(new_client())
    uid = next(u["id"] for u in admin.get("/api/users").json() if u["username"] == "promo")
    admin.patch(f"/api/users/{uid}", json={"role": "admin"})
    assert c.get("/api/users/directory").status_code == 200
    admin.patch(f"/api/users/{uid}", json={"role": "boq_user"})


def test_admin_password_reset_signs_user_out():
    make_user("forgetful", "boq_user")
    c = new_client()
    bearer(c, login(c, "forgetful").json()["access_token"])
    admin = signed_in(new_client())
    uid = next(u["id"] for u in admin.get("/api/users").json() if u["username"] == "forgetful")
    assert admin.post(f"/api/users/{uid}/reset-password", json={"password": "Reset-pass-2026"}).status_code == 200
    assert c.get("/api/auth/me").status_code == 401
    assert login(new_client(), "forgetful", "Reset-pass-2026").json()["user"]["must_change_password"]


# ---- every data endpoint needs a signed-in user ----
PROTECTED = [
    ("get", "/api/config/options"), ("get", "/api/dashboard"), ("get", "/api/progress"),
    ("get", "/api/uploads/boq"), ("post", "/api/uploads/boq"), ("get", "/api/uploads/boq/1/preview"),
    ("get", "/api/uploads/item-master"), ("post", "/api/uploads/item-master"), ("get", "/api/item-master/1/search"),
    ("get", "/api/jobs"), ("post", "/api/jobs"), ("get", "/api/jobs/1"), ("get", "/api/jobs/1/descriptions"),
    ("post", "/api/mappings/1/approve"), ("delete", "/api/mappings/1"), ("post", "/api/descriptions/1/mappings"),
    ("post", "/api/jobs/1/export"), ("get", "/api/exports"), ("get", "/api/exports/1/download/boq"),
    ("get", "/api/historical"), ("post", "/api/historical"), ("post", "/api/historical/scans"),
    ("delete", "/api/historical/1"), ("get", "/api/knowledge/stats"), ("get", "/api/knowledge/mappings"),
    ("get", "/api/knowledge/search?q=fan"), ("post", "/api/knowledge/index/rebuild"),
    ("get", "/api/users"), ("get", "/api/roles"), ("get", "/api/projects/1/members"), ("get", "/api/auth/me"),
]


@pytest.mark.parametrize("method,path", PROTECTED)
def test_direct_api_access_without_authentication_is_refused(method, path):
    r = getattr(new_client(), method)(path)
    assert r.status_code == 401, (path, r.status_code)
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["detail"] == "Sign in to continue"


def test_health_stays_public():
    assert new_client().get("/health").status_code == 200


# ---- roles ----
@pytest.mark.parametrize("role,path,method,allowed", [
    ("boq_user", "/api/historical", "get", False),
    ("boq_user", "/api/knowledge/stats", "get", False),
    ("boq_user", "/api/knowledge/index/rebuild", "post", False),
    ("boq_user", "/api/historical/reprocess-all", "post", False),
    ("boq_user", "/api/users/directory", "get", False),
    ("boq_user", "/api/uploads/item-master", "get", True),
    ("admin", "/api/knowledge/stats", "get", True),
    ("boq_user", "/api/historical/retry-failed", "post", False),
    ("boq_user", "/api/users", "get", False),
    ("boq_manager", "/api/uploads/item-master", "get", False),  # removed role: no access at all
    ("admin", "/api/historical/retry-failed", "post", True),
    ("admin", "/api/users", "get", True),
])
def test_role_permissions(role, path, method, allowed):
    c = signed_in(new_client(), f"r-{role}", role)
    r = getattr(c, method)(path)
    assert (r.status_code != 403) == allowed, (role, path, r.status_code)
    if not allowed:
        assert r.json()["detail"] == "You do not have permission to do this"


def test_item_master_upload_is_admin_only(sample_master):
    files = {"file": ("m.xlsx", sample_master.read_bytes())}
    for role in ("boq_user",):
        assert signed_in(new_client(), f"im-{role}", role).post("/api/uploads/item-master", files=files).status_code == 403


def test_upload_size_limit(monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "max_upload_mb", 0)
    c = signed_in(new_client(), "big", "boq_user")
    assert c.post("/api/uploads/boq", files={"file": ("a.xlsx", b"PK" + b"0" * 100)}, data={"project_type": "HVAC"}).status_code == 413


def test_permissions_are_configurable(monkeypatch):
    from app.core import permissions
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "role_permissions_json", '{"boq_user": ["knowledge:view", "bogus"]}')
    permissions.role_permissions.cache_clear()
    try:
        assert permissions.has_permission("boq_user", "knowledge:view")
        assert not permissions.has_permission("boq_user", "mapping:run")
        assert not permissions.has_permission("engineer", "mapping:run")  # unknown role: nothing
    finally:
        monkeypatch.undo()
        permissions.role_permissions.cache_clear()


# ---- project isolation ----
@pytest.fixture(scope="module")
def project(sample_boq, sample_master):
    """A completed run owned by `owner` (a BOQ User), with a verified export."""
    admin = signed_in(new_client(), "iso-admin", "admin")
    m = admin.post("/api/uploads/item-master", files={"file": ("m.xlsx", sample_master.read_bytes())}).json()
    wait(lambda: next(x for x in admin.get("/api/uploads/item-master").json() if x["id"] == m["id"]),
         lambda r: r["status"] == "ready")
    owner = signed_in(new_client(), "owner", "boq_user")
    b = owner.post("/api/uploads/boq", files={"file": ("sample_boq.xlsm", sample_boq.read_bytes())}, data={"project_type": "HVAC"}).json()
    j = owner.post("/api/jobs", json={"boq_upload_id": b["id"], "item_master_upload_id": m["id"],
                                      "cost_sheet_types": ["Highside Supply", "Highside Installation"]}).json()
    wait(lambda: owner.get(f"/api/jobs/{j['id']}").json(), lambda r: r["status"] in ("completed", "failed"))
    descs = owner.get(f"/api/jobs/{j['id']}/descriptions").json()
    d = next(x for x in descs if x["mappings"])
    e = owner.post(f"/api/jobs/{j['id']}/export").json()
    return {"boq": b["id"], "project": b["project_id"], "job": j["id"], "desc": d["id"], "mapping": d["mappings"][0]["id"], "export": e["id"],
            "master": m["id"]}


def test_owner_can_work_on_own_project(project):
    owner = signed_in(new_client(), "owner", "boq_user")
    assert owner.get(f"/api/jobs/{project['job']}").status_code == 200
    assert any(x["id"] == project["boq"] for x in owner.get("/api/uploads/boq").json())
    assert owner.post(f"/api/descriptions/{project['desc']}/flag", json={"flagged": True, "note": "x"}).status_code == 200
    r = owner.get(f"/api/exports/{project['export']}/download/mapping")
    assert r.status_code == 200 and r.content.startswith(b"PK")
    # Approving by a BOQ User: see test_user_approves_on_assigned_project.


@pytest.mark.parametrize("who,role", [("stranger", "boq_user")])
def test_other_users_cannot_reach_project_by_changing_ids(project, who, role):
    c = signed_in(new_client(), who, role)
    p = project
    attempts = [
        ("get", f"/api/uploads/boq/{p['boq']}/preview", None),
        ("get", f"/api/uploads/boq/{p['boq']}/layout?sheet=Sales%20BOM", None),
        ("get", f"/api/jobs/{p['job']}", None),
        ("get", f"/api/jobs/{p['job']}/descriptions", None),
        ("get", f"/api/jobs/{p['job']}/audit", None),
        ("get", f"/api/jobs/{p['job']}/exports", None),
        ("post", f"/api/jobs/{p['job']}/export", None),
        ("post", f"/api/mappings/{p['mapping']}/incorrect", {"note": ""}),
        ("delete", f"/api/mappings/{p['mapping']}", None),
        ("post", f"/api/mappings/{p['mapping']}/replace", {"item_no": "X", "note": ""}),
        ("post", f"/api/descriptions/{p['desc']}/mappings", {"item_no": "X"}),
        ("post", f"/api/descriptions/{p['desc']}/flag", {"flagged": True, "note": ""}),
        ("post", f"/api/descriptions/{p['desc']}/regenerate", None),
        ("get", f"/api/exports/{p['export']}/download/boq", None),
        ("get", f"/api/projects/{p['project']}/members", None),
        ("post", f"/api/mappings/{p['mapping']}/approve", None),
        ("post", f"/api/descriptions/{p['desc']}/approve-all", None),
        ("delete", f"/api/projects/{p['project']}", None),
    ]
    for method, path, body in attempts:
        r = getattr(c, method)(path, json=body) if body is not None else getattr(c, method)(path)
        assert r.status_code == 404, (path, r.status_code, r.text)
    r = c.post("/api/jobs", json={"boq_upload_id": p["boq"], "item_master_upload_id": p["master"],
                                  "cost_sheet_types": ["Highside Supply"]})
    assert r.status_code in (403, 404)
    # Lists and dashboard leave the project out.
    assert all(x["id"] != p["boq"] for x in c.get("/api/uploads/boq").json())
    assert all(x["id"] != p["job"] for x in c.get("/api/jobs").json())
    assert all(x["id"] != p["export"] for x in c.get("/api/exports").json())
    assert all(x["id"] != p["job"] for x in c.get("/api/dashboard").json()["recent"])
    prog = c.get("/api/progress", params={"boq": p["boq"], "job": p["job"]}).json()
    assert not prog["boqReady"] and prog["runStatus"] is None


def test_admin_sees_all_and_assignment_grants_access(project):
    admin = signed_in(new_client(), "iso-admin", "admin")
    assert admin.get(f"/api/jobs/{project['job']}").status_code == 200
    helper = signed_in(new_client(), "helper", "boq_user")
    assert helper.get(f"/api/jobs/{project['job']}").status_code == 404
    hid = next(u["id"] for u in admin.get("/api/users").json() if u["username"] == "helper")
    assert admin.post(f"/api/projects/{project['project']}/members", json={"user_id": hid}).status_code == 201
    assert helper.get(f"/api/jobs/{project['job']}").status_code == 200
    assert any(m["user_id"] == hid for m in helper.get(f"/api/projects/{project['project']}/members").json()["members"])
    # BOQ Users cannot assign others.
    assert helper.post(f"/api/projects/{project['project']}/members", json={"user_id": hid}).status_code == 403
    assert admin.delete(f"/api/projects/{project['project']}/members/{hid}").status_code == 200
    assert helper.get(f"/api/jobs/{project['job']}").status_code == 404


def test_user_approves_on_assigned_project(project):
    admin = signed_in(new_client(), "iso-admin", "admin")
    mgr = signed_in(new_client(), "assigned-user", "boq_user")
    mid = next(u["id"] for u in admin.get("/api/users").json() if u["username"] == "assigned-user")
    admin.post(f"/api/projects/{project['project']}/members", json={"user_id": mid})
    r = mgr.post(f"/api/mappings/{project['mapping']}/approve")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    audit = mgr.get(f"/api/jobs/{project['job']}/audit").json()
    assert audit[0]["action"] == "approve"


def test_download_refuses_paths_outside_storage(project, tmp_path):
    from app.database.session import SessionLocal
    from app.models.tables import ExportRecord
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    with SessionLocal() as db:
        rec = db.get(ExportRecord, project["export"])
        original, rec.unmatched_report_path = rec.unmatched_report_path, str(outside)
        db.commit()
    try:
        owner = signed_in(new_client(), "owner", "boq_user")
        assert owner.get(f"/api/exports/{project['export']}/download/unmatched").status_code == 404
    finally:
        with SessionLocal() as db:
            db.get(ExportRecord, project["export"]).unmatched_report_path = original
            db.commit()


def test_removed_manager_role_becomes_user():
    """The BOQ Manager role was removed: an existing manager account becomes a BOQ User on startup."""
    from sqlalchemy import select
    from app.database.session import SessionLocal, ensure_schema
    from app.models.tables import User
    make_user("old-manager", "boq_manager")
    ensure_schema()
    with SessionLocal() as db:
        assert db.scalar(select(User.role).where(User.name == "old-manager")) == "boq_user"
    roles = signed_in(new_client()).get("/api/roles").json()["roles"]
    assert [r["id"] for r in roles] == ["admin", "boq_user"]
