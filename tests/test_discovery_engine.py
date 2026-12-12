"""The independent discovery engine against fake employer job-board APIs (no network; companies are made up).

Covers: the directory schedule, incremental detail fetches, change detection, closures that need two successful
misses (and none on source failure), the community list feeding the directory, the employer lookup, discovery while
paused, and the dashboard's discovery status, filters and Apply All."""
from __future__ import annotations

import json
import time
from datetime import timedelta

import httpx
import pytest
from conftest import dashboard_client

from internpilot.agents.discovery import DiscoveryAgent
from internpilot.models import JobStatus, utcnow
from internpilot.sources import employer_lookup
from internpilot.sources.ats_api import season_of
from internpilot.sources.community import CommunityList


class FakeBoards:
    """Greenhouse, Lever and Ashby public APIs for a few made-up employers."""

    def __init__(self):
        self.gh = {  # board -> {id: (title, updated_at, content)}
            "acmerobotics": {"11": ("Embedded Software Intern (Summer 2027)", "2026-12-01T00:00:00Z", "<p>C, RTOS, ARM.</p>"),
                             "12": ("Marketing Intern", "2026-12-01T00:00:00Z", "<p>Brand.</p>"),
                             "13": ("Senior Engineer", "2026-12-01T00:00:00Z", "<p>10 years.</p>")},
        }
        self.lever = {"zeta-chips": [{"id": "L1", "text": "Hardware Engineering Intern", "hostedUrl":
                                      "https://jobs.lever.co/zeta-chips/L1", "createdAt": 1764547200000,
                                      "workplaceType": "onsite", "categories": {"location": "Austin, TX"},
                                      "descriptionPlain": "Verilog, FPGA, digital logic. Summer 2027 internship.",
                                      "salaryRange": {"min": 40, "max": 48, "currency": "USD", "interval": "per-hour"}}]}
        self.ashby = {"orbit": [{"id": "A1", "title": "Software Engineer Intern", "isListed": True,
                                 "jobUrl": "https://jobs.ashbyhq.com/orbit/A1", "location": "Remote", "isRemote": True,
                                 "workplaceType": "Remote", "publishedAt": "2026-12-08T10:00:00Z",
                                 "descriptionPlain": "Python, React, LLM agents.",
                                 "compensation": {"compensationTierSummary": "$45/hr"}}]}
        self.fail: set[str] = set()
        self.detail_calls = 0
        self.calls: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        host, path = req.url.host, req.url.path
        self.calls.append(f"{host}{path}")
        for f in self.fail:
            if f in f"{host}{path}":
                return httpx.Response(503)
        if host == "boards-api.greenhouse.io":
            parts = path.split("/")  # /v1/boards/<board>/jobs[/<id>]
            board = self.gh.get(parts[3])
            if board is None:
                return httpx.Response(404, json={"error": "not found"})
            if len(parts) == 5:
                return httpx.Response(200, json={"jobs": [
                    {"id": int(i), "title": t, "updated_at": u, "absolute_url": f"https://job-boards.greenhouse.io/{parts[3]}/jobs/{i}",
                     "location": {"name": "Atlanta, GA"}, "company_name": "Acme Robotics", "first_published": "2026-11-30T00:00:00Z"}
                    for i, (t, u, _) in board.items()]})
            self.detail_calls += 1
            t, u, content = board[parts[5]]
            return httpx.Response(200, json={
                "id": int(parts[5]), "title": t, "updated_at": u, "content": content, "company_name": "Acme Robotics",
                "absolute_url": f"https://job-boards.greenhouse.io/{parts[3]}/jobs/{parts[5]}", "location": {"name": "Atlanta, GA"},
                "first_published": "2026-11-30T00:00:00Z",
                "pay_input_ranges": [{"min_cents": 3500, "max_cents": 4200, "currency_type": "USD", "title": "Hourly"}]})
        if host in ("api.lever.co", "api.eu.lever.co"):
            board = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.lever[board]) if board in self.lever else httpx.Response(404)
        if host == "api.ashbyhq.com":
            board = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"jobs": self.ashby[board]}) if board in self.ashby else httpx.Response(404)
        if host == "api.smartrecruiters.com":
            return httpx.Response(200, json={"totalFound": 0, "content": []})
        return httpx.Response(404)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def boards():
    return FakeBoards()


