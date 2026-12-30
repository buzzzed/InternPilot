"""Cost platform (decision 072): registry, provider switching, tiered routing, escalation on failed validation,
spending limits under concurrency, provider failures and circuit breaking, cache isolation. Offline: the mock
provider stands in for every model, so nothing here is billed."""
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import BaseModel

from internpilot.config import BudgetConfig, LLMConfig
from internpilot.db import Database
from internpilot.inference.providers import MockProvider
from internpilot.inference.registry import Registry
from internpilot.inference.router import Breaker
from internpilot.inference.types import BudgetExceeded, CachedPrompt, NoValidAnswer, ProviderError, Usage
from internpilot.llm import CURRENT_JOB, LLM, LLMUnavailable


class Out(BaseModel):
    answer: str


def make(db, script=None, **cfg):
    budgets = cfg.pop("budgets", BudgetConfig())
    llm = LLM(LLMConfig(provider="mock", retry_base_seconds=0, budgets=budgets, **cfg), db)
    llm.providers["mock"] = MockProvider(script=script)
    return llm


def rows(db):
    return db._all("SELECT model, tier, status, escalated, validated, cost_usd, cache_read_tokens, provider "
                   "FROM llm_usage ORDER BY id")


@pytest.fixture
def job():
    tok = CURRENT_JOB.set("job-1")
    yield "job-1"
    CURRENT_JOB.reset(tok)


# ------------------------------------------------------------------ registry
def test_registry_prices_come_from_verified_entries():
    r = Registry()
    haiku, opus = r.get("claude-haiku-5-5"), r.get("claude-opus-5-5")
    assert (haiku.input, haiku.output, haiku.tier) == (0.10, 0.50, 1)
    assert (opus.input, opus.output, opus.cached_input) == (4.0, 20.0, 0.20)
    assert all(m.source.startswith("https://") and m.verified for m in r.models.values())
    # cache reads and writes are priced at their own rates
    u = Usage(input_tokens=1000, cache_read=4000, cache_write=0, output_tokens=200)
    assert opus.cost(u) == pytest.approx((1000 * 4 + 4000 * 0.2 + 200 * 20) / 1e6)
    # Haiku's long-context price above 100K input tokens
    assert haiku.cost(Usage(input_tokens=200_000)) == pytest.approx(200_000 * 0.5 / 1e6)
    # an unknown model is never under-counted; legacy price overrides still apply
    assert Registry().get("some-new-model").input == 4.0
    assert Registry(prices={"claude-haiku-5-5": [1.0, 2.0]}).get("claude-haiku-5-5").input == 1.0
    assert {"gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"} <= set(r.models)


def test_switching_provider_is_configuration_only(db):
    llm = make(db, profile="openai")
    assert [llm.model_for(p) for p in ("classify", "cover_letter")] == ["gpt-6-luna", "gpt-6.1-terra"]
    llm.text("classify", "label this")
    assert rows(db)[0]["model"] == "gpt-6-luna"
    assert make(db, profile="gemini").model_for("response") == "gemini-3.1-flash-lite"
    assert make(db, tiers={1: "gpt-6-luna"}).model_for("response") == "gpt-6-luna"


# ------------------------------------------------------------------ routing and escalation
def test_escalates_only_when_validation_fails(db, job):
    def script(spec, req):
        return "bad" if spec.tier == 1 else "a grounded answer"

    llm = make(db, script)
    out = llm.text("response", "write", validate=lambda t: t != "bad")
    assert out == "a grounded answer"
    r = rows(db)
    assert [(x["tier"], x["status"], x["escalated"], x["validated"]) for x in r] == [
        (1, "invalid", 0, 0), (2, "ok", 1, 1)]
    # the passing answer is cached; the next identical request costs nothing
    n = len(llm.providers["mock"].calls)
    assert llm.text("response", "write", validate=lambda t: t != "bad") == out
    assert len(llm.providers["mock"].calls) == n


def test_no_tier_passes_raises_for_the_deterministic_fallback(db):
    llm = make(db, lambda spec, req: "bad")
    with pytest.raises(NoValidAnswer):
        llm.text("response", "write", validate=lambda t: False)
    assert [x["tier"] for x in rows(db)] == [1, 2, 3]
    with pytest.raises(NoValidAnswer):  # classification never escalates past the cheap tier
        llm.text("classify", "x", validate=lambda t: False)
    assert rows(db)[-1]["tier"] == 1 and len(rows(db)) == 4


def test_complexity_and_history_choose_the_starting_tier(db):
    llm = make(db)
    llm.text("response", "long essay", complexity=2)
    assert rows(db)[-1]["tier"] == 2
    for _ in range(20):  # the cheap tier failed validation for this task 20 times out of 20
        db.record_usage("response", "claude-haiku-5-5", 10, 10, 0.0, tier=1, validated=0)
    llm._stats = (0.0, {})
    llm.text("response", "another")
    assert rows(db)[-1]["tier"] == 2


