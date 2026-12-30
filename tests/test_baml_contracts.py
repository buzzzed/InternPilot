"""BAML as a second reader of structured answers (decision 087): it describes types and reads text, never sends a
request, never replaces a Pydantic parse that worked, and never turns a damaged answer into a different one.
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

from internpilot.agents.resolver import Resolved
from internpilot.agents.writing.company import BriefOut
from internpilot.agents.writing.pipeline import EssayOut
from internpilot.config import LLMConfig
from internpilot.inference import baml_contracts as bc
from internpilot.inference.providers import GeminiProvider, MockProvider, OpenAICompatibleProvider, estimate_tokens
from internpilot.inference.types import CachedPrompt, NoValidAnswer, Result, Usage
from internpilot.llm import CURRENT_JOB, LLM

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
@pytest.mark.parametrize("schema", [Resolved, EssayOut, BriefOut])
def test_each_contract_matches_its_pydantic_model(schema):
    """The .baml file and the Pydantic model describe the same fields, choices and descriptions."""
    text = bc.format_text(schema)
    models = [schema, *[m for f in schema.model_fields.values() for m in re.findall(r"SentenceOut", str(f.annotation))]]
    from internpilot.agents.writing.pipeline import SentenceOut

    models = [SentenceOut if m == "SentenceOut" else m for m in models]
    want = {n for m in models for n in m.model_fields}
    assert set(re.findall(r"^\s*(\w+):", text, re.M)) == want
    for m in models:
        for name, f in m.model_fields.items():
            if f.description:
                assert " ".join(f.description.split()) in " ".join(text.replace("//", " ").split()), name
            if "Literal" in str(f.annotation):
                for choice in f.annotation.__args__:
                    assert f'"{choice}"' in text


def test_a_schema_without_a_contract_is_left_to_pydantic(db):
    assert bc.format_text(Other) is None and bc.repair(Other, "{ok: true}") is None
    llm, mock = make(db, '{"ok": true}', baml="prompt")
    assert llm.structured("matching", "p", Other).ok
    assert mock.requests[0].native and "Answer in JSON" not in str(mock.requests[0].prompt)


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


@pytest.mark.parametrize("schema,text", [
    (Resolved, '{"decision":"answer","answer":"I built a 40'),                               # cut off mid-sentence
    (EssayOut, '{"decision":"answer","sentences":[{"text":"I cut latency.","evidence":["E1"]},{"text":"I led a te'),
    (EssayOut, '{"decision":"answer","sentences":["I cut latency.","I led a team."]}'),      # sentences would vanish
    (EssayOut, "{'decision':'answer','sentences':[{'text':'A.','evidence':['E1']},{'evidence':['E2']}]}"),
    (Resolved, "First {'decision':'answer','answer':'No','fact_ids':['F1']} no, "
               "{'decision':'answer','answer':'Yes','fact_ids':['F1']}"),                    # two answers
    (Resolved, "{'decision':'answer','answer':'No','answer':'Yes','fact_ids':['F1']}"),
    (Resolved, "{'decision':'maybe','answer':'Yes','fact_ids':['F1']}"),                     # not one of the choices
    (Resolved, "I can't answer this; needs_human."),
    (Resolved, "{'decision':'answer','answer':'Yes','fact_ids':['F1'],'confidence':'low, I am guessing'}"),
    (Resolved, '{"decision": "answer" "answer": "Yes" "fact_ids": ["F1"]}'),                 # BAML reads no answer here
    (Resolved, '{"decision":"answer","answer":"caf\\u00e9 staff","fact_ids":["F1"],}'),       # and cuts this escape short
    (BriefOut, '{"priorities": ["robot fleet" "motor control"], "mission": "robots"}'),      # two phrases become one
    (BriefOut, '{"priorities": ["robot fleet, "motor control"], "mission": "robots"}'),
    (BriefOut, '{"priorities": ["robot fleet", :motor control"], "mission": "robots"}'),
    (Resolved, '{"decision":"answer","answer":"Yes"","fact_ids":["F1"]}'),                   # a stray quote stays in
    # Fields after the last closing brace, in an answer that lost its own.
    (Resolved, '{"decision":"answer","answer":"Excel","selections":[], }fact_ids": ["F11"], "why":"in the profile"]'),
    (Resolved, '{"decision":"answer}, "answer":"Engineering","selections:[], "fact_ids":["F3"], "why":"profile"]'),
    (Resolved, "{'decision':'answer','answer':'Python','selections':[]} 'why': 'in the profile'"),
    # Quotes beside a comma: one list item with a quotation in it, or three items. It cannot be told.
    (BriefOut, '{"priorities": ["verify devices", "design controls, "test methods", data"], "mission": "devices"}'),
    (BriefOut, '{"priorities": [""lean methods", time studies", "simulation"], "mission": "studies"}'),
    (BriefOut, "{'priorities': ['physics calculations' MCNP and'], 'mission': 'physics'}"),
    (BriefOut, "NO_ANSWER"), (Resolved, ""), (Resolved, "{}"),
])
def test_anything_lost_changed_or_unfinished_is_refused(schema, text):
    assert bc.repair(schema, text) is None


# ------------------------------------------------------------------ inside the router
def test_off_by_default_and_a_malformed_answer_escalates_as_before(db):
    good = '{"decision":"answer","answer":"Yes","fact_ids":["F1"]}'
    llm, mock = make(db, MALFORMED, good)
    assert llm.structured("resolve", "p", Resolved).answer == "Yes"
    assert [(r["tier"], r["status"]) for r in rows(db)] == [(1, "unparsed"), (2, "ok")]


def test_repair_saves_the_second_paid_call_and_still_runs_the_validator(db):
    llm, mock = make(db, MALFORMED, baml="repair")
    seen = []
    out = llm.structured("resolve", "p", Resolved, validate=lambda o: seen.append(o.answer) or True)
    assert out.answer == "Yes" and seen == ["Yes"]
    r = rows(db)
    assert [(x["tier"], x["status"], x["validated"]) for x in r] == [(1, "ok", 1)] and r[0]["cost_usd"] > 0
    assert mock.requests[0].native   # the request itself did not change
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


def test_prompt_mode_puts_the_type_in_the_prompt_and_keeps_the_cacheable_prefix(db):
    good = '{"decision":"answer","answer":"Yes","fact_ids":["F1"]}'
    llm, mock = make(db, good, good, baml_purposes={"resolve": "prompt"})
    p = CachedPrompt("facts " * 600, "the question")
    assert llm.structured("resolve", p, Resolved).answer == "Yes"
    req = mock.requests[0]
    assert not req.native and isinstance(req.prompt, CachedPrompt) and req.prompt.stable == p.stable
    assert req.prompt.variable.startswith("the question") and "Answer in JSON" in req.prompt.variable
    llm.structured("matching", "p", Resolved)       # other purposes are untouched
    assert mock.requests[1].native


def test_budgets_apply_to_repair_and_prompt_modes(db):
    from internpilot.config import BudgetConfig
    from internpilot.inference.types import BudgetExceeded

    for mode in ("repair", "prompt"):
        llm, mock = make(db, MALFORMED, baml=mode, budgets=BudgetConfig(per_application_usd=0.0000001))
        tok = CURRENT_JOB.set(f"job-{mode}")
        try:
            with pytest.raises(BudgetExceeded):
                llm.structured("resolve", f"p {mode}", Resolved)
        finally:
            CURRENT_JOB.reset(tok)
        assert mock.requests == []


def test_without_the_package_everything_falls_back_to_pydantic(db, monkeypatch):
    monkeypatch.setitem(sys.modules, "baml_py", None)
    monkeypatch.setitem(sys.modules, "baml_py.baml_py", None)
    bc._load.cache_clear()
    bc.format_text.cache_clear()
    try:
        good = '{"decision":"answer","answer":"Yes","fact_ids":["F1"]}'
        llm, mock = make(db, good, MALFORMED, good, baml="prompt")
        assert llm.structured("resolve", "a", Resolved).answer == "Yes" and mock.requests[0].native
        assert llm.structured("resolve", "b", Resolved).answer == "Yes"
        assert [r["status"] for r in rows(db)] == ["ok", "unparsed", "ok"]
    finally:
        bc._load.cache_clear()
        bc.format_text.cache_clear()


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
def test_the_anthropic_request_still_asks_for_the_schema(db):
    llm, sent = anthropic_llm(db, '{"decision":"answer","answer":"Yes"}', "end_turn")
    assert llm.structured("matching", "p", Resolved).answer == "Yes"
    fmt = sent[0]["output_config"]["format"]
    assert fmt["type"] == "json_schema" and set(fmt["schema"]["properties"]) == set(Resolved.model_fields)
    llm.cfg.baml = "prompt"
    llm.structured("matching", "q", Resolved)
    assert "format" not in sent[1]["output_config"] and "Answer in JSON" in sent[1]["messages"][0]["content"]


def test_openai_and_gemini_leave_the_schema_out_in_prompt_mode(monkeypatch):
    import httpx

    from internpilot.inference.registry import Registry
    from internpilot.inference.types import Request

    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": MALFORMED}}], "usage": {},
                                         "candidates": [{"content": {"parts": [{"text": MALFORMED}]}}]})

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    t = httpx.MockTransport(answer)
    reg = Registry()
    for p, m in ((OpenAICompatibleProvider("ollama", "http://x/v1", transport=t), "gpt-6-luna"),
                 (GeminiProvider(transport=t), "gemini-3.1-flash-lite")):
        for native in (True, False):
            r = p.complete(reg.get(m), Request("resolve", "s", "p", 100, schema=Resolved, native=native))
            assert r.parsed is None and r.text == MALFORMED
    assert "response_format" in sent[0] and "response_format" not in sent[1]
    assert "responseJsonSchema" in sent[2]["generationConfig"] and \
        "responseJsonSchema" not in sent[3]["generationConfig"]


def test_the_type_text_is_shorter_than_the_json_schema():
    for schema in (Resolved, EssayOut, BriefOut):
        assert estimate_tokens(bc.format_text(schema)) < 0.75 * estimate_tokens(json.dumps(schema.model_json_schema()))


def test_a_bare_off_in_yaml_means_off():
    """YAML reads `off` as False; the agent must still start."""
    import yaml

    cfg = LLMConfig(**yaml.safe_load("baml: off\nbaml_purposes: {essay: off, resolve: repair}"))
    assert cfg.baml == "off" and cfg.baml_purposes == {"essay": "off", "resolve": "repair"}
