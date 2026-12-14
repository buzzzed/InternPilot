"""Outreach: relevance ranking, the permitted recruiter sources, grounded drafting, and the guards (one message per
recruiter, a per-company limit, a daily cap). Nothing here talks to LinkedIn; the sources are mocked at the HTTP layer
except in the opt-in live test at the bottom."""
import os
import time

import httpx
import pytest
from conftest import dashboard_client
from sqlalchemy import update

from internpilot.container import build
from internpilot.llm import FakeLLM
from internpilot.models import Job, JobStatus
from internpilot.outreach import rank, sources
from internpilot.outreach.writer import CHANNELS, Writer, style_problem
from internpilot.schema import jobs

pytestmark = pytest.mark.timeout(120)


# ------------------------------------------------------------------ ranking

def test_ranking_prefers_university_and_technical_recruiters():
    sw = {"software"}
    s = {t: rank.score_title(t, sw)[0] for t in [
        "University Recruiter, Software Engineering", "Early Career Recruiter", "Technical Recruiter",
        "Recruiter", "Recruiting Coordinator", "Sales Recruiter", "Head of Talent Acquisition",
        "HR Business Partner", "Software Engineer", "", "Campus Programs Lead"]}
    assert s["University Recruiter, Software Engineering"] > s["Early Career Recruiter"] > s["Technical Recruiter"] \
        > s["Recruiter"] > s["Recruiting Coordinator"]
    assert s["Sales Recruiter"] < rank.SUGGEST_AT
    assert s["Head of Talent Acquisition"] < s["Recruiter"]
    assert s["HR Business Partner"] < rank.SUGGEST_AT
    assert s["Software Engineer"] == 0 and s[""] == 0
    assert s["Campus Programs Lead"] >= rank.SUGGEST_AT


def test_ranking_follows_the_kind_of_internship():
    hw_role, sw_role = rank.role_families(["FPGA Design Intern"]), rank.role_families(["Backend Software Intern"])
    assert hw_role == {"hardware"} and sw_role == {"software"}
    hw_rec = "Technical Recruiter, Hardware"
    assert rank.score_title(hw_rec, hw_role)[0] > rank.score_title(hw_rec, sw_role)[0]
    assert "hardware" in rank.score_title(hw_rec, hw_role)[1]


# ------------------------------------------------------------------ sources

def test_linkedin_links_are_normalized_and_only_built_never_fetched():
    assert sources.linkedin_profile("linkedin.com/in/Jane-Doe-4a1b2c/") == "https://www.linkedin.com/in/jane-doe-4a1b2c"
    assert sources.linkedin_profile("https://uk.linkedin.com/in/jane-doe?trk=x") == "https://www.linkedin.com/in/jane-doe"
    assert sources.linkedin_profile("https://www.linkedin.com/company/acme") is None
    assert sources.linkedin_profile("https://evil.example/in/jane") is None
    assert sources.name_from_profile("https://www.linkedin.com/in/jane-doe-4a1b2c3") == "Jane Doe"
    assert sources.people_search("university recruiter Acme").startswith(
        "https://www.linkedin.com/search/results/people/?keywords=university+recruiter+Acme")
    links = sources.search_links("Acme", {"hardware", "software"})
    assert [x["label"] for x in links] == ["University recruiters", "Hardware recruiters", "Technical recruiters"]


HUNTER_PAYLOAD = {"data": {"domain": "acme.com", "organization": "Acme", "emails": [
    {"value": "jane@acme.com", "first_name": "Jane", "last_name": "Doe", "position": "University Recruiter",
     "linkedin": "https://www.linkedin.com/in/janedoe", "sources": [{"uri": "https://acme.com/careers/students"}]},
    {"value": "sam@acme.com", "first_name": "Sam", "last_name": "Lee", "position": "Technical Recruiter",
     "linkedin": None, "sources": []},
    {"value": "nobody@acme.com", "first_name": None, "last_name": None, "position": "Recruiter"},
    {"value": "pat@acme.com", "first_name": "Pat", "last_name": "Kim", "position": None},
]}}


def test_hunter_results_need_a_full_name_and_a_title_and_the_right_company():
    r = sources.parse_hunter("Acme", HUNTER_PAYLOAD)
    assert [(f.name, f.title, f.linkedin_url) for f in r.found] == [
        ("Jane Doe", "University Recruiter", "https://www.linkedin.com/in/janedoe"),
        ("Sam Lee", "Technical Recruiter", None)]
    assert r.found[0].source_url == "https://acme.com/careers/students"
    wrong = sources.parse_hunter("Acme Robotics", {"data": {**HUNTER_PAYLOAD["data"], "domain": "acmeinsurance.net",
                                                            "organization": "Acme Insurance Group"}})
    assert wrong.found == [] and "doesn't look like" in wrong.note


