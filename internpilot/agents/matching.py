"""Matching Agent: scores every posting 0-100 against the candidate.

Rubric (weights configurable in code, documented in README):
  skills 30 | projects & experience 25 | education & eligibility 20 |
  career interests 15 | location 5 | recency 5

Deterministic scoring runs first and is fully explainable. Mandatory
eligibility failures (degree level, graduation window, term, country,
clearance, non-internship roles) reject outright. An optional LLM review only
runs for borderline scores, can adjust by at most +/- max_llm_adjust, and can
flag a hard eligibility problem the rules missed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
from pydantic import BaseModel, Field

from ..config import Settings
from ..db import Database
from ..embeddings import SemanticEmbedder, get_embedder, similarity
from ..llm import CURRENT_JOB, LLMUnavailable
from ..models import Job, JobStatus, norm_company, norm_title
from ..rag.compress import requirements_excerpt
from ..security import wrap_untrusted
from .profile import ProfileAgent

WEIGHTS = {"skills": 30, "experience": 25, "education": 20, "interests": 15, "location": 5, "recency": 5}

# Vocabulary of technical skills recognised in postings.
SKILL_VOCAB = sorted({
    "python", "java", "c", "c++", "c#", "go", "golang", "rust", "javascript", "typescript", "kotlin", "swift",
    "scala", "ruby", "php", "matlab", "r", "sql", "bash", "verilog", "systemverilog", "vhdl", "html", "css",
    "react", "react native", "node", "node.js", "angular", "vue", "next.js", "fastapi", "flask", "django",
    "spring", "graphql", "rest", "grpc", "kafka", "spark", "hadoop", "airflow", "docker", "kubernetes",
    "terraform", "aws", "gcp", "azure", "linux", "git", "ci/cd", "postgresql", "mysql", "sqlite", "mongodb",
    "redis", "pytorch", "tensorflow", "jax", "scikit-learn", "pandas", "numpy", "opencv", "cuda", "llm", "llms",
    "rag", "langchain", "nlp", "computer vision", "reinforcement learning", "machine learning", "deep learning",
    "embedded", "firmware", "rtos", "freertos", "microcontroller", "arm", "risc-v", "fpga", "asic", "rtl",
    "i2c", "spi", "uart", "can bus", "gpio", "pcb", "raspberry pi", "arduino", "ros", "ros2", "slam", "robotics",
    "distributed systems", "operating systems", "networking", "tcp/ip", "compilers", "llvm", "mlir",
    "data structures", "algorithms", "object-oriented", "unix", "ssh", "ios", "android", "agents", "mcp",
})
_SKILL_RX = {s: re.compile(r"(?<![a-z0-9+#])" + re.escape(s) + r"(?![a-z0-9+#])", re.I) for s in SKILL_VOCAB}
# Coursework-level fundamentals every CS/CE student is assumed to have: never "missing".
FUNDAMENTALS = {"data structures", "algorithms", "object-oriented", "git"}
# Evidence of one skill implies another (TypeScript -> JavaScript, FastAPI -> REST, ...).
IMPLIES = {"typescript": {"javascript"}, "c++": {"c"}, "react native": {"react"}, "fastapi": {"rest"},
           "claude api": {"llm"}, "llm agents": {"llm", "agents"}, "rag pipelines": {"rag"},
           "raspberry pi": {"embedded", "linux"}, "esp32": {"embedded", "microcontroller"},
           "atmega328p": {"embedded", "microcontroller"}, "verilog": {"rtl"}, "fpga": {"rtl"},
           "sqlite": {"sql"}, "ssh": {"linux"}}
_CANON = {"golang": "go", "llms": "llm", "node.js": "node", "ros2": "ros", "postgresql": "sql", "mysql": "sql",
          "sqlite": "sql", "deep learning": "machine learning", "unix": "linux", "freertos": "rtos"}

INTEREST_KEYWORDS: dict[str, list[str]] = {
    "swe": ["software engineer", "software development", "software developer", "sde", "swe", "full stack",
            "full-stack", "developer", "programming", "application development", "software"],
    "ai_ml": ["machine learning", "artificial intelligence", " ai ", "ai engineer", "ai/ml", "ml engineer",
              "llm", "deep learning", "agentic", "genai", "generative ai", "applied ai", "inference",
              "computer vision", "nlp", "data science"],
    "embedded": ["embedded", "microcontroller", "rtos", "bare metal", "bare-metal", "device driver"],
    "firmware": ["firmware", "bios", "bootloader", "uefi"],
    "computer_engineering": ["computer engineering", "hardware/software", "hardware-software", "co-design"],
    "hardware": ["hardware", "fpga", "asic", "rtl", "verilog", "pcb", "circuit", "electrical engineering"],
    "robotics": ["robot", "robotics", "autonomy", "autonomous", "perception", "ros", "slam", "drone"],
    "semiconductor": ["semiconductor", "silicon", "chip", "soc", "wafer", "memory", "storage systems", "dram", "nand"],
    "systems": ["systems engineer", "systems software", "operating system", "kernel", "distributed systems",
                "infrastructure", "hpc", "performance engineer", "networking", "devops", "platform"],
    "backend": ["backend", "back-end", "back end", "api", "server", "microservice", "database"],
    "frontend": ["frontend", "front-end", "front end", "ui engineer", "web developer"],
    "mobile": ["ios", "android", "mobile"],
    "data": ["data engineer", "data engineering", "analytics", "etl", "data platform"],
    "security": ["security", "cyber", "infosec"],
    "cloud": ["cloud", "aws", "gcp", "azure", "kubernetes", "serverless"],
    "infrastructure": ["infrastructure", "site reliability", " sre ", "devops", "platform engineer", "hpc",
                       "production engineering"],
    "test_validation": ["validation", "verification", "test engineer", "testing engineer", "hardware test",
                        "test automation", "qa engineer", "quality assurance engineer", "bring-up", "bringup"],
    "networking": ["networking", "network engineer", "network software", "tcp/ip", "routing", "switching"],
    "fpga": ["fpga", "rtl", "verilog", "vhdl", "systemverilog", "hls"],
    "computer_architecture": ["computer architecture", "microarchitecture", "cpu", "gpu", "accelerator",
                              "compiler", "performance modeling", "soc architecture"],
    "research": ["research", "r&d", "research and development"],
    "ai_automation": ["automation", "agentic", "ai agent", "llm agent", "workflow automation"],
    "electrical": ["electrical engineer", "electrical engineering", "electronics", "power electronics", "controls",
                   "avionics", "signal integrity", "analog", "mixed-signal"],
    "full_stack": ["full stack", "full-stack", "frontend", "front-end", "web application"],
}
TECH_TITLE = re.compile(r"engineer|developer|software|hardware|firmware|embedded|robotic|\bai\b|machine learning|\bml\b|"
                        r"scientist|research|computer|electrical|electronics|cloud|devops|\bsre\b|infrastructure|"
                        r"network|fpga|asic|silicon|semiconductor|\btest|validation|verification|technical|"
                        r"technology|systems|programmer|coding|avionics|architect|inference|\bdft\b|\bdv\b|memory|"
                        r"performance|layout|photonic|automation|\bit\b|security|tool(s|ing)\b|\bllm|\bhbm\b|chip|"
                        r"\bsoc\b|\bgpu|\bcpu|\brf\b|analog|digital|mission|machine|autonomy|quantum|optic", re.I)
# Business-side titles, unless they also say engineer/developer ("Data Analyst" vs "Data Engineer").
BUSINESS_TITLE = re.compile(r"\b(analyst|strategist|associate|coordinator|specialist|consultant|operations?)\b", re.I)
# Headers that open a posting's preferred / required qualification sections.
PREFERRED_HDR = re.compile(r"^\W*(preferred|desired|bonus|nice[- ]to[- ]have|pluses|a plus|extra credit|"
                           r"what would make you stand out|ideal(ly)?|great to have)", re.I)
REQUIRED_HDR = re.compile(r"^\W*(minimum|basic|required|requirements|qualifications|what you('ll)? (need|bring)|"
                          r"you (have|should have|must have)|must[- ]haves?|who you are)", re.I)
DUTIES_HDR = re.compile(r"^\W*(what you('ll| will) do|responsibilities|about (the|this) (role|team|job)|the role|"
                        r"benefits|compensation|about us|who we are|our team)", re.I)
PREFERRED_LINE = re.compile(r"\b(preferred|a plus|nice to have|bonus|is a plus|are a plus|ideally|desired)\b", re.I)


def split_requirements(text: str) -> tuple[str, str]:
    """(required text, preferred text). When the posting has qualification headers, only lines under a
    "Required / Minimum / Basic qualifications" header are required and lines under "Preferred / Nice to have"
    are preferred; the company intro and duties are neither (an intro's "computer vision, sensor fusion" is not
    a requirement). Without headers, everything except lines saying "preferred" / "a plus" counts as required.
    A student is not expected to hold preferred qualifications, so only the required part drives the score."""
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
NON_ENGINEERING = re.compile(
    r"\b(marketing|gtm|go-to-market|sales|account (manager|executive)|recruit(ing|er)|human resources|\bhr\b|"
    r"finance(?! ai)|accounting|legal|paralegal|communications|social media|content (writer|creator)|"
    r"graphic design|ux design(er)?|product design(er)?|business development|operations analyst|"
    r"competitive intelligence|customer success|support specialist|operations|strategy|strategic|people|growth|"
    r"product manag\w*|program manag\w*|project manag\w*|talent|business analyst|community)\b", re.I)
# Engineering disciplines outside the candidate's targets (still engineering, so not rejected).
OFF_FIELD_REASON = "engineering field outside your targets"
OFF_TARGET = re.compile(r"\b(mechanical|thermal|industrial|civil|chemical|manufacturing|process engineer|materials|"
                        r"supply chain|facilities|quality|reliability|structural|propulsion|optical|packaging|"
                        r"test technician|lab technician|environmental|biomedical|welding|logistics|inventory|"
                        r"tooling|structures|aerospace structures|hvac|construction|sourcing|procurement)\b", re.I)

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

# Career sites' standardized locations end in an ISO country code ("Tampere, Pirkanmaa, FI"); state codes are US.
COUNTRY_CODE_TAIL = re.compile(r",\s*([A-Z]{2})\s*$")


def foreign_country_code(loc: str) -> bool:
    """True when every listed place ends in a two-letter code that is neither US nor a US state."""
    parts = [p.strip() for p in re.split(r"[;|]", loc) if p.strip()]
    codes = [COUNTRY_CODE_TAIL.search(p) for p in parts]
    return bool(parts) and all(m and m.group(1) != "US" and m.group(1) not in US_CODES.split("|") for m in codes)


TITLE_PLACE = re.compile(r"(?:\s[-–—|]\s*|\()\s*([^-–—|()]+?)\s*\)?\s*$")  # last " - X" or "(X)" of a title

HUBS = ["atlanta", "san francisco", "san jose", "santa clara", "sunnyvale", "mountain view", "palo alto",
        "menlo park", "cupertino", "redwood city", "san mateo", "milpitas", "fremont", "oakland", "berkeley",
        "seattle", "redmond", "bellevue", "new york", "brooklyn", "boston", "cambridge", "austin", "los angeles",
        "san diego", "chicago", "denver", "boulder", "pittsburgh", "washington", "arlington", "raleigh", "durham"]

TERM_RX = {
    "summer": re.compile(r"\bsummer\b", re.I),
    "fall": re.compile(r"\b(fall|autumn)\b", re.I),
    "spring": re.compile(r"\bspring\b", re.I),
    "winter": re.compile(r"\bwinter\b", re.I),
    "year_long": re.compile(r"\b(full[- ]year|year[- ]long|12[- ]month|6[- ]month co-?op|year at)\b", re.I),
    "jan_jun": re.compile(r"\b(jan(uary)?\s*[-–]\s*june?|january through june|january co-?op|jan(uary)? 20\d\d co-?op|"
                          r"co-?op\b.{0,25}\bjan(uary)?)\b", re.I),
}


@dataclass
class ScoreResult:
    score: float
    breakdown: dict[str, float]
    reasons: list[str] = field(default_factory=list)
    rejections: list[str] = field(default_factory=list)
    llm_note: str = ""

    @property
    def rejected(self) -> bool:
        return bool(self.rejections)


class LLMReview(BaseModel):
    eligible: bool = Field(description="False only if the candidate clearly fails a MANDATORY requirement")
    eligibility_issues: list[str] = Field(description="Mandatory requirements the candidate fails, if any")
    adjustment: int = Field(description="Score adjustment between -10 and 10")
    rationale: str = Field(description="One or two sentences explaining fit")


def _skills_in(text: str) -> set[str]:
    found = set()
    for s, rx in _SKILL_RX.items():
        if rx.search(text):
            found.add(_CANON.get(s, s))
    # single-letter "c" and "r" are too ambiguous unless written as a list item
    for amb in ("c", "r"):
        if amb in found and not re.search(
                rf"(?:^|[,(/:;]\s*|\b(?:in|and|or|with)\s+){amb}(?=\s*[,)/;.]|\s+(?:and|or)\b|\s*$)", text, re.I):
            found.discard(amb)
    return found


class MatchingAgent:
    def __init__(self, settings: Settings, db: Database, profile: ProfileAgent, llm=None):
        self.s = settings
        self.db = db
        self.pa = profile
        self.llm = llm
        # Skills evidenced anywhere in the verified profile (skill list, projects, experience).
        evidence = " ".join(sorted(profile.skills_flat())) + " " + " ".join(c.text for c in profile.chunks)
        have = {_CANON.get(x, x) for x in profile.skills_flat()} | _skills_in(evidence)
        for k, implied in IMPLIES.items():
            if k in have or k in profile.skills_flat():
                have |= implied
        self._profile_skills = have
        self._skill_text = " ".join(sorted(profile.skills_flat()))
        # Stage 2: semantic similarity between postings and verified experience/projects.
        self.embedder = get_embedder(settings.matching.embedder, db)
        self.semantic = isinstance(self.embedder, SemanticEmbedder)
        self._exp_chunks = [c for c in profile.chunks if c.kind in {"experience", "project"}]
        self._P: np.ndarray | None = None  # profile chunk matrix (semantic), built lazily
        self._job_vecs: dict[str, np.ndarray] = {}
        self._vectors_on = True  # off during the quick (rules-only) pass of score_pending

    # ------------------------------------------------------------ semantic stage
    @staticmethod
    def job_text(job: Job) -> str:
        # The title and the opening of the description (the role summary and first requirements) carry the
        # signal; the full text costs ~2x to embed for little gain at discovery's volume.
        return f"{job.title}\n{job.description[:1200]}"

    def _profile_matrix(self) -> np.ndarray:
        if self._P is None:
            self._P = self.embedder.embed_many([c.text for c in self._exp_chunks])
        return self._P

    def prepare(self, jobs: list[Job]) -> None:
        """Embed a batch of postings in one vectorized pass (cached by content hash)."""
        if not self.semantic or not jobs:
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
    def score_pending(self, limit: int = 5000, jobs: list[Job] | None = None) -> dict:
        """Score new postings in three stages, cheapest first:
        1. rules only, for every posting (no model, no cost): clear rejections and clearly weak fits are final;
        2. the semantic stage for the rest (a local model; vectors cached by content);
        3. the AI review for at most `llm_reviews_per_pass` of those, best first; the others keep the stage-2 score.
        Unchanged postings are never rescored: only status NEW is pending (discovery resets it on real changes)."""
        m = self.s.matching
        counts: dict[str, int] = {}
        # `jobs`: re-score these in place after a profile change (they keep their status until the new score lands).
        pending = jobs if jobs is not None else self.db.list_jobs(status=JobStatus.NEW.value, order="discovered_at DESC",
                                                                  limit=limit)
        if not pending:
            return counts
        floor = m.review_threshold - m.quick_margin
        close: list[Job] = []
        self._vectors_on = False
        try:
            for job in pending:
                res = self.score(job, use_llm=False)
                if res.rejected or res.score < floor:
                    res.reasons.append("quick check: rules only")
                    self.apply_result(job, res)
                    counts[job.status.value] = counts.get(job.status.value, 0) + 1
                else:
                    close.append(job)
        finally:
            self._vectors_on = True
        self.prepare(close)
        scored = [(job, self.score(job, use_llm=False)) for job in close]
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
            self.apply_result(job, res)
            counts[job.status.value] = counts.get(job.status.value, 0) + 1
        self.release()
        if counts:
            self.db.log(f"Scored {sum(counts.values())} postings: {counts}", "matching", data=counts)
        merged = self.collapse_location_siblings()
        if merged:
            counts["same_role_other_city"] = merged
        return counts

    def recheck_queued(self) -> dict:
        """Re-run the eligibility rules on queued postings after the rules change.

        Scores (including any earlier LLM adjustment) are kept; a posting that now fails a mandatory
        requirement moves to REJECTED. Then same-role postings in other cities are merged.
        """
        out = {"rechecked": 0, "rejected": 0}
        # Jobs waiting on the user (answers / assist) are rechecked too: never ask questions for an ineligible role.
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
        out["same_role_other_city"] = self.collapse_location_siblings()
        self.db.log(f"Rechecked queue: {out}", "matching", data=out)
        return out

    LIVE = {JobStatus.SUBMITTED, JobStatus.APPLYING, JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_INPUT}
    QUEUED = {JobStatus.QUEUED_AUTO, JobStatus.QUEUED_REVIEW}

    def collapse_location_siblings(self) -> int:
        """One application per role: the same company + title posted for several cities is applied to once.

        The kept posting is one already in flight, otherwise the best score (ties go to a preferred city).
        The others become duplicates of it, so the candidate never sends the same company the same role twice.
        """
        statuses = [s.value for s in self.LIVE | self.QUEUED]
        groups: dict[str, list[Job]] = {}
        for j in self.db.list_jobs(status=statuses, limit=5000):
            groups.setdefault(f"{norm_company(j.company)}|{norm_title(j.title)}", []).append(j)
        prefs = [p.lower() for p in self.s.targets.preferred_locations] or HUBS
        merged = 0
        for jobs in groups.values():
            if len(jobs) < 2:
                continue
            jobs.sort(key=lambda j: (j.status in self.LIVE, j.score or 0,
                                     any(p in (j.location or "").lower() for p in prefs)), reverse=True)
            keep = jobs[0]
            for j in jobs[1:]:
                if j.status not in self.QUEUED:
                    continue
                j.status = JobStatus.DUPLICATE
                j.duplicate_of = keep.id
                j.explanation = f"Same role as {keep.location or 'another posting'} (applying once). " + (j.explanation or "")
                self.db.save_job(j)
                merged += 1
        if merged:
            self.db.log(f"Merged {merged} postings of the same role in other cities", "matching")
        return merged

    def apply_result(self, job: Job, res: ScoreResult) -> None:
        m = self.s.matching
        job.score = round(res.score, 1)
        job.score_breakdown = {k: round(v, 1) for k, v in res.breakdown.items()}
        job.explanation = self.explain(res)
        if res.rejected:
            job.status = JobStatus.REJECTED
        elif m.auto_queue and job.score >= m.auto_apply_threshold:
            job.status = JobStatus.QUEUED_AUTO
            if job.score >= m.priority_threshold:
                job.explanation = "PRIORITY | " + job.explanation
        elif job.score >= m.review_threshold:
            if job.score >= m.priority_threshold:
                job.explanation = "PRIORITY | " + job.explanation
            job.status = JobStatus.QUEUED_REVIEW
        else:
            job.status = JobStatus.SKIPPED
        self.db.save_job(job)

    @staticmethod
    def explain(res: ScoreResult) -> str:
        parts = []
        if res.rejections:
            parts.append("REJECTED: " + "; ".join(res.rejections))
        parts.append(", ".join(f"{k} {v:.0f}/{WEIGHTS[k]}" for k, v in res.breakdown.items()))
        if res.reasons:
            parts.append("; ".join(res.reasons))
        if res.llm_note:
            parts.append("LLM: " + res.llm_note)
        return " | ".join(parts)

    def score(self, job: Job, use_llm: bool | None = None) -> ScoreResult:
        text = f"{job.title}\n{job.description}"
        reasons: list[str] = []
        rejections: list[str] = []
        b = {
            "skills": self._skills(text, reasons),
            "experience": self._experience(text, reasons, job),
            "education": self._education(job, text, reasons, rejections),
            "interests": self._interests(job, text, reasons, rejections),
            "location": self._location(job, reasons, rejections),
            "recency": self._recency(job),
        }
        self._term_and_company(job, rejections, reasons)
        if len(job.description) < 300:
            # Too little text to judge fit confidently: pull fit components toward neutral.
            for k in ("skills", "experience"):
                b[k] *= 0.8
            reasons.append("thin posting: fit estimated conservatively")
        total = sum(b.values())
        engineerish = re.search(r"engineer|developer|scientist|programmer", job.title, re.I)
        non_technical = (not TECH_TITLE.search(job.title)
                         or bool(re.search(r"user experience|\bux\b", job.title, re.I))
                         or bool(BUSINESS_TITLE.search(job.title) and not engineerish))
        if non_technical and "non-engineering role" not in rejections:
            reasons.append("not an engineering or technical title")
        if OFF_FIELD_REASON in reasons or non_technical:
            # Mechanical, thermal, manufacturing..., or not an engineering title at all (analyst, strategist):
            # not rejected (you can still find and choose it), but never above the review line on its own.
            total = min(total, self.s.matching.review_threshold - 1)
        res = ScoreResult(total, b, reasons, rejections)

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
    def _skills(self, text: str, reasons: list[str]) -> float:
        w = WEIGHTS["skills"]
        req_text, pref_text = split_requirements(text)
        req = _skills_in(req_text) - FUNDAMENTALS
        pref = _skills_in(pref_text) - FUNDAMENTALS - req
        sem = similarity(text, self._skill_text)
        sem_scaled = max(0.0, min(1.0, (sem - 0.02) / 0.20))
        have_pref = pref & self._profile_skills
        # Preferred qualifications only ever add: a student is not expected to have them.
        bonus = 0.15 * len(have_pref) / len(pref) if pref else 0.0
        if have_pref:
            reasons.append("preferred skills you have: " + ", ".join(sorted(have_pref)[:6]))
        if req:
            have = req & self._profile_skills
            # Postings list many nice-to-haves: covering ~60% of named skills counts as full coverage.
            overlap = min(1.0, len(have) / max(1.0, 0.6 * len(req)))
            if have:
                reasons.append("skills match: " + ", ".join(sorted(have)[:8]))
            missing = sorted(req - self._profile_skills)
            if missing:
                reasons.append("not on resume: " + ", ".join(missing[:6]))
            return w * min(1.0, 0.7 * overlap + 0.3 * sem_scaled + bonus)
        # No required skills named (or only preferred ones): judge on overall similarity, never on gaps.
        return w * min(1.0, (0.55 + 0.45 * sem_scaled) * 0.85 + bonus)

    def _experience(self, text: str, reasons: list[str], job: Job | None = None) -> float:
        base = 0.35  # has real SWE internship + shipped projects
        if self.semantic and self._vectors_on and job is not None and self._exp_chunks:
            v = self._job_vecs.get(job.id)
            if v is None:
                v = self.embedder.embed(self.job_text(job))
            sims = self._profile_matrix() @ v
            top = np.sort(sims)[::-1][:3]
            sig = 0.6 * top[0] + 0.4 * top.mean()
            lo, hi = self._calibration()
            scaled = float(np.clip((sig - lo) / max(1e-6, hi - lo), 0.0, 1.0))
            reasons.append(f"closest experience: {self._exp_chunks[int(np.argmax(sims))].title}")
            return WEIGHTS["experience"] * (base + (1 - base) * scaled)
        hits = self.pa.retrieve(text, k=3, kinds={"experience", "project"})
        if not hits:
            return 0.0
        top = [s for s, _ in hits]
        sim = 0.6 * top[0] + 0.4 * (sum(top) / len(top))
        # Calibrated on the hashing embedder: unrelated postings ~0.0-0.06,
        # solid matches ~0.25-0.35, near-identical stacks 0.45+.
        scaled = max(0.0, min(1.0, (sim - 0.05) / 0.40))
        best = hits[0][1]
        reasons.append(f"closest experience: {best.title}")
        return WEIGHTS["experience"] * (base + (1 - base) * scaled)

    def _education(self, job: Job, text: str, reasons: list[str], rejections: list[str]) -> float:
        w = WEIGHTS["education"]
        score = float(w)
        t = text.lower()
        title = job.title.lower()
        profile_degree = self.pa.current_edu.degree.lower()
        is_ug = not re.search(r"master|phd|doctor", profile_degree)

        if is_ug and re.search(r"\bph\.?d\b|doctoral", title):
            rejections.append("PhD-only role")
        elif is_ug and re.search(r"\bmaster'?s?\b|\bms\b|\bmba\b", title):
            rejections.append("Master's-only role")
        elif is_ug and re.search(
                r"(currently (enrolled|pursuing) (in )?an? (ph\.?d|doctoral|master'?s)|must be (a )?(ph\.?d|master'?s)"
                r" (student|candidate)|ph\.?d\.? (students|candidates) only|open (only )?to (ph\.?d|graduate) students)", t):
            rejections.append("requires a graduate program")

        if re.search(r"\b(new grad|new college grad|recent grad(uate)?|university grad(uate)?|early career|"
                     r"entry[- ]level|graduate program)\b", title) and not re.search(r"intern|co-?op", title):
            rejections.append("full-time new-grad role, not an internship")

        if is_ug and not rejections:
            for line in re.split(r"[\n•]|(?<=[.;])\s", t):
                if re.search(r"\b(pursuing|enrolled in|working toward[s]?|candidate for|student in)\b[^.]{0,30}"
                             r"\b(ph\.?d|doctoral|doctorate|master'?s|m\.s\.|ms (degree|program)|m\.?eng)", line) or \
                        re.search(r"\b(ph\.?d|master'?s) students?\b(?! or)", line):
                    if not re.search(r"bachelor|undergrad|\bbs\b|b\.s\.|\bba\b|preferred|a plus|nice to have|"
                                     r"bonus|or equivalent|bs/ms|ms/phd", line):
                        rejections.append("requires a graduate program: " + line.strip()[:90])
                        break

        gy = self.pa.grad_year
        if gy:
            m_by = re.search(r"graduat\w*[^.]{0,80}?\b(by|before|no later than)\b[^.]{0,25}?\b(20\d\d)\b", t)
            if m_by and int(m_by.group(2)) < gy:
                rejections.append(f"must graduate by {m_by.group(2)} (you: {gy})")
            m_in = re.search(r"(must|should|need to|required to)\b[^.]{0,30}\bgraduat\w*\s+(in|during)\s+(\w+\s+)?(20\d\d)\b", t)
            if m_in and int(m_in.group(4)) != gy:
                rejections.append(f"must graduate in {m_in.group(4)} (you: {gy})")
            m = re.search(r"graduat\w*[^.]{0,80}?between\s+(\w+\s+)?(20\d\d)\s+(and|-|–|to)\s+(\w+\s+)?(20\d\d)", t)
            if m:
                lo, hi = int(m.group(2)), int(m.group(5))
                if not lo <= gy <= hi:
                    rejections.append(f"graduation window {lo}-{hi} excludes {gy}")
            else:
                yrs = [int(y) for y in re.findall(r"graduat\w*[^.]{0,60}?\b(20\d\d)\b", t)]
                if yrs and max(yrs) < gy - 1:
                    score -= 4  # a preference, not a requirement (requirements are rejections above)
                    reasons.append(f"prefers {max(yrs)} grads (you: {gy})")
        standing = self.pa.class_standing()
        if re.search(r"rising seniors?|final[- ]year|junior or senior|seniors? only|senior standing|"
                     r"final internship before graduat", t):
            if standing in {"freshman", "sophomore"}:
                score -= 4  # a preference, not a requirement
                reasons.append(f"prefers upperclassmen (you: {standing})")
        elif re.search(r"\b(freshm[ae]n|sophomores?|first[- ]year|second[- ]year)\b", t):
            reasons.append("open to underclassmen")

        majors_ok = re.search(r"computer|electrical|software|data science|math|physics|engineering|"
                              r"stem|technical (field|discipline)|related field", t)
        if re.search(r"\b(major|degree) in\b", t) and not majors_ok:
            score -= 6
            reasons.append("major mismatch")

        m = re.search(r"(?:minimum|min\.?|at least)\s+(?:a\s+)?(?:cumulative\s+)?gpa\s+(?:of\s+)?(?P<g>\d\.\d+)", t) or \
            re.search(r"gpa\s+of\s+(?P<g>\d\.\d+)\s+or\s+(?:higher|above|better)", t)
        if m:
            need = float(m.group("g"))
            gpas = [float(e.gpa) for e in self.pa.p.education if e.gpa and re.match(r"^\d\.\d+$", str(e.gpa))]
            if gpas and max(gpas) < need:
                rejections.append(f"GPA below required {need}")

        wa = self.pa.p.work_authorization
        if re.search(r"(active|current|existing)\s+(ts/sci|top secret|secret|security)\s+clearance\s+(is\s+)?required|"
                     r"must (currently )?(hold|possess|have) an? (active|current) (ts/sci|top secret|secret|security)"
                     r" clearance", t) and not wa.has_clearance:
            rejections.append("requires an active security clearance")
        if re.search(r"(u\.?s\.? citizenship (is )?required|must be a u\.?s\.? citizen)", t) and wa.us_citizen is False:
            rejections.append("requires US citizenship")
        if re.search(r"(no|not able to|unable to|will not|cannot) (offer |provide )?(visa )?sponsor", t) \
                and wa.needs_sponsorship:
            rejections.append("no visa sponsorship")
        return max(0.0, score)

    def _interests(self, job: Job, text: str, reasons: list[str], rejections: list[str]) -> float:
        w = WEIGHTS["interests"]
        title = f" {job.title.lower()} "
        if NON_ENGINEERING.search(job.title) and not re.search(r"engineer|developer|software", job.title, re.I):
            rejections.append("non-engineering role")
            return 0.0
        named_other = re.search(r"\b(mechanical|thermal|industrial|civil|chemical|structures?|propulsion)\b", job.title, re.I)
        if OFF_TARGET.search(job.title) and (named_other or not re.search(
                r"software|firmware|embedded|\bai\b|machine learning|automation|data|electrical|computer|\btest|"
                r"validation|verification|hardware|electronics", job.title, re.I)):
            reasons.append(OFF_FIELD_REASON)
            return w * 0.1
        body = f" {text.lower()} "
        prefs = self.s.targets.interests
        best = 0.0
        hit = None
        for cat in prefs:
            kws = INTEREST_KEYWORDS.get(cat, [cat.replace("_", " ")])
            in_title = any(k in title for k in kws)
            in_body = sum(body.count(k) for k in kws)
            if not in_title and in_body < 2:
                continue
            # Every listed interest counts fully: the list is a set of fields you want, not a ranking.
            rank_w = 1.0
            strength = 1.0 if in_title else 0.75
            if rank_w * strength > best:
                best, hit = rank_w * strength, cat
        if hit is None:
            # "General technology and engineering" is a stated interest: a technical title that matches no specific
            # field still scores as engineering. Anything else (analyst, logistics, library...) stays off-target.
            if TECH_TITLE.search(job.title):
                reasons.append("general engineering (no specific interest match)")
                return w * 0.5
            reasons.append("outside target interests")
            return w * 0.2
        reasons.append(f"interest: {hit}")
        return w * best

    def _location(self, job: Job, reasons: list[str], rejections: list[str]) -> float:
        w = WEIGHTS["location"]
        loc = (job.location or "").strip()
        low = loc.lower()
        if "US" in self.s.targets.countries_allowed and loc and (
                (NON_US.search(low) and not US_RX.search(loc)) or foreign_country_code(loc)):
            rejections.append(f"outside the US ({loc})")
            return 0.0
        # Some boards list a US office but put the real country in the title ("Internship - France").
        tail = TITLE_PLACE.search(job.title or "")
        if "US" in self.s.targets.countries_allowed and tail and NON_US.search(tail.group(1).lower()) \
                and not US_RX.search(tail.group(1)):
            rejections.append(f"based outside the US ({tail.group(1).strip()})")
            return 0.0
        prefs = [p.lower() for p in self.s.targets.preferred_locations] or HUBS
        if any(p in low for p in prefs):
            reasons.append(f"preferred location: {loc}")
            return float(w)
        if job.remote or "remote" in low:
            return w * 0.9
        if not loc or "no location" in low:
            return w * 0.6
        return w * 0.7

    def _recency(self, job: Job) -> float:
        w = WEIGHTS["recency"]
        if not job.posted_at:
            return w * 0.5
        days = (datetime.now(timezone.utc) - job.posted_at).days
        for limit, frac in ((3, 1.0), (7, 0.85), (14, 0.7), (30, 0.5), (60, 0.25)):
            if days <= limit:
                return w * frac
        return 0.0

    def _term_and_company(self, job: Job, rejections: list[str], reasons: list[str]) -> None:
        t = self.s.targets
        title = job.title
        terms_in_title = {k for k, rx in TERM_RX.items() if rx.search(title)}
        wanted = {x.lower() for x in t.terms}
        if terms_in_title and not (terms_in_title & wanted):
            rejections.append(f"term {', '.join(sorted(terms_in_title))} (want {', '.join(sorted(wanted))})")
        elif re.search(r"\bco-?op\b", title, re.I) and not terms_in_title and wanted == {"summer"}:
            # Co-ops run 4-8 months (often June-December), which overlaps the fall semester.
            rejections.append("co-op term (runs past summer)")
        elif not terms_in_title and job.season:
            # The title names no term, but the posting states one ("Fall 2026" in the description or the source).
            s_term, _, s_year = job.season.lower().partition(" ")
            if s_term in TERM_RX and s_term not in wanted:
                rejections.append(f"term {s_term} (want {', '.join(sorted(wanted))}; stated in the posting)")
            elif s_year.isdigit() and int(s_year) < t.target_year and s_term in wanted:
                rejections.append(f"past cycle ({s_year}; stated in the posting)")
        years = [int(y) for y in re.findall(r"\b(20\d\d)\b", title)]
        if years and t.target_year not in years and all(y < t.target_year for y in years):
            rejections.append(f"past cycle ({max(years)})")
        if re.search(r"\b(waterloo|asu|arizona state)\b", title, re.I) and \
                not re.search(r"waterloo|arizona state", self.pa.current_edu.school, re.I):
            rejections.append("restricted to another university's students")
        cn = job.company.lower()
        if any(x.lower() in cn for x in t.excluded_companies):
            rejections.append("excluded company")
        if any(x.lower() in cn for x in t.preferred_companies):
            reasons.append("preferred company")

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
            "term); preferred qualifications are not mandatory. (2) Suggest an adjustment between -10 and +10 if "
            "the rules engine clearly over- or under-rates technical fit. Write the rationale in third person "
            "('the candidate'), one or two sentences."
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
