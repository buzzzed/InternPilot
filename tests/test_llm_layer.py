"""Phase 2: model routing, exact-match cache, semantic answer cache, accounting, prompt compression."""
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from internpilot.agents.matching import MatchingAgent, ScoreResult
from internpilot.agents.responses import ResponseAgent
from internpilot.config import LLMConfig
from internpilot.inference.types import NoValidAnswer
from internpilot.llm import CURRENT_JOB, LLM
from internpilot.models import Job, JobStatus, PendingQuestion
from internpilot.rag.compress import relevant_excerpt, requirements_excerpt

POSTING = (
    "About us\nWe are a fast-growing company reinventing logistics with robots. Our culture values ownership.\n"
    "What you'll do\nBuild Python services for robot fleet telemetry. Write firmware tests in C.\n"
    "Requirements\n- Pursuing a BS in Computer Science or Computer Engineering\n- Must graduate before Summer 2028\n"
    "- Must be a U.S. citizen due to export controls\n- Experience with Linux and Git\n"
    "Benefits include 401(k) matching and catered lunches.\nWe are an equal opportunity employer and consider "
    "qualified applicants regardless of race, age, sex.\nThe hourly range for this role is $45-$55.\n"
) + "Our mission statement is long. " * 120


class _Resp(SimpleNamespace):
    pass


class StubClient:
    """Mimics the parts of the Anthropic SDK the wrapper uses; records every request."""

    def __init__(self):
        self.calls = []
        outer = self

        class Messages:
            def create(self, **kw):
                outer.calls.append(kw)
                text = '{"ok": true}' if "format" in kw.get("output_config", {}) else "An answer."
                return _Resp(model=kw["model"], stop_reason="end_turn",
                             usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
                             content=[SimpleNamespace(type="text", text=text)])

        self.beta = SimpleNamespace(messages=Messages())


class Out(BaseModel):
    ok: bool


@pytest.fixture
def llm(db):
    cfg = LLMConfig()
    x = LLM(LLMConfig(provider="none"), db)
    x.cfg = cfg
    x._client = StubClient()
    x._anthropic = SimpleNamespace(APIConnectionError=OSError, RateLimitError=OSError, InternalServerError=OSError,
                                   APIStatusError=OSError)
    return x


def test_routing_prices_and_fallback_flags(llm, db):
    assert llm.model_for("matching") == "claude-haiku-5-5"
    assert llm.model_for("response") == "claude-haiku-5-5"       # cheap tier first; escalates on failed validation
    assert llm.model_for("cover_letter") == "claude-sonnet-5-5"
    llm.structured("matching", "review this", Out)
    llm.text("cover_letter", "write this")
    haiku, sonnet = llm._client.calls
    assert haiku["model"] == "claude-haiku-5-5" and "fallbacks" not in haiku   # no server fallback for Haiku
    assert sonnet["model"] == "claude-sonnet-5-5" and sonnet["fallbacks"] == "default"
    u = db.usage_summary()["by_model"]
    assert u["claude-haiku-5-5"]["usd"] == pytest.approx(1000 / 1e6 * 0.10 + 100 / 1e6 * 0.50)
    assert u["claude-sonnet-5-5"]["usd"] == pytest.approx(1000 / 1e6 * 2.0 + 100 / 1e6 * 10.0)


def test_legacy_routes_still_pin_tiers(db):
    x = LLM(LLMConfig(provider="none", routes={"response": "capable", "matching": "claude-sonnet-5-5"}), db)
    assert x.model_for("response") == "claude-opus-5-5"
    assert x.model_for("matching") == "claude-sonnet-5-5"


def test_exact_cache_costs_nothing_on_repeat(llm, db):
    assert llm.text("response", "same prompt") == llm.text("response", "same prompt")
    assert len(llm._client.calls) == 1
    s = db.usage_summary()
    assert s["by_purpose"]["response"]["cache_hits"] == 1 and s["cache_hit_rate"] == 0.5
    llm.cfg.cache = False
    llm.text("response", "same prompt")
    assert len(llm._client.calls) == 2


def test_usage_is_attributed_to_the_application(llm, db):
    tok = CURRENT_JOB.set("job-123")
    try:
        llm.text("response", "attributed")
    finally:
        CURRENT_JOB.reset(tok)
    row = db._all("SELECT job_id, session_id FROM llm_usage ORDER BY id DESC LIMIT 1")[0]
    assert row["job_id"] == "job-123" and row["session_id"]