def test_structured_output_that_does_not_parse_escalates(db):
    llm = make(db, lambda spec, req: "not json" if spec.tier == 1 else {"answer": "ok"})
    assert llm.structured("resolve", "q", Out).answer == "ok"
    assert [x["status"] for x in rows(db)] == ["unparsed", "ok"]


def test_provider_prompt_cache_reads_are_accounted(db):
    llm = make(db)
    stable = "<candidate>\n" + "fact line about the candidate. " * 200 + "</candidate>\n"
    llm.text("response", CachedPrompt(stable, "question one"))
    llm.text("response", CachedPrompt(stable, "question two"))
    first, second = rows(db)
    assert first["cache_read_tokens"] == 0 and second["cache_read_tokens"] > 1000
    assert second["cost_usd"] < first["cost_usd"]


# ------------------------------------------------------------------ budgets
def test_per_application_budget_steps_and_frontier_limits(db, job):
    llm = make(db, budgets=BudgetConfig(per_application_usd=0.05, per_application_calls=3,
                                        per_application_frontier=1))
    for i in range(3):
        llm.text("response", f"q{i}")
    with pytest.raises(BudgetExceeded) as e:
        llm.text("response", "q4")
    assert e.value.scope == "steps"
    llm2 = make(db, lambda s, r: "bad", budgets=BudgetConfig(per_application_calls=50, per_application_frontier=0))
    tok = CURRENT_JOB.set("job-2")
    try:
        with pytest.raises(LLMUnavailable):
            llm2.text("response", "x", validate=lambda t: False)
    finally:
        CURRENT_JOB.reset(tok)
    assert all(r["tier"] < 3 for r in db._all("SELECT tier FROM llm_usage WHERE job_id = 'job-2'"))
    tiny = make(db, budgets=BudgetConfig(per_application_usd=0.0001))
    tok = CURRENT_JOB.set("job-3")
    try:
        with pytest.raises(BudgetExceeded) as e:
            tiny.text("response", "x" * 4000)
    finally:
        CURRENT_JOB.reset(tok)
    assert e.value.scope == "application"
    assert db._all("SELECT COUNT(*) AS n FROM llm_usage WHERE job_id = 'job-3'")[0]["n"] == 0  # nothing sent


def test_daily_and_monthly_limits_refuse_before_sending(db):
    llm = make(db, daily_budget_usd=0.5)
    db.record_usage("matching", "x", 0, 0, 0.5)
    with pytest.raises(BudgetExceeded) as e:
        llm.text("classify", "x")
    assert e.value.scope == "daily" and not llm.providers["mock"].calls
    monthly = make(db, daily_budget_usd=100, budgets=BudgetConfig(monthly_usd=0.6))
    db.record_usage("matching", "x", 0, 0, 0.1)
    with pytest.raises(BudgetExceeded) as e:
        monthly.text("classify", "y" * 50_000)
    assert e.value.scope == "monthly"
    assert any("budget" in ev["agent"] for ev in db.events())


def test_concurrent_workers_never_cross_a_limit(tmp_path):
    db = Database(str(tmp_path / "c.db"))
    gate = threading.Barrier(8)

    def slow(spec, req):
        return "ok"

    llm = make(db, slow, daily_budget_usd=0.02, max_concurrent_calls=8)
    # every call reserves its upper bound (about $0.0006 for this prompt on Haiku): only some fit in $0.02
    prompt = "p" * 1000

    def worker(i):
        gate.wait()
        try:
            llm.text("classify", prompt + str(i))
            return True
        except BudgetExceeded:
            return False

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(worker, range(8)))
    for _ in range(60):
        try:
            llm.text("classify", prompt + str(_) + "more")
        except BudgetExceeded:
            break
    assert db.cost_today() <= 0.02
    db.close()


# ------------------------------------------------------------------ provider failures
def test_transient_errors_retry_with_a_bound_and_are_recorded(db):
    attempts = []

    def flaky(spec, req):
        attempts.append(1)
        if len(attempts) < 3:
            return ProviderError("rate_limited", kind="rate_limited", retryable=True, billed=False, status=429)
        return "fine"

    llm = make(db, flaky, max_retries=2)
    assert llm.text("classify", "x") == "fine"
    assert [r["status"] for r in rows(db)] == ["error:rate_limited", "error:rate_limited", "ok"]
    always = make(db, lambda s, r: ProviderError("down", kind="provider_outage", retryable=True, billed=False,
                                                   status=503), max_retries=1)
    with pytest.raises(ProviderError):
        always.text("classify", "y")


