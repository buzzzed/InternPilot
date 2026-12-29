"""Confidence end to end (decision 082): the evidence each source gives, what the form filler does with it, and the
live Submit it holds. No model is called: model answers are mocked, so real model accuracy is not measured here."""
import asyncio
import json

import pytest
from conftest import dashboard_client, live_apply
from playwright.async_api import async_playwright
from test_candidate_intelligence import StubLLM, fid, job, pa, transfer_profile  # noqa: F401 - fixtures

from internpilot.agents import standing
from internpilot.agents.confidence import SENSITIVE_REASON
from internpilot.agents.recovery_review import answerable_now
from internpilot.agents.resolver import Question, QuestionResolver
from internpilot.agents.responses import ResponseAgent
from internpilot.agents.writing.backlog import _is_written_question
from internpilot.ats.forms import SCAN_JS, FormFiller
from internpilot.config import ConfidenceConfig
from internpilot.models import AppStatus, Job, JobStatus, PendingQuestion
from internpilot.profile_changes import resolve_open_questions

YN = ["Yes", "No"]


def make(pa, db, llm=None, mode="enforce"):  # noqa: F811
    ra = ResponseAgent(pa, db, llm)
    return FormFiller(pa, ra, "resume.pdf", resolver=QuestionResolver(pa, ra, db, llm),
                      confidence=ConfidenceConfig(mode=mode) if mode else None)


def select(label, options, required=True, name="q"):
    opts = "".join(f"<option>{o}</option>" for o in options)
    return f'<label for="{name}">{label}</label><select id="{name}" {"required" if required else ""}>' \
           f"<option value=''>Select...</option>{opts}</select>"


def fill(ff, html, j=None):
    """Fill a real form in a browser. Returns (report, what the form holds)."""
    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            try:
                page = await b.new_page()
                await page.set_content(f"<form>{html}</form>")
                rep = await ff.fill(page, j or job(), await page.evaluate(SCAN_JS))
                held = await page.evaluate("""() => Object.fromEntries([...document.querySelectorAll(
                    'select,textarea,input:not([type=radio]):not([type=checkbox])')].map(e => [e.id, e.value]))""")
                ticked = await page.evaluate("() => [...document.querySelectorAll('input:checked')].map(e => e.value)")
                return rep, held, ticked
            finally:
                await b.close()
    return asyncio.run(go())


def verdicts(rep):
    return {i["question"]: (i["level"], i["action"]) for i in rep.confidence}


# ------------------------------------------------------------------ evidence
LOOSE = ("Will you be able to work overtime hours on weekends and public holidays during the summer season if "
         "required?")
NEAR = LOOSE.replace("and public", "or bank")
OPPOSITE = LOOSE.replace("weekends", "weekdays")     # as close as NEAR by its words, and a different question


def test_exact_and_loose_saved_answers_report_how_they_matched(pa, db):  # noqa: F811
    res = QuestionResolver(pa, ResponseAgent(pa, db, None), db, None)
    q = Question(LOOSE, "select", YN)
    db.kb_put(NEAR, "Yes", category="availability")
    loose = res.memory(q, "Acme")[0].basis
    assert loose["source"] == "saved_loose" and 0.8 <= loose["similarity"] < 0.92 and loose["gap"] is None
    db.kb_put(OPPOSITE, "No", category="availability")
    assert res.memory(q, "Acme")[0].basis["gap"] == 0
    db.kb_put(LOOSE, "Yes", category="availability")
    assert res.memory(q, "Acme")[0].basis["source"] == "saved_exact"


