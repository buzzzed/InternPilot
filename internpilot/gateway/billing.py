"""Stripe billing, test mode only.

Checkout and the Customer Portal are created over Stripe's HTTP API (no SDK); webhooks are verified with the
signing secret (HMAC-SHA256 over "timestamp.payload", 5-minute tolerance) and applied once per event id. A live key
(sk_live_ / rk_live_) is refused: nothing here can charge anyone until the owner deliberately changes this module.

Environment: STRIPE_SECRET_KEY (sk_test_...), STRIPE_WEBHOOK_SECRET (whsec_...), STRIPE_PRICE_BUSINESS and
STRIPE_PRICE_FIRST_CLASS (price_... ids of monthly recurring prices).

Plan follows the subscription: active or trialing → the paid plan; past_due keeps it but is flagged (failed payment,
Stripe retries); canceled, unpaid or incomplete_expired → Economy. Applications that fail or that the agent retries
never use the allowance (see plans.py), so billing never has to refund an attempt.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any

import httpx
from sqlalchemy import Column, Integer, MetaData, Table, Text, select
from sqlalchemy.exc import IntegrityError

from . import plans

API = "https://api.stripe.com/v1"
TOLERANCE_S = 300
PAID_STATUSES = {"active", "trialing", "past_due"}

metadata = MetaData()
customers = Table(
    "billing_customers", metadata,
    Column("user_id", Text, primary_key=True),
    Column("customer_id", Text), Column("subscription_id", Text), Column("status", Text), Column("plan", Text),
    Column("current_period_end", Integer), Column("updated_at", Integer),
    Column("last_event_at", Integer),   # Stripe's `created` of the newest applied subscription event
)
events = Table(
    "billing_events", metadata,
    Column("event_id", Text, primary_key=True), Column("type", Text), Column("received_at", Integer),
)


class BillingError(Exception):
    def __init__(self, msg: str, status: int = 400) -> None:
        super().__init__(msg)
        self.status = status


def ensure(store: Any) -> None:
    metadata.create_all(store.engine)


def _key() -> str:
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def prices() -> dict[str, str]:
    out = {"business": os.environ.get("STRIPE_PRICE_BUSINESS", "").strip(),
           "first_class": os.environ.get("STRIPE_PRICE_FIRST_CLASS", "").strip()}
    return {k: v for k, v in out.items() if v}


def configured() -> bool:
    k = _key()
    return k.startswith(("sk_test_", "rk_test_")) and bool(prices())


def live_key_present() -> bool:
    return _key().startswith(("sk_live_", "rk_live_"))


def _post(path: str, data: dict[str, str], idem: str | None = None,
          client: httpx.Client | None = None) -> dict[str, Any]:
    if live_key_present():
        raise BillingError("Live Stripe keys are refused; billing runs in test mode only.", 503)
    if not configured():
        raise BillingError("Billing isn't open yet.", 503)
    headers = {"Authorization": f"Bearer {_key()}"}
    if idem:
        headers["Idempotency-Key"] = idem
    c = client or httpx.Client(timeout=15)
    try:
        r = c.post(f"{API}{path}", data=data, headers=headers)
    except httpx.HTTPError as e:
        raise BillingError("Stripe could not be reached. Try again in a minute.", 502) from e
    finally:
        if client is None:
            c.close()
    if r.status_code >= 400:
        msg = (r.json().get("error") or {}).get("message", "") if r.headers.get("content-type", "").startswith(
            "application/json") else ""
        raise BillingError(f"Stripe refused the request{': ' + msg[:160] if msg else ''}.", 502)
    return dict(r.json())


def row(store: Any, user_id: str) -> dict[str, Any] | None:
    return store.one(select(customers).where(customers.c.user_id == user_id))


def checkout(store: Any, user: dict[str, Any], plan: str, base_url: str,
             client: httpx.Client | None = None) -> str:
    plan = plans.LEGACY.get(plan, plan)
    price = prices().get(plan)
    if plan not in plans.PAID or not price:
        raise BillingError("That plan can't be bought.")
    existing = row(store, user["id"])
    if existing and existing["status"] in PAID_STATUSES:
        raise BillingError("You already have a subscription. Change it from Manage billing.", 409)
    # One open checkout per person (30 minutes, Stripe's minimum session life): a second plan waits until the
    # first finishes or expires, so two subscriptions can't start from two tabs. The same plan reuses the session.
    import json as _json

    now = int(time.time())
    pending = _json.loads(store.get_kv(f"billing_checkout:{user['id']}") or "null")
    if pending and now - int(pending["at"]) < 31 * 60:
        if pending["plan"] != plan:
            raise BillingError("Finish or close the checkout you already opened, then try again.", 409)
        opened = int(pending["at"])
    else:
        opened = now
        store.set_kv(f"billing_checkout:{user['id']}", _json.dumps({"plan": plan, "at": now}))
    data = {"mode": "subscription", "expires_at": str(opened + 31 * 60), "line_items[0][price]": price, "line_items[0][quantity]": "1",
            "client_reference_id": user["id"], "metadata[user_id]": user["id"], "metadata[plan]": plan,
            "subscription_data[metadata][user_id]": user["id"], "subscription_data[metadata][plan]": plan,
            "success_url": f"{base_url}/account?billing=success", "cancel_url": f"{base_url}/account?billing=cancel",
            "allow_promotion_codes": "true"}
    if existing and existing["customer_id"]:
        data["customer"] = existing["customer_id"]
    idem = f"checkout-{user['id']}-{plan}-{opened}"
    return str(_post("/checkout/sessions", data, idem, client)["url"])


def portal(store: Any, user: dict[str, Any], base_url: str, client: httpx.Client | None = None) -> str:
    r = row(store, user["id"])
    if not r or not r["customer_id"]:
        raise BillingError("There's no billing account to manage yet.", 404)
    return str(_post("/billing_portal/sessions", {"customer": r["customer_id"], "return_url": f"{base_url}/account"},
                     None, client)["url"])


def verify(payload: bytes, header: str, secret: str, now: float | None = None) -> dict[str, Any]:
    """Stripe's webhook signature scheme. Raises BillingError unless a v1 signature matches and is fresh."""
    if not secret:
        raise BillingError("Webhook secret not configured.", 503)
    parts: dict[str, list[str]] = {}
    for item in (header or "").split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        ts = int(parts.get("t", [""])[0])
    except ValueError as e:
        raise BillingError("Bad signature header.") from e
    if abs((now if now is not None else time.time()) - ts) > TOLERANCE_S:
        raise BillingError("Stale webhook.")
    want = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(want, sig) for sig in parts.get("v1", [])):
        raise BillingError("Bad signature.")
    try:
        return dict(json.loads(payload))
    except ValueError as e:
        raise BillingError("Bad payload.") from e


