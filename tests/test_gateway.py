"""Multi-user beta gateway: invitations, accounts, sessions, admin access and isolation rules (no agents started)."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from internpilot.dashboard.auth import totp_code
from internpilot.gateway import crypto
from internpilot.gateway.accounts import AuthError
from internpilot.gateway.server import create_app

KEY = "k" * 48
PW = "correct horse battery staple"


@pytest.fixture()
def gw(tmp_path):
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    return app


def client(app) -> TestClient:
    return TestClient(app, base_url="https://testserver")


def make_admin(app, email="owner@example.org") -> tuple[TestClient, str]:
    """The owner: created through the one-time setup token, then an authenticator app (admins must have one)."""
    store = app.state.store
    store.set_kv("setup_token_hash", crypto.token_hash("setup-tok"))
    c = client(app)
    r = c.post("/gw/setup", json={"token": "setup-tok", "email": email, "password": PW, "name": "Owner"})
    assert r.status_code == 200, r.text
    assert c.post("/gw/account/mfa/begin", json={"password": "wrong password!"}).status_code == 401
    begin = c.post("/gw/account/mfa/begin", json={"password": PW}).json()
    secret = begin["secret"]
    code = totp_code(secret, int(time.time()) // 30)
    r = c.post("/gw/account/mfa/enable", json={"code": code})
    assert r.status_code == 200, r.text
    # sign in again with the code so the session counts as two-factor
    c.post("/gw/logout")
    store.update_user(store.user_by_email(email)["id"], totp_last_step=0)
    code = totp_code(secret, int(time.time()) // 30)
    r = c.post("/gw/login", json={"email": email, "password": PW, "code": code})
    assert r.status_code == 200, r.text
    return c, secret


def invite(admin: TestClient, **kw) -> dict:
    r = admin.post("/gw/admin/invitations", json=kw)
    assert r.status_code == 200, r.text
    return r.json()


def register(app, token: str, email: str, pw: str = PW) -> TestClient:
    c = client(app)
    r = c.post("/gw/register", json={"invite": token, "email": email, "password": pw, "name": "T",
                                     "accept_terms": True})
    assert r.status_code == 200, r.text
    return c


# ------------------------------------------------------------------ registration needs a valid invitation
def test_no_invitation_no_account(gw):
    c = client(gw)
    r = c.post("/gw/register", json={"invite": "", "email": "a@example.org", "password": PW, "accept_terms": True})
    assert r.status_code == 400
    r = c.post("/gw/register", json={"invite": "made-up-token", "email": "a@example.org", "password": PW,
                                     "accept_terms": True})
    assert r.status_code == 400 and r.json()["code"] == "invalid_invite"
    assert gw.state.store.user_by_email("a@example.org") is None


def test_invitation_link_and_code_work_once(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    assert client(gw).post("/gw/invite/check", json={"invite": inv["token"]}).json()["valid"]
    register(gw, inv["token"], "first@example.org")
    r = client(gw).post("/gw/register", json={"invite": inv["token"], "email": "second@example.org",
                                              "password": PW, "accept_terms": True})
    assert r.status_code == 400 and r.json()["code"] == "invalid_invite"
    inv2 = invite(admin)
    register(gw, inv2["code"].lower().replace("-", " "), "coded@example.org")  # code, typed loosely


def test_expired_and_revoked_invitations(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    from sqlalchemy import update

    from internpilot.gateway.store import invitations
    gw.state.store.run(update(invitations).where(invitations.c.id == inv["id"]).values(expires_at=int(time.time()) - 1))
    r = client(gw).post("/gw/invite/check", json={"invite": inv["token"]})
    assert r.status_code == 404
    inv2 = invite(admin)
    assert admin.post(f"/gw/admin/invitations/{inv2['id']}/revoke").json()["ok"]
    r = client(gw).post("/gw/register", json={"invite": inv2["token"], "email": "x@example.org", "password": PW,
                                              "accept_terms": True})
    assert r.status_code == 400
    states = {i["id"]: i["state"] for i in admin.get("/gw/admin/invitations").json()}
    assert states[inv["id"]] == "expired" and states[inv2["id"]] == "revoked"


def test_invitation_for_one_address(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin, email="named@example.org")
    r = client(gw).post("/gw/register", json={"invite": inv["token"], "email": "other@example.org", "password": PW,
                                              "accept_terms": True})
    assert r.status_code == 400 and r.json()["code"] == "invite_email"
    register(gw, inv["token"], "named@example.org")


def test_concurrent_redemption_spends_one_use(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin, max_uses=1)
    acc = gw.state.accounts
    barrier = threading.Barrier(8)

    def go(i: int):
        barrier.wait()
        try:
            acc.register(inv["token"], f"race{i}@example.org", PW, "", True, f"10.0.0.{i}")
            return True
        except AuthError:
            return False

    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(go, range(8)))
    assert results.count(True) == 1
    row = admin.get("/gw/admin/invitations").json()[0]
    assert row["uses"] == 1 and len(row["accepted_by"]) == 1


def test_multi_use_invitation_and_user_cap(gw):
    admin, _ = make_admin(gw)
    admin.patch("/gw/admin/settings", json={"values": {"max_users": 2}})
    inv = invite(admin, max_uses=5)
    register(gw, inv["token"], "u1@example.org")
    register(gw, inv["token"], "u2@example.org")
    r = client(gw).post("/gw/register", json={"invite": inv["token"], "email": "u3@example.org", "password": PW,
                                              "accept_terms": True})
    assert r.status_code == 403 and r.json()["code"] == "full"
    assert admin.get("/gw/admin/invitations").json()[0]["uses"] == 2  # the refused attempt didn't spend a use


def test_registration_kill_switch_and_terms(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin, max_uses=3)
    r = client(gw).post("/gw/register", json={"invite": inv["token"], "email": "t@example.org", "password": PW,
                                              "accept_terms": False})
    assert r.status_code == 400
    admin.patch("/gw/admin/settings", json={"values": {"registration_enabled": False}})
    r = client(gw).post("/gw/register", json={"invite": inv["token"], "email": "t@example.org", "password": PW,
                                              "accept_terms": True})
    assert r.status_code == 403 and r.json()["code"] == "registration_closed"


def test_weak_passwords_refused(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin, max_uses=5)
    for pw in ("short", "password1234", "aaaaaaaaaaaaaaaa", "weakling@example.org-1"):
        r = client(gw).post("/gw/register", json={"invite": inv["token"], "email": "weakling@example.org",
                                                  "password": pw, "accept_terms": True})
        assert r.status_code == 400, pw


# ------------------------------------------------------------------ sign-in, sessions, enumeration
def test_login_messages_do_not_reveal_accounts(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    register(gw, inv["token"], "real@example.org")
    a = client(gw).post("/gw/login", json={"email": "real@example.org", "password": "wrong password here"})
    b = client(gw).post("/gw/login", json={"email": "nobody@example.org", "password": "wrong password here"})
    assert a.status_code == b.status_code == 401 and a.json()["detail"] == b.json()["detail"]
    f1 = client(gw).post("/gw/forgot", json={"email": "real@example.org"}).json()
    f2 = client(gw).post("/gw/forgot", json={"email": "nobody@example.org"}).json()
    assert f1 == f2


def test_brute_force_is_rate_limited(gw):
    make_admin(gw)
    c = client(gw)
    codes = [c.post("/gw/login", json={"email": "owner@example.org", "password": f"guess number {i}"}).status_code
             for i in range(12)]
    assert codes[-1] == 429


def test_passwords_and_tokens_are_hashed(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    register(gw, inv["token"], "hash@example.org")
    raw = (gw.state.store.path).read_bytes()
    assert PW.encode() not in raw and inv["token"].encode() not in raw and inv["code"].encode() not in raw
    u = gw.state.store.user_by_email("hash@example.org")
    assert u["password_hash"].startswith("$argon2id$")


def test_session_cookie_flags_and_fixation(gw):
    make_admin(gw)
    c = client(gw)
    c.cookies.set("__Host-ip_session", "attacker-chosen", domain="testserver")
    r = c.post("/gw/login", json={"email": "owner@example.org", "password": PW, "code": "000000"})
    # admin has MFA: a wrong code is refused and no session is created
    assert r.status_code == 401
    assert c.get("/gw/me").json()["user"] is None  # the planted cookie means nothing


def test_sign_out_everywhere_and_password_change(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    a = register(gw, inv["token"], "multi@example.org")
    b = client(gw)
    assert b.post("/gw/login", json={"email": "multi@example.org", "password": PW}).status_code == 200
    assert len(a.get("/gw/account/sessions").json()) == 2
    r = a.post("/gw/account/password", json={"current": PW, "new": "a different long passphrase"})
    assert r.status_code == 200
    assert b.get("/gw/me").json()["user"] is None and a.get("/gw/me").json()["user"] is not None
    assert b.post("/gw/login", json={"email": "multi@example.org", "password": "a different long passphrase"}
                  ).status_code == 200
    a.post("/gw/logout-all")
    assert b.get("/gw/me").json()["user"] is None and a.get("/gw/me").json()["user"] is not None


def test_password_reset_link_works_once(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    u = register(gw, inv["token"], "reset@example.org")
    uid = u.get("/gw/me").json()["user"]["id"]
    gw.state.store.update_user(uid, email_verified=1)
    url = admin.post(f"/gw/admin/users/{uid}/reset-link").json()["url"]
    token = url.split("token=")[1]
    c = client(gw)
    assert c.post("/gw/reset", json={"token": token, "password": "brand new passphrase ok"}).status_code == 200
    assert c.post("/gw/reset", json={"token": token, "password": "another new passphrase"}).status_code == 400
    assert u.get("/gw/me").json()["user"] is None  # existing sessions end
    assert c.post("/gw/login", json={"email": "reset@example.org", "password": "brand new passphrase ok"}
                  ).status_code == 200


def test_email_verification(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    u = register(gw, inv["token"], "verify@example.org")
    me = u.get("/gw/me").json()["user"]
    assert not me["email_verified"]
    r = u.get("/api/status")
    assert r.status_code == 403 and r.json()["code"] == "verify_email"  # no agent until confirmed
    token = gw.state.accounts.verify_token(me["id"])
    assert client(gw).post("/gw/verify", json={"token": token}).status_code == 200
    assert client(gw).post("/gw/verify", json={"token": token}).status_code == 400
    assert u.get("/gw/me").json()["user"]["email_verified"]


def test_user_mfa_and_recovery_code(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    u = register(gw, inv["token"], "mfa@example.org")
    secret = u.post("/gw/account/mfa/begin", json={"password": PW}).json()["secret"]
    codes = u.post("/gw/account/mfa/enable", json={"code": totp_code(secret, int(time.time()) // 30)}).json()[
        "recovery_codes"]
    c = client(gw)
    r = c.post("/gw/login", json={"email": "mfa@example.org", "password": PW})
    assert r.status_code == 401 and r.json()["code"] == "mfa_required"
    assert c.post("/gw/login", json={"email": "mfa@example.org", "password": PW, "code": codes[0]}).status_code == 200
    c2 = client(gw)
    assert c2.post("/gw/login", json={"email": "mfa@example.org", "password": PW, "code": codes[0]}).status_code == 401


# ------------------------------------------------------------------ administration
def test_admin_endpoints_refuse_users(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    u = register(gw, inv["token"], "plain@example.org")
    for path in ("/gw/admin/overview", "/gw/admin/users", "/gw/admin/invitations", "/gw/admin/audit",
                 "/gw/admin/feedback", "/gw/admin/settings", "/gw/admin/security", "/gw/admin/waitlist",
                 "/gw/admin/costs"):
        assert u.get(path).status_code == 404, path
        assert client(gw).get(path).status_code == 401, path
    assert u.post("/gw/admin/invitations", json={}).status_code == 404
    assert u.patch("/gw/admin/settings", json={"values": {"max_users": 99}}).status_code == 404
    uid = u.get("/gw/me").json()["user"]["id"]
    assert u.patch(f"/gw/admin/users/{uid}", json={"status": "active"}).status_code == 404


def test_admin_needs_two_factor_session(gw):
    gw.state.store.set_kv("setup_token_hash", crypto.token_hash("t"))
    c = client(gw)
    c.post("/gw/setup", json={"token": "t", "email": "o@example.org", "password": PW})
    r = c.get("/gw/admin/overview")
    assert r.status_code == 403 and r.json()["code"] == "mfa_setup"
    # the setup token works once
    assert client(gw).post("/gw/setup", json={"token": "t", "email": "p@example.org", "password": PW}
                           ).status_code == 404


def test_suspend_and_restore(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    u = register(gw, inv["token"], "sus@example.org")
    uid = u.get("/gw/me").json()["user"]["id"]
    assert admin.patch(f"/gw/admin/users/{uid}", json={"status": "suspended"}).status_code == 200
    assert u.get("/gw/me").json()["user"] is None
    r = client(gw).post("/gw/login", json={"email": "sus@example.org", "password": PW})
    assert r.status_code == 403
    admin.patch(f"/gw/admin/users/{uid}", json={"status": "active"})
    assert client(gw).post("/gw/login", json={"email": "sus@example.org", "password": PW}).status_code == 200
    actions = [a["action"] for a in admin.get("/gw/admin/audit").json()]
    assert "user.updated" in actions and "invitation.created" in actions


def test_waitlist_grants_nothing(gw):
    admin, _ = make_admin(gw)
    c = client(gw)
    assert c.post("/gw/waitlist", json={"email": "wait@example.org", "name": "W"}).status_code == 200
    assert c.post("/gw/waitlist", json={"email": "wait@example.org"}).json()["ok"]  # same answer twice
    assert gw.state.store.user_by_email("wait@example.org") is None
    w = admin.get("/gw/admin/waitlist").json()[0]
    inv = admin.post(f"/gw/admin/waitlist/{w['id']}/approve").json()
    register(gw, inv["token"], "wait@example.org")


def test_waitlist_field_and_bot_trap(gw):
    admin, _ = make_admin(gw)
    c = client(gw)
    fields = c.get("/gw/config").json()["waitlist_fields"]
    assert "Mechanical" in fields and "Computer / Software" in fields
    r = c.post("/gw/waitlist", json={"email": "civil@example.org", "field": "Civil", "note": "Summer 2027"})
    assert r.status_code == 200
    assert c.post("/gw/waitlist", json={"email": "odd@example.org", "field": "Astrology"}).status_code == 400
    # a hidden field only bots fill: answered like any other request, never kept
    bot = c.post("/gw/waitlist", json={"email": "bot@example.org", "website": "http://spam.example"})
    assert bot.status_code == 200 and bot.json() == r.json()
    rows = {w["email"]: w for w in admin.get("/gw/admin/waitlist").json()}
    assert set(rows) == {"civil@example.org"}
    assert rows["civil@example.org"]["note"] == "Field: Civil\nSummer 2027"
    kinds = [e["kind"] for e in admin.get("/gw/admin/security").json()["events"]]
    assert "waitlist_trap" in kinds


def test_public_pages_serve_only_the_app_shell(gw):
    """The homepage and access pages are the same HTML shell for everyone; agent data needs a session."""
    c = client(gw)
    for path in ("/", "/login", "/join", "/waitlist", "/request-access", "/forgot", "/welcome"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html"), path
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    for path in ("/api/overview", "/api/jobs", "/api/logos", "/api/profile"):
        assert c.get(path).status_code == 401, path


def test_feedback_minimal_context(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    u = register(gw, inv["token"], "fb@example.org")
    assert u.post("/gw/feedback", json={"kind": "bug", "message": "The button did nothing", "page": "/explore"}
                  ).status_code == 200
    assert u.post("/gw/feedback", json={"kind": "nonsense", "message": "x x x"}).status_code == 400
    rows = admin.get("/gw/admin/feedback").json()
    assert rows[0]["context"]["page"] == "/explore" and set(rows[0]["context"]) == {"page", "job_id", "agent"}
    assert admin.patch(f"/gw/admin/feedback/{rows[0]['id']}", json={"status": "resolved"}).status_code == 200


def test_delete_account_removes_everything(gw, tmp_path):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    u = register(gw, inv["token"], "gone@example.org")
    uid = u.get("/gw/me").json()["user"]["id"]
    folder = tmp_path / "users" / uid
    assert folder.is_dir()
    (folder / "profile.yaml").write_text("name: test\n")
    assert u.post("/gw/account/delete", json={"password": PW, "confirm": "nope"}).status_code == 400
    assert u.post("/gw/account/delete", json={"password": PW, "confirm": "DELETE"}).status_code == 200
    assert not folder.exists() and gw.state.store.user(uid) is None
    assert client(gw).post("/gw/login", json={"email": "gone@example.org", "password": PW}).status_code == 401


# ------------------------------------------------------------------ request safety
def test_cross_site_writes_refused(gw):
    make_admin(gw)
    c = client(gw)
    r = c.post("/gw/login", json={"email": "owner@example.org", "password": PW},
               headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = c.post("/gw/waitlist", data={"email": "form@example.org"})  # a plain form post, no Origin
    assert r.status_code == 415


def test_unknown_host_refused_and_headers(gw):
    c = TestClient(gw, base_url="https://evil.example")
    assert c.get("/").status_code == 400 and c.get("/gw/config").status_code == 400
    # the container's own health check calls 127.0.0.1; health says nothing about anyone
    local = TestClient(gw, base_url="http://127.0.0.1:8765")
    assert local.get("/api/health").status_code == 200 and local.get("/gw/health").status_code == 200
    r = client(gw).get("/gw/config")
    h = r.headers
    assert "frame-ancestors 'none'" in h["content-security-policy"] and h["x-frame-options"] == "DENY"
    assert h["strict-transport-security"].startswith("max-age=") and h["cache-control"] == "no-store"


def test_agent_api_needs_a_session(gw):
    assert client(gw).get("/api/status").status_code == 401
    assert client(gw).get("/receipts/x.png").status_code == 401


def test_cell_environment_is_isolated(gw, tmp_path, monkeypatch):
    """What one person's agent is started with: its own folder and key, beta limits, never the master key."""
    monkeypatch.setenv("INTERNPILOT_SECRET_KEY", KEY)
    monkeypatch.setenv("INTERNPILOT_SMTP_PASSWORD", "smtp-secret")
    admin, _ = make_admin(gw)
    inv = invite(admin, max_uses=2)
    a = register(gw, inv["token"], "iso-a@example.org").get("/gw/me").json()["user"]
    b = register(gw, inv["token"], "iso-b@example.org").get("/gw/me").json()["user"]
    cells = gw.state.cells
    ua, ub = gw.state.store.user(a["id"]), gw.state.store.user(b["id"])
    ea, eb = cells.env(ua, 9001, "s1"), cells.env(ub, 9002, "s2")
    assert ea["INTERNPILOT_SECRET_KEY"] != KEY and ea["INTERNPILOT_SECRET_KEY"] != eb["INTERNPILOT_SECRET_KEY"]
    assert "INTERNPILOT_SMTP_PASSWORD" not in ea
    assert ea["INTERNPILOT_CONFIG"].startswith(str(tmp_path / "users" / a["id"]))
    assert ea["INTERNPILOT_SECRETS_FILE"].startswith(str(tmp_path / "users" / a["id"]))
    assert ea["INTERNPILOT_DRY_RUN"] == "1" and ea["INTERNPILOT_DASHBOARD_HOST"] == "127.0.0.1"
    import json

    pol = json.loads(ea["INTERNPILOT_TENANT_POLICY"])
    assert "llm" in pol["locked"] and pol["caps"]["application.max_per_day"] == 15
    owner = gw.state.store.user_by_email("owner@example.org")
    assert "INTERNPILOT_TENANT_POLICY" not in cells.env(owner, 9003, "s3")
    with pytest.raises(ValueError):
        cells.folder("../" + a["id"])