def test_model_answers_say_whether_a_fact_states_them(pa, db):  # noqa: F811
    major = fid(pa, "education.current")
    llm = StubLLM(lambda p: {"decision": "answer", "answer": "Computer Engineering", "fact_ids": [major], "why": "x"})
    res = QuestionResolver(pa, ResponseAgent(pa, db, llm), db, llm)
    q = Question("Which program are you in?", "text", [], True)
    first, _ = res.reason(q, job())
    assert first.basis == {"source": "model", "cached": False, "options_seen": True, "direct": True}
    again, why = res.reason(q, job())
    assert len(llm.calls) == 1 and "reused" in why and again.basis["cached"] is True
    yes = StubLLM(lambda p: {"decision": "answer", "answer": "Yes", "fact_ids": [major], "why": "x"})
    res = QuestionResolver(pa, ResponseAgent(pa, db, yes), db, yes)
    inferred, _ = res.reason(Question("Is your program accredited engineering?", "combobox", [], True), job())
    assert inferred.basis["direct"] is False and inferred.basis["options_seen"] is False


# ------------------------------------------------------------------ what the filler does
def loosely_saved(db):
    db.kb_put(NEAR, "Yes", category="availability")


def test_a_medium_answer_is_entered_and_marked(pa, db):  # noqa: F811
    loosely_saved(db)
    rep, form, _ = fill(make(pa, db), select(LOOSE, YN))
    assert form["q"] == "Yes" and verdicts(rep)[LOOSE] == ("medium", "check")
    assert [(c.question, c.reason, c.proposed) for c in rep.checks] == [(LOOSE, "check", "Yes")] and not rep.pending


def test_similar_questions_with_different_saved_answers_are_asked(pa, db):  # noqa: F811
    loosely_saved(db)
    db.kb_put(OPPOSITE, "No", category="availability")
    rep, form, _ = fill(make(pa, db), select(LOOSE, YN))
    assert form["q"] == "" and rep.pending[0].reason == "check" and verdicts(rep)[LOOSE] == ("low", "ask")


@pytest.mark.parametrize("required", [True, False])
def test_conflicting_answers_are_asked_when_required_and_blank_when_optional(pa, db, required):  # noqa: F811
    text = "Are you able to relocate?"
    pa.p.work_authorization.willing_to_relocate = True
    db.kb_put(text, "No", category="location")
    rep, form, _ = fill(make(pa, db), select(text, YN, required))
    assert form["q"] == "" and text not in rep.filled
    assert verdicts(rep)[text] == ("low", "ask" if required else "blank")
    assert [(p.reason, p.proposed) for p in rep.pending] == ([("check", "No")] if required else [])


def test_two_saved_answers_to_one_question_that_disagree_are_low(pa, db):  # noqa: F811
    text = "Do you own a car?"
    db.kb_put(text, "Yes", category="other")
    db.kb_put(text, "No", category="other", scope="company:acme robotics")
    rep, form, _ = fill(make(pa, db, mode="shadow"), select(text, YN))
    assert verdicts(rep)[text][0] == "low"
    # enforce: the answer saved for this employer is the more specific one, and overrides the general one on purpose
    rep, form, _ = fill(make(pa, db), select(text, YN))
    assert form["q"] == "No" and verdicts(rep)[text][0] == "high"


def test_an_option_that_hardly_matches_is_never_clicked(pa, db):  # noqa: F811
    text = "Which bike do you ride?"
    db.kb_put(text, "Trek touring bicycle", category="other")
    html = f"<fieldset><legend>{text}</legend>" + "".join(
        f'<label><input type="radio" name="b" value="{v}" required>{v}</label>' for v in
        ("Trek touring cycle", "Something else")) + "</fieldset>"
    ff = make(pa, db)
    ff.conf.option_similarity = 0.95
    rep, _, ticked = fill(ff, html)
    assert ticked == [] and rep.pending[0].reason == "check" and rep.pending[0].proposed == "Trek touring cycle"
    ff = make(pa, db, mode="shadow")
    ff.conf.option_similarity = 0.95
    rep, _, ticked = fill(ff, html)
    assert ticked == ["Trek touring cycle"] and verdicts(rep)[text][0] == "low"


def test_a_repaired_choice_is_marked(pa, db):  # noqa: F811
    # "Computer Engineering" (the profile's major) is not offered; the model picks the closest truthful option.
    opts = ["Zoology", "Hardware and Systems"]
    llm = StubLLM(lambda p: {"decision": "answer", "answer": opts[1], "fact_ids": [fid(pa, "education.current")],
                             "why": "x"})
    rep, form, _ = fill(make(pa, db, llm), select("Major", opts))
    assert form["q"] == opts[1] and verdicts(rep)["Major"] == ("medium", "check")