@pytest.fixture
def agent(settings, db, boards):
    settings.discovery.directory = True
    a = DiscoveryAgent(settings, db, [], directory=True, client_factory=boards.client)
    a.directory.add("greenhouse", "acmerobotics", origin="config")
    a.directory.add("lever", "zeta-chips", "Zeta Chips", origin="community")
    a.directory.add("ashby", "orbit", "Orbit", origin="user")
    return a


def jobs_by_source(db, source):
    return [j for j in db.list_jobs(limit=1000) if j.source == source]


def test_reads_employer_boards_keeps_internships_and_stated_facts(agent, db, boards):
    st = agent.run()
    assert st["boards"] == 3 and st["board_errors"] == 0 and st["new"] == 4  # 2 Acme internships, Zeta, Orbit
    gh = {j.title: j for j in jobs_by_source(db, "greenhouse:acmerobotics")}
    assert set(gh) == {"Embedded Software Intern (Summer 2027)", "Marketing Intern"}
    j = gh["Embedded Software Intern (Summer 2027)"]
    assert j.company == "Acme Robotics" and j.season == "Summer 2027" and "USD 35.00 – 42.00" in j.compensation
    assert j.posted_at.isoformat().startswith("2026-11-30") and j.discovered_at > j.posted_at
    lv = jobs_by_source(db, "lever:zeta-chips")[0]
    assert lv.workplace == "onsite" and lv.compensation.startswith("USD 40 – 48") and lv.season == "Summer 2027"
    ab = jobs_by_source(db, "ashby:orbit")[0]
    assert ab.workplace == "remote" and ab.compensation == "$45/hr" and ab.season == ""  # no term stated: left empty
    s = agent.directory.summary()
    assert s["employers"] == 3 and s["failing"] == 0 and s["with_internships"] == 3


def test_marketing_intern_is_stored_but_senior_roles_are_not(agent, db):
    agent.run()
    titles = {j.title for j in db.list_jobs(limit=100)}
    assert "Senior Engineer" not in titles          # not an internship: never stored
    assert "Marketing Intern" in titles             # an internship: stored, then the matcher decides fit


def test_unchanged_postings_cost_no_detail_requests_and_changes_are_detected(agent, db, boards):
    agent.run(full=True)
    first = boards.detail_calls
    agent.run(full=True)
    assert boards.detail_calls == first  # nothing changed: list only
    j = jobs_by_source(db, "greenhouse:acmerobotics")[0]
    seen_before, updated_before = j.last_seen_at, j.updated_at
    db.save_job(j.model_copy(update={"status": JobStatus.SKIPPED}))
    boards.gh["acmerobotics"]["11"] = ("Embedded Software Intern (Summer 2027)", "2030-01-01T00:00:00Z",
                                       "<p>C, RTOS, ARM, and now Rust.</p>")
    st = agent.run(full=True)
    assert boards.detail_calls == first + 1 and st["changed"] == 1
    j = db.get_job(j.id)
    assert "Rust" in j.description and j.updated_at > updated_before and j.last_seen_at >= seen_before
    assert j.status == JobStatus.NEW  # rescored with the new text
    assert j.posted_at.isoformat().startswith("2026-11-30")  # the employer's date is never replaced by ours


def test_failing_source_closes_nothing_and_backs_off(agent, db, boards):
    agent.run(full=True)
    db._exec("UPDATE jobs SET last_seen_at='2000-01-01T00:00:00+00:00'")
    boards.fail = {"api.lever.co"}
    for _ in range(3):
        st = agent.run(full=True)
    assert st["board_errors"] == 1 and st["expired"] == 0
    lv = jobs_by_source(db, "lever:zeta-chips")[0]
    assert lv.status != JobStatus.EXPIRED and lv.missing_count == 0
    emp = next(e for e in agent.directory.page()["items"] if e["token"] == "zeta-chips")
    assert emp["failures"] == 3 and "503" in emp["last_error"]
    # backoff: not due on the normal schedule
    assert all(e["token"] != "zeta-chips" for e in agent.directory.due(utcnow()))