def test_every_account_gets_the_services_gmail_client_or_none(gw, monkeypatch):
    """One Google client for the service; a typo in it turns Gmail off and never stops an agent."""
    from internpilot.config import load_settings
    from internpilot.gateway.cells import gmail_client

    admin, _ = make_admin(gw)
    a = register(gw, invite(admin)["token"], "mail-a@example.org").get("/gw/me").json()["user"]
    user, owner = gw.state.store.user(a["id"]), gw.state.store.user_by_email("owner@example.org")
    good = "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com"
    names = ("INTERNPILOT_GMAIL_CLIENT_ID", "INTERNPILOT_GMAIL_CLIENT_SECRET")
    for cid, secret, on in ((good, "GOCSPX-synthetic", True), (good, "", False), ("", "GOCSPX-synthetic", False),
                            ("typo", "GOCSPX-synthetic", False), (good, "two words", False)):
        for k, v in zip(names, (cid, secret), strict=True):
            monkeypatch.setenv(k, v)
        for who in (user, owner):
            env = gw.state.cells.env(who, 9001, "s")
            assert [env.get(k) for k in names] == ([cid, secret] if on else [None, None])
        assert bool(gmail_client()) is on
    monkeypatch.setenv(names[0], good)
    s = load_settings(gw.state.cells.env(user, 9001, "s")["INTERNPILOT_CONFIG"])
    assert s.mail.provider == "gmail" and s.mail.google_client_id == good


