"""Discovery fixes from the Microsoft investigation (made-up employers, no network):

* Eightfold career sites (the platform behind several large employers' own careers pages) are read through their
  public search API, paced, with a 429 waited out, and details fetched only for new postings.
* Postings that only share a generic careers link are never duplicates (and earlier such mistakes are repaired).
* Company names are cleaned of job-board wording; board slugs take the employer's published name.
* Search matches every word in any order, and says what the filters hide."""
from __future__ import annotations

import asyncio
import re

import httpx
import pytest

from internpilot.agents.discovery import DiscoveryAgent
from internpilot.dashboard import queries as Q
from internpilot.db import specific_url
from internpilot.models import Job, JobStatus, clean_company
from internpilot.sources import ats_api
from internpilot.sources.ats_api import Board, board_from_url
from internpilot.sources.community import SOURCE

HOST = "careers.zetachips.com"
WANTED = re.compile(r"\b(intern|interns|internship|co-?op)\b", re.I)


class FakeEightfold:
    """One Eightfold site: 23 postings matching "intern" (one is not an internship), 10 a page."""

    def __init__(self):
        self.positions = [{"id": 900000000 + i, "name": f"Hardware Engineering Intern {i}",
                           "standardizedLocations": ["Austin, TX, US"], "postedTs": 1796000000 + i,
                           "workLocationOption": "onsite", "positionUrl": f"/careers/job/{900000000 + i}"}
                          for i in range(22)]
        self.positions.insert(5, {"id": 900000999, "name": "Senior Hardware Engineer", "postedTs": 1})
        self.calls: list[str] = []
        self.details = 0
        self.throttle_once = True

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req.url.path)
        if req.url.host != HOST:
            return httpx.Response(404)
        if req.url.path == "/careers":
            return httpx.Response(200, text='<script>window.cfg={"x":"/api/pcsx/search?domain=zetachips.com"}</script>')
        if req.url.params.get("domain") != "zetachips.com":
            return httpx.Response(200, json={"status": 400, "error": {"message": "bad domain"}, "data": None})
        if req.url.path == "/api/pcsx/search":
            start = int(req.url.params.get("start", 0))
            if start == 10 and self.throttle_once:
                self.throttle_once = False
                return httpx.Response(429, headers={"retry-after": "0.01"}, text="Please try again later")
            return httpx.Response(200, json={"status": 200, "data": {
                "positions": self.positions[start:start + 10], "count": len(self.positions)}})
        if req.url.path == "/api/pcsx/position_details":
            self.details += 1
            pid = req.url.params["position_id"]
            return httpx.Response(200, json={"status": 200, "data": {
                "jobDescription": "<p>Verilog and FPGA work. Summer 2027 internship. $40/hour - $48/hour</p>",
                "publicUrl": f"https://{HOST}/careers/job/{pid}", "workLocationOption": "onsite"}})
        return httpx.Response(404)


@pytest.fixture(autouse=True)
def no_pacing(monkeypatch):
    monkeypatch.setattr(ats_api, "EIGHTFOLD_PACE_S", 0.0)
    ats_api._ef_domain.clear()
    ats_api._ef_last.clear()


def read(fake: FakeEightfold, known=None):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as c:
            return await ats_api.eightfold(c, Board("eightfold", HOST, "Zeta Chips"), WANTED, known or {})
    return asyncio.run(go())


def test_eightfold_site_is_read_page_by_page_with_details_only_for_new_postings():
    fake = FakeEightfold()
    res = read(fake)
    assert res.postings == 23 and len(res.jobs) == 22  # the senior role is not an internship
    j = res.jobs[0]
    assert j.source == f"eightfold:{HOST}" and j.company == "Zeta Chips" and j.ats == "eightfold"
    assert j.apply_url == f"https://{HOST}/careers/job/900000000" and j.location == "Austin, TX, US"
    assert j.season == "Summer 2027" and j.workplace == "onsite" and "Verilog" in j.description
    assert j.posted_at is not None and j.posted_at.year == 2026
    assert fake.details == 22
    # The 429 on the second page was waited out, not treated as the end of the list.
    assert not fake.throttle_once
    again = FakeEightfold()
    again.throttle_once = False
    res2 = read(again, known={str(900000000 + i): None for i in range(22)})
    assert res2.jobs == [] and len(res2.unchanged) == 22 and again.details == 0


def test_eightfold_links_name_their_site():
    assert board_from_url("https://zetachips.eightfold.ai/careers/job/446721615591") == Board(
        "eightfold", "zetachips.eightfold.ai")
    assert board_from_url(f"https://{HOST}/careers/job/1970393557044765") == Board("eightfold", HOST)
    assert board_from_url(f"https://{HOST}/careers") is None


def test_eightfold_board_runs_through_the_directory(settings, db):
    fake = FakeEightfold()
    settings.discovery.directory = True
    a = DiscoveryAgent(settings, db, [], directory=True,
                       client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)))
    # A community posting whose link is on the Eightfold site seeds the board (no list read needed).
    db.save_job(Job(source=SOURCE, external_id="c1", company="Zeta Chips", title="Hardware Engineering Intern 3",
                    location="Austin, TX", url=f"https://{HOST}/careers/job/900000003",
                    apply_url=f"https://{HOST}/careers/job/900000003"))
    assert a.seed_from_postings() == 1
    assert not a.directory.add("eightfold", "zetachips.eightfold.ai", "Zeta Chips", origin="community")  # same employer
    st = a.run(full=True)
    assert st["board_errors"] == 0 and st["new"] == 21 and st["duplicates"] == 1
    assert sum(1 for j in db.list_jobs(limit=500) if j.source == f"eightfold:{HOST}") == 22


