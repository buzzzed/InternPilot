"""Hard spending limits, enforced before any request leaves the process.

Each paid call first reserves an upper-bound estimate of its cost (`ModelSpec.upper_bound`). A reservation is
admitted only when recorded spend + every reservation still in flight + this estimate fits each limit, under one
lock, so concurrent workers can never jointly cross a limit. After the call the reservation is replaced by the
recorded actual cost; a call whose outcome is unknown is recorded at its estimate (never under-counted).

Limits (all configurable in `llm.budgets`, and capped further by a managed account's policy):
  per application (USD, LLM calls, frontier escalations), per user per day and per month (USD), frontier
  escalations per day, per-purpose allowances (recruiter research). The platform-wide daily and monthly limits are
  enforced by the gateway, which sees every account (internpilot/gateway/cells.py).
Crossing a limit raises BudgetExceeded: callers fall back to deterministic code or leave the question for the
person, so progress is kept. A limit reached, or a limit 80% used, is logged and notified once per day.
"""
from __future__ import annotations

import itertools
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .types import BudgetExceeded


@dataclass
class Reservation:
    id: int
    purpose: str
    job_id: str | None
    usd: float
    frontier: bool
    application: bool


@dataclass(frozen=True)
class Limits:
    daily_usd: float
    monthly_usd: float | None = None
    per_application_usd: float | None = None
    per_application_calls: int | None = None
    per_application_frontier: int | None = None
    frontier_per_day: int | None = None
    alert_fraction: float = 0.8


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class SpendGuard:
    def __init__(self, db: Any, limits_fn, notify_fn=None):
        self.db = db
        self.limits_fn = limits_fn          # -> Limits (re-read on every admission: tenant caps can change)
        self.notify_fn = notify_fn
        self._lock = threading.Lock()
        self._open: dict[int, Reservation] = {}
        self._ids = itertools.count(1)
        self._alerted: set[tuple[str, str]] = set()

    # ------------------------------------------------------------ in-flight totals
    def _inflight(self, pred=lambda r: True) -> float:
        return sum(r.usd for r in self._open.values() if pred(r))

    def inflight_usd(self) -> float:
        with self._lock:
            return self._inflight()

    # ------------------------------------------------------------ admission
    @contextmanager
    def reserve(self, purpose: str, usd: float, job_id: str | None, frontier: bool, application: bool,
                allowance: float | None = None) -> Iterator[Reservation]:
        res = self.admit(purpose, usd, job_id, frontier, application, allowance)
        try:
            yield res
        finally:
            self.release(res)

    def admit(self, purpose: str, usd: float, job_id: str | None, frontier: bool, application: bool,
              allowance: float | None = None) -> Reservation:
        lim = self.limits_fn()
        with self._lock:
            db = self.db
            today = db.cost_today() + self._inflight()
            self._check("daily", today, usd, lim.daily_usd, lim.alert_fraction,
                        f"Daily AI budget of ${lim.daily_usd:.2f} reached")
            if lim.monthly_usd is not None:
                month = db.cost_since(month_start()) + self._inflight()
                self._check("monthly", month, usd, lim.monthly_usd, lim.alert_fraction,
                            f"Monthly AI budget of ${lim.monthly_usd:.2f} reached")
            if allowance is not None:
                spent = db.cost_today(purpose) + self._inflight(lambda r: r.purpose == purpose)
                if not spent + usd <= allowance:
                    raise BudgetExceeded("allowance", f"today's ${allowance:.2f} allowance for this is used up")
            if application and job_id:
                js = db.job_spend(job_id)
                mine = [r for r in self._open.values() if r.job_id == job_id and r.application]
                if lim.per_application_usd is not None:
                    self._check("application", js["usd"] + sum(r.usd for r in mine), usd, lim.per_application_usd,
                                lim.alert_fraction, f"This application's AI budget of ${lim.per_application_usd:.2f} "
                                "is used up", job_id=job_id)
                if lim.per_application_calls is not None and js["calls"] + len(mine) >= lim.per_application_calls:
                    raise self._exceeded("steps", f"This application reached its limit of "
                                                  f"{lim.per_application_calls} AI steps", job_id)
                if frontier and lim.per_application_frontier is not None and \
                        js["frontier"] + sum(r.frontier for r in mine) >= lim.per_application_frontier:
                    raise self._exceeded("frontier", "This application already used its frontier-model escalation",
                                         job_id)
            if frontier and lim.frontier_per_day is not None and \
                    db.frontier_today() + sum(r.frontier for r in self._open.values()) >= lim.frontier_per_day:
                raise self._exceeded("frontier_daily", f"Today's {lim.frontier_per_day} frontier-model escalations "
                                                       "are used up", job_id)
            res = Reservation(next(self._ids), purpose, job_id, usd, frontier, application)
            self._open[res.id] = res
            return res

    def release(self, res: Reservation) -> None:
        with self._lock:
            self._open.pop(res.id, None)

    # ------------------------------------------------------------ limits and alerts
    def _check(self, scope: str, spent: float, usd: float, limit: float, alert: float, message: str,
               job_id: str | None = None) -> None:
        if not spent + usd <= limit:
            raise self._exceeded(scope, message, job_id)
        if limit > 0 and spent + usd >= alert * limit and scope != "application":
            self._alert(scope, f"AI spending is at {100 * (spent + usd) / limit:.0f}% of the {scope} limit "
                               f"(${limit:.2f})", job_id, level="warn")

    def _exceeded(self, scope: str, message: str, job_id: str | None) -> BudgetExceeded:
        self._alert(scope, message + "; paused AI work keeps its progress and waits for the next budget period"
                    if scope in ("daily", "monthly", "frontier_daily") else message, job_id, level="warn",
                    notify=scope in ("daily", "monthly"))
        return BudgetExceeded(scope, message)

    def _alert(self, scope: str, message: str, job_id: str | None, level: str = "warn", notify: bool = False) -> None:
        key = (scope + (f":{job_id}" if job_id and scope in ("application", "steps", "frontier") else ""),
               datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        if key in self._alerted:
            return
        self._alerted.add(key)
        try:
            self.db.log(message, "budget", level, job_id, data={"scope": scope})
            if notify and self.notify_fn is not None:
                self.notify_fn("InternPilot AI budget", message)
        except Exception:  # noqa: BLE001 - an alert must never change what the call does
            pass
