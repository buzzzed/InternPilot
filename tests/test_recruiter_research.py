"""Recruiter research: the model's report is only a claim, and plain code checks every person against the search
results it actually received. The model is faked here (no network); the real runs are recorded in
DEVELOPMENT_PROGRESS.md."""
import json
import time
from types import SimpleNamespace as NS

import pytest
from conftest import dashboard_client
from sqlalchemy import update

from internpilot.container import build
from internpilot.llm import FakeLLM, LLMUnavailable
from internpilot.models import Job, JobStatus
from internpilot.outreach.research import Researcher, names_match, split_result_title, verify
from internpilot.schema import jobs

pytestmark = pytest.mark.timeout(120)
FAM = {"software", "hardware"}

RESULTS = {
    "https://www.linkedin.com/in/jane-doe-12ab/": "Jane Doe - University Recruiter - Acme | LinkedIn",
    "https://www.linkedin.com/in/samlee/": "Sam Lee - Acme",
    "https://www.linkedin.com/in/bo-chen/": "Bo Chen - Software Engineer @ Acme",
    "https://www.linkedin.com/in/ola-berg/": "Ola Berg - Former Recruiter at Acme",
    "https://www.linkedin.com/in/priya-n/": "Priya Nair - Campus Recruiter - Acme",
    "https://www.linkedin.com/in/kim-park/": "Kimberly Park - Technical Recruiter at Globex",
    "https://www.linkedin.com/in/dan-ruiz/": "Dan Ruiz - Sales Recruiter - Acme",
    "https://acme.com/careers/meet-the-team": "Meet our university recruiting team | Acme",
    "https://www.linkedin.com/posts/new-hire_thanks-jane": "Thanks to Jane Doe, my recruiter at Acme",
}


def person(name, url, title, **kw):
    return {"name": name, "linkedin_url": url, "title": title, "location": kw.get("location", "Austin, TX"),
            "focus": kw.get("focus", "university"), "evidence_urls": kw.get("evidence", [url]),
            "current_evidence": "shown at Acme", "doubts": kw.get("doubts", "")}


def test_name_matching_and_result_titles():
    assert names_match("Maria Angelica (Leah) Marco", "Maria Angelica (Leah) Marco")
    assert names_match("Leah Marco", "Maria Angelica (Leah) Marco")
    assert names_match("José Álvarez", "Jose Alvarez, SHRM-CP")
    assert not names_match("Jane Doe", "Jane Smith")
    assert not names_match("Jane", "Jane Doe")
    assert split_result_title("Jane Doe - University Recruiter - Acme | LinkedIn") == \
        ("Jane Doe", ["University Recruiter", "Acme"])


def test_verify_keeps_only_what_the_results_show():
    report = {"recruiters": [
        person("Jane Doe", "https://www.linkedin.com/in/jane-doe-12ab",
               "University Recruiter", evidence=["https://www.linkedin.com/in/jane-doe-12ab",
                                                 "https://acme.com/careers/meet-the-team/",
                                                 "https://made-up.example.com/jane"]),
        person("Sam Lee", "https://linkedin.com/in/samlee", "Technical Recruiter", focus="technical"),
        person("Invented Person", "https://www.linkedin.com/in/invented-person", "University Recruiter"),
        person("John Wrong", "https://www.linkedin.com/in/priya-n", "Campus Recruiter"),
        person("Ola Berg", "https://www.linkedin.com/in/ola-berg", "Recruiter"),
        person("Bo Chen", "https://www.linkedin.com/in/bo-chen", "University Recruiter"),
        person("Kimberly Park", "https://www.linkedin.com/in/kim-park", "Technical Recruiter", location="Bengaluru, India"),
        person("Dan Ruiz", "https://www.linkedin.com/in/dan-ruiz", "Sales Recruiter"),
        # The search result's headline outranks a wrong title in the model's report.
        person("Priya Nair", "https://www.linkedin.com/in/priya-n", "Sales Recruiter"),
    ]}
    kept, dropped = verify(report, RESULTS, "Acme", FAM)
    by = {c.name: c for c in kept}
    assert list(by) == ["Jane Doe", "Priya Nair", "Sam Lee", "Bo Chen"]  # verified first, unconfirmed last

    jane = by["Jane Doe"]
    assert jane.confidence == "verified" and jane.linkedin_url == "https://www.linkedin.com/in/jane-doe-12ab"
    assert [e["url"] for e in jane.evidence] == ["https://www.linkedin.com/in/jane-doe-12ab",
                                                 "https://acme.com/careers/meet-the-team"]  # made-up URL removed
    assert any("company site acme.com" in c for c in jane.checks)
    assert by["Sam Lee"].confidence == "likely"  # headline shows Acme, nothing else corroborates
    assert by["Bo Chen"].confidence == "unconfirmed" and any("non-recruiting job" in c for c in by["Bo Chen"].checks)

    why = {d["name"]: d["why"] for d in dropped}
    assert "never appeared" in why["Invented Person"]
    assert "names 'Priya Nair'" in why["John Wrong"]
    assert "former" in why["Ola Berg"]
    assert "outside the US" in why["Kimberly Park"]
    assert "not an engineering or student recruiter" in why["Dan Ruiz"]


