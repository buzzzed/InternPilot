"""Plans and entitlements (provisional prices; no payment processing exists or is turned on).

A person's entitlement is their plan's allowance, then any administrator override in `users.limits`
(`applications_month`, `monthly_ai_usd`). Beta accounts get the beta plan unless an administrator assigns another.
What uses an application credit (decision 076): a completed application, once per job: submitted, or filled and
handed to the person to submit (a dry run). Discovery, matching, drafts and failed attempts never do, nor do the
agent's own retries (internpilot/db.py, `completed_this_month`). Paid plans reset on the 1st of each month (UTC);
Economy's five are a one-time trial (`trial_total`), counted over the account's whole life.
"""
from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import Column, Integer, MetaData, Table, Text, select

# price_usd is per month and provisional (the owner's directive of 2026-12-16; experiments until costs and willingness
# to pay are measured). ai_usd_month is the hard AI spending cap per person per month, sized for the $0.03-per-
# application ceiling (the target is under $0.01), so a plan can never lose money to AI spend. Economy's five
# applications are its autonomous trial; discovery, matching, tracking and basic autofill are not metered.
PLANS: dict[str, dict[str, Any]] = {
    "economy": {"label": "Economy", "price_usd": 0.0, "applications_month": 5, "ai_usd_month": 0.15, "trial_total": 5},
    "business": {"label": "Business", "price_usd": 14.99, "applications_month": 100, "ai_usd_month": 3.00},
    "first_class": {"label": "First Class", "price_usd": 24.99, "applications_month": 250, "ai_usd_month": 7.50},
    "beta": {"label": "Beta", "price_usd": 0.0, "applications_month": 150, "ai_usd_month": 4.50},
}
# Names used before 2026-12-16 (never sold): read and accepted as their successors.
LEGACY = {"free": "economy", "pro": "business", "power": "first_class"}
PAID = ("business", "first_class")
OVERRIDES = {"applications_month": (0, 5000), "monthly_ai_usd": (0, 200)}

metadata = MetaData()
entitlements = Table(
    "entitlements", metadata,
    Column("user_id", Text, primary_key=True),
    Column("plan", Text, nullable=False),
    Column("beta", Integer, server_default="1"),
    Column("updated_at", Integer), Column("updated_by", Text),
)


def ensure(store: Any) -> None:
    metadata.create_all(store.engine)


def plan_of(store: Any, user_id: str) -> str:
    r = store.one(select(entitlements.c.plan).where(entitlements.c.user_id == user_id))
    plan = r["plan"] if r else store.setting("default_plan")
    plan = LEGACY.get(plan, plan)
    return plan if plan in PLANS else "beta"


def set_plan(store: Any, user_id: str, plan: str, by: str) -> None:
    plan = LEGACY.get(plan, plan)
    if plan not in PLANS:
        raise ValueError("unknown plan")
    with store.tx() as conn:
        conn.execute(entitlements.delete().where(entitlements.c.user_id == user_id))
        conn.execute(entitlements.insert(), dict(user_id=user_id, plan=plan, beta=int(plan == "beta"),
                                                 updated_at=int(time.time()), updated_by=by))


def entitlement(store: Any, user: dict[str, Any]) -> dict[str, Any]:
    plan = plan_of(store, user["id"])
    ent = {"plan": plan, **PLANS[plan]}
    over = json.loads(user.get("limits") or "{}")
    if "applications_month" in over:
        ent["applications_month"] = int(over["applications_month"])
    if "monthly_ai_usd" in over:
        ent["ai_usd_month"] = float(over["monthly_ai_usd"])
    ent["overridden"] = bool({"applications_month", "monthly_ai_usd"} & over.keys())
    ent.setdefault("trial_total", None)
    if ent["overridden"] and "applications_month" in over:
        ent["trial_total"] = None   # an administrator's allowance replaces the trial
    return ent


def usage(db: Any) -> dict[str, int]:
    """Credits used, read from the person's own database (a read-only sqlite3 connection): this month and ever.
    The same rule as the agent's own count (db.completed_this_month)."""
    import datetime as dt

    start = dt.datetime.now(dt.UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    q = "select count(distinct job_id) from applications where status in ('submitted','dry_run_ok')"
    month = db.execute(q + " and finished_at >= ?", (start.isoformat(),)).fetchone()[0]
    total = db.execute(q).fetchone()[0]
    return {"month": int(month or 0), "total": int(total or 0)}
