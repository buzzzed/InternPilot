"""The essay writer (internpilot/agents/writing): intent, ranking, verification, style, backlog clearing.

Synthetic profile only (profiles/example_profile.yaml): SensorBot (E1), DocChat (E2), and a firmware-tools
internship with one stated number, 200,000 log records (E3).
"""
import json

import pytest
from conftest import EXAMPLE_PROFILE

from internpilot.agents.accomplishments import Context, terms
from internpilot.agents.profile import CandidateProfile, ProfileAgent
from internpilot.agents.responses import ResponseAgent
from internpilot.agents.writing import (
    NO_AI_POLICY,
    Draft,
    backlog,
    candidate,
    company,
    pending_reason,
    quality,
    style,
    verify,
)
from internpilot.agents.writing import intent as intents
from internpilot.llm import LLMUnavailable
from internpilot.models import Job, JobStatus, PendingQuestion

POSTING = ("Build Python services and embedded tooling for our robot fleet. You will write Python and C++, work "
           "with Linux, REST APIs and SQL, and help with ROS integration. Experience with Raspberry Pi projects "
           "is a plus.")


def job(desc: str = POSTING, company_name: str = "Acme Robotics", jid: str = "j-essay") -> Job:
    return Job(id=jid, source="sim", company=company_name, title="Software Engineering Intern", description=desc,
               apply_url=f"https://example.test/{jid}")


class StubLLM:
    def __init__(self, fn=None, fail: Exception | None = None):
        self.fn, self.fail, self.calls = fn, fail, []

    def available(self):
        return True

    def model_for(self, purpose):
        return "stub"

    def structured(self, purpose, prompt, schema, effort=None, max_tokens=4000):
        self.calls.append(purpose)
        if self.fail is not None:
            raise self.fail
        return schema.model_validate(self.fn(purpose, prompt))


@pytest.fixture
def pa(db):
    return ProfileAgent(CandidateProfile.load(EXAMPLE_PROFILE), db)


@pytest.fixture
def items(pa):
    return {a.id: a for a in candidate.extract(pa, job())}


# ------------------------------------------------------------------ intent and limits
@pytest.mark.parametrize("question,kind", [
    ("Why do you want to work at Acme Robotics?", "why_company"),
    ("Why are you interested in this position?", "why_role"),
    ("Describe a time you led a team through a hard deadline.", "leadership"),
    ("What is your most exceptional technical accomplishment?", "accomplishment"),
    ("Tell us about the most challenging engineering project you have worked on.", "technical_challenge"),
    ("Describe your experience with AI or machine learning tools.", "ai_experience"),
    ("What makes you different from other candidates?", "differentiation"),
    ("Tell us about a time you failed.", "personal_story"),
    ("Describe your technical experience with CUDA.", "skill_experience"),
])
def test_questions_are_classified_by_what_they_ask(question, kind):
    assert intents.classify(question) == kind


def test_limits_are_read_from_the_question_and_the_field():
    lim = intents.limits("In 100 words or fewer, why us?", None)
    assert lim.words == 100
    assert intents.limits("Why us? (max 500 characters)", None).chars == 500
    assert intents.limits("Why us?", 300).chars == 300
    lim = intents.limits("List three bullet points describing your strengths.", None)
    assert lim.bullets and lim.count == 3


def test_question_type_changes_what_counts():
    lead = intents.read("Describe a time you led a team.").weights
    tech = intents.read("What is your most exceptional technical accomplishment?").weights
    assert lead["ownership"] > tech["ownership"]
    assert tech["sophistication"] > lead["sophistication"]


# ------------------------------------------------------------------ candidate ranking
def test_scoring_ranks_on_ten_dimensions_and_picks_complementary_examples(items, pa):
    it = intents.read("What makes you a strong candidate? Give two examples.")
    ranked = candidate.score(list(items.values()), it, Context.read(job(), "strong"), terms("robot fleet"), "")
    assert all(set(a.scores) == set(candidate.DIMENSIONS) for a in ranked)
    assert len(candidate.DIMENSIONS) == 10
    chosen = candidate.select(ranked, 2)
    assert len({a.record for a in chosen}) == 2   # two different projects or roles, not two bullets of one


def test_stated_numbers_become_metrics_and_nothing_is_invented():
    ms = candidate.metrics_of("Cut cost per request from $0.020 to $0.0004 across 12 services.")
    texts = " ".join(m.text for m in ms)
    assert "98%" in texts and "12" in texts
    assert candidate.metrics_of("Built a robot.") == ()


