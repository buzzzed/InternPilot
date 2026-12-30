"""Step 9 of the writing pipeline: every substantive claim checked against the evidence it cites.

The model writes free prose but must cite, per sentence, the evidence ids it relies on (E# accomplishments, P#
profile facts). This module then checks each sentence deterministically:

* numbers: every number must be in the cited evidence, or an exact derivation of it (candidate.metrics_of);
  numbers in sentences about the employer must come from the posting or the question;
* claims about the candidate's past work ("I built...", "my project cut...") must cite evidence and share its
  content; a technical term, tool or proper noun must appear in the cited evidence, the profile facts, or (when the
  sentence is about the employer) the employer's own text;
* a sentence that only says what the applicant wants to learn next ("From Acme's program, I want to learn...") may
  name the program, and the posting's tools as the plain thing to learn, but never refer back to experience;
* ownership: "led", "owned", "founded", "managed", "mentored" need a cited fact that says so; contributions stay
  contributions;
* working alone ("on my own", "independently") needs a cited fact that says so;
* no unsupported superlatives ("first", "only", "best", "award-winning") and no feelings attributed to past events;
* employer phrases must be the employer's own words (EmployerBrief.claimable).

It does not judge style; style.py and quality.py do. A failed check returns reasons the repair prompt can use.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ...knowledge import kb
from ..accomplishments import terms
from .candidate import Accomplishment
from .company import EmployerBrief

_WORDNUM = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "hundred": 100, "thousand": 1000,
            "dozen": 12, "dozens": 12, "hundreds": 100, "thousands": 1000, "millions": 1e6, "million": 1e6}
_NUM = re.compile(r"(?<![\w.])[$€£]?(\d[\d,]*(?:\.\d+)?)\s*(%|x\b|×|k\b|m\b|million|billion|thousand)?", re.I)
_CLAIM = re.compile(r"\b(I|I've|I'd|we|we've|my|our)\b[^.]{0,40}\b(built|build|designed|developed|created|wrote|"
                    r"implemented|led|lead|owned|managed|founded|mentored|reduced|cut|improved|increased|optimized|"
                    r"automated|integrated|deployed|shipped|trained|tested|validated|debugged|measured|ran|used|"
                    r"worked|switched|added|replaced|made|achieved|delivered|wired|programmed|analyzed|"
                    r"modeled|fabricated|launched|earned|won|published|have|has|had|was|were|am|know|learned|"
                    r"gained|spent|handled|solved|fixed|found|traced|rewrote|kept|saw)\b", re.I)
_LEAD_WORDS = re.compile(r"\b(led|lead|leading|owned|own the|managed|manage|founded|co-founded|mentored|"
                         r"supervised|directed|headed|spearheaded|ran the|in charge)\b", re.I)
# Evidence of leading, not of building: "built" never becomes "led".
_LEAD_EVIDENCE = re.compile(r"\b(led|lead|owned|managed|founded|co-founded|founder|mentored|supervised|directed|"
                            r"president|captain|chaired|chair of|(?-i:[A-Z]\w+ Chair)|head of|organized|coordinated)\b|\bran (a|an|the|our) "
                            r"(team|club|chapter|program|group|crew)\b", re.I)
_SUPERLATIVE = re.compile(r"\b(first|only|best|award[- ]winning|world[- ]class|record[- ]breaking|unprecedented|"
                          r"top \d+|#1|number one|industry[- ]leading|state[- ]of[- ]the[- ]art|never before|"
                          r"single[- ]handedly|alone|entirely (by myself|on my own))\b", re.I)
# Having done it alone is a fact about who did the work; the posting's "work independently" never proves it.
_ALONE = re.compile(r"\b(on my own|by myself|independently|solo|sole(?:ly)?|single[- ]handedly|without (?:any )?help)\b", re.I)
_FEELING = re.compile(r"\b(I|we) (loved|enjoyed|was proud|felt|was thrilled|was excited|was fascinated|"
                      r"fell in love|was inspired)\b", re.I)
# "I want to learn ...", optionally opened by a place ("From AcmeU, "). Any word that refers back to the applicant's
# own experience makes it an ordinary sentence with the full check.
_GOAL = re.compile(r"^(?P<place>(?:From|At|Through|During) [^,]{1,60}, )?(?:I(?: also| really)?(?: want| hope)|"
                   r"I(?:'d|’d| would)(?: also| really)? like) to (?:also )?"
                   r"(?P<verb>learn|understand|see how|find out|get better at)\b(?P<rest>.*)$", re.S)
_LOOKS_BACK = re.compile(r"\b(I|I've|I'd|me|my|mine|myself|we|our|already|again|keep|continu\w*|deepen\w*|"
                         r"expand\w*|existing|previous\w*|since|after|beyond|having|years?|experience|background|"
                         r"expertise|knowledge|because|building (?:up)?on)\b|[,;:(–—]\s*(?:\w+ly )?\w+(?:ing|ed)\b", re.I)
# The employer's tools may be named only as the plain thing to learn. A sentence with room for a second statement
# ("... with a strong Rust foundation", "... as a SQL expert", "... better") may not name them at all.
_SECOND_STATEMENT = re.compile(r"[,;:()–—]|[.!?]\s|\b(with|as|while|like|than|way|or|but|using|where|which|whose|to|"
                               r"under|alongside|besides|complement\w*|better|deeper|deeply|more|advanced|further|"
                               r"skills?|experts?|strong|fluent|daily|last|past|former|earlier|used|run|taught|learned|"
                               r"am|have|has|had|was|were|shipped|built|led)\b", re.I)
_TEAM_VERB = r"(?:uses?|builds?|writes?|runs|ships?|designs?|tests?)"
_WORK_NOUN = r"(?:design|development|programming|engineering|code|systems?|services?|software|tools?|testing)"
_TECHNICAL = re.compile(r"\b(?:[A-Z]{2,}[0-9]*s?|[A-Z][a-z]+[A-Z]\w*|\w+\+\+|\w+#|[A-Z]\w*\d\w*|\d+-bit)\b")
_GENERIC_CAPS = {"I", "I'm", "I've", "I'd", "My", "The", "This", "That", "These", "It", "In", "On", "At", "For",
                 "With", "When", "While", "After", "Before", "Because", "As", "And", "But", "Then", "Now", "Each",
                 "Both", "Most", "One", "Two", "Three", "We", "Our", "Your", "You", "A", "An", "If", "To", "By"}


@dataclass
class Claim:
    text: str
    evidence: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    ok: bool
    problems: list[str] = field(default_factory=list)
    claims: int = 0          # sentences that state something about the candidate
    supported: int = 0       # of those, with checked evidence


def _values(text: str) -> set[float]:
    out: set[float] = set()
    for m in _NUM.finditer(text or ""):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = (m.group(2) or "").lower()
        v *= {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "billion": 1e9}.get(unit, 1)
        out.add(round(v, 6))
    for w, v in _WORDNUM.items():
        if re.search(rf"\b{w}\b", text or "", re.I):
            out.add(float(v))
    return out


def _tech_tokens(text: str) -> set[str]:
    toks = {t for t in _TECHNICAL.findall(text)}
    toks |= kb().skills_in(text)
    # Capitalized words that are not sentence-initial: tools, products, places, employers.
    words = text.split()
    for i, w in enumerate(words):
        clean = w.strip(".,;:()\"'’!?")
        if i and clean[:1].isupper() and clean not in _GENERIC_CAPS and not words[i - 1].endswith((".", ":")):
            toks.add(clean)
    return {t for t in toks if t and t not in _GENERIC_CAPS}


def _employer_clause(s: str, company: str) -> int:
    """Where the sentence starts talking about the employer's own work ("Acme's work on ROS", "your platform"), or
    -1. The posting's tools and numbers may be named only from there on, never as the candidate's experience."""
    owner = re.escape(company.strip()) + r"(?:’s|'s|’|')" if company.strip() else r"(?!x)x"
    m = re.search(rf"(?:{owner}|\byour|\bthe team's|\bthis role's|\bthe role's)\s+(?:[\w+#/.-]+\s+){{0,6}}?"
                  r"(?:work|focus|products?|platforms?|stack|systems?|projects?|mission|use|tools?|teams?|roadmap|"
                  r"research|fleet|customers|engineering|infrastructure)\b", s, re.I)
    return m.start() if m else -1


def _goal(s: str) -> re.Match[str] | None:
    """The parts of a sentence that is only about what the applicant wants to learn next, or None."""
    m = _GOAL.match(s)
    if not m or _LOOKS_BACK.search(m["rest"].replace("’", "'")):
        return None
    if re.search(r"\b[a-z]+ing\b", m["place"] or "") or _LOOKS_BACK.search(m["place"] or ""):
        return None                                 # "From building services, I want to learn ..." is about the past
    return m


def _nameable_goal(token: str, s: str, goal: re.Match[str], employer: str, question: str, company: str) -> bool:
    """May this goal sentence name `token`, which no fact of the applicant's supports?"""
    if goal["place"] and _present(token, goal["place"], set()):
        # Only the employer, or a name (never a skill) the question itself uses: "From AcmeU, ".
        return not kb().skills_in(token) and _present(token, question + "\n" + company, set())
    rest = goal["rest"].rstrip(" .!")
    if _SECOND_STATEMENT.search(rest):
        return False
    if _present(token, company, set()):
        return True
    if goal["verb"] == "get better at":
        return False                                # "get better at Rust" says the applicant already writes Rust
    # An allowlist, not a list of bad phrases: "[how the team uses] X [and Y] [design] [at/from ...]", with the tool
    # as the direct object. Anywhere else ("from an X perspective", "on top of X") it could describe the applicant.
    words = {w for t in _tech_tokens(s) for w in t.lower().split()}
    alt = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    m = re.match(rf"\s+(?:how [\w'’ -]{{1,40}}? {_TEAM_VERB} )?(?P<what>(?:{alt})(?: (?:and )?(?:{alt}))*)"
                 rf"(?: {_WORK_NOUN}){{0,2}}(?: (?:at|from|in|on|for) .+)?$", rest, re.I)
    if not m:
        return False
    first, last = m.span("what")
    outside = rest[:first] + " | " + rest[last:]
    return not _present(token, outside, kb().skills_in(outside)) and \
        _present(token, employer, kb().skills_in(employer))


