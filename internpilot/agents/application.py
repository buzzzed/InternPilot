"""Application Agent: drives an employer portal from landing page to receipt.

State machine per attempt:
  open -> (expired? login wall? apply-entry button?) -> [fill page -> next]* ->
  pre-submit checks (captcha, unanswered required fields, dry-run) ->
  submit -> verify -> receipt

Every exit path records an Application row, screenshots, and a precise status
(SUBMITTED / DRY_RUN_OK / NEEDS_INPUT / NEEDS_HUMAN / NEEDS_LOGIN / EXPIRED /
FAILED / UNCERTAIN) so one bad portal never stops the run.

Async Playwright: `apply_async` runs inside a worker pool that shares one Chromium process; `apply` is a
synchronous facade (own short-lived browser) for the CLI, assist mode and tests.

Idempotency: before a live Submit click the agent writes a submit intent (`Database.begin_submit`). The
intent ends confirmed, not_submitted (the portal rejected the form or demanded verification first) or
uncertain. Uncertain blocks every automatic resubmission of that role until the user resolves it.

Auto Submit: a job is submitted only when submissions are live *and* an Apply click authorized that job
(`Database.authorize`, recorded with its batch). Everything else is filled and stopped at Submit, like a dry run.
Right before a live Submit the agent runs the pre-submit checks (`presubmit_problems`): the form is for this
posting, the configured resume was attached, identity and education fields match the profile, every required field
is filled, written answers came only from allowed sources, the job is still authorized and not a duplicate. Any
failure pauses that one application (Needs Attention) and the batch carries on.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..ats.forms import (
    APPLY_ENTRY_RX,
    BUTTONS_JS,
    NEXT_RX,
    SCAN_JS,
    SUBMIT_RX,
    FillReport,
    FormFiller,
    sel,
    settle_start,
)
from ..browser import AsyncBrowserManager, get_credential
from ..config import Settings
from ..core.lifecycle import PROTECTED, Lifecycle, retry_delay
from ..db import Database
from ..llm import CURRENT_JOB
from ..models import Application, AppStatus, Job, JobStatus, PendingQuestion, norm, norm_company, norm_title, utcnow
from ..sources.base import ACCOUNT_REQUIRED, detect_ats
from .profile import ProfileAgent
from .recovery import TransientError, classify, with_retries_async
from .resolver import NEVER_LLM, QuestionResolver, categorize, stale_date
from .responses import ResponseAgent
from .verification import CONF_RX, EXPIRED_RX, LOADING_RX, PORTAL_BUSY_RX, SUCCESS_RX, VerificationAgent

# Portals whose terms or design call for a person to press Submit: InternPilot may fill them (a guided session),
# never submit them on its own. Runway and LinkedIn are never automated at all.
MANUAL_SUBMIT = ACCOUNT_REQUIRED | {"linkedin", "runway", "handshake", "indeed"}
# An employer assessment embedded in the application (not the usual emailed link after applying).
ASSESSMENT_RX = re.compile(r"\b(hackerrank|codility|codesignal|hirevue|pymetrics|testgorilla|karat)\b|"
                           r"complete (the|this|an|our) (online |coding |technical )?(assessment|challenge|test) "
                           r"(below|before submitting|to (continue|submit))", re.I)
# Text a written answer must never contain: unfilled template slots and model refusals.
PLACEHOLDER_RX = re.compile(r"\[(your|insert|company|name|role|position)[^\]]*\]|\{\{|lorem ipsum|as an ai\b|"
                            r"i (cannot|can't) (answer|provide)", re.I)
FORM_TEXT_JS = """() => { const fs = [...document.forms];
  const roots = fs.length ? fs : [document.body];
  return roots.map(f => f.innerText + ' ' + [...f.querySelectorAll('iframe, a')].map(e => e.src || e.href || '')
    .join(' ')).join('\\n'); }"""
# How long a portal that said "try again later" is left alone, and how long a site that put a CAPTCHA in front of
# Submit is not provoked again (the next applications there are filled and handed to you to verify and submit).
BUSY_COOLDOWN = timedelta(minutes=20)
CHALLENGE_MEMORY = timedelta(hours=24)
# A portal that wants to know who is applying before it shows the form (Oracle: an email address, its terms, then an
# emailed code, and a profile is created). Terms and codes are the person's: the form is filled after them.
IDENTITY_RX = re.compile(r"your profile will be created|get started .{0,40}using your email|confirm your identity|"
                         r"(sent|emailed) (you )?a .{0,30}\bcode\b|enter .{0,30}\bcode\b", re.I)
# A notice laid over the page ("Welcome to our new careers site!") takes every click meant for what is under it.
# Closed only when it is nothing but a notice: no field, frame or link in it, and nothing about terms, consent or a check.
CLOSE_NOTICE_JS = r"""() => {
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
                     return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const name = b => (b.getAttribute('aria-label') || b.innerText || '').trim();
  for (const d of document.querySelectorAll('[role=dialog][aria-modal=true]')) {
    if (!vis(d) || d.querySelector('input, select, textarea, iframe, form, a[href]')) continue;
    if (/\b(terms|agree|consent|privacy|cookies?|submit|verif\w*|captcha|robot|sign in|log in|code|unsaved)\b/i.test(d.innerText)) continue;
    const buttons = [...d.querySelectorAll('button, [role=button]')].filter(vis);
    if (buttons.length !== 1 || !/^([\u00d7x\u2715]|close|dismiss)\b|^[\u00d7\u2715]$/i.test(name(buttons[0]))) continue;
    buttons[0].click();
    return true;
  }
  return false; }"""
# "By clicking I Agree you consent to ..." laid over the form: the person's to accept.
AGREEMENT_JS = r"""() => [...document.querySelectorAll('[role=dialog][aria-modal=true]')].some(d => {
  const r = d.getBoundingClientRect(), s = getComputedStyle(d);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'
    && [...d.querySelectorAll('button, [role=button]')].some(b =>
         /^\s*(i |yes,? i )?(agree|accept|consent|acknowledge)\b/i.test(b.innerText || b.getAttribute('aria-label') || '')); })"""
# A code field the person types the emailed code into (Greenhouse renders one box per character).
CODE_INPUT_JS = """() => [...document.querySelectorAll('input')].filter(i => {
    const r = i.getBoundingClientRect(); if (!(r.width && r.height)) return false;
    const k = (i.id + ' ' + i.name + ' ' + (i.getAttribute('aria-label') || '') + ' ' +
               (i.autocomplete || '')).toLowerCase();
    return /security|verification|one-time-code|otp|passcode/.test(k) || /code/.test(k) && i.maxLength <= 12;
  }).map(i => i.value || '').join('')"""
_TITLE_STOP = {"intern", "interns", "internship", "internships", "co", "op", "coop", "and", "of", "for", "the", "a",
               "an", "to", "in", "at", "with", "i", "ii", "iii", "student", "position", "program", "role"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9+#]+", norm(text)))


def posting_match(text: str, page_url: str, job: Job) -> dict:
    """Is the page in front of us the application for this posting? Pure (unit-tested). The role must appear on
    the page (most of the title's meaningful words), and the employer must too, or the page must still be on the
    site the posting's own application link points to."""
    words = _words(text)
    want = [w for w in re.findall(r"[a-z0-9+#]+", norm_title(job.title)) if w not in _TITLE_STOP]
    hit = [w for w in want if w in words]
    role = (len(hit) / len(want) >= 0.6) if want else bool(words & {"intern", "internship", "co", "coop"})
    comp = norm_company(job.company)
    compact = re.sub(r"[^a-z0-9]", "", comp)
    company = bool(comp) and (comp in " ".join(sorted(words)) or comp in norm(text) or
                              (len(compact) >= 4 and compact in re.sub(r"[^a-z0-9]", "", page_url.lower())))
    expect = urlparse(application_url(job))
    got = urlparse(page_url)
    site = lambda h: ".".join((h or "").lower().split(".")[-2:])  # noqa: E731 - registrable domain, roughly
    same_site = bool(got.hostname) and site(got.hostname) == site(expect.hostname)
    return {"role_on_page": role, "role_words": f"{len(hit)}/{len(want)}", "company_on_page": company,
            "same_site": same_site, "url": page_url[:300], "ok": role and (company or same_site)}


# Kinds whose value the field scan reads reliably; custom comboboxes and button toggles are left to the portal's
# own validation (a rejected Submit is caught and recorded as not submitted).
_READABLE = {"text", "email", "tel", "url", "number", "date", "textarea", "select", "radio", "checkbox",
             "checkbox_group", "file"}


def required_empty(fields: list[dict]) -> list[dict]:
    return [f for f in fields if f.get("required") and f.get("kind") in _READABLE and not f.get("value")]


def presubmit_problems(job: Job, app: Application, profile: ProfileAgent, resume_path: str,
                       fields: list[dict], posting: dict | None,
                       confirm_answers: bool = False) -> list[tuple[str, str]]:
    """Every reason not to press Submit now, as (kind, message). Pure apart from reading the resume file.
    kinds: posting | resume | profile | required | answers | confidence (only with `confirm_answers`)."""
    out: list[tuple[str, str]] = []
    if not posting or not posting.get("ok"):
        why = "the page never showed this role" if posting and not posting.get("role_on_page") else \
              "the form is not on the posting's own site" if posting else "no application page was checked"
        out.append(("posting", f"could not confirm the form is for {job.title} at {job.company} ({why})"))
    # Resume: the configured file, a real PDF, and the file the form received.
    rp = Path(resume_path)
    try:
        if not rp.read_bytes()[:5].startswith(b"%PDF-"):
            out.append(("resume", f"{rp.name} is not a PDF"))
    except OSError:
        out.append(("resume", f"resume not found at {resume_path}"))
    for label, value in app.answers.items():
        if re.search(r"resume|\bcv\b|curriculum", label, re.I) and str(value).lower().endswith(
                (".pdf", ".doc", ".docx")) and str(value) != rp.name:
            out.append(("resume", f"'{label}' received {value}, not {rp.name}"))
    # Identity and education fields: what was entered must be what the profile says.
    p, e = profile.p.personal, profile.current_edu
    end = r"\W*(\(required\))?\W*$"
    rules = [(rf"^\W*(legal )?first name{end}", [p.first_name, p.preferred_name], False),
             (rf"^\W*(legal )?(last name|surname|family name){end}", [p.last_name], False),
             (rf"^\W*(full |legal )?name{end}", [f"{p.first_name} {p.last_name}",
                                                   f"{p.preferred_name} {p.last_name}"], False),
             (rf"^\W*e-?mail( address)?{end}", [p.email], False),
             (rf"^\W*(phone|mobile|cell)( (phone|number))?{end}", [p.phone], True),
             (rf"^\W*(school|university|college|institution)( name)?{end}", [e.school], False)]
    for label, value in app.answers.items():
        if app.answer_sources.get(label) not in {"profile", None}:
            continue  # verified answers the person gave (kb) may differ from the profile on purpose
        for rx, allowed, digits in rules:
            if re.search(rx, label, re.I):
                clean = (lambda x: re.sub(r"\D", "", x)) if digits else norm  # noqa: E731
                v, ok = clean(str(value)), [clean(a) for a in allowed if a]
                fits = any(v == a or (digits and len(a) >= 7 and v.endswith(a)) or
                           (not digits and len(v) >= 3 and (a in v or v in a)) for a in ok) or \
                    ("school" in rx and v.startswith("other"))  # school not in the portal's list
                if ok and not fits:
                    out.append(("profile", f"'{label}' was filled with a value that is not in your profile"))
                break
    # Required fields still empty on the page about to be submitted.
    empty = [f.get("label") or f"field {f.get('id')}" for f in required_empty(fields)]
    if empty:
        out.append(("required", "required field(s) still empty: " + "; ".join(x[:60] for x in empty[:5])))
    # Written answers: only from allowed sources, never a placeholder, never on a question the model may not answer.
    for label, value in app.answers.items():
        src = app.answer_sources.get(label)
        if src not in {"profile", "kb", "rule", "llm", None}:
            out.append(("answers", f"'{label[:60]}' has an unknown answer source ({src})"))
        elif src == "llm" and categorize(label) in NEVER_LLM:
            out.append(("answers", f"'{label[:60]}' must come from you, not a generated answer"))
        elif PLACEHOLDER_RX.search(str(value)):
            out.append(("answers", f"'{label[:60]}' contains placeholder text"))
        elif src != "profile" and (why := stale_date(label, value)):
            out.append(("answers", why))
    if confirm_answers and app.answers:   # decision 082: only an answer known to be high goes out unconfirmed
        verdicts: dict[str, set[str]] = {}
        for i in (app.evidence.get("confidence") or {}).get("answers") or []:
            if i.get("action") in {"fill", "check"}:
                verdicts.setdefault(i["question"], set()).add(i["level"])
        n = sum(not verdicts.get(label) or bool(verdicts[label] - {"high", "not_scored"}) for label in app.answers)
        if n:
            out.append(("confidence", f"{n} answer(s) marked \"Check this\" need your confirmation"))
    return out


def application_url(job: Job) -> str:
    url = job.apply_url or job.url
    ats = detect_ats(url)
    path = urlparse(url).path.rstrip("/")
    if ats == "lever" and not path.endswith("/apply"):
        return url.split("?")[0].rstrip("/") + "/apply"
    if ats == "ashby" and not path.endswith("/application"):
        return url.split("?")[0].rstrip("/") + "/application"
    return url


CANCELLED = "cancelled by you before Submit; nothing was sent"


class Outcome(Exception):
    """Internal control flow: terminate the attempt with a status."""

    def __init__(self, status: AppStatus, detail: str = "", job_status: JobStatus | None = None):
        super().__init__(detail)
        self.status = status
        self.job_status = job_status
        self.detail = detail


def _upload_name(db: Database, default: str) -> str:
    """The file name the person uploaded their active résumé under (employers see it), else the configured one."""
    from sqlalchemy import select

    from ..schema import resumes

    rows = db._all(select(resumes.c.filename).where(resumes.c.active == 1))
    return (rows[0]["filename"] if rows and rows[0]["filename"] else "") or Path(default).name


class ApplicationAgent:
    def __init__(self, settings: Settings, db: Database, profile: ProfileAgent, responses: ResponseAgent,
                 browser: AsyncBrowserManager | None = None, resolver: QuestionResolver | None = None):
        self.s = settings
        self.db = db
        self.pa = profile
        self.ra = responses
        self.resolver = resolver or QuestionResolver(profile, responses, db, getattr(responses, "llm", None))
        self.browser = browser
        self.verifier = VerificationAgent(settings.receipts_dir)
        self.inflight: set[str] = set()  # job ids being worked on in this process (restart recovery skips them)
        self.halted: Callable[[], bool] = lambda: False  # emergency stop: abort before the next step / Submit
        self.remote_views: Any = None  # RemoteViews: an assist session's tab, shown and driven from the website

    def resume_for(self, job: Job) -> str:
        """The résumé an application to `job` attaches (decision 078): the approved tailored version for this job, or
        with Auto-tailor on a new one made from the verified profile, else the active résumé."""
        base = self.s.application.resume_path
        mode = self.s.application.tailor
        if mode == "off":
            return base
        from ..tailoring import TailoredStore

        store = TailoredStore(self.db, self.s.data_path, _upload_name(self.db, base))
        try:
            if mode == "auto" and store.approved(job.id) is None and (job.description or "").strip():
                row = store.create(job, self.pa.p, approve=True)
                self.db.log(f"Tailored résumé for {job.company} (coverage {row.get('coverage')}%)", "application",
                            job_id=job.id)
            return store.for_application(job.id, base)
        except Exception as e:  # noqa: BLE001 - never block an application on tailoring: use the active résumé
            self.db.log(f"Tailoring skipped: {type(e).__name__}: {e}"[:200], "application", "warn", job.id)
            return base

    # ------------------------------------------------------------ entry points
    def apply(self, job: Job, submit: bool | None = None, human: bool = False) -> Application:
        """Synchronous facade: one application in its own short-lived browser (headed when `human`)."""
        return asyncio.run(self._apply_standalone(job, submit, human))

    async def _apply_standalone(self, job: Job, submit: bool | None, human: bool) -> Application:
        cfg = self.s.application
        headless = cfg.assist_headless if human else cfg.headless
        bm = AsyncBrowserManager(self.s.storage_state_path, headless=headless,
                                 timeout_ms=self.s.application.page_timeout_ms)
        try:
            return await self.apply_async(job, bm, submit=submit, human=human)
        finally:
            await bm.stop()

    async def apply_async(self, job: Job, browser: AsyncBrowserManager, submit: bool | None = None,
                          human: bool = False, gate=None) -> Application:
        """Apply to one job. `submit=False` forces dry-run. `human=True` waits for the user to clear a
        verification challenge. `gate` is an async callable awaited right before a live Submit click
        (the worker pool uses it for spacing and the daily cap)."""
        cfg = self.s.application
        do_submit = (cfg.auto_submit and not cfg.dry_run) if submit is None else submit
        if self.s.forced.get("dry_run"):
            do_submit = False
        auth = self.db.authorization(job.id) if do_submit else None
        if do_submit and auth is None:
            # Live, but no Apply click authorized this job (e.g. the agent queued it itself): fill, never submit.
            do_submit = False
            self.db.log(f"{job.company}: not in an authorized Apply batch, so it is filled but not submitted",
                        "application", job_id=job.id)
        prior = self.db.list_applications(job.id)
        app = Application(job_id=job.id, ats=detect_ats(job.apply_url or job.url), dry_run=not do_submit,
                          attempt=len(prior) + 1)
        if auth is not None:
            app.evidence["authorization"] = {k: auth[k] for k in ("batch_id", "source", "authorized_at")}
        self.db.save_application(app)
        stored = self.db.get_job(job.id)
        if stored is not None:
            # The caller's copy may predate a claim, an earlier submit or a scheduled retry.
            job.status, job.retry_count = stored.status, stored.retry_count
        if self.db.already_submitted(job):
            # A submitted / in-doubt job keeps its status; anything else is a duplicate of a submitted role.
            keep = job.status if job.status in PROTECTED else JobStatus.DUPLICATE
            return self._finish(job, app, AppStatus.FAILED, "duplicate: already applied to this role", keep)
        job.status = JobStatus.APPLYING
        if human:
            self.db.clear_cancel(job.id)  # opening the guided window is choosing this application again
        self.db.save_job(job)
        if self.db.cancel_requested(job.id):
            return self._finish(job, app, AppStatus.CANCELLED, CANCELLED)
        self.db.log(f"Applying ({'live' if do_submit else 'dry run'}): {job.title} @ {job.company}",
                    "application", job_id=job.id)
        resume = self.resume_for(job)
        app.resume_path = resume
        try:   # which version went out, for outcomes by résumé version (feedback loop)
            import hashlib

            app.evidence["resume"] = {"file": Path(resume).name, "tailored": resume != cfg.resume_path,
                                      "sha256": hashlib.sha256(Path(resume).read_bytes()).hexdigest()}
        except OSError:
            pass
        if not Path(resume).exists():
            return self._finish(job, app, AppStatus.FAILED, f"resume not found at {resume}")

        host = urlparse(application_url(job)).hostname or ""
        if not human and (until := self._cooling(host)):
            # The portal said "try again later" a few minutes ago: don't open it again yet, and don't spend a retry.
            job.next_attempt_at = until
            return self._finish(job, app, AppStatus.FAILED, f"transient: waiting for {host} (it asked to try again "
                                f"later); next attempt at {until:%H:%M} UTC", JobStatus.RETRY_SCHEDULED)

        self.inflight.add(job.id)
        ctx_token = CURRENT_JOB.set(job.id)  # LLM usage made for this application is attributed to it
        page = None
        try:
            for attempt in (1, 2):
                page = None
                async with browser.context() as ctx:
                    try:
                        page = await ctx.new_page()
                        if human and self.remote_views is not None:
                            await self.remote_views.attach(job.id, ctx, page)
                        await self._run(page, job, app, do_submit, human, gate)
                        raise Outcome(AppStatus.FAILED, "flow ended without a verdict")
                    except Outcome as o:
                        if page is not None and not app.receipt_path:
                            try:
                                png, _ = await self.verifier.save_receipt(page, app.id, o.status.value)
                                app.screenshots.append(png)
                            except Exception:  # noqa: BLE001
                                pass
                        return self._finish(job, app, o.status, o.detail, o.job_status)
                    except Exception as e:  # noqa: BLE001 - never crash the worker pool
                        if self.db.intent_state(app.id) == "pending":
                            # Submit was clicked and then something broke: we cannot know if it went through.
                            self.db.resolve_submit(app.id, "uncertain")
                            return self._finish(job, app, AppStatus.UNCERTAIN,
                                                f"error after Submit was clicked; outcome unknown: {type(e).__name__}")
                        if "has been closed" in str(e) and (human or (self.remote_views and self.remote_views.get(job.id))):
                            # The person closed the assist window before Submit: keep it in their queue.
                            return self._finish(job, app, AppStatus.NEEDS_HUMAN,
                                                "assist window closed before submitting")
                        if self.remote_views and self.remote_views.get(job.id) and not human:
                            return self._finish(job, app, AppStatus.NEEDS_HUMAN, "Verification interrupted. Review the form.")
                        transient = classify(e) is TransientError
                        if attempt == 1 and transient and not human and not self.halted() \
                                and not self.db.cancel_requested(job.id):
                            # A crashed tab, a dropped connection, a page that navigated mid-action: nothing was
                            # sent, so start this application over once in a fresh tab instead of giving up.
                            self.db.log(f"Recovering from {type(e).__name__} on {job.company}: starting the "
                                        "application over in a fresh tab", "recovery", "warn", job.id)
                            app.evidence.setdefault("recovered", []).append(
                                {"error": f"{type(e).__name__}: {str(e)[:200]}", "at": utcnow().isoformat()})
                            continue
                        if page is not None:
                            try:
                                png, _ = await self.verifier.save_receipt(page, app.id, "error")
                                app.screenshots.append(png)
                            except Exception:  # noqa: BLE001
                                pass
                        kind = "transient" if transient else "permanent"
                        return self._finish(job, app, AppStatus.FAILED, f"{kind}: {type(e).__name__}: {str(e)[:300]}")
            raise RuntimeError("unreachable")
        except Exception as e:  # noqa: BLE001 - browser failed to start / context creation failed
            if job.status == JobStatus.APPLYING:
                return self._finish(job, app, AppStatus.FAILED, f"transient: browser: {type(e).__name__}: {str(e)[:200]}")
            raise
        finally:
            CURRENT_JOB.reset(ctx_token)
            self.inflight.discard(job.id)
            if self.remote_views is not None:
                await self.remote_views.detach(job.id)

    # ------------------------------------------------------------ flow
    def _dashboard_allowed(self, job: Job, app: Application) -> bool:
        return not (app.dry_run or not self.remote_views or self.halted() or self.s.forced.get("dry_run")
                    or not self.db.authorization(job.id) or self.db.get_state("human_session")
                    or self.db.get_state("human_request"))

    async def _dashboard_check(self, page, job: Job, app: Application) -> bool:
        if not self._dashboard_allowed(job, app):
            return False
        return await self.remote_views.offer(job.id, app.id, job.company, page)

    async def _run(self, page, job: Job, app: Application, do_submit: bool, human: bool, gate) -> None:
        url = application_url(job)
        resp = await with_retries_async(lambda: self._goto(page, url), attempts=3,
                                        on_retry=lambda i, e, d: self.db.log(f"retry {i} loading {url}: {e}",
                                                                             "recovery", "warn", job.id))
        if resp is not None and resp.status in (404, 410):
            raise Outcome(AppStatus.EXPIRED, f"HTTP {resp.status}")
        await page.wait_for_timeout(1200)
        body = (await page.inner_text("body"))[:4000]
        if (m := EXPIRED_RX.search(body)) and not await self._fields(page):
            raise Outcome(AppStatus.EXPIRED, m.group(0))

        filler = FormFiller(self.pa, self.ra, app.resume_path or self.s.application.resume_path,
                            self.s.application.attestations,
                            cover_letter_factory=lambda: self.ra.cover_letter(job, self.s.data_path / "generated"),
                            resolver=self.resolver, confidence=self.s.application.confidence,
                            autonomous=self.s.application.autonomy == "full", targets=self.s.targets)
        filler.stop = lambda: self.db.cancel_requested(job.id)
        total = FillReport()
        steps = 0
        posting: dict | None = None
        reloads = 0
        started = ""   # the page whose start-up has been waited out
        challenge: str | None = None  # a CAPTCHA widget seen on the form itself (handled at Submit, after filling)
        while steps < self.s.application.max_form_steps:
            steps += 1
            self._check_halt(job)
            await self._login_if_needed(page, job, human)
            await self._decline_cookies(page)
            fields = await self._fields(page)
            waited = 0
            review = False  # a wizard's last page: nothing left to fill, only Submit
            while not fields and waited < 60:  # many portals render the form client-side
                await page.wait_for_timeout(500)
                waited += 1
                fields = await self._fields(page)
                if not fields and total.filled and waited >= 4 and await self._review_step(page):
                    review = True
                    break
                if waited == 20 and not LOADING_RX.search(await self._body(page)):
                    break  # 10 s and the page isn't saying "Fetching application form…": stop waiting
            if not fields and not review and total.filled and await self._review_step(page):
                review = True
            if fields and waited and not await self._no_password(page):
                steps -= 1  # the page that finally loaded is a sign-in, not a form step
                continue
            if fields and not total.filled and await self._identity_step(page, fields):
                await self._person_identifies(page, job, human)
                steps -= 1
                continue
            await self._close_notice(page)
            if not fields and not review:
                # A full-page bot check (Cloudflare "Verify you are human" on Workday, hCaptcha walls) hides the
                # form entirely: that is a job for the person, not "no application form".
                if await self.verifier.challenge_page(page):
                    host = urlparse(page.url).hostname or "the portal"
                    if not human and not await self._dashboard_check(page, job, app):
                        raise Outcome(AppStatus.NEEDS_HUMAN, f"security check on {host}: open the browser and "
                                                             "complete it; the application continues by itself")
                    self.db.log(f"Waiting for you to complete the security check on {host}", "application",
                                job_id=job.id)
                    async def cleared() -> bool:
                        if not human:
                            self._check_authorized(job)
                            if self.remote_views.get(job.id).abandoned():
                                raise Outcome(AppStatus.NEEDS_HUMAN, "Dashboard disconnected during verification.")
                        return await self._no_captcha(page)

                    if not await self._wait_for_person(page, job, cleared):
                        raise Outcome(AppStatus.NEEDS_HUMAN, f"security check on {host} was not completed in time")
                    if not human:
                        await self.remote_views.detach(job.id)
                    steps -= 1  # the challenge was not a form step
                    continue
                body = await self._body(page)
                if m := PORTAL_BUSY_RX.search(body):
                    host = urlparse(page.url).hostname or "the portal"
                    if reloads < 1:
                        # Often a momentary hiccup: wait a little and load the page once more.
                        reloads += 1
                        steps -= 1
                        self.db.log(f"{host} said \u201c{m.group(0)}\u201d; reloading once", "recovery", "warn", job.id)
                        await page.wait_for_timeout(4000)
                        await with_retries_async(lambda: self._goto(page, page.url), attempts=2)
                        continue
                    until = self._cool_down(host)
                    raise Outcome(AppStatus.FAILED, f"transient: {host} said \u201c{m.group(0)}\u201d (a temporary "
                                                    f"refusal, not a missing form); other applications there wait "
                                                    f"until {until:%H:%M} UTC")
                if LOADING_RX.search(body):
                    raise Outcome(AppStatus.FAILED, "transient: the application form never finished loading")
                if await self._open_form(page):
                    await page.wait_for_timeout(1500)
                    continue
                raise Outcome(AppStatus.FAILED, "no application form found")
            if fields and page.url != started:
                started = page.url
                await settle_start(page)
                fields = await self._fields(page) or fields
            self.db.checkpoint(job.id, app.id, Lifecycle.FORM_ANALYSIS,
                               f"step {steps}: review page" if review else f"step {steps}: {len(fields)} fields")
            if posting is None or not posting["ok"]:
                posting = await self._posting(page, job, posting)
            if not human and (kind := await self.verifier.challenge(page)):
                challenge = kind  # fill everything first: the person then only has to verify and submit
            # An upload box behind a drop area goes last and once: its notice covers the follow-up fields, and the page
            # redraws the box after taking the file.
            late = [f for f in fields if f.get("late")]
            rep = await filler.fill(page, job, [f for f in fields if not f.get("late")])
            seen = {f["id"] for f in fields}
            await self._follow_ups(page, job, filler, rep, seen)
            lost = await filler.refill(page, job, rep)
            await self._follow_ups(page, job, filler, rep, seen)
            agreement = False
            if late and not lost:
                rep.add(await filler.fill(page, job, late))
                agreement = await self._agreement(page)
                if not agreement:
                    await self._follow_ups(page, job, filler, rep, seen)
                    lost = await filler.refill(page, job, rep)
            self._check_halt(job)
            agreement = agreement or await self._agreement(page)
            self._log_trace(job, app, rep)
            total.filled.update(rep.filled)
            total.sources.update(rep.sources)
            total.errors += rep.errors
            total.confidence += rep.confidence
            total.checks += rep.checks
            app.answers = total.filled
            app.answer_sources = total.sources
            app.checks = total.checks
            if filler.conf is not None:
                app.evidence["confidence"] = {"mode": filler.conf.mode, "answers": total.confidence}
            self.db.save_application(app)
            self.db.checkpoint(job.id, app.id, Lifecycle.FORM_COMPLETION,
                               f"step {steps}: {len(total.filled)} filled, {len(rep.pending)} open")
            if rep.pending:
                uniq: dict[str, Any] = {}
                for pq in rep.pending:  # a re-rendered form can report the same question twice
                    uniq.setdefault(pq.question.strip().lower(), pq)
                rep.pending = list(uniq.values())
                self._record_pending(job, app, rep)
                raise Outcome(AppStatus.NEEDS_INPUT, f"{len(rep.pending)} question(s) need your answer: " +
                              "; ".join(p.question[:60] for p in rep.pending[:3]))
            if agreement:
                await self._person_agrees(page, job, human)
                await settle_start(page)       # the résumé is read now, and the form may be redrawn
                await self._follow_ups(page, job, filler, rep, seen)
                lost = await filler.refill(page, job, rep)
            if lost:
                raise Outcome(AppStatus.FAILED, "transient: the form kept clearing " +
                              "; ".join(x[:60] for x in lost[:3]))
            buttons = await page.evaluate(BUTTONS_JS)
            submit_btn = self._pick(buttons, SUBMIT_RX, prefer_submit_type=True)
            next_btn = self._pick(buttons, NEXT_RX)
            if next_btn and not submit_btn:
                await page.locator(sel(next_btn["id"])).click()
                await page.wait_for_timeout(1500)
                if await self._still_same_step(page, fields):
                    raise Outcome(AppStatus.NEEDS_INPUT, "portal rejected a step: " + await self._visible_errors(page))
                continue
            if not submit_btn:
                raise Outcome(AppStatus.FAILED, "could not find a submit button")
            if not total.filled and not human:
                # "Apply Now" on a posting looks like a Submit button. With nothing entered it is not the application.
                raise Outcome(AppStatus.FAILED, "no application form found: nothing on the page could be filled")
            # Every step filled with nothing left to ask: questions an earlier attempt left open no longer apply.
            if n := self.db.dismiss_questions(job.id):
                self.db.log(f"Closed {n} question(s) from an earlier attempt that this one answered", "application",
                            job_id=job.id)
            self.db.checkpoint(job.id, app.id, Lifecycle.READY_TO_SUBMIT, f"{len(total.filled)} fields filled")
            if do_submit:
                posting = await self._posting(page, job, posting)
                await self._presubmit(page, job, app, posting, human)
                if not human:
                    host = urlparse(page.url).hostname or ""
                    if challenge and self.remote_views and self.remote_views.available():
                        await self._hand_form_to_person(page, job, app, challenge, submit_btn)
                        posting = await self._posting(page, job, None)
                        await self._presubmit(page, job, app, posting, human=False)
                    elif challenge or not (self.expected_challenge(host) and self._dashboard_allowed(job, app)
                                           and self.remote_views.reserve(job.id, app.id, job.company)):
                        # A site that answered a recent Submit with a check is clicked unattended only with the
                        # dashboard slot already held for it. The form is shown only if a check follows the click,
                        # so the person never holds a second Submit button while the agent waits to click.
                        self._park_if_verification_expected(page, job, app, challenge)
            await self._submit(page, job, app, submit_btn, do_submit, human, gate)
            return
        raise Outcome(AppStatus.FAILED, "too many form steps")

    @staticmethod
    async def _settle_after_submit(page, max_s: float = 2.0) -> None:
        """Give the portal up to `max_s` to show its result (this was a fixed 2 s sleep). Returns early only when
        the page already shows both a success message and a confirmation number, so the verdict and the receipt
        are what they would have been after the full wait; anything else still gets the full wait."""
        end = time.monotonic() + max_s
        while time.monotonic() < end:
            await page.wait_for_timeout(250)
            try:
                text = await page.inner_text("body")
            except Exception:  # noqa: BLE001 - navigating: try again on the next tick
                continue
            if SUCCESS_RX.search(text) and CONF_RX.search(text):
                return

    async def _hand_form_to_person(self, page, job: Job, app: Application, challenge: str, submit_btn: dict) -> None:
        """Show the filled form on the dashboard while the person completes the check on it. The person can reach
        the portal's own Submit from there, so every way out of this that is not provably "nothing sent" is
        recorded as an uncertain submission (never retried, never offered for a second Submit)."""
        original_url = page.url
        button = await page.locator(sel(submit_btn["id"])).element_handle()
        if button is None:
            raise Outcome(AppStatus.NEEDS_HUMAN, f"{challenge} on the form: everything is filled and nothing was sent")
        # Any submit event, or a click on the Submit button (portals that send with fetch fire no submit event).
        await button.evaluate("""b => {
            window.__ipSubmitted = false;
            document.addEventListener('submit', () => { window.__ipSubmitted = true; }, true);
            document.addEventListener('click', e => { if (b.contains(e.target)) window.__ipSubmitted = true; }, true);
        }""")
        if not await self._dashboard_check(page, job, app):
            self._park_if_verification_expected(page, job, app, challenge)
        self._record_challenge(page, app, challenge, "on_form")

        async def untouched() -> bool:
            try:
                return page.url == original_url and bool(await button.evaluate(
                    "b => b.isConnected && window.__ipSubmitted === false"))
            except Exception:  # noqa: BLE001 - navigated away or closed: cannot prove nothing was sent
                return False

        try:
            await self._wait_on_form(page, job, app)
        except Outcome as o:
            if o.status is AppStatus.SUBMITTED or await untouched():
                raise
            self._uncertain_handoff(job, app)
            why = "You cancelled during the check." if o.status is AppStatus.CANCELLED else o.detail
            raise Outcome(AppStatus.UNCERTAIN, f"{why} The form may have been sent from the dashboard: "
                                               "check the portal first.") from None
        except Exception:
            self._uncertain_handoff(job, app)
            raise Outcome(AppStatus.UNCERTAIN, "The page changed during verification. Check the portal first.") from None
        finally:
            await self.remote_views.detach(job.id)
        if not await untouched():
            self._uncertain_handoff(job, app)
            raise Outcome(AppStatus.UNCERTAIN, "Form changed during verification. Check the portal first.")

    def _uncertain_handoff(self, job: Job, app: Application) -> None:
        """The person may have submitted the form themselves: block any later Submit for this role."""
        if self.db.begin_submit(app, job, may_be_sent=True):
            self.db.resolve_submit(app.id, "uncertain")

    async def _wait_on_form(self, page, job: Job, app: Application) -> None:
        """The person completes the widget. Only continue on the same, still unsubmitted form."""
        deadline = time.monotonic() + self.s.application.human_wait_minutes * 60
        clear = 0
        while time.monotonic() < deadline:
            self._check_halt(job)
            self._check_authorized(job)
            if self.remote_views.get(job.id).abandoned():
                raise Outcome(AppStatus.NEEDS_HUMAN, "Dashboard disconnected during verification.")
            present = bool(await self._fields(page))
            verdict = await self.verifier.check(page, form_still_present=present)
            if verdict.outcome == "success":
                return await self._success(page, app, verdict)
            # A filled answer token counts only after the person used the viewer: some widgets fill it themselves.
            done = not await self.verifier.challenge(page) or (
                self.remote_views.get(job.id).touched and await self.verifier.widget_solved(page))
            clear = clear + 1 if present and done else 0
            if clear >= 3:
                return
            await page.wait_for_timeout(1500)
        raise Outcome(AppStatus.NEEDS_HUMAN, "Verification was not completed in time.")

    async def _click_submit(self, page, job: Job, app: Application, btn: dict, gate) -> None:
        """The only place a live Submit is clicked: gate, write-ahead intent, click."""
        if gate is not None:
            self._check_halt(job)  # don't wait for a turn it no longer needs
            await gate()
        self._check_halt(job)  # last point at which stopping is clean: nothing has been sent yet
        self._check_authorized(job)
        if not self.db.begin_submit(app, job):
            self._check_halt(job)
            raise Outcome(AppStatus.FAILED, "duplicate: role already submitted or awaiting confirmation")
        await page.locator(sel(btn["id"])).click()

    async def _submit(self, page, job: Job, app: Application, btn: dict, do_submit: bool, human: bool, gate) -> None:
        if not do_submit:
            self._check_halt(job)
            png, _ = await self.verifier.save_receipt(page, app.id, "dry_run")
            app.screenshots.append(png)
            raise Outcome(AppStatus.DRY_RUN_OK, f"filled {len(app.answers)} fields; not submitted (dry run)")
        if human and app.evidence.get("person_submits"):
            return await self._person_submits(page, job, app)
        if human:
            # The agent clicks Submit itself; the person only completes the verification step that follows
            # (emailed code / CAPTCHA) and, if the portal asks, submits once more.
            await self._click_submit(page, job, app, btn, gate)
            await page.wait_for_timeout(800)
            self.db.log("Clicked Submit; waiting for you to finish verification in the open window", "application",
                        job_id=job.id)
            await self._await_verification(page, job, app)
            self.db.resolve_submit(app.id, "uncertain")
            await self._uncertain_evidence(page, app)
            raise Outcome(AppStatus.UNCERTAIN, "Submit clicked but no confirmation within the wait window; "
                                               "check your email/portal, then mark it submitted or retry")
        await self._click_submit(page, job, app, btn, gate)
        try:
            await page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:  # noqa: BLE001
            pass
        await self._settle_after_submit(page)
        v = await self.verifier.check(page, form_still_present=bool(await self._fields(page)))
        if v.outcome == "success":
            return await self._success(page, app, v)
        if v.outcome == "captcha" and await self._dashboard_check(page, job, app):
            kind = v.kinds[0] if v.kinds else "human verification"
            self._record_challenge(page, app, kind, "after_submit")
            await self._await_verification(page, job, app, observe_only=True)
            # A lost confirmation after the person's interaction must never trigger a replay.
            self.db.resolve_submit(app.id, "uncertain")
            await self._uncertain_evidence(page, app)
            raise Outcome(AppStatus.UNCERTAIN, "Verification ended without confirmation. Check the portal first.")
        if v.outcome in {"captcha", "expired", "validation_error"}:
            # The portal refused the form (or demands verification first): nothing was accepted.
            self.db.resolve_submit(app.id, "not_submitted")
        if v.outcome == "captcha":
            kind = v.kinds[0] if v.kinds else "human verification"
            self._record_challenge(page, app, kind, "after_submit")
            raise Outcome(AppStatus.NEEDS_HUMAN, f"{kind} after Submit: the application is filled and nothing was "
                                                 "sent. Press Verify (side panel or Needs Attention): InternPilot "
                                                 "opens it, you complete the check, and it submits")
        if v.outcome == "expired":
            raise Outcome(AppStatus.EXPIRED, v.detail)
        if v.outcome == "validation_error":
            raise Outcome(AppStatus.NEEDS_INPUT, "portal validation: " + await self._visible_errors(page))
        self.db.resolve_submit(app.id, "uncertain")
        await self._uncertain_evidence(page, app, v.detail)
        raise Outcome(AppStatus.UNCERTAIN, f"Submit clicked but no confirmation found: {v.detail[:150]}")

    async def _success(self, page, app: Application, v) -> None:
        png, txt = await self.verifier.save_receipt(page, app.id, "confirmation")
        app.screenshots.append(png)
        app.receipt_path = txt
        app.confirmation = v.confirmation
        app.evidence["verification"] = {"verdict": "confirmed", "kinds": list(v.kinds), "message": v.detail[:300],
                                        "confirmation": v.confirmation, "url": page.url[:500], "receipt": txt,
                                        "screenshot": png, "at": utcnow().isoformat()}
        self.db.resolve_submit(app.id, "confirmed")
        raise Outcome(AppStatus.SUBMITTED, f"confirmed: {v.detail[:120]}")

    async def _uncertain_evidence(self, page, app: Application, seen: str = "") -> None:
        """What the page showed after Submit when nothing confirmed it: kept so the person can judge."""
        try:
            png, txt = await self.verifier.save_receipt(page, app.id, "after_submit")
            app.screenshots.append(png)
            app.receipt_path = txt
            url = page.url
        except Exception:  # noqa: BLE001 - the page may be gone
            png = txt = url = None
        app.evidence["verification"] = {"verdict": "uncertain", "kinds": [], "message": (seen or "")[:300],
                                        "url": (url or "")[:500], "receipt": txt, "screenshot": png,
                                        "at": utcnow().isoformat()}

    async def _await_verification(self, page, job: Job, app: Application, observe_only: bool = False) -> None:
        """Guided session after Submit: wait while the person completes the check, and submit again once it is done
        if the portal needs a second click (an image CAPTCHA that cleared, an emailed code typed into its box).
        Returns when the wait window ends; a confirmation ends the attempt as SUBMITTED."""
        deadline = time.time() + self.s.application.human_wait_minutes * 60
        clicks, seen, cleared_at, typed, typed_at = 0, None, None, "", 0.0
        while time.time() < deadline:
            if self.halted():
                return  # A Submit click is already outstanding. The caller marks it uncertain.
            try:
                v = await self.verifier.check(page, form_still_present=True)
                if v.outcome == "success":
                    return await self._success(page, app, v)
                if observe_only:
                    # The first click is outstanding. A disappearing widget is not proof of rejection.
                    if (self.remote_views.get(job.id).abandoned() or not self.db.authorization(job.id)
                            or self.s.forced.get("dry_run") or v.outcome in {"expired", "validation_error"}):
                        return
                    await page.wait_for_timeout(1000)
                    continue
                kind = await self.verifier.challenge(page)
                code = (await page.evaluate(CODE_INPUT_JS)).strip() if kind == "emailed security code" else ""
            except Outcome:
                raise
            except Exception:  # noqa: BLE001 - mid-navigation
                if page.is_closed():
                    return
                await page.wait_for_timeout(1500)
                continue
            now = time.time()
            again = False
            if kind and kind != "emailed security code":
                seen, cleared_at = kind, None
            elif seen and cleared_at is None:
                cleared_at = now
            elif seen and cleared_at and now - cleared_at >= 5:
                again = True  # the check is gone, the form is still here and nothing confirmed: send it
            if len(code) >= 6:
                if code != typed:
                    typed, typed_at = code, now
                elif now - typed_at >= 3:
                    again = True  # the person typed the emailed code and stopped: submit it for them
            if again and clicks == 0:
                buttons = await page.evaluate(BUTTONS_JS)
                btn = self._pick(buttons, SUBMIT_RX, prefer_submit_type=True) or \
                    self._pick(buttons, re.compile(r"^(verify|confirm|continue)$", re.I))
                if btn and await self._fields(page):
                    # A human handoff can take minutes. Never act on stale consent or an old page verdict.
                    if (self.s.forced.get("dry_run") or not self.db.authorization(job.id)
                            or self.db.intent_state(app.id) != "pending"):
                        return  # caller records an uncertain outcome, never an automatic retry
                    latest = await self.verifier.check(page, form_still_present=True)
                    if latest.outcome == "success":
                        return await self._success(page, app, latest)
                    if latest.outcome == "captcha" and not code:
                        cleared_at = None
                        continue
                    if latest.outcome in {"expired", "validation_error"}:
                        return
                    if self.halted() or not self.db.authorization(job.id):
                        return
                    clicks += 1
                    self.db.log(f"Verification done on {job.company}; submitting", "application", job_id=job.id)
                    try:  # a button the portal disabled while it submits by itself is left alone
                        await page.locator(sel(btn["id"])).click(timeout=5000)
                    except Exception:  # noqa: BLE001
                        pass
                    await self._settle_after_submit(page, 4.0)
                seen, cleared_at, typed_at = None, None, now
            await page.wait_for_timeout(2000)

    # ------------------------------------------------------------ obstacles: busy portals, expected verification
    def _hosts(self, key: str) -> dict[str, Any]:
        try:
            return json.loads(self.db.get_state(key) or "{}")
        except ValueError:
            return {}

    def _cooling(self, host: str):  # noqa: ANN202 - datetime | None
        from datetime import datetime

        until = self._hosts("host_cooldown").get(host)
        if not until:
            return None
        t = datetime.fromisoformat(until)
        return t if t > utcnow() else None

    def _cool_down(self, host: str):  # noqa: ANN202 - datetime
        until = utcnow() + BUSY_COOLDOWN
        hosts = {h: t for h, t in self._hosts("host_cooldown").items() if t > utcnow().isoformat()}
        hosts[host] = until.isoformat()
        self.db.set_state("host_cooldown", json.dumps(hosts))
        return until

    def _record_challenge(self, page, app: Application, kind: str, stage: str) -> None:
        """Keep what blocked this application with it, and remember sites whose CAPTCHA appears at Submit so the
        next applications there are not sent into it again (an emailed code is per application: not remembered)."""
        host = urlparse(page.url).hostname or ""
        app.evidence["challenge"] = {"kind": kind, "stage": stage, "host": host, "url": page.url[:500],
                                     "at": utcnow().isoformat()}
        self.db.save_application(app)
        if kind != "emailed security code" and stage == "after_submit":
            hosts = self._hosts("challenge_hosts")
            prev = hosts.get(host) or {}
            hosts[host] = {"kind": kind, "at": utcnow().isoformat(), "count": int(prev.get("count", 0)) + 1}
            self.db.set_state("challenge_hosts", json.dumps(hosts))

    def expected_challenge(self, host: str) -> dict | None:
        """A CAPTCHA this site showed at Submit within CHALLENGE_MEMORY, if any."""
        from datetime import datetime

        h = self._hosts("challenge_hosts").get(host)
        if not h:
            return None
        try:
            fresh = utcnow() - datetime.fromisoformat(h["at"]) < CHALLENGE_MEMORY
        except (KeyError, ValueError):
            return None
        return h if fresh else None

    def _park_if_verification_expected(self, page, job: Job, app: Application, on_form: str | None) -> None:
        """Right before an unattended Submit: a CAPTCHA on the form, or a site that answered the last Submit with
        one, means a person has to verify. Stop here with everything filled; nothing has been sent."""
        host = urlparse(page.url).hostname or ""
        seen = self.expected_challenge(host)
        if on_form:
            self._record_challenge(page, app, on_form, "on_form")
            raise Outcome(AppStatus.NEEDS_HUMAN, f"{on_form} on the form: everything is filled and nothing was sent. "
                                                 "Press Verify (side panel or Needs Attention): InternPilot opens it, "
                                                 "you complete the check, and it submits")
        if seen:
            self._record_challenge(page, app, seen["kind"], "expected")
            raise Outcome(AppStatus.NEEDS_HUMAN, f"ready to submit: {host} answered a recent Submit with a "
                                                 f"{seen['kind']}, so InternPilot doesn't set it off again "
                                                 "unattended. Press Verify: it opens the filled form, submits, and "
                                                 "you complete the check")

    @staticmethod
    async def _body(page) -> str:
        try:
            return await page.inner_text("body")
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------ Auto Submit checks
    async def _posting(self, page, job: Job, prev: dict | None) -> dict:
        """Check the page against the posting; a confirmation seen on an earlier step stays (wizards drop the
        title on later steps) as long as the form is still on the same site."""
        try:
            text = f"{await page.title()}\n{(await page.inner_text('body'))[:20000]}"
        except Exception:  # noqa: BLE001
            text = ""
        now = posting_match(text, page.url, job)
        if prev and prev.get("ok"):
            return {**prev, "same_site": now["same_site"], "url": now["url"],
                    "ok": now["same_site"] or now["ok"]}
        return now

    def _check_authorized(self, job: Job) -> None:
        """Last look before the click: turning Auto Submit off revokes authorizations, in any process."""
        if self.s.forced.get("dry_run"):
            raise Outcome(AppStatus.DRY_RUN_OK, "dry run was forced before Submit: filled, not submitted")
        if self.db.authorization(job.id) is None:
            raise Outcome(AppStatus.DRY_RUN_OK, "Auto Submit was turned off (authorization withdrawn) before "
                                                "Submit: filled, not submitted")

    async def _presubmit(self, page, job: Job, app: Application, posting: dict | None, human: bool) -> None:
        """Run every pre-submit check; pause this application (never the batch) on the first kind that fails."""
        fields = await page.evaluate(SCAN_JS)
        problems = presubmit_problems(job, app, self.pa, app.resume_path or self.s.application.resume_path, fields,
                                      posting, self.s.application.confidence.mode == "enforce")
        body = ""
        try:  # the form itself (and what it embeds or links to), not the job description around it
            body = (await page.evaluate(FORM_TEXT_JS))[:20000]
        except Exception:  # noqa: BLE001
            pass
        ats = detect_ats(job.apply_url or job.url)
        host = urlparse(page.url).hostname or ""
        manual = ats in MANUAL_SUBMIT or any(h in host for h in ("linkedin.", "joinrunway.", "myworkdayjobs."))
        if manual:
            problems.append(("manual", f"{ats if ats in MANUAL_SUBMIT else host} applications are submitted by you, "
                                       "not automatically"))
        if (m := ASSESSMENT_RX.search(body)) and not manual:
            problems.append(("assessment", f"the form includes an employer assessment ({m.group(0)[:40]})"))
        dup = self.db.already_submitted(job)
        if dup:
            problems.append(("duplicate", "this role was already submitted or is awaiting confirmation"))
        if self.db.authorization(job.id) is None:
            problems.append(("authorization", "not in an authorized Apply batch"))
        app.evidence["posting"] = posting or {}
        app.evidence["checks"] = {"at": utcnow().isoformat(), "passed": not problems,
                                  "problems": [{"kind": k, "message": m} for k, m in problems]}
        self.db.save_application(app)
        if not problems:
            self.db.log(f"Pre-submit checks passed for {job.company}", "application", job_id=job.id)
            return
        kinds = {k for k, _ in problems}
        detail = "; ".join(m for _, m in problems)[:400]
        if "duplicate" in kinds:
            raise Outcome(AppStatus.FAILED, f"duplicate: {detail}")
        if "authorization" in kinds:
            raise Outcome(AppStatus.DRY_RUN_OK, f"filled, not submitted: {detail}")
        if kinds <= {"required", "confidence"} and not (human and "confidence" in kinds) and \
                ("required" in kinds or app.checks):
            # Something required is still blank, or an answer is marked "Check this": ask like any open question;
            # answering the last one resumes the job with the same authorization.
            for p in app.checks if "confidence" in kinds else []:
                self.db.add_question(PendingQuestion(job_id=job.id, application_id=app.id, question=p.question,
                                                     field_type=p.field_type, options=p.options, reason=p.reason,
                                                     answer=p.proposed))
            for f in required_empty(fields):
                self.db.add_question(PendingQuestion(job_id=job.id, application_id=app.id,
                                                     question=f.get("label") or "Required field",
                                                     field_type=f.get("kind", "text"),
                                                     options=f.get("options") or [], reason="unknown"))
            raise Outcome(AppStatus.NEEDS_INPUT, detail)
        if human and kinds <= {"manual", "assessment", "posting", "profile", "answers", "confidence"}:
            # The person is at the window: they look the form over (or do the assessment) and press Submit.
            app.evidence["person_submits"] = True
            self.db.log(f"{job.company}: {detail}. Review the form and press Submit yourself", "application",
                        "warn", job.id)
            return
        raise Outcome(AppStatus.NEEDS_HUMAN, f"paused before Submit: {detail}. Open the browser from Needs "
                                             "Attention to review and submit it")

    async def _person_submits(self, page, job: Job, app: Application) -> None:
        """Guided session where the person presses Submit: watch for the confirmation and record it."""
        if not self.db.begin_submit(app, job):
            self._check_halt(job)
            raise Outcome(AppStatus.FAILED, "duplicate: role already submitted or awaiting confirmation")
        deadline = time.time() + self.s.application.human_wait_minutes * 60
        while time.time() < deadline:
            try:
                v = await self.verifier.check(page, form_still_present=True)
                if v.outcome == "success":
                    return await self._success(page, app, v)
            except Outcome:
                raise
            except Exception:  # noqa: BLE001 - mid-navigation
                pass
            await page.wait_for_timeout(3000)
        if await self._fields(page):
            self.db.resolve_submit(app.id, "not_submitted")  # the form is still there: it was not sent
            raise Outcome(AppStatus.NEEDS_HUMAN, "not submitted within the wait window; open the browser again")
        self.db.resolve_submit(app.id, "uncertain")
        await self._uncertain_evidence(page, app)
        raise Outcome(AppStatus.UNCERTAIN, "the form was sent but no confirmation appeared; check your email")

    # ------------------------------------------------------------ helpers
    async def _goto(self, page, url: str):
        try:
            resp = await page.goto(url, wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001
            if classify(e) is TransientError:
                raise TransientError(str(e)) from e
            raise
        if resp is not None and resp.status in (403, 429, 503):
            # Cloudflare answers its bot check with 403/429/503; retrying never clears it, a person does.
            await page.wait_for_timeout(1500)
            if await self.verifier.challenge_page(page):
                return resp
        if resp is not None and (resp.status >= 500 or resp.status == 429):
            raise TransientError(f"HTTP {resp.status} from {url}")
        return resp

    @staticmethod
    async def _decline_cookies(page) -> None:
        """Pick the most privacy-preserving choice on a cookie banner, if one is showing."""
        for rx in (r"^(necessary only|only necessary|reject all|decline( all)?|essential only|"
                   r"use necessary cookies only|reject non-essential)$",):
            btn = page.get_by_role("button", name=re.compile(rx, re.I))
            try:
                if await btn.count() and await btn.first.is_visible():
                    await btn.first.click(timeout=2000)
                    await page.wait_for_timeout(300)
            except Exception:  # noqa: BLE001 - banner vanished or not clickable; harmless
                pass

    @staticmethod
    async def _fields(page) -> list[dict]:
        fields = await page.evaluate(SCAN_JS)
        # A lone search/newsletter box is not an application form.
        meaningful = [f for f in fields if f["kind"] in {"file", "textarea", "select", "radio", "combobox"}
                      or re.search(r"name|mail|phone", f.get("label") or "", re.I)]
        return fields if meaningful else []

    @staticmethod
    def _pick(buttons: list[dict], rx: re.Pattern, prefer_submit_type: bool = False) -> dict | None:
        hits = [b for b in buttons if rx.search(b["text"]) and b["tag"] != "a" or
                (rx.search(b["text"]) and b["tag"] == "a" and not b["href"].startswith("http"))]
        if prefer_submit_type:
            typed = [b for b in hits if b["type"] == "submit"]
            if typed:
                return typed[-1]
        return hits[-1] if hits else None

    async def _review_step(self, page) -> bool:
        """A page after filled steps that shows no fields but a Submit or Next button (a "Review your
        application" step): carry on to the buttons instead of reporting a missing form."""
        try:
            if await page.evaluate(SCAN_JS):
                return False  # any visible input at all (a signature, a date, a certification box) gets filled first
            buttons = await page.evaluate(BUTTONS_JS)
        except Exception:  # noqa: BLE001 - navigating
            return False
        return bool(self._pick(buttons, SUBMIT_RX, prefer_submit_type=True) or self._pick(buttons, NEXT_RX))

    async def _click_button(self, page, rx: re.Pattern) -> bool:
        for b in await page.evaluate(BUTTONS_JS):
            if rx.search(b["text"]):
                if b["tag"] == "a" and b["href"].startswith("http"):
                    await page.goto(b["href"], wait_until="domcontentloaded")
                else:
                    await page.locator(sel(b["id"])).click()
                return True
        return False

    async def _open_form(self, page) -> bool:
        """Follow the posting's own Apply button to the form."""
        if await self._click_button(page, APPLY_ENTRY_RX):
            return True
        # SmartRecruiters words the button in the posting's language; its link is the same in all of them.
        link = page.locator('a[href*="/oneclick-ui/company/"]')
        href = await link.first.evaluate("a => a.origin === location.origin ? a.href : ''") if await link.count() else ""
        if href:
            await page.goto(href, wait_until="domcontentloaded")
        return bool(href)

    @staticmethod
    async def _close_notice(page) -> None:
        try:
            if await page.evaluate(CLOSE_NOTICE_JS):
                await page.wait_for_timeout(300)
        except Exception:  # noqa: BLE001 - navigating, or the notice went by itself
            pass

    async def _identity_step(self, page, fields: list[dict]) -> bool:
        """Only an email address or a code is asked for, to establish who is applying: not yet the application."""
        if any(f["kind"] in {"file", "textarea", "select", "radio", "combobox"}
               or re.search(r"\bname\b|phone", f.get("label") or "", re.I) for f in fields):
            return False
        return bool(IDENTITY_RX.search(await self._body(page)))

    async def _person_identifies(self, page, job: Job, human: bool) -> None:
        host = urlparse(page.url).hostname or "the portal"
        if human:
            self.db.log(f"Waiting for you to confirm your email on {host} in the open window", "application",
                        job_id=job.id)

            async def done() -> bool:
                fields = await self._fields(page)
                return bool(fields) and not await self._identity_step(page, fields)

            if await self._wait_for_person(page, job, done):
                return
            raise Outcome(AppStatus.NEEDS_HUMAN, f"confirm your email on {host}: not completed in time")
        raise Outcome(AppStatus.NEEDS_HUMAN, f"confirm your email on {host}: open the browser, accept the site's "
                                             "terms and enter any code it emails you; InternPilot fills in the rest")

    @staticmethod
    async def _follow_ups(page, job: Job, filler: FormFiller, rep: FillReport, seen: set) -> None:
        """Answers can reveal follow-up fields (e.g. race after "Hispanic/Latino: No")."""
        for _ in range(3):
            await page.wait_for_timeout(300)
            extra = [f for f in await page.evaluate(SCAN_JS) if f["id"] not in seen]
            if not extra:
                return
            seen |= {f["id"] for f in extra}
            rep.add(await filler.fill(page, job, [f for f in extra if not f.get("late")]))

    @staticmethod
    async def _agreement(page) -> bool:
        try:
            return bool(await page.evaluate(AGREEMENT_JS))
        except Exception:  # noqa: BLE001 - navigating
            return False

    async def _person_agrees(self, page, job: Job, human: bool) -> None:
        host = urlparse(page.url).hostname or "the portal"
        if human:
            self.db.log(f"Waiting for you to answer the notice on {host} in the open window", "application", job_id=job.id)

            async def done() -> bool:
                return not await self._agreement(page)

            if await self._wait_for_person(page, job, done):
                return
        raise Outcome(AppStatus.NEEDS_HUMAN, f"agree to the notice on {host}: open the browser, read it and accept it if "
                                             "you agree; the rest of the form is filled in for you")

    async def _still_same_step(self, page, before: list[dict]) -> bool:
        after = await self._fields(page)
        return bool(after) and [f["label"] for f in after] == [f["label"] for f in before] and \
            bool(re.search(r"required|please|invalid", await page.inner_text("body"), re.I))

    @staticmethod
    async def _visible_errors(page) -> str:
        try:
            errs = page.locator("[role=alert], .error, .field-error, [class*='error'], [aria-invalid=true]")
            texts = [t.strip() for t in await errs.all_inner_texts() if t.strip()][:5]
            return "; ".join(texts)[:300] or "unknown validation error"
        except Exception:  # noqa: BLE001
            return "unknown validation error"

    async def _login_if_needed(self, page, job: Job, human: bool = False) -> None:
        pw = page.locator("input[type=password]")
        if await pw.count() == 0 or not await pw.first.is_visible():
            return
        host = urlparse(page.url).hostname or ""
        domain = ".".join(host.split(".")[-2:])
        cred = get_credential(host) or get_credential(domain)
        if not cred and human:
            # The person is at the window: they sign in (or create the portal account) themselves; InternPilot
            # never types a password it was not given. Continue once the sign-in form is gone.
            self.db.log(f"Waiting for you to sign in on {host} in the open window", "application", job_id=job.id)
            if await self._wait_for_person(page, job, lambda: self._no_password(page)):
                await page.wait_for_timeout(1500)
                return
            raise Outcome(AppStatus.NEEDS_LOGIN, f"sign-in on {host} was not completed in time")
        if not cred:
            raise Outcome(AppStatus.NEEDS_LOGIN, f"sign-in required on {host}: open the browser from Needs "
                          f"Attention and sign in once (InternPilot never creates accounts or types passwords)")
        user, secret = cred
        email = page.locator("input[type=email], input[name*=user i], input[name*=email i], input[id*=email i]")
        if await email.count():
            await email.first.fill(user)
        await pw.first.fill(secret)
        if not await self._click_button(page, re.compile(r"^(sign in|log in|login|continue)$", re.I)):
            await pw.first.press("Enter")
        await page.wait_for_timeout(3000)
        pw2 = page.locator("input[type=password]")
        if await pw2.count() and await pw2.first.is_visible():
            raise Outcome(AppStatus.NEEDS_LOGIN, f"stored credentials rejected on {host}")

    async def _wait_for_person(self, page, job: Job, done) -> bool:
        """Poll `done()` (an async predicate) while the person works in the visible window."""
        deadline = time.time() + self.s.application.human_wait_minutes * 60
        while time.time() < deadline:
            self._check_halt(job)
            try:
                if await done():
                    return True
            except Outcome:
                raise
            except Exception:  # noqa: BLE001 - mid-navigation
                pass
            await page.wait_for_timeout(2000)
        return False

    async def _no_captcha(self, page) -> bool:
        return not await self.verifier.challenge_page(page)

    @staticmethod
    async def _no_password(page) -> bool:
        pw = page.locator("input[type=password]")
        return await pw.count() == 0 or not await pw.first.is_visible()

    def _check_halt(self, job: Job) -> None:
        if self.db.cancel_requested(job.id):
            raise Outcome(AppStatus.CANCELLED, CANCELLED)
        if self.halted():
            raise Outcome(AppStatus.FAILED, "stopped by the user before Submit; back in the queue",
                          JobStatus.QUEUED_AUTO)

    def _log_trace(self, job: Job, app: Application, rep: FillReport) -> None:
        """How each field of this step was resolved, for the internal autonomy metrics."""
        try:
            self.db.log_questions([{"job_id": job.id, "application_id": app.id, "company": job.company, **t}
                                   for t in rep.trace])
        except Exception as e:  # noqa: BLE001 - metrics must never fail an application
            self.db.log(f"Could not record question metrics: {e}", "application", "warn", job.id)

    def _record_pending(self, job: Job, app: Application, rep: FillReport) -> None:
        # This attempt saw the form as it is now: questions left open by an earlier attempt that this one could
        # answer (or that the form no longer asks) must not linger in Needs Attention.
        still = {p.question for p in rep.pending}
        self.db.dismiss_questions(job.id, keep=still)
        for p in rep.pending:
            self.db.add_question(PendingQuestion(job_id=job.id, application_id=app.id, question=p.question,
                                                 field_type=p.field_type, options=p.options, reason=p.reason,
                                                 answer=p.proposed))

    def _finish(self, job: Job, app: Application, status: AppStatus, detail: str,
                job_status: JobStatus | None = None) -> Application:
        # A cancel can land while a step is ending some other way (a question, an error, a finished dry run): it still
        # wins, unless Submit may have been clicked or the role is closed or already applied to.
        settled = {JobStatus.DUPLICATE, *PROTECTED}
        if status == AppStatus.CANCELLED or (
                status not in {AppStatus.SUBMITTED, AppStatus.UNCERTAIN, AppStatus.EXPIRED}
                and job_status not in settled and self.db.cancel_requested(job.id)):
            status, detail, job_status = AppStatus.CANCELLED, CANCELLED, self.db.status_before_apply(job.id)
            job.retry_count, job.next_attempt_at = 0, None
            self.db.dismiss_questions(job.id)
        if status == AppStatus.FAILED and job_status is None and detail.startswith("transient"):
            # Bounded retry with exponential backoff; past max_retries the job lands in FAILED (dead letter).
            cfg = self.s.application
            if job.retry_count < cfg.max_retries:
                job.retry_count += 1
                job.next_attempt_at = utcnow() + retry_delay(job.retry_count, cfg.retry_base_minutes,
                                                             cfg.retry_max_minutes)
                job_status = JobStatus.RETRY_SCHEDULED
                detail += f" (retry {job.retry_count}/{cfg.max_retries} at {job.next_attempt_at:%H:%M} UTC)"
            else:
                detail += f" (dead letter: {cfg.max_retries} retries used)"
        app.status = status
        app.finished_at = utcnow()
        app.error = None if status in (AppStatus.SUBMITTED, AppStatus.DRY_RUN_OK) else detail
        self.db.save_application(app)
        job.status = job_status or {
            AppStatus.SUBMITTED: JobStatus.SUBMITTED, AppStatus.DRY_RUN_OK: JobStatus.DRY_RUN_OK,
            AppStatus.NEEDS_INPUT: JobStatus.NEEDS_INPUT, AppStatus.NEEDS_HUMAN: JobStatus.NEEDS_HUMAN,
            AppStatus.NEEDS_LOGIN: JobStatus.NEEDS_LOGIN, AppStatus.EXPIRED: JobStatus.EXPIRED,
            AppStatus.FAILED: JobStatus.FAILED, AppStatus.RUNNING: JobStatus.APPLYING,
            AppStatus.UNCERTAIN: JobStatus.SUBMIT_UNCERTAIN, AppStatus.CANCELLED: JobStatus.QUEUED_REVIEW,
        }[status]
        self.db.save_job(job, actor="user" if status == AppStatus.CANCELLED else "system", reason=detail)
        level = "info" if status in (AppStatus.SUBMITTED, AppStatus.DRY_RUN_OK, AppStatus.CANCELLED) else "warn"
        self.db.log(f"{status.value.upper()}: {job.title} @ {job.company} — {detail}", "application", level, job.id,
                    {"application_id": app.id, "confirmation": app.confirmation})
        return app


def account_required(job: Job) -> bool:
    return detect_ats(job.apply_url or job.url) in ACCOUNT_REQUIRED
