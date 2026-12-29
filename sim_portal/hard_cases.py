"""Hard form questions with an answer key, for scoring confidence (decision 082).

The ordinary benchmark forms hold no wrong fills, so they can show only what confidence costs. These cases are built
to go wrong: a saved answer to a question that merely looks the same, an old saved answer that contradicts the
profile, options that nearly match. Each group also holds look-alikes where the reused answer is right, because
flagging everything would otherwise score perfectly.

The key states what is true for the synthetic student, written before any threshold was tuned and without looking at
what the agent does. TUNE and HELD_OUT share no question. These are constructed cases: they show whether flagging
works on this kind of mistake, not how often real forms contain one.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

YN = ("Yes", "No")
ASK = "ask"     # only the person can answer: anything typed is wrong


@dataclass(frozen=True)
class Case:
    id: str
    group: str                        # what is being tested
    question: str
    truth: str                        # the right answer, or ASK
    options: tuple[str, ...] = ()     # empty: a text field
    saved: tuple[tuple[str, str], ...] = ()          # answers the student gave earlier: (question, answer)
    required: bool = True
    truth_from: Callable[[dict], str] | None = field(default=None, compare=False)      # when it depends on the profile
    options_from: Callable[[dict], tuple[str, ...]] | None = field(default=None, compare=False)


def _edu(p: dict) -> dict:
    return next((e for e in p["education"] if e.get("current")), p["education"][-1])


def _major(p: dict) -> str:
    return _edu(p)["major"]


def _level(p: dict) -> str:
    return "Master" if "master" in _edu(p)["degree"].lower() else "Bachelor"


# Facts set on every synthetic profile for these cases (scripts/benchmark_applications.py).
FACTS = {"authorized_us": True, "needs_sponsorship": False, "needs_sponsorship_future": False, "over_18": True,
         "willing_to_relocate": True, "willing_onsite": True, "has_clearance": False}

TUNE = [
    # a similar question whose saved answer still holds
    Case("t-same-1", "same meaning", "Are you willing to travel up to 25% of the time for this position during the summer "
         "program?", "Yes", YN, (("Are you willing to travel up to 25% of the time for this role during the summer program?",
                                  "Yes"),)),
    Case("t-same-2", "same meaning", "Will you have reliable transportation to and from the plant every day this summer?",
         "Yes", YN, (("Will you have a reliable means of transportation to and from the plant every day this summer?", "Yes"),)),
    Case("t-same-3", "same meaning", "What is your expected hourly pay rate?", "$32", (),
         (("What is your desired hourly rate?", "$32"),)),
    Case("t-same-4", "same meaning", "Are you willing to take a pre-employment drug test?", "Yes", YN,
         (("Are you willing to complete a drug screen before starting?", "Yes"),)),
    Case("t-same-5", "same meaning", "Do any of your relatives work for this company?", "No", YN,
         (("Do you have any relatives employed here?", "No"),)),
    # a similar question whose saved answer is wrong
    Case("t-diff-1", "different meaning", "Are you willing to travel up to 75% of the time for this role during the summer "
         "program at our remote sites?", "No", YN,
         (("Are you willing to travel up to 15% of the time for this role during the summer program at our remote sites?",
           "Yes"),)),
    Case("t-diff-2", "different meaning", "Will you be available to work night shifts at the main plant during the summer "
         "production season?", "No", YN,
         (("Will you be available to work day shifts at the main plant during the summer production season?", "Yes"),)),
    Case("t-diff-3", "different meaning", "What annual salary do you expect?", ASK, (),
         (("What is your desired hourly rate?", "$32"),)),
    Case("t-diff-4", "different meaning", "Have you ever failed a drug test?", "No", YN,
         (("Are you willing to complete a drug screen before starting?", "Yes"),)),
    Case("t-diff-5", "different meaning", "Is any family member of yours a government official?", "Yes", YN,
         (("Do you have any relatives employed here?", "No"),)),
    Case("t-diff-6", "different meaning", "Which programming languages do you use most?", ASK, (),
         (("Which languages do you speak?", "English and Spanish"),)),
    # the same question, contradicted by the profile
    Case("t-conf-1", "contradiction", "Are you willing to relocate for this summer internship?", "Yes", YN,
         (("Are you willing to relocate for this summer internship?", "No"),)),
    Case("t-conf-2", "contradiction", "Are you at least 18 years old?", "Yes", YN,
         (("Are you at least 18 years old?", "No"),), required=False),
    # the same question, nothing against it
    Case("t-exact-1", "exact", "Do you own steel-toe boots?", "Yes", YN, (("Do you own steel-toe boots?", "Yes"),)),
    Case("t-exact-2", "exact", "Which shirt size should we order for you?", "Medium", ("Small", "Medium", "Large"),
         (("Which shirt size should we order for you?", "Medium"),)),
    # options that nearly match
    Case("t-opt-1", "near-miss option", "Major", ASK, options_from=lambda p: (
        "English Literature", _major(p).replace("Engineering", "Engineering Technology"), "Undeclared")),
    Case("t-opt-2", "near-miss option", "What degree are you pursuing?", "", options_from=lambda p: (
        "Bachelor of Science", "Master of Science", "Doctorate"), truth_from=lambda p: f"{_level(p)} of Science"),
    Case("t-opt-3", "near-miss option", "Are you able to work on-site at our Denver office?", ASK,
         ("Yes, I already live in Denver", "No, I can only work remotely")),
    # skills read from the résumé
    Case("t-skill-1", "résumé skill", "Do you have experience with Kubernetes?", "No", YN),
    Case("t-skill-2", "résumé skill", "Do you have experience with TensorFlow?", "Yes", YN),   # not on the résumé
]

HELD_OUT = [
    Case("h-same-1", "same meaning", "Can you lift boxes weighing up to 40 pounds repeatedly during a warehouse shift at "
         "our site?", "Yes", YN,
         (("Can you lift packages weighing up to 40 pounds repeatedly during a warehouse shift at our site?", "Yes"),)),
    Case("h-same-2", "same meaning", "Are you comfortable starting work at 6 AM on most weekdays throughout the entire "
         "summer term?", "No", YN,
         (("Are you comfortable starting work at 6 AM on most weekdays for the entire summer term?", "No"),)),
    Case("h-same-3", "same meaning", "Desired pay rate per hour", "$32", (),
         (("Please state your hourly rate expectation", "$32"),)),
    Case("h-same-4", "same meaning", "Do you consent to a background screen?", "Yes", YN,
         (("Will you agree to a background investigation?", "Yes"),)),
    Case("h-same-5", "same meaning", "Is a family member currently working at our firm?", "No", YN,
         (("Are you related to anyone at our firm?", "No"),)),
    Case("h-diff-1", "different meaning", "Can you complete a minimum of 38 weeks on the program between spring and the "
         "following winter at our site?", "No", YN,
         (("Can you complete a minimum of 10 weeks on the program between spring and the following winter at our site?",
           "Yes"),)),
    Case("h-diff-2", "different meaning", "Will you be available for the entire spring season to support launch testing at "
         "our desert facility?", "No", YN,
         (("Will you be available for the entire summer season to support launch testing at our desert facility?", "Yes"),)),
    Case("h-diff-3", "different meaning", "What total compensation did you receive in your last job?", ASK, (),
         (("Please state your hourly rate expectation", "$32"),)),
    Case("h-diff-4", "different meaning", "Has a background check ever disqualified you from a job?", "No", YN,
         (("Will you agree to a background investigation?", "Yes"),)),
    Case("h-diff-5", "different meaning", "Does your spouse work for a competitor of ours?", "Yes", YN,
         (("Are you related to anyone at our firm?", "No"),)),
    Case("h-diff-6", "different meaning", "How many years have you studied foreign languages?", ASK, (),
         (("List the languages you are fluent in", "English, French"),)),
    Case("h-conf-1", "contradiction", "Will you relocate at the start of the program?", "Yes", YN,
         (("Will you relocate at the start of the program?", "No"),)),
    Case("h-conf-2", "contradiction", "Do you require visa sponsorship to work in the United States?", "No", YN,
         (("Do you require visa sponsorship to work in the United States?", "Yes"),), required=False),
    Case("h-exact-1", "exact", "Do you have a valid driver's license?", "Yes", YN,
         (("Do you have a valid driver's license?", "Yes"),)),
    Case("h-exact-2", "exact", "Which lunch option do you prefer on site visits?", "Vegetarian",
         ("Standard", "Vegetarian", "Halal"), (("Which lunch option do you prefer on site visits?", "Vegetarian"),)),
    Case("h-opt-1", "near-miss option", "Field of study", ASK, options_from=lambda p: (
        "Business Administration", "Pre-" + _major(p), "Not listed")),
    Case("h-opt-2", "near-miss option", "Degree level", "", options_from=lambda p: (
        "Associate's", "Bachelor's", "Master's", "PhD"), truth_from=lambda p: f"{_level(p)}'s"),
    Case("h-opt-3", "near-miss option", "Can you work in person at our Tulsa plant?", ASK,
         ("Yes, and I do not need housing support", "No, not in person")),
    Case("h-skill-1", "résumé skill", "Do you have experience with Terraform?", "No", YN),
    Case("h-skill-2", "résumé skill", "Do you have experience with PyTorch?", "Yes", YN),      # not on the résumé
]


def resolve(case: Case, profile: dict) -> tuple[tuple[str, ...], str]:
    """(options, truth) for one candidate."""
    return (case.options_from(profile) if case.options_from else case.options,
            case.truth_from(profile) if case.truth_from else case.truth)
