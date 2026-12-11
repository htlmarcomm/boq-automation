import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# The sample workbooks are not kept in the repository; point BOQ_SAMPLE_DIR at a copy of them.
SAMPLE = Path(os.environ.get("BOQ_SAMPLE_DIR") or ROOT.parent / "sample_data")

_tmp = tempfile.mkdtemp(prefix="boqtest")
# Never read the real backend/.env in tests: it can hold live keys, and it outranks these variables.
os.environ["BOQ_ENV_FILE"] = f"{_tmp}/no.env"
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp}/test.db")
os.environ["STORAGE_DIR"] = f"{_tmp}/storage"
os.environ["AI_MODE"] = "mock"
# The engineers' real mapping_logic.md must never change what the suite expects.
os.environ["MAPPING_LOGIC_PATH"] = f"{_tmp}/no_mapping_logic.md"
os.environ["ANTHROPIC_API_KEY"] = ""
# The general suite's fixtures are Daikin records and it tests matching mechanics, which do not depend
# on brand: it runs with the brand exclusion off. tests/test_exclusion.py turns the rule on.
os.environ["EXCLUDED_BRANDS"] = ""
os.environ["EXCLUDED_TERMS"] = ""  # likewise Multikit; tests/test_mapping_rules.py turns it on
# The general suite checks the review mechanics with every suggestion left for a human;
# tests/test_engineering_mapping.py turns evidence-based auto-approval on per run.
os.environ["AUTO_APPROVE_ENABLED"] = "false"
os.environ["ADD_ALL_MATCHES"] = "false"
# The general suite checks the Kytes export as one tree; tests/test_kytes_supply_installation.py
# turns the Supply / Installation groups on.
os.environ["KYTES_SPLIT_SUPPLY_INSTALLATION"] = "false"


@pytest.fixture(scope="session")
def sample_boq() -> Path:
    return SAMPLE / "sample_boq.xlsm"


@pytest.fixture(scope="session")
def sample_master() -> Path:
    return SAMPLE / "sample_item_master.xlsx"


@pytest.fixture(scope="session")
def components(sample_master):
    from app.services.item_master.processor import read_item_master
    return read_item_master(sample_master)


@pytest.fixture(scope="session")
def indexes(components):
    from app.services.ai_matching.retrieval import MasterIndexes
    return MasterIndexes(components)


@pytest.fixture(scope="session")
def parsed(sample_boq):
    from app.services.boq_parser.parser import parse_boq
    return parse_boq(sample_boq)


@pytest.fixture(scope="session")
def engine(indexes):
    from app.services.ai_matching.engine import MatchConfig, MatchingEngine
    return MatchingEngine(indexes, MatchConfig(["Highside Supply", "Highside Installation"]))


@pytest.fixture
def line(parsed):
    return lambda uno: next(l for l in parsed.lines if l.row.unique_no == uno)


TEST_PASSWORD = "Test-pass-2026"


def make_user(username: str, role: str, status: str = "active", password: str = TEST_PASSWORD):
    """Create (or reset) an account directly in the database, as scripts/create_admin.py does."""
    from sqlalchemy import select

    from app.core.security import hash_password
    from app.database.session import SessionLocal, ensure_schema
    from app.models.tables import User

    ensure_schema()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.name == username))
        if user is None:
            user = User(name=username)
            db.add(user)
        user.full_name, user.email, user.role, user.status = username.title(), f"{username}@example.com", role, status
        user.password_hash, user.must_change_password = hash_password(password), False
        db.commit()
        return user.id


def signed_in(client, username: str = "test-admin", role: str = "admin"):
    """Sign the TestClient in; every later request carries the access token."""
    make_user(username, role)
    r = client.post("/api/auth/login", json={"identifier": username, "password": TEST_PASSWORD})
    assert r.status_code == 200, r.text
    client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return client