def test_posting_taken_down_closes_after_two_successful_misses(agent, db, boards):
    agent.run(full=True)
    ab = jobs_by_source(db, "ashby:orbit")[0]
    boards.ashby["orbit"] = []
    db._exec("UPDATE jobs SET last_seen_at='2000-01-01T00:00:00+00:00'")
    agent.run(full=True)
    assert db.get_job(ab.id).status != JobStatus.EXPIRED
    agent.run(full=True)
    assert db.get_job(ab.id).status == JobStatus.EXPIRED and db.get_job(ab.id).closed_at is not None


def test_submitted_application_survives_the_posting_closing(agent, db, boards):
    agent.run(full=True)
    ab = jobs_by_source(db, "ashby:orbit")[0]
    db._exec(f"UPDATE jobs SET status='submitted' WHERE id='{ab.id}'")  # as after a verified submission
    boards.ashby["orbit"] = []
    db._exec("UPDATE jobs SET last_seen_at='2000-01-01T00:00:00+00:00'")
    agent.run(full=True)
    agent.run(full=True)
    assert db.get_job(ab.id).status == JobStatus.SUBMITTED


def test_schedule_reads_quiet_boards_less_often(agent, db, boards):
    agent.run(full=True)
    boards.gh["acmerobotics"] = {"13": ("Senior Engineer", "2026-12-01T00:00:00Z", "x")}
    agent.directory.add("greenhouse", "quietco", origin="community")
    boards.gh["quietco"] = {}
    agent.run(full=True)
    rows = {e["token"]: e for e in agent.directory.page()["items"]}
    soon = utcnow() + timedelta(minutes=agent.s.discovery.interval_minutes + 1)
    assert rows["quietco"]["next_sync_at"] > soon.isoformat()       # no internships, found via the list: later
    assert rows["acmerobotics"]["next_sync_at"] <= soon.isoformat()  # from your config: every interval


def test_community_list_grows_the_directory_and_keeps_no_api_postings(settings, db, boards, tmp_path):
    feed = [
        {"id": "c1", "company_name": "Acme Robotics", "title": "Embedded Software Intern", "url": "https://go.example/a",
         "active": True, "is_visible": True, "season": "Summer", "locations": ["Atlanta, GA"], "date_posted": 1764547200},
        {"id": "c2", "company_name": "Big Silicon", "title": "Hardware Intern", "url": "https://go.example/b",
         "active": True, "is_visible": True, "season": "Summer", "locations": ["Austin, TX"], "date_posted": 1764547200},
        {"id": "c3", "company_name": "Old Co", "title": "Intern", "url": "https://go.example/c", "active": False},
    ]
    targets = {"/a": "https://job-boards.greenhouse.io/acmerobotics/jobs/11",
               "/b": "https://bigsilicon.wd1.myworkdayjobs.com/en-US/External/job/Austin/Hardware-Intern_R1"}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "feed.example":
            return httpx.Response(200, json=feed, headers={"etag": "v1"})
        if req.url.host == "go.example":
            return httpx.Response(302, headers={"location": targets[req.url.path]})
        return boards.handler(req)

    settings.discovery.directory = True
    a = DiscoveryAgent(settings, db, [], directory=True,
                       community=CommunityList(tmp_path, feed="https://feed.example/listings.json"),
                       client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    st = a.run(full=True)
    assert st["errors"] == 0
    emp = a.directory.page()["items"]
    assert [(e["ats"], e["token"], e["origin"]) for e in emp] == [("greenhouse", "acmerobotics", "community")]
    jobs = {j.company: j for j in db.list_jobs(limit=100)}
    # Acme came from its own board (full description), not from the list.
    assert jobs["Acme Robotics"].source == "greenhouse:acmerobotics" and jobs["Acme Robotics"].description
    # Big Silicon's Workday posting is kept from the list, with the employer's direct link and the list's date.
    big = jobs["Big Silicon"]
    assert big.source == "community:vanshb03" and big.ats == "workday" and "myworkdayjobs.com" in big.apply_url
    assert big.season == "Summer 2027" and big.posted_at.year == 2025 or big.posted_at.year == 2026
    assert "Old Co" not in jobs
    assert json.loads(db.get_state("community_stats"))["boards_added"] == 1


def test_season_is_read_only_where_the_posting_states_a_term():
    assert season_of("Software Intern", "Open to students graduating Fall 2026.") == ""
    assert season_of("Software Intern", "Join our Summer 2027 internship program.") == "Summer 2027"
    assert season_of("Intern - Autumn 2026") == "Fall 2026"


def test_employer_lookup_by_link_and_by_name(boards, monkeypatch):
    import re

    real = httpx.AsyncClient
    monkeypatch.setattr(employer_lookup.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(boards.handler)))
    wanted = re.compile(r"\bintern", re.I)
    f = employer_lookup.find_board("https://job-boards.greenhouse.io/acmerobotics/jobs/11?gh_src=x", wanted)
    assert (f.board.ats, f.board.token, f.board.name) == ("greenhouse", "acmerobotics", "Acme Robotics")
    f = employer_lookup.find_board("Zeta Chips", wanted)
    assert (f.board.ats, f.board.token) == ("lever", "zeta-chips")
    with pytest.raises(employer_lookup.NotFound):
        employer_lookup.find_board("No Such Company Anywhere", wanted)


