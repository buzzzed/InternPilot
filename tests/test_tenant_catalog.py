"""Multi-user beta, agent side: listings copied from the shared catalog, and the limits a beta user's agent runs under."""
from __future__ import annotations

import json
import time
from datetime import timedelta

import pytest

from internpilot import tenant
from internpilot.agents.discovery import DiscoveryAgent
from internpilot.config import Settings, load_settings
from internpilot.db import Database
from internpilot.models import Job, JobStatus, utcnow


@pytest.fixture()
def catalog(tmp_path):
    path = tmp_path / "catalog.db"
    d = Database(str(path))
    old = Job(source="directory", company="Acme Robotics", title="Software Engineering Intern",
              location="Atlanta, GA", url="https://boards.example/acme/1", apply_url="https://boards.example/acme/1",
              description="Build things.", ats="greenhouse", discovered_at=utcnow() - timedelta(days=20))
    other = Job(source="directory", company="Bright Labs", title="Data Science Intern", location="Remote",
                url="https://boards.example/bright/2", ats="lever", score=99.0, explanation="catalog's own score")
    d.save_job(old)
    d.save_job(other)
    yield path, d, old, other
    d.close()


def _cell(settings: Settings, catalog_path) -> DiscoveryAgent:
    settings.discovery.catalog_db = str(catalog_path)
    return DiscoveryAgent(settings, Database(settings.db_path), [], directory=True)


def test_agent_copies_public_listings_only(settings, catalog):
    path, _cat, old, other = catalog
    agent = _cell(settings, path)
    stats = agent.run()
    assert stats["new"] == 2
    j = agent.db.get_job(other.id)
    # The catalog's score, explanation and status never come across: this person's agent scores it itself.
    assert j.explanation != "catalog's own score"
    copied = agent.db.get_job(old.id)
    assert copied.company == "Acme Robotics" and copied.apply_url == old.apply_url
    # When InternPilot first found it, not when this account copied it.
    assert abs((copied.discovered_at - old.discovered_at).total_seconds()) < 2


def test_closed_catalog_listing_expires_in_the_copy(settings, catalog):
    path, cat, old, _ = catalog
    agent = _cell(settings, path)
    agent.run()
    gone = cat.get_job(old.id)
    gone.closed_at = utcnow()
    gone.status = JobStatus.EXPIRED
    cat.save_job(gone)
    stats = agent.run()
    assert stats["expired"] == 1
    assert agent.db.get_job(old.id).status == JobStatus.EXPIRED


def test_submitted_application_is_never_expired_by_the_catalog(settings, catalog):
    path, cat, old, _ = catalog
    agent = _cell(settings, path)
    agent.run()
    mine = agent.db.get_job(old.id)
    for st in (JobStatus.QUEUED_AUTO, JobStatus.APPLYING, JobStatus.SUBMITTED):
        mine.status = st
        agent.db.save_job(mine)
    gone = cat.get_job(old.id)
    gone.closed_at = utcnow()
    cat.save_job(gone)
    agent.run()
    assert agent.db.get_job(old.id).status == JobStatus.SUBMITTED


def test_catalog_is_opened_read_only(settings, catalog):
    path, _cat, _old, _ = catalog
    agent = _cell(settings, path)
    agent.run()
    with agent._catalog_engine.connect() as conn:
        from sqlalchemy import text
        from sqlalchemy.exc import OperationalError

        with pytest.raises(OperationalError):
            conn.execute(text("DELETE FROM jobs"))


def test_missing_catalog_reads_no_employer_boards(settings, tmp_path):
    called = []
    settings.discovery.catalog_db = str(tmp_path / "nope" / "catalog.db")
    agent = DiscoveryAgent(settings, Database(settings.db_path), [], directory=True)
    agent._run_directory = lambda *a, **k: called.append(1)  # type: ignore[method-assign]
    stats = agent.run()
    assert stats["errors"] == 0 and not called  # not built yet: wait, never crawl