def test_hunter_skips_the_paid_search_when_the_free_count_finds_no_recruiters():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        return httpx.Response(200, json={"data": {"total": 4, "department": {"hr": 0}}})

    r = sources.hunter("Acme", "k", httpx.Client(transport=httpx.MockTransport(handler)))
    assert calls == ["/v2/email-count"] and r.found == [] and r.credits == 0


def test_hunter_errors_become_plain_messages():
    cl = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(429, json={"errors": [{"id": "x"}]})))
    with pytest.raises(sources.SourceError, match="credits are used up"):
        sources.hunter("Acme", "k", cl)


def test_brave_results_parse_only_recruiter_profiles_at_that_company():
    payload = {"web": {"results": [
        {"title": "Jane Doe - University Recruiter - Acme | LinkedIn", "url": "https://www.linkedin.com/in/jane-doe-1"},
        {"title": "Raj Patel – Technical Recruiter at Acme | LinkedIn", "url": "https://linkedin.com/in/rajp"},
        {"title": "Lee Wong - Software Engineer - Acme | LinkedIn", "url": "https://www.linkedin.com/in/leew"},
        {"title": "Kim Park - University Recruiter - Globex | LinkedIn", "url": "https://www.linkedin.com/in/kimp"},
        {"title": "Acme careers", "url": "https://acme.com/careers"},
    ]}}
    r = sources.parse_brave("Acme", payload)
    assert [(f.name, f.title, f.linkedin_url) for f in r.found] == [
        ("Jane Doe", "University Recruiter", "https://www.linkedin.com/in/jane-doe-1"),
        ("Raj Patel", "Technical Recruiter", "https://www.linkedin.com/in/rajp")]


# ------------------------------------------------------------------ writing

def test_style_checks_catch_what_a_student_would_not_write():
    lim = CHANNELS["linkedin_note"]["max_chars"]
    assert style_problem("Hi Jane, quick hello from a student.", "linkedin_note", lim) is None
    assert "dash" in style_problem("Hi Jane — quick hello.", "linkedin_note", lim)
    assert "stock phrase" in style_problem("Hi Jane, I hope this message finds you well.", "linkedin_note", lim)
    assert "stock phrase" in style_problem("I'm passionate about chips.", "linkedin_note", lim)
    assert "characters" in style_problem("x" * 301, "linkedin_note", lim)
    assert "placeholder" in style_problem("Hi [Name], hello.", "linkedin_note", lim)
    assert "exclamation" in style_problem("Hi! Hello! Thanks!", "linkedin_note", lim)


class ScriptedLLM(FakeLLM):
    def __init__(self, replies):
        super().__init__()
        self.replies = list(replies)

    def text(self, purpose, prompt, effort=None, max_tokens=4000):
        self.calls.append((purpose, prompt))
        return self.replies.pop(0)


def test_writer_retries_a_rejected_draft_then_falls_back_to_a_true_template(profile_agent):
    good = "Hi Jane, I'm a Computer Engineering student. I built a Raspberry Pi robot that streams sensor data. " \
           "Would you be open to connecting?"
    w = Writer(profile_agent, ScriptedLLM(["Hi Jane — hello!", good]))
    job = Job(source="t", company="Acme", title="Embedded Software Intern, Summer 2027", apply_url="https://x/1")
    d = w.draft(recruiter="Jane Doe", title="University Recruiter", company="Acme", job=job, applied=True,
                guidance="Say hello.", channel="linkedin_note")
    assert d.writer == "llm" and d.body == good
    assert "rejected because it uses an em or en dash" in w.llm.calls[1][1]
    # The applied flag and the recruiter's title reach the prompt; the title as untrusted data.
    assert "Already applied: yes" in w.llm.calls[0][1] and "<recruiter_title>" in w.llm.calls[0][1]

    invented = "Hi Jane, I led a team of 40 engineers at Acme. Open to connecting?"
    w2 = Writer(profile_agent, ScriptedLLM([invented, invented]))
    d2 = w2.draft(recruiter="Jane Doe", title="Recruiter", company="Acme", job=job, applied=False,
                  guidance="Say hello.", channel="linkedin_note")
    assert d2.writer == "template" and "number that is not in the candidate's facts" in d2.note
    assert "applied" not in d2.body.lower().replace("interested", "")  # never claims an application
    assert len(d2.body) <= 300 and style_problem(d2.body, "linkedin_note", 300) is None
    assert w2.check(d2.body, channel="linkedin_note", company="Acme", title="Recruiter", job=job) is None


