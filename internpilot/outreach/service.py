"""Outreach end to end: pick companies, find their relevant recruiters, draft one message each, and keep the record.

Finding recruiters is web research (see research.py): Claude searches the open web, then plain code verifies every
person against the search results before they are shown, with a confidence label and the evidence. Hunter.io and
Brave Search stay optional extra sources. Research counts against both the daily research allowance and the shared AI budget.

The agent never sends anything. "Copy and open" hands the user the message and opens the recruiter's LinkedIn
profile (or a LinkedIn people search, or a pre-filled email) in their own browser, where they send it themselves;
"Sent" records it. Guards: one message per recruiter ever (also across rows for the same profile or email), at most
`per_company` recruiters per company, and at most `daily_cap` messages opened or sent per day.
"""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from ..db import Database
from ..logos import company_key
from ..models import JobStatus
from ..schema import jobs as jobs_table
from . import sources
from .rank import SUGGEST_AT, role_families, score_title
from .research import Research, Researcher
from .store import STATUSES, OutreachStore
from .writer import CHANNELS, Writer

# Companies you can pick: everything that passed matching (interested), plus where you applied.
INTERESTED = {s.value for s in (JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO, JobStatus.APPLYING,
                                JobStatus.RETRY_SCHEDULED, JobStatus.DRY_RUN_OK, JobStatus.NEEDS_INPUT,
                                JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_LOGIN, JobStatus.SUBMIT_UNCERTAIN,
                                JobStatus.FAILED, JobStatus.SUBMITTED)}
DEFAULTS = {"daily_cap": 10, "per_company": 2, "research_budget": 5}
LIMITS = {"daily_cap": (1, 25), "per_company": (1, 5), "research_budget": (1, 25)}
REUSE_DAYS = 14        # research younger than this is reused unless the user asks to look again
PARALLEL = 3           # companies researched at once
KEYS = {"hunter": ("HUNTER_API_KEY", "hunter_api_key"), "brave": ("BRAVE_SEARCH_API_KEY", "brave_search_api_key")}


class OutreachError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True, slots=True)
class JobBrief:
    """The five columns Outreach needs to group postings by company (not a full Job: no JSON decoding)."""
    id: str
    company: str
    title: str
    score: float | None
    status: JobStatus