def test_sensitive_questions_never_reach_a_model_and_keep_no_detail(pa, db):  # noqa: F811
    text = "Do you have any relatives employed by this company?"
    db.kb_put("Is any family member of yours working for us?", "No", category="relatives")
    llm = StubLLM()
    rep, form, _ = fill(make(pa, db, llm), select(text, YN) + select("Have you ever been convicted of a felony?", YN,
                                                                     name="c"))
    assert form["q"] == "No" and not llm.calls
    item = next(i for i in rep.confidence if i["question"] == text)
    assert item["level"] == "medium" and item["reasons"] == [SENSITIVE_REASON]
    assert [p.reason for p in rep.pending] == ["sensitive"]       # the felony question still goes to the person
    for i in rep.confidence:                                      # no record carries an answer
        assert set(i) <= {"question", "level", "score", "reasons", "required", "action", "asked_as"}


def test_a_high_answer_never_unlocks_a_question_only_the_person_answers(pa, db):  # noqa: F811
    ff = make(pa, db)
    ff.conf.high = ff.conf.medium = 0.0       # everything is "high"
    rep, form, _ = fill(ff, select("Have you ever been convicted of a felony?", YN))
    assert form["q"] == "" and rep.pending[0].reason == "sensitive"


def test_shadow_and_off_fill_exactly_the_same_form(pa, db):  # noqa: F811
    pa.p.work_authorization.willing_to_relocate = True
    loosely_saved(db)
    db.kb_put("Are you able to relocate?", "No", category="location")
    db.kb_put("Which sites suit you?", "Austin, Boston", category="other")
    boxes = "<fieldset><legend>Which sites suit you?</legend>" + "".join(
        f'<label><input type="checkbox" name="s" value="{v}">{v}</label>' for v in ("Austin", "Boston", "Denver")) + \
        "</fieldset>"
    html = select(LOOSE, YN) + select("Are you able to relocate?", YN, name="r") + select("Major", ["Zoology"], name="m") \
        + boxes
    got = {m: fill(make(pa, db, mode=m), html) for m in (None, "off", "shadow")}
    want = got[None]
    for m in ("off", "shadow"):
        rep, form, ticked = got[m]
        assert (form, ticked) == want[1:] and rep.filled == want[0].filled and rep.sources == want[0].sources
        assert [(p.question, p.reason) for p in rep.pending] == [(p.question, p.reason) for p in want[0].pending]
    assert got["off"][0].confidence == [] and verdicts(got["shadow"][0])["Are you able to relocate?"] == ("low", "ask")


def test_a_confirmed_multiple_choice_answer_keeps_every_choice(pa, db):  # noqa: F811
    opts = ("Austin, TX", "Seattle, WA", "Denver, CO")
    db.kb_put("Which sites suit you?", "Seattle, WA, Austin, TX", category="other")
    html = "<fieldset><legend>Which sites suit you?</legend>" + "".join(
        f'<label><input type="checkbox" name="s" value="{v}">{v}</label>' for v in opts) + "</fieldset>"
    _, _, ticked = fill(make(pa, db), html)
    assert ticked == ["Austin, TX", "Seattle, WA"]


@pytest.mark.parametrize("mode", ["shadow", "enforce"])
def test_a_scoring_error_never_costs_a_fill(pa, db, mode, monkeypatch, caplog):  # noqa: F811
    loosely_saved(db)
    ff = make(pa, db, mode=mode)
    monkeypatch.setattr(ff.resolver, "rivals", lambda *a, **k: 1 / 0)
    rep, form, _ = fill(ff, select(LOOSE, YN))
    assert form["q"] == "Yes" and not rep.errors
    assert verdicts(rep)[LOOSE] == ("medium", "check")      # not known to be right, so not treated as high