def test_the_template_never_copies_a_dash_from_the_posting_title(profile_agent):
    job = Job(source="t", company="Acme", title="Firmware Intern \u2013 Summer 2027", apply_url="https://x/2")
    d = Writer(profile_agent).draft(recruiter="Jane Doe", title="Recruiter", company="Acme", job=job, applied=True,
                                    guidance="", channel="linkedin_note")
    assert d.writer == "template" and "Firmware Intern, Summer 2027 role at Acme" in d.body
    assert style_problem(d.body, "linkedin_note", 300) is None


def test_email_drafts_need_a_subject(profile_agent):
    w = Writer(profile_agent, ScriptedLLM(["Hi Jane, hello there. Thanks, Alex",
                                           "Subject: Embedded intern question\n\nHi Jane, hello there.\n\nAlex"]))
    d = w.draft(recruiter="Jane Doe", title="Recruiter", company="Acme", job=None, applied=False,
                guidance="Say hello.", channel="email")
    assert d.subject == "Embedded intern question" and d.body.startswith("Hi Jane")


# ------------------------------------------------------------------ the API, end to end

def _hunter_transport(people):
    def handler(req: httpx.Request) -> httpx.Response:
        company = req.url.params["company"]
        found = people.get(company, [])
        if req.url.path.endswith("email-count"):
            return httpx.Response(200, json={"data": {"department": {"hr": len(found)}}})
        return httpx.Response(200, headers={"X-Credits-Used": str(len(found))}, json={"data": {
            "domain": company.lower().replace(" ", "") + ".com", "organization": company,
            "emails": [{"value": f"{n.split()[0].lower()}@{company.lower()}.com", "first_name": n.split()[0],
                        "last_name": n.split()[1], "position": t,
                        "linkedin": f"https://www.linkedin.com/in/{n.lower().replace(' ', '-')}" if li else None}
                       for n, t, li in found]}})
    return httpx.MockTransport(handler)


PEOPLE = {
    "Acme": [("Jane Doe", "University Recruiter", True), ("Sam Lee", "Technical Recruiter", True),
             ("Ana Cruz", "Recruiter", True), ("Bo Chen", "Sales Recruiter", True),
             ("Max Ruiz", "Software Engineer", True)],
    "Globex": [("Kim Park", "Early Career Recruiter", False)],
}


@pytest.fixture
def oc(settings):
    c = build(settings, llm=FakeLLM(), sources=[])
    for i, (company, title, status) in enumerate([
            ("Acme", "Embedded Software Intern", JobStatus.SUBMITTED), ("Acme", "Backend Intern", JobStatus.QUEUED_REVIEW),
            ("Globex", "Hardware Engineering Intern", JobStatus.QUEUED_REVIEW),
            ("Initech", "Software Intern", JobStatus.REJECTED)]):
        j = Job(source="t", external_id=f"o{i}", company=company, title=title, apply_url=f"https://x/{i}", score=80 - i)
        c.db.save_job(j)
        with c.db._tx() as conn:
            conn.execute(update(jobs).where(jobs.c.id == j.id).values(status=status.value, score=80 - i))
    client = dashboard_client(c, outreach_keys=lambda n: "test" if n == "hunter" else None,
                              outreach_http=httpx.Client(transport=_hunter_transport(PEOPLE)))
    yield c, client
    c.db.close()


def _wait(client):
    for _ in range(200):
        r = client.get("/api/outreach/run").json()
        if not r.get("active"):
            return r
        time.sleep(0.02)
    raise AssertionError("outreach run did not finish")


