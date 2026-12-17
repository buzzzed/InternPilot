"""Stripe billing in test mode: live keys refused, webhooks verified and applied once, plan follows the subscription,
checkout is idempotent and needs a signed-in person. No request reaches Stripe: the HTTP client is mocked."""
import hashlib
import hmac
import json
import time

import httpx
import pytest
from test_gateway import KEY, invite, make_admin, register

from internpilot.gateway import billing, plans
from internpilot.gateway.server import create_app

pytestmark = pytest.mark.timeout(120)
SECRET = "whsec_test_secret"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("STRIPE_PRICE_BUSINESS", "price_business")
    monkeypatch.setenv("STRIPE_PRICE_FIRST_CLASS", "price_first")
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    admin, _ = make_admin(app)
    person = register(app, invite(admin)["token"], "student@example.org")
    uid = person.get("/gw/me").json()["user"]["id"]
    return app, person, uid


def signed(body: dict, secret: str = SECRET, ts: int | None = None) -> tuple[bytes, str]:
    payload = json.dumps(body).encode()
    ts = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return payload, f"t={ts},v1={sig}"


def post_event(app_client, body: dict, **kw):
    payload, header = signed(body, **kw)
    return app_client.post("/gw/billing/webhook", content=payload,
                           headers={"stripe-signature": header, "content-type": "application/json"})


def sub_event(eid: str, uid: str, status: str, price: str = "price_business", kind: str = "updated") -> dict:
    return {"id": eid, "type": f"customer.subscription.{kind}", "data": {"object": {
        "id": "sub_1", "customer": "cus_1", "status": status, "current_period_end": 1900000000,
        "metadata": {"user_id": uid}, "items": {"data": [{"price": {"id": price}}]}}}}


def test_live_keys_are_refused(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_abc")
    monkeypatch.setenv("STRIPE_PRICE_BUSINESS", "price_business")
    assert not billing.configured() and billing.live_key_present()
    with pytest.raises(billing.BillingError, match="Live Stripe keys are refused"):
        billing._post("/checkout/sessions", {})


def test_signature_must_match_and_be_fresh():
    body = {"id": "evt_1", "type": "x"}
    payload, header = signed(body)
    assert billing.verify(payload, header, SECRET)["id"] == "evt_1"
    with pytest.raises(billing.BillingError, match="Bad signature"):
        billing.verify(payload, header, "whsec_other")
    with pytest.raises(billing.BillingError, match="Bad signature"):
        billing.verify(payload + b" ", header, SECRET)
    old_payload, old_header = signed(body, ts=int(time.time()) - 3600)
    with pytest.raises(billing.BillingError, match="Stale"):
        billing.verify(old_payload, old_header, SECRET)


def test_subscription_lifecycle_sets_the_plan_once_per_event(env):
    app, person, uid = env
    store = app.state.store
    raw = person  # the webhook needs no session; any client works
    assert post_event(raw, {"id": "evt_c", "type": "checkout.session.completed", "data": {"object": {
        "client_reference_id": uid, "customer": "cus_1", "subscription": "sub_1"}}}).json()["result"] == "applied"
    assert post_event(raw, sub_event("evt_a", uid, "active")).json()["result"] == "applied"
    assert plans.plan_of(store, uid) == "business"
    assert post_event(raw, sub_event("evt_a", uid, "active")).json()["result"] == "duplicate"
    # Upgrade, then a failed payment keeps the plan but flags it, then cancellation drops to Economy.
    post_event(raw, sub_event("evt_u", uid, "active", price="price_first"))
    assert plans.plan_of(store, uid) == "first_class"
    post_event(raw, {"id": "evt_f", "type": "invoice.payment_failed", "data": {"object": {"customer": "cus_1"}}})
    assert billing.row(store, uid)["status"] == "past_due" and plans.plan_of(store, uid) == "first_class"
    post_event(raw, sub_event("evt_d", uid, "canceled", kind="deleted"))
    assert plans.plan_of(store, uid) == "economy"
    view = person.get("/gw/billing").json()
    assert view["entitlement"]["plan"] == "economy" and view["subscription"]["manageable"] is True
    assert "beta" not in view["plans"] and view["plans"]["business"]["price_usd"] == 14.99


def test_forged_or_unknown_events_change_nothing(env):
    app, person, uid = env
    payload, header = signed(sub_event("evt_x", uid, "active"), secret="whsec_attacker")
    r = person.post("/gw/billing/webhook", content=payload, headers={"stripe-signature": header})
    assert r.status_code == 400 and plans.plan_of(app.state.store, uid) == "beta"
    assert post_event(person, sub_event("evt_y", "no-such-user", "active")).json()["result"] == "ignored"
    assert post_event(person, {"id": "evt_z", "type": "charge.refunded", "data": {"object": {}}}).json()[
        "result"] == "ignored"


def test_checkout_needs_a_person_and_is_idempotent(env, monkeypatch):
    app, person, uid = env
    seen = []

    def fake(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"url": "https://checkout.stripe.com/c/pay/cs_test_1"})

    real = httpx.Client
    monkeypatch.setattr(billing.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake)))
    from test_gateway import client
    assert client(app).post("/gw/billing/checkout", json={"plan": "business"}).status_code == 401
    assert person.post("/gw/billing/checkout", json={"plan": "beta"}).status_code == 400
    r = person.post("/gw/billing/checkout", json={"plan": "business"})
    assert r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.com/")
    req = seen[0]
    form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
    assert req.headers["Authorization"] == "Bearer sk_test_123" and req.headers["Idempotency-Key"].startswith("checkout-")
    assert form["client_reference_id"] == uid and form["mode"] == "subscription"
    # With an active subscription, a second checkout is refused (manage it in the portal instead).
    post_event(person, sub_event("evt_a2", uid, "active"))
    assert person.post("/gw/billing/checkout", json={"plan": "first_class"}).status_code == 409


