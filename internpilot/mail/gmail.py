"""Google sign-in (OAuth for installed apps, loopback redirect with PKCE) and read-only Gmail access.

Only `gmail.readonly` is requested (plus `openid email` to show which account is connected). Nothing here can send,
move, label or delete a message: the only Gmail calls are GETs. The person signs in on Google's own page in their own
browser; Google sends the browser back to a one-shot listener on 127.0.0.1, so InternPilot never sees the password.

The client returns message metadata in the same shape as the Microsoft Graph client (id, subject, from, received
time, preview, link), so classification, matching and storage are shared with Outlook.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import secrets
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .graph import GraphError, _json, _retry_after

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SCOPES = "openid email " + GMAIL_SCOPE
LIST_CAP = 5000  # message IDs listed per sync at most (Gmail lists newest first; the oldest unseen are read first)

GOOGLE_HELP = {
    "invalid_client": "the OAuth client ID or client secret is wrong. Copy both again from Google Cloud › APIs & "
                      "Services › Credentials (an OAuth client of type Desktop app)",
    "invalid_grant": "Google ended this sign-in (it was revoked, the password changed, or the app is still in "
                     "Testing, where Google limits sign-ins to 7 days). Connect again",
    "access_denied": "access was declined. If the app is in Testing, add your Gmail address under OAuth consent "
                     "screen › Test users, then connect again",
    "org_internal": "the OAuth app is limited to a Google Workspace organization; set its audience to External",
    "unauthorized_client": "this OAuth client can't be used for a desktop sign-in; create one of type Desktop app",
    "redirect_uri_mismatch": "the OAuth client isn't of type Desktop app, so Google refused the 127.0.0.1 redirect",
}


def explain(err: dict[str, Any]) -> str:
    code = str(err.get("error") or "")
    if code in GOOGLE_HELP:
        return f"Google refused the sign-in: {GOOGLE_HELP[code]} ({code})."
    desc = str(err.get("error_description") or code or "sign-in failed")
    return f"Google refused the sign-in: {desc.splitlines()[0][:300]}"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(48))
    return verifier, _b64url(hashlib.sha256(verifier.encode()).digest())


class LoopbackReceiver:
    """A one-shot HTTP listener on 127.0.0.1 (a random port) that takes Google's redirect with the code.

    Only a request carrying the expected `state` is accepted; anything else gets a 400 and is ignored."""

    def __init__(self, state: str):
        self.state = state
        self.result: dict[str, str] | None = None
        self.done = threading.Event()
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - http.server API
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                if q.get("state") != receiver.state or not (q.get("code") or q.get("error")):
                    self._reply(400, "This link is not from the sign-in InternPilot started.")
                    return
                receiver.result = q
                ok = "code" in q
                self._reply(200, "Signed in. You can close this tab and go back to InternPilot." if ok else
                            "Sign-in was not completed. You can close this tab.")
                receiver.done.set()

            def _reply(self, status: int, text: str) -> None:
                body = (f"<!doctype html><meta charset=utf-8><title>InternPilot</title>"
                        f"<p style='font:16px system-ui;margin:3em'>{html.escape(text)}</p>").encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a: Any) -> None:  # quiet: the URL carries the one-time code
                return

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.redirect_uri = f"http://127.0.0.1:{self.server.server_address[1]}"

    def wait(self, timeout: float, cancelled: Callable[[], bool] = lambda: False) -> dict[str, str] | None:
        """Serve until the redirect arrives, `timeout` seconds pass, or `cancelled()` turns true."""
        self.server.timeout = 1.0
        deadline = datetime.now(timezone.utc).timestamp() + timeout
        try:
            while not self.done.is_set() and not cancelled() and datetime.now(timezone.utc).timestamp() < deadline:
                self.server.handle_request()
        finally:
            self.server.server_close()
        return self.result


class WebReceiver:
    """The cloud counterpart of LoopbackReceiver: Google sends the browser back to the website itself
    (https://<site>/api/mail/gmail/callback), which hands the query to `deliver`. Same `state` check, same `wait`.
    Needs a Google OAuth client of type Web application with that redirect URI."""

    def __init__(self, state: str, redirect_uri: str):
        self.state = state
        self.redirect_uri = redirect_uri
        self.result: dict[str, str] | None = None
        self.done = threading.Event()

    def deliver(self, q: dict[str, str]) -> bool:
        if q.get("state") != self.state or not (q.get("code") or q.get("error")):
            return False
        self.result = q
        self.done.set()
        return True

    def wait(self, timeout: float, cancelled: Callable[[], bool] = lambda: False) -> dict[str, str] | None:
        deadline = datetime.now(timezone.utc).timestamp() + timeout
        while not self.done.is_set() and not cancelled() and datetime.now(timezone.utc).timestamp() < deadline:
            self.done.wait(1.0)
        return self.result


class GmailClient:
    """Stateless HTTP calls. `http` is an httpx.Client (tests pass one with a MockTransport)."""

    def __init__(self, client_id: str, client_secret: str, http: httpx.Client | None = None, timeout: float = 20.0):
        self.client_id = client_id
        self.client_secret = client_secret
        self.http = http or httpx.Client(timeout=timeout)

    # ------------------------------------------------------------------ sign-in
    def auth_url(self, redirect_uri: str, state: str, challenge: str) -> str:
        return AUTH + "?" + urlencode({
            "client_id": self.client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPES,
            "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256"})

    def exchange(self, code: str, verifier: str, redirect_uri: str) -> dict[str, Any]:
        return self._token({"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                            "redirect_uri": redirect_uri})

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        return self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def _token(self, form: dict[str, str]) -> dict[str, Any]:
        r = self.http.post(TOKEN, data={**form, "client_id": self.client_id, "client_secret": self.client_secret})
        body = _json(r)
        if r.status_code != 200 or not body.get("access_token"):
            raise GraphError(explain(body), str(body.get("error") or ""), r.status_code)
        return body

    # ------------------------------------------------------------------ read-only mail
    def _get(self, token: str, path: str, params: Any = None) -> dict[str, Any]:
        r = self.http.get(f"{GMAIL}{path}", params=params, headers={"Authorization": f"Bearer {token}"})
        body = _json(r)
        if r.status_code != 200:
            e = body.get("error") or {}
            msg = e.get("message") if isinstance(e, dict) else str(e)
            # Per-user quota: Google answers 429, or 403 with rateLimitExceeded / "Quota exceeded"; wait a minute.
            quota = r.status_code == 429 or (r.status_code == 403 and re.search(
                r"rate ?limit|quota", f"{msg} {json.dumps(e)[:2000]}", re.I) is not None)
            raise GraphError(f"Gmail returned {r.status_code}: {(msg or 'request failed')[:300]}", str(r.status_code),
                             r.status_code, _retry_after(r) or (60.0 if quota else None))
        return body

    def list_messages(self, token: str, since: datetime, limit: int,
                      skip: Callable[[str], bool] = lambda _id: False, *, receipts: bool = False) -> list[dict[str, Any]]:
        """Metadata (no bodies) of messages received after `since`, oldest first; sent mail, drafts and chats excluded.
        Messages `skip` says were already seen are not fetched."""
        q = f"after:{int(since.timestamp())} -in:sent -in:drafts -in:chats"
        if receipts:
            q += (' {"application received" "thank you for applying" "thank you for your application"'
                  ' "application confirmation" "received your application" "successfully applied"}'
                  ' {intern internship internships co-op}')
        ids: list[str] = []
        page: str | None = None
        while len(ids) < LIST_CAP:
            params: dict[str, Any] = {"q": q, "maxResults": 500}
            if page:
                params["pageToken"] = page
            body = self._get(token, "/messages", params)
            ids.extend(str(m["id"]) for m in body.get("messages") or [] if m.get("id"))
            page = body.get("nextPageToken")
            if not page:
                break
        out: list[dict[str, Any]] = []
        for mid in reversed(ids):  # Gmail lists newest first
            if len(out) >= limit:
                break
            if skip(mid):
                continue
            m = self._get(token, f"/messages/{mid}",
                          [("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject")])
            out.append(to_graph_shape(m))
        return out

    def message_text(self, token: str, message_id: str) -> str:
        """One message's body as plain text: the text/plain part, else the HTML part with tags removed (nothing
        is rendered, so scripts and remote images are never loaded)."""
        m = self._get(token, f"/messages/{message_id}", {"format": "full"})
        plain, htm = _parts(m.get("payload") or {})
        return plain or html_to_text(htm) or str(m.get("snippet") or "")


def _header(m: dict[str, Any], name: str) -> str:
    for h in (m.get("payload") or {}).get("headers") or []:
        if str(h.get("name") or "").lower() == name.lower():
            try:
                return str(make_header(decode_header(str(h.get("value") or ""))))
            except Exception:  # noqa: BLE001 - a malformed encoded word: keep it as sent
                return str(h.get("value") or "")
    return ""


def to_graph_shape(m: dict[str, Any]) -> dict[str, Any]:
    """Gmail message metadata in the field names the mail service reads (shared with Microsoft Graph)."""
    name, addr = parseaddr(_header(m, "From"))
    try:
        got = datetime.fromtimestamp(int(m.get("internalDate") or 0) / 1000, timezone.utc)
    except (TypeError, ValueError):
        got = datetime.now(timezone.utc)
    mid = str(m.get("id") or "")
    return {"id": mid, "subject": _header(m, "Subject"), "from": {"emailAddress": {"name": name, "address": addr}},
            "receivedDateTime": got.strftime("%Y-%m-%dT%H:%M:%SZ"), "bodyPreview": html.unescape(str(m.get("snippet") or "")),
            "isDraft": "DRAFT" in (m.get("labelIds") or []),
            "webLink": f"https://mail.google.com/mail/u/0/#all/{mid}" if re.fullmatch(r"[0-9a-f]+", mid) else None}


def _decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except ValueError:
        return ""


def _parts(p: dict[str, Any]) -> tuple[str, str]:
    """(text/plain, text/html) of a message payload, walking multipart parts; attachments are skipped."""
    plain, htm = "", ""
    mime = str(p.get("mimeType") or "")
    data = (p.get("body") or {}).get("data")
    if data and not p.get("filename"):
        if mime == "text/plain":
            plain = _decode(data)
        elif mime == "text/html":
            htm = _decode(data)
    for part in p.get("parts") or []:
        a, b = _parts(part)
        plain, htm = plain or a, htm or b
    return plain, htm


_DROP = re.compile(r"<(script|style|head|title)\b.*?</\1\s*>", re.I | re.S)
_BREAK = re.compile(r"<\s*(br|/p|/div|/tr|/li|/h[1-6])\b[^>]*>", re.I)


def html_to_text(s: str) -> str:
    if not s:
        return ""
    s = _BREAK.sub("\n", _DROP.sub(" ", s))
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return "\n".join(" ".join(line.split()) for line in s.splitlines() if line.strip())