def test_an_answer_for_every_employer_is_high_unless_the_profile_contradicts_it(pa, db):  # noqa: F811
    standing.save(db, {"no_ties": {"on": True}, "summer_onsite": {"on": True}, "privacy_ack": {"on": True}})
    ties, move = "Do you have any relatives employed by this company?", "Are you willing to relocate for the summer internship?"
    box = '<label><input type="checkbox" id="p" value="ok" required>I acknowledge the applicant privacy notice</label>'
    rep, form, ticked = fill(make(pa, db), select(ties, YN) + select(move, YN, name="m") + box)
    assert (form["q"], form["m"], ticked) == ("No", "Yes", ["ok"]) and not rep.checks and not rep.pending
    assert {i["level"] for i in rep.confidence} == {"high"} and len(rep.confidence) == 3
    pa.p.work_authorization.willing_to_relocate = False
    rep, form, _ = fill(make(pa, db), select(move, YN))
    assert form["q"] == "" and verdicts(rep)[move] == ("low", "ask") and rep.pending[0].reason == "check"


# ------------------------------------------------------------------ confirming
def test_confirm_then_edit(pa, db):  # noqa: F811
    text = "Are you able to relocate?"
    pa.p.work_authorization.willing_to_relocate = True
    db.kb_put(text, "No", category="location")
    j = job()
    db.save_job(j)

    def attempt():
        ff = make(pa, db)
        rep, form, _ = fill(ff, select(text, YN), j)
        return rep, form["q"], ff

    rep, value, ff = attempt()
    assert value == "" and rep.pending
    p = rep.pending[0]
    q = db.add_question(PendingQuestion(job_id=j.id, question=p.question, field_type=p.field_type, options=p.options,
                                        reason=p.reason, answer=p.proposed))
    ff.resolver.remember(q.id, p.proposed, j.company, p.question, p.field_type, p.options)
    rep, value, _ = attempt()
    assert value == "No" and verdicts(rep)[text][0] == "high"          # settled: not asked again
    # Editing the answer afterwards drops the confirmation, whichever way it is written.
    row = next(r for r in db.kb_all() if (r["context"] or "").startswith("confirmed:"))   # saved for this employer
    db._exec("UPDATE kb_answers SET answer='No, never' WHERE qkey=:k", {"k": row["qkey"]})
    pa.invalidate_kb()
    rep, value, _ = attempt()
    assert value == "" and verdicts(rep)[text][0] == "low"


def test_confirming_one_wording_does_not_answer_another(pa, db):  # noqa: F811
    res = QuestionResolver(pa, ResponseAgent(pa, db, None), db, None)
    ids = []
    for company, text in (("Acme", "Desired salary?"), ("Beta", "Desired salary?"), ("Core", "Expected hourly rate?")):
        j = job(company)
        db.save_job(j)
        ids.append(db.add_question(PendingQuestion(job_id=j.id, question=text, reason="check", answer="$30/hour")).id)
    res.remember(ids[0], "$30/hour", "Acme", "Desired salary?", "text", [])
    assert [q.id for q in db.list_questions("open")] == [ids[2]]


def test_a_dismissed_check_forgets_the_proposed_answer(pa, db):  # noqa: F811
    j = job()
    db.save_job(j)
    q = db.add_question(PendingQuestion(job_id=j.id, question="Any relatives here?", reason="check", answer="No"))
    assert db.dismiss_questions(j.id) == 1
    assert next(x for x in db.list_questions("dismissed") if x.id == q.id).answer is None


def test_nothing_settles_a_check_question_but_the_person(container):
    c = container
    c.profile.p.work_authorization.willing_to_relocate = True
    j = Job(id="k1", source="x", company="Acme", title="Intern", apply_url="https://x.test/1", status=JobStatus.NEEDS_INPUT)
    c.db.save_job(j)
    c.db.add_question(PendingQuestion(job_id="k1", question="Are you able to relocate?", field_type="select", options=YN,
                                      reason="check", answer="No"))
    assert resolve_open_questions(c.db, c.profile)["questions_answered"] == 0
    assert answerable_now(c, "Are you able to relocate?", "select", YN, "Acme", "check") is None
    assert not _is_written_question({"question": "Tell us about yourself", "field_type": "textarea", "options": "[]",
                                     "reason": "check"})
    standing.save(c.db, {"summer_onsite": {"on": True}})
    assert standing.answer_waiting(c.db) == 0
    assert c.db.open_question_count("k1") == 1


