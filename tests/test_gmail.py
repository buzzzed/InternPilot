"""Read-only Gmail: Google sign-in (loopback redirect, PKCE), sync and matching, all against a fake Google.

No real mailbox: Google's endpoints are an httpx.MockTransport, the Keychain is a dict. The sign-in redirect is a real
request to the one-shot listener on 127.0.0.1. Companies and people below are made up.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import dashboard_client
from test_mail import CONFIRM, GH_CODE, DictTokens, applied

from internpilot.container import build
from internpilot.db import Database
from internpilot.llm import FakeLLM
from internpilot.mail import Mail, MailError
from internpilot.mail.gmail import html_to_text, to_graph_shape
from internpilot.models import JobStatus, utcnow

GOOGLE_ID = "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com"
ME = "student@gmail.example"


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def id_token(email: str) -> str:
    return f"x.{b64(json.dumps({'email': email}))}.y"


class FakeGoogle:
    def __init__(self):
        self.messages: dict[str, dict] = {}   # id -> full message
        self.order: list[str] = []            # newest first, like Gmail
        self.calls: list[str] = []
        self.token_forms: list[dict] = []
        self.refresh_error: str | None = None

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(f"{req.method} {req.url.path}")
        if req.url.host == "oauth2.googleapis.com":
            form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.token_forms.append(form)
            assert form["client_secret"] == "GOCSPX-test-secret"
            if form["grant_type"] == "refresh_token":
                if self.refresh_error:
                    return httpx.Response(400, json={"error": self.refresh_error})
                return httpx.Response(200, json={"access_token": "AT2", "expires_in": 3600})
            assert form["grant_type"] == "authorization_code" and form["code"] == "CODE" and form["code_verifier"]
            return httpx.Response(200, json={"access_token": "AT", "refresh_token": "GRT", "expires_in": 3600,
                                             "id_token": id_token(ME)})
        assert req.method == "GET", "Gmail is only ever read"
        assert req.headers["Authorization"].startswith("Bearer ")
        path = req.url.path
        if path.endswith("/messages"):
            assert "after:" in req.url.params["q"] and "-in:sent" in req.url.params["q"]
            return httpx.Response(200, json={"messages": [{"id": i} for i in self.order]})
        mid = path.rsplit("/", 1)[-1]
        m = self.messages[mid]
        if req.url.params.get("format") == "metadata":
            return httpx.Response(200, json={k: v for k, v in m.items() if k != "payload"} |
                                  {"payload": {"headers": m["payload"]["headers"]}})
        return httpx.Response(200, json=m)

    def add(self, mid: str, sender: str, subject: str, body: str, minutes_ago: int = 1, html: bool = False,
            labels: tuple[str, ...] = ("INBOX",)) -> None:
        ms = int((utcnow() - timedelta(minutes=minutes_ago)).timestamp() * 1000)
        part = {"mimeType": "text/html" if html else "text/plain", "body": {"data": b64(body)}}
        self.messages[mid] = {"id": mid, "threadId": mid, "internalDate": str(ms), "snippet": body[:200],
                              "labelIds": list(labels),
                              "payload": {"mimeType": "multipart/alternative", "parts": [part],
                                          "headers": [{"name": "From", "value": sender},
                                                      {"name": "Subject", "value": subject}]}}
        self.order.insert(0, mid)


@pytest.fixture
def g():
    return FakeGoogle()


@pytest.fixture
def c(settings, g, monkeypatch):
    monkeypatch.setenv("INTERNPILOT_GMAIL_CLIENT_SECRET", "GOCSPX-test-secret")
    settings.mail.provider = "gmail"
    settings.mail.google_client_id = GOOGLE_ID
    c = build(settings, llm=FakeLLM(), sources=[])
    c.notes = []
    c.mail = Mail(settings, c.db, None, http=httpx.Client(transport=httpx.MockTransport(g.handler)),
                  tokens=DictTokens(), notifier=lambda t, m: c.notes.append((t, m)), sleep=lambda s: None)
    # The connected flag is published before the worker even starts. Await the
    # actual first sync in successful sign-in tests before disposing SQLite.
    first_sync = c.mail._safe_sync
    c.first_sync_done = threading.Event()

    def track_sync():
        try:
            first_sync()
        finally:
            c.first_sync_done.set()

    monkeypatch.setattr(c.mail, "_safe_sync", track_sync)
    yield c
    c.mail.cancel_sign_in()
    c.db.close()


def wait_for(cond, seconds: float = 10.0) -> None:
    end = time.time() + seconds
    while time.time() < end and not cond():
        time.sleep(0.05)
    assert cond()


def test_google_sign_in_asks_only_for_read_access_and_keeps_the_refresh_token(c, g):
    st = c.mail.connect()
    url = st["sign_in"]["auth_url"]
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith("https://accounts.google.com/") and q["code_challenge_method"] == "S256"
    assert q["scope"] == "openid email https://www.googleapis.com/auth/gmail.readonly"
    assert "send" not in url and "modify" not in url and q["access_type"] == "offline"
    assert q["redirect_uri"].startswith("http://127.0.0.1:")
    assert st["scopes"][0].startswith("gmail.readonly") and st["label"] == "Gmail"

    # A request without the sign-in's state is refused and changes nothing.
    bad = httpx.get(q["redirect_uri"], params={"code": "EVIL", "state": "wrong"})
    assert bad.status_code == 400 and c.mail.tokens.get() is None

    ok = httpx.get(q["redirect_uri"], params={"code": "CODE", "state": q["state"]})
    assert ok.status_code == 200 and "close this tab" in ok.text
    assert c.first_sync_done.wait(10)
    assert c.mail.status()["connected"] and not c.mail.status()["sign_in"]
    assert c.mail.tokens.get() == "GRT"
    assert c.mail.status()["account"] == ME
    form = g.token_forms[0]
    assert form["redirect_uri"] == q["redirect_uri"] and len(form["code_verifier"]) >= 43


def test_declined_on_google_page_explains(c):
    q = {k: v[0] for k, v in parse_qs(urlparse(c.mail.connect()["sign_in"]["auth_url"]).query).items()}
    httpx.get(q["redirect_uri"], params={"error": "access_denied", "state": q["state"]})
    wait_for(lambda: (c.mail.status()["sign_in"] or {}).get("state") == "error")
    assert "Test users" in c.mail.status()["sign_in"]["message"]
    assert not c.mail.status()["connected"]


def test_sync_reads_oldest_first_matches_and_never_refetches(c, g):
    c.mail.tokens.set("GRT")
    job = applied(c, "Acme Robotics", "Firmware Engineering Intern", JobStatus.SUBMIT_UNCERTAIN, 60)
    paused = applied(c, "Initech", "Hardware Intern", JobStatus.NEEDS_HUMAN, 20)
    g.add("a1", "Acme Robotics Hiring Team <no-reply@us.greenhouse-mail.io>", "Thank you for applying to Acme Robotics",
          CONFIRM, 30)
    g.add("a2", "=?UTF-8?B?SW5pdGVjaA==?= <no-reply@us.greenhouse-mail.io>",  # RFC 2047 encoded "Initech"
          "Security code for your application to Initech", GH_CODE.replace("Acme Robotics", "Initech"), 5)
    g.add("a3", "Campus News <news@example.edu>", "Weekend events", "Concert on Saturday.", 4)
    g.add("a4", "Me <student@gmail.example>", "Draft", "Thank you for applying", 3, labels=("DRAFT",))
    g.add("a5", "Acme Robotics Recruiting <talent@acme-robotics.example>", "Interview: Firmware Engineering Intern",
          "<html><style>p{}</style><script>alert(1)</script><p>We'd like to invite you to a technical "
          "interview.</p><p>Please share your availability.</p></html>", 2, html=True)
    out = c.mail.sync()
    assert out["listed"] == 5 and out["stored"] == 3 and out["updated"] == 1
    rows = {r["message_id"]: r for r in c.mail.recent()}
    assert rows["a1"]["kind"] == "confirmation" and rows["a1"]["job_id"] == job.id
    assert rows["a1"]["web_link"] == "https://mail.google.com/mail/u/0/#all/a1"
    assert rows["a2"]["code"] == "Xk7pQm2R" and rows["a2"]["job_id"] == paused.id
    assert rows["a2"]["sender_name"] == "Initech"
    assert rows["a5"]["kind"] == "interview" and "alert" not in rows["a5"]["snippet"]
    assert c.db.get_job(job.id).status == JobStatus.SUBMITTED
    assert all(not call.startswith(("POST /gmail", "PUT", "DELETE")) for call in g.calls)

    g.calls.clear()
    g.add("a6", "Initech <no-reply@us.greenhouse-mail.io>", "Update on your application",
          "Unfortunately, we have decided to move forward with other candidates.", 1)
    assert c.mail.sync()["stored"] == 1
    fetched = [x for x in g.calls if "/messages/" in x]
    assert all("/a6" in x for x in fetched), fetched  # seen messages are not fetched again


def test_expired_google_sign_in_asks_to_connect_again(c, g):
    c.mail.tokens.set("GRT")
    g.refresh_error = "invalid_grant"
    with pytest.raises(MailError) as e:
        c.mail.sync()
    assert e.value.status == 401 and "7 days" in e.value.detail
    assert c.mail.tokens.get() is None


def test_switching_provider_starts_the_new_mailbox_fresh(c, g):
    c.db.set_state("mail_provider", "outlook")
    c.db.set_state("mail_watermark", utcnow().isoformat())
    c.mail.tokens.set("GRT")
    g.add("old", "Acme <no-reply@us.greenhouse-mail.io>", "Thank you for applying to Acme", CONFIRM, 60 * 24 * 3)
    applied(c, "Acme", "Firmware Engineering Intern", JobStatus.SUBMITTED, 60 * 24 * 4)
    assert c.mail.sync()["stored"] == 1  # read from the look-back window, not Outlook's watermark
    assert c.db.get_state("mail_provider") == "gmail"


def test_unconfigured_without_the_secret(c, monkeypatch):
    monkeypatch.delenv("INTERNPILOT_GMAIL_CLIENT_SECRET")
    monkeypatch.setattr("internpilot.secrets.get_secret", lambda env, account: None)
    assert not c.mail.status()["configured"]
    with pytest.raises(MailError):
        c.mail.connect()


def test_metadata_and_html_helpers():
    m = {"id": "abc123", "internalDate": "1700000000000", "snippet": "Thanks &amp; regards", "labelIds": [],
         "payload": {"headers": [{"name": "From", "value": '"Jane Doe" <jane@initech.example>'},
                                 {"name": "Subject", "value": "=?utf-8?q?Caf=C3=A9_intern?="}]}}
    s = to_graph_shape(m)
    assert s["from"]["emailAddress"] == {"name": "Jane Doe", "address": "jane@initech.example"}
    assert s["subject"] == "Café intern" and s["bodyPreview"] == "Thanks & regards"
    assert s["receivedDateTime"] == "2023-11-14T22:13:20Z" and not s["isDraft"]
    assert html_to_text("<p>Hi&nbsp;there</p><script>x()</script><br>Bye") == "Hi there\nBye"


def test_dashboard_saves_the_secret_to_the_keychain_only(c, monkeypatch):
    stored = {}
    monkeypatch.setattr("internpilot.secrets.store_secret", lambda k, v: stored.__setitem__(k, v))
    with dashboard_client(c) as client:
        r = client.post("/api/mail/gmail-secret", json={"client_secret": "GOCSPX-new-secret"})
        assert r.status_code == 200 and "GOCSPX" not in r.text
        assert stored == {"gmail_client_secret": "GOCSPX-new-secret"}
        assert client.post("/api/mail/gmail-secret", json={"client_secret": "has space in it"}).status_code == 422
        r = client.post("/api/mail/gmail-secret", json={"client_secret": GOOGLE_ID})  # the ID pasted by mistake
        assert r.status_code == 422 and "client ID" in r.json()["detail"]
        st = client.get("/api/mail").json()
        assert st["provider"] == "gmail" and st["configured"] and st["google_client_id"] == GOOGLE_ID


def test_gmail_quota_403_backs_off_instead_of_failing_every_check(c, g):
    c.mail.tokens.set("GRT")
    real = g.handler

    def limited(req):
        if req.url.path.endswith("/messages"):
            return httpx.Response(403, json={"error": {"code": 403, "message": "Quota exceeded for quota metric "
                                                       "'Total Query Cost' and limit 'Units per minute per user'"}})
        return real(req)
    c.mail.http = httpx.Client(transport=httpx.MockTransport(limited))
    with pytest.raises(MailError) as e:
        c.mail.sync()
    assert "slow down" in e.value.detail
    assert float(c.db.get_state("mail_backoff_until")) > time.time() + 30


def test_on_the_server_google_returns_to_the_website(c, g):
    """Cloud: no 127.0.0.1 listener; Google redirects to https://<site>/api/mail/gmail/callback."""
    client = dashboard_client(c)  # the signed-in browser Google sends back (sign-in itself: test_cloud.py)
    c.settings.public_url = "https://pilot.example.test"
    st = c.mail.connect()
    q = {k: v[0] for k, v in parse_qs(urlparse(st["sign_in"]["auth_url"]).query).items()}
    assert q["redirect_uri"] == "https://pilot.example.test/api/mail/gmail/callback"
    assert client.get("/api/mail/gmail/callback", params={"code": "EVIL", "state": "wrong"}).status_code == 400
    assert c.mail.tokens.get() is None
    ok = client.get("/api/mail/gmail/callback", params={"code": "CODE", "state": q["state"]})
    assert ok.status_code == 200 and "Gmail connected" in ok.text
    assert c.first_sync_done.wait(10)
    assert c.mail.status()["connected"] and not c.mail.status()["sign_in"]
    assert c.mail.tokens.get() == "GRT" and g.token_forms[0]["redirect_uri"] == q["redirect_uri"]


