"""Standing answers: questions the person answers once for every employer (decision 080).

Measured 2026-12-20 on the beta account: 54% of 220 application attempts stopped on questions the agent would not
answer, and a large share were the same few questions at every employer: "Are you employed by a client, partner or
competitor?", "Do you have relatives here?", "Conflict of interest", privacy and GDPR notices, "I certify this
application is accurate", "How did you hear about us?", offer deadlines and background checks. These are answered
per employer on purpose (a "No" about one company says nothing about another), so the person was asked again for
each one.

Here the person states each answer once, as a rule, in Settings > Applications > Answers for every employer. Every
rule is off until the person turns it on, and each says exactly what it will answer:

* no_ties        "No" to employment, conflict-of-interest, prior-history and relatives questions, except at the
                 employers the person lists (those still come to them).
* privacy_ack    acknowledge applicant privacy and data-processing notices.
* certify        "I certify the information I gave is accurate and complete".
* heard_about    the person's own words for "How did you hear about us?".
* offers         "No" to offer deadlines; lapses 30 days after it was set (re-confirm).
* summer_onsite  "Yes" to working on-site at a U.S. office for the full summer, arranging their own move.
* locations      their places in order of preference, for "Which office would you prefer?".
* background     their answer to "willing to undergo a background check / drug screen?".

Never covered, whatever the rules say: arbitration, non-compete or non-solicit agreements, waivers, signatures,
criminal history, and any wording with a negation that would flip the meaning of "No" (those stay with the person).
A rule answers only when the form's own options express it; otherwise the question goes to the person as before.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from ..models import norm_company
from ..schema import jobs as J
from ..schema import pending_questions as P
from .profile import NO, YES, Answer, choose_option

KEY = "standing_answers"
OFFERS_DAYS = 30
RULES = ("no_ties", "privacy_ack", "certify", "heard_about", "offers", "background", "summer_onsite", "locations")

NEVER = re.compile(r"arbitrat|non-?compete|non-?solicit|waive|waiver|signature|sign(ed)? (here|below)|criminal|"
                   r"convict|felony|misdemeanor|class action", re.I)
# "I confirm I do NOT have relatives here" or "I have never worked here" flip what a "No" means.
NEGATED = re.compile(r"\b(not|never|no longer|don'?t|doesn'?t|haven'?t|hasn'?t|isn'?t|aren'?t|none of)\b", re.I)
# Only "what I entered is accurate". A certification that carries a fact ("I certify I am a U.S. citizen") is not.
ACCURACY = re.compile(r"\baccurate|\btruthful|\btrue\b.{0,20}\b(complete|correct)", re.I)
CARRIES_FACT = re.compile(r"citizen|authori[sz]ed to work|sponsor|visa|export|clearance|\bgpa\b|years (old|of age)|enrolled|"
                          r"degree|debar|licen[cs]e|related to|relative|conflict|employed|disabilit|veteran", re.I)
# A notice bundled with something else to agree to, or a box that refuses.
EXTRA_CONSENT = re.compile(r"marketing|newsletter|\bsms\b|text message|job alerts|future (roles|openings|opportunit)|"
                           r"talent (community|pool|network)|opt[- ]?out|do not (consent|agree)|don'?t (consent|agree)|"
                           r"third[- ]part(y|ies).{0,30}(sell|market)|automated decision|record(ed|ing)|transcri|"
                           r"note-?taker|\bai\b|biometric|facial|background check", re.I)
ELSEWHERE = re.compile(r"government|official|politic|federal|military|regulator|vendor|supplier|auditor", re.I)
WILLING = re.compile(r"willing|consent|agree|undergo|submit to|able to (complete|pass)", re.I)
HISTORY = re.compile(r"fail|refus|positive|ever (been|had|taken)|previous", re.I)
EMPLOYER_REF = re.compile(r"employ|work(s|ing)? (at|for|here)|this (company|organization|firm)|our (company|team|"
                          r"organization)|\bat [A-Z]", re.I)
ACK_OPTION = re.compile(r"\b(acknowledge|agree|accept|consent|understand|confirm|i have read|yes)\b", re.I)
REFUSE_OPTION = re.compile(r"\b(not|don'?t|do not|decline|disagree|refuse|no)\b", re.I)
# summer_onsite is a statement about one U.S. summer: other terms, longer stays and other countries are not covered.
ONSITE = re.compile(r"on-?\s?site|in[- ]person|in (the|our) office|work (out of|from|in|at) |relocat|"
                    r"(entire|full|whole) (duration|length|summer|internship)|duration of the internship|days (a|per) week", re.I)
OTHER_TERM = re.compile(r"\b(fall|autumn|winter|spring|co-?op|part[- ]time|semester|school year|academic year|"
                        r"immediately|graduat\w*|september|october|november|december|january|february|march|april)\b|"
                        r"\b([5-9]|1[0-2]|five|six|seven|eight|nine|ten|twelve)(\s*(-|–|to)\s*\d+)?[- ]months?\b|"
                        r"after (your|the|this) internship|permanent|full[- ]time (role|position|employ|offer)", re.I)
ABROAD = re.compile(r"canada|toronto|vancouver|montreal|london|\buk\b|united kingdom|ireland|dublin|europe|germany|berlin|"
                    r"munich|france|paris|spain|netherlands|amsterdam|switzerland|zurich|israel|tel aviv|india|bangalore|"
                    r"bengaluru|china|shanghai|beijing|hong kong|taiwan|japan|tokyo|korea|seoul|singapore|australia|"
                    r"sydney|mexico|brazil|poland|warsaw|international|overseas|abroad", re.I)
OTHER_ASK = re.compile(r"interview|assistance|reimburse|stipend|housing|accommodat|\bvisa\b|sponsor|export|clearance|"
                       r"18 years|excite|why ", re.I)
PREFERS = re.compile(r"prefer|which (location|office|site|city)|location.{0,20}applying|best (office |location )*option|"
                     r"top location", re.I)
CITY_ALIASES = {"new york": ["nyc", "new york city", "manhattan"], "san francisco": ["sf", "bay area"],
                "washington": ["washington dc", "dc", "d c"], "los angeles": ["la"]}
HEARD_ALIASES = {
    "company website": ["Company website", "Company Website", "Company careers page", "Careers page", "Career site",
                        "Careers site", "Company site", "Website"],
    "job board": ["Job board", "Online job board", "Job posting", "Online job posting", "Internet", "Online"],
    "university": ["University", "University career center", "Career center", "School", "Handshake", "Campus"],
    "career fair": ["Career fair", "Job fair", "Campus event", "Event"],
}


def load(db: Any) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(db.get_state(KEY) or "{}")
    except ValueError:
        raw = {}
    out: dict[str, dict[str, Any]] = {}
    for k in RULES:
        v = raw.get(k) if isinstance(raw, dict) else None
        out[k] = v if isinstance(v, dict) else {"on": False}
    return out


def save(db: Any, rules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Merge the person's edits (unknown keys and malformed values dropped); stamp when each was set."""
    cur = load(db)
    now = datetime.now(timezone.utc).isoformat()
    for k, v in (rules or {}).items():
        if k not in RULES or not isinstance(v, dict):
            continue
        r: dict[str, Any] = {"on": bool(v.get("on")), "at": now}
        if k == "no_ties":
            r["except"] = [" ".join(str(c).split())[:120] for c in (v.get("except") or []) if str(c).strip()][:100]
        if k == "heard_about":
            r["text"] = " ".join(str(v.get("text") or "").split())[:80]
            r["on"] = r["on"] and bool(r["text"])
        if k == "locations":
            r["list"] = [" ".join(str(x).split())[:60] for x in (v.get("list") or []) if str(x).strip()][:20]
            r["on"] = r["on"] and bool(r["list"])
        if k == "background":
            r["value"] = "No" if str(v.get("value", "Yes")).lower().startswith("n") else "Yes"
        cur[k] = r
    db.set_state(KEY, json.dumps(cur))
    return cur