def _plan_for(sub: dict[str, Any]) -> str:
    by_price = {v: k for k, v in prices().items()}
    for it in ((sub.get("items") or {}).get("data") or []):
        p = by_price.get(((it.get("price") or {}).get("id")) or "")
        if p:
            return p
    meta = plans.LEGACY.get((sub.get("metadata") or {}).get("plan", ""), (sub.get("metadata") or {}).get("plan", ""))
    return meta if meta in plans.PAID else "economy"


def _save(store: Any, user_id: str, **vals: Any) -> None:
    with store.tx() as conn:
        cur = conn.execute(select(customers).where(customers.c.user_id == user_id)).mappings().first()
        vals["updated_at"] = int(time.time())
        if cur:
            conn.execute(customers.update().where(customers.c.user_id == user_id).values(**vals))
        else:
            conn.execute(customers.insert().values(user_id=user_id, **vals))


def _user_for(store: Any, obj: dict[str, Any]) -> str | None:
    uid = (obj.get("metadata") or {}).get("user_id") or obj.get("client_reference_id")
    if uid:
        return str(uid)
    cust = obj.get("customer")
    r = store.one(select(customers.c.user_id).where(customers.c.customer_id == cust)) if cust else None
    return r["user_id"] if r else None


def handle(store: Any, event: dict[str, Any], audit: Any = None) -> str:
    """Apply one verified event. Returns "duplicate", "ignored", "stale" or "applied".

    The event id is recorded only after its changes are written, so an event that fails part-way is applied again
    when Stripe retries it. Stripe does not deliver in order: an event older than the newest one applied, or about a
    subscription other than the current one while that one is still live, changes nothing."""
    eid, kind = str(event.get("id") or ""), str(event.get("type") or "")
    if not eid:
        raise BillingError("Event without id.")
    if store.one(select(events.c.event_id).where(events.c.event_id == eid)):
        return "duplicate"
    obj = ((event.get("data") or {}).get("object")) or {}
    created = int(event.get("created") or 0)
    uid = _user_for(store, obj)
    result = "ignored"
    if uid and store.user(uid) is not None:
        cur = row(store, uid) or {}
        if kind == "checkout.session.completed":
            if not (cur.get("status") in PAID_STATUSES and cur.get("subscription_id")
                    and cur["subscription_id"] != obj.get("subscription")):
                _save(store, uid, customer_id=obj.get("customer"), subscription_id=obj.get("subscription"))
            store.set_kv(f"billing_checkout:{uid}", None)
            result = "applied"
        elif kind in ("customer.subscription.created", "customer.subscription.updated",
                      "customer.subscription.deleted"):
            other = (cur.get("subscription_id") and cur["subscription_id"] != obj.get("id")
                     and cur.get("status") in PAID_STATUSES)
            if created and cur.get("last_event_at") and created < int(cur["last_event_at"]):
                result = "stale"
            elif other:
                result = "stale"   # a second subscription; the live one keeps deciding the plan
            else:
                status = "canceled" if kind.endswith("deleted") else str(obj.get("status") or "")
                plan = _plan_for(obj) if status in PAID_STATUSES else "economy"
                _save(store, uid, customer_id=obj.get("customer"), subscription_id=obj.get("id"), status=status,
                      plan=plan, current_period_end=obj.get("current_period_end"),
                      last_event_at=created or cur.get("last_event_at"))
                if plans.plan_of(store, uid) != plan:
                    plans.set_plan(store, uid, plan, "stripe")
                store.set_kv(f"billing_checkout:{uid}", None)
                result = "applied"
        elif kind == "invoice.payment_failed":
            if not (cur.get("subscription_id") and obj.get("subscription")
                    and cur["subscription_id"] != obj.get("subscription")):
                _save(store, uid, status="past_due")
                result = "applied"
    try:
        with store.tx() as conn:
            conn.execute(events.insert().values(event_id=eid, type=kind, received_at=int(time.time())))
    except IntegrityError:
        return "duplicate"   # a concurrent delivery of the same event finished first; both wrote the same state
    if result == "applied" and audit and uid:
        audit(uid, f"billing:{kind}")
    return result


