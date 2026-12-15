"""Response Generation Agent: answers open-ended application questions.

Order of preference: (1) user-verified knowledge base, (2) deterministic
derivation from the profile (e.g. "Do you have experience with Python?"),
(3) LLM draft grounded in RAG-retrieved verified facts, validated by
`security.validate_generated_answer`. Anything it cannot answer truthfully is
returned as None so the application pauses and asks the user.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..db import Database
from ..embeddings import cosine, embed
from ..llm import SESSION_ID, LLMUnavailable
from ..models import Job, norm_company, norm_title
from ..rag.compress import relevant_excerpt
from ..security import sanitize_untrusted, validate_generated_answer, wrap_untrusted
from .matching import _SKILL_RX, _skills_in
from .profile import ProfileAgent

OPEN_ENDED = re.compile(
    r"(why|what (interests|excites|draws)|tell us|describe|explain|share|cover letter|additional information|"
    r"anything else|motivat|about yourself|a project|proud|challenge|how would you|what makes you)", re.I)
SENSITIVE = re.compile(
    r"(salary|compensation|pay expectation|desired pay|social security|\bssn\b|date of birth|birth ?date|"
    r"driver'?s licen[cs]e|passport|criminal|convicted|felony|background check|drug test|bank|routing)", re.I)
ATTESTATION = re.compile(
    r"(i (hereby )?(certify|attest|acknowledge|affirm|agree|understand|consent)|electronic signature|"
    r"signature|terms (and|&) conditions|privacy (policy|notice)|accurate (and|&) complete)", re.I)
EXPERIENCE_YN = re.compile(r"(do you have|have you|are you (familiar|proficient|comfortable)).{0,40}"
                           r"(experience|worked|familiar|proficien|knowledge|used|exposure)", re.I)


NON_ANSWER_RX = re.compile(
    r"^\s*(no_answer|n/?a\b|i (can(no|')t|cannot|am unable|'m unable|don't have)|unable to|"
    r"the (candidate|profile)\b.*\b(does not|doesn't|lacks))|<candidate>|candidate block|from the profile|"
    r"\[(your|insert|placeholder)", re.I)


NO_AI_POLICY = re.compile(
    r"(ai tools?|artificial intelligence|generative ai|chatgpt|llms?)[^.]{0,120}\b(should not|must not|may not|"
    r"shouldn't|cannot|can't|not (be )?(permitted|allowed))\b[^.]{0,60}\b(generate|write|assist|create|draft)|"
    r"rely on their own (knowledge|skills|words)", re.I)


def is_non_answer(text: str | None) -> bool:
    """Model refusals, meta-commentary and placeholders must never be typed into a form."""
    return not text or not text.strip() or bool(NON_ANSWER_RX.search(text.strip()[:300]))


class ResponseAgent:
    def __init__(self, profile: ProfileAgent, db: Database, llm=None):
        self.pa = profile
        self.db = db
        self.llm = llm

    def classify(self, question: str) -> str:
        if SENSITIVE.search(question):
            return "sensitive"
        if ATTESTATION.search(question):
            return "attestation"
        if EXPERIENCE_YN.search(question):
            return "experience_yn"
        if OPEN_ENDED.search(question):
            return "open"
        return "unknown"

    def experience_yes_no(self, question: str) -> str | None:
        """Truthful yes/no derived from the resume's skill list."""
        skills = _skills_in(question)
        if not skills:
            return None
        # Whole words only: "ros" must not match inside "across".
        have = {s for s in skills if s in self.pa.skills_flat()
                or any(_SKILL_RX[s].search(c.text) if s in _SKILL_RX else s in c.text.lower() for c in self.pa.chunks)}
        if not have:
            return "No"
        any_of = re.search(r"\bor\b|/|any of|either", question, re.I)
        if any_of or have == skills:
            return "Yes"
        return None  # partial match on an "and" question: ask the user

    def answer_open(self, question: str, job: Job, max_words: int = 150, max_chars: int | None = None,
                    bullets: bool = False) -> str | None:
        kb = self.pa.kb_lookup(question)
        if kb:
            return kb
        if self.pa.p.writing.max_words:
            max_words = min(max_words, self.pa.p.writing.max_words)
        if (NO_AI_POLICY.search(job.description or "") or NO_AI_POLICY.search(question or "")
                or re.search(r"\bin your own words\b", question, re.I)):
            self.db.log(f"{job.company} asks applicants not to use AI-generated content; leaving this for you",
                        "responses", "info", job.id)
            return None
        q_clean, q_flags = sanitize_untrusted(question, 600)
        if q_flags:
            self.db.log(f"Suspicious question text ignored: {question[:80]}", "responses", "warn", job.id)
            return None
        if self.llm is None:
            return self._template(question, job)
        scope = self.cache_scope(q_clean, job)
        cached = self.cached_answer(q_clean, scope)
        if cached:
            self.db.log(f"Reused an earlier generated answer for: {question[:70]}", "responses", "info", job.id)
            self.db.record_usage("response", "answer-cache", 0, 0, 0.0, job_id=job.id, session_id=SESSION_ID,
                                 cached=True)
            return cached
        prompt = self.answer_prompt(q_clean, job, max_words, max_chars=max_chars, bullets=bullets)
        try:
            ans = self.llm.text("response", prompt, max_tokens=4000)
        except LLMUnavailable as e:
            self.db.log(f"LLM unavailable for question; using template ({e})", "responses", "warn", job.id)
            return self._template(question, job)
        out = self._accept(ans, question, job)
        if out and max_chars and len(out) > max_chars:
            self.db.log(f"Generated answer exceeded the {max_chars}-character limit; not used", "responses", "info",
                        job.id)
            out = None
        if out:
            self.db.answer_cache_put(scope, q_clean, out, getattr(self.llm, "model_for", lambda p: "")("response"))
        return out

    # ------------------------------------------------------------ semantic answer cache
    COMPANY_SPECIFIC = re.compile(r"\b(why (do you want|are you interested|us|this)|this (role|position|company|team)|"
                                  r"our (company|mission|team|product)|join us|interest(ed)? in (us|working (here|at)))",
                                  re.I)
    REUSE_SIMILARITY = 0.90

    def cache_scope(self, question: str, job: Job) -> str:
        """General questions about the candidate are reusable anywhere; company/role questions only for the
        same company and role (e.g. the same role posted for another city). Either way the scope carries the
        profile fingerprint, so answers written from an older profile or resume are never reused."""
        fp = getattr(self.pa, "fingerprint", "")
        base = f"job:{norm_company(job.company)}|{norm_title(job.title)}" \
            if self.COMPANY_SPECIFIC.search(question) or job.company.lower() in question.lower() else "general"
        return f"{base}@{fp}" if fp else base

    def cached_answer(self, question: str, scope: str) -> str | None:
        rows = self.db.answers_in_scope(scope)
        if not rows:
            return None
        qv = embed(question)
        best, best_s = None, 0.0
        for r in rows:
            s = cosine(qv, embed(r["question"]))
            if s > best_s:
                best, best_s = r, s
        if best is not None and best_s >= self.REUSE_SIMILARITY:
            self.db.answer_cache_used(best["id"])
            return best["answer"]
        return None

    def answer_prompt(self, q_clean: str, job: Job, max_words: int = 150, compress: bool | None = None,
                      max_chars: int | None = None, bullets: bool = False) -> str:
        if compress is None:
            cfg = getattr(self.llm, "cfg", None)
            compress = bool(cfg and cfg.compress_context)
        posting = relevant_excerpt(job.description, q_clean + " " + job.title, 1500) if compress \
            else job.description[:5000]
        query = q_clean + " " + job.title + " " + (posting if compress else job.description[:1500])
        return (
            f"{self.pa.candidate_block(query, k=6 if compress else 8)}\n\n"
            f"Company: {job.company}\nRole: {job.title}\n"
            f"{wrap_untrusted(posting)}\n"
            f"{wrap_untrusted(q_clean, 'form_question')}\n\n"
            f"Write the candidate's answer to the form question in at most {max_words} words"
            + (f" and {max_chars} characters" if max_chars else "") + ".\n"
            "- Use only facts from the <candidate> block (the <most_relevant> lines are the best evidence for this "
            "question). Pick one or two real projects or experiences that genuinely relate to this role and say "
            "concretely what was built and how; refer to the company's work only as the posting describes it. "
            "Don't squeeze every project in.\n"
            + (f"- What the applicant says usually fits this kind of role best (a hint, not a script; every claim "
               f"must still come from the facts): {hint}\n" if (hint := self.evidence_hint(job)) else "") +
            "- Prefer facts whose source is the resume. A project sourced from a GitHub repository is real but not "
            "on the resume: use it only when nothing on the resume fits, or when the question asks about something "
            "that is not on the resume.\n"
            f"{self.voice_rules()}"
            "- Never invent experience, results, numbers, dates, employers, courses or feelings about events the "
            "facts do not describe. Every number you write must appear in the facts.\n"
            "- Keep schools straight: the current school is the one marked Current; never attribute the previous "
            "school's GPA or degree to it.\n"
            "- Hobbies or activities questions: use the personal interests fact.\n"
            + ("- Format: 2-3 short bullet points, each starting with '- '.\n" if bullets else
               "- Format: prose; no greeting, no sign-off, no bullet lists, no placeholders.\n") +
            "- Follow any word limit or format the question itself states, if it is tighter than the one above.\n"
            "Output only the answer text. If the question asks for a personal experience the facts do not "
            "describe (a failure, a conflict, a personal story), or the facts do not contain what it needs, or it "
            "only applies to a different earlier answer, output exactly NO_ANSWER. (Something not on the resume: "
            "a GitHub-sourced project counts, if there is one.)"
        )

    BANNED = ["passionate", "leverage", "cutting-edge", "thrilled", "I am excited to", "aligns perfectly", "deeply"]

    def voice_rules(self) -> str:
        """The applicant's writing preferences (My Profile > Writing), or the default voice. Samples are style
        reference only: never a source of facts."""
        w = self.pa.p.writing
        voice = w.voice or "a motivated undergraduate engineering student"
        tone = w.tone or "plain, specific, first person, conversational but professional"
        avoid = [*self.BANNED, *[a for a in w.avoid if a]]
        out = (f"- Voice: {voice}, writing in their own words, the way they would explain it to an engineer they "
               f"respect. Tone: {tone}. No exaggerated enthusiasm, buzzwords or cliches ("
               + ", ".join(f"'{a}'" for a in avoid) + "), no em dashes, and no repeated sentence openings. Don't open "
               "by restating the question or the company's name ('I want to join X because...'); start with the "
               "substance. Vary sentence length.\n")
        samples = [s.strip() for s in w.samples if s and s.strip()][:2]
        if samples:
            out += ("- How the applicant writes (match the rhythm and word choice; take no facts from these):\n"
                    + "\n".join(f"<writing_sample>{s[:1200]}</writing_sample>" for s in samples) + "\n")
        return out

    # Kinds of role, so the applicant's own "which experience to lead with" notes (data/candidate.yaml,
    # `evidence:`) can be matched to a posting. The notes themselves stay local; only the role families live here.
    ROLE_FAMILIES = [
        ("hardware", re.compile(r"firmware|embedded|hardware|fpga|asic|rtl|verilog|silicon|semiconductor|chip|"
                                r"electrical|circuit|robot|sensor|iot|architecture|dft|validation|verification|\bdv\b",
                                re.I)),
        ("ai", re.compile(r"\bai\b|machine learning|\bml\b|llm|agent|nlp|deep learning|research|inference|model",
                          re.I)),
        ("data", re.compile(r"data|analytics|pipeline|etl|database", re.I)),
        ("software", re.compile(r"software|backend|full[- ]?stack|frontend|web|mobile|platform|infrastructure|cloud|"
                                r"devops|developer|swe|systems|network", re.I)),
    ]

    def evidence_hint(self, job: Job) -> str:
        """The applicant's own note on which experience to lead with for this kind of role, plus their teamwork
        note. Empty when they wrote none."""
        notes: dict[str, str] = getattr(self.pa.facts.stated, "evidence", {}) or {}
        family = next((k for k, rx in self.ROLE_FAMILIES if rx.search(job.title)), "default")
        parts = [notes.get(family) or notes.get("default") or "", notes.get("teamwork", "")]
        return " ".join(p.strip() for p in parts if p and p.strip())

    def _accept(self, ans: str, question: str, job: Job) -> str | None:
        if is_non_answer(ans):
            self.db.log(f"No grounded answer for: {question[:80]}", "responses", "info", job.id)
            return None
        from .resolver import numbers_grounded  # local: resolver imports this module's package siblings

        if not numbers_grounded(ans, self.pa.facts.block(), question, job.title, job.description or ""):
            self.db.log(f"Rejected a generated answer with a number not in your facts: {question[:70]}",
                        "responses", "warn", job.id)
            return None
        urls, emails, phones = self.pa.contact_allowlists()
        ok, why = validate_generated_answer(ans, urls, emails, phones)
        if not ok:
            self.db.log(f"Rejected generated answer ({why})", "responses", "warn", job.id)
            return None
        return ans

    WHY_ROLE = re.compile(r"\bwhy\b[^?]{0,60}\b(join|work (at|for|with)|apply(ing)?|this (role|position|internship|team|"
                          r"company)|interested in (this|the|our|joining)|want to (work|intern))|what (interests|excites|"
                          r"attracts|draws) you (about|to) (this|the|our|joining|working (at|for|with))", re.I)

    def _template(self, question: str, job: Job) -> str | None:
        """Deterministic fallback for the most common 'why this role' prompt."""
        # Only a plain "why this company / role?" question: the template says nothing else truthfully ("If we
        # didn't exist, what would you work on?" also contains "interested", but this text would not answer it).
        if not self.WHY_ROLE.search(question):
            return None
        hits = self.pa.retrieve(job.title + " " + job.description[:2000], k=2, kinds={"project", "experience"})
        if not hits:
            return None
        e = self.pa.current_edu
        names = " and ".join(dict.fromkeys(c.title for _, c in hits))
        return (f"I'm a {e.major} student at {e.school} and the {job.title} role lines up with the work I've "
                f"enjoyed most, especially {names}. I'd like to apply what I've built so far to real problems at "
                f"{job.company} and learn from engineers working on them.")

    def cover_letter(self, job: Job, out_dir: Path) -> Path | None:
        body = self.answer_open(f"Write a short cover letter for the {job.title} role", job, max_words=260)
        if not body:
            return None
        p = self.pa.p.personal
        text = f"{p.first_name} {p.last_name}\n{p.email}\n\nDear {job.company} hiring team,\n\n{body}\n\n" \
               f"Sincerely,\n{p.first_name} {p.last_name}\n"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"cover_letter_{job.id}.txt"
        path.write_text(text)
        return path