def _position(token: str, s: str) -> int:
    m = re.search(r"(?<![a-z0-9])" + re.escape(token.lower()) + r"(?![a-z0-9])", s.lower())
    if m:
        return m.start()
    for name, rx, _amb in kb()._phrases:          # a canonical skill named by an alias ("CFD")
        if name == token.lower() and (m := rx.search(s)):
            return m.start()
    return -1


def _values_at(text: str) -> list[tuple[float, int]]:
    out: list[tuple[float, int]] = []
    for m in _NUM.finditer(text or ""):
        out += [(v, m.start()) for v in _values(m.group(0))]
    for w, v in _WORDNUM.items():
        for m in re.finditer(rf"\b{w}\b", text or "", re.I):
            out.append((float(v), m.start()))
    return out


def _present(token: str, haystack: str, skills: set[str]) -> bool:
    t = token.lower()
    if t in skills:
        return True
    h = haystack.lower()
    if re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", h):
        return True
    # Plural / possessive forms of something present ("LLMs" for "LLM", "Acme's").
    base = re.sub(r"(’s|'s|s)$", "", t)
    return bool(base) and base != t and bool(re.search(r"(?<![a-z0-9])" + re.escape(base) + r"(?![a-z0-9])", h))


def _candidate_text(items: dict[str, Accomplishment], profile_facts: dict[str, str]) -> str:
    return " ".join(a.fact + " " + a.evidence.tech + " " + a.title for a in items.values()) + " " + \
        " ".join(profile_facts.values())