def test_a_small_companys_head_of_talent_is_kept():
    results = {"https://www.linkedin.com/in/morgan-r/": "Morgan Reyes - Photonix Labs",
               "https://photonixlabs.example/careers/": "Careers at Photonix Labs"}
    report = {"recruiters": [person("Morgan Reyes", "https://www.linkedin.com/in/morgan-r",
                                    "Sr Director of Talent Acquisition", focus="general",
                                    evidence=["https://photonixlabs.example/careers/"])]}
    kept, _ = verify(report, results, "Photonix Labs", FAM)
    assert len(kept) == 1 and kept[0].confidence == "verified"


# ------------------------------------------------------------------ the research loop, with a fake model

def block(type_, **kw):
    return NS(type=type_, **kw)


def response(content, stop, searches=0, model="claude-opus-5-5"):
    usage = NS(input_tokens=10_000, output_tokens=500, cache_read_input_tokens=0, cache_creation_input_tokens=0,
               server_tool_use=NS(web_search_requests=searches))
    return NS(content=content, stop_reason=stop, usage=usage, model=model)


def search_result(url, title):
    return NS(type="web_search_result", url=url, title=title, page_age=None)


class ResearchLLM(FakeLLM):
    """FakeLLM (for drafting) plus scripted research turns."""

    def __init__(self, turns, db=None):
        super().__init__(db)
        self._client = object()
        self.turns = list(turns)
        self.by_company = {}  # company -> its own scripted turns, for runs that research companies in parallel
        self.requests = []
        self.cfg = NS(web_search_per_k=10.0)

    def tool_turn(self, purpose, system, messages, tools, effort="medium", max_tokens=16000, allowance=None):
        self.requests.append({"purpose": purpose, "messages": list(messages), "tools": tools, "allowance": allowance})
        first = str(messages[0]["content"])
        queue = next((q for name, q in self.by_company.items() if name in first and q), self.turns)
        if not queue:
            raise LLMUnavailable("no more scripted turns")
        t = queue.pop(0)
        if isinstance(t, Exception):
            raise t
        return t

    @staticmethod
    def searches(usage):
        return usage.server_tool_use.web_search_requests

    def price(self, model):
        return (4.0, 20.0)


def acme_turns():
    first = response([
        block("server_tool_use", name="web_search", input={"query": 'site:linkedin.com/in "university recruiter" "Acme"'}),
        block("web_search_tool_result", content=[search_result(u, t) for u, t in RESULTS.items()]),
    ], "pause_turn", searches=6)
    second = response([
        block("tool_use", name="report_recruiters", input={"notes": "Two recruiters found.", "recruiters": [
            person("Jane Doe", "https://www.linkedin.com/in/jane-doe-12ab", "University Recruiter",
                   evidence=["https://acme.com/careers/meet-the-team"]),
            person("Invented Person", "https://www.linkedin.com/in/nobody", "Technical Recruiter")]}),
    ], "tool_use", searches=2)
    return [first, second]