def test_receipt_import_is_read_only_and_does_not_move_sync_cursor(c, g):
    from internpilot.mail.destinations import destinations
    c.mail.tokens.value = "GRT"
    g.add("abc", "Example Careers <noreply@example.com>", "Thank you for applying to Example",
          "We received your application for the Engineering Intern position. Location: Austin, TX.")
    g.add("def", "Other <hr@other.com>", "Your application update",
          "Unfortunately we will not move forward with your application for the Finance Intern position.")
    c.mail.import_receipts()
    c.mail.import_receipts()
    rows = destinations(c.db)
    assert len(rows) == 1 and rows[0]["company"] == "Example"
    assert rows[0]["location"] == "Austin, TX"
    assert not c.db.get_state("mail_watermark") and not c.notes and not c.db.list_jobs()


# ------------------------------------------------------------------ hosted accounts: one shared Google connection
def _managed(c, monkeypatch, ready=True):
    from internpilot.mail import service

    monkeypatch.setattr(service, "is_tenant", lambda: True)
    c.settings.public_url = "https://pilot.example.test"
    if ready:
        monkeypatch.setenv("INTERNPILOT_GMAIL_CLIENT_ID", GOOGLE_ID)
    else:
        monkeypatch.delenv("INTERNPILOT_GMAIL_CLIENT_SECRET", raising=False)
        c.settings.mail.google_client_id = ""


