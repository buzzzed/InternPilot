"""Service health for the administrator, in plain language, plus notifications when something significant breaks.

`report()` turns raw signals into one card per area: the website, agents, work queue, applications, discovery, AI,
spending, memory, storage, backups, email and isolation. Each card has a status, a one-sentence summary, the
numbers behind it and, when the owner can do something, what to do. Statuses mean:

* healthy      - working as intended;
* degraded     - working, but slower, partly or with a risk the owner should know about;
* unavailable  - not working (or paused by the owner, which the summary says);
* unknown      - no evidence either way (for example no AI call yet, or no backup report yet). Never shown as healthy.

Only aggregates leave an account's database: counts, ages and states. No names, emails, companies, answers or
error messages from anyone's applications, so the page can be shown to the owner (or a screen share) safely.

`Monitor` recomputes the report every five minutes and emails the administrators when an important area becomes
degraded or unavailable, when it recovers, and once a day while it stays broken. Without SMTP the message is held in
Admin -> Email, and the dashboard shows the same alerts at the top of the Health page.
"""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from .store import outbox, users

if TYPE_CHECKING:
    from .cells import CellManager
    from .mailer import Mailer
    from .store import Store

log = logging.getLogger(__name__)

HEALTHY, DEGRADED, UNAVAILABLE, UNKNOWN = "healthy", "degraded", "unavailable", "unknown"
_RANK = {HEALTHY: 0, UNKNOWN: 1, DEGRADED: 2, UNAVAILABLE: 3}
# Areas whose bad states are worth an email. The rest are shown on the page only.
NOTIFY = {"agents", "queue", "applications", "discovery", "ai", "memory", "storage", "backups", "spending",
          "isolation"}

QUEUED = ("queued_auto",)
OUTCOMES = {  # application row status -> what the owner reads
    "submitted": "submitted", "dry_run_ok": "filled (practice run)", "needs_input": "waiting for the person",
    "needs_human": "waiting for the person", "needs_login": "waiting for the person", "failed": "failed",
    "submit_uncertain": "uncertain", "retry_scheduled": "will retry", "expired": "posting closed",
    "duplicate": "already applied", "cancelled": "cancelled by the person",
}


def card(key: str, label: str, status: str, summary: str, action: str = "", facts: dict[str, Any] | None = None,
         **more: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "status": status, "summary": summary, "action": action,
            "facts": {**(facts or {}), **more}}


def _ago(ts: float | None, now: float) -> str:
    if not ts:
        return "never"
    s = max(0, now - ts)
    if s < 120:
        return "just now"
    if s < 7200:
        return f"{int(s // 60)} minutes ago"
    if s < 172800:
        return f"{int(s // 3600)} hours ago"
    return f"{int(s // 86400)} days ago"


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts))