def test_research_continues_paused_turns_and_counts_cost():
    llm = ResearchLLM(acme_turns())
    r = Researcher(llm, allowance=5.0).run("Acme", ["Embedded Software Intern"], applied=True)
    assert r.status == "ok" and [c.name for c in r.candidates] == ["Jane Doe"]
    assert r.dropped == [{"name": "Invented Person", "why": "its LinkedIn link never appeared in the search results"}]
    assert r.searches == 8 and r.input_tokens == 20_000 and r.output_tokens == 1000
    assert r.cost_usd == pytest.approx(20_000 / 1e6 * 4 + 1000 / 1e6 * 20 + 8 * 0.01)
    assert r.queries == ['site:linkedin.com/in "university recruiter" "Acme"']
    # The paused turn is sent back unchanged; the request names the roles and says the student applied.
    assert len(llm.requests) == 2 and llm.requests[1]["messages"][-1]["role"] == "assistant"
    assert "applied to: Embedded Software Intern" in llm.requests[0]["messages"][0]["content"]
    assert llm.requests[0]["allowance"] == 5.0
    assert {t.get("type", t.get("name")) for t in llm.requests[0]["tools"]} == {"web_search_20260209",
                                                                              "report_recruiters"}


def test_research_nudges_once_then_gives_up_cleanly():
    llm = ResearchLLM([response([block("text", text="Done.")], "end_turn"),
                       response([block("text", text="Still done.")], "end_turn")])
    r = Researcher(llm).run("Acme")
    assert r.status == "no_report" and r.candidates == [] and len(llm.requests) == 2
    assert "report_recruiters" in llm.requests[1]["messages"][-1]["content"]

    r2 = Researcher(ResearchLLM([LLMUnavailable("today's $5.00 allowance for this is used up")])).run("Acme")
    assert r2.status == "unavailable" and "allowance" in r2.notes


# ------------------------------------------------------------------ the service and API, end to end

@pytest.fixture
def rc(settings):
    llm = ResearchLLM([])
    c = build(settings, llm=llm, sources=[])
    llm.db = c.db
    j = Job(source="t", external_id="r1", company="Acme", title="Embedded Software Intern", apply_url="https://x/r1")
    c.db.save_job(j)
    with c.db._tx() as conn:
        conn.execute(update(jobs).where(jobs.c.id == j.id).values(status=JobStatus.SUBMITTED.value, score=90))
    client = dashboard_client(c, outreach_keys=lambda n: None)
    yield c, client, llm
    c.db.close()


def _wait(client, path="/api/outreach/run", key=None):
    """Until the background run finishes (a deadline, not a count: CI's PostgreSQL job is much slower)."""
    end = time.monotonic() + 60
    while time.monotonic() < end:
        r = client.get(path).json()
        if not (r[key] if key else r).get("active"):
            return r
        time.sleep(0.05)
    raise AssertionError("outreach run did not finish")


