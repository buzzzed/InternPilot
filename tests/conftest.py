import shutil
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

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


@pytest.fixture
def settings(tmp_path):
    shutil.copy(EXAMPLE_PROFILE, tmp_path / "profile.yaml")
    write_minimal_pdf(tmp_path / "resume.pdf", "Synthetic resume")
    s = Settings(data_dir=str(tmp_path), profile_path=str(tmp_path / "profile.yaml"),
                 db_path=str(tmp_path / "t.db"))
    s.application.resume_path = str(tmp_path / "resume.pdf")
    s.application.min_seconds_between = 0
    s.application.page_timeout_ms = 15_000
    s.llm.provider = "none"
    s.matching.embedder = "hashing"  # deterministic and model-free; the semantic path has its own test
    return s


@pytest.fixture
def db(settings):
    return Database(settings.db_path)


@pytest.fixture
def profile_agent(db):
    return ProfileAgent(CandidateProfile.load(EXAMPLE_PROFILE), db)


@pytest.fixture
def container(settings, reset_portal):
    settings.discovery.fixture_url = f"{reset_portal}/api/jobs"
    c = build(settings, llm=FakeLLM())
    yield c
    c.browser.stop()


@pytest.fixture
def submissions(portal):
    return lambda: httpx.get(f"{portal}/api/submissions").json()