def _ack(q: Any) -> Answer | None:
    """The form's acknowledging choice: a checkbox ticks; a list must have exactly one acknowledging option."""
    if q.kind == "checkbox":
        return Answer("true", "kb")
    opts = [o for o in q.options if o and o.strip()]
    if not opts:
        return None
    hits = [o for o in opts if ACK_OPTION.search(o) and not REFUSE_OPTION.search(o)]
    return Answer(hits[0], "kb") if len(hits) == 1 else None


def _no(q: Any) -> Answer | None:
    if q.kind in {"checkbox", "date", "number", "tel", "email", "url"}:
        return None          # a lone box ("I confirm I have no conflicts") is an attestation: the person's
    if q.options:
        pick = choose_option(q.options, Answer("No", "kb", NO + ["None", "Not applicable", "N/A"]))
        return Answer(pick, "kb") if pick else None
    return Answer("No" if q.asks_yes_no() else "None", "kb")


def _final_question(text: str) -> str:
    """The sentence that asks ("relocation assistance will not be offered. Are you able to ...?" asks the second)."""
    asks = re.findall(r"[^?.!]*\?", text)
    return asks[-1].strip() if asks else text


def _onsite_yes(q: Any, text: str) -> Answer | None:
    ask = _final_question(text)
    if (not q.asks_yes_no() or not ONSITE.search(ask) or OTHER_TERM.search(text) or ABROAD.search(text)
            or NEGATED.search(ask) or OTHER_ASK.search(ask)):
        return None
    if not q.options:
        return Answer("Yes", "kb", YES)
    yes = [o for o in q.options if re.match(r"\W*yes\b", o, re.I)]
    if len(yes) > 1:   # "Yes, I already live here" / "Yes, I will arrange my own relocation": only the move was stated
        yes = [o for o in yes if re.search(r"relocat|arrange|move|willing", o, re.I)
               and not re.search(r"already|currently|assistance|help|stipend", o, re.I)]
    return Answer(yes[0], "kb") if len(yes) == 1 else None


