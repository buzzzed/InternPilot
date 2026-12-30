"""Read-only Outlook or Gmail: sign in, then learn from employer emails about your applications.

Outlook signs in with a device code (Microsoft Graph, delegated Mail.Read); Gmail with Google's sign-in page and a
one-shot 127.0.0.1 redirect (gmail.readonly). What is read: each new message's sender, subject and preview, across
the mailbox, only messages newer than the last check. Only a message that plausibly concerns an application (its sender
is an applicant tracking system or a company you applied to, and it talks about an application) has its body read,
and only those are kept: a short snippet, what kind of email it is, and which application it belongs to.

What it does with them: show them on the dashboard; surface a verification code in Needs Attention for you to type
yourself; and, when an employer's confirmation matches an application exactly, settle a Submission Uncertain (or a
submission paused on its verification step) as Submitted. It never sends, moves, flags or deletes mail, and it never
acts on what an email asks for.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any

import httpx
from sqlalchemy import desc, insert, select, update

from ..config import Settings
from ..core.lifecycle import EMAIL_CONFIRMS
from ..core.lifecycle import allowed as transition_allowed
from ..db import Database
from ..models import JobStatus, utcnow
from ..notify import notify
from ..schema import applications, jobs, outreach_contacts
from ..schema import emails as E
from ..security import sanitize_untrusted
from ..tenant import is_tenant
from .classify import ACTIONABLE, APP_RX, ATS_DOMAINS, YOUR_APP_RX, EmailLabel, classify, llm_prompt, strong_subject
from .gmail import GMAIL_SCOPE, GmailClient, LoopbackReceiver, pkce_pair
from .graph import GraphClient, GraphError, account_from_id_token, explain
from .match import Match, Matcher

log = logging.getLogger(__name__)

TOKEN_ACCOUNTS = {"outlook": "outlook_refresh_token", "gmail": "gmail_refresh_token"}
GMAIL_SECRET = ("INTERNPILOT_GMAIL_CLIENT_SECRET", "gmail_client_secret")   # (environment variable, Keychain account)
SIGN_IN_SECONDS = 600                   # how long Google's sign-in page may take before the listener gives up
SCOPES_SHOWN = {"outlook": ["Mail.Read (read-only)", "offline_access", "openid profile"],
                "gmail": ["gmail.readonly (read-only)", "openid email"]}
READS = ("InternPilot reads the sender, subject and preview of new messages to spot ones about your applications, "
         "and opens only those. It keeps a short snippet of each, never the whole mailbox. Read-only: it cannot "
         "send, move or delete mail, and it never types codes for you.")
SNIPPET = 600
CODE_FRESH = timedelta(minutes=60)      # a verification code older than this is not worth showing in Needs Attention
INVITE_FRESH = timedelta(days=14)
LLM_PER_SYNC = 20
OVERLAP = timedelta(minutes=15)         # re-list this much before the watermark: late-delivered mail is not missed
SENT = (JobStatus.SUBMITTED.value, JobStatus.SUBMIT_UNCERTAIN.value)   # the employer has (or may have) the application
# Jobs an email may be about besides those with an application: ones you kept or applied to outside InternPilot.
KEPT = tuple(s.value for s in (JobStatus.SUBMITTED, JobStatus.SUBMIT_UNCERTAIN, JobStatus.DRY_RUN_OK,
                               JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO, JobStatus.NEEDS_INPUT,
                               JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_LOGIN, JobStatus.FAILED,
                               JobStatus.RETRY_SCHEDULED, JobStatus.APPLYING))


def secrets_token() -> str:
    return secrets.token_urlsafe(24)


class MailError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


CODE_MASK = "••••"  # what replaces a verification code in a stored snippet


def _had_code(r: dict[str, Any]) -> bool:
    """The email carried a verification code (still stored, or erased after CODE_FRESH)."""
    return bool(r.get("code")) or CODE_MASK in (r.get("snippet") or "")


class KeychainToken:
    """The refresh token lives only in the macOS login Keychain (InternPilot / outlook_refresh_token or
    gmail_refresh_token, for the provider in use)."""

    def __init__(self, account: Callable[[], str] = lambda: TOKEN_ACCOUNTS["outlook"]):
        self.account = account

    def get(self) -> str | None:
        from ..secrets import keychain_get

        return keychain_get(self.account())

    def set(self, value: str) -> None:
        from ..secrets import store_secret

        store_secret(self.account(), value)

    def delete(self) -> None:
        from ..secrets import delete_secret

        delete_secret(self.account())


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def _parse(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _domain(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].lower() if "@" in addr else ""


def is_ats(addr: str) -> bool:
    d = _domain(addr)
    return any(d == a or d.endswith("." + a) for a in ATS_DOMAINS)


class Mail:
    def __init__(self, settings: Settings, db: Database, llm=None, http: httpx.Client | None = None,  # noqa: ANN001
                 tokens=None, notifier: Callable[[str, str], None] = notify,  # noqa: ANN001
                 sleep: Callable[[float], None] = time.sleep):
        self.s = settings
        self.db = db
        self.llm = llm
        self.http = http
        self.tokens = tokens or KeychainToken(lambda: TOKEN_ACCOUNTS[self.cfg.provider])
        self.notifier = notifier
        self.sleep = sleep
        self._lock = threading.Lock()        # one sync at a time
        self._auth_lock = threading.Lock()
        self._access: tuple[str, float] | None = None   # (token, expires_at): memory only
        self._sign_in: dict[str, Any] | None = None     # the device-code flow in progress, if any
        self._sign_in_gen = 0
        self._looked: set[str] = set()  # Gmail IDs already looked at this run (kept or not): never fetched twice

    # ------------------------------------------------------------------ state
    @property
    def cfg(self):  # noqa: ANN201 - settings are reloaded in place
        return self.s.mail

    @property
    def gmail(self) -> bool:
        return self.cfg.provider == "gmail"

    @property
    def label(self) -> str:
        return "Gmail" if self.gmail else "Outlook"

    @property
    def vendor(self) -> str:
        return "Google" if self.gmail else "Microsoft"

    def gmail_secret(self) -> str | None:
        from ..secrets import get_secret

        try:
            return get_secret(*GMAIL_SECRET)
        except Exception:  # noqa: BLE001 - no keychain here
            return None

    @property
    def managed(self) -> bool:
        """The Google connection is the service's, not this person's: they only sign in to their own mailbox."""
        return is_tenant() or bool(self.s.public_url and self.gmail and os.environ.get("INTERNPILOT_GMAIL_CLIENT_ID")
                                   and os.environ.get(GMAIL_SECRET[0]))

    def set_gmail_secret(self, value: str) -> dict[str, Any]:
        if self.managed:
            raise MailError(403, "InternPilot's Google connection is managed by the administrator")
        value = (value or "").strip()
        if not 8 <= len(value) <= 200 or any(c.isspace() for c in value):
            raise MailError(422, "That doesn't look like a Google OAuth client secret")
        if value.endswith(".apps.googleusercontent.com"):
            raise MailError(422, "That is the client ID, not the client secret (the secret usually starts with GOCSPX-)")
        from ..secrets import store_secret

        try:
            store_secret(GMAIL_SECRET[1], value)
        except Exception as e:  # noqa: BLE001
            raise MailError(503, f"Couldn't use the keychain here ({type(e).__name__})") from e
        self.db.log("Gmail: OAuth client secret saved to the Keychain", "mail")
        return self.status()

    def configured(self) -> bool:
        if self.gmail:
            return bool(self.cfg.google_client_id and self.gmail_secret())
        return bool(self.cfg.client_id)

    def client(self) -> Any:
        """The provider's HTTP client: GraphClient or GmailClient (the same calls, the same message shape)."""
        if self.gmail:
            return GmailClient(self.cfg.google_client_id, self.gmail_secret() or "", http=self.http)
        return GraphClient(self.cfg.client_id, self.cfg.tenant, http=self.http)

    def connected(self) -> bool:
        try:
            return bool(self.tokens.get())
        except Exception:  # noqa: BLE001 - no keychain here
            return False

    def status(self) -> dict[str, Any]:
        last = self.db.get_state("mail_last_sync")
        sign_in = dict(self._sign_in) if self._sign_in else None
        if sign_in:
            sign_in.pop("device_code", None)
        return {
            "provider": self.cfg.provider, "label": self.label, "managed": self.managed,
            "google_client_id": None if self.managed else self.cfg.google_client_id or None,
            "has_google_secret": bool(self.gmail and self.gmail_secret()),
            "configured": self.configured(), "connected": self.connected(), "tenant": self.cfg.tenant,
            "account": self.db.get_state("mail_account") or None,
            "last_sync": float(last) if last else None, "last_error": self.db.get_state("mail_last_error") or None,
            "last_result": json.loads(self.db.get_state("mail_last_result") or "null"),
            "sign_in": sign_in, "reads": READS, "scopes": SCOPES_SHOWN[self.cfg.provider],
        }

    # ------------------------------------------------------------------ connect / disconnect
    def connect(self) -> dict[str, Any]:
        """Start the sign-in. Outlook: a device code the person types on Microsoft's page. Gmail: a link to Google's
        page, which sends the browser back to a one-shot listener on 127.0.0.1."""
        if self.gmail:
            return self._connect_gmail()
        if not self.cfg.client_id:
            raise MailError(409, "Add the Application (client) ID of your Microsoft app registration first")
        try:
            flow = self.client().start_device_flow()
        except GraphError as e:
            raise MailError(502, str(e)) from e
        except httpx.HTTPError as e:
            raise MailError(502, f"Couldn't reach Microsoft: {type(e).__name__}") from e
        with self._auth_lock:
            self._sign_in_gen += 1
            gen = self._sign_in_gen
            self._sign_in = {"state": "waiting", "user_code": flow["user_code"],
                             "verification_uri": flow.get("verification_uri") or "https://microsoft.com/devicelogin",
                             "expires_at": time.time() + int(flow.get("expires_in") or 900),
                             "device_code": flow["device_code"], "message": None}
        threading.Thread(target=self._await_sign_in, args=(gen, flow["device_code"], int(flow.get("interval") or 5)),
                         name="outlook-sign-in", daemon=True).start()
        self.db.log("Outlook: sign-in started; waiting for you to enter the code on Microsoft's page", "mail")
        return self.status()

    def _connect_gmail(self) -> dict[str, Any]:
        if not self.configured() and self.managed:
            raise MailError(409, "Gmail isn't available on this site yet. The administrator has to turn it on.")
        if not self.configured():
            raise MailError(409, "Add the client ID and client secret of your Google OAuth client (Desktop app) first")
        state = secrets_token()
        verifier, challenge = pkce_pair()
        rx: Any
        if self.s.public_url:
            # On the server: Google returns to the website (a Web application client with this redirect URI).
            from .gmail import WebReceiver

            rx = self._web_rx = WebReceiver(state, f"{self.s.public_url}/api/mail/gmail/callback")
        else:
            try:
                rx = LoopbackReceiver(state)
            except OSError as e:
                raise MailError(503, f"Couldn't open a local port for Google's sign-in ({type(e).__name__})") from e
        url = self.client().auth_url(rx.redirect_uri, state, challenge)
        with self._auth_lock:
            self._sign_in_gen += 1
            gen = self._sign_in_gen
            self._sign_in = {"state": "waiting", "auth_url": url, "expires_at": time.time() + SIGN_IN_SECONDS,
                             "message": None}
        threading.Thread(target=self._await_google, args=(gen, rx, verifier), name="gmail-sign-in",
                         daemon=True).start()
        self.db.log("Gmail: sign-in started; waiting for you to finish on Google's page", "mail")
        return self.status()

    def gmail_callback(self, q: dict[str, str]) -> bool:
        """Google's redirect reached the website (cloud sign-in). True when it belongs to the sign-in in progress."""
        rx = getattr(self, "_web_rx", None)
        return bool(rx is not None and rx.deliver(q))

    def _await_google(self, gen: int, rx: Any, verifier: str) -> None:
        def cancelled() -> bool:
            with self._auth_lock:
                return gen != self._sign_in_gen or not self._sign_in
        got = rx.wait(SIGN_IN_SECONDS, cancelled)
        if cancelled():
            return
        if not got:
            self._finish_sign_in(gen, "error", "Sign-in wasn't finished in time. Start again.")
            return
        if got.get("error") or not got.get("code"):
            from .gmail import explain as google_explain

            msg = google_explain({"error": got.get("error") or "access_denied"})
            self._finish_sign_in(gen, "error", msg)
            self.db.log(f"Gmail sign-in failed: {msg}", "mail", "warn")
            return
        try:
            body = self.client().exchange(got["code"], verifier, rx.redirect_uri)
        except (GraphError, httpx.HTTPError) as e:
            msg = str(e) if isinstance(e, GraphError) else f"Couldn't reach Google: {type(e).__name__}"
            self._finish_sign_in(gen, "error", msg)
            self.db.log(f"Gmail sign-in failed: {msg}", "mail", "warn")
            return
        if body.get("scope") and GMAIL_SCOPE not in str(body["scope"]).split():
            # Google's page lets people untick the Gmail box and still finishes the sign-in.
            self._finish_sign_in(gen, "error", "Google didn't give permission to read Gmail. Connect again and tick the "
                                               "box for viewing your email messages.")
            self.db.log("Gmail sign-in finished without the Gmail permission", "mail", "warn")
            return
        self._signed_in(gen, body)

    def _signed_in(self, gen: int, body: dict[str, Any]) -> None:
        self._store_tokens(body)
        self._use_provider()
        account = account_from_id_token(body.get("id_token"))
        if account:
            self.db.set_state("mail_account", account)
        self.db.set_state("mail_last_error", "")
        self._finish_sign_in(gen, "connected", None)
        self.db.log(f"{self.label} connected (read-only)", "mail")
        threading.Thread(target=self._safe_sync, name="mail-first-sync", daemon=True).start()

    def _use_provider(self) -> None:
        """Switching between Outlook and Gmail starts the new mailbox from its own look-back window."""
        if (self.db.get_state("mail_provider") or "outlook") != self.cfg.provider:
            self.db.set_state("mail_provider", self.cfg.provider)
            self.db.set_state("mail_watermark", "")
            self.db.set_state("mail_account", "")

    def _await_sign_in(self, gen: int, device_code: str, interval: int) -> None:
        g = self.client()
        while True:
            with self._auth_lock:
                if gen != self._sign_in_gen or not self._sign_in:
                    return  # cancelled or superseded
                expired = time.time() > self._sign_in["expires_at"]
            if expired:
                self._finish_sign_in(gen, "error", "The code expired before sign-in finished. Start again.")
                return
            self.sleep(interval)
            try:
                state, body = g.poll_device_flow(device_code)
            except httpx.HTTPError:
                continue  # network blip: keep waiting until the code expires
            if state == "pending":
                continue
            if state == "slow_down":
                interval += 5
                continue
            if state == "ok":
                self._signed_in(gen, body)
                return
            err = str(body.get("error") or "")
            msg = {"authorization_declined": "Sign-in was declined on Microsoft's page.",
                   "expired_token": "The code expired before sign-in finished. Start again."}.get(err) or explain(body)
            self._finish_sign_in(gen, "error", msg)
            self.db.log(f"Outlook sign-in failed: {msg}", "mail", "warn")
            return

    def _finish_sign_in(self, gen: int, state: str, message: str | None) -> None:
        with self._auth_lock:
            if gen != self._sign_in_gen:
                return
            self._sign_in = None if state == "connected" else {"state": state, "message": message}

    def cancel_sign_in(self) -> dict[str, Any]:
        with self._auth_lock:
            self._sign_in_gen += 1
            self._sign_in = None
        return self.status()

    def disconnect(self) -> dict[str, Any]:
        """Forget the refresh token (Keychain) and the account. Emails already matched stay on the dashboard."""
        self.cancel_sign_in()
        try:
            self.tokens.delete()
        except Exception as e:  # noqa: BLE001
            raise MailError(503, f"Couldn't use the keychain here ({type(e).__name__})") from e
        self._access = None
        for k in ("mail_account", "mail_last_error"):
            self.db.set_state(k, "")
        self.db.log(f"{self.label} disconnected", "mail")
        return self.status()

    def _store_tokens(self, body: dict[str, Any]) -> None:
        if body.get("refresh_token"):
            self.tokens.set(body["refresh_token"])  # Microsoft rotates it (Google may not): keep the newest
        self._access = (body["access_token"], time.time() + int(body.get("expires_in") or 3600) - 120)

    def _token(self) -> str:
        if self._access and self._access[1] > time.time():
            return self._access[0]
        refresh = self.tokens.get()
        if not refresh:
            raise MailError(409, f"{self.label} is not connected")
        try:
            body = self.client().refresh(refresh)
        except GraphError as e:
            if e.code in {"invalid_grant", "interaction_required", "unauthorized_client"}:
                self.tokens.delete()  # revoked, expired, password or OAuth client changed: sign in again
                self.db.set_state("mail_account", "")
                raise MailError(401, f"{self.label} needs you to connect again. {e}") from e
            raise MailError(502, str(e)) from e
        self._store_tokens(body)
        return self._access[0]  # type: ignore[index]

    # ------------------------------------------------------------------ sync
    def _safe_sync(self) -> None:
        try:
            self.sync()
        except Exception as e:  # noqa: BLE001 - a background sync reports, never crashes
            log.warning("%s sync failed: %s", self.label, e)

    def sync(self) -> dict[str, Any]:
        if not self.configured() or not self.connected():
            raise MailError(409, f"{self.label} is not connected")
        if not self._lock.acquire(blocking=False):
            return {"skipped": "a sync is already running"}
        try:
            return self._sync()
        except MailError as e:
            self.db.set_state("mail_last_error", e.detail)
            raise
        except (GraphError, httpx.HTTPError) as e:
            msg = str(e) if isinstance(e, GraphError) else f"Couldn't reach {self.vendor}: {type(e).__name__}"
            if isinstance(e, GraphError) and e.retry_after:
                # Throttled: honour Retry-After; the background loop skips syncs until then.
                self.db.set_state("mail_backoff_until", f"{time.time() + e.retry_after:.0f}")
                msg = f"{self.vendor} asked InternPilot to slow down; next check in {e.retry_after:.0f} s"
            self.db.set_state("mail_last_error", msg)
            raise MailError(502, msg) from e
        finally:
            self._lock.release()

    def import_receipts(self) -> None:
        """One authorized Gmail history pass, isolated from sync, notifications and job transitions."""
        marker = "map_history_v1"
        if not self.gmail or self.db.get_state(marker) or not self.connected():
            return
        if float(self.db.get_state("mail_backoff_until") or 0) > time.time():
            return
        if not self._lock.acquire(blocking=False):
            return
        try:
            token = self._token()
            client = self.client()
            since = utcnow() - timedelta(days=365)
            candidates = client.list_messages(token, since, 200, skip=self.seen, receipts=True)
            matcher = Matcher(self.candidates())
            count = 0
            for meta in candidates:
                sender = meta["from"]["emailAddress"]
                addr, name = sender["address"], sender["name"]
                subject, preview = meta["subject"][:500], meta["bodyPreview"][:1000]
                if (meta["isDraft"] or not addr or addr.lower() == (self.db.get_state("mail_account") or "").lower()
                        or not APP_RX.search(subject + " " + preview)):
                    continue
                text, _ = sanitize_untrusted(client.message_text(token, meta["id"]) or preview, 20_000)
                kind, code = classify(subject, text, addr, is_ats(addr))
                if kind != "confirmation" or code or self.seen(meta["id"]):
                    continue
                m = matcher.match(name, addr, subject, text)
                self.db._exec(insert(E), dict(message_id=meta["id"], received_at=meta["receivedDateTime"],
                    sender_name=name[:200], sender_address=addr[:200], subject=subject, snippet=" ".join(text.split())[:SNIPPET],
                    kind=kind, classified_by="rules", company=m.company, job_id=m.job_id, application_id=m.application_id,
                    match=m.kind, web_link=meta["webLink"], created_at=_iso(utcnow())))
                count += 1
            self.db.set_state(marker, str(count))
        except GraphError as exc:
            self.db.set_state("mail_backoff_until", str(time.time() + (exc.retry_after or 300)))
            raise
        finally:
            self._lock.release()

    def _sync(self) -> dict[str, Any]:
        self.purge_codes()
        token = self._token()
        self._use_provider()
        g = self.client()
        mark = _parse(self.db.get_state("mail_watermark"))
        since = mark - OVERLAP if mark else utcnow() - timedelta(days=self.cfg.lookback_days)
        # Gmail lists IDs first, so messages already looked at (kept or not) are never fetched again.
        extra = {"skip": lambda i: i in self._looked or self.seen(i)} if self.gmail else {}
        listed = [m for m in g.list_messages(token, since, self.cfg.max_per_sync, **extra)
                  if not self.seen(str(m.get("id")))]
        matcher = Matcher(self.candidates())
        out = {"listed": len(listed), "relevant": 0, "stored": 0, "updated": 0, "llm": 0}
        newest = mark or since
        for meta in listed:
            got = _parse(meta.get("receivedDateTime"))
            if got and got > newest:
                newest = got
            row = self.ingest(meta, partial(g.message_text, token, str(meta.get("id") or "")), matcher, out)
            if len(self._looked) > 20_000:
                self._looked.clear()
            self._looked.add(str(meta.get("id") or ""))  # only once it was fully looked at
            if row:
                out["stored"] += 1
                out["updated"] += int(bool(row.get("status_changed")))
        self.db.set_state("mail_watermark", _iso(newest))
        self.db.set_state("mail_last_sync", f"{time.time():.0f}")
        self.db.set_state("mail_last_error", "")
        self.db.set_state("mail_backoff_until", "")
        self.db.set_state("mail_last_result", json.dumps(out))
        if out["stored"]:
            self.db.log(f"{self.label}: {out['stored']} new email(s) about your applications", "mail", data=out)
        return out

    def candidates(self) -> list[dict[str, Any]]:
        """What an email can be about: every application InternPilot made (latest first), then jobs you kept."""
        A, J = applications.c, jobs.c
        cols = (J.id.label("job_id"), J.company, J.title, J.status, J.apply_url, J.url, J.external_id)
        # Live attempts first within each job, so the attempt an email is linked to is one the employer received.
        out = self.db._all(select(A.id.label("application_id"), A.started_at, A.dry_run, *cols)
                           .select_from(applications.join(jobs, J.id == A.job_id))
                           .order_by(A.dry_run, desc(A.id)).limit(3000))
        live = {r["job_id"] for r in out if not r["dry_run"]}
        have = {r["job_id"] for r in out}
        for r in self.db._all(select(*cols).where(J.status.in_(KEPT)).order_by(desc(J.discovered_at)).limit(3000)):
            if r["job_id"] not in have:
                out.append({**r, "application_id": None, "started_at": None, "dry_run": None})
        for r in out:  # did the employer receive anything? (dry runs never reach them)
            r["real"] = r["job_id"] in live or r["status"] in SENT
        return out

    def _contacts(self) -> dict[str, str]:
        """Recruiters you reached through Outreach, by email address -> company (read only)."""
        try:
            rows = self.db._all(select(outreach_contacts.c.email, outreach_contacts.c.company)
                                .where(outreach_contacts.c.email.is_not(None)))
        except Exception:  # noqa: BLE001 - Outreach tables are optional for this feature
            return {}
        return {str(r["email"]).lower(): r["company"] for r in rows if r["email"]}

    def seen(self, message_id: str) -> bool:
        return bool(self.db._all(select(E.c.id).where(E.c.message_id == message_id)))

    def ingest(self, meta: dict[str, Any], fetch_text: Callable[[], str], matcher: Matcher | list[dict[str, Any]],
               counters: dict[str, int] | None = None) -> dict[str, Any] | None:
        """Look at one message. Returns the stored row, or None when it is not about an application."""
        counters = counters if counters is not None else {}
        if not isinstance(matcher, Matcher):
            matcher = Matcher(matcher)
        mid = str(meta.get("id") or "")
        if not mid or meta.get("isDraft") or self.seen(mid):
            return None
        frm = (meta.get("from") or {}).get("emailAddress") or {}
        name, addr = str(frm.get("name") or ""), str(frm.get("address") or "").lower()
        if addr and addr == (self.db.get_state("mail_account") or "").lower():
            return None  # your own sent mail
        subject = str(meta.get("subject") or "")[:500]
        preview = str(meta.get("bodyPreview") or "")[:1000]
        ats = is_ats(addr)
        contact = self._contacts().get(addr) if addr else None
        first = matcher.match(name, addr, subject, preview)
        known = ats or first.kind != "none" or strong_subject(subject, preview)
        if not contact and (not known or not APP_RX.search(f"{subject} {preview}")):
            return None
        counters["relevant"] = counters.get("relevant", 0) + 1
        text, _ = sanitize_untrusted(fetch_text() or preview, 20_000)
        kind, code = classify(subject, text, addr, ats)
        by = "rules"
        m = matcher.match(name, addr, subject, text)
        if m.kind == "none" and first.kind != "none":
            m = first
        if contact:
            if kind in {None, "other", "status_update", "confirmation"}:
                kind = "recruiter_response"  # a reply from a recruiter you wrote to through Outreach
            if m.kind == "none":
                m = Match("none", company=contact, signals=["outreach contact"])
        if kind is None:
            kind, by = self._llm_label(subject, f"{name} <{addr}>", text, counters)
            if kind is None:
                # No rule and no model: "an update" only if linked and plainly about your application.
                plain = m.kind != "none" and YOUR_APP_RX.search(f"{subject} {text[:2000]}")
                kind, by = ("status_update", "default") if plain else ("other", "default")
        if kind == "other":
            return None  # job alerts, newsletters, marketing: not about an application, never kept
        received = _parse(meta.get("receivedDateTime")) or utcnow()
        action, changed = self._act(kind, m, received, subject)
        snippet = " ".join(text.split())[:SNIPPET]
        if code:
            snippet = snippet.replace(code, CODE_MASK)  # the code is shown on its own, where it can be copied
        row = dict(message_id=mid, received_at=_iso(received), sender_name=name[:200], sender_address=addr[:200],
                   subject=subject, snippet=snippet, kind=kind, code=code, classified_by=by, company=m.company,
                   job_id=m.job_id, application_id=m.application_id, match=m.kind, action=action,
                   web_link=str(meta.get("webLink") or "")[:2000] or None, created_at=_iso(utcnow()))
        self.db._exec(insert(E), row)
        who = m.company or name or _domain(addr)
        self.db.log(f"Email from {who}: {kind.replace('_', ' ')}" + (f" ({action})" if action else ""), "mail",
                    job_id=m.job_id)
        if kind in ACTIONABLE and received > utcnow() - timedelta(hours=6):
            label = {"interview": "Interview invitation", "assessment": "Assessment invitation",
                     "recruiter_response": "Recruiter reply", "needs_attention": "Needs your attention"}[kind]
            if code:
                label = "Verification code"
            self.notifier("InternPilot: " + label, f"{who}: {subject}".replace("\\", "")[:180])
        return {**row, "status_changed": changed}

    def _llm_label(self, subject: str, sender: str, text: str, counters: dict[str, int]) -> tuple[str | None, str]:
        if self.llm is None or counters.get("llm", 0) >= LLM_PER_SYNC or not self.llm.available():
            return None, "rules"
        counters["llm"] = counters.get("llm", 0) + 1
        try:
            from ..llm import LLMUnavailable

            label = self.llm.structured("classify", llm_prompt(subject, sender, text), EmailLabel)
        except LLMUnavailable:
            return None, "rules"
        except Exception as e:  # noqa: BLE001
            log.warning("email label failed: %s", e)
            return None, "rules"
        # Only a label is taken from the model; a code only ever comes from the rules reading the text.
        return label.kind, "llm"

    def _act(self, kind: str, m: Match, received: datetime, subject: str) -> tuple[str | None, bool]:
        if m.job_id is None or m.kind in {"none", "ambiguous"}:
            return None, False
        job = self.db.get_job(m.job_id)
        if job is None:
            return None, False
        if kind == "needs_attention":
            return ("code shown in Needs Attention" if job.status == JobStatus.NEEDS_HUMAN else None), False
        if kind != "confirmation":
            return None, False
        started = _parse((m.candidate or {}).get("started_at"))
        if started and received < started - timedelta(minutes=5):
            return None, False  # older than the application: about something else
        if m.kind == "company" and started and received > started + timedelta(days=3):
            return None, False  # only the title would tell which application this is
        self._note_evidence(m.application_id, received, subject)
        if job.status == JobStatus.SUBMITTED:
            return "confirms the submission", False
        if job.status in EMAIL_CONFIRMS and transition_allowed(job.status, JobStatus.SUBMITTED, "email"):
            was = job.status.value
            self.db.clear_uncertain(job.id, submitted=True)
            self.db.set_job_status(job.id, JobStatus.SUBMITTED, actor="email",
                                   reason=f"employer confirmation email ({m.kind} match)")
            if m.application_id is not None:  # the attempt itself went through: its record says so too
                self.db._exec(update(applications).where(applications.c.id == m.application_id,
                                                         applications.c.status.in_(("uncertain", "needs_human")))
                              .values(status="submitted"))
            return f"marked Submitted (was {was.replace('_', ' ')})", True
        return None, False

    def _note_evidence(self, app_id: int | None, received: datetime, subject: str) -> None:
        if app_id is None:
            return
        rows = self.db._all(select(applications.c.evidence).where(applications.c.id == app_id))
        if not rows:
            return
        ev = json.loads(rows[0]["evidence"] or "{}")
        ev["email_confirmation"] = {"received_at": _iso(received), "subject": subject[:200]}
        self.db._exec(update(applications).where(applications.c.id == app_id).values(evidence=json.dumps(ev)))

    # ------------------------------------------------------------------ background polling
    def interval(self) -> float:
        """Poll faster while an application is paused on its verification step (an emailed code may be on its way)."""
        recent = (utcnow() - timedelta(hours=1)).isoformat()
        A, J = applications.c, jobs.c
        waiting = self.db._all(select(J.id).select_from(jobs.join(applications, A.job_id == J.id))
                               .where(J.status == JobStatus.NEEDS_HUMAN.value, A.started_at >= recent).limit(1))
        return float(self.cfg.fast_poll_seconds if waiting else self.cfg.poll_seconds)

    def run(self, stop: threading.Event) -> None:
        """The agent's mail thread: sync while connected, until `stop` is set."""
        while not stop.wait(max(10.0, self.interval())):
            if not (self.configured() and self.connected()):
                continue
            if float(self.db.get_state("mail_backoff_until") or 0) > time.time():
                continue  # throttled: wait out the provider's Retry-After
            try:
                self.sync()
            except MailError as e:
                log.info("%s sync: %s", self.label, e.detail)
            except Exception as e:  # noqa: BLE001
                log.warning("%s sync failed: %s", self.label, e)

    # ------------------------------------------------------------------ views
    def _rows(self, where=None, limit: int = 200) -> list[dict[str, Any]]:  # noqa: ANN001
        J = jobs.c
        q = (select(E, J.title, J.status.label("job_status"), J.company.label("job_company"))
             .select_from(E.outerjoin(jobs, J.id == E.c.job_id)).order_by(desc(E.c.received_at)).limit(limit))
        if where is not None:
            q = q.where(where)
        return self.db._all(q)

    def recent(self, limit: int = 200) -> list[dict[str, Any]]:
        return self._rows(None, limit)

    def for_job(self, job_id: str) -> list[dict[str, Any]]:
        return self._rows(E.c.job_id == job_id, 50)

    def attention(self) -> list[dict[str, Any]]:
        """Emails that ask something of you and that you have not dismissed: codes (for an hour), invitations,
        recruiter replies and other actions (for two weeks)."""
        now = utcnow()
        self.purge_codes()
        rows = self._rows((E.c.dismissed == 0) & E.c.kind.in_(ACTIONABLE), 100)
        out = []
        for r in rows:
            got = _parse(r["received_at"]) or now
            if now - got <= (CODE_FRESH if _had_code(r) else INVITE_FRESH):
                out.append(r)
        return out

    def purge_codes(self) -> int:
        """Erase verification codes once they are older than CODE_FRESH: a code is kept only while it is shown, never
        after. The snippet already has the code masked, so nothing else holds it."""
        cutoff = _iso(utcnow() - CODE_FRESH)
        return self.db._exec(update(E).where(E.c.code.is_not(None), E.c.received_at < cutoff)
                             .values(code=None)).rowcount

    def latest_by_job(self, job_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Each job's most recent employer email (kind, subject, when), for the Applications list."""
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(job_ids), 500):
            part = job_ids[i:i + 500]
            for r in self.db._all(select(E.c.id, E.c.job_id, E.c.kind, E.c.subject, E.c.received_at, E.c.match)
                                  .where(E.c.job_id.in_(part)).order_by(desc(E.c.received_at))):
                out.setdefault(r["job_id"], r)
        return out

    def rematch(self) -> dict[str, int]:
        """Label and link stored emails again with the current rules (after a rule fix). Uses the stored subject and
        snippet only (the mailbox is not read again); labels from the model and codes are kept; statuses never
        change here."""
        matcher = Matcher(self.candidates())
        out = {"checked": 0, "relabelled": 0, "relinked": 0}
        for r in self.db._all(select(E)):
            out["checked"] += 1
            text = r["snippet"] or ""
            values: dict[str, Any] = {}
            if r["classified_by"] in {"rules", "default"} and not _had_code(r):
                kind, _ = classify(r["subject"] or "", text, r["sender_address"] or "", is_ats(r["sender_address"] or ""))
                if kind and kind != "other" and kind != r["kind"]:
                    values["kind"] = kind
                    out["relabelled"] += 1
            m = matcher.match(r["sender_name"] or "", r["sender_address"] or "", r["subject"] or "", text)
            if m.kind != "none" and (m.kind, m.job_id) != (r["match"], r["job_id"]):
                values.update(match=m.kind, company=m.company, job_id=m.job_id, application_id=m.application_id)
                if m.kind == "ambiguous":
                    values["action"] = None
                out["relinked"] += 1
            if values:
                self.db._exec(update(E).where(E.c.id == r["id"]).values(**values))
        return out

    def dismiss(self, email_id: int) -> bool:
        return bool(self.db._exec(update(E).where(E.c.id == email_id).values(dismissed=1)).rowcount)