def test_a_shared_careers_link_alone_never_makes_a_duplicate(settings, db):
    generic = "https://careers.bigco.example/careers"
    assert not specific_url(generic) and specific_url("https://boards.greenhouse.io/acme/jobs/4012345")
    assert specific_url("https://x.example/job/US-Austin/Intern_R12345") and not specific_url("")
    a = DiscoveryAgent(settings, db, [])
    assert a.ingest(Job(source="community:x", external_id="1", company="BigCo", title="Software Intern, Cloud",
                        location="Seattle, WA", apply_url=generic)) == "new"
    assert a.ingest(Job(source="community:x", external_id="2", company="BigCo", title="Software Intern, Security",
                        location="Seattle, WA", apply_url=generic)) == "new"
    same = "https://careers.bigco.example/careers/job/123456789"
    a.ingest(Job(source="community:x", external_id="3", company="BigCo", title="Data Intern", apply_url=same))
    assert a.ingest(Job(source="eightfold:y", external_id="9", company="BigCo", title="Data Intern (Summer)",
                        location="Remote", apply_url=same)) == "duplicates"


def test_earlier_generic_link_duplicates_are_repaired(settings, db):
    generic = "https://careers.bigco.example/careers"
    first = Job(source="community:x", external_id="1", company="BigCo", title="Software Intern, Cloud",
                apply_url=generic, status=JobStatus.QUEUED_REVIEW)
    db.save_job(first)
    wrong = Job(source="community:x", external_id="2", company="BigCo", title="Software Intern, Security",
                apply_url=generic, status=JobStatus.DUPLICATE, duplicate_of=first.id)
    db.save_job(wrong)
    a = DiscoveryAgent(settings, db, [])
    assert a.repair_generic_duplicates() == 1
    fixed = db.get_job(wrong.id)
    assert fixed is not None and fixed.status == JobStatus.NEW and fixed.duplicate_of is None
    assert a.repair_generic_duplicates() == 0


def test_company_names_lose_board_wording_and_slugs_take_published_names(settings, db):
    assert clean_company("Raft Company Website") == "Raft"
    assert clean_company("Astera Labs Early Career - North America 2027") == "Astera Labs"
    assert clean_company("Jobs at UHS") == "UHS" and clean_company("Zynga Early Careers") == "Zynga"
    assert clean_company("Student Program Job Board") == "Student Program Job Board"  # nothing would be left
    assert clean_company("Microsoft") == "Microsoft" and clean_company("Job Corps") == "Job Corps"
    a = DiscoveryAgent(settings, db, [])
    db.save_job(Job(source="greenhouse:raft", external_id="1", company="Raft Company Website", title="Data Intern"))
    db.save_job(Job(source="lever:acme", external_id="2", company="acme", title="Hardware Intern"))
    a.directory.add("lever", "acme", "acme", origin="config")
    assert a.repair_company_names() == 1
    assert a.adopt_names({"acme": "Acme Robotics"}) == 1
    names = {j.company for j in db.list_jobs(limit=10)}
    assert names == {"Raft", "Acme Robotics"}


def test_search_matches_every_word_and_reports_what_filters_hide(settings, db):
    for i, (title, status) in enumerate([("Software Engineer Intern", JobStatus.QUEUED_REVIEW),
                                          ("Research Intern - Systems", JobStatus.SKIPPED),
                                          ("Data Intern", JobStatus.DUPLICATE)]):
        db.save_job(Job(source="t", external_id=str(i), company="Megasoft", title=title, location="Redmond, WA",
                        status=status))
    assert Q.search_terms("Megasoft internships") == ["megasoft"]
    assert Q.search_terms("internships") == ["internships"]
    assert Q.search_terms("NVIDIA Corporation") == ["nvidia"]
    page = Q.jobs_page(db, f=Q.Filters(q="Megasoft internships", status=Q.ELIGIBLE))
    assert page["total"] == 1
    s = page["search"]
    assert s["matched"] == 3 and s["hidden"] == 2 and s["by_status"]["skipped"] == 1
    assert Q.jobs_page(db, f=Q.Filters(q="research redmond megasoft"))["total"] == 1
    none = Q.jobs_page(db, f=Q.Filters(q="Nobody Labs"))["search"]
    assert none["matched"] == 0 and none["employers"] == []


def test_no_client_follows_a_redirect_onto_workday():
    """A careers page that redirects to a Workday site is refused on the redirect, before anything is sent there."""
    import httpx

    from internpilot.sources import policy

    def handler(req):
        if req.url.host == "careers.example.com":
            return httpx.Response(302, headers={"location": "https://acme.wd5.myworkdayjobs.com/en-US/careers"})
        raise AssertionError(f"contacted {req.url.host}")

    c = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks=policy.SYNC_HOOKS)
    with pytest.raises(policy.BlockedHost):
        c.get("https://careers.example.com/jobs")


def test_employer_directory_parses_and_never_marks_workday_supported():
    from internpilot.sources import directory

    emps = directory.load()
    assert len(emps) >= 400
    for e in emps:
        for s in e.supported:
            assert s.ats != "workday" and "myworkdayjobs" not in s.token
        if not e.supported:
            assert e.limitations, e.name          # an employer we can't read always says why