# ------------------------------------------------------------------ limits
@pytest.fixture()
def policy(monkeypatch):
    def set_(p: dict) -> None:
        hold = p.get("hold", False)
        caps = {"application.max_per_day": 15, "application.workers": 1,
                "outreach.daily_cap": 2, "outreach.research_budget": 0 if hold else 1,
                "llm.daily_budget_usd": 0 if hold else 1.0, **p.get("caps", {})}
        full = {"role": "user", "locked": tenant.LOCKED, "hold": hold, "caps": caps}
        monkeypatch.setenv("INTERNPILOT_TENANT_POLICY", json.dumps(full))
        tenant._load.cache_clear()
    yield set_
    monkeypatch.delenv("INTERNPILOT_TENANT_POLICY", raising=False)
    tenant._load.cache_clear()


def test_caps_apply_at_load_even_when_the_file_says_more(policy, tmp_path):
    policy({"locked": ["llm"], "caps": {"application.max_per_day": 15, "application.workers": 1,
                                         "llm.daily_budget_usd": 1.0}})
    cfg = tmp_path / "config.yaml"
    cfg.write_text("application:\n  max_per_day: 200\n  workers: 3\nllm:\n  daily_budget_usd: 50\n")
    s = load_settings(cfg)
    assert s.application.max_per_day == 15 and s.application.workers == 1 and s.llm.daily_budget_usd == 1.0


def test_locked_and_capped_settings_refused(policy):
    policy({"locked": ["llm", "application.dry_run"], "caps": {"application.max_per_day": 15}})
    assert tenant.check_patch({"llm": {"provider": "anthropic"}})
    assert tenant.check_patch({"application": {"dry_run": False}})
    # turning Auto Submit off (which also sets dry run) only makes the agent safer: always allowed
    assert tenant.check_patch({"application": {"auto_submit": False, "dry_run": True}}) is None
    assert tenant.check_patch({"application": {"max_per_day": 16}})
    assert tenant.check_patch({"application": {"max_per_day": 10}}) is None


def test_settings_api_hides_and_refuses_locked_sections(policy, settings):
    from internpilot.container import build
    from internpilot.dashboard import manage
    from internpilot.llm import FakeLLM

    policy({"locked": ["llm", "discovery"], "caps": {"application.max_per_day": 15}})
    c = build(settings, llm=FakeLLM())
    view = manage.config_view(c)
    assert "llm" not in view["settings"] and "discovery" not in view["settings"]
    with pytest.raises(manage.ConfigError) as e:
        manage.update_config(c, {"llm": {"daily_budget_usd": 100}}, None)
    assert e.value.args[0] == 403 or getattr(e.value, "status", 403) == 403


def test_hold_pauses_the_agent(policy, settings):
    from internpilot.container import build
    from internpilot.llm import FakeLLM

    policy({"hold": True})
    c = build(settings, llm=FakeLLM())
    assert c.supervisor.mode == "paused"


def test_no_policy_changes_nothing(settings):
    assert not tenant.is_tenant() and tenant.check_patch({"llm": {"provider": "x"}}) is None


def test_stale_catalog_is_not_reported_as_a_fresh_success(settings, catalog):
    """A catalog whose crawler stopped must not look freshly verified: copied rows keep the catalog's own
    last-seen time, and the pass is reported as an error."""
    path, cat, old, _ = catalog
    cat.set_state("discovery_last_success", str(time.time() - 6 * 3600))
    seen = utcnow() - timedelta(hours=6)
    j = cat.get_job(old.id)
    j.last_seen_at = seen
    cat.save_job(j)
    agent = _cell(settings, path)
    stats = agent.run()
    assert stats.get("errors") or stats.get("board_errors") or stats.get("catalog_stale"), stats
    copied = agent.db.get_job(old.id)
    assert abs((copied.last_seen_at - seen).total_seconds()) < 5


def test_new_grad_rows_in_the_catalog_are_not_copied(settings, catalog):
    path, cat, _, _ = catalog
    ng = Job(source="directory", company="Acme Robotics", title="Software Engineer, New Grad", location="Atlanta, GA",
             url="https://boards.example/acme/9", description="Full-time.", kind="new_grad", kind_confidence=0.9)
    cat.save_job(ng)
    cat.set_state("discovery_last_success", str(time.time()))
    agent = _cell(settings, path)
    agent.run()
    assert agent.db.get_job(ng.id) is None
