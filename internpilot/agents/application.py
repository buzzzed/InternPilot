"""Application Agent: drives an employer portal from landing page to receipt.

State machine per attempt:
  open -> (expired? login wall? apply-entry button?) -> [fill page -> next]* ->
  pre-submit checks (captcha, unanswered required fields, dry-run) ->
  submit -> verify -> receipt

Every exit path records an Application row, screenshots, and a precise status
(SUBMITTED / DRY_RUN_OK / NEEDS_INPUT / NEEDS_HUMAN / NEEDS_LOGIN / EXPIRED /
FAILED) so one bad portal never stops the run.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import urlparse

from ..ats.forms import APPLY_ENTRY_RX, BUTTONS_JS, NEXT_RX, SCAN_JS, SUBMIT_RX, FillReport, FormFiller, sel
from ..browser import BrowserManager, get_credential
from ..config import Settings
from ..db import Database
from ..models import AppStatus, Application, Job, JobStatus, PendingQuestion, utcnow
from ..sources.base import ACCOUNT_REQUIRED, detect_ats
from .profile import ProfileAgent
from .recovery import TransientError, classify, with_retries
from .responses import ResponseAgent
from .verification import EXPIRED_RX, VerificationAgent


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

    def __init__(self, status: AppStatus, detail: str = ""):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class ApplicationAgent:
    def __init__(self, settings: Settings, db: Database, profile: ProfileAgent, responses: ResponseAgent,
                 browser: BrowserManager):
        self.s = settings
        self.db = db
        self.pa = profile
        self.ra = responses
        self.browser = browser
        self.verifier = VerificationAgent(settings.receipts_dir)

    # ------------------------------------------------------------ entry point
    def apply(self, job: Job, submit: bool | None = None, human: bool = False) -> Application:
        """Apply to one job. `submit=False` forces dry-run. `human=True` runs headed
        and waits for the user to clear a verification challenge."""
        cfg = self.s.application
        do_submit = (cfg.auto_submit and not cfg.dry_run) if submit is None else submit
        prior = self.db.list_applications(job.id)
        app = Application(job_id=job.id, ats=detect_ats(job.apply_url or job.url), dry_run=not do_submit,
                          attempt=len(prior) + 1)
        self.db.save_application(app)
        job.status = JobStatus.APPLYING
        self.db.save_job(job)
        self.db.log(f"Applying ({'live' if do_submit else 'dry run'}): {job.title} @ {job.company}",
                    "application", job_id=job.id)

        if self.db.already_submitted(job):
            return self._finish(job, app, AppStatus.FAILED, "duplicate: already applied to this role", JobStatus.DUPLICATE)
        if not Path(cfg.resume_path).exists():
            return self._finish(job, app, AppStatus.FAILED, f"resume not found at {cfg.resume_path}")

        page = None
        ctx = None
        try:
            ctx = self.browser.new_context()
            page = ctx.new_page()
            self._run(page, job, app, do_submit, human)
            raise Outcome(AppStatus.FAILED, "flow ended without a verdict")
        except Outcome as o:
            if page is not None and not app.receipt_path:
                try:
                    png, _ = self.verifier.save_receipt(page, app.id, o.status.value)
                    app.screenshots.append(png)
                except Exception:  # noqa: BLE001
                    pass
            return self._finish(job, app, o.status, o.detail)
        except Exception as e:  # noqa: BLE001 - never crash the supervisor
            if human and "has been closed" in str(e):
                # The person closed the assist window: nothing was submitted, keep it in their queue.
                return self._finish(job, app, AppStatus.NEEDS_HUMAN, "assist window closed before submitting")
            if page is not None:
                try:
                    png, _ = self.verifier.save_receipt(page, app.id, "error")
                    app.screenshots.append(png)
                except Exception:  # noqa: BLE001
                    pass
            kind = "transient" if classify(e) is TransientError else "permanent"
            return self._finish(job, app, AppStatus.FAILED, f"{kind}: {type(e).__name__}: {str(e)[:300]}")
        finally:
            if ctx is not None:
                try:
                    self.browser.save_state(ctx)
                    ctx.close()
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------ flow
    def _run(self, page, job: Job, app: Application, do_submit: bool, human: bool) -> None:
        url = application_url(job)
        resp = with_retries(lambda: self._goto(page, url), attempts=3,
                            on_retry=lambda i, e, d: self.db.log(f"retry {i} loading {url}: {e}", "recovery", "warn", job.id))
        if resp is not None and resp.status in (404, 410):
            raise Outcome(AppStatus.EXPIRED, f"HTTP {resp.status}")
        page.wait_for_timeout(1200)
        body = page.inner_text("body")[:4000]
        if EXPIRED_RX.search(body) and not self._fields(page):
            raise Outcome(AppStatus.EXPIRED, EXPIRED_RX.search(body).group(0))

        filler = FormFiller(self.pa, self.ra, self.s.application.resume_path, self.s.application.attestations,
                            cover_letter_factory=lambda: self.ra.cover_letter(job, self.s.data_path / "generated"))
        total = FillReport()
        steps = 0
        while steps < self.s.application.max_form_steps:
            steps += 1
            self._login_if_needed(page, job)
            self._decline_cookies(page)
            fields = self._fields(page)
            for _ in range(20):  # many portals render the form client-side ("Fetching application form…")
                if fields:
                    break
                page.wait_for_timeout(500)
                fields = self._fields(page)
            if not fields:
                if self._click_button(page, APPLY_ENTRY_RX):
                    page.wait_for_timeout(1500)
                    continue
                raise Outcome(AppStatus.FAILED, "no application form found")
            if self.verifier.has_captcha(page) and not human:
                raise Outcome(AppStatus.NEEDS_HUMAN, "CAPTCHA before submit")
            rep = filler.fill(page, job, fields)
            seen = {f["id"] for f in fields}
            for _ in range(3):  # answers can reveal follow-up fields (e.g. race after "Hispanic/Latino: No")
                page.wait_for_timeout(300)
                extra = [f for f in page.evaluate(SCAN_JS) if f["id"] not in seen]
                if not extra:
                    break
                seen |= {f["id"] for f in extra}
                more = filler.fill(page, job, extra)
                rep.filled.update(more.filled)
                rep.errors += more.errors
                rep.pending += more.pending
            total.filled.update(rep.filled)
            total.errors += rep.errors
            app.answers = total.filled
            self.db.save_application(app)
            if rep.pending:
                self._record_pending(job, app, rep)
                raise Outcome(AppStatus.NEEDS_INPUT, f"{len(rep.pending)} question(s) need your answer: " +
                              "; ".join(p.question[:60] for p in rep.pending[:3]))
            buttons = page.evaluate(BUTTONS_JS)
            submit_btn = self._pick(buttons, SUBMIT_RX, prefer_submit_type=True)
            next_btn = self._pick(buttons, NEXT_RX)
            if next_btn and not submit_btn:
                page.locator(sel(next_btn["id"])).click()
                page.wait_for_timeout(1500)
                if self._still_same_step(page, fields):
                    raise Outcome(AppStatus.NEEDS_INPUT, "portal rejected a step: " + self._visible_errors(page))
                continue
            if not submit_btn:
                raise Outcome(AppStatus.FAILED, "could not find a submit button")
            self._submit(page, job, app, submit_btn, do_submit, human)
            return
        raise Outcome(AppStatus.FAILED, "too many form steps")

    def _submit(self, page, job: Job, app: Application, btn: dict, do_submit: bool, human: bool) -> None:
        if not do_submit:
            png, _ = self.verifier.save_receipt(page, app.id, "dry_run")
            app.screenshots.append(png)
            raise Outcome(AppStatus.DRY_RUN_OK, f"filled {len(app.answers)} fields; not submitted (dry run)")
        if human:
            # The agent clicks Submit itself; the person only completes the verification step that follows
            # (emailed code / CAPTCHA) and, if the portal asks, submits once more.
            page.locator(sel(btn["id"])).click()
            page.wait_for_timeout(2500)
            self.db.log("Clicked Submit; waiting for you to finish verification in the open window", "application",
                        job_id=job.id)
            deadline = time.time() + self.s.application.human_wait_minutes * 60
            while time.time() < deadline:
                v = self.verifier.check(page, form_still_present=True)
                if v.outcome == "success":
                    return self._success(page, app, v)
                page.wait_for_timeout(3000)
            raise Outcome(AppStatus.NEEDS_HUMAN, "timed out waiting for verification")
        page.locator(sel(btn["id"])).click()
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(2000)
        v = self.verifier.check(page, form_still_present=bool(self._fields(page)))
        if v.outcome == "success":
            return self._success(page, app, v)
        if v.outcome == "captcha":
            raise Outcome(AppStatus.NEEDS_HUMAN, v.detail)
        if v.outcome == "expired":
            raise Outcome(AppStatus.EXPIRED, v.detail)
        if v.outcome == "validation_error":
            raise Outcome(AppStatus.NEEDS_INPUT, "portal validation: " + self._visible_errors(page))
        raise Outcome(AppStatus.FAILED, f"could not verify submission: {v.detail[:150]}")

    def _success(self, page, app: Application, v) -> None:
        png, txt = self.verifier.save_receipt(page, app.id, "confirmation")
        app.screenshots.append(png)
        app.receipt_path = txt
        app.confirmation = v.confirmation
        raise Outcome(AppStatus.SUBMITTED, f"confirmed: {v.detail[:120]}")

    # ------------------------------------------------------------ helpers
    def _goto(self, page, url: str):
        try:
            resp = page.goto(url, wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001
            if classify(e) is TransientError:
                raise TransientError(str(e)) from e
            raise
        if resp is not None and (resp.status >= 500 or resp.status == 429):
            raise TransientError(f"HTTP {resp.status} from {url}")
        return resp

    @staticmethod
    def _decline_cookies(page) -> None:
        """Pick the most privacy-preserving choice on a cookie banner, if one is showing."""
        for rx in (r"^(necessary only|only necessary|reject all|decline( all)?|essential only|"
                   r"use necessary cookies only|reject non-essential)$",):
            btn = page.get_by_role("button", name=re.compile(rx, re.I))
            try:
                if btn.count() and btn.first.is_visible():
                    btn.first.click(timeout=2000)
                    page.wait_for_timeout(300)
            except Exception:  # noqa: BLE001 - banner vanished or not clickable; harmless
                pass

    @staticmethod
    def _fields(page) -> list[dict]:
        fields = page.evaluate(SCAN_JS)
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

    def _click_button(self, page, rx: re.Pattern) -> bool:
        for b in page.evaluate(BUTTONS_JS):
            if rx.search(b["text"]):
                if b["tag"] == "a" and b["href"].startswith("http"):
                    page.goto(b["href"], wait_until="domcontentloaded")
                else:
                    page.locator(sel(b["id"])).click()
                return True
        return False

    def _still_same_step(self, page, before: list[dict]) -> bool:
        after = self._fields(page)
        return bool(after) and [f["label"] for f in after] == [f["label"] for f in before] and \
            bool(re.search(r"required|please|invalid", page.inner_text("body"), re.I))

    @staticmethod
    def _visible_errors(page) -> str:
        try:
            errs = page.locator("[role=alert], .error, .field-error, [class*='error'], [aria-invalid=true]")
            texts = [t.strip() for t in errs.all_inner_texts() if t.strip()][:5]
            return "; ".join(texts)[:300] or "unknown validation error"
        except Exception:  # noqa: BLE001
            return "unknown validation error"

    def _login_if_needed(self, page, job: Job) -> None:
        pw = page.locator("input[type=password]")
        if pw.count() == 0 or not pw.first.is_visible():
            return
        host = urlparse(page.url).hostname or ""
        domain = ".".join(host.split(".")[-2:])
        cred = get_credential(host) or get_credential(domain)
        if not cred:
            raise Outcome(AppStatus.NEEDS_LOGIN, f"sign-in required on {host}; run "
                          f"`python main.py --login {page.url}` once (or --set-credential {domain})")
        user, secret = cred
        email = page.locator("input[type=email], input[name*=user i], input[name*=email i], input[id*=email i]")
        if email.count():
            email.first.fill(user)
        pw.first.fill(secret)
        if not self._click_button(page, re.compile(r"^(sign in|log in|login|continue)$", re.I)):
            pw.first.press("Enter")
        page.wait_for_timeout(3000)
        if page.locator("input[type=password]").count() and page.locator("input[type=password]").first.is_visible():
            raise Outcome(AppStatus.NEEDS_LOGIN, f"stored credentials rejected on {host}")

    def _record_pending(self, job: Job, app: Application, rep: FillReport) -> None:
        for p in rep.pending:
            self.db.add_question(PendingQuestion(job_id=job.id, application_id=app.id, question=p.question,
                                                 field_type=p.field_type, options=p.options, reason=p.reason))

    def _finish(self, job: Job, app: Application, status: AppStatus, detail: str,
                job_status: JobStatus | None = None) -> Application:
        app.status = status
        app.finished_at = utcnow()
        app.error = None if status in (AppStatus.SUBMITTED, AppStatus.DRY_RUN_OK) else detail
        self.db.save_application(app)
        job.status = job_status or {
            AppStatus.SUBMITTED: JobStatus.SUBMITTED, AppStatus.DRY_RUN_OK: JobStatus.DRY_RUN_OK,
            AppStatus.NEEDS_INPUT: JobStatus.NEEDS_INPUT, AppStatus.NEEDS_HUMAN: JobStatus.NEEDS_HUMAN,
            AppStatus.NEEDS_LOGIN: JobStatus.NEEDS_LOGIN, AppStatus.EXPIRED: JobStatus.EXPIRED,
            AppStatus.FAILED: JobStatus.FAILED, AppStatus.RUNNING: JobStatus.APPLYING,
        }[status]
        self.db.save_job(job)
        level = "info" if status in (AppStatus.SUBMITTED, AppStatus.DRY_RUN_OK) else "warn"
        self.db.log(f"{status.value.upper()}: {job.title} @ {job.company} — {detail}", "application", level, job.id,
                    {"application_id": app.id, "confirmation": app.confirmation})
        return app


def account_required(job: Job) -> bool:
    return detect_ats(job.apply_url or job.url) in ACCOUNT_REQUIRED
