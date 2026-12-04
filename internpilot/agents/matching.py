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

from pydantic import BaseModel, Field

from ..config import Settings
from ..db import Database
from ..embeddings import SYNONYMS, similarity
from ..llm import LLMUnavailable
from ..models import Job, JobStatus, norm_company, norm_title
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
}
NON_ENGINEERING = re.compile(
    r"\b(marketing|gtm|go-to-market|sales|account (manager|executive)|recruit(ing|er)|human resources|\bhr\b|"
    r"finance(?! ai)|accounting|legal|paralegal|communications|social media|content (writer|creator)|"
    r"graphic design|ux design(er)?|product design(er)?|business development|operations analyst|"
    r"competitive intelligence|customer success|support specialist|operations|strategy|strategic|people|growth|"
    r"product manag\w*|program manag\w*|project manag\w*|talent|business analyst|community)\b", re.I)
# Engineering disciplines outside the candidate's targets (still engineering, so not rejected).
OFF_TARGET = re.compile(r"\b(mechanical|thermal|industrial|civil|chemical|manufacturing|process engineer|materials|"
                        r"supply chain|facilities|quality|reliability|structural|propulsion|optical|packaging|"
                        r"test technician|lab technician|environmental|biomedical)\b", re.I)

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

    # ------------------------------------------------------------ public
    def score_pending(self, limit: int = 1000) -> dict:
        counts: dict[str, int] = {}
        for job in self.db.list_jobs(status=JobStatus.NEW.value, order="discovered_at DESC", limit=limit):
            res = self.score(job)
            self.apply_result(job, res)
            counts[job.status.value] = counts.get(job.status.value, 0) + 1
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
        for job in self.db.list_jobs(status=[s.value for s in self.QUEUED], limit=5000):
            out["rechecked"] += 1
            res = self.score(job, use_llm=False)
            if res.rejected:
                job.status = JobStatus.REJECTED
                job.explanation = "REJECTED: " + "; ".join(res.rejections) + " | " + (job.explanation or "")
                self.db.save_job(job)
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
        elif job.score >= m.auto_apply_threshold:
            job.status = JobStatus.QUEUED_AUTO
        elif job.score >= m.review_threshold:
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
            "experience": self._experience(text, reasons),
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
        res = ScoreResult(total, b, reasons, rejections)

        use_llm = self.s.matching.use_llm if use_llm is None else use_llm
        m = self.s.matching
        if (use_llm and self.llm is not None and not res.rejected and m.llm_band_low <= total <= m.llm_band_high
                and len(job.description) > 200):
            self._llm_review(job, res)
        return res

    # ------------------------------------------------------------ components
    def _skills(self, text: str, reasons: list[str]) -> float:
        w = WEIGHTS["skills"]
        req = _skills_in(text) - FUNDAMENTALS
        sem = similarity(text, self._skill_text)
        sem_scaled = max(0.0, min(1.0, (sem - 0.02) / 0.20))
        if req:
            have = req & self._profile_skills
            # Postings list many nice-to-haves: covering ~60% of named skills counts as full coverage.
            overlap = min(1.0, len(have) / max(1.0, 0.6 * len(req)))
            if have:
                reasons.append("skills match: " + ", ".join(sorted(have)[:8]))
            missing = sorted(req - self._profile_skills)
            if missing:
                reasons.append("not on resume: " + ", ".join(missing[:6]))
            return w * (0.7 * overlap + 0.3 * sem_scaled)
        return w * (0.5 + 0.5 * sem_scaled) * 0.8  # thin posting: neutral-ish

    def _experience(self, text: str, reasons: list[str]) -> float:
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
        base = 0.35  # has real SWE internship + shipped projects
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
                             r"\b(ph\.?d|doctoral|doctorate|master'?s|m\.s\.)", line) or \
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
            m = re.search(r"graduat\w*[^.]{0,80}?between\s+(\w+\s+)?(20\d\d)\s+(and|-|–|to)\s+(\w+\s+)?(20\d\d)", t)
            if m:
                lo, hi = int(m.group(2)), int(m.group(5))
                if not lo <= gy <= hi:
                    rejections.append(f"graduation window {lo}-{hi} excludes {gy}")
            else:
                yrs = [int(y) for y in re.findall(r"graduat\w*[^.]{0,60}?\b(20\d\d)\b", t)]
                if yrs and max(yrs) < gy - 1:
                    score -= 8
                    reasons.append(f"prefers {max(yrs)} grads (you: {gy})")
        standing = self.pa.class_standing()
        if re.search(r"rising seniors?|final[- ]year|junior or senior|seniors? only|senior standing", t):
            if standing in {"freshman", "sophomore"}:
                score -= 7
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
        if OFF_TARGET.search(job.title) and not re.search(r"software|firmware|embedded|\bai\b|machine learning|"
                                                          r"automation|data|electrical|computer", job.title, re.I):
            reasons.append("engineering field outside your targets")
            return w * 0.1
        body = f" {text.lower()} "
        prefs = self.s.targets.interests
        best = 0.0
        hit = None
        for i, cat in enumerate(prefs):
            kws = INTEREST_KEYWORDS.get(cat, [cat.replace("_", " ")])
            in_title = any(k in title for k in kws)
            in_body = sum(body.count(k) for k in kws)
            if not in_title and in_body < 2:
                continue
            rank_w = 1.0 if i < 4 else 0.85 if i < 8 else 0.7
            strength = 1.0 if in_title else 0.75
            if rank_w * strength > best:
                best, hit = rank_w * strength, cat
        if hit is None:
            reasons.append("outside target interests")
            return w * 0.2
        reasons.append(f"interest: {hit}")
        return w * best

    def _location(self, job: Job, reasons: list[str], rejections: list[str]) -> float:
        w = WEIGHTS["location"]
        loc = (job.location or "").strip()
        low = loc.lower()
        if "US" in self.s.targets.countries_allowed and loc and NON_US.search(low) and not US_RX.search(loc):
            rejections.append(f"outside the US ({loc})")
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
    def _llm_review(self, job: Job, res: ScoreResult) -> None:
        prompt = (
            f"{self.pa.candidate_block(job.title + ' ' + job.description[:3000])}\n\n"
            f"Role: {job.title} at {job.company} ({job.location})\n"
            f"{wrap_untrusted(job.description[:9000])}\n\n"
            f"A rules engine scored this internship {res.score:.0f}/100 for the candidate "
            f"(breakdown: {res.breakdown}). Check (1) whether the candidate fails any MANDATORY requirement "
            "stated in the posting (degree level, graduation date, class year, citizenship, clearance, location, "
            "term); preferred qualifications are not mandatory. (2) Suggest an adjustment between -10 and +10 if "
            "the rules engine clearly over- or under-rates technical fit. Write the rationale in third person "
            "('the candidate'), one or two sentences."
        )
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
