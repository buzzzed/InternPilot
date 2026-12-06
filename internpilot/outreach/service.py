"""Outreach end to end: pick companies, find their relevant recruiters, draft one message each, and keep the record.

The agent never sends anything. "Copy and open" hands the user the message and opens the recruiter's LinkedIn
profile (or a LinkedIn people search, or a pre-filled email) in their own browser, where they send it themselves;
"Sent" records it. Guards: one message per recruiter ever (also across rows for the same profile or email), at most
`per_company` recruiters per company, and at most `daily_cap` messages opened or sent per day.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from ..db import Database
from ..logos import company_key
from ..models import Job, JobStatus
from . import sources
from .rank import SUGGEST_AT, role_families, score_title
from .store import STATUSES, OutreachStore
from .writer import CHANNELS, Writer

# Companies you can pick: everything that passed matching (interested), plus where you applied.
INTERESTED = {s.value for s in (JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO, JobStatus.APPLYING,
                                JobStatus.RETRY_SCHEDULED, JobStatus.DRY_RUN_OK, JobStatus.NEEDS_INPUT,
                                JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_LOGIN, JobStatus.SUBMIT_UNCERTAIN,
                                JobStatus.FAILED, JobStatus.SUBMITTED)}
DEFAULTS = {"daily_cap": 10, "per_company": 2}
LIMITS = {"daily_cap": (1, 25), "per_company": (1, 5)}
KEYS = {"hunter": ("HUNTER_API_KEY", "hunter_api_key"), "brave": ("BRAVE_SEARCH_API_KEY", "brave_search_api_key")}


class OutreachError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class Outreach:
    def __init__(self, db: Database, profile, llm=None, keys=None, http=None):  # noqa: ANN001
        self.db = db
        self.store = OutreachStore(db)
        self.writer = Writer(profile, llm, db)
        self.keys = keys or _keychain
        self.http = http  # an httpx.Client for tests; None = a fresh client per call
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ settings and sources
    def settings(self) -> dict[str, Any]:
        raw = self.db.get_state("outreach_settings")
        out: dict[str, Any] = dict(DEFAULTS)
        if raw:
            out.update({k: v for k, v in json.loads(raw).items() if k in DEFAULTS})
        out["sources"] = {name: bool(self.keys(name)) for name in KEYS}
        return out

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        cur = {k: v for k, v in self.settings().items() if k in DEFAULTS}
        for k, v in patch.items():
            if k in DEFAULTS:
                lo, hi = LIMITS[k]
                if not isinstance(v, int) or not lo <= v <= hi:
                    raise OutreachError(422, f"{k} must be a whole number from {lo} to {hi}")
                cur[k] = v
        self.db.set_state("outreach_settings", json.dumps(cur))
        return self.settings()

    # ------------------------------------------------------------------ companies
    def _jobs_by_company(self) -> dict[str, list[Job]]:
        by: dict[str, list[Job]] = {}
        for j in self.db.list_jobs(status=sorted(INTERESTED), limit=5000):
            by.setdefault(j.company, []).append(j)
        return by

    @staticmethod
    def _pick_job(jobs: list[Job]) -> tuple[Job | None, bool]:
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
    def find(self, company: str) -> dict[str, Any]:
        """Ask every configured source for this company's recruiters, rank them, keep the relevant ones."""
        jobs = self._jobs_by_company().get(company, [])
        fam = role_families([j.title for j in jobs])
        notes: list[str] = []
        found: list[sources.Found] = []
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
        if not any(self.keys(n) for n in KEYS):
            notes.append("No recruiter source is connected; use the LinkedIn searches and add the people you pick")
        return {"company": company, "found": len(found), "kept": kept, "notes": notes,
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
        job, applied = self._pick_job(self._jobs_by_company().get(c["company"], []))
        variation = int(time.time()) % 1000 if regenerate else 0
        d = self.writer.draft(recruiter=c["name"], title=c["title"] or "", company=c["company"], job=job,
                              applied=applied, guidance=preset["guidance"], channel=channel, variation=variation)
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

    def start(self, companies: list[str], preset_id: int | None, wait: bool = False) -> dict[str, Any]:
        if not companies:
            raise OutreachError(422, "Pick at least one company")
        if self.store.preset(preset_id) is None:
            raise OutreachError(404, "No such preset")
        with self._lock:
            if self.run_state().get("active"):
                raise OutreachError(409, "Outreach is already looking for recruiters")
            state = {"active": True, "companies": companies, "preset_id": preset_id, "done": 0,
                     "total": len(companies), "current": None, "results": [], "started": time.time()}
            self.db.set_state("outreach_run", json.dumps(state))
        t = threading.Thread(target=self._run, args=(state,), name="outreach", daemon=True)
        t.start()
        if wait:
            t.join()
        return self.run_state()

    def _run(self, state: dict[str, Any]) -> None:
        per = self.settings()["per_company"]
        try:
            for company in state["companies"]:
                state["current"] = company
                self.db.set_state("outreach_run", json.dumps(state))
                try:
                    res = self.find(company)
                    res["drafted"] = self._draft_top(company, state["preset_id"], per)
                except Exception as e:  # noqa: BLE001 - one company's failure must not stop the others
                    self.db.log(f"Outreach failed for {company}: {type(e).__name__}: {e}", "outreach", "error")
                    res = {"company": company, "found": 0, "kept": 0, "drafted": 0,
                           "notes": [f"Something went wrong ({type(e).__name__})"], "links": []}
                state["results"].append(res)
                state["done"] += 1
                self.db.set_state("outreach_run", json.dumps(state))
            self.db.log(f"Outreach: looked at {state['total']} compan{'y' if state['total'] == 1 else 'ies'}",
                        "outreach")
        finally:
            state.update(active=False, current=None, finished=time.time())
            self.db.set_state("outreach_run", json.dumps(state))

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
                                    "message": msg})
        s = self.settings()
        return {"groups": list(groups.values()), "presets": self.store.presets(), "settings": s,
                "today": {"sent": self.store.sent_today(), "cap": s["daily_cap"]}, "run": self.run_state(),
                "channels": {k: {"label": v["label"], "max_chars": v["max_chars"]} for k, v in CHANNELS.items()}}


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