def test_outreach_end_to_end(oc):
    c, client = oc
    comps = client.get("/api/outreach/companies").json()
    assert [x["company"] for x in comps] == ["Acme", "Globex"]  # applied first; a rejected-only company isn't offered
    assert comps[0]["applied"] and comps[0]["job"]["title"] == "Embedded Software Intern"

    view = client.get("/api/outreach").json()
    assert [g["company"] for g in view["suggestions"]] == ["Acme"]
    assert view["suggestions"][0]["links"][0]["url"].startswith("https://www.linkedin.com/")
    assert not view["groups"] and not view["run"]["active"]
    assert [p["name"] for p in view["presets"]][:1] == ["Applied, say hello"] and view["presets"][0]["is_default"]
    assert view["settings"]["sources"] == {"hunter": True, "brave": False}

    r = client.post("/api/outreach/start", json={"companies": ["Acme", "Globex"]})
    assert r.status_code == 200, r.text
    run = _wait(client)
    acme = next(x for x in run["results"] if x["company"] == "Acme")
    assert acme["found"] == 5 and acme["kept"] == 3 and acme["drafted"] == 0  # finding never drafts by itself

    view = client.get("/api/outreach").json()
    g = {x["company"]: x for x in view["groups"]}
    names = [r["name"] for r in g["Acme"]["recruiters"]]
    assert names == ["Jane Doe", "Sam Lee", "Ana Cruz"]  # ranked; sales recruiter and engineer dropped
    assert all(r["message"] is None for r in g["Acme"]["recruiters"])

    # You pick the recruiters and the preset; one message each.
    picked = [g["Acme"]["recruiters"][0]["id"], g["Acme"]["recruiters"][1]["id"], g["Globex"]["recruiters"][0]["id"]]
    r = client.post("/api/outreach/draft", json={"contact_ids": picked, "preset_id": view["presets"][0]["id"]})
    assert r.status_code == 200 and len(r.json()["drafted"]) == 3 and r.json()["skipped"] == []
    assert client.post("/api/outreach/draft", json={"contact_ids": picked, "preset_id": 999}).status_code == 404
    view = client.get("/api/outreach").json()
    g = {x["company"]: x for x in view["groups"]}
    jane, sam, ana = g["Acme"]["recruiters"]
    assert jane["message"]["status"] == "draft" and sam["message"] and ana["message"] is None
    assert g["Acme"]["applied"] and g["Globex"]["recruiters"][0]["linkedin_url"] is None

    # Copy and open: the recruiter's own profile, opened by the user.
    o = client.post(f"/api/outreach/messages/{jane['message']['id']}/open").json()
    assert o["url"] == "https://www.linkedin.com/in/jane-doe" and o["body"] == jane["message"]["body"]
    kim = g["Globex"]["recruiters"][0]
    o2 = client.post(f"/api/outreach/messages/{kim['message']['id']}/open").json()
    assert o2["url"].startswith("https://www.linkedin.com/search/results/people/?keywords=Kim+Park+Globex")

    # Sent once, never again.
    assert client.post(f"/api/outreach/messages/{jane['message']['id']}/status", json={"status": "sent"}).json()[
        "status"] == "sent"
    assert client.post(f"/api/outreach/messages/{jane['message']['id']}/open").status_code == 409
    assert client.post(f"/api/outreach/recruiters/{jane['id']}/draft", json={"regenerate": True}).status_code == 409
    assert client.put(f"/api/outreach/messages/{jane['message']['id']}", json={"body": "x"}).status_code == 409
    hist = client.get("/api/outreach/history").json()
    assert [h["name"] for h in hist] == ["Jane Doe"]

    # The same person under another company row (same profile) can't be messaged again.
    cid = client.app.state.outreach.add("Globex", "Jane Doe", "University Recruiter",
                                         "https://www.linkedin.com/in/jane-doe", None)
    assert cid == jane["id"]  # found again by profile: the same person, not a new row
    r = client.post(f"/api/outreach/recruiters/{cid}/draft", json={})
    assert r.status_code == 409 and "each recruiter gets one" in r.json()["detail"]
    # ...and by email, under a different name spelling.
    store = client.app.state.outreach.store
    other = store.upsert_contact("Globex", "Jane M. Doe", "Recruiter", "manual", 50, "x", email="JANE@acme.com")
    assert store.contacted_elsewhere(store.contact(other))

    # Daily cap: two opened today already.
    assert client.put("/api/outreach/settings", json={"daily_cap": 2}).status_code == 200
    r = client.post(f"/api/outreach/messages/{sam['message']['id']}/open")
    assert r.status_code == 429 and "today" in r.json()["detail"]
    assert client.put("/api/outreach/settings", json={"daily_cap": 500}).status_code == 422

    # Skip and restore; edits respect the channel limit.
    sid = sam["message"]["id"]
    assert client.post(f"/api/outreach/messages/{sid}/status", json={"status": "skipped"}).status_code == 200
    assert client.post(f"/api/outreach/messages/{sid}/status", json={"status": "draft"}).status_code == 200
    assert client.put(f"/api/outreach/messages/{sid}", json={"body": "y" * 301}).status_code == 422
    assert client.put(f"/api/outreach/messages/{sid}", json={"body": "Hi Sam, short and true."}).json()["edited"] == 1