def test_a_hosted_account_connects_without_a_google_project_of_its_own(c, g, monkeypatch):
    client = dashboard_client(c)          # the signed-in browser, as the gateway forwards it
    _managed(c, monkeypatch)
    st = c.mail.status()
    assert st["managed"] and st["configured"] and not st["connected"] and st["google_client_id"] is None
    r = client.post("/api/mail/gmail-secret", json={"client_secret": "GOCSPX-someone-elses"})
    assert r.status_code == 403                                   # the shared connection isn't theirs to change
    assert c.mail.connect()["sign_in"]["auth_url"].startswith("https://accounts.google.com/")


def test_a_hosted_account_is_told_when_gmail_is_not_ready(c, monkeypatch):
    _managed(c, monkeypatch, ready=False)
    monkeypatch.setattr("internpilot.secrets.get_secret", lambda *a: None)
    st = c.mail.status()
    assert st["managed"] and not st["configured"]
    with pytest.raises(MailError) as e:
        c.mail.connect()
    assert "administrator" in e.value.detail and "OAuth client" not in e.value.detail


def test_sign_in_without_the_gmail_permission_is_not_a_connection(c, g):
    """Google lets people untick the Gmail box and still returns a token."""
    real = c.mail.http._transport.handler

    def unticked(req):
        r = real(req)
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={**r.json(), "scope": "openid email"})
        return r
    c.mail.http = httpx.Client(transport=httpx.MockTransport(unticked))
    c.settings.public_url = "https://pilot.example.test"
    q = {k: v[0] for k, v in parse_qs(urlparse(c.mail.connect()["sign_in"]["auth_url"]).query).items()}
    assert c.mail.gmail_callback({"code": "CODE", "state": q["state"]})
    wait_for(lambda: (c.mail.status()["sign_in"] or {}).get("state") == "error")
    assert "box" in c.mail.status()["sign_in"]["message"] and not c.mail.connected()