def _parse(iso: object) -> float | None:
    if not iso or not isinstance(iso, str):
        return None
    try:
        import calendar

        return float(calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


# What an agent may report about itself. Everything in an account's database is written by that account's agent, so
# the health page takes only known keys and types from it: a bad value is dropped, never shown or trusted.
APP_STATUSES = frozenset({"running", "submitted", "dry_run_ok", "needs_input", "needs_human", "needs_login",
                          "failed", "expired", "uncertain", "cancelled"})
LLM_ERRORS = frozenset({"no_credit", "rate_limited", "unreachable", "invalid_key", "forbidden", "provider_outage",
                        "error"})


def _num(v: object) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def _clean_llm(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    err = raw.get("error")
    if isinstance(err, str) and not (err in LLM_ERRORS or (err.startswith("error_") and err[6:].isdigit()
                                                           and len(err) <= 9)):
        err = "error"
    errs = raw.get("errors")
    return {"ok_at": _num(raw.get("ok_at")), "error_at": _num(raw.get("error_at")),
            "error": err if isinstance(err, str) else None,
            "errors": int(errs) if isinstance(errs, int) and not isinstance(errs, bool) and 0 <= errs < 10**9 else 0,
            "configured": raw.get("configured") if isinstance(raw.get("configured"), bool) else None}


def _outcomes(rows: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for s, n in rows:
        if isinstance(n, int):
            key = s if s in APP_STATUSES else "other"
            out[key] = out.get(key, 0) + n
    return out


def account_signals(db: Path, now: float) -> dict[str, Any] | None:
    """Aggregates from one account's database (read-only). None when it can't be read."""
    if not db.exists():
        return {"exists": False}
    try:
        if db.is_symlink():
            return None
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        con.execute("PRAGMA trusted_schema = OFF")
    except sqlite3.Error:
        return None
    try:
        out: dict[str, Any] = {"exists": True}
        due = _iso(now)
        r = con.execute("SELECT COUNT(*), MIN(updated_at) FROM jobs WHERE status = 'queued_auto' OR "
                        "(status = 'retry_scheduled' AND (next_attempt_at IS NULL OR next_attempt_at <= ?))",
                        (due,)).fetchone()
        out["queued"], out["oldest_queued"] = int(r[0] or 0), _parse(r[1])
        r = con.execute("SELECT COUNT(*), MIN(updated_at) FROM jobs WHERE status = 'applying'").fetchone()
        out["applying"], out["oldest_applying"] = int(r[0] or 0), _parse(r[1])
        week = _iso(now - 7 * 86400)
        out["outcomes_7d"] = _outcomes(con.execute(
            "SELECT status, COUNT(*) FROM applications WHERE started_at >= ? GROUP BY status", (week,)))
        day = _iso(now - 86400)
        out["outcomes_24h"] = _outcomes(con.execute(
            "SELECT status, COUNT(*) FROM applications WHERE started_at >= ? GROUP BY status", (day,)))
        try:
            raw = con.execute("SELECT value FROM state WHERE key = 'llm_health'").fetchone()
            out["llm"] = _clean_llm(json.loads(raw[0])) if raw and raw[0] else None
        except (sqlite3.Error, ValueError):
            out["llm"] = None
        try:
            raw = con.execute("SELECT value FROM state WHERE key = 'catalog_last_success'").fetchone()
            out["catalog_copy"] = _num(float(raw[0])) if raw and raw[0] else None
        except (sqlite3.Error, ValueError):
            out["catalog_copy"] = None
        return out
    except (sqlite3.Error, TypeError, ValueError, OverflowError):
        return None
    finally:
        con.close()


class Health:
    def __init__(self, root: Path, store: Store, cells: CellManager, mailer: Mailer) -> None:
        self.root, self.store, self.cells, self.mailer = Path(root), store, cells, mailer

    # ------------------------------------------------------------ the report
    def report(self) -> dict[str, Any]:
        now = time.time()
        accounts = self.store.all(select(users.c.id, users.c.role, users.c.status, users.c.agent_authorized,
                                         users.c.totp_enabled))
        signals: dict[str, dict[str, Any] | None] = {}
        for u in accounts:
            try:
                signals[u["id"]] = account_signals(self.cells.folder(u["id"]) / "internpilot.db", now)
            except ValueError:
                signals[u["id"]] = None
        st = self.store.settings()
        cards = [
            self._website(accounts),
            self._agents(st, now),
            self._queue(signals, now),
            self._applications(signals),
            self._discovery(signals, now),
            self._ai(accounts, signals, now),
            self._spending(st),
            self._memory(),
            self._storage(st, accounts),
            self._backups(now),
            self._email(now),
            self._isolation(),
        ]
        worst = max((c["status"] for c in cards if c["status"] != UNKNOWN), key=_RANK.__getitem__, default=UNKNOWN)
        attention = [c["label"] for c in cards if c["status"] in (DEGRADED, UNAVAILABLE)]
        if worst == HEALTHY:
            headline = "Everything is working."
        elif not attention:
            headline = "No problems found, but some areas have no recent evidence yet."
        else:
            headline = f"{len(attention)} area{'s' if len(attention) > 1 else ''} need{'' if len(attention) > 1 else 's'} attention: " + ", ".join(attention) + "."
        problems = [e for e in self.cells.events if e["kind"] in ("crashed", "refused", "not_ready")
                    or "limit" in e["detail"]]
        return {"as_of": now, "status": worst, "headline": headline, "cards": cards,
                "alerts": json.loads(self.store.get_kv("health_alerts") or "[]")[-20:][::-1],
                "events": list(self.cells.events)[-40:][::-1], "problems_24h": sum(
                    1 for e in problems if now - e["ts"] < 86400)}

    def _website(self, accounts: list[dict[str, Any]]) -> dict[str, Any]:
        admins = [a for a in accounts if a["role"] == "admin"]
        no_mfa = [a for a in admins if not a["totp_enabled"]]
        if not admins:
            return card("website", "Website and sign-in", DEGRADED, "The website is up, but no administrator account "
                        "exists yet.", "Open the one-time setup link (see docs/BETA.md).")
        if no_mfa:
            return card("website", "Website and sign-in", DEGRADED, "The website is up. The administrator account has "
                        "no authenticator app yet, so the admin dashboard and your own agent stay closed to it.",
                        "Account -> Two-factor: add an authenticator app and save the recovery codes offline.")
        return card("website", "Website and sign-in", HEALTHY, "The website, sign-in and accounts database are "
                    "answering.", accounts=len(accounts))

    def _agents(self, st: dict[str, Any], now: float) -> dict[str, Any]:
        running = self.cells.running()
        cap = int(st["max_running_agents"])
        hour = [e for e in self.cells.events if now - e["ts"] < 3600]
        crashes = [e for e in hour if e["kind"] == "crashed"]
        refused = [t for t in self.cells.refused if now - t < 3600]
        looping = sorted({e["account"] for e in self.cells.events if e["kind"] == "crashed"
                          and any(uid.startswith(e["account"]) and self.cells.crashing(uid) for uid in self.cells.crashes)})
        facts = {"running": len(running), "max_at_once": cap, "browsers_open": sum(r.get("browsers", 0) for r in running),
                 "unexpected_stops_1h": len(crashes), "starts_refused_1h": len(refused),
                 "catalog_running": bool(self.cells.catalog_proc and self.cells.catalog_proc.poll() is None)}
        if not st["agents_enabled"]:
            return card("agents", "Agents", UNAVAILABLE, "Beta users' agents are paused by you (Controls -> Agents). "
                        "Your own agent still runs.", "Turn agents back on in Controls when you're ready.", facts=facts)
        if looping:
            return card("agents", "Agents", DEGRADED, f"{len(looping)} account's agent keeps stopping unexpectedly, so "
                        "its background runs are paused for 30 minutes at a time.",
                        "Check the events below for the reason (for example out of memory). Stop the agent from "
                        "Accounts if it continues, and report the account reference when asking for help.", facts=facts)
        if crashes:
            return card("agents", "Agents", DEGRADED, f"{len(crashes)} agent{'s' if len(crashes) > 1 else ''} stopped "
                        "unexpectedly in the last hour and will restart on the next visit or scheduled run. Queued "
                        "applications are recovered on restart.", "", facts=facts)
        if len(refused) >= 3:
            return card("agents", "Agents", DEGRADED, f"The server was full {len(refused)} times in the last hour, "
                        "so some people waited for their agent.",
                        "If this keeps happening, lower Controls -> agents at once only if memory is short; "
                        "otherwise the server needs more memory to serve everyone at the same time.", facts=facts)
        return card("agents", "Agents", HEALTHY, f"{len(running)} of {cap} agent slots in use; agents start when "
                    "someone visits or has queued work, and stop when idle.", facts=facts)

    def _queue(self, signals: dict[str, dict[str, Any] | None], now: float) -> dict[str, Any]:
        known = [s for s in signals.values() if s and s.get("exists")]
        unreadable = sum(1 for s in signals.values() if s is None)
        queued = sum(s["queued"] for s in known)
        oldest = min((s["oldest_queued"] for s in known if s["oldest_queued"]), default=None)
        stuck = [s for s in known if s["applying"] and s["oldest_applying"] and now - s["oldest_applying"] > 3 * 3600]
        wait_h = round((now - oldest) / 3600, 1) if oldest else 0
        facts = {"queued": queued, "longest_wait_hours": wait_h, "accounts_unreadable": unreadable,
                 "applying_now": sum(s["applying"] for s in known)}
        if unreadable:
            return card("queue", "Work queue", UNKNOWN if not known else DEGRADED,
                        f"{unreadable} account database{'s' if unreadable > 1 else ''} could not be read, so their "
                        "queues are not counted.", "If it persists, check disk space and the latest backup.", facts=facts)
        if stuck:
            return card("queue", "Work queue", DEGRADED, f"{len(stuck)} account{'s have' if len(stuck) > 1 else ' has'} an "
                        "application that has been in progress for over 3 hours. It is recovered safely the next "
                        "time that agent starts (an application that may have been sent is never repeated).",
                        "Stop that agent from Accounts so it restarts and recovers.", facts=facts)
        if queued and wait_h > 12:
            return card("queue", "Work queue", DEGRADED, f"{queued} applications are waiting; the oldest has waited "
                        f"{wait_h:g} hours.", "Agents may be paused, out of AI budget, or the server too busy; "
                        "see Agents and AI above.", facts=facts)
        return card("queue", "Work queue", HEALTHY, f"{queued} application{'s' if queued != 1 else ''} waiting" +
                    (f"; the oldest for {wait_h:g} hours." if queued else "."), facts=facts)

    def _applications(self, signals: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
        week: dict[str, int] = {}
        day: dict[str, int] = {}
        for s in signals.values():
            if s and s.get("exists"):
                for k, n in s["outcomes_7d"].items():
                    week[OUTCOMES.get(k, k)] = week.get(OUTCOMES.get(k, k), 0) + n
                for k, n in s["outcomes_24h"].items():
                    day[OUTCOMES.get(k, k)] = day.get(OUTCOMES.get(k, k), 0) + n
        total = sum(week.values())
        bad = week.get("failed", 0) + week.get("uncertain", 0)
        facts = {"last_7_days": week, "last_24_hours": day}
        if not total:
            return card("applications", "Applications", UNKNOWN, "No applications were attempted in the last 7 days, "
                        "so there is no evidence about how they go.", facts=facts)
        rate = bad / total
        if total >= 5 and rate >= 0.5:
            return card("applications", "Applications", DEGRADED, f"{bad} of {total} applications in the last 7 days "
                        "failed or ended uncertain.", "Ask affected people to check Needs Attention; read their "
                        "feedback reports for the employer sites involved.", facts=facts)
        done = week.get("submitted", 0) + week.get("filled (practice run)", 0)
        return card("applications", "Applications", HEALTHY, f"{done} of {total} applications in the last 7 days "
                    f"completed; {week.get('waiting for the person', 0)} are waiting for the person and "
                    f"{bad} failed or uncertain.", facts=facts)

    def _discovery(self, signals: dict[str, dict[str, Any] | None], now: float) -> dict[str, Any]:
        from .. import discovery_metrics

        try:
            m = discovery_metrics.catalog_metrics(self.cells.catalog_db)
        except Exception:  # noqa: BLE001 - a damaged catalog is reported, not raised
            log.warning("discovery metrics unavailable")
            m = {"available": False}
        running = bool(self.cells.catalog_proc and self.cells.catalog_proc.poll() is None)
        if not m.get("available"):
            if running:
                return card("discovery", "Discovery", UNKNOWN, "The listing crawler is running its first pass; "
                            "listings appear when it finishes.", catalog_running=running)
            return card("discovery", "Discovery", UNAVAILABLE, "The shared listing catalog doesn't exist and the "
                        "crawler isn't running, so nobody gets new listings.", "Restart the server (deploy.sh "
                        "rollback, or re-release the current version).", catalog_running=running)
        mins = m.get("minutes_since_last_pass")
        syncs = m.get("syncs_24h") or {}
        emp = m.get("employers") or {}
        facts = {"minutes_since_last_pass": mins, "employers_monitored": emp.get("monitored"),
                 "employers_failing": emp.get("failing"), "sync_success_24h": syncs.get("success_rate"),
                 "catalog_running": running}
        if not running and (mins is None or mins > 60):
            return card("discovery", "Discovery", UNAVAILABLE, "The listing crawler has stopped; listings are getting "
                        "older.", "It restarts by itself within 5 minutes; if not, restart the server.", facts=facts)
        if mins is None or mins > 6 * 60:
            return card("discovery", "Discovery", DEGRADED, "The last full pass over employer boards was "
                        f"{'never' if mins is None else _ago(now - mins * 60, now)}; listings may be stale.",
                        "Check Admin -> Discovery for failing sources.", facts=facts)
        rate = syncs.get("success_rate")
        if rate is not None and rate < 0.8:
            return card("discovery", "Discovery", DEGRADED, f"Only {round(rate * 100)}% of employer board reads "
                        "succeeded in the last 24 hours.", "See Admin -> Discovery for the failing employers.", facts=facts)
        return card("discovery", "Discovery", HEALTHY, f"Employer boards were last read {_ago(now - mins * 60, now)}; "
                    f"{emp.get('with_internships', 0)} employers have open internships.", facts=facts)

    def _ai(self, accounts: list[dict[str, Any]], signals: dict[str, dict[str, Any] | None],
            now: float) -> dict[str, Any]:
        import os

        provider = os.environ.get("INTERNPILOT_LLM_PROFILE", "").strip().lower() or "anthropic"
        key_env = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}.get(
            provider, "ANTHROPIC_API_KEY")
        platform_key = bool(os.environ.get(key_env))
        keys = [p for p, k in (("anthropic", "ANTHROPIC_API_KEY"), ("openai", "OPENAI_API_KEY"),
                               ("gemini", "GEMINI_API_KEY")) if os.environ.get(k)]
        console = {"anthropic": "console.anthropic.com -> Billing", "openai": "platform.openai.com -> Billing",
                   "gemini": "aistudio.google.com -> Billing"}.get(provider, "the provider's billing page")
        beta_users = [a for a in accounts if a["role"] != "admin"]
        states = [s["llm"] for s in signals.values() if s and s.get("exists") and s.get("llm")]
        ok_at = max((st.get("ok_at") or 0 for st in states), default=0)
        last_err = max(((st.get("error_at") or 0, st.get("error") or "", st.get("errors") or 0) for st in states),
                       default=(0, "", 0))
        facts = {"platform_key": platform_key, "provider": provider, "keys_present": keys,
                 "failover": os.environ.get("INTERNPILOT_LLM_FAILOVER") or None,
                 "last_success": ok_at or None, "last_error": last_err[1],
                 "last_error_at": last_err[0] or None}
        unsettled = self.store.get_kv("unsettled_call")
        if unsettled:
            return card("ai", "AI", UNAVAILABLE, "A paid AI call ended without confirmed accounting, so beta users' AI "
                        "calls are stopped until it is reconciled.", "Compare the provider's usage report with "
                        "Spending, then clear the marker (docs/BETA.md, Cost).", facts=facts)
        explain = {"no_credit": "the AI account has no credit", "invalid_key": "the API key was refused",
                   "forbidden": "the API key isn't allowed to use the model", "rate_limited": "the provider is limiting "
                   "how fast we can call it", "provider_outage": "the provider is having an outage",
                   "unreachable": "the provider couldn't be reached"}
        if last_err[0] > ok_at and now - last_err[0] < 6 * 3600:
            kind = last_err[1] or "error"
            hard = kind in ("no_credit", "invalid_key", "forbidden")
            action = {"no_credit": f"Add credit to the AI provider account ({console}).",
                      "invalid_key": "Replace the API key on the server (.env) and redeploy.",
                      "forbidden": "Check the API key's workspace and model access."}.get(
                kind, "Nothing to do; agents fall back to rules and retry later. Watch for it to clear.")
            return card("ai", "AI", UNAVAILABLE if hard or last_err[2] >= 5 else DEGRADED,
                        f"The most recent AI calls failed: {explain.get(kind, 'an unexpected provider error')}. "
                        "Agents keep working without AI where they can (matching by rules); answers that need AI wait.",
                        action, facts=facts)
        if beta_users and not platform_key:
            return card("ai", "AI", DEGRADED, "No platform API key is set on the server, so beta users' agents run "
                        "without AI: matching uses rules only and written answers wait for the person.",
                        f"Add {key_env} to /srv/internpilot/.env and redeploy (needs credit on the account).",
                        facts=facts)
        if not ok_at:
            return card("ai", "AI", UNKNOWN, "No AI call has succeeded recently, so availability is unknown.",
                        facts=facts)
        return card("ai", "AI", HEALTHY, f"The AI provider ({provider}) last answered {_ago(ok_at, now)}.",
                    facts=facts)

    def _spending(self, st: dict[str, Any]) -> dict[str, Any]:
        month = self.cells.platform_ai_month()
        budget = float(st["monthly_ai_usd_platform"])
        facts = {"ai_usd_30d": None if month is None else round(month, 2), "ai_budget_30d": budget,
                 "server_usd_month": st["server_usd_month"]}
        if month is None:
            return card("spending", "Spending", UNKNOWN, "AI spending can't be totalled right now (an account's "
                        "usage is unreadable or a call is unsettled), so beta users' paid calls are paused.",
                        "See AI above.", facts=facts)
        if month >= budget:
            return card("spending", "Spending", UNAVAILABLE, f"Beta users' AI spending reached the 30-day budget "
                        f"(${month:.2f} of ${budget:.2f}); their AI calls are paused.",
                        "Raise the budget in Controls, or wait for older spending to roll off.", facts=facts)
        if budget and month >= 0.8 * budget:
            return card("spending", "Spending", DEGRADED, f"${month:.2f} of the ${budget:.2f} 30-day AI budget is "
                        "used.", "Raise the budget in Controls if you expect more use.", facts=facts)
        return card("spending", "Spending", HEALTHY, f"AI ${month:.2f} of ${budget:.2f} over 30 days; server "
                    f"${st['server_usd_month']:.2f} a month.", facts=facts)

    def _memory(self) -> dict[str, Any]:
        from .cells import memory_status

        m = memory_status()
        last_ooms = int(self.store.get_kv("oom_kills_seen") or 0)
        ooms = m.get("oom_kills")
        new_ooms = 0
        if ooms is not None:
            new_ooms = max(0, ooms - last_ooms) if ooms >= last_ooms else ooms
            self.store.set_kv("oom_kills_seen", str(ooms))
            if new_ooms:
                self.store.set_kv("oom_last_at", str(int(time.time())))
        recent_oom = time.time() - float(self.store.get_kv("oom_last_at") or 0) < 86400
        facts = {**m}
        if m["used_mb"] is None and m["headroom_mb"] is None:
            return card("memory", "Memory", UNKNOWN, "Memory use can't be read on this machine.", facts=facts)
        if recent_oom:
            return card("memory", "Memory", DEGRADED, "The server ran out of memory in the last 24 hours and "
                        "stopped an agent or browser. Interrupted applications are recovered on restart.",
                        "Lower Controls -> agents at once to 1, or move to a server with more memory.", facts=facts)
        if m["limit_mb"] and m["used_mb"] is not None and m["used_mb"] > 0.9 * m["limit_mb"]:
            return card("memory", "Memory", DEGRADED, f"Memory is nearly full ({m['used_mb']} of {m['limit_mb']} MB); "
                        "new agents wait until others stop.", facts=facts)
        used = f"{m['used_mb']} of {m['limit_mb']} MB used" if m["limit_mb"] else f"{m['headroom_mb']} MB free"
        return card("memory", "Memory", HEALTHY, f"{used}.", facts=facts)

    def _storage(self, st: dict[str, Any], accounts: list[dict[str, Any]]) -> dict[str, Any]:
        disk = shutil.disk_usage(self.root)
        free_gb, total_gb = disk.free / 1e9, disk.total / 1e9
        cap = float(st["storage_mb"])
        sizes = []
        for a in accounts:
            if a["role"] == "admin":
                continue
            try:
                sizes.append(self.cells.storage_mb(a["id"]))
            except ValueError:
                pass
        near = sum(1 for s in sizes if s > 0.8 * cap)
        facts = {"disk_free_gb": round(free_gb, 1), "disk_total_gb": round(total_gb, 1),
                 "accounts_near_storage_cap": near, "largest_account_mb": max(sizes, default=0)}
        if free_gb < 2 or free_gb / total_gb < 0.05:
            return card("storage", "Storage", UNAVAILABLE, f"Only {free_gb:.1f} GB of disk is left; backups and "
                        "databases may start failing.", "Remove old manual backups (/srv/internpilot/backups) or "
                        "enlarge the disk.", facts=facts)
        if free_gb < 8 or free_gb / total_gb < 0.15:
            return card("storage", "Storage", DEGRADED, f"{free_gb:.1f} GB of {total_gb:.0f} GB disk free.",
                        "Remove old manual backups or enlarge the disk soon.", facts=facts)
        return card("storage", "Storage", HEALTHY, f"{free_gb:.0f} GB of {total_gb:.0f} GB disk free" +
                    (f"; {near} account{'s are' if near > 1 else ' is'} near the {cap:g} MB limit." if near else "."),
                    facts=facts)

    def _backups(self, now: float) -> dict[str, Any]:
        path = self.root / ".backup_status.json"
        try:
            b = json.loads(path.read_text())
        except (OSError, ValueError):
            return card("backups", "Backups", UNKNOWN, "No backup report yet. Backups write one after their next "
                        "run (nightly at 03:30 UTC).", "If this persists after a night, run backup.sh manual on the "
                        "server and check /var/log/internpilot-backup.log.")
        ok_at, failed_at = b.get("last_ok_at") or 0, b.get("last_failed_at") or 0
        drill = b.get("restore_drill_ok_at") or 0
        facts = {"last_backup": ok_at or None, "last_failure": failed_at or None, "size_mb": b.get("size_mb"),
                 "kept": b.get("count"), "last_restore_test": drill or None, "off_server_copy": b.get("offsite_at")}
        if failed_at > ok_at:
            return card("backups", "Backups", UNAVAILABLE, f"The last backup failed ({_ago(failed_at, now)}): "
                        f"{b.get('last_error') or 'see the backup log'}.", "Run backup.sh manual on the server and "
                        "read /var/log/internpilot-backup.log.", facts=facts)
        if now - ok_at > 30 * 3600:
            return card("backups", "Backups", DEGRADED, f"The last good backup was {_ago(ok_at, now)}.",
                        "Check that the nightly job is installed (/etc/cron.d/internpilot).", facts=facts)
        offsite = b.get("offsite_at") or 0
        if now - offsite > 8 * 86400:
            return card("backups", "Backups", DEGRADED, f"Last backup {_ago(ok_at, now)}, but no copy has left the "
                        "server in the last week: losing the server would lose every backup.",
                        "Run scripts/pull_backups.sh on your Mac (or turn on the provider's server backups).",
                        facts=facts)
        if not drill or now - drill > 35 * 86400:
            return card("backups", "Backups", DEGRADED, f"Last backup {_ago(ok_at, now)}, but no restore test in "
                        "the last month.", "Run restore-drill.sh on the server (it never touches live data).", facts=facts)
        return card("backups", "Backups", HEALTHY, f"Last backup {_ago(ok_at, now)}; copied off the server "
                    f"{_ago(offsite, now)}; restore tested {_ago(drill, now)}.", facts=facts)

    def _email(self, now: float) -> dict[str, Any]:
        with self.store.engine.connect() as c:
            failed = int(c.execute(select(func.count()).select_from(outbox).where(
                outbox.c.status == "failed", outbox.c.ts > now - 86400)).scalar() or 0)
            held = int(c.execute(select(func.count()).select_from(outbox).where(
                outbox.c.status == "held", outbox.c.ts > now - 7 * 86400)).scalar() or 0)
        facts = {"configured": self.mailer.configured, "failed_24h": failed, "held_7d": held}
        if not self.mailer.configured:
            return card("email", "Account email", DEGRADED, f"Email isn't set up: invitations, confirmations, "
                        f"password resets and these alerts are held in Admin -> Email ({held} this week).",
                        "Add INTERNPILOT_SMTP_* to /srv/internpilot/.env and redeploy (docs/BETA.md, Email).", facts=facts)
        if failed:
            return card("email", "Account email", DEGRADED, f"{failed} email{'s' if failed > 1 else ''} failed to "
                        "send in the last 24 hours.", "Check the SMTP settings; see Admin -> Email for the errors.",
                        facts=facts)
        return card("email", "Account email", HEALTHY, "Account emails are being sent.", facts=facts)

    def _isolation(self) -> dict[str, Any]:
        abi = self.cells.sandbox_abi
        facts = {"landlock_abi": abi, "private_displays": _displays_available()}
        if abi < 1:
            return card("isolation", "Account isolation", DEGRADED, "Agents run without their filesystem sandbox "
                        "(Landlock is unavailable here), so a compromised agent could read other accounts' folders.",
                        "Run on a Linux kernel with Landlock (5.13+), as the production server does.", facts=facts)
        return card("isolation", "Account isolation", HEALTHY, "Each agent and its browsers are confined to their "
                    "own folder and display; other accounts, the accounts database and other agents' memory are out "
                    "of reach.", facts=facts)

    # ------------------------------------------------------------ notifications
    def notify(self, rep: dict[str, Any]) -> list[dict[str, Any]]:
        """Email administrators about significant changes; returns the alerts raised this time."""
        now = time.time()
        last = json.loads(self.store.get_kv("health_last") or "{}")
        alerts = json.loads(self.store.get_kv("health_alerts") or "[]")
        raised = []
        for c in rep["cards"]:
            if c["key"] not in NOTIFY:
                continue
            prev = last.get(c["key"], {})
            bad = c["status"] in (DEGRADED, UNAVAILABLE)
            was_bad = prev.get("status") in (DEGRADED, UNAVAILABLE)
            changed = c["status"] != prev.get("status")
            again = bad and was_bad and not changed and now - prev.get("notified", 0) > 86400
            if (bad and (changed or again)) or (was_bad and c["status"] == HEALTHY):
                kind = "recovered" if not bad else ("still" if again else c["status"])
                raised.append({"ts": now, "key": c["key"], "label": c["label"], "status": c["status"], "kind": kind,
                               "summary": c["summary"], "action": c["action"]})
                last[c["key"]] = {"status": c["status"], "notified": now}
            elif changed:
                last[c["key"]] = {"status": c["status"], "notified": prev.get("notified", 0)}
        self.store.set_kv("health_last", json.dumps(last))
        if not raised:
            return []
        alerts = (alerts + raised)[-50:]
        self.store.set_kv("health_alerts", json.dumps(alerts))
        admins = self.store.all(select(users.c.email).where(users.c.role == "admin", users.c.status == "active"))
        word = {"recovered": "Recovered", "still": "Still a problem", DEGRADED: "Needs attention",
                UNAVAILABLE: "Not working"}
        subject = "InternPilot: " + "; ".join(f"{a['label']} {word[a['kind']].lower()}" for a in raised)[:120]
        body = "InternPilot's health check found changes:\n\n" + "\n\n".join(
            f"{word[a['kind']]}: {a['label']}\n{a['summary']}" + (f"\nWhat to do: {a['action']}" if a["action"] and
                                                                  a["kind"] != "recovered" else "")
            for a in raised) + "\n\nAdmin -> Health shows the details.\n"
        for a in admins:
            self.mailer.send(a["email"], subject, body, sensitive=False)
        return raised


def _displays_available() -> bool:
    from . import display

    return display.available()


class Monitor:
    """Recompute health every `every` seconds and notify on significant changes."""

    def __init__(self, health: Health, every: float = 300) -> None:
        self.health, self.every = health, every
        self._stop = threading.Event()
        self.last: dict[str, Any] | None = None
        self.on_tick: Any = None   # also run every pass (the daily Flight Report emails)

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="health").start()

    def stop(self) -> None:
        self._stop.set()

    def run_once(self) -> dict[str, Any]:
        rep = self.health.report()
        self.health.notify(rep)
        self.last = rep
        if self.on_tick is not None:
            try:
                self.on_tick()
            except Exception:  # noqa: BLE001
                log.exception("daily report emails")
        return rep

    def _loop(self) -> None:
        if self._stop.wait(90):  # let agents and the crawler start first
            return
        while True:
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 - monitoring must never take the gateway down
                log.exception("health check")
            if self._stop.wait(self.every):
                return
