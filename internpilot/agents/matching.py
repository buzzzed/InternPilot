"""Matching Agent: scores every posting 0-100 against one candidate (discovery stage 3, per account).

The score measures fit, not the chance of an interview. It is built from separate, explained parts:

  eligibility  mandatory requirements only (degree level, graduation window, GPA floor, clearance, citizenship,
               sponsorship, university restrictions, not an internship). A clear failure rejects; anything the
               profile doesn't establish is "uncertain", never assumed either way.
  fit          skills 30 | experience & projects 25 | education 20 | interests 15 | location & availability 10
  preferences  conflicts with what the person asked for (term, country, excluded employer, a field they didn't
               pick): not rejected, kept searchable, held below the review line.
  confidence   how much the posting and profile let us judge (thin postings, uncertain eligibility, unfamiliar
               vocabulary lower it).
  freshness    shown and sortable separately; it is not part of fit.

Field knowledge (skills, aliases, related skills, disciplines, degree names) is data in knowledge/engineering.yaml:
nothing here assumes the candidate's field. A mechanical engineering student is scored for mechanical design the
same way a computer engineering student is scored for firmware. Related skills earn partial credit and are labelled
"related", never added to the candidate's skills.

Deterministic scoring runs first. A local embedding model refines experience fit for every posting that isn't
clearly ineligible; an optional AI review (bounded, ±max_llm_adjust) runs only for a few borderline postings.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import numpy as np
from pydantic import BaseModel, Field

from ..config import Settings
from ..db import Database
from ..embeddings import SemanticEmbedder, get_embedder, similarity
from ..knowledge import ENGINEERING_DISCIPLINES, STEM_DISCIPLINES, kb
from ..llm import CURRENT_JOB, LLMUnavailable
from ..models import Job, JobStatus, norm_company, norm_title
from ..rag.compress import requirements_excerpt
from ..security import wrap_untrusted
from .profile import ProfileAgent

# Bump when the rubric changes: postings scored by an older version are re-scored once (their application state is
# kept, and nothing is queued for applying by a re-score).
MATCH_VERSION = "2026-12-11.2"
WEIGHTS = {"skills": 30, "experience": 25, "education": 20, "interests": 15, "location": 10}
LISTED_KINDS = ("internship", "uncertain")


def _skills_in(text: str, extra: frozenset[str] | set[str] = frozenset()) -> set[str]:
    """Canonical skills a text names (knowledge base vocabulary + `extra` phrases)."""
    return kb().skills_in(text, extra)


class _SkillPatterns(dict):
    """skill -> regex over its name and aliases (used to check a candidate's evidence text)."""

    def __missing__(self, key: str) -> re.Pattern:
        k = kb()
        s = k.skills.get(key)
        names = [key] + (s.aliases if s else [])
        rx = re.compile("|".join(r"(?<![a-z0-9+#])" + re.escape(n) + r"(?![a-z0-9+#])" for n in names), re.I)
        self[key] = rx
        return rx

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in kb().skills


_SKILL_RX = _SkillPatterns()

# Business-side titles, unless they also say engineer/developer ("Data Analyst" vs "Data Engineer").
BUSINESS_TITLE = re.compile(r"\b(analyst|strategist|associate|coordinator|specialist|consultant|operations?)\b", re.I)
NON_ENGINEERING = re.compile(
    r"\b(marketing|gtm|go-to-market|sales|account (manager|executive)|recruit(ing|er)|human resources|\bhr\b|"
    r"finance(?! ai)|accounting|legal|paralegal|communications|social media|content (writer|creator)|"
    r"graphic design|ux design(er)?|product design(er)?|business development|operations analyst|"
    r"competitive intelligence|customer success|support specialist|strategy|strategic|people|growth|"
    r"product manag\w*|program manag\w*|talent|business analyst|community)\b", re.I)
# A technical role in any field (a field's own role words are checked separately, from the knowledge base).
ENGINEERING_TITLE = re.compile(r"engineer|developer|scientist|programmer|technolog|technical|technician|research|"
                               r"\br&d\b|laborator|\blab\b|architect|designer|modeling|simulation|analytics", re.I)
# Headers that open a posting's preferred / required qualification sections.
PREFERRED_HDR = re.compile(r"^\W*(preferred|desired|desirable|bonus|nice[- ]to[- ]have|pluses|a plus|extra credit|"
                           r"what would make you stand out|ideal(ly)?|great to have)", re.I)
REQUIRED_HDR = re.compile(r"^\W*(minimum|basic|required|requirements|qualifications|what you('ll)? (need|bring)|"
                          r"you (have|should have|must have)|must[- ]haves?|who you are)", re.I)
DUTIES_HDR = re.compile(r"^\W*(what you('ll| will) do|responsibilities|about (the|this) (role|team|job)|the role|"
                        r"benefits|compensation|about us|who we are|our team)", re.I)
PREFERRED_LINE = re.compile(r"\b(preferred|a plus|nice to have|bonus|is a plus|are a plus|ideally|desired|desirable)\b", re.I)


def split_requirements(text: str) -> tuple[str, str]:
    """(required text, preferred text). When the posting has qualification headers, only lines under a
    "Required / Minimum / Basic qualifications" header are required and lines under "Preferred / Nice to have"
    are preferred; the company intro and duties are neither. Without headers, everything except lines saying
    "preferred" / "a plus" counts as required. Preferred qualifications only ever add to a score."""
    lines = re.split(r"\n|(?<=[.;])\s+(?=[A-Z])|•", text or "")
    req: list[str] = []
    pref: list[str] = []
    other: list[str] = []
    mode = "other"
    headed = False
    for line in lines:
        head = line.strip()[:80]
        if PREFERRED_HDR.search(head) and len(head) < 80:
            mode, headed = "pref", True
        elif REQUIRED_HDR.search(head) and len(head) < 80:
            mode, headed = "req", True
        elif DUTIES_HDR.search(head) and len(head) < 80:
            mode = "other"
        if mode == "pref" or PREFERRED_LINE.search(line):
            pref.append(line)
        elif mode == "req":
            req.append(line)
        else:
            other.append(line)
    if not headed:
        req = other
    return "\n".join(req), "\n".join(pref)


NON_US = re.compile(
    r"\b(canada|ontario|quebec|british columbia|alberta|manitoba|nova scotia|toronto|vancouver, bc|montreal|"
    r"waterloo|calgary|ottawa|mississauga|united kingdom|\buk\b|london, england|germany|berlin|munich|france|paris|"
    r"india|bangalore|bengaluru|hyderabad|pune|china|beijing|shanghai|singapore|japan|tokyo|korea|seoul|"
    r"israel|tel aviv|ireland|dublin|netherlands|amsterdam|poland|warsaw|mexico|brazil|australia|sydney|"
    r"spain|madrid|switzerland|zurich|taiwan|taipei|vietnam|philippines|belgium|ghent|brussels|antwerp|"
    r"england|scotland|edinburgh|glasgow|wales|manchester, uk|london|cambridge, uk|oxford, uk|europe|emea|"
    r"sweden|stockholm|denmark|copenhagen|norway|oslo|finland|helsinki|austria|vienna|italy|milan|rome|portugal|"
    r"lisbon|czech|prague|romania|hungary|greece|turkey|istanbul|uae|dubai|south africa|new zealand|argentina|"
    r"chile|colombia|costa rica|indonesia|malaysia|thailand|hong kong)\b", re.I)
US_STATES = ("alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|"
             "illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|"
             "mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|"
             "north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
             "south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|"
             "district of columbia|united states|usa|u\\.s\\.")
US_CODES = ("AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|"
            "ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC")
# Only real state codes count: ", UK" or ", ON" must not pass as a US address.
US_RX = re.compile(rf"\b({US_STATES})\b|,\s*(?-i:{US_CODES})\b|\b(?-i:USA|US)\b", re.I)
COUNTRY_CODE_TAIL = re.compile(r",\s*([A-Z]{2,3})\s*$")


def foreign_country_code(loc: str) -> bool:
    """True when every listed place ends in a two-letter code that is neither US nor a US state."""
    parts = [p.strip() for p in re.split(r"[;|]", loc) if p.strip()]
    codes = [COUNTRY_CODE_TAIL.search(p) for p in parts]
    return bool(parts) and all(m and m.group(1) not in ("US", "USA") and m.group(1) not in US_CODES.split("|")
                               for m in codes)


TITLE_PLACE = re.compile(r"(?:\s[-–—|]\s*|\()\s*([^-–—|()]+?)\s*\)?\s*$")  # last " - X" or "(X)" of a title

TERM_RX = {
    "summer": re.compile(r"\bsummer\b", re.I),
    "fall": re.compile(r"\b(fall|autumn)\b", re.I),
    "spring": re.compile(r"\bspring\b", re.I),
    "winter": re.compile(r"\bwinter\b", re.I),
    "year_long": re.compile(r"\b(full[- ]year|year[- ]long|12[- ]month|6[- ]month co-?op|year at)\b", re.I),
    "jan_jun": re.compile(r"\b(jan(uary)?\s*[-–]\s*june?|january through june|january co-?op|jan(uary)? 20\d\d co-?op|"
                          r"co-?op\b.{0,25}\bjan(uary)?)\b", re.I),
}
# Experience the employer explicitly requires ("2+ years of professional experience required").
YEARS_REQUIRED = re.compile(r"\b([2-9])\+?\s*(?:or more\s+)?years?\s+of\s+(?:professional\s+|industry\s+|full[- ]time\s+|"
                            r"relevant\s+|work\s+)?experience\b", re.I)
RESTRICTED_SCHOOL = re.compile(r"(?:open only to|only open to|restricted to|must be (?:a )?(?:current )?(?:student|"
                               r"enrolled) at|exclusively for)\s+(?:current\s+)?(?:students\s+(?:at|of|from)\s+)?"
                               r"(?:the\s+)?([A-Z][A-Za-z&.' -]{3,60}?(?:University|Institute|College|Tech|School)"
                               r"(?: of [A-Z][A-Za-z.' -]{2,40})?)", re.I)


@dataclass
class ScoreResult:
    score: float
    breakdown: dict[str, float]
    reasons: list[str] = field(default_factory=list)
    rejections: list[str] = field(default_factory=list)        # mandatory eligibility failures
    llm_note: str = ""
    conflicts: list[str] = field(default_factory=list)         # conflicts with the person's own preferences
    uncertain: list[str] = field(default_factory=list)         # eligibility the profile doesn't establish
    matched: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)           # "verilog (via fpga)": transferable, not claimed
    missing: list[str] = field(default_factory=list)
    preferred_have: list[str] = field(default_factory=list)
    confidence: float = 1.0

    @property
    def rejected(self) -> bool:
        return bool(self.rejections)

    def match(self) -> dict:
        return {
            "version": MATCH_VERSION,
            "eligibility": {"status": "ineligible" if self.rejections else ("uncertain" if self.uncertain
                                                                              else "eligible"),
                            "issues": self.rejections, "uncertain": self.uncertain},
            "conflicts": self.conflicts,
            "components": {k: {"points": round(v, 1), "max": WEIGHTS.get(k, 0)} for k, v in self.breakdown.items()},
            "matched": self.matched, "related": self.related, "missing": self.missing,
            "preferred_have": self.preferred_have, "strengths": self.reasons[:8],
            "confidence": round(self.confidence, 2), "llm": self.llm_note or None,
        }


