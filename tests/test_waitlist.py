"""Waitlist decisions use the same serialization boundary as invitation redemption."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from test_gateway import client, gw, make_admin, register  # noqa: F401

from internpilot.gateway.accounts import AuthError
from internpilot.gateway.store import invitations, outbox, waitlist

EMAIL = "request@example.test"


@pytest.fixture
def pending(gw, monkeypatch):  # noqa: F811
    monkeypatch.setattr(gw.state.mailer, "host", "")
    admin, _ = make_admin(gw)
    assert client(gw).post("/gw/waitlist", json={"email": EMAIL}).status_code == 200
    wid = admin.get("/gw/admin/waitlist").json()[0]["id"]
    return gw, admin, f"/gw/admin/waitlist/{wid}"


def race(admin, path, actions):
    barrier = Barrier(len(actions))

    def decide(action):
        barrier.wait(timeout=10)
        return admin.post(f"{path}/{action}")

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        return list(pool.map(decide, actions))


def test_concurrent_approvals_and_retries(pending, monkeypatch):
    app, admin, path = pending
    send = Mock(return_value=True)
    monkeypatch.setattr(app.state.mailer, "send", send)
    responses = race(admin, path, ["approve"] * 4)
    responses.append(admin.post(path + "/approve"))
    assert all(r.status_code == 200 for r in responses)
    issued, = [r.json() for r in responses if "token" in r.json()]
    assert len(app.state.store.all(select(invitations))) == 1
    assert all(r.json() == issued or r.json() == {"id": issued["id"], "already_approved": True}
               for r in responses)
    send.assert_called_once()
    user = register(app, issued["code"], EMAIL)
    assert admin.post(path + "/deny").status_code == 200
    assert app.state.store.one(select(waitlist))["status"] == "joined"
    assert user.get("/gw/me").json()["user"]["email"] == EMAIL
    assert admin.post(path + "/approve").json()["already_approved"]


def test_deny_wins_approval_race(pending):
    app, admin, path = pending
    approved, denied = race(admin, path, ["approve", "deny"])
    assert approved.status_code in (200, 409) and denied.status_code == 200
    assert app.state.store.one(select(waitlist))["status"] == "denied"
    assert all(i["revoked_at"] for i in app.state.store.all(select(invitations)))
    assert admin.post(path + "/approve").status_code == 409


def test_denial_revokes_outstanding_approval(pending):
    app, admin, path = pending
    inv = admin.post(path + "/approve").json()
    for _ in range(2):
        assert admin.post(path + "/deny").status_code == 200
    assert app.state.store.one(select(invitations))["revoked_at"]
    with pytest.raises(AuthError, match="valid"):
        app.state.accounts.check_invitation(inv["token"], "test")


def test_smtp_failure_returns_manual_link_once(pending, monkeypatch):
    app, admin, path = pending
    mailer = app.state.mailer
    mailer.host, mailer.sender, mailer.port = "smtp.invalid", "test@example.test", 587
    smtp = Mock(side_effect=OSError("delivery failed"))
    monkeypatch.setattr("internpilot.gateway.mailer.smtplib.SMTP", smtp)
    inv = admin.post(path + "/approve").json()
    assert inv["emailed"] is False and inv["token"] in inv["url"]
    assert admin.post(path + "/approve").json()["already_approved"]
    smtp.assert_called_once()
    row = app.state.store.one(select(outbox))
    assert row["status"] == "failed" and not row["body"]
    mailer.host = ""
    register(app, inv["token"], EMAIL)
    assert not app.state.store.user_by_email(EMAIL)["email_verified"]
