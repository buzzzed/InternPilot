import contextlib
import os
import shutil
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Encrypted profile sections use a throwaway key: tests must never read or write the real Keychain.
if not os.environ.get("INTERNPILOT_PROFILE_KEY"):
    from cryptography.fernet import Fernet

    os.environ["INTERNPILOT_PROFILE_KEY"] = Fernet.generate_key().decode()

from internpilot.agents.profile import CandidateProfile, ProfileAgent  # noqa: E402
from internpilot.config import Settings  # noqa: E402
from internpilot.container import build  # noqa: E402
from internpilot.db import Database  # noqa: E402
from internpilot.llm import FakeLLM  # noqa: E402
from internpilot.pdfutil import write_minimal_pdf  # noqa: E402
from sim_portal.app import app as sim_app  # noqa: E402

EXAMPLE_PROFILE = ROOT / "profiles" / "example_profile.yaml"


@pytest.fixture(scope="session")
def portal():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(sim_app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    yield base
    server.should_exit = True


@pytest.fixture
def reset_portal(portal):
    httpx.post(f"{portal}/api/reset")
    return portal


# Set INTERNPILOT_TEST_PG to a PostgreSQL admin URL (postgresql+psycopg://user@host:port/postgres) to run the
# whole suite on PostgreSQL: every test then gets its own freshly created database, dropped afterwards.
TEST_PG = os.environ.get("INTERNPILOT_TEST_PG")


@pytest.fixture
def db_url(tmp_path):
    if not TEST_PG:
        yield str(tmp_path / "t.db")
        return
    from sqlalchemy import create_engine, text

    name = f"ip_test_{uuid.uuid4().hex[:12]}"
    admin = create_engine(TEST_PG, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    yield TEST_PG.rsplit("/", 1)[0] + f"/{name}"
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
def settings(tmp_path, db_url):
    shutil.copy(EXAMPLE_PROFILE, tmp_path / "profile.yaml")
    write_minimal_pdf(tmp_path / "resume.pdf", "Synthetic resume")
    s = Settings(data_dir=str(tmp_path), profile_path=str(tmp_path / "profile.yaml"), db_path=db_url)
    s.application.resume_path = str(tmp_path / "resume.pdf")
    s.application.min_seconds_between = 0
    s.application.per_host_start_seconds = 0  # every simulated portal is one host
    s.application.page_timeout_ms = 15_000
    s.llm.provider = "none"
    s.matching.embedder = "hashing"  # deterministic and model-free; the semantic path has its own test
    s.matching.auto_queue = True  # these tests exercise the autonomous queue; test_auto_queue_off covers the default
    # Offline: the employer directory and community list read real sites; tests/test_discovery_engine.py covers them
    # against a fake employer API.
    s.discovery.directory = False
    s.discovery.community = False
    return s


@pytest.fixture
def db(settings):
    d = Database(settings.db_path)
    yield d
    d.close()


@pytest.fixture
def profile_agent(db):
    return ProfileAgent(CandidateProfile.load(EXAMPLE_PROFILE), db)


@pytest.fixture
def container(settings, reset_portal):
    settings.discovery.fixture_url = f"{reset_portal}/api/jobs"
    c = build(settings, llm=FakeLLM())
    yield c
    c.browser.stop()
    c.db.close()


def dashboard_client(c, **kw):
    """A TestClient that behaves like the dashboard page in a browser: it loads "/" (which sets the session
    cookie) and sends the X-InternPilot header on every request."""
    from fastapi.testclient import TestClient

    from internpilot.dashboard.app import create_app

    client = TestClient(create_app(c, **kw), base_url="http://127.0.0.1:8765", headers={"X-InternPilot": "1"})
    client.get("/")
    return client


def live_apply(c, job, **kw):
    """A live application the way Auto Submit makes one: authorized first (as an Apply click does), then applied."""
    c.db.authorize([job.id], "test-batch", "test")
    return c.application.apply(job, submit=True, **kw)


def authorize_queue(c) -> list[str]:
    """Authorize every queued job, as Apply all with Auto Submit on would."""
    from internpilot.models import JobStatus

    ids = [j.id for j in c.db.list_jobs(status=JobStatus.QUEUED_AUTO.value, limit=1000)]
    c.db.authorize(ids, "test-batch", "test")
    return ids


@pytest.fixture
def submissions(portal):
    return lambda: httpx.get(f"{portal}/api/submissions").json()


class LiveDashboard:
    """The dashboard served by a real uvicorn server on a free port (SSE and browser tests)."""

    def __init__(self, container, poll_s: float = 0.2):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        from internpilot.dashboard.app import create_app

        self.app = create_app(container, poll_s=poll_s)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.02)
        self.base = f"http://127.0.0.1:{self.port}"

    @contextlib.contextmanager
    def client(self):
        with httpx.Client(base_url=self.base, headers={"X-InternPilot": "1"}, timeout=httpx.Timeout(10, read=8)) as c:
            c.get("/")  # session cookie, as the page would get it
            yield c

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(10)


@pytest.fixture(autouse=True)
def _close_databases(monkeypatch):
    """Close every Database a test opens (SQLite keeps a connection per engine; unclosed ones only warn, but the
    warnings hide real ones)."""
    made = []
    orig = Database.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        made.append(self)

    monkeypatch.setattr(Database, "__init__", init)
    yield
    for d in made:
        try:
            d.close()
        except Exception:  # noqa: BLE001
            pass