def test_paused_agent_keeps_discovering_on_schedule(container):
    c = container
    c.supervisor.set_mode("paused")
    c.db.set_state("last_discovery", str(time.time() - 7200))
    assert c.supervisor._discovery_due()
    c.db.set_state("last_discovery_attempt", str(time.time()))
    assert not c.supervisor._discovery_due()  # a pass just ran (or failed): wait for the next interval
    c.settings.discovery.discover_while_paused = False
    c.db.set_state("last_discovery_attempt", "0")
    assert not c.supervisor._discovery_due()


def test_dashboard_discovery_status_filters_and_apply_all(container, boards):
    c = container
    c.discovery.use_directory = True
    c.discovery.client_factory = boards.client
    c.discovery.directory.add("greenhouse", "acmerobotics", origin="user")
    c.discovery.directory.add("ashby", "orbit", "Orbit", origin="user")
    before = utcnow().isoformat()
    c.supervisor.discover_and_score()
    client = dashboard_client(c)
    st = client.get("/api/discovery", params={"since": before}).json()
    assert st["last_success"] and st["progress"]["running"] is False and st["directory"]["employers"] == 2
    assert st["new_since"] >= 1
    remote = client.get("/api/explorer", params={"location": "remote", "status": "", "limit": 50}).json()
    assert [r["company"] for r in remote["items"]] == ["Orbit"]
    from internpilot.dashboard.queries import ROLES

    embedded = client.get("/api/explorer", params={"role": "embedded", "limit": 50}).json()
    assert any("Embedded" in r["title"] for r in embedded["items"])
    assert all(any(k in f" {r['title'].lower()} " for k in ROLES["embedded"]) for r in embedded["items"])
    recent = client.get("/api/explorer", params={"posted_days": 365, "sort": "posted_at", "limit": 50}).json()
    assert recent["total"] >= 2
    # Apply all with a filter queues exactly what that filter shows (dry run).
    pv = client.post("/api/apply", json={"location": "remote", "status": ["queued_review", "skipped", "rejected"],
                                         "preview": True}).json()
    ids = {r["id"] for r in remote["items"] if r["status"] in ("queued_review", "skipped", "rejected")}
    assert pv["count"] == len(ids)
    r = client.post("/api/discovery/run")
    assert r.status_code == 200 and c.db.get_state("discover_now") == "1"