def cancel_for_deletion(store: Any, user_id: str, client: httpx.Client | None = None) -> None:
    """Before an account is deleted, end its subscription at Stripe so nobody is billed for a deleted account.
    Raises BillingError if a live subscription cannot be cancelled (the deletion then waits)."""
    r = row(store, user_id)
    if not r or not r["subscription_id"] or r["status"] not in PAID_STATUSES:
        return
    if not _key():
        raise BillingError("Your subscription can't be cancelled right now. Try again later.", 503)
    c = client or httpx.Client(timeout=15)
    try:
        resp = c.delete(f"{API}/subscriptions/{r['subscription_id']}", headers={"Authorization": f"Bearer {_key()}"})
    except httpx.HTTPError as e:
        raise BillingError("Stripe could not be reached to cancel your subscription. Try again.", 502) from e
    finally:
        if client is None:
            c.close()
    if resp.status_code >= 400 and resp.status_code != 404:   # 404: already gone at Stripe
        raise BillingError("Stripe refused to cancel your subscription. Cancel it in Manage billing first.", 502)


def view(store: Any, user: dict[str, Any], used: dict[str, int] | None = None) -> dict[str, Any]:
    r = row(store, user["id"]) or {}
    ent = plans.entitlement(store, user)
    return {"open": configured(), "test_mode": True, "entitlement": ent, "used": used,
            "plans": {k: {**v, "buyable": k in prices()} for k, v in plans.PLANS.items() if k != "beta"},
            "subscription": {"status": r.get("status"), "plan": r.get("plan"),
                             "current_period_end": r.get("current_period_end"),
                             "manageable": bool(r.get("customer_id"))}}