def test_owner_data_moves_into_the_admin_account(tmp_path):
    """The single-user server's files go to users/<id>/ under the administrator created at /setup; secrets are
    re-encrypted to that account's own key; discovery settings go to the catalog; a rerun changes nothing."""
    import yaml
    from cryptography.fernet import Fernet

    from internpilot.gateway.migrate import migrate_owner
    from internpilot.gateway.store import Store

    master = Fernet.generate_key().decode()
    root = tmp_path / "data"
    (root / "receipts").mkdir(parents=True)
    (root / "receipts" / "r1.json").write_text("{}")
    (root / "internpilot.db").write_bytes(b"db")
    (root / "profile.yaml").write_text("name: Example\n")
    (root / "models").mkdir()
    (root / "secrets.enc").write_bytes(Fernet(master.encode()).encrypt(b'{"InternPilot": {"k": "v"}}'))
    legacy_cfg = tmp_path / "config.yaml"
    legacy_cfg.write_text(yaml.safe_dump({"data_dir": "data", "discovery": {"interval_minutes": 90},
                                          "targets": {"roles": ["software"]}}))
    store = Store(root / "gateway.db")
    keys = crypto.Keys(master)
    uid = migrate_owner(root, legacy_cfg, store, keys, master)
    assert uid and store.get_kv("owner_user_id") == uid
    home = root / "users" / uid
    assert (home / "internpilot.db").read_bytes() == b"db" and (home / "receipts" / "r1.json").exists()
    assert not (root / "internpilot.db").exists() and not (root / "secrets.enc").exists()
    assert (root / "models").is_dir() and (root / "gateway.db").exists()  # shared and gateway files stay put
    assert Fernet(keys.agent_key(uid).encode()).decrypt((home / "secrets.enc").read_bytes()) \
        == b'{"InternPilot": {"k": "v"}}'
    with pytest.raises(Exception):  # noqa: B017 - the master key no longer opens the account's secrets
        Fernet(master.encode()).decrypt((home / "secrets.enc").read_bytes())
    assert yaml.safe_load((home / "config.yaml").read_text())["targets"] == {"roles": ["software"]}
    cat = yaml.safe_load((root / "catalog" / "config.yaml").read_text())
    assert cat["discovery"]["interval_minutes"] == 90 and "profile" not in str(cat)
    assert migrate_owner(root, legacy_cfg, store, keys, master) == uid  # idempotent
    # the administrator created at /setup takes that id
    app = create_app(root, master, "https://testserver", start_background=False)
    app.state.store.set_kv("setup_token_hash", crypto.token_hash("tok"))
    r = client(app).post("/gw/setup", json={"token": "tok", "email": "owner@example.org", "password": PW,
                                            "name": "Owner"})
    assert r.status_code == 200, r.text
    assert app.state.store.user_by_email("owner@example.org")["id"] == uid


