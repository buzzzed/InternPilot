"""BAML as a second reader of answers to form questions (decision 088): it only reads text, never sends a request, never replaces a Pydantic parse that worked, and never turns a damaged answer into a different one.
Offline: the mock provider or a local transport stands in for every model."""
import ast
import json
import os
import re
import socket
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import BaseModel
from test_llm_layer import anthropic_llm

from internpilot.agents.resolver import Question, QuestionResolver, Resolved
from internpilot.agents.responses import ResponseAgent
from internpilot.config import LLMConfig
from internpilot.inference import baml_contracts as bc
from internpilot.inference.providers import MockProvider
from internpilot.inference.types import NoValidAnswer, Result, Usage
from internpilot.llm import CURRENT_JOB, LLM
from internpilot.models import Job

ROOT = Path(__file__).resolve().parents[1]
pytest.importorskip("baml_py")
MALFORMED = "{decision: 'answer', answer: 'Yes', fact_ids: ['F1'],}"


class Other(BaseModel):
    ok: bool


class Scripted(MockProvider):
    """Returns the scripted texts in turn; a (text, stop_reason) pair sets how the answer ended."""

    def __init__(self, *answers):
        super().__init__()
        self.answers, self.requests = list(answers), []

    def complete(self, spec, req):
        from internpilot.inference.providers import _parse

        self.requests.append(req)
        a = self.answers.pop(0)
        text, stop = a if isinstance(a, tuple) else (a, "end_turn")
        parsed = _parse(req.schema, text) if req.schema is not None and stop == "end_turn" else None
        return Result(text=text, usage=Usage(input_tokens=1000, output_tokens=100), model=spec.id, stop_reason=stop,
                      parsed=parsed, provider="mock")


def make(db, *answers, **cfg):
    llm = LLM(LLMConfig(provider="mock", retry_base_seconds=0, **cfg), db)
    llm.providers["mock"] = Scripted(*answers)
    return llm, llm.providers["mock"]


def rows(db):
    return db._all("SELECT tier, status, validated, cost_usd, input_tokens FROM llm_usage ORDER BY id")


# ------------------------------------------------------------------ the contracts
def test_the_contract_matches_its_pydantic_model():
    """The .baml file and the Pydantic model describe the same fields, choices and descriptions."""
    text = bc.format_text(Resolved)
    assert set(re.findall(r"^\s*(\w+):", text, re.M)) == set(Resolved.model_fields)
    for name, f in Resolved.model_fields.items():
        if f.description:
            assert " ".join(f.description.split()) in " ".join(text.replace("//", " ").split()), name
    for choice in Resolved.model_fields["decision"].annotation.__args__:
        assert f'"{choice}"' in text


def test_every_other_workflow_is_left_to_pydantic(db):
    assert bc.format_text(Other) is None and bc.repair(Other, "{ok: true}") is None
    llm, mock = make(db, "{ok: true}", "{ok: true}", baml="repair")
    with pytest.raises(NoValidAnswer):
        llm.structured("resolve", "p", Other)
    assert [x["status"] for x in rows(db)] == ["unparsed", "unparsed"] and list(bc.CONTRACTS) == ["Resolved"]


# ------------------------------------------------------------------ what may be repaired
@pytest.mark.parametrize("text", [
    MALFORMED,
    '{"decision": "answer", "answer": "Yes", "fact_ids": "F1"}',
    '{"decision": "Answer", "answer": "Yes", "fact_ids": ["F1"]}',   # Claude 5.5 may capitalize an enum value
    '{"decision": "answer", "answer": "Yes", "fact_ids": ["F1"], "why": null}',
    "Here it is:\n```json\n{'decision': 'answer', 'answer': 'Yes', 'fact_ids': ['F1']}\n```\nDone.",
])
def test_a_complete_but_malformed_answer_is_read(text):
    out = bc.repair(Resolved, text)
    assert out is not None and (out.decision, out.answer, out.fact_ids) == ("answer", "Yes", ["F1"])
    assert isinstance(out, Resolved)


@pytest.mark.parametrize("words", ['He said "yes" twice', "I've led the students' lab", '"Quoted" at the start',
                                   'Built it (the "small" one), then tested it.'])
