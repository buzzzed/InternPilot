"""The cloud deployment: signing in, sessions, the encrypted secret store, and the dashboard's guard on the internet."""
from __future__ import annotations

import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from internpilot.dashboard import auth as A
from internpilot.dashboard.app import create_app

URL = "https://pilot.example.test"
# The test client's websockets say "testserver" unless told: a browser sends the page's own host and origin.
WS_LOCAL = {"host": "127.0.0.1:8765", "origin": "http://127.0.0.1:8765"}


def ws_headers(client, **extra):
    """Its cookie jar doesn't follow onto websockets either (they go to ws://testserver)."""
    return {**WS_LOCAL, "cookie": f"ip_session={client.cookies.get('ip_session')}", **extra}
PASSWORD = "correct horse battery"


def code_for(secret: str, offset_steps: int = 0) -> str:
    return A.totp_code(secret, int(time.time() // 30) + offset_steps)


@pytest.fixture
def cloud(container):
    container.settings.public_url = URL
    app = create_app(container)
    client = TestClient(app, base_url=URL, headers={"X-InternPilot": "1", "Origin": URL})
    return container, app.state.cloud_auth, client


def set_up(cloud_auth, client) -> None:
    pending = json.loads(cloud_auth.setup_path.read_text())
    r = client.post("/setup", data={"token": pending["token"], "password": PASSWORD, "password2": PASSWORD,
                                    "code": code_for(pending["totp"])}, follow_redirects=False)
    assert r.status_code == 303, r.text


# ------------------------------------------------------------ primitives
def test_totp_matches_rfc6238_vectors():
    # RFC 6238 appendix B, SHA-1, secret "12345678901234567890", last 6 digits.
    import base64

    secret = base64.b32encode(b"12345678901234567890").decode()
    assert A.totp_code(secret, 59 // 30) == "287082"
    assert A.totp_code(secret, 1111111109 // 30) == "081804"
    assert A.totp_code(secret, 2000000000 // 30) == "279037"
    assert A.totp_match(secret, "287 082", now=59) == 1
    assert A.totp_match(secret, "000000", now=59) is None


def test_passwords_are_scrypt_hashed_and_checked():
    h = A.hash_password(PASSWORD)
    assert PASSWORD not in h and h.startswith("scrypt$")
    assert A.check_password(PASSWORD, h) and not A.check_password("wrong", h) and not A.check_password("x", "junk")


# ------------------------------------------------------------ the guard on the internet
def test_nothing_is_reachable_before_signing_in(cloud):
    c, auth, client = cloud
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/profile").status_code == 401
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/applications", follow_redirects=False).status_code == 303
    # The page no longer hands out a session, and the old local secret opens nothing.
    assert "ip_session" not in r.headers.get("set-cookie", "")
    local = (c.settings.data_path / ".dashboard_secret").read_text().strip()
    client.cookies.set("ip_session", local)
    assert client.get("/api/overview").status_code == 401
    client.cookies.clear()


def test_unknown_hosts_are_refused(cloud):
    _, _, client = cloud
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400


def test_setup_then_sign_in_and_out(cloud):
    c, auth, client = cloud
    assert not auth.configured()
    pending = json.loads(auth.setup_path.read_text())
    page = client.get(f"/setup?token={pending['token']}")
    assert page.status_code == 200 and pending["totp"] in page.text
    assert client.get("/setup?token=wrong").text.count("expired") == 1

    # A short password or a wrong code is refused; nothing is stored.
    bad = client.post("/setup", data={"token": pending["token"], "password": "short", "password2": "short",
                                      "code": code_for(pending["totp"])})
    assert bad.status_code == 400 and not auth.configured()
    set_up(auth, client)
    assert auth.configured() and not auth.setup_path.exists()
    assert oct(auth.path.stat().st_mode & 0o777) == "0o600"
    stored = auth.path.read_text()
    assert PASSWORD not in stored
    assert client.get("/api/overview").status_code == 200  # the setup signed this browser in

    # The setup link is single-use.
    assert client.get(f"/setup?token={pending['token']}").text.count("expired") == 1

    client.post("/api/auth/logout", json={})
    assert client.get("/api/overview").status_code == 401

    secret = json.loads(stored)["totp"]
    wrong = client.post("/login", data={"password": "nope nope nope", "code": code_for(secret, 1)})
    assert wrong.status_code == 401
    ok = client.post("/login", data={"password": PASSWORD, "code": code_for(secret, 1)}, follow_redirects=False)
    assert ok.status_code == 303
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert client.get("/api/overview").status_code == 200
    # The same code cannot be used twice (replay).
    client.cookies.clear()
    assert client.post("/login", data={"password": PASSWORD, "code": code_for(secret, 1)}).status_code == 401


def test_sign_in_attempts_are_limited(cloud):
    c, auth, client = cloud
    set_up(auth, client)
    client.cookies.clear()
    codes = [client.post("/login", data={"password": "guess guess guess", "code": "123456"}).status_code
             for _ in range(A.PER_IP_FAILURES + 1)]
    assert codes[-1] == 429 and set(codes[:-1]) == {401}
    secret = json.loads(auth.path.read_text())["totp"]
    # Even the right credentials wait out the window.
    assert client.post("/login", data={"password": PASSWORD, "code": code_for(secret)}).status_code == 429


def test_cross_site_posts_and_websockets_are_refused(cloud):
    c, auth, client = cloud
    set_up(auth, client)
    r = client.post("/api/control", json={"action": "pause"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/login", data={"password": PASSWORD, "code": "000000"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_hsts_is_sent_on_https(cloud):
    _, _, client = cloud
    h = client.get("/api/health").headers
    assert "max-age" in h.get("strict-transport-security", "")
    # Not no-referrer: with it, browsers send "Origin: null" on the site's own sign-in form, which is refused.
    assert h["referrer-policy"] == "same-origin"


def test_local_dashboard_is_unchanged(container):
    from conftest import dashboard_client

    client = dashboard_client(container)
    assert client.get("/api/overview").status_code == 200
    assert client.get("/login").status_code in (200, 404)  # the SPA (no sign-in page locally)
    assert "strict-transport-security" not in client.get("/api/health").headers


# ------------------------------------------------------------ secrets on a server
def test_encrypted_secret_store(tmp_path, monkeypatch):
    import keyring
    from cryptography.fernet import Fernet

    from internpilot import secrets

    before = keyring.get_keyring()
    monkeypatch.setenv(secrets.SECRET_KEY_ENV, Fernet.generate_key().decode())
    try:
        assert secrets.install_backend(tmp_path)
        secrets.store_secret("gmail_refresh_token", "1//token-value")
        secrets.store_anthropic_key("sk-ant-test")
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        assert secrets.keychain_get("gmail_refresh_token") == "1//token-value"
        assert secrets.anthropic_key() == "sk-ant-test"
        raw = (tmp_path / "secrets.enc").read_bytes()
        assert b"token-value" not in raw and b"sk-ant" not in raw
        assert oct((tmp_path / "secrets.enc").stat().st_mode & 0o777) == "0o600"
        secrets.delete_secret("gmail_refresh_token")
        assert secrets.keychain_get("gmail_refresh_token") is None
        # A different key cannot read the file.
        monkeypatch.setenv(secrets.SECRET_KEY_ENV, Fernet.generate_key().decode())
        secrets.install_backend(tmp_path)
        assert secrets.keychain_get("anthropic_api_key") is None  # decryption fails -> treated as missing
    finally:
        keyring.set_keyring(before)


def test_no_key_means_the_os_keychain(monkeypatch, tmp_path):
    from internpilot import secrets

    monkeypatch.delenv(secrets.SECRET_KEY_ENV, raising=False)
    assert secrets.install_backend(tmp_path) is False


def test_setup_page_shows_a_qr_code(cloud):
    _, auth, client = cloud
    token = json.loads(auth.setup_path.read_text())["token"]
    assert re.search(r'src="data:image/svg\+xml;base64,', client.get(f"/setup?token={token}").text)


# ------------------------------------------------------------ the assist browser in the website
def _drain_until(ws, want):
    """Next JSON message matching `want`, skipping frames (a JSON header followed by the JPEG)."""
    while True:
        m = ws.receive()
        if m.get("text"):
            msg = json.loads(m["text"])
            if want(msg):
                return msg


def test_assist_tab_is_shown_and_driven_from_the_website(container):
    import asyncio
    import threading

    from conftest import dashboard_client
    from test_portals import mkjob

    from internpilot.models import JobStatus

    c = container
    c.settings.application.assist_headless = True
    base = c.settings.discovery.fixture_url.rsplit("/api", 1)[0]
    job = mkjob(c, base, "/captcha/4")
    done: dict = {}
    t = threading.Thread(target=lambda: done.setdefault("app", c.application.apply(job, submit=False, human=True)),
                         daemon=True)
    t.start()
    client = dashboard_client(c)
    with client.websocket_connect(f"/api/remote/{job.id}/ws", headers=ws_headers(client)) as ws:
        header = _drain_until(ws, lambda m: m.get("type") == "frame")
        jpeg = ws.receive_bytes()
        assert jpeg[:2] == b"\xff\xd8" and header["w"] > 300 and "/captcha/4" in header["url"]
        assert job.id in client.get("/api/remote").json()["active"]

        session = c.application.remote_views.get(job.id)
        focus = "document.querySelector('input[type=text],input:not([type])').focus()"
        asyncio.run_coroutine_threadsafe(session.page.evaluate(focus), session.loop).result(10)
        ws.send_json({"type": "text", "text": "typed from the website"})
        ws.send_json({"type": "key", "key": "Tab"})
        ws.send_json({"type": "key", "key": "rm -rf"})  # not an allowed key: ignored
        ws.send_json({"type": "click", "x": 0.5, "y": 0.05})
        typed = None
        for _ in range(40):
            typed = asyncio.run_coroutine_threadsafe(session.page.evaluate(
                "[...document.querySelectorAll('input')].map(i => i.value).join('|')"), session.loop).result(10)
            if "typed from the website" in typed:
                break
            ws.receive()  # let the frames flow while the input lands
        assert "typed from the website" in typed

        ws.send_json({"type": "close"})  # Close window: the application keeps its place in Needs Attention
        ended = _drain_until(ws, lambda m: m.get("state") == "ended")
        assert ended["status"] in (JobStatus.NEEDS_HUMAN.value, None)
    t.join(60)
    assert done["app"].status.value == "needs_human"
    assert c.db.get_job(job.id).status == JobStatus.NEEDS_HUMAN
    assert c.application.remote_views.active() == []


def test_the_assist_stream_needs_the_session_and_this_sites_origin(container):
    from conftest import dashboard_client
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    anon = TestClient(create_app(container), base_url="http://127.0.0.1:8765")
    with pytest.raises(WebSocketDisconnect) as e, anon.websocket_connect(
            "/api/remote/x/ws", headers=WS_LOCAL) as ws:
        ws.receive_json()
    assert e.value.code == 4401
    signed = dashboard_client(container)
    with pytest.raises(WebSocketDisconnect) as e, signed.websocket_connect(
            "/api/remote/x/ws", headers=ws_headers(signed, origin="https://evil.example")) as ws:
        ws.receive_json()
    assert e.value.code == 4401