def unshown_skills(items: dict[str, Accomplishment], profile_facts: dict[str, str], employer: EmployerBrief,
                   question: str) -> list[str]:
    """Skills the posting or question names that no fact of the applicant's shows. check() refuses them outside a
    plain wish to learn them, so the prompt lists them up front. Names come from the knowledge base, not the posting."""
    shown = kb().skills_in(_candidate_text(items, profile_facts))
    return sorted(kb().skills_in(employer.source_text + "\n" + question) - shown)


def check(claims: list[Claim], items: dict[str, Accomplishment], profile_facts: dict[str, str],
          employer: EmployerBrief, question: str, company: str) -> Verdict:
    problems: list[str] = []
    n_claims = supported = 0
    all_profile = " ".join(profile_facts.values())
    profile_skills = kb().skills_in(all_profile)
    employer_text = employer.source_text + "\n" + question + "\n" + company
    candidate_text = _candidate_text(items, profile_facts)
    candidate_skills = profile_skills | kb().skills_in(candidate_text)
    for c in claims:
        s = " ".join(c.text.split()).lstrip("-•* ").strip()
        if not s:
            continue
        clause = _employer_clause(s, company)

        def employer_side(pos: int, clause: int = clause) -> bool:
            return clause >= 0 and pos >= clause
        cited = [i.strip().strip("[]").upper() for i in c.evidence]
        unknown = [i for i in cited if i not in items and i not in profile_facts]
        if unknown:
            problems.append(f"'{s[:60]}…' cites unknown evidence {', '.join(unknown)}")
            continue
        basis = " ".join([items[i].fact + " " + items[i].evidence.tech + " " + items[i].title for i in cited
                          if i in items] + [profile_facts[i] for i in cited if i in profile_facts])
        derived = " ".join(m.text for i in cited if i in items for m in items[i].metrics)
        goal = _goal(s)
        is_claim = goal is None and bool(_CLAIM.search(s)) and not re.match(r"^(I('d| would) like|I want|I hope|I'm (interested|"
                                                           r"looking)|I am (interested|looking)|I'd (welcome|enjoy))",
                                                           s, re.I)
        if is_claim:
            n_claims += 1
        # Numbers.
        found = _values_at(s)
        if found:
            # The candidate's numbers come from cited evidence; the posting's only inside the employer clause.
            allowed = _values(question + " " + employer.title) | (_values(basis + " " + derived) if cited else set())
            posting = _values(employer.source_text)
            bad = sorted({n for n, pos in found if n not in allowed and not (n in posting and employer_side(pos))})
            if bad:
                problems.append(f"'{s[:60]}…' has numbers not in its evidence: {', '.join(f'{b:g}' for b in bad[:3])}")
                continue
        if is_claim and not cited:
            problems.append(f"'{s[:60]}…' states your experience without citing evidence")
            continue
        # Technical terms, tools and names must come from somewhere real.
        # Skill names are compared as the knowledge base reads them ("CFD" and "computational fluid dynamics").
        # The candidate's own tools may appear anywhere; the employer's only in the employer clause.
        own_text = basis + " " + candidate_text
        employer_skills = kb().skills_in(employer_text)
        missing = [t for t in _tech_tokens(s) if not _present(t, own_text, candidate_skills) and
                   not (_present(t, employer_text, employer_skills) and employer_side(_position(t, s)))]
        if goal is not None:
            missing = [t for t in missing if not _nameable_goal(t, s, goal, employer_text, question, company)]
        if missing:
            problems.append(f"'{s[:60]}…' names something no fact supports: {', '.join(sorted(missing)[:3])}")
            continue
        if is_claim:
            # Claimed skills must be the candidate's (evidence or profile), not only the employer's.
            claimed_skills = kb().skills_in(s) - kb().skills_in(basis + " " + all_profile)
            employer_only = {k for k in claimed_skills if not employer_side(_position(k, s))}
            if employer_only:
                problems.append(f"'{s[:60]}…' claims experience with {', '.join(sorted(employer_only)[:3])}, "
                                "which no fact shows")
                continue
            if cited and not (terms(s) & terms(basis)):
                problems.append(f"'{s[:60]}…' does not match the evidence it cites")
                continue
            if _LEAD_WORDS.search(s) and not _LEAD_EVIDENCE.search(basis):
                problems.append(f"'{s[:60]}…' claims leadership or ownership the evidence does not show")
                continue
            alone = _ALONE.search(s)
            if alone and not _ALONE.search(basis):
                problems.append(f"'{s[:60]}…' says the work was done alone ('{alone.group(0)}'), which no fact shows")
                continue
            if re.search(r"\b(helped|assisted|contributed|supported|participated)\b", basis, re.I) and \
                    re.search(r"\b(I (built|designed|led|owned|created|architected))\b", s) and \
                    not re.search(r"\b(built|designed|led|owned|created|architected)\b", basis, re.I):
                problems.append(f"'{s[:60]}…' upgrades a contribution to sole ownership")
                continue
            supported += 1
        sup = _SUPERLATIVE.search(s)
        if sup and not re.search(re.escape(sup.group(0)), basis + " " + employer_text, re.I):
            problems.append(f"'{s[:60]}…' uses an unsupported superlative ('{sup.group(0)}')")
            continue
        feel = _FEELING.search(s)
        if feel and not re.search(re.escape(feel.group(0).split(" ", 1)[1]), basis, re.I):
            problems.append(f"'{s[:60]}…' attributes a feeling the facts do not state")
    return Verdict(not problems, problems, n_claims, supported)