def test_a_question_naming_a_tool_needs_evidence_with_that_tool(items):
    it = intents.read("Describe your technical experience with CUDA.")
    ranked = candidate.score(list(items.values()), it, Context.read(job(), ""), set(), "CUDA")
    assert candidate.eligible(ranked, it, "Describe your technical experience with CUDA.") == []


# ------------------------------------------------------------------ verification
def _brief():
    return company.brief(job())


def test_verifier_rejects_invented_numbers_tools_and_upgrades(items):
    b = _brief()
    ok = verify.check([verify.Claim("I wrote Python tools that parsed 200,000 test log records.", ["E3"])],
                      items, {}, b, "Why us?", "Acme Robotics")
    assert ok.ok, ok.problems
    bad_number = verify.check([verify.Claim("I wrote Python tools that parsed 900,000 log records.", ["E3"])],
                              items, {}, b, "Why us?", "Acme Robotics")
    assert not bad_number.ok
    bad_tool = verify.check([verify.Claim("I built SensorBot's dashboard in Kubernetes and Rust.", ["E1"])],
                            items, {}, b, "Why us?", "Acme Robotics")
    assert not bad_tool.ok
    upgraded = verify.check([verify.Claim("I led the team that wrote the firmware log tools.", ["E3"])],
                            items, {}, b, "Why us?", "Acme Robotics")
    assert not upgraded.ok
    uncited = verify.check([verify.Claim("I built a Raspberry Pi robot.", [])], items, {}, b, "Why us?",
                           "Acme Robotics")
    assert not uncited.ok
    unknown = verify.check([verify.Claim("I built a Raspberry Pi robot.", ["E9"])], items, {}, b, "Why us?",
                           "Acme Robotics")
    assert not unknown.ok
    superlative = verify.check([verify.Claim("I built the best Raspberry Pi robot in the world.", ["E1"])],
                               items, {}, b, "Why us?", "Acme Robotics")
    assert not superlative.ok


def test_the_postings_tools_and_numbers_never_become_the_candidates(items):
    b = company.brief(job("We run Kubernetes and Terraform; 3 years of experience preferred. Python services."))

    def ok(text, ev=()):
        return verify.check([verify.Claim(text, list(ev))], items, {}, b, "Why us?", "Acme Robotics").ok
    assert not ok("Three years of production work with Kubernetes and Terraform.")
    assert not ok("Kubernetes and Terraform, which the team uses, are part of my daily toolkit.")
    assert not ok("I built a Raspberry Pi robot on Kubernetes, which the team uses too.", ["E1"])
    assert ok("I'd like to bring that experience to Acme Robotics' work on Kubernetes and Terraform.")
    assert ok("I built a Raspberry Pi robot that streams readings to a FastAPI dashboard.", ["E1"])


GOAL_QUESTION = "In your own words, what do you want to get out of the AcmeU Internship program?"
GOAL_POSTING = "We write object-oriented Kotlin on Kubernetes. Top Secret clearance and a PhD are a plus."


def _goal_ok(items, text, *ev):
    b = company.EmployerBrief("Acme Robotics", "Software Intern", source_text=GOAL_POSTING)
    return verify.check([verify.Claim(text, list(ev))], items, {}, b, GOAL_QUESTION, "Acme Robotics").ok


@pytest.mark.parametrize("text", [
    "From AcmeU, I want to learn how a team designs systems that people use every day.",
    "From AcmeU, I want to learn how a team plans, builds and tests its work with customers.",
    "I also want to learn object-oriented design.",
    "I'd like to learn Kotlin at Acme Robotics.",
    "I'd like to learn how Acme Robotics uses Kotlin and Kubernetes.",
    "I hope to learn Kotlin from engineers who write it every day.",
])
def test_goal_sentences_may_name_the_program_and_what_they_want_to_learn(items, text):
    """The prompt promises the model that a sentence about what comes next needs no evidence."""
    assert _goal_ok(items, text)