def test_find_recruiters_verify_pick_and_draft(rc):
    c, client, llm = rc
    # Researched in parallel, so each company gets its own script (a shared queue would depend on thread timing).
    llm.by_company = {"Acme": acme_turns(), "Initrode": [response([block(
        "tool_use", name="report_recruiters", input={"notes": "Nobody current.", "recruiters": []})], "tool_use", 3)]}
    assert client.get("/api/outreach").json()["settings"]["research"] is True
    r = client.post("/api/outreach/start", json={"companies": ["Acme", "  Initrode  "]})
    assert r.status_code == 200 and r.json()["preset_id"] is None
    run = _wait(client)
    by = {x["company"]: x for x in run["results"]}
    assert set(by) == {"Acme", "Initrode"}  # any company name, not only ones in the history
    assert sum(x["research"]["kept"] for x in by.values()) == 1

    view = client.get("/api/outreach").json()
    g = {x["company"]: x for x in view["groups"]}
    assert g["Initrode"]["recruiters"] == [] and g["Initrode"]["research"]["searches"] == 3  # shown, nobody verified
    assert g["Initrode"]["links"][0]["label"] == "University recruiters"
    researched = next(x for x in view["groups"] if x["recruiters"])
    jane = researched["recruiters"][0]
    assert jane["name"] == "Jane Doe" and jane["source"] == "research" and jane["confidence"] == "verified"
    assert jane["linkedin_url"] == "https://www.linkedin.com/in/jane-doe-12ab" and jane["message"] is None
    assert jane["evidence"][1]["url"] == "https://acme.com/careers/meet-the-team" and jane["checks"]
    assert view["research"]["companies"] == 2 and view["research"]["usd"] > 0

    # Recent research is reused (no new model call) unless you ask to look again.
    n = len(llm.requests)
    client.post("/api/outreach/start", json={"companies": [researched["company"]]})
    res = _wait(client)["results"][0]
    assert len(llm.requests) == n and any("Using research from" in x for x in res["notes"])
    assert res["kept"] == 1 and res["research"]["reused"] is True and res["research"]["cost_usd"] == 0
    llm.turns = acme_turns()
    client.post("/api/outreach/start", json={"companies": [researched["company"]], "refresh": True})
    _wait(client)
    assert len(llm.requests) == n + 2

    # Pick the recruiter, pick a preset: one message, written for someone who applied.
    preset = view["presets"][0]
    d = client.post("/api/outreach/draft", json={"contact_ids": [jane["id"]], "preset_id": preset["id"]}).json()
    assert len(d["drafted"]) == 1
    prompt = llm.calls[-1][1]
    assert "Already applied: yes" in prompt and "recruits interns and new grads" in prompt


def test_research_allowance_is_separate_from_the_application_budget(rc):
    c, client, llm = rc
    assert client.put("/api/outreach/settings", json={"research_budget": 7}).json()["research_budget"] == 7
    assert client.put("/api/outreach/settings", json={"research_budget": 0}).status_code == 422
    llm.turns = acme_turns()
    client.post("/api/outreach/start", json={"companies": ["Acme"]})
    _wait(client)
    assert llm.requests[0]["allowance"] == 7.0
    c.db.record_usage("recruiter_research", "claude-opus-5-5", 1, 1, 2.5)
    c.db.record_usage("response", "claude-opus-5-5", 1, 1, 0.5)
    assert c.db.cost_today("recruiter_research") == pytest.approx(2.5)
    assert c.db.cost_today(exclude=("recruiter_research",)) == pytest.approx(0.5)


def test_side_panel_runs_the_same_workflow_with_only_the_extension_token(rc):
    from fastapi.testclient import TestClient

    from internpilot.dashboard.app import create_app
    from internpilot.dashboard.security import EXTENSION_ORIGIN, load_secret

    c, _, llm = rc
    token = load_secret(c.settings.data_path, ".extension_token")
    ext = TestClient(create_app(c, outreach_keys=lambda n: None), base_url="http://127.0.0.1:8765",
                     headers={"Authorization": f"Bearer {token}", "Origin": EXTENSION_ORIGIN})
    llm.turns = acme_turns()

    v = ext.get("/api/ext/outreach").json()
    assert set(v["settings"]) == {"daily_cap", "per_company", "research"} and v["presets"]  # no budgets or keys
    assert ext.get("/api/ext/outreach/companies").json()[0]["company"] == "Acme"
    # Find never drafts on its own, even if asked to: you pick the people first.
    assert ext.post("/api/ext/outreach/find", json={"companies": ["Acme"], "preset_id": v["presets"][0]["id"]}).is_success
    v = _wait(ext, "/api/ext/outreach", "run")
    found = [r for g in v["groups"] for r in g["recruiters"] if r["name"] == "Jane Doe"]
    assert found, json.dumps(v["run"].get("results"))[:1500]
    jane = found[0]
    assert jane["message"] is None and jane["confidence"] == "verified" and jane["checks"]

    d = ext.post("/api/ext/outreach/draft", json={"contact_ids": [jane["id"]], "preset_id": v["presets"][0]["id"]})
    mid = d.json()["drafted"][0]
    assert ext.put(f"/api/ext/outreach/messages/{mid}", json={"body": "Hi Jane, edited.", "subject": None}).is_success
    opened = ext.post(f"/api/ext/outreach/messages/{mid}/open").json()
    assert opened["url"] == "https://www.linkedin.com/in/jane-doe-12ab"  # her profile itself, never a search page
    assert ext.post(f"/api/ext/outreach/messages/{mid}/status", json={"status": "sent"}).json()["status"] == "sent"
    assert [h["name"] for h in ext.get("/api/ext/outreach/history").json()] == ["Jane Doe"]
    assert ext.post(f"/api/ext/outreach/messages/{mid}/open").status_code == 409  # nobody is written to twice
    assert ext.post(f"/api/ext/outreach/recruiters/{jane['id']}/dismiss").is_success
    assert not any(r["id"] == jane["id"] for g in ext.get("/api/ext/outreach").json()["groups"] for r in g["recruiters"])

    # The token opens only these paths: not presets, settings, keys or the dashboard's own run endpoint.
    for method, path in [("POST", "/api/outreach/presets"), ("PUT", "/api/outreach/settings"),
                         ("POST", "/api/outreach/start"), ("GET", "/api/outreach"), ("PUT", "/api/outreach/keys/brave")]:
        assert ext.request(method, path, json={}).status_code in (401, 403), path
    other = ext.get("/api/ext/outreach", headers={"Origin": "https://evil.example"})
    assert other.status_code in (401, 403)


