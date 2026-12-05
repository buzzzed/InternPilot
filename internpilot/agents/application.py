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
"""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..ats.forms import APPLY_ENTRY_RX, BUTTONS_JS, NEXT_RX, SCAN_JS, SUBMIT_RX, FillReport, FormFiller, sel
from ..browser import AsyncBrowserManager, get_credential
from ..config import Settings
from ..core.lifecycle import PROTECTED, Lifecycle, retry_delay
from ..db import Database
from ..llm import CURRENT_JOB
from ..models import Application, AppStatus, Job, JobStatus, PendingQuestion, utcnow
from ..sources.base import ACCOUNT_REQUIRED, detect_ats
from .profile import ProfileAgent
from .recovery import TransientError, classify, with_retries_async
from .resolver import QuestionResolver
from .responses import ResponseAgent
from .verification import CONF_RX, EXPIRED_RX, SUCCESS_RX, VerificationAgent


def application_url(job: Job) -> str:
    url = job.apply_url or job.url
    ats = detect_ats(url)
    path = urlparse(url).path.rstrip("/")
    if ats == "lever" and not path.endswith("/apply"):
        return url.split("?")[0].rstrip("/") + "/apply"
    if ats == "ashby" and not path.endswith("/application"):
        return url.split("?")[0].rstrip("/") + "/application"
    return url


class Outcome(Exception):
    """Internal control flow: terminate the attempt with a status."""

    def __init__(self, status: AppStatus, detail: str = "", job_status: JobStatus | None = None):
        super().__init__(detail)
        self.status = status
        self.job_status = job_status
        self.detail = detail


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

    # ------------------------------------------------------------ entry points
    def apply(self, job: Job, submit: bool | None = None, human: bool = False) -> Application:
        """Synchronous facade: one application in its own short-lived browser (headed when `human`)."""
        return asyncio.run(self._apply_standalone(job, submit, human))

    async def _apply_standalone(self, job: Job, submit: bool | None, human: bool) -> Application:
        bm = AsyncBrowserManager(self.s.storage_state_path, headless=self.s.application.headless and not human,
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
        prior = self.db.list_applications(job.id)
        app = Application(job_id=job.id, ats=detect_ats(job.apply_url or job.url), dry_run=not do_submit,
                          attempt=len(prior) + 1)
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
        self.db.save_job(job)
        self.db.log(f"Applying ({'live' if do_submit else 'dry run'}): {job.title} @ {job.company}",
                    "application", job_id=job.id)
        if not Path(cfg.resume_path).exists():
            return self._finish(job, app, AppStatus.FAILED, f"resume not found at {cfg.resume_path}")

        self.inflight.add(job.id)
        ctx_token = CURRENT_JOB.set(job.id)  # LLM usage made for this application is attributed to it
        page = None
        try:
            async with browser.context() as ctx:
                try:
                    page = await ctx.new_page()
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
                    if human and "has been closed" in str(e):
                        # The person closed the assist window before Submit: keep it in their queue.
                        return self._finish(job, app, AppStatus.NEEDS_HUMAN, "assist window closed before submitting")
                    if page is not None:
                        try:
                            png, _ = await self.verifier.save_receipt(page, app.id, "error")
                            app.screenshots.append(png)
                        except Exception:  # noqa: BLE001
                            pass
                    kind = "transient" if classify(e) is TransientError else "permanent"
                    return self._finish(job, app, AppStatus.FAILED, f"{kind}: {type(e).__name__}: {str(e)[:300]}")
        except Exception as e:  # noqa: BLE001 - browser failed to start / context creation failed
            if job.status == JobStatus.APPLYING:
                return self._finish(job, app, AppStatus.FAILED, f"transient: browser: {type(e).__name__}: {str(e)[:200]}")
            raise
        finally:
            CURRENT_JOB.reset(ctx_token)
            self.inflight.discard(job.id)

    # ------------------------------------------------------------ flow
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

        filler = FormFiller(self.pa, self.ra, self.s.application.resume_path, self.s.application.attestations,
                            cover_letter_factory=lambda: self.ra.cover_letter(job, self.s.data_path / "generated"),
                            resolver=self.resolver)
        total = FillReport()
        steps = 0
        while steps < self.s.application.max_form_steps:
            steps += 1
            self._check_halt()
            await self._login_if_needed(page, job, human)
            await self._decline_cookies(page)
            fields = await self._fields(page)
            for _ in range(20):  # many portals render the form client-side ("Fetching application form…")
                if fields:
                    break
                await page.wait_for_timeout(500)
                fields = await self._fields(page)
            if not fields:
                # A full-page bot check (Cloudflare "Verify you are human" on Workday, hCaptcha walls) hides the
                # form entirely: that is a job for the person, not "no application form".
                if await self.verifier.challenge_page(page):
                    host = urlparse(page.url).hostname or "the portal"
                    if not human:
                        raise Outcome(AppStatus.NEEDS_HUMAN, f"security check on {host}: open the browser and "
                                                             "complete it; the application continues by itself")
                    self.db.log(f"Waiting for you to complete the security check on {host}", "application",
                                job_id=job.id)
                    if not await self._wait_for_person(page, lambda: self._no_captcha(page)):
                        raise Outcome(AppStatus.NEEDS_HUMAN, f"security check on {host} was not completed in time")
                    steps -= 1  # the challenge was not a form step
                    continue
                if await self._click_button(page, APPLY_ENTRY_RX):
                    await page.wait_for_timeout(1500)
                    continue
                raise Outcome(AppStatus.FAILED, "no application form found")
            self.db.checkpoint(job.id, app.id, Lifecycle.FORM_ANALYSIS, f"step {steps}: {len(fields)} fields")
            if await self.verifier.has_captcha(page) and not human:
                raise Outcome(AppStatus.NEEDS_HUMAN, "CAPTCHA before submit")
            rep = await filler.fill(page, job, fields)
            seen = {f["id"] for f in fields}
            for _ in range(3):  # answers can reveal follow-up fields (e.g. race after "Hispanic/Latino: No")
                await page.wait_for_timeout(300)
                extra = [f for f in await page.evaluate(SCAN_JS) if f["id"] not in seen]
                if not extra:
                    break
                seen |= {f["id"] for f in extra}
                more = await filler.fill(page, job, extra)
                rep.filled.update(more.filled)
                rep.sources.update(more.sources)
                rep.errors += more.errors
                rep.pending += more.pending
                rep.trace += more.trace
            self._log_trace(job, app, rep)
            total.filled.update(rep.filled)
            total.sources.update(rep.sources)
            total.errors += rep.errors
            app.answers = total.filled
            app.answer_sources = total.sources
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
            self.db.checkpoint(job.id, app.id, Lifecycle.READY_TO_SUBMIT, f"{len(total.filled)} fields filled")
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

    async def _click_submit(self, page, job: Job, app: Application, btn: dict, gate) -> None:
        """The only place a live Submit is clicked: gate, write-ahead intent, click."""
        if gate is not None:
            await gate()
        self._check_halt()  # last point at which stopping is clean: nothing has been sent yet
        if not self.db.begin_submit(app, job):
            raise Outcome(AppStatus.FAILED, "duplicate: role already submitted or awaiting confirmation")
        await page.locator(sel(btn["id"])).click()

    async def _submit(self, page, job: Job, app: Application, btn: dict, do_submit: bool, human: bool, gate) -> None:
        if not do_submit:
            png, _ = await self.verifier.save_receipt(page, app.id, "dry_run")
            app.screenshots.append(png)
            raise Outcome(AppStatus.DRY_RUN_OK, f"filled {len(app.answers)} fields; not submitted (dry run)")
        if human:
            # The agent clicks Submit itself; the person only completes the verification step that follows
            # (emailed code / CAPTCHA) and, if the portal asks, submits once more.
            await self._click_submit(page, job, app, btn, gate)
            await page.wait_for_timeout(2500)
            self.db.log("Clicked Submit; waiting for you to finish verification in the open window", "application",
                        job_id=job.id)
            deadline = time.time() + self.s.application.human_wait_minutes * 60
            while time.time() < deadline:
                v = await self.verifier.check(page, form_still_present=True)
                if v.outcome == "success":
                    return await self._success(page, app, v)
                await page.wait_for_timeout(3000)
            self.db.resolve_submit(app.id, "uncertain")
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
        if v.outcome in {"captcha", "expired", "validation_error"}:
            # The portal refused the form (or demands verification first): nothing was accepted.
            self.db.resolve_submit(app.id, "not_submitted")
        if v.outcome == "captcha":
            raise Outcome(AppStatus.NEEDS_HUMAN, v.detail)
        if v.outcome == "expired":
            raise Outcome(AppStatus.EXPIRED, v.detail)
        if v.outcome == "validation_error":
            raise Outcome(AppStatus.NEEDS_INPUT, "portal validation: " + await self._visible_errors(page))
        self.db.resolve_submit(app.id, "uncertain")
        raise Outcome(AppStatus.UNCERTAIN, f"Submit clicked but no confirmation found: {v.detail[:150]}")

    async def _success(self, page, app: Application, v) -> None:
        png, txt = await self.verifier.save_receipt(page, app.id, "confirmation")
        app.screenshots.append(png)
        app.receipt_path = txt
        app.confirmation = v.confirmation
        self.db.resolve_submit(app.id, "confirmed")
        raise Outcome(AppStatus.SUBMITTED, f"confirmed: {v.detail[:120]}")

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

    async def _click_button(self, page, rx: re.Pattern) -> bool:
        for b in await page.evaluate(BUTTONS_JS):
            if rx.search(b["text"]):
                if b["tag"] == "a" and b["href"].startswith("http"):
                    await page.goto(b["href"], wait_until="domcontentloaded")
                else:
                    await page.locator(sel(b["id"])).click()
                return True
        return False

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
            if await self._wait_for_person(page, lambda: self._no_password(page)):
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

    async def _wait_for_person(self, page, done) -> bool:
        """Poll `done()` (an async predicate) while the person works in the visible window."""
        deadline = time.time() + self.s.application.human_wait_minutes * 60
        while time.time() < deadline:
            self._check_halt()
            try:
                if await done():
                    return True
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

    def _check_halt(self) -> None:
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
                                                 field_type=p.field_type, options=p.options, reason=p.reason))

    def _finish(self, job: Job, app: Application, status: AppStatus, detail: str,
                job_status: JobStatus | None = None) -> Application:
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
            AppStatus.UNCERTAIN: JobStatus.SUBMIT_UNCERTAIN,
        }[status]
        self.db.save_job(job, reason=detail)
        level = "info" if status in (AppStatus.SUBMITTED, AppStatus.DRY_RUN_OK) else "warn"
        self.db.log(f"{status.value.upper()}: {job.title} @ {job.company} — {detail}", "application", level, job.id,
                    {"application_id": app.id, "confirmation": app.confirmation})
        return app


def account_required(job: Job) -> bool:
    return detect_ats(job.apply_url or job.url) in ACCOUNT_REQUIRED
