"""Offline budget admission with real per-cell databases and private gateway channels."""
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_gateway import KEY, invite, make_admin, register

from internpilot import tenant
from internpilot.config import LLMConfig
from internpilot.db import Database
from internpilot.gateway.server import create_app
from internpilot.llm import LLM, LLMUnavailable


@pytest.mark.parametrize("raw", [None, "", "{", "null", "[]", "{}", '{"caps":{}}', '{"hold":false}'])
def test_missing_or_invalid_managed_policy(monkeypatch, raw):
    monkeypatch.setenv("INTERNPILOT_CELL_ROLE", "user")
    if raw is not None:
        monkeypatch.setenv("INTERNPILOT_TENANT_POLICY", raw)
    with pytest.raises(ValueError):
        tenant.policy()


@pytest.fixture()
def beta(tmp_path, monkeypatch):
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    admin, _ = make_admin(app)
    cells = app.state.cells
    user = register(app, invite(admin)["token"], "budget@example.org").get("/gw/me").json()["user"]
    uid = user["id"]
    db = Database(str(cells.folder(uid) / "internpilot.db"))
    pol = cells.policy(cells.store.user(uid))
    monkeypatch.setenv("INTERNPILOT_CELL_ROLE", "user")
    monkeypatch.setenv("INTERNPILOT_TENANT_POLICY", json.dumps(pol))
    try:
        yield cells, uid, db, admin
    finally:
        db.close()


def channel_for(cells, uid):
    parent, child = socket.socketpair()
    threading.Thread(target=cells._permit_calls, args=(uid, parent), daemon=True).start()
    child.settimeout(4)
    return child


def test_gateway_serializes_across_channels_and_rereads_spend(beta):
    cells, uid, db, admin = beta
    cells.store.set_setting("monthly_ai_usd_platform", 1.0)
    with channel_for(cells, uid) as a, channel_for(cells, uid) as b:
        a.sendall(b"0.75\n")
        assert a.recv(1) == b"Y"
        b.sendall(b"0.75\n")
        db.record_usage("matching", "fake", 0, 0, 0.75)
        a.sendall(b"D")
        assert b.recv(1) == b"N"
    assert not cells.platform_over_budget()
    db.record_usage("recruiter_research", "fake", 0, 0, 0.25)
    assert cells.platform_over_budget()


def test_research_and_regular_calls_share_limit(beta, monkeypatch):
    cells, uid, db, _ = beta
    llm = LLM(LLMConfig(provider="none", cache=False), db)
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(usage=SimpleNamespace(input_tokens=1, output_tokens=100))

    llm._anthropic = SimpleNamespace()
    llm._client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    db.record_usage("matching", "fake", 0, 0, 0.5)
    monkeypatch.setattr(llm, "_cost", lambda *args: (1, 100, 0.5))
    monkeypatch.setattr(llm, "_estimate", lambda *args, **kw: 0.5)  # reservations hold an upper bound of the cost

    def research(_):
        try:
            llm.tool_turn("recruiter_research", "test", [], [], max_tokens=100, allowance=1)
        except LLMUnavailable:
            return False
        return True

    with channel_for(cells, uid) as channel, ThreadPoolExecutor(4) as pool:
        channel.setblocking(True)
        monkeypatch.setenv("INTERNPILOT_BUDGET_FD", str(channel.fileno()))
        assert sum(pool.map(research, range(4))) == 1
    assert len(calls) == 1 and db.cost_today() == 1
    with pytest.raises(LLMUnavailable):
        llm.text("response", "test")


def test_unknown_usage_blocks_paid_calls(beta):
    cells, uid, db, admin = beta
    db.close()
    (cells.folder(uid) / "internpilot.db").write_bytes(b"not a database")
    assert cells.platform_over_budget()
    assert cells.policy(cells.store.user(uid))["hold"]
    view = admin.get("/gw/admin/overview").json()
    assert view["ai_usd_30d"] is None and view["over_budget"]
    assert next(u for u in admin.get("/gw/admin/users").json() if u["id"] == uid)["ai_usd_today"] is None


def test_unsettled_call_blocks_subsequent_spending(beta):
    cells, uid, _, _ = beta
    with channel_for(cells, uid) as channel:
        channel.sendall(b"0.10\n")
        assert channel.recv(1) == b"Y"
        channel.sendall(b"?")
        assert channel.recv(1) == b""
    assert cells.platform_ai_month() is None
    with channel_for(cells, uid) as channel:
        channel.sendall(b"0.10\n")
        assert channel.recv(1) == b"N"


def test_deleting_account_preserves_only_aggregate_cost(beta):
    cells, uid, db, admin = beta
    db.record_usage("matching", "fake", 0, 0, 0.75)
    db.close()
    assert admin.delete(f"/gw/admin/users/{uid}").is_success
    assert not cells.folder(uid).exists()
    assert cells.platform_ai_month() == 0.75
    assert uid not in cells.store.get_kv("retired_costs")