def test_unknown_outcome_counts_at_its_upper_bound_and_is_never_retried(db):
    calls = []

    def dropped(spec, req):
        calls.append(1)
        return ProviderError("unreachable", kind="unreachable", retryable=True, billed=None)

    llm = make(db, dropped)
    with pytest.raises(ProviderError):
        llm.text("classify", "x")
    assert len(calls) == 1
    r = rows(db)[0]
    assert r["status"] == "uncertain" and r["cost_usd"] > 0


def test_circuit_breaker_stops_calls_to_a_failing_provider(db):
    b = Breaker(threshold=2, base_s=60)
    assert b.allow("p") and not b.failure("p") and b.failure("p") and not b.allow("p")
    llm = make(db, lambda s, r: ProviderError("x", kind="provider_outage", retryable=False, billed=False, status=500))
    llm.breaker = Breaker(threshold=2)
    for _ in range(2):
        with pytest.raises(ProviderError):
            llm.text("classify", f"x{_}")
    n = len(llm.providers["mock"].calls)
    with pytest.raises(LLMUnavailable):
        llm.text("classify", "y")
    assert len(llm.providers["mock"].calls) == n  # nothing sent while the circuit is open


# ------------------------------------------------------------------ isolation
def test_caches_never_cross_accounts(tmp_path):
    a, b = Database(str(tmp_path / "a.db")), Database(str(tmp_path / "b.db"))
    la, lb = make(a), make(b)
    la.text("response", "same prompt")
    lb.text("response", "same prompt")
    assert a._all("SELECT COUNT(*) AS n FROM llm_usage WHERE cached = 1")[0]["n"] == 0
    assert b._all("SELECT COUNT(*) AS n FROM llm_usage WHERE cached = 1")[0]["n"] == 0  # B paid; A's cache is A's
    a.answer_cache_put("general:q", "q", "A's private answer")
    assert b.answers_in_scope("general:q") == []
    a.close()
    b.close()


def test_completed_applications_count_once_and_exclude_failures(db):
    from internpilot.models import utcnow
    from internpilot.schema import applications

    now = utcnow().isoformat()
    for job_id, status in (("j1", "submitted"), ("j1", "submitted"), ("j2", "dry_run_ok"), ("j3", "failed"),
                           ("j4", "needs_input")):
        db._exec(applications.insert(), dict(job_id=job_id, status=status, started_at=now, finished_at=now))
    assert db.completed_this_month() == 2


# ------------------------------------------------------------------ cost reporting
@pytest.mark.skipif(bool(os.environ.get("INTERNPILOT_TEST_PG")),
                    reason="reads the agent database as the SQLite file the gateway reads in production")
def test_cost_report_one_accounting_path(db, job):
    import sqlite3

    from internpilot.costs import account_report, finalize, merge

    llm = make(db, script=lambda spec, req: "good" if spec.tier > 1 else "bad")
    llm.text("response", "q", validate=lambda t: t == "good")
    db.record_usage("response", "claude-haiku-5-5", 0, 0, 0.0, job_id="job-1", cached=True, tier=0, status="cached")
    con = sqlite3.connect(db.path)
    rep = finalize(merge([account_report(con, 0, user="a"), account_report(con, 0, user="b")]),
                   revenue_month=9.99, server_usd_month=1.0)
    con.close()
    assert rep["calls"] == 4 and rep["cache_hits"] == 2 and rep["escalations"] == 2
    assert rep["total_usd"] > 0 and rep["savings"]["baseline_usd"] > rep["savings"]["actual_usd"]
    assert {r["model"] for r in rep["by_model"]} >= {"claude-haiku-5-5"}
    assert [u["user"] for u in rep["by_user"]] and rep["revenue"]["gross_margin"] < 1
    assert rep["latency_ms"]["samples"] >= 4


def test_admin_cost_dashboard_aggregates_accounts_without_content(tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    from test_gateway import KEY, invite, make_admin, register

    from internpilot.gateway.server import create_app

    gw = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    admin, _ = make_admin(gw)
    u = register(gw, invite(admin)["token"], "costs@example.org")
    uid = u.get("/gw/me").json()["user"]["id"]
    d = Database(gw.state.cells.folder(uid) / "internpilot.db")
    d.record_usage("matching", "claude-haiku-5-5", 1000, 100, 0.00015, job_id="j1", tier=1, status="ok",
                   provider="anthropic", baseline_usd=0.00015)
    d.close()
    r = admin.get("/gw/admin/costs?days=7")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["calls"] == 1 and body["total_usd"] == pytest.approx(0.00015, abs=1e-4)
    assert body["by_user"][0]["user"] == uid[:8] and body["by_user"][0]["plan"]
    assert "costs@example.org" not in r.text and body["models"] and body["plans"]["business"]["price_usd"] == 14.99
    assert u.get("/gw/admin/costs").status_code == 404