# ------------------------------------------------------------------ live Submit
def live_job(c):
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    j = Job(source="test", external_id="conf", company="Acme Robotics", title="Software Engineering Intern (Summer 2027)",
            location="Austin, TX", description="Python, C++, Linux.", apply_url=f"{base}/gh/1", ats="sim",
            status=JobStatus.QUEUED_AUTO)
    c.db.save_job(j)
    return j


@pytest.mark.timeout(240)
def test_a_medium_answer_holds_a_live_submit_until_it_is_confirmed(container, submissions):
    c = container
    c.settings.application.auto_submit, c.settings.application.dry_run = True, False
    c.settings.application.confidence.mode = "enforce"
    j, before = live_job(c), len(submissions())
    app = live_apply(c, j)
    assert app.status == AppStatus.NEEDS_INPUT, app.error
    assert {p["kind"] for p in app.evidence["checks"]["problems"]} == {"confidence"}
    assert len(submissions()) == before and c.db.intent_state(app.id) is None      # Submit was never clicked
    assert c.db.authorization(j.id) is not None                                    # and stays authorized
    essay = "Why are you interested in this internship? *"
    with dashboard_client(c) as web:
        group = web.get("/api/attention").json()["questions"][0]
        q = next(x for x in group["questions"] if x["question"] == essay)
        assert q["reason"] == "check" and q["why"] and len(q["proposed"]) > 120    # the whole text, not the short copy
        r = web.post(f"/api/questions/{q['id']}", json={"answer": q["proposed"]})
        assert r.status_code == 200 and r.json()["resumed"] == [j.id]
    app = c.application.apply(c.db.get_job(j.id), submit=True)
    assert app.status == AppStatus.SUBMITTED, app.error
    assert app.answer_sources[essay] == "kb" and len(submissions()) == before + 1


@pytest.mark.timeout(240)
def test_dry_runs_continue_and_shadow_holds_nothing(container, submissions):
    c = container
    c.settings.application.confidence.mode = "enforce"
    dry = c.application.apply(live_job(c), submit=False)
    assert dry.status == AppStatus.DRY_RUN_OK, dry.error
    assert any(i["action"] == "check" for i in dry.evidence["confidence"]["answers"])
    c.settings.application.auto_submit, c.settings.application.dry_run = True, False
    c.settings.application.confidence.mode = "shadow"
    before = len(submissions())
    app = live_apply(c, live_job(c))
    assert app.status == AppStatus.SUBMITTED, app.error
    assert len(submissions()) == before + 1 and app.evidence["confidence"]["mode"] == "shadow"
    stored = json.dumps(c.db.list_applications(app.job_id)[0].evidence["confidence"])
    assert "alex.rivera" not in stored and "555" not in stored


def test_enforce_without_a_verdict_does_not_submit(profile_agent, tmp_path):
    from internpilot.agents.application import presubmit_problems
    from internpilot.models import Application
    from internpilot.pdfutil import write_minimal_pdf

    write_minimal_pdf(tmp_path / "r.pdf", "x")
    a = Application(job_id="x", answers={"Do you like rain?": "Yes"}, answer_sources={"Do you like rain?": "kb"})

    def kinds(on):
        return {k for k, _ in presubmit_problems(job(), a, profile_agent, str(tmp_path / "r.pdf"), [], {"ok": True}, on)}

    assert kinds(False) == set() and kinds(True) == {"confidence"}
    a.evidence["confidence"] = {"answers": [{"question": "Do you like rain?", "level": "high", "action": "fill"}]}
    assert kinds(True) == set()