@pytest.mark.parametrize("text", [
    "From AcmeU, I want to learn Terraform.",                      # nobody named it
    "At Globex, I want to learn how teams work.",
    "Through Kotlin, I want to learn how teams work.",
    "From leading Kotlin migrations, I want to learn how teams scale.",
    "After building Kotlin services, I want to learn how a team designs systems.",
    "I want to learn more about the Kotlin services I built.",
    "I want to build on my Kotlin experience.",
    "I want to keep improving at Kotlin.",
    "I want to get better at Kotlin.",
    "I want to learn Kotlin better.",
    "I want to learn Kubernetes, having run it in production.",
    "I want to learn Kubernetes with a strong Kotlin foundation.",
    "I want to learn Kubernetes as a Kotlin developer.",
    "I want to learn Kubernetes and bring strong Kotlin skills to the team.",
    "I want to learn how teams work and have shipped Kotlin.",
    "I want to learn how teams work; Kotlin is a strength.",
    "I want to learn how teams work. Kotlin is second nature.",
    "I want to learn how teams work with an active Top Secret clearance.",
    "I want to learn how Kubernetes differs from the clusters run last summer.",
    "I want to learn Kubernetes on top of Kotlin.",
    "I want to learn Kubernetes given fluency in Kotlin.",
    "I want to learn Kubernetes from a Kotlin perspective.",
    "I want to learn Kubernetes coming from Kotlin.",
    "I want to learn Kubernetes and Kotlin came easily.",
    "I want to learn how PhD researchers use Kotlin.",
    "I want to learn what separates good Kotlin from the Kotlin in class projects.",
    "I want to learn Kotlin at the level of the engineer who shipped it.",
    "I used Kotlin at AcmeU.",
])
def test_a_goal_sentence_never_carries_a_claim(items, text):
    assert not _goal_ok(items, text)
    assert not _goal_ok(items, text, "E1")


def test_the_prompt_names_the_skills_the_applicant_has_not_shown(pa, db):
    """The checker refuses these, so the model hears about them before it writes, not after three paid drafts."""
    prompts = []

    def answer(purpose, prompt):
        if purpose == "employer_brief":
            return {"priorities": [], "mission": ""}
        prompts.append(prompt)
        return {"decision": "answer", "why": "", "sentences": [
            {"text": "I built a Raspberry Pi robot that streams readings to a FastAPI dashboard.", "evidence": ["E1"]},
            {"text": "I want to learn Kubernetes.", "evidence": []}]}
    ResponseAgent(pa, db, StubLLM(answer)).write(
        "What do you hope to learn in this internship?", job("We run Python services on Kubernetes and Terraform."))
    line = next(x for x in prompts[0].splitlines() if "does not show these" in x)
    assert "kubernetes" in line and "terraform" in line
    assert "python" not in line            # shown by the evidence, so free to use


@pytest.mark.parametrize("text", [
    "On my own, I built a Raspberry Pi robot.",
    "I built a Raspberry Pi robot by myself.",
    "I independently built a Raspberry Pi robot.",
    "I built a Raspberry Pi robot as a solo project.",
    "I was the sole developer who built a Raspberry Pi robot.",
])
def test_working_alone_is_a_claim_the_evidence_must_make(items, text):
    b = company.brief(job("You will work independently on Python services."))      # the posting's word is not proof
    assert not verify.check([verify.Claim(text, ["E1"])], items, {}, b, "Why us?", "Acme Robotics").ok
    facts = {"P9": "SensorBot was a solo project, built on my own, independently and by myself, as sole developer."}
    said = verify.check([verify.Claim(text, ["E1", "P9"])], items, facts, b, "Why us?", "Acme Robotics")
    assert said.ok, said.problems


def test_building_something_is_not_leading_it(items):
    b = _brief()
    led = verify.check([verify.Claim("I led the SensorBot project.", ["E1"])], items, {}, b, "Lead?", "Acme Robotics")
    assert not led.ok


def test_employer_brief_only_uses_the_employers_own_words():
    b = _brief()
    assert b.priorities and all(b.claimable(p) for p in b.priorities)
    assert not b.claimable("quantum cryptography")


# ------------------------------------------------------------------ style
def test_style_flags_ai_phrasing_and_polish_only_fixes_mechanics():
    text = "I am passionate about leveraging cutting-edge technology to delve into the robust tapestry of robotics."
    assert style.issues(text)
    assert style.naturalness(text) < style.naturalness("I built a Raspberry Pi robot that streams sensor readings.")
    assert "—" not in style.polish("I built it — fast.")
    assert "HumanWriting" not in style.guidance()   # principles, not copied text


# ------------------------------------------------------------------ the writer
def test_writer_answers_why_questions_locally_from_verified_facts(pa, db):
    ra = ResponseAgent(pa, db, None)
    d = ra.write("Why are you interested in this internship?", job())
    assert d.ok and d.source == "local", d.reason
    assert "Acme Robotics" in d.text and "Raspberry Pi" in d.text
    assert quality.within(d.text, intents.read("Why?"))