class LLMReview(BaseModel):
    eligible: bool = Field(description="False only if the candidate clearly fails a MANDATORY requirement")
    eligibility_issues: list[str] = Field(description="Mandatory requirements the candidate fails, if any")
    adjustment: int = Field(description="Score adjustment between -10 and 10")
    rationale: str = Field(description="One or two sentences explaining fit")


class MatchingAgent:
    def __init__(self, settings: Settings, db: Database, profile: ProfileAgent, llm=None):
        self.s = settings
        self.db = db
        self.pa = profile
        self.llm = llm
        self.stopping: Callable[[], bool] = lambda: False  # the supervisor's shutdown flag
        k = kb()
        raw = {x.lower().strip() for x in profile.skills_flat() if x and x.strip()}
        # Uncommon skills from the person's own profile are matched as written, even outside the vocabulary.
        self._extra = frozenset(x for x in raw if k.canonical(x) == x and x not in k.skills and len(x) >= 3)
        evidence = " ".join(sorted(raw)) + " " + " ".join(c.text for c in profile.chunks)
        have = {k.canonical(x) for x in raw} | k.skills_in(evidence, self._extra)
        for s in list(have):
            have |= k.implied(s)
        self._profile_skills = have
        self._skill_text = " ".join(sorted(raw))
        # The person's fields: current major, minor and concentration (the degree they're earning now).
        e = profile.current_edu
        self._disciplines = set(k.disciplines_of_major(e.major))
        self._minor_disciplines = set(k.disciplines_of_major(" ".join((e.minor, e.concentration))))
        self._related_disciplines = k.related_disciplines(self._disciplines | self._minor_disciplines)
        # Interests: the person's own picks; without any, their field(s) and the closest areas of it.
        self._interest_list = [i for i in (settings.targets.interests or []) if i]
        self._explicit_interests = bool(self._interest_list)
        if not self._interest_list:
            self._interest_list = sorted(self._disciplines | self._minor_disciplines)
        self._interest_disciplines = {k.area_discipline(i) for i in self._interest_list} - {""}
        # Preferred industries (My Profile), matched against the employer directory's industry for the company.
        self._pref_industries = [x.lower().strip() for x in profile.p.preferences.industries if x.strip()]
        self._industry_of: dict[str, str] = {}
        if self._pref_industries:
            from ..sources import directory

            for emp in directory.load():
                for n in [emp.name, *emp.aliases]:
                    self._industry_of[norm_company(n)] = (emp.industry or "").replace("_", " ").lower()
        self._wants_business = bool({"business", "quant"} & set(self._interest_list)) or "business" in self._disciplines
        # Stage 2: semantic similarity between postings and verified experience, projects, research, coursework.
        self.embedder = get_embedder(settings.matching.embedder, db)
        self.semantic = isinstance(self.embedder, SemanticEmbedder)
        self._exp_chunks = [c for c in profile.chunks if c.kind in {"experience", "project", "education"}]
        self._P: np.ndarray | None = None
        self._job_vecs: dict[str, np.ndarray] = {}
        self._vectors_on = True
        self._evidence_kinds = {
            "internship": any(re.search(r"intern|co-?op", f"{x.title} {x.employment_type}", re.I)
                              for x in profile.p.experience),
            "work": bool(profile.p.experience),
            "research": any(re.search(r"research|lab|laborator", f"{x.title} {x.employment_type} {x.company}", re.I)
                            for x in profile.p.experience),
            "projects": bool(profile.p.projects),
            "coursework": any(ed.coursework for ed in profile.p.education),
        }

    # ------------------------------------------------------------ semantic stage
    @staticmethod
    def job_text(job: Job) -> str:
        return f"{job.title}\n{job.description[:1200]}"

    def _profile_matrix(self) -> np.ndarray:
        if self._P is None:
            self._P = self.embedder.embed_many([c.text for c in self._exp_chunks])
        return self._P

    def prepare(self, jobs: list[Job]) -> None:
        """Embed a batch of postings in one vectorized pass (cached by content hash)."""
        if not self.semantic or not jobs or not self._exp_chunks:
            return
        todo = [j for j in jobs if j.id not in self._job_vecs]
        if todo:
            V = self.embedder.embed_many([self.job_text(j) for j in todo])
            self._job_vecs.update({j.id: v for j, v in zip(todo, V, strict=True)})

    def _calibration(self) -> tuple[float, float]:
        """p10/p90 of the semantic signal over this user's own postings (no labels); cached in state."""
        raw = self.db.get_state("semantic_calibration")
        n_jobs = self.db.job_count()
        if raw:
            lo, hi, n = (float(x) for x in raw.split(","))
            if n_jobs < 2 * n or n >= 300:
                return lo, hi
        sample = [j for j in self.db.list_jobs(order="discovered_at DESC", limit=400) if len(j.description) > 300][:300]
        if len(sample) < 50:
            return 0.639, 0.711  # measured on a real 358-posting corpus (DEVELOPMENT_PROGRESS.md, Phase 2)
        J = self.embedder.embed_many([self.job_text(j) for j in sample])
        sig = self._signal(J)
        lo, hi = float(np.percentile(sig, 10)), float(np.percentile(sig, 90))
        self.db.set_state("semantic_calibration", f"{lo:.4f},{hi:.4f},{len(sample)}")
        return lo, hi

    def _signal(self, J: np.ndarray) -> np.ndarray:
        top = np.sort(J @ self._profile_matrix().T, axis=1)[:, ::-1][:, :3]
        return 0.6 * top[:, 0] + 0.4 * top.mean(axis=1)

    def release(self) -> None:
        """Free the model between scoring passes (it reloads from disk in ~1-2 s); vectors stay cached."""
        if self.semantic:
            self.embedder.release()
        self._job_vecs.clear()

    # ------------------------------------------------------------ public
    def score_pending(self, limit: int = 5000, jobs: list[Job] | None = None, rescore: bool = False) -> dict:
        """Score postings, cheapest first:
        1. rules only, for every posting (no model, no cost): only clear eligibility failures and preference
           conflicts are final here; a low rules score is never final, because unfamiliar vocabulary would
           otherwise keep a good posting from ever being looked at closely;
        2. the local semantic stage for the rest (vectors cached by content);
        3. the AI review for at most `llm_reviews_per_pass` borderline postings, best first.
        `jobs` re-scores those in place (`rescore`: a profile or rubric change; nothing is queued for applying
        because a score went up). Postings scored by an older rubric version are re-scored once."""
        m = self.s.matching
        counts: dict[str, int] = {}
        if jobs is None:
            stale = self._stale_version()
            if stale:
                counts = self.score_pending(jobs=stale, rescore=True)
                counts = {f"rescored_{k}": v for k, v in counts.items()}
            self.db.set_state("match_version", MATCH_VERSION)
        pending = jobs if jobs is not None else self.db.list_jobs(status=JobStatus.NEW.value, order="discovered_at DESC",
                                                                  limit=limit)
        if not pending:
            return counts
        close: list[Job] = []
        self._vectors_on = False
        try:
            for i, job in enumerate(pending):
                if i % 200 == 0 and self.stopping():  # shutting down: the rest stay new for the next start
                    return counts
                res = self.score(job, use_llm=False)
                if res.rejected or res.conflicts:
                    res.reasons.append("quick check: rules only")
                    self.apply_result(job, res, rescore=rescore)
                    counts[job.status.value] = counts.get(job.status.value, 0) + 1
                else:
                    close.append(job)
        finally:
            self._vectors_on = True
        # Embedding is the slow part (a new account's first pass is thousands of postings on one CPU): do it in small
        # batches so a shutdown waits seconds, not minutes. Nothing below is saved until every score is known.
        scored: list[tuple[Job, Any]] = []
        for i in range(0, len(close), self.SCORE_BATCH):
            if self.stopping():
                self.release()
                return counts
            batch = close[i:i + self.SCORE_BATCH]
            self.prepare(batch)
            scored.extend((job, self.score(job, use_llm=False)) for job in batch)
        scored.sort(key=lambda x: x[1].score, reverse=True)
        reviews = m.llm_reviews_per_pass if (m.use_llm and self.llm is not None) else 0
        for job, res in scored:
            if (reviews > 0 and not res.rejected and m.llm_band_low <= res.score <= m.llm_band_high
                    and len(job.description) > 200):
                reviews -= 1
                tok = CURRENT_JOB.set(job.id)
                try:
                    self._llm_review(job, res)
                finally:
                    CURRENT_JOB.reset(tok)
            self.apply_result(job, res, rescore=rescore)
            counts[job.status.value] = counts.get(job.status.value, 0) + 1
        self.release()
        if counts:
            self.db.log(f"Scored {sum(counts.values())} postings: {counts}", "matching", data=counts)
        merged = self.collapse_location_siblings()
        if merged:
            counts["same_role_other_city"] = merged
        return counts

    SCORE_BATCH = 64

    RESCORABLE = (JobStatus.QUEUED_AUTO, JobStatus.QUEUED_REVIEW, JobStatus.SKIPPED, JobStatus.REJECTED)

    def _stale_version(self) -> list[Job]:
        """Postings whose score came from an older rubric (once per version change)."""
        if self.db.get_state("match_version") == MATCH_VERSION:
            return []
        return [j for j in self.db.list_jobs(status=[s.value for s in self.RESCORABLE], limit=50000)
                if (j.match or {}).get("version") != MATCH_VERSION]

    def recheck_queued(self) -> dict:
        """Re-run the eligibility rules on queued postings after the rules change.

        Scores (including any earlier LLM adjustment) are kept; a posting that now fails a mandatory
        requirement moves to REJECTED. Then same-role postings in other cities are merged.
        """
        out = {"rechecked": 0, "rejected": 0, "skipped": 0}
        waiting = [JobStatus.NEEDS_INPUT.value, JobStatus.NEEDS_HUMAN.value, JobStatus.NEEDS_LOGIN.value]
        for job in self.db.list_jobs(status=[s.value for s in self.QUEUED] + waiting, limit=5000):
            out["rechecked"] += 1
            res = self.score(job, use_llm=False)
            if res.rejected:
                job.status = JobStatus.REJECTED
                job.explanation = "REJECTED: " + "; ".join(res.rejections) + " | " + (job.explanation or "")
                self.db.save_job(job)
                self.db.dismiss_questions(job.id)
                out["rejected"] += 1
            elif res.conflicts and job.status in self.QUEUED:
                # Now outside your preferences (term, country, employer): out of the queue, still searchable.
                job.status = JobStatus.SKIPPED
                job.explanation = "not your preference: " + ", ".join(res.conflicts) + " | " + (job.explanation or "")
                self.db.save_job(job)
                out["skipped"] += 1
        out["same_role_other_city"] = self.collapse_location_siblings()
        self.db.log(f"Rechecked queue: {out}", "matching", data=out)
        return out

    LIVE = {JobStatus.SUBMITTED, JobStatus.APPLYING, JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_INPUT}
    QUEUED = {JobStatus.QUEUED_AUTO, JobStatus.QUEUED_REVIEW}

    def collapse_location_siblings(self) -> int:
        """One application per role: the same company + title posted for several cities is applied to once."""
        statuses = [s.value for s in self.LIVE | self.QUEUED]
        groups: dict[str, list[Job]] = {}
        for j in self.db.list_jobs(status=statuses, limit=5000):
            groups.setdefault(f"{norm_company(j.company)}|{norm_title(j.title)}|{j.season.lower()}", []).append(j)
        prefs = [p.lower() for p in self.s.targets.preferred_locations]
        authorized = self.db.authorized_ids([j.id for group in groups.values() if len(group) > 1
                                             for j in group if j.status == JobStatus.QUEUED_AUTO])
        merged = 0
        for jobs in groups.values():
            if len(jobs) < 2:
                continue
            jobs.sort(key=lambda j: (j.status in self.LIVE, j.id in authorized, j.score or 0,
                                     any(p in (j.location or "").lower() for p in prefs)), reverse=True)
            keep = jobs[0]
            for j in jobs[1:]:
                if j.status not in self.QUEUED:
                    continue
                if self.db.mark_sibling(j, keep):
                    merged += 1
        if merged:
            self.db.log(f"Merged {merged} postings of the same role in other cities", "matching")
        return merged

    def apply_result(self, job: Job, res: ScoreResult, rescore: bool = False) -> None:
        m = self.s.matching
        before = job.status
        job.score = round(res.score, 1)
        job.score_breakdown = {k: round(v, 1) for k, v in res.breakdown.items()}
        job.explanation = self.explain(res)
        job.match = res.match()
        if res.rejected:
            job.status = JobStatus.REJECTED
        elif res.conflicts:
            job.status = JobStatus.SKIPPED
        elif rescore and before == JobStatus.QUEUED_AUTO and self.db.authorization(job.id):
            # Keep an explicit Apply request after checking eligibility and preferences.
            job.status = before
        elif m.auto_queue and job.score >= m.auto_apply_threshold and not (rescore and before != JobStatus.QUEUED_AUTO):
            # A re-score never queues anything for applying on its own: only a fresh posting, with Auto-queue on.
            job.status = JobStatus.QUEUED_AUTO
            if job.score >= m.priority_threshold:
                job.explanation = "PRIORITY | " + job.explanation
        elif job.score >= m.review_threshold:
            if job.score >= m.priority_threshold:
                job.explanation = "PRIORITY | " + job.explanation
            job.status = JobStatus.QUEUED_REVIEW
        else:
            job.status = JobStatus.SKIPPED
        if rescore:
            self.db.save_rescore(job, before)
        else:
            self.db.save_job(job)

    @staticmethod
    def explain(res: ScoreResult) -> str:
        parts = []
        if res.rejections:
            parts.append("REJECTED: " + "; ".join(res.rejections))
        parts.append(", ".join(f"{k} {v:.0f}/{WEIGHTS.get(k, 0)}" for k, v in res.breakdown.items()))
        if res.conflicts:
            parts.append("not your preference: " + ", ".join(res.conflicts))
        if res.uncertain:
            parts.append("eligibility unclear: " + ", ".join(res.uncertain))
        if res.reasons:
            parts.append("; ".join(res.reasons))
        if res.llm_note:
            parts.append("LLM: " + res.llm_note)
        return " | ".join(parts)

    def score(self, job: Job, use_llm: bool | None = None) -> ScoreResult:
        text = f"{job.title}\n{job.description}"
        res = ScoreResult(0.0, {})
        reasons, rejections = res.reasons, res.rejections
        if job.kind_confidence is None:   # not classified at discovery (an import, a test): classify now
            from ..classify import classify

            c = classify(job.title, job.description)
            job.kind, job.kind_confidence = c.kind, c.confidence
        if job.kind and job.kind not in LISTED_KINDS:
            rejections.append({"new_grad": "full-time new-grad role, not an internship",
                               "apprenticeship": "apprenticeship, not an internship",
                               "full_time": "not an internship"}.get(job.kind, "not an internship"))
        res.breakdown = {
            "skills": self._skills(text, res),
            "experience": self._experience(text, reasons, job, res),
            "education": self._education(job, text, reasons, rejections, res),
            "interests": self._interests(job, text, reasons, res),
            "location": self._location(job, reasons, res),
        }
        self._term_and_company(job, res)
        ind = self._industry_of.get(norm_company(job.company), "")
        if ind and any(p in ind or ind in p for p in self._pref_industries):
            res.breakdown["interests"] = min(WEIGHTS["interests"], res.breakdown["interests"] + 0.2 * WEIGHTS["interests"])
            reasons.append(f"preferred industry: {ind}")
        conf = 1.0
        if len(job.description) < 300:
            for k in ("skills", "experience"):
                res.breakdown[k] *= 0.8
            reasons.append("thin posting: fit estimated conservatively")
            conf -= 0.3
        if job.kind == "uncertain":
            conf -= 0.15
            reasons.append("may not be an internship (the posting doesn't say clearly)")
        conf -= 0.1 * min(3, len(res.uncertain))
        res.confidence = max(0.2, conf)
        total = sum(res.breakdown.values())
        if res.conflicts:
            # Not what the person asked for (term, country, employer, a field they didn't pick): kept and
            # searchable, never above the review line on its own.
            total = min(total, self.s.matching.review_threshold - 1)
        res.score = total

        use_llm = self.s.matching.use_llm if use_llm is None else use_llm
        m = self.s.matching
        if (use_llm and self.llm is not None and not res.rejected and m.llm_band_low <= total <= m.llm_band_high
                and len(job.description) > 200):
            tok = CURRENT_JOB.set(job.id)
            try:
                self._llm_review(job, res)
            finally:
                CURRENT_JOB.reset(tok)
        return res

    # ------------------------------------------------------------ components
    def _skills(self, text: str, res: ScoreResult) -> float:
        k = kb()
        w = WEIGHTS["skills"]
        req_text, pref_text = split_requirements(text)
        fund = k.fundamentals()
        req = k.skills_in(req_text, self._extra) - fund
        pref = k.skills_in(pref_text, self._extra) - fund - req
        sem = similarity(text, self._skill_text) if self._skill_text else 0.0
        sem_scaled = max(0.0, min(1.0, (sem - 0.02) / 0.20))
        have_pref = pref & self._profile_skills
        bonus = 0.15 * len(have_pref) / len(pref) if pref else 0.0     # preferred only ever adds
        if have_pref:
            res.preferred_have = sorted(have_pref)[:8]
            res.reasons.append("preferred skills you have: " + ", ".join(res.preferred_have[:6]))
        if req:
            have = req & self._profile_skills
            missing = req - self._profile_skills
            related: list[str] = []
            for s in sorted(missing):
                via = k.related_to(s) & self._profile_skills
                if via:
                    related.append(f"{s} (related: {', '.join(sorted(via)[:2])})")
            credit = len(have) + 0.5 * len(related) + 0.5 * len(have_pref)
            # Postings list many skills: covering ~60% of the named ones counts as full coverage. A posting that
            # names only one or two skills says little, so the estimate starts from an even prior (two skills'
            # worth at 50%) instead of swinging between 0 and 100% on a single word.
            overlap = min(1.0, (credit + 1.0) / (0.6 * len(req) + 2.0))
            res.matched, res.related = sorted(have)[:10], related[:8]
            res.missing = sorted(s for s in missing if not any(r.startswith(s + " (") for r in related))[:8]
            if have:
                res.reasons.append("skills match: " + ", ".join(res.matched[:8]))
            if related:
                res.reasons.append("transferable: " + "; ".join(related[:4]))
            if res.missing:
                res.reasons.append("not on resume: " + ", ".join(res.missing[:6]))
            return w * min(1.0, 0.75 * overlap + 0.25 * sem_scaled + bonus)
        # No required skills recognized: judge on overall similarity, never on gaps, and with less confidence.
        res.confidence -= 0.1
        return w * min(1.0, (0.55 + 0.45 * sem_scaled) * 0.85 + bonus)

    def _experience(self, text: str, reasons: list[str], job: Job, res: ScoreResult) -> float:
        """Evidence-based: how close the person's experience, projects, research and coursework are to the job.
        Prior internships are never assumed or required (unless the posting requires years of experience)."""
        w = WEIGHTS["experience"]
        ev = self._evidence_kinds
        # What kinds of evidence exist at all: a first internship search with coursework and projects is normal.
        base = 0.2 + 0.05 * sum(bool(ev[x]) for x in ("projects", "research", "coursework")) \
            + (0.1 if ev["internship"] else 0.05 if ev["work"] else 0.0)
        if m := YEARS_REQUIRED.search(text):
            if not ev["work"]:
                res.uncertain.append(f"asks for {m.group(1)}+ years of experience")
        if not self._exp_chunks:
            return w * base
        if self.semantic and self._vectors_on:
            v = self._job_vecs.get(job.id)
            if v is None:
                v = self.embedder.embed(self.job_text(job))
            sims = self._profile_matrix() @ v
            top = np.sort(sims)[::-1][:3]
            sig = 0.6 * top[0] + 0.4 * top.mean()
            lo, hi = self._calibration()
            scaled = float(np.clip((sig - lo) / max(1e-6, hi - lo), 0.0, 1.0))
            best = self._exp_chunks[int(np.argmax(sims))]
        else:
            hits = self.pa.retrieve(text, k=3, kinds={"experience", "project", "education"})
            if not hits:
                return w * base
            top_l = [s for s, _ in hits]
            sim = 0.6 * top_l[0] + 0.4 * (sum(top_l) / len(top_l))
            # Calibrated on the hashing embedder: unrelated ~0.0-0.06, solid ~0.25-0.35, near-identical 0.45+.
            scaled = max(0.0, min(1.0, (sim - 0.05) / 0.40))
            best = hits[0][1]
        reasons.append(f"closest experience: {best.title}")
        return w * (base + (1 - base) * scaled)

    def _education(self, job: Job, text: str, reasons: list[str], rejections: list[str], res: ScoreResult) -> float:
        w = WEIGHTS["education"]
        score = float(w)
        t = text.lower()
        title = job.title.lower()
        cur = self.pa.current_edu
        profile_degree = (cur.degree or self.pa.p.preferences.degree_level or "").lower()
        is_ug = not re.search(r"master|phd|doctor|m\.s\.|m\.eng|mba", profile_degree)

        if is_ug and re.search(r"\bph\.?d\b|doctoral", title):
            rejections.append("PhD-only role")
        elif is_ug and re.search(r"(?<!under)\bgraduate (research )?(intern|student|researcher|fellow)|\bgraduate\b.{0,40}\bintern", title) \
                and not re.search(r"undergrad|bachelor|new grad|recent grad", title):
            rejections.append("graduate-student role")
        elif is_ug and re.search(r"\bmaster'?s?\b|\bms\b|\bmba\b", title) and not re.search(r"undergrad|bachelor", title):
            rejections.append("Master's-only role")
        elif is_ug and re.search(
                r"(currently (enrolled|pursuing) (in )?an? (ph\.?d|doctoral|master'?s)|must be (a )?(ph\.?d|master'?s)"
                r" (student|candidate)|ph\.?d\.? (students|candidates) only|open (only )?to (ph\.?d|graduate) students)", t):
            rejections.append("requires a graduate program")
        if is_ug and not rejections:
            for line in re.split(r"[\n•]|(?<=[.;])\s", t):
                if re.search(r"\b(pursuing|enrolled in|working toward[s]?|candidate for|student in)\b[^.]{0,30}"
                             r"\b(ph\.?d|doctoral|doctorate|master'?s|m\.s\.|ms (degree|program)|m\.?eng)", line) or \
                        re.search(r"\b(ph\.?d|master'?s) students?\b(?! or)", line):
                    if not re.search(r"bachelor|undergrad|\bbs\b|b\.s\.|\bba\b|preferred|a plus|nice to have|desirable|"
                                     r"bonus|or equivalent|bs/ms|ms/phd|junior|senior|sophomore|\byear or\b|or to students",
                                     line):
                        rejections.append("requires a graduate program: " + line.strip()[:90])
                        break

        gy = cur.grad_year
        if gy:
            m_by = re.search(r"\bgraduat\w*[^.]{0,80}?\b(by|before|no later than)\b[^.]{0,25}?\b(20\d\d)\b", t)
            if m_by and int(m_by.group(2)) < gy:
                rejections.append(f"must graduate by {m_by.group(2)} (you: {gy})")
            m_in = re.search(r"(must|should|need to|required to)\b[^.]{0,30}\bgraduat\w*\s+(in|during)\s+(\w+\s+)?(20\d\d)\b", t)
            if m_in and int(m_in.group(4)) != gy:
                rejections.append(f"must graduate in {m_in.group(4)} (you: {gy})")
            m = re.search(r"\bgraduat\w*[^.]{0,80}?between\s+(\w+\s+)?(20\d\d)\s+(and|-|–|to)\s+(\w+\s+)?(20\d\d)", t)
            if m:
                lo, hi = int(m.group(2)), int(m.group(5))
                if not lo <= gy <= hi:
                    rejections.append(f"graduation window {lo}-{hi} excludes {gy}")
            else:
                yrs = [int(y) for y in re.findall(r"\bgraduat\w*[^.]{0,60}?\b(20\d\d)\b", t)]
                if yrs and max(yrs) < gy - 1:
                    score -= 4  # a preference, not a requirement (requirements are rejections above)
                    reasons.append(f"prefers {max(yrs)} grads (you: {gy})")
        elif re.search(r"\bgraduat\w*[^.]{0,80}?\b20\d\d\b", t):
            res.uncertain.append("graduation date not in your profile")
        standing = self.pa.class_standing() if gy else "student"
        if re.search(r"rising seniors?|final[- ]year|junior or senior|seniors? only|senior standing|"
                     r"final internship before graduat", t):
            if standing in {"freshman", "sophomore"}:
                score -= 4  # a preference, not a requirement
                reasons.append(f"prefers upperclassmen (you: {standing})")
        elif re.search(r"\b(freshm[ae]n|sophomores?|first[- ]year|second[- ]year)\b", t):
            reasons.append("open to underclassmen")

        score -= self._major_fit(text, reasons, res)

        # GPA: only the current school's GPA answers a GPA requirement; another school's is never substituted.
        m = re.search(r"(?:minimum|min\.?|at least)\s+(?:a\s+)?(?:cumulative\s+)?gpa\s+(?:of\s+)?(?P<g>\d\.\d+)", t) or \
            re.search(r"gpa\s+of\s+(?P<g>\d\.\d+)\s+or\s+(?:higher|above|better)", t)
        if m:
            need = float(m.group("g"))
            g = str(cur.gpa or "").strip()
            pref = bool(re.search(r"preferred|a plus|ideally", t[max(0, m.start() - 60):m.end() + 60]))
            if cur.gpa_status in ("not_established", "prefer_not") or not re.match(r"^\d\.\d+$", g):
                res.uncertain.append(f"GPA {need} {'preferred' if pref else 'required'}; no current GPA on file")
            elif float(g) < need:
                if pref:
                    score -= 4
                    reasons.append(f"GPA {need} preferred (you: {g})")
                else:
                    rejections.append(f"GPA below required {need}")

        wa = self.pa.p.work_authorization
        if re.search(r"(active|current|existing)\s+(ts/sci|top secret|secret|security)\s+clearance\s+(is\s+)?required|"
                     r"must (currently )?(hold|possess|have) an? (active|current) (ts/sci|top secret|secret|security)"
                     r" clearance", t):
            if wa.has_clearance is False:
                rejections.append("requires an active security clearance")
            elif wa.has_clearance is None:
                res.uncertain.append("requires an active security clearance (not in your profile)")
        elif re.search(r"(ability|able|eligib\w+) to (obtain|get) (and maintain )?(a |an )?(u\.?s\.? )?(government |"
                       r"security )?clearance", t) and wa.us_citizen is None:
            res.uncertain.append("must be able to obtain a security clearance")
        if re.search(r"(u\.?s\.? citizenship (is )?required|must be a u\.?s\.? citizen|u\.?s\.? citizens only)", t):
            if wa.us_citizen is False:
                rejections.append("requires US citizenship")
            elif wa.us_citizen is None:
                res.uncertain.append("requires US citizenship (not in your profile)")
        if re.search(r"(no|not able to|unable to|will not|cannot|does not) (offer |provide )?(visa )?sponsor", t):
            if wa.needs_sponsorship:
                rejections.append("no visa sponsorship")
            elif wa.needs_sponsorship is None and wa.us_citizen is not True and wa.authorized_us is not True:
                res.uncertain.append("no visa sponsorship (your need for one isn't in your profile)")
        if mr := RESTRICTED_SCHOOL.search(job.description or ""):
            school = mr.group(1).strip().lower()
            mine = (cur.school or "").lower()
            if mine and not (school in mine or mine in school):
                rejections.append(f"restricted to {mr.group(1).strip()} students")
            elif not mine:
                res.uncertain.append(f"restricted to {mr.group(1).strip()} students")
        if re.search(r"\b(waterloo|asu|arizona state)\b", job.title, re.I) and \
                not re.search(r"waterloo|arizona state", cur.school or "", re.I):
            rejections.append("restricted to another university's students")
        return max(0.0, score)

    def _major_fit(self, text: str, reasons: list[str], res: ScoreResult) -> float:
        """Points off education for the degree fields a posting asks for vs the person's major (0 = full fit).
        A listed field, a related field the posting accepts, or a broad "engineering"/"STEM" requirement all fit."""
        k = kb()
        mine = self._disciplines | self._minor_disciplines
        if not mine:
            if re.search(r"\b(major|degree) in\b", text, re.I):
                res.uncertain.append("major not in your profile")
            return 0.0
        req_text, pref_text = split_requirements(text)
        mr = k.required_majors(req_text, pref_text)
        if mr is None:
            return 0.0
        if mine & mr.disciplines:
            reasons.append(f"your major fits ({', '.join(sorted(mine & mr.disciplines))})")
            return 0.0
        if mr.broad == "engineering" and mine & ENGINEERING_DISCIPLINES:
            reasons.append("posting accepts any engineering major")
            return 0.0
        if mr.broad == "stem" and mine & STEM_DISCIPLINES:
            reasons.append("posting accepts technical majors")
            return 0.0
        rel = self._related_disciplines & mr.disciplines
        if rel and mr.related_ok:
            reasons.append(f"related major accepted ({', '.join(sorted(rel))})")
            return 1.0
        if rel:
            reasons.append(f"related major ({', '.join(sorted(rel))} listed)")
            return 3.0 if mr.required else 1.5
        if mr.related_ok and mr.disciplines and mine & STEM_DISCIPLINES:
            res.uncertain.append(f"major: asks for {', '.join(sorted(mr.disciplines))} or a related field")
            return 5.0 if mr.required else 2.0
        if not mr.disciplines:
            return 0.0
        label = ", ".join(sorted(mr.disciplines))
        if mr.required:
            res.uncertain.append(f"major: asks for {label}")
            reasons.append(f"major mismatch (asks for {label})")
            return 10.0
        reasons.append(f"preferred majors: {label}")
        return 3.0

    def _interests(self, job: Job, text: str, reasons: list[str], res: ScoreResult) -> float:
        """Relevance to the person's own interests and field (no field is off-target for everyone)."""
        k = kb()
        w = WEIGHTS["interests"]
        title = f" {job.title.lower()} "
        body = f" {text.lower()} "
        non_eng = bool(NON_ENGINEERING.search(job.title)) and not re.search(r"engineer|developer|software|scientist",
                                                                             job.title, re.I)
        if non_eng and not self._wants_business:
            res.conflicts.append("non-engineering role")
            return w * 0.1
        jd = k.job_disciplines(job.title, job.description)
        title_fields = {d for d, s in jd.items() if s >= 1.0}
        wanted = self._interest_disciplines | self._disciplines | self._minor_disciplines
        if (BUSINESS_TITLE.search(job.title) and not ENGINEERING_TITLE.search(job.title)
                and not (title_fields & wanted) and not self._wants_business):
            res.conflicts.append("business / analyst role")
            return w * 0.2
        best, hit = 0.0, None
        for cat in self._interest_list:
            kws = k.area_words(cat)
            in_title = any(kw in title for kw in kws)
            in_body = sum(body.count(kw) for kw in kws)
            if not in_title and in_body < 2:
                continue
            strength = 1.0 if in_title else 0.75
            if strength > best:
                best, hit = strength, cat
        outside = title_fields and not (title_fields & (wanted | self._related_disciplines))
        if hit is not None and (best >= 1.0 or not outside):
            reasons.append(f"interest: {hit}")
            return w * best
        if title_fields & wanted:
            reasons.append(f"your field: {', '.join(sorted(title_fields & wanted))}")
            return w * 0.9
        if outside:
            # Another field entirely (named in the title): kept and searchable, held below the review line.
            res.conflicts.append(f"{', '.join(sorted(title_fields))} role (outside your fields)")
            return w * 0.15
        if jd and set(jd) & wanted:
            reasons.append(f"related to your field ({', '.join(sorted(set(jd) & wanted))})")
            return w * 0.6
        if title_fields & self._related_disciplines:
            # A field next to yours (software for computer engineering, aerospace for mechanical): a common path
            # unless you've picked specific interests that don't include it.
            reasons.append(f"neighbouring field ({', '.join(sorted(title_fields & self._related_disciplines))})")
            return w * (0.45 if self._explicit_interests else 0.75)
        if ENGINEERING_TITLE.search(job.title):
            reasons.append("general engineering (no specific field named)")
            return w * 0.5
        if not self._wants_business:
            res.conflicts.append("not an engineering or technical title")
        reasons.append("outside your interests")
        return w * 0.2

    def _location(self, job: Job, reasons: list[str], res: ScoreResult) -> float:
        w = WEIGHTS["location"]
        loc = (job.location or "").strip()
        low = loc.lower()
        allowed = self.s.targets.countries_allowed
        if "US" in allowed and loc and ((NON_US.search(low) and not US_RX.search(loc)) or foreign_country_code(loc)):
            res.conflicts.append(f"outside the US ({loc})")
            return 0.0
        tail = TITLE_PLACE.search(job.title or "")
        if "US" in allowed and tail and NON_US.search(tail.group(1).lower()) and not US_RX.search(tail.group(1)):
            res.conflicts.append(f"based outside the US ({tail.group(1).strip()})")
            return 0.0
        prefs = [p.lower() for p in self.s.targets.preferred_locations]
        if prefs and any(p in low for p in prefs):
            reasons.append(f"preferred location: {loc}")
            return float(w)
        if job.remote or "remote" in low:
            return w * 0.9
        if not prefs:
            return w * 0.85        # no location preference stated: every allowed place fits
        if not loc or "no location" in low:
            return w * 0.6
        return w * 0.6

    def _term_and_company(self, job: Job, res: ScoreResult) -> None:
        t = self.s.targets
        title = job.title
        conflicts, reasons = res.conflicts, res.reasons
        terms_in_title = {k for k, rx in TERM_RX.items() if rx.search(title)}
        wanted = {x.lower() for x in t.terms}
        if terms_in_title and wanted and not (terms_in_title & wanted):
            conflicts.append(f"term {', '.join(sorted(terms_in_title))} (you want {', '.join(sorted(wanted))})")
        elif re.search(r"\bco-?op\b", title, re.I) and not re.search(r"\bintern", title, re.I) and \
                not terms_in_title and wanted == {"summer"}:
            # A co-op alone runs 4-8 months (often past the summer); "Internship/Co-op" offers either.
            conflicts.append("co-op term (runs past summer)")
        elif not terms_in_title and job.season and wanted:
            s_term, _, s_year = job.season.lower().partition(" ")
            if s_term in TERM_RX and s_term not in wanted:
                conflicts.append(f"term {s_term} (you want {', '.join(sorted(wanted))}; stated in the posting)")
            elif s_year.isdigit() and int(s_year) < t.target_year and s_term in wanted:
                conflicts.append(f"past cycle ({s_year}; stated in the posting)")
        years = [int(y) for y in re.findall(r"\b(20\d\d)\b", title)]
        if years and t.target_year not in years and all(y < t.target_year for y in years):
            conflicts.append(f"past cycle ({max(years)})")
        cn = job.company.lower()
        if any(x.lower() in cn for x in t.excluded_companies if x.strip()):
            conflicts.append("excluded company")
        if any(x.lower() in cn for x in t.preferred_companies if x.strip()):
            reasons.append("preferred company")

    # ------------------------------------------------------------ freshness (shown, not scored)
    @staticmethod
    def freshness_days(job: Job) -> int | None:
        return (datetime.now(timezone.utc) - job.posted_at).days if job.posted_at else None

    # ------------------------------------------------------------ LLM
    def review_prompt(self, job: Job, res: ScoreResult, compress: bool | None = None) -> str:
        compress = self.s.llm.compress_context if compress is None else compress
        posting = requirements_excerpt(job.description, 2500) if compress else job.description[:9000]
        query = job.title + " " + (posting if compress else job.description[:3000])
        return (
            f"{self.pa.candidate_block(query, k=5 if compress else 8)}\n\n"
            f"Role: {job.title} at {job.company} ({job.location})\n"
            f"{wrap_untrusted(posting)}\n\n"
            f"A rules engine scored this internship {res.score:.0f}/100 for the candidate "
            f"(breakdown: {res.breakdown}). Check (1) whether the candidate fails any MANDATORY requirement "
            "stated in the posting (degree level, graduation date, class year, citizenship, clearance, location, "
            "term); preferred qualifications are not mandatory, and a fact missing from the candidate's profile is "
            "unknown, not a failure. (2) Suggest an adjustment between -10 and +10 if the rules engine clearly over- "
            "or under-rates fit, including transferable experience from another field. Write the rationale in third "
            "person ('the candidate'), one or two sentences."
            + (" The posting excerpt above keeps only its requirement lines." if compress else "")
        )

    def _llm_review(self, job: Job, res: ScoreResult) -> None:
        prompt = self.review_prompt(job, res)
        try:
            r = self.llm.structured("matching", prompt, LLMReview, effort=self.s.llm.scoring_effort, max_tokens=3000)
        except LLMUnavailable as e:
            res.llm_note = f"skipped ({e})"
            return
        cap = self.s.matching.max_llm_adjust
        adj = max(-cap, min(cap, int(r.adjustment)))
        res.score = max(0.0, min(100.0, res.score + adj))
        res.llm_note = f"{adj:+d}. {r.rationale.strip()}"[:500]
        if not r.eligible and r.eligibility_issues:
            res.rejections.append("LLM: " + "; ".join(r.eligibility_issues)[:300])