def test_quotes_inside_a_sentence_keep_the_exact_words(words):
    out = bc.repair(Resolved, f'{{"decision":"answer","answer":"{words}","fact_ids":["F1"],}}')
    assert out is not None and out.answer == words


@pytest.mark.parametrize("text", [
    '{"decision":"answer","answer":"I built a 40',                                       # cut off mid-sentence
    "First {'decision':'answer','answer':'No','fact_ids':['F1']} no, "
    "{'decision':'answer','answer':'Yes','fact_ids':['F1']}",                            # two answers
    "{'decision':'answer','answer':'No','answer':'Yes','fact_ids':['F1']}",
    "{'decision':'maybe','answer':'Yes','fact_ids':['F1']}",                             # not one of the choices
    "I can't answer this; needs_human.",
    "{'decision':'answer','answer':'Yes','fact_ids':['F1'],'confidence':'low, I am guessing'}",
    '{"decision": "answer" "answer": "Yes" "fact_ids": ["F1"]}',                         # BAML reads no answer here
    '{"decision":"answer","answer":"caf\\u00e9 staff","fact_ids":["F1"],}',               # and cuts this escape short
    '{"decision":"answer","answer":"Yes"","fact_ids":["F1"]}',                           # a stray quote stays in
    # Two options become one.
    '{"decision":"answer","selections":["Python" "Java"],"fact_ids":["F1"]}',
    '{"decision":"answer","selections":["Python, "Java"],"fact_ids":["F1"]}',
    '{"decision":"answer","selections":["Python", :Java"],"fact_ids":["F1"]}',
    # Fields after the last closing brace, in an answer that lost its own.
    '{"decision":"answer","answer":"Excel","selections":[], }fact_ids": ["F11"], "why":"in the profile"]',
    '{"decision":"answer}, "answer":"Engineering","selections:[], "fact_ids":["F3"], "why":"profile"]',
    "{'decision':'answer','answer':'Python','selections':[]} 'why': 'in the profile'",
    # Quotes beside a comma: one option with a quotation in it, or three options. It cannot be told.
    '{"decision":"answer","selections":["AutoCAD", "Civil 3D, "Revit", Excel"],"fact_ids":["F1"]}',
    '{"decision":"answer","selections":[""Civil 3D", Revit", "Excel"],"fact_ids":["F1"]}',
    "{'decision':'answer','selections':['shop tools' CNC mills'],'fact_ids':['F1']}",
    "NO_ANSWER", "", "{}",
])
def test_anything_lost_changed_or_unfinished_is_refused(text):
    assert bc.repair(Resolved, text) is None


# ------------------------------------------------------------------ inside the router
def test_with_repair_off_a_malformed_answer_escalates_as_before(db):
    good = '{"decision":"answer","answer":"Yes","fact_ids":["F1"]}'
    llm, mock = make(db, MALFORMED, good, baml="off")
    assert llm.structured("resolve", "p", Resolved).answer == "Yes"
    assert [(r["tier"], r["status"]) for r in rows(db)] == [(1, "unparsed"), (2, "ok")]


def test_repair_is_on_by_default_saves_the_second_paid_call_and_still_runs_the_validator(db):
    llm, mock = make(db, MALFORMED)
    seen = []
    out = llm.structured("resolve", "p", Resolved, validate=lambda o: seen.append(o.answer) or True)
    assert out.answer == "Yes" and seen == ["Yes"]
    r = rows(db)
    assert [(x["tier"], x["status"], x["validated"]) for x in r] == [(1, "ok", 1)] and r[0]["cost_usd"] > 0
    assert str(mock.requests[0].prompt) == "p"   # the request itself did not change
    # and the answer is cached like any other
    assert llm.structured("resolve", "p", Resolved, validate=lambda o: True).answer == "Yes"
    assert len(mock.requests) == 1


def test_a_repaired_answer_that_fails_the_facts_check_is_not_used(db):
    llm, _ = make(db, MALFORMED, MALFORMED, baml="repair")
    with pytest.raises(NoValidAnswer):
        llm.structured("resolve", "p", Resolved, validate=lambda o: False)
    assert [r["status"] for r in rows(db)] == ["invalid", "invalid"]