def test_a_failed_event_is_applied_when_stripe_retries(env, monkeypatch):
    app, person, uid = env
    store = app.state.store
    post_event(person, sub_event("evt_1", uid, "active", price="price_first"))
    real = plans.set_plan
    monkeypatch.setattr(plans, "set_plan", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    with pytest.raises(RuntimeError):
        billing.handle(store, sub_event("evt_del", uid, "canceled", kind="deleted"))
    monkeypatch.setattr(plans, "set_plan", real)
    assert post_event(person, sub_event("evt_del", uid, "canceled", kind="deleted")).json()["result"] == "applied"
    assert plans.plan_of(store, uid) == "economy"


def test_out_of_order_and_foreign_subscription_events_change_nothing(env):
    app, person, uid = env
    store = app.state.store
    newer = {**sub_event("evt_n", uid, "canceled", kind="deleted"), "created": 2000}
    older = {**sub_event("evt_o", uid, "active"), "created": 1000}
    post_event(person, {**sub_event("evt_s", uid, "active"), "created": 500})
    post_event(person, newer)
    assert post_event(person, older).json()["result"] == "stale" and plans.plan_of(store, uid) == "economy"
    # A live subscription is not downgraded by an event about a different one.
    post_event(person, {**sub_event("evt_live", uid, "active", price="price_first"), "created": 3000})
    other = sub_event("evt_other", uid, "canceled", kind="deleted")
    other["data"]["object"]["id"] = "sub_OTHER"
    other["created"] = 4000
    assert post_event(person, other).json()["result"] == "stale" and plans.plan_of(store, uid) == "first_class"


def test_one_open_checkout_at_a_time_and_deletion_cancels(env, monkeypatch):
    app, person, uid = env
    calls = []

    def fake(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"url": "https://checkout.stripe.com/c/pay/cs_test_2", "id": "sub_1"})

    real = httpx.Client
    monkeypatch.setattr(billing.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake)))
    assert person.post("/gw/billing/checkout", json={"plan": "business"}).status_code == 200
    assert person.post("/gw/billing/checkout", json={"plan": "business"}).status_code == 200   # same session
    assert person.post("/gw/billing/checkout", json={"plan": "first_class"}).status_code == 409
    post_event(person, sub_event("evt_live2", uid, "active"))
    billing.cancel_for_deletion(app.state.store, uid)
    assert ("DELETE", "/v1/subscriptions/sub_1") in calls