def test_admin_count_overrides_remain_valid(beta):
    cells, uid, _, admin = beta
    path = f"/gw/admin/users/{uid}"
    assert admin.patch(path, json={"limits": {"workers": 1.5}}).status_code == 400
    assert admin.patch(path, json={"limits": {"workers": 2}}).is_success
    pol = cells.policy(cells.store.user(uid))
    assert tenant._load(json.dumps(pol))["caps"]["application.workers"] == 2
    for invalid in (True, -1, float("nan"), float("inf"), None):
        pol["caps"]["llm.daily_budget_usd"] = invalid
        with pytest.raises(ValueError):
            tenant._load(json.dumps(pol))


def reserve(ch, rid, usd):
    ch.sendall(f"R {rid} {usd}\n".encode())
    buf = b""
    while not buf.endswith(b"\n"):
        buf += ch.recv(1)
    return buf.decode().strip() == f"Y {rid}"


def test_reservations_run_concurrently_and_never_cross_the_daily_cap(beta):
    cells, uid, db, admin = beta
    # beta defaults: $1.00 per person per day
    with channel_for(cells, uid) as a, channel_for(cells, uid) as b:
        assert reserve(a, 1, 0.4) and reserve(b, 1, 0.4)        # two calls in flight at once
        assert not reserve(a, 2, 0.4)                            # a third would cross $1.00 with the two in flight
        db.record_usage("response", "x", 0, 0, 0.1)
        a.sendall(b"S 1 0.1\n")                                   # settled well under its reservation
        assert reserve(a, 3, 0.4)                                 # 0.1 recorded + 0.4 + 0.4 in flight
    assert not cells._reserved or all(k[0] != id(a) for k in cells._reserved)


def test_platform_daily_budget_and_abandoned_calls(beta):
    cells, uid, db, admin = beta
    cells.store.set_setting("daily_ai_usd_platform", 0.5)
    ch = channel_for(cells, uid)
    assert reserve(ch, 1, 0.3)
    assert not reserve(ch, 2, 0.3)                                # platform-wide daily budget
    ch.close()                                                    # the agent vanished mid-call
    for _ in range(50):
        if cells.store.get_kv("uncertain_costs"):
            break
        threading.Event().wait(0.02)
    assert json.loads(cells.store.get_kv("uncertain_costs"))[0][1] == pytest.approx(0.3)
    cells._scan = None
    assert cells.platform_ai_day() == pytest.approx(0.3)          # counted at its estimate, never forgotten


def test_plans_set_monthly_allowance_and_ai_caps(beta):
    cells, uid, db, admin = beta
    pol = cells.policy(cells.store.user(uid))
    assert pol["plan"] == "beta" and pol["caps"]["application.max_per_month"] == 150
    assert tenant._load(json.dumps(pol))["caps"]["llm.per_application_usd"] == 0.03
    assert admin.patch(f"/gw/admin/users/{uid}", json={"plan": "free"}).is_success
    pol = cells.policy(cells.store.user(uid))
    assert pol["caps"]["application.max_per_month"] == 5 and pol["caps"]["llm.monthly_budget_usd"] == 0.15
    assert admin.patch(f"/gw/admin/users/{uid}", json={"limits": {"applications_month": 25}}).is_success
    assert cells.policy(cells.store.user(uid))["caps"]["application.max_per_month"] == 25
    assert admin.patch(f"/gw/admin/users/{uid}", json={"plan": "enterprise"}).status_code == 400
    users = admin.get("/gw/admin/users").json()
    assert next(u for u in users if u["id"] == uid)["entitlement"]["plan"] == "economy"


def test_beta_never_inherits_owner_provider_keys(beta, monkeypatch):
    cells, uid, _, _ = beta
    user = cells.store.user(uid)
    names = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY")
    for name in names:
        monkeypatch.setenv(name, "owner")
        monkeypatch.delenv("INTERNPILOT_BETA_" + name, raising=False)
    monkeypatch.setenv("INTERNPILOT_BETA_OPENAI_API_KEY", "owner")
    env = cells.env(user, 8765, "test")
    assert env["INTERNPILOT_LLM"] == "none" and set(names).isdisjoint(env)
    monkeypatch.setenv("INTERNPILOT_BETA_GEMINI_API_KEY", "dedicated")
    env = cells.env(user, 8765, "test")
    assert {k: env[k] for k in names if k in env} == {"GEMINI_API_KEY": "dedicated"}


def test_paid_burst_limits_and_expiry(beta):
    cells, uid, _, _ = beta
    with ThreadPoolExecutor(6) as pool:
        ok = list(pool.map(lambda i: cells._admit(uid, (1, str(i)), 0.0001), range(24)))
    assert sum(ok) == 20
    with channel_for(cells, uid) as ch:
        ch.sendall(b"0.0001\n")
        assert ch.recv(1) == b"N"
    with cells.spend_lock:
        assert all(cells._take_paid_slot(str(i)) for i in range(100))
        assert not cells._take_paid_slot("another")
        cells._paid_starts = type(cells._paid_starts)((t - 61, u) for t, u in cells._paid_starts)
        assert cells._take_paid_slot(uid)