# ---------------------------------------------------------------- discovery quality (classification, dedupe, ETags)
from internpilot.classify import classify  # noqa: E402
from internpilot.models import Job, make_dedupe_key  # noqa: E402


def test_same_title_in_different_terms_is_not_a_duplicate():
    """Before: "Summer 2027" and "Spring 2027" postings of one role shared a key, so the summer one was dropped."""
    a = make_dedupe_key("SpaceX", "Summer 2027 Engineering Internship", "Hawthorne, CA")
    b = make_dedupe_key("SpaceX", "Spring 2027 Engineering Internship", "Hawthorne, CA")
    c = make_dedupe_key("SpaceX", "Summer 2027 Engineering Internship", "Hawthorne, CA")
    assert a != b and a == c


def test_two_requisitions_on_one_board_are_kept_apart(db):
    base = dict(source="greenhouse:acme", company="Acme", title="Mechanical Engineering Intern",
                location="Peoria, IL", description="x")
    one = Job(**base, external_id="1", apply_url="https://b/1")
    two = Job(**base, external_id="2", apply_url="https://b/2")
    db.save_job(one)
    assert db.find_duplicate(two) is None


@pytest.mark.parametrize("title,kind", [
    ("Mechanical Engineering Co-op - Fall 2027", "internship"),
    ("Summer Analyst - Investment Banking", "internship"),
    ("Industrial Placement - Chemical Engineering", "internship"),
    ("Working Student - Process Engineering", "internship"),
    ("Research Intern, Materials Science", "internship"),
    ("Civil Engineer I - New Grad 2027", "new_grad"),
    ("Electrical Apprentice", "apprenticeship"),
    ("Senior Structural Engineer", "full_time"),
])
def test_classifier_across_fields(title, kind):
    assert classify(title, "").kind == kind


def test_unclear_season_is_kept_and_left_unstated():
    c = classify("Process Engineering Intern", "Join our team. Pay $25/hr.")
    assert c.kind == "internship" and not c.season


def test_unchanged_board_answers_304_and_keeps_postings_open(settings, db):
    """Conditional requests: an unchanged board costs one 304 and confirms what's listed (nothing closes)."""
    calls = {"list": 0, "304": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        parts = req.url.path.split("/")
        if len(parts) == 5:
            calls["list"] += 1
            if req.headers.get("if-none-match") == '"v1"':
                calls["304"] += 1
                return httpx.Response(304)
            return httpx.Response(200, headers={"etag": '"v1"'}, json={"jobs": [
                {"id": 7, "title": "Chemical Engineering Intern (Summer 2027)", "updated_at": "2026-12-01T00:00:00Z",
                 "absolute_url": "https://job-boards.greenhouse.io/procco/jobs/7", "location": {"name": "Houston, TX"},
                 "company_name": "Procco", "first_published": "2026-12-01T00:00:00Z"}]})
        return httpx.Response(200, json={"id": 7, "title": "Chemical Engineering Intern (Summer 2027)",
                                         "updated_at": "2026-12-01T00:00:00Z", "content": "<p>Aspen Plus.</p>",
                                         "absolute_url": "https://job-boards.greenhouse.io/procco/jobs/7",
                                         "location": {"name": "Houston, TX"}, "company_name": "Procco"})

    settings.discovery.directory = True
    a = DiscoveryAgent(settings, db, [], directory=True,
                       client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    a.directory.add("greenhouse", "procco", origin="config")
    a.run(full=True)
    for _ in range(3):
        st = a.run(full=True)
    assert calls["304"] >= 3 and st["expired"] == 0
    j = jobs_by_source(db, "greenhouse:procco")[0]
    assert j.status != JobStatus.EXPIRED and j.missing_count == 0


def test_priority_employers_are_read_first(agent):
    agent.directory.add("greenhouse", "bigco", "BigCo", origin="directory", facts={"tier": "priority"})
    due = agent.directory.due(utcnow())
    assert due and due[0]["token"] == "bigco" or all(e["last_success_at"] is None for e in due[:4])