def test_auto_discovery_targets_submitted_and_never_drafts(rc):
    c, client, llm = rc
    service = client.app.state.outreach
    llm.cfg.daily_budget_usd = 3
    llm.turns = acme_turns()
    service.discover_submitted()
    assert not llm.requests
    assert client.put("/api/outreach/settings", json={"automatic": True}).json()["automatic"]
    service.discover_submitted()
    person = service.view()["groups"][0]["recruiters"][0]
    assert person["linkedin_url"] and person["message"] is None
    count = len(llm.requests)
    service.discover_submitted()
    assert len(llm.requests) == count > 0


def test_auto_discovery_obeys_total_budget(rc):
    c, client, llm = rc
    llm.cfg.daily_budget_usd = 3
    c.db.record_usage("response", "model", 10, 1, 3)
    client.put("/api/outreach/settings", json={"automatic": True})
    client.app.state.outreach.discover_submitted()
    assert not llm.requests


class NeutralLLM:
    """An OpenAI/Gemini-style client: no server-side search, structured output only."""

    def __init__(self, report):
        self.report, self.prompts = report, []

    def native_search(self, purpose):
        return False

    def available_provider(self):
        return True

    def model_for(self, purpose):
        return "gpt-6-luna"

    def structured(self, purpose, prompt, schema, effort=None, max_tokens=4000):
        self.prompts.append(prompt)
        return schema.model_validate(self.report)


def test_research_on_a_provider_without_web_search_uses_only_fetched_results():
    jane = "https://www.linkedin.com/in/jane-doe-acme"
    invented = "https://www.linkedin.com/in/made-up-person"
    queries = []

    def search(q):
        queries.append(q)
        return [{"url": jane, "title": "Jane Doe - University Recruiter - Acme | LinkedIn",
                 "description": "University Recruiter at Acme. Austin, TX"}]

    llm = NeutralLLM({"notes": "one found", "recruiters": [
        person("Jane Doe", jane, "University Recruiter"), person("Made Up", invented, "Recruiter")]})
    r = Researcher(llm, search=search).run("Acme", ["Embedded Software Intern"])
    assert queries and all("Acme" in q for q in queries)
    assert jane in llm.prompts[0] and r.model == "gpt-6-luna"
    assert [c.name for c in r.candidates] == ["Jane Doe"]          # the invented profile never reached the results
    assert r.searches == len(queries)
    # No search key: unavailable, so outreach falls back to the person's own LinkedIn searches.
    assert not Researcher(llm, search=search, search_ready=lambda: False).available()
    assert Researcher(llm, search=search).available()
