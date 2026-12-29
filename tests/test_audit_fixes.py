"""Regressions found in the 2026-12 functionality audit (real dry runs on public boards, the dashboard flows).

Each test names the behaviour that was wrong before the fix."""
from datetime import datetime, timedelta, timezone

import pytest
from conftest import dashboard_client

from internpilot.agents.matching import MatchingAgent
from internpilot.models import Job, JobStatus, PendingQuestion

pytestmark = pytest.mark.timeout(120)

GOOD = ("Build Python services and embedded tooling. You will write Python and C++, work with Linux, REST APIs "
        "and SQL, and integrate a Raspberry Pi sensor over I2C. Experience with LLM agents and RAG is a plus. "
        "Open to sophomores pursuing a BS in Computer Engineering or Computer Science.")


def job(title, desc=GOOD, loc="San Francisco, CA"):
    return Job(source="t", company="Acme", title=title, location=loc, description=desc,
               posted_at=datetime.now(timezone.utc) - timedelta(days=1), apply_url=f"https://x/{title}")


# ------------------------------------------------------------------ matching
def test_high_scores_wait_for_the_person_unless_auto_queue_is_on(settings, db, profile_agent):
    """Before: every posting scoring >= 75 was queued and applied to without anyone choosing it."""
    settings.matching.auto_queue = False
    m = MatchingAgent(settings, db, profile_agent, llm=None)
    j = job("Software Engineering Intern (Summer 2027)")
    r = m.score(j)
    assert r.score >= settings.matching.auto_apply_threshold, m.explain(r)
    m.apply_result(j, r)
    assert db.get_job(j.id).status == JobStatus.QUEUED_REVIEW

    settings.matching.auto_queue = True
    j2 = job("Embedded Software Intern (Summer 2027)")
    m.apply_result(j2, m.score(j2))
    assert db.get_job(j2.id).status == JobStatus.QUEUED_AUTO


@pytest.mark.parametrize("title,rejected", [
    ("Hardware Engineering Internship - France", True),
    ("Software Intern (Munich)", True),
    ("Software Intern | Toronto", True),
    ("Software Intern - Austin, TX", False),
    ("Software Intern (Summer 2027)", False),
])
def test_country_in_the_title_counts(settings, db, profile_agent, title, rejected):
    """Before: a posting located "Remote" whose title ends in a foreign country or city was kept."""
    m = MatchingAgent(settings, db, profile_agent, llm=None)
    r = m.score(job(title, loc="Remote"))
    assert any("outside the US" in x for x in r.conflicts) is rejected, r.conflicts


# ------------------------------------------------------------------ profile rules seen on real forms
@pytest.mark.parametrize("label,expected", [
    ("Will you be enrolled in a university at the time of this internship?", "Yes"),
    ("Are you currently enrolled in a degree program?", "Yes"),
    ("Do you consent to receive text messages (SMS) about your application?", "No"),
    ("What type of visa do you currently hold?", "N/A - I am a US citizen"),
    ("Are you a U.S. person, as defined by export control regulations (citizen, permanent resident, refugee "
     "or asylee)? Temporary residence does not mean visa status such as H or F.", "Yes"),
    ("Will you now or in the future require sponsorship for employment visa status (e.g., H-1B, etc.)?", "No"),
    ("What timeframe are you looking to intern?", None),  # any value: must be answered, not left to the LLM
])
def test_rules_for_questions_seen_on_real_boards(profile_agent, label, expected):
    a = profile_agent.answer(label, "radio")
    assert a is not None, label
    if expected is not None:
        assert a.value == expected, (label, a)


def test_month_and_year_of_graduation(profile_agent):
    a = profile_agent.answer("Month and year of graduation", "select")
    assert a is not None and a.value == "May 2029"


def test_referral_yes_no_is_not_answered_with_a_source(profile_agent):
    """Before: "Were you referred by a current employee?" was answered like "How did you hear about us?".
    With no confirmed referral for the employer the answer is a plain "No" (the owner's standing rule)."""
    a = profile_agent.answer("Were you referred by a current employee?", "radio", company="Acme")
    assert a is not None and a.value == "No" and a.source == "rule"