def test_two_people_connect_their_own_inboxes_through_one_google_client(tmp_path, monkeypatch):
    """The client is shared; the sign-in, the token, the account and the emails are not."""
    from internpilot.config import Settings

    people = {}
    for who in ("ada", "ben"):
        google = FakeGoogle()
        email = f"{who}@gmail.example"

        def handler(req, google=google, email=email, who=who):
            r = google.handler(req)
            if req.url.host == "oauth2.googleapis.com":
                return httpx.Response(200, json={**r.json(), "refresh_token": f"RT-{who}", "id_token": id_token(email)})
            return r
        google.add(f"m-{who}", "Example Careers <noreply@example.com>", f"Thank you for applying to {who.title()} Labs",
                   f"We received your application for the Intern position at {who.title()} Labs.")
        root = tmp_path / who
        root.mkdir()
        s = Settings(data_dir=str(root), db_path=str(root / "i.db"), public_url="https://pilot.example.test")
        s.mail.provider, s.mail.google_client_id = "gmail", GOOGLE_ID
        monkeypatch.setenv("INTERNPILOT_GMAIL_CLIENT_SECRET", "GOCSPX-test-secret")
        box = Mail(s, Database(s.db_path), None, http=httpx.Client(transport=httpx.MockTransport(handler)),
                   tokens=DictTokens(), notifier=lambda t, m: None, sleep=lambda x: None)
        monkeypatch.setattr(box, "_safe_sync", lambda: None)
        people[who] = box
    ada, ben = people["ada"], people["ben"]
    try:
        state = {w: parse_qs(urlparse(b.connect()["sign_in"]["auth_url"]).query)["state"][0] for w, b in people.items()}
        assert not ben.gmail_callback({"code": "CODE", "state": state["ada"]})     # Ada's sign-in can't land on Ben
        for w, b in people.items():
            assert b.gmail_callback({"code": "CODE", "state": state[w]})
            wait_for(b.connected)
            wait_for(lambda b=b: b.status()["sign_in"] is None)
            b.sync()
        for w, b in people.items():
            assert b.tokens.get() == f"RT-{w}" and b.status()["account"] == f"{w}@gmail.example"
            assert [f"{w.title()} Labs" in e["subject"] for e in b.recent(10)] == [True]
        ada.disconnect()
        assert not ada.connected() and ben.connected()
    finally:
        for b in people.values():
            b.cancel_sign_in()
            b.db.close()