def test_writer_uses_model_output_only_after_checking_it(pa, db):
    def answer(purpose, prompt):
        if purpose == "employer_brief":
            return {"priorities": [], "mission": ""}
        return {"decision": "answer", "why": "", "sentences": [
            {"text": "On SensorBot, I built a Raspberry Pi robot that streams I2C light sensor readings to a "
                     "FastAPI dashboard.", "evidence": ["E1"]},
            {"text": "I'd like to bring that to Acme Robotics' Raspberry Pi and ROS integration work.",
             "evidence": []}]}
    llm = StubLLM(answer)
    d = ResponseAgent(pa, db, llm).write("Why are you interested in this internship?", job())
    assert d.ok and d.source not in {"local", "saved"} and "response" in llm.calls

    def invents(purpose, prompt):
        if purpose == "employer_brief":
            return {"priorities": [], "mission": ""}
        return {"decision": "answer", "why": "", "sentences": [
            {"text": "I cut SensorBot latency by 40% with a custom CUDA kernel.", "evidence": ["E1"]}]}
    d = ResponseAgent(pa, db, StubLLM(invents)).write("What is your most exceptional technical accomplishment?",
                                                      job(jid="j-other"))
    assert "40%" not in (d.text or "") and "CUDA" not in (d.text or "")


def test_outage_is_named_and_the_local_draft_is_a_stand_in(pa, db):
    err = LLMUnavailable("down")
    err.__cause__ = RuntimeError("credit balance is too low")
    d = ResponseAgent(pa, db, StubLLM(fail=err)).write("Why are you interested in this internship?", job())
    assert d.ok and not d.final           # written now, rewritten by the model when it is back


def test_person_only_questions_and_ai_bans_go_to_the_person(pa, db):
    ra = ResponseAgent(pa, db, None)
    story = ra.write("Tell us about a time you failed.", job())
    assert story.status == "person" and pending_reason(story) == "personal_story"
    banned = ra.write("Why are you interested?", job("Applicants must not use AI tools to write their answers."))
    assert banned.status == "person" and pending_reason(banned) == "ai_restricted"
    assert NO_AI_POLICY.search("Do not use AI to write your responses.")
    assert not NO_AI_POLICY.search("In your own words, why are you interested?")
    assert pending_reason(Draft(None, "unavailable", "AI writing is unavailable", "why_role")) == "writing_unavailable"


# ------------------------------------------------------------------ backlog
def _waiting_job(db, jid="j-backlog"):
    j = job(jid=jid)
    j.status = JobStatus.NEEDS_INPUT
    db.save_job(j)
    db.authorize([jid], "batch-1", "test")
    return j


def test_backlog_sweep_writes_labels_and_rechecks_as_a_dry_run(pa, db):

    j = _waiting_job(db)
    q = db.add_question(PendingQuestion(job_id=j.id, question="Why are you interested in this internship?",
                                        field_type="textarea"))
    ra = ResponseAgent(pa, db, None)
    preview = backlog.sweep(db, ra, apply=False, allow_model=False)
    assert preview["written"] == 1 and db.get_job(j.id).status == JobStatus.NEEDS_INPUT
    out = backlog.sweep(db, ra, allow_model=False)
    assert out["written"] == 1 and out["resumed"] == 1
    assert db.get_job(j.id).status == JobStatus.QUEUED_AUTO
    assert db.authorized_ids([j.id]) == set()     # a re-check never inherits a submit authorization
    assert "Acme Robotics" in db.list_questions("written")[0].answer
    assert q.id == db.list_questions("written")[0].id


def test_attention_shows_written_answers_beside_the_questions_still_open(pa, db):
    from internpilot.dashboard.queries import attention

    j = _waiting_job(db, "j-mixed")
    db.add_question(PendingQuestion(job_id=j.id, question="Why are you interested in this internship?",
                                    field_type="textarea"))
    db.add_question(PendingQuestion(job_id=j.id, question="Tell us about a time you failed.", field_type="textarea"))
    out = backlog.sweep(db, ResponseAgent(pa, db, None), allow_model=False)
    assert out["written"] == 1 and out["person"] == 1 and out["resumed"] == 0
    assert db.get_job(j.id).status == JobStatus.NEEDS_INPUT     # still waits on the person's own story
    group = next(g for g in attention(db)["questions"] if g["job_id"] == j.id)
    assert [q["reason"] for q in group["questions"]] == ["personal_story"]
    assert group["written"][0]["source"] == "ai" and "Acme Robotics" in group["written"][0]["answer"]
    assert not group["waiting_on_writer"]
    # The person still has to answer; when they do, the job resumes as a dry run, never a live Submit.
    assert db.authorized_ids([j.id]) == set()
    # A profile change reopens the AI answer so Needs Attention never shows text that will not be typed.
    assert db.clear_generated()["written_reopened"] == 1
    assert {q.reason for q in db.list_questions("open") if q.job_id == j.id} == {"unknown", "personal_story"}