def test_an_answer_that_ran_out_of_tokens_is_never_repaired(db):
    llm, _ = make(db, (MALFORMED, "max_tokens"), (MALFORMED, "max_tokens"), baml="repair")
    with pytest.raises(NoValidAnswer):
        llm.structured("resolve", "p", Resolved)
    assert [r["status"] for r in rows(db)] == ["unparsed", "unparsed"]


def test_budgets_apply_before_a_repair(db):
    from internpilot.config import BudgetConfig
    from internpilot.inference.types import BudgetExceeded

    llm, mock = make(db, MALFORMED, baml="repair", budgets=BudgetConfig(per_application_usd=0.0000001))
    tok = CURRENT_JOB.set("job")
    try:
        with pytest.raises(BudgetExceeded):
            llm.structured("resolve", "p", Resolved)
    finally:
        CURRENT_JOB.reset(tok)
    assert mock.requests == []


# ------------------------------------------------------------------ the whole workflow: QuestionResolver.reason
JOB = Job(id="j", source="t", company="Acme", title="Engineering Intern", apply_url="https://example.test/j")
FIELD = Question(label="Which of these best describes your field?", kind="select",
                 options=["Engineering", "Business"], required=True)


def ask(profile_agent, db, *answers, baml="repair"):
    llm, mock = make(db, *answers, baml=baml)
    rs = QuestionResolver(profile_agent, ResponseAgent(profile_agent, db, llm), db, llm)
    ans, why = rs.reason(FIELD, JOB)
    return ans, why, mock


def malformed(answer="Engineering", fact="F1"):
    return f"{{decision: 'answer', answer: '{answer}', fact_ids: ['{fact}'],}}"


def test_the_resolver_uses_a_repaired_answer_after_one_call(profile_agent, db):
    ans, _, mock = ask(profile_agent, db, malformed())
    assert ans.value == "Engineering" and ans.source == "llm" and len(mock.requests) == 1


@pytest.mark.parametrize("bad,reason", [
    (malformed(fact="F999"), "cited unknown fact"),
    (malformed(answer="Astrology"), "not one of the options"),
    ("{decision: 'answer', answer: 'Engineering', fact_ids: [],}", "no supporting facts"),
])
def test_a_repaired_answer_without_evidence_never_reaches_the_form(profile_agent, db, bad, reason):
    ans, why, mock = ask(profile_agent, db, bad, bad)
    assert ans is None and len(mock.requests) == 2      # it escalated, as any answer that fails the checks does
    assert {r["status"] for r in rows(db)} == {"invalid"}


def test_the_resolver_works_the_same_with_repair_off(profile_agent, db):
    good = json.dumps({"decision": "answer", "answer": "Engineering", "fact_ids": ["F1"]})
    ans, _, mock = ask(profile_agent, db, malformed(), good, baml="off")
    assert ans.value == "Engineering" and len(mock.requests) == 2


def test_without_the_package_everything_falls_back_to_pydantic(db, monkeypatch):
    monkeypatch.setitem(sys.modules, "baml_py", None)
    monkeypatch.setitem(sys.modules, "baml_py.baml_py", None)
    bc._load.cache_clear()
    try:
        good = '{"decision":"answer","answer":"Yes","fact_ids":["F1"]}'
        llm, mock = make(db, good, MALFORMED, good, baml="repair")
        assert llm.structured("resolve", "a", Resolved).answer == "Yes"
        assert llm.structured("resolve", "b", Resolved).answer == "Yes"
        assert [r["status"] for r in rows(db)] == ["ok", "unparsed", "ok"]
    finally:
        bc._load.cache_clear()


@pytest.mark.parametrize("error,expected", [(BaseException, None), (RuntimeError, None),
                                            (KeyboardInterrupt, KeyboardInterrupt), (SystemExit, SystemExit)])