def test_only_a_confirmed_referral_answers_yes_and_names_the_referrer(profile_agent):
    from internpilot.agents.profile import Referral
    profile_agent.p.referrals = [Referral(company="Acme Robotics", name="Sam Rivera", email="sam@example.com")]
    try:
        yes = profile_agent.answer("Were you referred by a current employee?", "radio", company="Acme Robotics, Inc.")
        assert yes is not None and yes.value == "Yes"
        assert profile_agent.answer("Do you have an employee referral?", "select", company="acme robotics").value == "Yes"
        assert profile_agent.answer("Referrer's full name", "text", company="Acme Robotics").value == "Sam Rivera"
        assert profile_agent.answer("Referral email", "text", company="Acme Robotics").value == "sam@example.com"
        # Another employer: no referral there, so "No", and nobody to name.
        assert profile_agent.answer("Were you referred by a current employee?", "radio", company="Globex").value == "No"
        assert profile_agent.answer("Name of the person who referred you", "text", company="Globex") is None
        # Only the same employer: never a substring either way (security review 2026-12-16).
        assert profile_agent.answer("Were you referred?", "radio", company="Acmeco").value == "No"
        assert profile_agent.answer("Were you referred?", "radio", company="Acme").value == "No"
        assert profile_agent.answer("Were you referred?", "radio", company="Acme Robotics Labs").value == "No"
        # Referrer parts come from the referral; nothing the person didn't record, never the candidate's own details.
        assert profile_agent.answer("Referrer First Name", "text", company="Acme Robotics").value == "Sam"
        assert profile_agent.answer("Referrer Last Name", "text", company="Acme Robotics").value == "Rivera"
        assert profile_agent.answer("Referrer phone", "text", company="Acme Robotics") is None
        for label in ("Referrer First Name", "Referrer Last Name", "Referrer phone", "Referral contact email"):
            assert profile_agent.answer(label, "text", company="Globex") is None, label
    finally:
        profile_agent.p.referrals = []


# ------------------------------------------------------------------ questions and Needs Attention
def test_rerun_closes_questions_the_form_no_longer_asks(db):
    j = job("Software Intern (Summer 2027)")
    db.save_job(j)
    for q in ("Old question", "Still asked"):
        db.add_question(PendingQuestion(job_id=j.id, question=q))
    db.dismiss_questions(j.id, keep={"Still asked"})
    assert [q.question for q in db.list_questions("open")] == ["Still asked"]


def test_attention_lists_only_jobs_waiting_on_answers_and_counts_items(container):
    """Before: old questions of submitted or CAPTCHA-blocked jobs showed up, and the badge counted questions."""
    c = container
    waiting, blocked = job("Firmware Intern (Summer 2027)"), job("Robotics Intern (Summer 2027)")
    for j in (waiting, blocked):
        c.db.save_job(j)
        for q in ("Q1", "Q2", "Q3"):
            c.db.add_question(PendingQuestion(job_id=j.id, question=q))
    c.db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": JobStatus.NEEDS_INPUT.value, "i": waiting.id})
    c.db._exec("UPDATE jobs SET status=:s WHERE id=:i", {"s": JobStatus.NEEDS_HUMAN.value, "i": blocked.id})
    att = dashboard_client(c).get("/api/attention").json()
    assert [g["job_id"] for g in att["questions"]] == [waiting.id]
    assert att["counts"]["questions"] == 3
    assert att["counts"]["items"] == 1  # the verification: open questions wait in Profile (decision 083)
    c.settings.application.autonomy = "ask"
    assert dashboard_client(c).get("/api/attention").json()["counts"]["items"] == 2


# ------------------------------------------------------------------ discover without applying
def test_discover_action_finds_and_scores_without_applying(container, submissions):
    c = container
    c.supervisor.set_mode("paused")
    api = dashboard_client(c)
    assert api.post("/api/control", json={"action": "discover"}).json()["mode"] == "paused"
    assert c.db.get_state("discover_now") == "1"
    assert c.supervisor._discover_requested() and c.db.get_state("discover_now") == "0"
    out = c.supervisor.discover_and_score()  # what the paused loop runs for the request
    assert out["discovery"] and c.db.get_state("last_discovery")
    assert c.db.list_jobs(limit=100) and submissions() == []
    assert c.supervisor.mode == "paused"
    assert not c.db.list_jobs(status=JobStatus.APPLYING.value)