def test_a_recovery_preview_changes_nothing(pa, db):
    from sqlalchemy import func, select

    from internpilot.schema import answer_cache, events

    def count(t):
        return db._all(select(func.count().label("n")).select_from(t))[0]["n"]
    before = (count(answer_cache), count(events))
    d = ResponseAgent(pa, db, None).write("Why are you interested in this internship?", job(), allow_model=False,
                                          preview=True)
    assert d.ok and (count(answer_cache), count(events)) == before


def test_backlog_sends_personal_questions_to_the_person_once(pa, db):
    j = _waiting_job(db, "j-story")
    db.add_question(PendingQuestion(job_id=j.id, question="Tell us about a time you failed.",
                                    field_type="textarea"))
    ra = ResponseAgent(pa, db, None)
    out = backlog.sweep(db, ra, allow_model=False)
    assert out == {**out, "written": 0, "person": 1, "resumed": 0}
    assert db.list_questions("open")[0].reason == "personal_story"
    assert db.get_job(j.id).status == JobStatus.NEEDS_INPUT
    again = backlog.sweep(db, ra, allow_model=False)
    assert again["checked"] == 0                  # remembered until the profile changes
    assert json.loads(db.get_state(backlog.STATE_KEY))


def test_fact_and_choice_questions_are_never_written(db):
    base = {"reason": "unknown", "options": "[]", "field_type": "textarea"}
    assert backlog._is_written_question({**base, "question": "Why do you want to join us?"})
    assert not backlog._is_written_question({**base, "question": "What is your GPA?"})
    assert not backlog._is_written_question({**base, "question": "Why us?", "options": '["A", "B"]'})
    assert not backlog._is_written_question({**base, "question": "I certify the above.", "reason": "attestation"})


# ------------------------------------------------------------------ cost platform (072): routed writing
def _routed_llm(db, script):
    from internpilot.config import LLMConfig
    from internpilot.inference.providers import MockProvider
    from internpilot.llm import LLM

    llm = LLM(LLMConfig(provider="mock", retry_base_seconds=0), db)
    mock = MockProvider(script=script)
    llm.providers["mock"] = mock
    return llm, mock


GROUNDED = [{"text": "On SensorBot, I built a Raspberry Pi robot that streams I2C light sensor readings to a "
                     "FastAPI dashboard.", "evidence": ["E1"]}]


def test_cheap_tier_writes_first_and_escalates_only_on_failed_grounding(pa, db):
    def script(spec, req):
        if req.purpose == "employer_brief":
            return {"priorities": [], "mission": ""}
        if spec.tier == 1:   # the cheap model invents a number: the fact check fails, so the next tier writes
            return {"decision": "answer", "why": "", "sentences": [
                {"text": "I cut SensorBot latency by 40% with a custom CUDA kernel.", "evidence": ["E1"]}]}
        return {"decision": "answer", "why": "", "sentences": GROUNDED}
    llm, mock = _routed_llm(db, script)
    d = ResponseAgent(pa, db, llm).write("What is your most exceptional technical accomplishment?", job())
    assert d.ok and "40%" not in d.text and d.source == "claude-sonnet-5-5", (d.reason, mock.calls)
    essays = [m for m, p in mock.calls if p == "essay"]
    assert essays == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    rows = db._all("SELECT model, status, escalated FROM llm_usage WHERE purpose = 'essay' ORDER BY id")
    assert [(r["status"], r["escalated"]) for r in rows] == [("invalid", 0), ("ok", 1)]


def test_core_answer_is_reused_for_the_next_employer_without_a_model_call(pa, db):
    def script(spec, req):
        if req.purpose == "employer_brief":
            return {"priorities": [], "mission": ""}
        return {"decision": "answer", "why": "", "sentences": GROUNDED}
    llm, mock = _routed_llm(db, script)
    ra = ResponseAgent(pa, db, llm)
    q = "What is your most exceptional technical accomplishment?"
    first = ra.write(q, job())
    assert first.ok and first.source == "claude-haiku-5-5"
    n = len([c for c in mock.calls if c[1] == "essay"])
    second = ra.write(q, job(company_name="Bolt Robotics", jid="j-bolt"))
    assert second.ok and second.source == "saved" and second.text == first.text
    assert len([c for c in mock.calls if c[1] == "essay"]) == n          # no new essay call
    assert db._all("SELECT COUNT(*) AS n FROM llm_usage WHERE purpose = 'essay' AND tier = 0")[0]["n"] == 1