def test_a_crash_inside_baml_is_an_unreadable_answer_but_a_stop_request_gets_through(monkeypatch, error, expected):
    """A Rust panic arrives as a BaseException subclass (pyo3's PanicException), which `except Exception` misses."""
    class Runtime:
        def create_context_manager(self):
            return None

        def parse_llm_response(self, *a):
            raise error("boom")

    monkeypatch.setattr(bc, "_load", lambda: (Runtime(), None))
    if expected:
        with pytest.raises(expected):
            bc.repair(Resolved, MALFORMED)
    else:
        assert bc.repair(Resolved, MALFORMED) is None


def test_the_shipped_install_includes_the_package():
    """The Docker image and run.sh install requirements.txt only; without the package `repair` does nothing."""
    assert re.search(r"^baml-py==", (ROOT / "requirements.txt").read_text(), re.M)


def test_concurrent_reads_do_not_mix_answers():
    def one(i):
        out = bc.repair(Resolved, f"{{decision: 'answer', answer: 'value {i}', fact_ids: ['F{i}'],}}")
        return out.answer, out.fact_ids

    with ThreadPoolExecutor(8) as ex:
        assert list(ex.map(one, range(200))) == [(f"value {i}", [f"F{i}"]) for i in range(200)]


# ------------------------------------------------------------------ BAML never makes a call
def test_only_one_module_touches_baml_and_it_never_uses_a_calling_api():
    users = [p for d in ("internpilot", "scripts") for p in (ROOT / d).rglob("*.py")
             if re.search(r"^\s*(?:from|import) (?:baml_py|baml_client)", p.read_text(), re.M)]
    assert users == [ROOT / "internpilot/inference/baml_contracts.py"]
    names = {n.attr for n in ast.walk(ast.parse(users[0].read_text())) if isinstance(n, ast.Attribute)}
    assert not {n for n in names if n.startswith(("call_function", "stream_function"))}
    assert not list((ROOT / "internpilot").rglob("baml_client"))   # no generated client that could be called


def test_reading_and_rendering_open_no_connection_even_with_a_tracing_key_set():
    """A local listener plays BAML's tracing server. The key is in the process environment, as an operator might
    leave it; a direct BAML call given that key does connect (measured, docs/benchmarks/baml.md)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(5)
        s.settimeout(0.1)
        code = textwrap.dedent("""
            import time
            from internpilot.agents.resolver import Resolved
            from internpilot.inference import baml_contracts as bc
            for i in range(20):
                assert bc.repair(Resolved, "{decision: 'answer', answer: 'PRIVATE', fact_ids: ['F1'],}")
                bc.repair(Resolved, '{"decision":"answer",,{"answer":"PRIVATE"}}')
            assert bc.format_text(Resolved)
            time.sleep(1)
        """)
        env = {**os.environ, "BOUNDARY_API_KEY": "k", "BOUNDARY_API_URL": f"http://127.0.0.1:{s.getsockname()[1]}",
               "BAML_LOG": "trace", "PYTHONPATH": str(ROOT)}
        p = subprocess.Popen([sys.executable, "-c", code], env=env, cwd=ROOT, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
        hits = 0
        while p.poll() is None:
            try:
                s.accept()[0].close()
                hits += 1
            except TimeoutError:
                pass
        out = p.stdout.read()
    assert p.returncode == 0, out
    assert hits == 0 and "PRIVATE" not in out


# ------------------------------------------------------------------ providers
def test_a_malformed_claude_answer_is_repaired_and_paid_for_once(db):
    """Through the real adapter: before decision 088 the SDK raised here and the answer and its cost were lost."""
    llm, sent = anthropic_llm(db, MALFORMED, "end_turn")
    llm.cfg.baml = "repair"
    assert llm.structured("resolve", "p", Resolved).answer == "Yes"
    fmt = sent[0]["output_config"]["format"]
    assert fmt["type"] == "json_schema" and set(fmt["schema"]["properties"]) == set(Resolved.model_fields)
    assert len(sent) == 1 and [r["status"] for r in rows(db)] == ["ok"] and db.cost_today() > 0


def test_a_bare_off_in_yaml_means_off():
    """YAML reads `off` as False; the agent must still start."""
    import yaml

    cfg = LLMConfig(**yaml.safe_load("baml: off"))
    assert cfg.baml == "off"