def test_discover_is_refused_after_an_emergency_stop(container):
    c = container
    c.supervisor.emergency_stop("test")
    assert c.supervisor.discover_and_score() == {}
    assert c.db.list_jobs(limit=10) == []


# ------------------------------------------------------------------ API key for a background service
def test_api_key_environment_wins_then_keychain(monkeypatch):
    import sys
    import types

    from internpilot import secrets
    store: dict = {}
    fake = types.SimpleNamespace(get_password=lambda s, k: store.get((s, k)),
                                 set_password=lambda s, k, v: store.__setitem__((s, k), v))
    monkeypatch.setitem(sys.modules, "keyring", fake)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert secrets.anthropic_key() is None and secrets.key_source() == "none"
    secrets.store_anthropic_key("  sk-ant-test  ")
    assert secrets.anthropic_key() == "sk-ant-test" and secrets.key_source() == "keychain"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert secrets.anthropic_key() == "sk-env" and secrets.key_source() == "environment"


def test_discover_while_paused_runs_even_mid_sleep(container, submissions):
    """Before: pausing during the long sleep between cycles left the loop sleeping, so Discover did nothing
    for up to an hour."""
    import threading
    import time

    c = container
    c.settings.discovery.interval_minutes = 60
    t = threading.Thread(target=c.supervisor.run_forever, daemon=True)
    t.start()
    try:
        end = time.time() + 30
        while not c.db.get_state("last_discovery") and time.time() < end:
            time.sleep(0.1)
        first = float(c.db.get_state("last_discovery"))
        c.supervisor.set_mode("paused")
        c.db.set_state("discover_now", "1")
        c.supervisor._wake.set()
        end = time.time() + 20
        while float(c.db.get_state("last_discovery") or 0) <= first and time.time() < end:
            time.sleep(0.1)
        assert float(c.db.get_state("last_discovery")) > first
        assert c.supervisor.mode == "paused" and submissions() == []
    finally:
        c.settings.stop_file.write_text("stop")
        c.supervisor._wake.set()
        t.join(20)


def test_open_browser_request_left_while_agent_was_down_is_dropped(container):
    """Before: an Open browser click made while no agent ran was carried out at the next start, hours later."""
    import threading

    c = container
    ran: list[str] = []
    c.supervisor.human_runner = ran.append
    c.supervisor.set_mode("paused")
    c.db.set_state("human_request", "job-from-yesterday")
    t = threading.Thread(target=c.supervisor.run_forever, daemon=True)
    t.start()
    try:
        import time
        time.sleep(3)  # the human-requests thread polls every 2 s
        assert ran == [] and c.db.get_state("human_request") == ""
        c.db.set_state("human_request", "job-now")  # a request made while it runs is still honoured
        end = time.time() + 10
        while not ran and time.time() < end:
            time.sleep(0.1)
        assert ran == ["job-now"]
    finally:
        c.settings.stop_file.write_text("stop")
        c.supervisor._wake.set()
        t.join(20)


def test_a_profile_edited_while_paused_is_reloaded_without_resuming(container):
    """Before: the profile was re-read only before an application cycle, so while paused, Open browser, the
    extension and Outreach kept using the old email after profile.yaml changed."""
    import os
    import threading
    import time
    from pathlib import Path

    import yaml

    c = container
    c.supervisor.set_mode("paused")
    path = Path(c.settings.profile_path)
    raw = yaml.safe_load(path.read_text())
    raw["personal"]["email"] = "changed@example.com"
    t = threading.Thread(target=c.supervisor.run_forever, daemon=True)
    t.start()
    try:
        path.write_text(yaml.safe_dump(raw, sort_keys=False))
        later = time.time() + 5  # mtime resolution: make the edit unmistakably newer than the one remembered
        os.utime(path, (later, later))
        c.supervisor._wake.set()
        end = time.time() + 20
        while c.profile.p.personal.email != "changed@example.com" and time.time() < end:
            time.sleep(0.1)
        assert c.profile.p.personal.email == "changed@example.com"
        assert c.supervisor.mode == "paused" and not c.db.get_state("last_cycle")
    finally:
        c.settings.stop_file.write_text("stop")
        c.supervisor._wake.set()
        t.join(20)