def test_semantic_answer_cache_scopes(llm, db, profile_agent):
    ra = ResponseAgent(profile_agent, db, llm)
    a = Job(source="t", company="Acme", title="Software Intern", description=POSTING, apply_url="https://a/1")
    b = Job(source="t", company="Bolt", title="Firmware Intern", description=POSTING, apply_url="https://b/1")
    general = "Describe a technical challenge you solved and how you approached it."
    assert ra.answer_open(general, a)
    n = len(llm._client.calls)
    # The same question for the same posting: reused, no LLM call (decision 071: answers are written for each
    # employer and role, so another company's posting gets its own answer).
    assert ra.answer_open(general, a)
    assert len(llm._client.calls) == n
    # Company-specific questions are never reused across companies.
    ra.answer_open("Why do you want to work at Acme?", a)
    n = len(llm._client.calls)
    ra.answer_open("Why do you want to work at Bolt?", b)
    # Written for Bolt (its own employer brief and answer), never reused; the cheap tier goes first.
    assert len(llm._client.calls) > n and llm._client.calls[n]["model"] == "claude-haiku-5-5"


def test_requirements_excerpt_keeps_requirements_and_drops_boilerplate():
    e = requirements_excerpt(POSTING)
    assert "Must graduate before Summer 2028" in e and "U.S. citizen" in e and "Linux" in e
    assert "401(k)" not in e and "equal opportunity" not in e and "hourly range" not in e
    assert len(e) < len(POSTING) / 4


def test_relevant_excerpt_is_bounded_and_on_topic():
    e = relevant_excerpt(POSTING, "Why are you interested in robot fleet telemetry with Python?", 600)
    assert len(e) <= 700 and "telemetry" in e


def test_review_prompt_is_smaller_when_compressed(settings, db, profile_agent):
    m = MatchingAgent(settings, db, profile_agent, llm=None)
    j = Job(source="t", company="Acme", title="Software Intern", description=POSTING, apply_url="https://a/2")
    r = ScoreResult(70.0, {"skills": 20.0})
    full, comp = m.review_prompt(j, r, compress=False), m.review_prompt(j, r, compress=True)
    assert len(comp) < len(full) * 0.6 and "Must graduate before Summer 2028" in comp


def test_recheck_dismisses_questions_for_ineligible_jobs(settings, db, profile_agent):
    m = MatchingAgent(settings, db, profile_agent, llm=None)
    j = Job(source="t", company="Pal", title="Software Engineer, Internship", location="New York, NY",
            description=POSTING.replace("Must graduate before Summer 2028", "Must be planning on graduating in 2028"),
            apply_url="https://p/1")
    j.status = JobStatus.NEEDS_INPUT
    db.save_job(j)
    db.add_question(PendingQuestion(job_id=j.id, question="What languages do you speak?", field_type="text"))
    m.recheck_queued()
    assert db.get_job(j.id).status == JobStatus.REJECTED and db.open_question_count(j.id) == 0


# ------------------------------------------------------------------ providers: text and usage always come back
def anthropic_llm(db, text, stop):
    anthropic = pytest.importorskip("anthropic")
    try:
        import httpx2 as hx
    except ImportError:
        import httpx as hx
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return hx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 5000, "output_tokens": 1200}})

    llm = LLM(LLMConfig(provider="none"), db)
    llm.cfg = LLMConfig()
    llm._client = anthropic.Anthropic(api_key="test", max_retries=0, http_client=anthropic.DefaultHttpxClient(
        transport=hx.MockTransport(answer)))
    return llm, sent


@pytest.mark.parametrize("text,stop", [('{"ok": tr', "max_tokens"),
                                       ("I can't help with that.", "refusal"), ("{ok: true,}", "end_turn")])
def test_an_unreadable_anthropic_answer_is_still_paid_for_in_the_books(db, text, stop):
    """The SDK's own parse() raised before the usage was seen, so a billed answer left no row and no spend."""
    llm, sent = anthropic_llm(db, text, stop)
    with pytest.raises(NoValidAnswer):
        llm.structured("matching", "p", Out)
    r = db._all("SELECT status, input_tokens FROM llm_usage")
    assert len(r) == len(sent) == 1 and r[0]["input_tokens"] == 5000
    assert db.cost_today() == pytest.approx(5000 / 1e6 * 0.10 + 1200 / 1e6 * 0.50)