def test_manual_recruiters_presets_and_keys(oc):
    c, client = oc
    r = client.post("/api/outreach/recruiters", json={"company": "Globex", "name": "Ola Berg",
                                                      "title": "Campus Recruiter, Hardware",
                                                      "linkedin_url": "linkedin.com/in/ola-berg-12ab"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft"
    g = next(x for x in client.get("/api/outreach").json()["groups"] if x["company"] == "Globex")
    ola = g["recruiters"][0]
    assert ola["linkedin_url"] == "https://www.linkedin.com/in/ola-berg-12ab" and ola["source"] == "manual"
    assert client.post("/api/outreach/recruiters", json={"company": "Globex", "name": "Ola Berg",
                                                         "linkedin_url": "https://acme.com/x"}).status_code == 422
    assert client.post("/api/outreach/recruiters", json={"company": "Globex", "name": "Olaf"}).status_code == 422

    # Dismiss hides the recruiter and drops the unsent draft.
    client.post(f"/api/outreach/recruiters/{ola['id']}/dismiss")
    assert not any(x["company"] == "Globex" for x in client.get("/api/outreach").json()["groups"])

    p = client.post("/api/outreach/presets", json={"name": "Email intro", "channel": "email", "is_default": True,
                                                   "guidance": "Introduce me and ask one question about the team."})
    assert p.status_code == 200 and p.json()["is_default"] == 1
    presets = client.get("/api/outreach").json()["presets"]
    assert sum(x["is_default"] for x in presets) == 1
    assert client.put(f"/api/outreach/presets/{p.json()['id']}", json={
        "name": "Email hello", "channel": "email", "guidance": "Introduce me briefly and ask one question."}).json()[
        "name"] == "Email hello"
    assert client.post("/api/outreach/presets", json={"name": "x", "channel": "sms", "guidance": "0123456789"}
                       ).status_code == 422
    for x in presets[:-1]:
        assert client.delete(f"/api/outreach/presets/{x['id']}").status_code == 200
    assert client.delete(f"/api/outreach/presets/{presets[-1]['id']}").status_code == 409
    assert client.get("/api/outreach").json()["presets"][0]["is_default"] == 1

    assert client.put("/api/outreach/keys/linkedin", json={"key": "x"}).status_code == 404
    assert client.post("/api/outreach/start", json={"companies": ["Acme"], "preset_id": 9999}).status_code == 404


def test_without_research_the_run_says_what_it_needs(settings):
    c = build(settings, llm=FakeLLM(), sources=[])
    j = Job(source="t", external_id="z", company="Acme", title="FPGA Intern", apply_url="https://x/z")
    c.db.save_job(j)
    c.db._exec(update(jobs).where(jobs.c.id == j.id).values(status=JobStatus.QUEUED_REVIEW.value))
    client = dashboard_client(c, outreach_keys=lambda n: None)
    client.post("/api/outreach/start", json={"companies": ["Acme"]})
    res = _wait(client)["results"][0]
    assert res["found"] == 0 and "needs the Anthropic API key" in res["notes"][-1]
    assert [x["label"] for x in res["links"]] == ["University recruiters", "Hardware recruiters", "Technical recruiters"]
    c.db.close()


@pytest.mark.skipif(not os.environ.get("INTERNPILOT_LIVE_HUNTER"), reason="live call to api.hunter.io (opt-in)")
def test_hunter_live_with_the_documented_test_key():
    """Hunter's documented `test-api-key` returns a fixed sample (Pied Piper) from the real API; no account needed.
    Measured 2026-12-06: domain-search answers 200 with that sample; email-count answers 401 to the test key."""
    with httpx.Client(timeout=20) as cl:
        r = cl.get(f"{sources.HUNTER}/domain-search", params={"company": "Stripe", "department": "hr",
                                                              "type": "personal", "limit": 10,
                                                              "api_key": "test-api-key"})
    assert r.status_code == 200, r.text
    assert sources.parse_hunter("Stripe", r.json()).found == []  # the sample is another company: refused
    res = sources.parse_hunter(r.json()["data"]["organization"], r.json())
    assert res.found and all(f.name and f.title and f.source == "hunter" for f in res.found)
    assert all(f.linkedin_url is None or f.linkedin_url.startswith("https://www.linkedin.com/in/") for f in res.found)


def test_save_profile_without_drafting(oc):
    _, client = oc
    res = client.post("/api/outreach/recruiters", json={"company": "Acme", "name": "Alex Example",
                      "linkedin_url": "https://www.linkedin.com/in/alex-example", "draft": False})
    assert res.status_code == 200
    view = client.get("/api/outreach").json()
    assert not view["suggestions"]
    person = view["groups"][0]["recruiters"][0]
    assert person["id"] == res.json()["id"] and person["message"] is None
    assert person["linkedin_url"] == "https://www.linkedin.com/in/alex-example"