def test_nothing_moves_without_legacy_data(tmp_path):
    from internpilot.gateway.migrate import migrate_owner
    from internpilot.gateway.store import Store

    root = tmp_path / "data"
    root.mkdir()
    assert migrate_owner(root, tmp_path / "none.yaml", Store(root / "gateway.db"), crypto.Keys(KEY), KEY) is None


def test_catalog_config_has_no_ai_and_its_own_folder(gw, tmp_path):
    import yaml

    cfg = yaml.safe_load(gw.state.cells.catalog_config().read_text())
    assert cfg["llm"]["provider"] == "none" and cfg["application"]["dry_run"] is True
    assert cfg["db_path"] == str(tmp_path / "catalog" / "internpilot.db")


def _echo_cell(gw, monkeypatch):
    """A stand-in agent on loopback that answers with the headers it received."""
    import http.server
    import json
    import socketserver

    from internpilot.gateway.cells import Cell

    class Echo(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({k.lower(): v for k, v in self.headers.items()}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("set-cookie", "agent=1")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    class P:
        def poll(self):
            return None

    cell = Cell("x", srv.server_address[1], "cell-secret", P(), ready=True)  # type: ignore[arg-type]
    monkeypatch.setattr(gw.state.cells, "get", lambda user, *a, **k: cell)
    return srv


def test_forwarding_headers_and_cookies_never_reach_the_agent(gw, monkeypatch):
    """The agent must not learn a client address, the session cookie or a forged gateway secret from the browser."""
    srv = _echo_cell(gw, monkeypatch)
    try:
        admin, _ = make_admin(gw)
        r = admin.get("/api/echo", headers={"X-Forwarded-For": "127.0.0.1", "Forwarded": "for=127.0.0.1",
                                             "X-Real-IP": "127.0.0.1", "X-InternPilot-Gateway": "forged"})
        assert r.status_code == 200, r.text
        seen = r.json()
        assert seen["x-internpilot-gateway"] == "cell-secret"
        assert not {"x-forwarded-for", "forwarded", "x-real-ip", "cookie"} & set(seen)
        assert "agent=1" not in r.headers.get("set-cookie", "")  # the agent can't set cookies on the site
    finally:
        srv.shutdown()


def test_admin_agent_needs_the_second_factor(gw, monkeypatch):
    """The owner's agent has no beta limits, so a password alone never opens it."""
    srv = _echo_cell(gw, monkeypatch)
    try:
        gw.state.store.set_kv("setup_token_hash", crypto.token_hash("tok"))
        c = client(gw)
        assert c.post("/gw/setup", json={"token": "tok", "email": "owner@example.org", "password": PW,
                                         "name": "O"}).status_code == 200
        r = c.get("/api/echo")
        assert r.status_code == 403 and r.json()["code"] == "admin_mfa"
    finally:
        srv.shutdown()


def test_setup_link_is_a_private_file_not_a_log_line(tmp_path, monkeypatch, capsys):
    import internpilot.gateway.server as server

    monkeypatch.setenv("INTERNPILOT_SECRET_KEY", KEY)
    monkeypatch.setenv("INTERNPILOT_PUBLIC_URL", "https://beta.example.org")
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    assert server.serve(tmp_path) == 0
    out = capsys.readouterr().out
    link = (tmp_path / ".setup_link").read_text()
    assert link.startswith("https://beta.example.org/setup?token=") and "token=" not in out
    assert (tmp_path / ".setup_link").stat().st_mode & 0o077 == 0
    tok = link.strip().split("token=")[1]
    app = create_app(tmp_path, KEY, "https://beta.example.org", start_background=False)
    c = TestClient(app, base_url="https://beta.example.org")
    assert c.post("/gw/setup", json={"token": tok, "email": "owner@example.org", "password": PW,
                                     "name": "O"}).status_code == 200
    assert not (tmp_path / ".setup_link").exists()


def test_held_beta_agent_gets_no_ai_budget(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    uid = register(gw, inv["token"], "held@example.org").get("/gw/me").json()["user"]["id"]
    cells, store = gw.state.cells, gw.state.store
    caps = cells.policy(store.user(uid))["caps"]
    assert caps["llm.daily_budget_usd"] == 1.0 and caps["outreach.research_budget"] == 1  # USD, not a count
    store.set_setting("agents_enabled", False)
    pol = cells.policy(store.user(uid))
    assert pol["hold"] and pol["caps"]["llm.daily_budget_usd"] == 0 and pol["caps"]["outreach.research_budget"] == 0


def test_admin_cannot_flip_the_users_own_agent_permission(gw):
    admin, _ = make_admin(gw)
    inv = invite(admin)
    uid = register(gw, inv["token"], "perm@example.org").get("/gw/me").json()["user"]["id"]
    admin.patch(f"/gw/admin/users/{uid}", json={"agent_authorized": False})
    assert gw.state.store.user(uid)["agent_authorized"]  # the admin suspends or stops the agent instead


def test_agents_never_inherit_forwarding_or_database_settings(gw, monkeypatch):
    monkeypatch.setenv("INTERNPILOT_SECRET_KEY", KEY)
    for k in ("FORWARDED_ALLOW_IPS", "INTERNPILOT_DATABASE_URL", "INTERNPILOT_DRY_RUN", "INTERNPILOT_MIGRATE_OWNER"):
        monkeypatch.setenv(k, "0" if k == "INTERNPILOT_DRY_RUN" else "x")
    admin, _ = make_admin(gw)
    owner = gw.state.store.user_by_email("owner@example.org")
    env = gw.state.cells.env(owner, 9010, "s")
    assert not {"FORWARDED_ALLOW_IPS", "INTERNPILOT_DATABASE_URL", "INTERNPILOT_DRY_RUN",
                "INTERNPILOT_MIGRATE_OWNER"} & set(env)


def test_admin_authenticator_required_by_default(gw):
    store = gw.state.store
    store.set_kv("setup_token_hash", crypto.token_hash("setup-tok"))
    c = client(gw)
    assert c.post("/gw/setup", json={"token": "setup-tok", "email": "owner@example.org", "password": PW,
                                     "name": "Owner"}).status_code == 200
    assert c.get("/gw/config").json()["admin_mfa_required"] is True
    assert c.get("/gw/admin/overview").status_code == 403


def test_admin_enrollment_rotates_sessions_and_ignores_legacy_mfa_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("INTERNPILOT_ADMIN_MFA", "off")
    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_ID", "app")
    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_SECRET", "secret")
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    app.state.store.set_kv("setup_token_hash", crypto.token_hash("setup-tok"))
    c, other = client(app), client(app)
    login = {"email": "owner@example.org", "password": "  " + PW + "  "}
    assert c.post("/gw/setup", json={"token": "setup-tok", **login}).status_code == 200
    assert c.get("/gw/config").json()["admin_mfa_required"] is True
    assert c.get("/gw/admin/overview").status_code == 403
    assert c.post("/gw/signin/google/start", json={**login, "link": True}).status_code == 403
    assert other.post("/gw/login", json=login).status_code == 200
    begin, enable = "/gw/account/mfa/begin", "/gw/account/mfa/enable"
    assert c.post(begin, json={"password": PW}).status_code == 401
    challenge = c.post(begin, json={"password": login["password"]}).json()
    assert challenge["qr"]
    body = {"code": totp_code(challenge["secret"], int(time.time()) // 30)}
    assert other.post(enable, json=body).status_code == 409
    assert c.post(enable, json={"code": "bad"}).status_code == 400
    assert c.get("/gw/admin/overview").status_code == 403
    before = c.cookies.get("__Host-ip_session")
    codes = c.post(enable, json=body).json()["recovery_codes"]
    assert len(set(codes)) == 8
    assert before and c.cookies.get("__Host-ip_session") != before
    assert other.get("/gw/me").json()["user"] is None
    assert c.get("/gw/me").json()["user"]["mfa_session"]
    assert c.get("/gw/admin/overview").status_code == 200
    assert c.post(enable, json=body).status_code == 409
    assert c.post(begin, json={"password": login["password"]}).status_code == 409
    assert other.post("/gw/login", json=login).json()["code"] == "mfa_required"
    assert other.post("/gw/login", json={**login, **body}).status_code == 401
    with ThreadPoolExecutor(2) as pool:
        def redeem(_):
            return client(app).post("/gw/login", json={**login, "code": codes[0]}).status_code
        assert sorted(pool.map(redeem, range(2))) == [200, 401]


def test_passkey_challenge_bound_to_signed_in_session(gw):
    owner, _ = make_admin(gw)
    path = "/gw/signin/passkey"
    assert client(gw).post(path + "/begin", json={"register": True, "password": PW}).status_code == 401
    assert owner.post(path + "/begin", json={"register": True, "password": "wrong"}).status_code == 401
    challenge = owner.post(path + "/begin", json={"register": True, "password": PW}).json()
    assert challenge["authenticatorSelection"]["userVerification"] == "required"
    assert challenge["rp"]["id"] == "testserver"
    assert owner.post(path + "/finish", json={"register": True, "credential": {}}).status_code == 401
    assert not owner.get("/gw/signin/options").json()["registered"]


def test_provider_login_requires_explicit_binding_and_one_time_state(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from internpilot.gateway import signin

    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_ID", "app")
    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_SECRET", "secret")
    monkeypatch.setattr(signin, "_identity", lambda *a: ("synthetic-subject", None))
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    admin, _ = make_admin(app)
    member = register(app, invite(admin)["token"], "member@example.org")
    store = app.state.store
    uid = store.user_by_email("member@example.org")["id"]
    store.update_user(uid, status="active", email_verified=1)

    def start(c, link=False):
        url = c.post("/gw/signin/google/start", json={"link": link, "password": PW}).json()["url"]
        args = parse_qs(urlsplit(url).query)
        assert args["code_challenge_method"] == ["S256"]
        return "/gw/signin/google/callback?code=fake&state=" + args["state"][0]

    stranger = client(app)
    stranger.get(start(stranger), follow_redirects=False)
    assert not stranger.get("/gw/me").json()["user"]
    member.get(start(member, True), follow_redirects=False)
    url = start(stranger)
    stranger.get(url, follow_redirects=False)
    assert stranger.get("/gw/me").json()["user"]["id"] == uid
    stranger.post("/gw/logout")
    stranger.get(url, follow_redirects=False)
    assert not stranger.get("/gw/me").json()["user"]
    store.update_user(uid, status="suspended")
    stranger.get(start(stranger), follow_redirects=False)
    assert not stranger.get("/gw/me").json()["user"]


def test_google_first_link_and_protected_sign_in(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit

    import httpx
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_ID", "app")
    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_SECRET", "secret")
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    admin, secret = make_admin(app)
    store = app.state.store
    register(app, invite(admin)["token"], "member@example.org")
    uid = store.user_by_email("member@example.org")["id"]
    store.update_user(uid, status="active", email_verified=1)
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(jwt.PyJWKClient, "get_signing_key_from_jwt",
                        lambda *_: SimpleNamespace(key=private.public_key()))
    c = client(app)
    assert c.get("/gw/signin/options").json()["providers"] == ["google"]

    def google(**overrides):
        url = c.post("/gw/signin/google/start", json={}).json()["url"]
        args = parse_qs(urlsplit(url).query)
        assert args["scope"] == ["openid email"]
        callback = "https://testserver/gw/signin/google/callback"
        assert args["redirect_uri"] == [callback]
        claims = dict(sub="member", iss="https://accounts.google.com", aud="app", nonce=args["nonce"][0],
                      exp=int(time.time()) + 90, iat=int(time.time()), email="member@example.org", email_verified=True)
        claims.update(overrides)

        def exchange(url, data, timeout):
            assert data["redirect_uri"] == callback and data["code_verifier"]
            token = jwt.encode(claims, private, algorithm="RS256")
            return httpx.Response(200, json={"id_token": token}, request=httpx.Request("POST", url))

        monkeypatch.setattr(httpx, "post", exchange)
        result = c.get(callback, params={"code": "test", "state": args["state"][0]}, follow_redirects=False)
        return result.headers["location"]

    confirm = "/gw/signin/google/confirm"
    for bad in ({"nonce": "wrong"}, {"aud": "other"}, {"iss": "other"}, {"exp": 1},
                {"email_verified": False}, {"email": "unknown@example.org"}):
        assert google(**bad) == "/login?identity=failed"
    assert google() == "/login?google=link"
    assert not c.get("/gw/me").json()["user"]
    assert c.post(confirm, json={"step": "link", "password": "wrong"}).status_code == 401
    payload = {"step": "link", "password": PW}
    assert c.post(confirm, json=payload).status_code == 401
    assert google() == "/login?google=link"
    assert client(app).post(confirm, json=payload).status_code == 401
    assert c.post(confirm, json=payload).status_code == 200
    c.post("/gw/logout")
    assert google(email="changed@example.org") == "/"
    assert c.get("/gw/me").json()["user"]["id"] == uid
    c.post("/gw/logout")
    assert google(sub="different") == "/login?google=link"
    assert not c.get("/gw/me").json()["user"]
    owner = dict(sub="owner", email="owner@example.org")
    owner_id = store.user_by_email(owner["email"])["id"]
    assert google(**owner) == "/login?google=link-mfa"
    assert c.post(confirm, json={**payload, "step": "link-mfa"}).status_code == 401
    for step in ("link-mfa", "verify"):
        assert google(**owner) == "/login?google=" + step
        assert not c.get("/gw/me").json()["user"]
        store.update_user(owner_id, totp_last_step=0)
        body = {"step": step, "code": totp_code(secret, int(time.time()) // 30)}
        if step == "link-mfa":
            body["password"] = PW
        assert c.post(confirm, json=body).status_code == 200
        assert c.get("/gw/me").json()["user"]["mfa_session"]
        c.post("/gw/logout")
    assert google(**owner) == "/login?google=verify"
    admin.post("/gw/signin/remove", json={"password": PW})
    assert c.post(confirm, json=body).status_code == 401


def test_owner_google_pairing_without_app_codes(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from internpilot.gateway import signin

    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_ID", "app")
    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_SECRET", "secret")
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    email = "internpilot-synthetic-test@gmail.com"
    admin, _ = make_admin(app, email)
    store = app.state.store
    user = store.user_by_email(email)
    uid = user["id"]
    pin = crypto.token_hash("|".join((uid, email, user["password_hash"])))
    monkeypatch.setenv("INTERNPILOT_GOOGLE_OWNER_PIN", pin)
    c = client(app)

    def google(browser, address=email, sub="test"):
        monkeypatch.setattr(signin, "_identity", lambda *a: (sub, address))
        url = browser.post("/gw/signin/google/start", json={}).json()["url"]
        state = parse_qs(urlsplit(url).query)["state"][0]
        response = browser.get("/gw/signin/google/callback", params={"code": "test", "state": state},
                               follow_redirects=False)
        return response.headers["location"]

    confirm = "/gw/signin/google/confirm"
    assert google(c, None) == "/login?identity=failed"
    assert google(c) == "/login?google=connect"
    assert c.post(confirm, json={"step": "connect", "password": "wrong"}).status_code == 401
    assert not c.get("/gw/me").json()["user"]
    assert google(c) == "/login?google=connect"
    res = c.post(confirm, json={"step": "connect", "password": PW, "remember": "on"})
    assert res.status_code == 200
    cookie = next(h for h in res.headers.get_list("set-cookie") if "__Host-ip_google_device" in h)
    assert "Secure" in cookie and "HttpOnly" in cookie
    assert c.get("/gw/admin/overview").status_code == 200
    c.post("/gw/logout")
    assert google(client(app)) == "/login?google=device"
    assert google(c, sub="different") == "/login?google=connect"
    assert google(c) == "/"
    assert c.get("/gw/admin/overview").status_code == 200
    c.post("/gw/logout")
    app.state.accounts.revoke_all(uid)
    assert google(c) == "/login?google=device"
    store.update_user(uid, password_hash=crypto.hash_password(PW))
    assert c.post(confirm, json={"step": "device", "password": PW}).status_code == 401
    assert google(c) == "/login?google=verify"
    assert not c.get("/gw/me").json()["user"]


def test_linked_owner_google_workspace_requires_admin_step_up(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from internpilot.gateway import signin

    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_ID", "app")
    monkeypatch.setenv("INTERNPILOT_LOGIN_GOOGLE_SECRET", "secret")
    monkeypatch.setenv("INTERNPILOT_GOOGLE_OWNER_LOGIN", "on")
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    email = "internpilot-synthetic-test@gmail.com"
    admin, _ = make_admin(app, email)
    store = app.state.store
    u = store.user_by_email(email)
    uid = u["id"]
    pin = crypto.token_hash("|".join((uid, email, u["password_hash"])))
    monkeypatch.setenv("INTERNPILOT_GOOGLE_OWNER_PIN", pin)
    monkeypatch.setattr(app.state.cells, "get", lambda user: None)  # 503 = passed the workspace gate
    c = client(app)

    def login(address=email, sub="test"):
        monkeypatch.setattr(signin, "_identity", lambda *a: (sub, address))
        url = c.post("/gw/signin/google/start", json={}).json()["url"]
        state = parse_qs(urlsplit(url).query)["state"][0]
        response = c.get("/gw/signin/google/callback", params={"code": "test", "state": state},
                         follow_redirects=False)
        return response.headers["location"]

    assert login() == "/login?google=connect"
    assert not c.get("/gw/me").json()["user"]
    store.set_kv("identity:google:test", uid)
    assert login(None) == "/login?google=verify"
    assert login("other@gmail.com") == "/login?google=verify"
    assert login(sub="different") == "/login?google=connect"
    assert not c.get("/gw/me").json()["user"]
    assert login() == "/"
    assert c.get("/gw/me").json()["user"]["mfa_session"] is False
    assert c.get("/api/status").status_code == 503
    assert c.get("/gw/admin/overview").status_code == 403
    assert c.get("/gw/account/export").status_code == 403
    for route, data in [
        ("account/password", {"current": PW, "new": PW + "!"}),
        ("account/mfa/disable", {"password": PW}),
        ("account/mfa/begin", {"password": PW}),
        ("account/agent", {"authorized": True}),
        ("signin/remove", {"password": PW}),
        ("signin/passkey/begin", {"register": True, "password": PW}),
    ]:
        blocked = c.post("/gw/" + route, json=data)
        assert blocked.status_code == 403 and blocked.json()["code"] == "step_up"
    old = client(app)
    old.cookies.update(c.cookies)
    unlock = "/gw/signin/google/admin"
    assert c.post(unlock, json={"password": "wrong"}).status_code == 401
    assert c.get("/gw/admin/overview").status_code == 403
    assert c.post(unlock, json={"password": PW}).status_code == 200
    assert not old.get("/gw/me").json()["user"]
    assert c.get("/gw/account/sessions").status_code == 200
    assert c.get("/gw/admin/overview").status_code == 200
    c.post("/gw/logout")
    assert login() == "/"
    assert admin.post("/gw/signin/remove", json={"password": PW}).is_success
    store.set_kv("identity:google:test", uid)
    assert not c.get("/gw/me").json()["user"]
    assert login() == "/"
    app.state.accounts.revoke_all(uid)
    assert not c.get("/gw/me").json()["user"]
    assert login() == "/"
    store.update_user(uid, password_hash=crypto.hash_password(PW))
    assert not c.get("/gw/me").json()["user"]
    assert login() == "/login?google=verify"


def test_remote_stream_through_real_gateway(gw, container, monkeypatch):
    from types import SimpleNamespace

    from conftest import LiveDashboard
    from starlette.websockets import WebSocketDisconnect
    from test_cloud import _drain_until
    from test_portals import mkjob

    c = container
    c.settings.application.assist_headless = True
    job = mkjob(c, c.settings.discovery.fixture_url.rsplit("/api", 1)[0], "/captcha/4")
    admin, _ = make_admin(gw)
    monkeypatch.setenv("INTERNPILOT_GATEWAY_SECRET", "synthetic")
    dashboard = LiveDashboard(c)
    cell = SimpleNamespace(port=dashboard.port, secret="synthetic")
    monkeypatch.setattr(gw.state.cells, "get", lambda user: cell)
    cookie = "__Host-ip_session=" + admin.cookies["__Host-ip_session"]
    path = f"/api/remote/{job.id}/ws"
    thread = threading.Thread(target=lambda: c.application.apply(job, submit=False, human=True), daemon=True)
    try:
        with pytest.raises(WebSocketDisconnect), admin.websocket_connect(path, headers={"cookie": cookie, "origin": "https://other.invalid"}):
            pytest.fail("wrong origin")
        thread.start()
        for attempt in range(2):
            with admin.websocket_connect(path, headers={"cookie": cookie, "origin": "https://testserver"}) as ws:
                header = ws.receive_json()
                while header.get("state") == "starting":
                    header = ws.receive_json()
                assert header["w"] > 300 and ws.receive_bytes().startswith(b"\xff\xd8")
                if attempt:
                    ws.send_json({"type": "close"})
                    _drain_until(ws, lambda m: m.get("state") == "ended")
    finally:
        session = c.application.remote_views.get(job.id)
        if session:
            import asyncio
            asyncio.run_coroutine_threadsafe(session.act({"type": "close"}), session.loop)
        if thread.ident:
            thread.join(10)
        dashboard.stop()
    assert len(c.db.list_applications(job.id)) == 1


def test_browser_memory_accounts_for_shared_pages_and_rss_fallback(monkeypatch):
    from types import SimpleNamespace

    import psutil

    from internpilot.gateway import cells

    def denied():
        raise psutil.AccessDenied()

    shared = SimpleNamespace(memory_full_info=lambda: SimpleNamespace(pss=200 * 1048576),
                             memory_info=lambda: SimpleNamespace(rss=600 * 1048576))
    restricted = SimpleNamespace(memory_full_info=denied, memory_info=lambda: SimpleNamespace(rss=50 * 1048576))
    monkeypatch.setattr(cells, "_tree", lambda pid: [shared, shared, restricted])
    assert cells._rss_mb(1) == 450


def test_forget_browser_expires_signin_cookies_and_session(gw):
    c, _ = make_admin(gw)
    for name in ("__Host-ip_flow", "__Host-ip_google_device"):
        c.cookies.set(name, "fixture", domain="testserver.local", path="/")
    r = c.post("/gw/logout?forget_browser=true", json={})
    assert r.status_code == 200
    assert len(r.headers.get_list("set-cookie")) == 3
    assert all("Max-Age=0" in h and "Secure" in h and "HttpOnly" in h for h in r.headers.get_list("set-cookie"))
    assert not list(c.cookies)
    assert c.get("/gw/me").json()["user"] is None