def _place(q: Any, places: list[str]) -> Answer | None:
    def norm(t: str) -> str:
        return " " + " ".join(re.sub(r"[^a-z0-9 ]", " ", t.lower()).split()) + " "

    if not q.options:
        return Answer(places[0], "kb") if places[0] != "*" else None
    for pl in places:
        if pl == "*":
            return Answer(q.options[0], "kb")
        city = norm(pl.split(",")[0]).strip()
        names = [city, *CITY_ALIASES.get(city, [])]
        hits = [o for o in q.options if any(f" {n} " in norm(o) for n in names)]
        if len(hits) == 1:
            return Answer(hits[0], "kb")
    return None


def answer(db: Any, q: Any, company: str, worked_at: Iterable[str] = (),
           rules: dict[str, dict[str, Any]] | None = None) -> tuple[Answer, str] | None:
    """The person's standing answer to `q` at `company`, with the rule that gave it; None when no rule applies.
    `worked_at`: employers on the profile. "No history" is never claimed at one of them."""
    text = q.clean
    if not text or NEVER.search(text) or NEVER.search(" ".join(q.options)):
        return None
    rules = rules or load(db)
    cat = q.category

    if cat in {"employer_disclosure", "relatives"} and rules["no_ties"].get("on"):
        nc = norm_company(company)
        if nc and any(norm_company(c) == nc for c in [*rules["no_ties"].get("except", []), *worked_at]):
            return None
        if NEGATED.search(text):
            return None
        # Relatives questions about this employer only ("a relative in government" is a different fact).
        if cat == "relatives" and (ELSEWHERE.search(text) or not (
                EMPLOYER_REF.search(text) or (nc and nc in norm_company(text)))):
            return None
        a = _no(q)
        return (a, "no_ties") if a else None

    if cat == "privacy_ack" and rules["privacy_ack"].get("on") and not EXTRA_CONSENT.search(text):
        a = _ack(q)
        return (a, "privacy_ack") if a else None

    if cat == "legal_attestation" and rules["certify"].get("on") and (
            ACCURACY.search(text) and not CARRIES_FACT.search(text) and not EXTRA_CONSENT.search(text)):
        a = _ack(q)
        return (a, "certify") if a else None

    if cat == "heard_about" and rules["heard_about"].get("on"):
        said = rules["heard_about"].get("text", "")
        if q.kind == "checkbox" or not said:
            return None
        if not q.options:
            return Answer(said, "kb"), "heard_about"
        alts = HEARD_ALIASES.get(said.lower(), [])
        pick = choose_option(q.options, Answer(said, "kb", alts))
        return (Answer(pick, "kb"), "heard_about") if pick else None

    if cat == "offers" and rules["offers"].get("on"):
        try:
            fresh = datetime.fromisoformat(rules["offers"].get("at", "")) > datetime.now(timezone.utc) - timedelta(
                days=OFFERS_DAYS)
        except ValueError:
            fresh = False
        if fresh and not NEGATED.search(text):
            a = _no(q)
            return (a, "offers") if a else None

    if rules["locations"].get("on") and rules["locations"].get("list") and cat in {"location", "availability"} and (
            PREFERS.search(text) and q.kind in {"select", "radio", "buttons", "combobox", "text"}
            and not re.search(r"remote|hybrid|work (style|arrangement|model)|excite|why ", text, re.I)
            and not any(re.match(r"\W*(yes|no)\b", o, re.I) for o in q.options)):
        a = _place(q, rules["locations"]["list"])
        return (a, "locations") if a else None

    if (cat in {"location", "availability"} and rules["summer_onsite"].get("on")
            and q.kind in {"select", "radio", "buttons", "combobox", "text"}):
        a = _onsite_yes(q, text)
        return (a, "summer_onsite") if a else None

    if (cat == "background" and rules["background"].get("on") and q.kind != "checkbox"
            and WILLING.search(text) and not HISTORY.search(text) and not NEGATED.search(text)):
        v = rules["background"].get("value", "Yes")
        if q.options:
            pick = choose_option(q.options, Answer(v, "kb", YES if v == "Yes" else NO))
            return (Answer(pick, "kb"), "background") if pick else None
        if q.asks_yes_no():
            return Answer(v, "kb"), "background"
    return None


