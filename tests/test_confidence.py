"""Per-answer confidence (decision 082): the pure scoring rules."""
import dataclasses

import pytest

from internpilot.agents.confidence import SENSITIVE_REASON, Evidence, assess, fingerprint, says_more
from internpilot.config import ApplicationConfig, ConfidenceConfig

L = ConfidenceConfig()


def level(**kw):
    return assess(Evidence(**kw), L).level


@pytest.mark.parametrize("want,kw", [
    ("high", {"source": "saved_exact"}),
    ("high", {"source": "profile"}),
    ("high", {"source": "rule"}),
    ("high", {"source": "resume"}),
    ("high", {"source": "profile", "fit": "contained"}),
    ("medium", {"source": "saved_loose", "similarity": 0.85}),
    ("high", {"source": "saved_loose", "similarity": 0.99}),
    ("medium", {"source": "saved_loose", "similarity": 0.99, "one_topic": True}),
    ("low", {"source": "saved_loose", "similarity": 0.99, "gap": 0.01}),
    ("medium", {"source": "saved_loose", "similarity": 0.85, "gap": 0.4}),
    ("medium", {"source": "model", "direct": False}),
    ("high", {"source": "model", "direct": True}),
    ("medium", {"source": "model", "direct": True, "options_seen": False}),
    ("medium", {"source": "model", "direct": None, "cached": True}),
    ("medium", {"source": "model", "direct": True, "repaired": True}),
    ("low", {"source": "model", "direct": None, "cached": True, "repaired": True}),
    ("medium", {"source": "essay", "quality": 1.0}),
    ("medium", {"source": "essay", "quality": 0.5}),
    ("medium", {"source": "profile", "fit": "similar", "fit_similarity": 0.9}),
    ("low", {"source": "profile", "fit": "similar", "fit_similarity": 0.46}),
    ("medium", {"source": "profile", "fit": "first"}),
    ("medium", {"source": "saved_exact", "dropped": True}),
    ("low", {"source": "saved_exact", "conflict": True}),
    ("high", {"source": "saved_exact", "conflict": True, "confirmed": True}),
    ("medium", {"source": "profile", "fit": "extra"}),
    ("medium", {"source": "resume", "absent": True}),
    ("medium", {"source": "saved_loose", "similarity": 0.99, "reworded": True}),
    ("medium", {}),
])
def test_levels(want, kw):
    c = assess(Evidence(**kw), L)
    assert c.level == want and 0 <= c.score <= 1 and c.reasons


def test_the_two_similarity_scales_have_their_own_threshold():
    lim = ConfidenceConfig(loose_semantic=0.97, loose_lexical=0.9)
    assert assess(Evidence(source="saved_loose", similarity=0.93), lim).level == "high"
    assert assess(Evidence(source="saved_loose", similarity=0.93, semantic=True), lim).level == "medium"


def test_more_doubt_never_raises_the_score():
    doubts = [{"conflict": True}, {"repaired": True}, {"dropped": True}, {"fit": "similar", "fit_similarity": 0.5},
              {"fit": "first"}, {"cached": True}, {"options_seen": False}, {"gap": 0.0}, {"fit": "extra"}, {"absent": True}, {"reworded": True}]
    for base in ({"source": s, "similarity": 0.99, "direct": True} for s in ("saved_exact", "saved_loose", "profile", "rule",
                                                                            "resume", "model", "essay", "unknown")):
        clean = Evidence(**base)
        for d in doubts:
            assert assess(dataclasses.replace(clean, **d), L).score <= assess(clean, L).score, (base, d)


def test_sensitive_reasons_say_nothing_about_the_answer():
    c = assess(Evidence(source="saved_exact", conflict=True, sensitive=True), L)
    assert c.level == "low" and c.reasons == [SENSITIVE_REASON]
    assert assess(Evidence(source="saved_exact", sensitive=True), L).reasons == []


def test_reasons_never_show_a_percentage():
    for src in ("saved_loose", "model", "essay"):
        assert not any(ch.isdigit() or ch == "%" for ch in " ".join(assess(Evidence(source=src), L).reasons))


def test_a_confirmation_belongs_to_one_answer_and_one_conflict():
    f = fingerprint("Yes", ["No"])
    assert f == fingerprint(" yes ", ["no"])
    assert f != fingerprint("No", ["No"]) and f != fingerprint("Yes", []) and f != fingerprint("Yes", ["Maybe"])
    assert "yes" not in f


def test_config_defaults_to_shadow_and_reads_yaml_off():
    assert ApplicationConfig().confidence.mode == "shadow"
    assert ConfidenceConfig(mode=False).mode == "off"     # YAML 1.1 reads a bare `off` as false
    with pytest.raises(ValueError):
        ConfidenceConfig(high=0.4, medium=0.5)


@pytest.mark.parametrize("answer,option,question,education,more", [
    ("Yes", "Yes, I already live in Denver", "Can you work from Denver?", False, True),
    ("Yes", "Yes, I agree", "Do you accept the terms?", False, False),
    ("No", "No, I do not have a disability and have not had one in the past", "Disability status", False, False),
    ("Civil Engineering", "Civil Engineering Technology", "Major", True, True),
    ("Civil Engineering", "Civil Engineering", "Major", True, False),
    ("Atlanta", "Atlanta, Georgia, United States", "City", False, False),
])
def test_an_option_that_claims_more_than_the_answer(answer, option, question, education, more):
    assert says_more([answer], option, question, education) is more