class Outreach:
    def __init__(self, db: Database, profile, llm=None, keys=None, http=None):  # noqa: ANN001
        self.db = db
        self.store = OutreachStore(db)
        self.writer = Writer(profile, llm, db)
        self.keys = keys or _keychain
        self.http = http  # an httpx.Client for tests; None = a fresh client per call
        self.researcher = Researcher(llm, profile, search=self._search, search_ready=lambda: bool(self.keys("brave")))
        self._lock = threading.Lock()

    def _search(self, query: str) -> list[dict[str, str]]:
        key = self.keys("brave")
        if not key:
            raise sources.SourceError("Add a Brave Search key in Outreach to research with this AI provider")
        return sources.brave_results(query, key, self.http)

    # ------------------------------------------------------------------ settings and sources
    def settings(self) -> dict[str, Any]:
        raw = self.db.get_state("outreach_settings")
        out: dict[str, Any] = dict(DEFAULTS)
        if raw:
            out.update({k: v for k, v in json.loads(raw).items() if k in DEFAULTS})
        from .. import tenant

        for k, cap in tenant.caps().items():  # beta limits (multi-user gateway)
            if k.startswith("outreach.") and k[9:] in out and isinstance(out[k[9:]], int):
                out[k[9:]] = min(out[k[9:]], int(cap))
        out["automatic"] = self.automatic()
        out["sources"] = {name: bool(self.keys(name)) for name in KEYS}
        out["research"] = self.researcher.available()
        return out

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        cur = {k: v for k, v in self.settings().items() if k in DEFAULTS}
        for k, v in patch.items():
            if k in DEFAULTS:
                lo, hi = LIMITS[k]
                from .. import tenant

                hi = min(hi, int(tenant.caps().get(f"outreach.{k}", hi)))
                if not isinstance(v, int) or not lo <= v <= hi:
                    raise OutreachError(422, f"{k} must be a whole number from {lo} to {hi}")
                cur[k] = v
        if "automatic" in patch:
            self.db.set_state("auto_recruiters", "1" if patch["automatic"] is True else "0")
        self.db.set_state("outreach_settings", json.dumps(cur))
        return self.settings()

    def automatic(self) -> bool:
        default = "1" if os.getenv("INTERNPILOT_AUTO_RESEARCH") == "1" else "0"
        return self.db.get_state("auto_recruiters", default) == "1"

    def discover_submitted(self) -> None:
        """One employer per pass. Do not invoke optional paid sources, drafting or messaging."""
        if not self.automatic() or not self.researcher.available() or self.run_state().get("active"):
            return
        from .research import PURPOSE

        limit = self.settings()["research_budget"]
        if not (self.db.cost_today(PURPOSE) < limit
                and self.db.cost_today() < self.researcher.llm.cfg.daily_budget_usd):
            return
        known = {r["company_key"] for r in self.store.contacts() if r["linkedin_url"]}
        recent = {r["company_key"]: r["at"] for r in self.store.recent_research(REUSE_DAYS)}
        for job in self.db.list_jobs(status=JobStatus.SUBMITTED.value, limit=5000):
            key = company_key(job.company)
            if not key or key in known or len(job.company) > 120:
                continue
            if key in recent and (_age_days(recent[key]) < 1 or self.store.last_research(job.company)):
                continue
            with self._lock:
                if self.run_state().get("active") or not self.automatic():
                    return
                state = {"active": True, "automatic": True, "companies": [job.company], "done": 0,
                         "total": 1, "current": job.company, "results": [], "started": time.time()}
                self.db.set_state("outreach_run", json.dumps(state))
            try:
                self.researcher.allowance = float(limit)
                result = self.researcher.run(job.company, [job.title], True)
                summary = self.save_research(job.company, result)
                state["results"] = [{"company": job.company, "found": len(result.candidates),
                                     "kept": len(result.candidates), "research": summary,
                                     "notes": [result.notes] if result.notes else [],
                                     "links": sources.search_links(job.company, role_families([job.title]))}]
            finally:
                state.update(active=False, current=None, done=1, finished=time.time())
                self.db.set_state("outreach_run", json.dumps(state))
            return

    # ------------------------------------------------------------------ companies
    def _jobs_by_company(self) -> dict[str, list[JobBrief]]:
        """Postings you're interested in, by company: five columns, not full jobs. Measured 2026-12-20 on the beta
        server (2,665 postings): full jobs took 0.5 s per Outreach load on an idle CPU, most of it JSON decoding."""
        J = jobs_table.c
        rows = self.db._all(select(J.id, J.company, J.title, J.score, J.status)
                            .where(J.status.in_(sorted(INTERESTED))).order_by(J.score.desc(), J.id).limit(5000))
        by: dict[str, list[JobBrief]] = {}
        for r in rows:
            by.setdefault(r["company"], []).append(
                JobBrief(r["id"], r["company"], r["title"] or "", r["score"], JobStatus(r["status"])))
        return by

    @staticmethod
    def _pick_job(jobs: list[JobBrief]) -> tuple[JobBrief | None, bool]:
        applied = [j for j in jobs if j.status == JobStatus.SUBMITTED]
        pool = applied or jobs
        best = max(pool, key=lambda j: j.score or 0) if pool else None
        return best, bool(applied)

    def companies(self) -> list[dict[str, Any]]:
        counts = self.store.counts_by_company()
        out: list[dict[str, Any]] = []
        for company, jobs in self._jobs_by_company().items():
            job, applied = self._pick_job(jobs)
            c = counts.get(company_key(company), {"contacts": 0, "drafts": 0, "sent": 0})
            out.append({"company": company, "applied": applied, "jobs": len(jobs),
                        "job": {"id": job.id, "title": job.title, "score": job.score, "status": job.status.value}
                        if job else None, **c})
        out.sort(key=lambda r: (not r["applied"], -float((r["job"] or {}).get("score") or 0), str(r["company"]).lower()))
        return out

    # ------------------------------------------------------------------ finding recruiters
    def research(self, company: str, refresh: bool = False) -> Research | None:
        """Web research for one company (network only, safe to run in parallel). None = reuse or unavailable."""
        if not self.researcher.available():
            return None
        if not refresh:
            last = self.store.last_research(company)
            if last and _age_days(last["started_at"]) < REUSE_DAYS:
                return None
        jobs = self._jobs_by_company().get(company, [])
        _, applied = self._pick_job(jobs)
        self.researcher.allowance = float(self.settings()["research_budget"])
        return self.researcher.run(company, [j.title for j in jobs], applied)

    def save_research(self, company: str, r: Research) -> dict[str, Any]:
        candidates = len(r.candidates) + len(r.dropped)
        self.store.record_research(company, r, candidates)
        for c in r.candidates:
            corroboration = next((e["url"] for e in c.evidence if e["url"] != c.linkedin_url), None)
            self.store.upsert_contact(
                company, c.name, c.title, "research", max(1, min(100, c.rank)), c.reason, c.linkedin_url, None,
                corroboration or c.linkedin_url,
                research={"confidence": c.confidence, "headline": c.headline, "location": c.location,
                          "focus": c.focus, "doubts": c.doubts, "checks": c.checks, "evidence": c.evidence})
        level = "info" if r.status == "ok" else "warn"
        self.db.log(f"Outreach: researched {company}: {len(r.candidates)} verified of {candidates} found, "
                    f"{r.searches} searches, ${r.cost_usd:.2f}, {r.seconds:.0f}s"
                    + (f" ({r.status}: {r.notes})" if r.status != "ok" else ""), "outreach", level)
        return {"status": r.status, "kept": len(r.candidates), "dropped": r.dropped, "searches": r.searches,
                "cost_usd": r.cost_usd, "seconds": r.seconds, "notes": r.notes}

    def find(self, company: str, refresh: bool = False, research: Research | None | bool = True) -> dict[str, Any]:
        """Research the company's recruiters (or reuse recent research), then ask any optional sources too.

        `research` is a Research already run (by the parallel run), False to skip it, or True to run it here."""
        company = " ".join(company.split())[:120]
        if not company:
            raise OutreachError(422, "Enter a company name")
        jobs = self._jobs_by_company().get(company, [])
        fam = role_families([j.title for j in jobs]) if jobs else {"software", "hardware"}
        notes: list[str] = []
        found: list[sources.Found] = []
        summary: dict[str, Any] | None = None
        r = self.research(company, refresh) if research is True else (research or None)
        if r is not None:
            summary = self.save_research(company, r)
            if r.status == "ok":
                notes.append(r.notes or f"{len(r.candidates)} verified recruiter(s)")
            elif r.status == "unavailable":
                notes.append(f"Research is unavailable right now ({r.notes})")
            else:
                notes.append("Research didn't finish; try again in a minute")
        elif research is not False and self.researcher.available():
            last = self.store.last_research(company)
            if last:
                notes.append(f"Using research from {_age_days(last['started_at']):.0f} day(s) ago; "
                             "Look again refreshes it")
                summary = {"status": "ok", "kept": last["kept"], "dropped": last["dropped"], "searches": 0,
                           "cost_usd": 0.0, "seconds": 0.0, "notes": last["notes"], "reused": True}
        for name in KEYS:
            key = self.keys(name)
            if not key:
                continue
            try:
                res = sources.hunter(company, key, self.http) if name == "hunter" \
                    else sources.brave(company, key, fam, self.http)
            except sources.SourceError as e:
                notes.append(str(e))
                self.db.log(f"Outreach: {e} ({company})", "outreach", "warn")
                continue
            found += res.found
            notes.append(res.note)
            if res.credits:
                self.db.log(f"Outreach: Hunter used {res.credits} credit(s) for {company}", "outreach")
        kept = 0
        for f in found:
            score, reason = score_title(f.title, fam)
            if score < SUGGEST_AT:
                continue
            self.store.upsert_contact(company, f.name, f.title, f.source, score, reason, f.linkedin_url, f.email,
                                      f.source_url)
            kept += 1
        if not self.researcher.available() and not any(self.keys(n) for n in KEYS):
            notes.append("Recruiter research needs the Anthropic API key; until then add people you find yourself")
        kept += summary["kept"] if summary else 0
        return {"company": company, "found": len(found) + (summary["kept"] + len(summary["dropped"]) if summary else 0),
                "kept": kept, "notes": [n for n in notes if n], "research": summary,
                "links": sources.search_links(company, fam)}

    def add(self, company: str, name: str, title: str, linkedin_url: str | None, email: str | None) -> int:
        """A recruiter the user found themselves. The title still decides how relevant they look."""
        name = " ".join(name.split())
        if len(name.split()) < 2:
            raise OutreachError(422, "Enter the recruiter's first and last name")
        li = sources.linkedin_profile(linkedin_url) if linkedin_url else None
        if linkedin_url and not li:
            raise OutreachError(422, "That isn't a LinkedIn profile link (linkedin.com/in/...)")
        fam = role_families([j.title for j in self._jobs_by_company().get(company, [])])
        score, reason = score_title(title, fam)
        if score == 0 and title:
            reason = "Added by you; " + reason[0].lower() + reason[1:]
        return self.store.upsert_contact(company, name, title.strip(), "manual", max(score, 1), reason, li,
                                         (email or "").strip() or None, li)

    # ------------------------------------------------------------------ drafting
    def draft(self, contact_id: int, preset_id: int | None = None, regenerate: bool = False) -> dict[str, Any]:
        c = self.store.contact(contact_id)
        if c is None:
            raise OutreachError(404, "No such recruiter")
        msg = self.store.message_for(contact_id)
        if msg and msg["status"] != "draft":
            raise OutreachError(409, f"This recruiter's message is already {msg['status']}; each recruiter gets one")
        if msg and not regenerate and preset_id in (None, msg["preset_id"]):
            return msg
        preset = self.store.preset(preset_id if preset_id is not None else (msg or {}).get("preset_id"))
        if preset is None:
            raise OutreachError(404, "No such preset")
        channel = preset["channel"]
        if channel == "email" and not c["email"]:
            channel = "linkedin_message"
        brief, applied = self._pick_job(self._jobs_by_company().get(c["company"], []))
        job = self.db.get_job(brief.id) if brief else None   # the writer reads the full posting
        variation = int(time.time()) % 1000 if regenerate else 0
        d = self.writer.draft(recruiter=c["name"], title=c["title"] or "", company=c["company"], job=job,
                              applied=applied, guidance=preset["guidance"], channel=channel, variation=variation,
                              focus=c.get("focus") or "")
        if d.note:
            self.db.log(f"Outreach: template draft for {c['company']} ({d.note})", "outreach")
        mid = self.store.save_draft(contact_id, c["company"], job.id if job else None, preset["id"], channel,
                                    d.subject, d.body)
        out = self.store.message(mid)
        assert out is not None
        return {**out, "writer": d.writer, "note": d.note}

    def edit(self, mid: int, body: str, subject: str | None = None) -> dict[str, Any]:
        m = self.store.message(mid)
        if m is None:
            raise OutreachError(404, "No such message")
        if m["status"] != "draft":
            raise OutreachError(409, "Only an unsent draft can be edited")
        limit = CHANNELS[m["channel"]]["max_chars"]
        if len(body.strip()) > limit:
            raise OutreachError(422, f"{CHANNELS[m['channel']]['label']}s are limited to {limit} characters")
        self.store.edit(mid, body.strip(), subject)
        return self.store.message(mid)  # type: ignore[return-value]

    # ------------------------------------------------------------------ the run (Start)
    def run_state(self) -> dict[str, Any]:
        raw = self.db.get_state("outreach_run")
        return json.loads(raw) if raw else {"active": False}

    def start(self, companies: list[str], preset_id: int | None = None, wait: bool = False,
              refresh: bool = False, draft: bool | None = None) -> dict[str, Any]:
        """Find recruiters at each company in the background. Drafting is a separate, explicit step (`draft_many`)
        unless `draft` is true (the older one-click flow: draft the top `per_company` with the preset)."""
        companies = list(dict.fromkeys(" ".join(c.split())[:120] for c in companies if c and c.strip()))
        if not companies:
            raise OutreachError(422, "Pick at least one company")
        if len(companies) > 20:
            raise OutreachError(422, "Pick at most 20 companies at a time")
        draft = bool(preset_id is not None) if draft is None else draft
        if draft and self.store.preset(preset_id) is None:
            raise OutreachError(404, "No such preset")
        with self._lock:
            if self.run_state().get("active"):
                raise OutreachError(409, "Outreach is already looking for recruiters")
            state = {"active": True, "companies": companies, "preset_id": preset_id if draft else None, "done": 0,
                     "total": len(companies), "current": None, "researching": [], "results": [],
                     "started": time.time(), "refresh": refresh}
            self.db.set_state("outreach_run", json.dumps(state))
        t = threading.Thread(target=self._run, args=(state,), name="outreach", daemon=True)
        t.start()
        if wait:
            t.join()
        return self.run_state()

    def _run(self, state: dict[str, Any]) -> None:
        per = self.settings()["per_company"]
        lock = threading.Lock()

        def save() -> None:
            with lock:
                self.db.set_state("outreach_run", json.dumps(state))

        def one(company: str) -> tuple[str, Research | None | Exception]:
            with lock:
                state["researching"].append(company)
                state["current"] = company
            save()
            try:
                return company, self.research(company, state.get("refresh", False))
            except Exception as e:  # noqa: BLE001
                return company, e

        try:
            with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="outreach-research") as pool:
                for fut in as_completed([pool.submit(one, c) for c in state["companies"]]):
                    company, r = fut.result()
                    try:
                        if isinstance(r, Exception):
                            raise r
                        res = self.find(company, research=r)  # None: reuse recent research, or none to be had
                        res["drafted"] = self._draft_top(company, state["preset_id"], per) \
                            if state["preset_id"] is not None else 0
                    except Exception as e:  # noqa: BLE001 - one company's failure must not stop the others
                        self.db.log(f"Outreach failed for {company}: {type(e).__name__}: {e}", "outreach", "error")
                        res = {"company": company, "found": 0, "kept": 0, "drafted": 0,
                               "notes": [f"Something went wrong ({type(e).__name__})"], "links": []}
                    with lock:
                        state["results"].append(res)
                        state["done"] += 1
                        if company in state["researching"]:
                            state["researching"].remove(company)
                        state["current"] = state["researching"][0] if state["researching"] else None
                    save()
            self.db.log(f"Outreach: looked at {state['total']} compan{'y' if state['total'] == 1 else 'ies'}",
                        "outreach")
        finally:
            state.update(active=False, current=None, researching=[], finished=time.time())
            self.db.set_state("outreach_run", json.dumps(state))

    def draft_many(self, contact_ids: list[int], preset_id: int | None) -> dict[str, Any]:
        """Write one message for each recruiter the user picked, with the preset they chose."""
        if not contact_ids:
            raise OutreachError(422, "Pick at least one recruiter")
        if len(contact_ids) > 25:
            raise OutreachError(422, "Pick at most 25 recruiters at a time")
        if self.store.preset(preset_id) is None:
            raise OutreachError(404, "No such preset")
        drafted: list[int] = []
        skipped: list[dict[str, Any]] = []
        for cid in dict.fromkeys(contact_ids):
            c = self.store.contact(cid)
            if c is None:
                skipped.append({"id": cid, "why": "not found"})
                continue
            if self.store.contacted_elsewhere(c):
                skipped.append({"id": cid, "why": f"you've already messaged {c['name']}"})
                continue
            try:
                m = self.draft(cid, preset_id, regenerate=True)
                drafted.append(int(m["id"]))
            except OutreachError as e:
                skipped.append({"id": cid, "why": e.detail})
        return {"drafted": drafted, "skipped": skipped}

    def _draft_top(self, company: str, preset_id: int | None, per_company: int) -> int:
        rows = self.store.contacts(company)
        taken = sum(1 for r in rows if r["m_id"] is not None)
        drafted = 0
        for r in rows:
            if taken >= per_company:
                break
            if r["m_id"] is not None or r["relevance"] < SUGGEST_AT or self.store.contacted_elsewhere(r):
                continue
            self.draft(r["id"], preset_id)
            taken += 1
            drafted += 1
        return drafted

    # ------------------------------------------------------------------ sending (by the user) and the record
    def open(self, mid: int) -> dict[str, Any]:
        """What 'Copy and open' needs: the text, and where to send it from. Counts toward today's cap."""
        m = self.store.message(mid)
        if m is None:
            raise OutreachError(404, "No such message")
        if m["status"] in ("sent", "replied"):
            raise OutreachError(409, "Already sent to this recruiter; InternPilot doesn't message anyone twice")
        if m["status"] == "skipped":
            raise OutreachError(409, "You skipped this recruiter; restore the draft first")
        c = self.store.contact(m["contact_id"])
        assert c is not None
        if self.store.contacted_elsewhere(c):
            raise OutreachError(409, f"You've already messaged {c['name']}")
        cap = self.settings()["daily_cap"]
        if m["opened_at"] is None and self.store.sent_today() >= cap:
            raise OutreachError(429, f"That's today's {cap} messages. More tomorrow; a steady pace keeps your "
                                     "LinkedIn account in good standing")
        if m["opened_at"] is None:
            self.store.mark_opened(mid)
        if m["channel"] == "email" and c["email"]:
            url = sources.mailto(c["email"], m["subject"] or "", m["body"])
        elif c["linkedin_url"]:
            url = c["linkedin_url"]
        else:
            url = sources.people_search(f"{c['name']} {c['company']}")
        self.db.log(f"Outreach: opened the message to a recruiter at {c['company']}", "outreach")
        return {"url": url, "body": m["body"], "subject": m["subject"], "channel": m["channel"],
                "profile": bool(c["linkedin_url"]), "sent_today": self.store.sent_today(), "cap": cap}

    def mark(self, mid: int, status: str) -> dict[str, Any]:
        m = self.store.message(mid)
        if m is None:
            raise OutreachError(404, "No such message")
        if status not in STATUSES:
            raise OutreachError(422, f"status must be one of {', '.join(sorted(STATUSES))}")
        allowed = {"draft": {"sent", "skipped"}, "skipped": {"draft"}, "sent": {"replied", "draft"},
                   "replied": {"sent"}}[m["status"]]
        if status not in allowed:
            raise OutreachError(409, f"A {m['status']} message can't become {status}")
        if status == "sent":
            c = self.store.contact(m["contact_id"])
            if c and self.store.contacted_elsewhere(c):
                raise OutreachError(409, f"You've already messaged {c['name']}")
        self.store.set_status(mid, status)
        self.db.log(f"Outreach: message to a recruiter at {m['company']} marked {status}", "outreach")
        return self.store.message(mid)  # type: ignore[return-value]

    def view(self) -> dict[str, Any]:
        """Everything the Outreach page shows, in one request."""
        run = self.run_state()  # first: a run reported finished must never come with recruiters read before it ended
        groups: dict[str, dict[str, Any]] = {}
        by = self._jobs_by_company()
        for r in self.store.contacts():
            g = groups.get(r["company_key"])
            if g is None:
                job, applied = self._pick_job(by.get(r["company"], []))
                g = groups[r["company_key"]] = {
                    "company": r["company"], "applied": applied,
                    "job": {"id": job.id, "title": job.title} if job else None,
                    "links": sources.search_links(r["company"], role_families([j.title for j in by.get(r["company"], [])])),
                    "recruiters": []}
            msg = None if r["m_id"] is None else {
                "id": r["m_id"], "channel": r["channel"], "subject": r["subject"], "body": r["body"],
                "status": r["status"], "preset_id": r["preset_id"], "edited": bool(r["edited"]),
                "opened_at": r["opened_at"], "sent_at": r["sent_at"], "updated_at": r["m_updated"],
                "max_chars": CHANNELS[r["channel"]]["max_chars"]}
            g["recruiters"].append({"id": r["id"], "name": r["name"], "title": r["title"], "reason": r["reason"],
                                    "relevance": r["relevance"], "source": r["source"],
                                    "linkedin_url": r["linkedin_url"], "has_email": bool(r["email"]),
                                    "confidence": r.get("confidence"), "headline": r.get("headline"),
                                    "location": r.get("location"), "focus": r.get("focus"),
                                    "doubts": r.get("doubts"), "checks": _loads(r.get("checks")),
                                    "evidence": _loads(r.get("evidence")), "verified_at": r.get("verified_at"),
                                    "message": msg})
        for rr in self.store.recent_research(days=REUSE_DAYS * 2):
            if rr["company_key"] not in groups:
                job, applied = self._pick_job(by.get(rr["company"], []))
                groups[rr["company_key"]] = {"company": rr["company"], "applied": applied,
                                             "job": {"id": job.id, "title": job.title} if job else None,
                                             "links": [], "recruiters": []}
        # Keep the shared group list limited to contacts and research. People also
        # offers submitted employers without starting a search or drafting a note.
        suggestions: dict[str, dict[str, Any]] = {}
        for company, jobs in by.items():
            job, applied = self._pick_job(jobs)
            if not applied or job is None:
                continue
            key = company_key(company)
            group = groups.get(key)
            if group is None:
                group = suggestions.setdefault(key, {"company": company, "recruiters": [], "research": None,
                    "links": sources.search_links(company, role_families([j.title for j in jobs]))})
            group.update(applied=True, job={"id": job.id, "title": job.title})
        for g in groups.values():
            if not g["links"]:
                g["links"] = sources.search_links(g["company"], role_families([j.title for j in by.get(g["company"], [])]))
            last = self.store.last_research(g["company"])
            g["research"] = None if last is None else {
                k: last[k] for k in ("started_at", "seconds", "searches", "cost_usd", "kept", "candidates",
                                     "dropped", "notes")}
        s = self.settings()
        return {"groups": list(groups.values()), "suggestions": list(suggestions.values()),
                "research": self.store.research_totals(), "presets": self.store.presets(), "settings": s,
                "today": {"sent": self.store.sent_today(), "cap": s["daily_cap"]}, "run": run,
                "channels": {k: {"label": v["label"], "max_chars": v["max_chars"]} for k, v in CHANNELS.items()}}


def _age_days(iso: str) -> float:
    try:
        t = datetime.fromisoformat(iso)
    except ValueError:
        return 1e9
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - t).total_seconds() / 86400


def _loads(raw: str | None) -> list:
    try:
        v = json.loads(raw) if raw else []
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def _keychain(name: str) -> str | None:
    from ..secrets import get_secret

    env, account = KEYS[name]
    return get_secret(env, account)


def store_key(name: str, value: str | None) -> None:
    from ..secrets import delete_secret, store_secret

    _, account = KEYS[name]
    if value:
        store_secret(account, value)
    else:
        delete_secret(account)