def _asked(db: Any, only_open: bool) -> list[dict[str, Any]]:
    stmt = select(P.c.id, P.c.job_id, P.c.question, P.c.field_type, P.c.options, J.c.company).select_from(
        P.join(J, J.c.id == P.c.job_id)).where(P.c.reason != "check")   # the person confirms those (decision 082)
    if only_open:
        stmt = stmt.where(P.c.status == "open")
    out = []
    for r in db._all(stmt):
        try:
            opts = json.loads(r["options"] or "[]")
        except (TypeError, ValueError):
            opts = []
        out.append({**dict(r), "options": opts if isinstance(opts, list) else []})
    return out


def answer_waiting(db: Any, worked_at: Iterable[str] = ()) -> int:
    """Close open questions the rules now answer. The form filler answers them again on the real form; a job whose
    questions are all closed goes back in the queue, exactly as when the person answers each one."""
    from .resolver import Question

    n, worked = 0, list(worked_at)
    for r in _asked(db, only_open=True):
        got = answer(db, Question(r["question"], r["field_type"] or "text", r["options"], True), r["company"] or "", worked)
        if got:
            v = got[0].value
            db.answer_questions([r["id"]], "Yes" if v == "true" else str(v))
            n += 1
    return n


def impact(db: Any, worked_at: Iterable[str] = ()) -> dict[str, int]:
    """How many questions put to the person so far each rule would have answered (shown beside its switch)."""
    from .resolver import Question

    counts, worked = dict.fromkeys(RULES, 0), list(worked_at)
    now = datetime.now(timezone.utc).isoformat()
    every = {k: {"on": True, "at": now, "text": "Company website"} for k in RULES}
    every["locations"]["list"] = load(db)["locations"].get("list") or ["*"]
    every["no_ties"]["except"] = load(db)["no_ties"].get("except", [])
    for r in _asked(db, only_open=False):
        got = answer(db, Question(r["question"], r["field_type"] or "text", r["options"], True), r["company"] or "",
                     worked, every)
        if got:
            counts[got[1]] += 1
    return counts
