"""The Daily Flight Report by email, for people who turn it on (Account > Notifications).

Agents never hold mail credentials, and the gateway never runs an agent's code or writes its database. Each agent
saves its last 24 hours as plain numbers in `state.flight_report_daily` (agents/supervisor.py, `snapshot_report`);
here the gateway reads only that row, read-only, checks every value's type, and sends one email a day after
SEND_HOUR_UTC. A report older than 30 hours is not sent (the agent hasn't run), and nothing is sent while email
isn't set up on the server.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from .store import users

log = logging.getLogger(__name__)

SEND_HOUR_UTC = 13          # about 8 a.m. Eastern
MAX_AGE_S = 30 * 3600
_NUM = ("discovered", "qualified", "submitted", "prepared", "failed", "uncertain", "needs_review",
        "recruiters_found", "time_saved_minutes")


def enabled(store: Any, user_id: str) -> bool:
    return store.get_kv(f"digest:{user_id}") == "on"


def set_enabled(store: Any, user_id: str, on: bool) -> None:
    store.set_kv(f"digest:{user_id}", "on" if on else None)


def _clean(raw: str | None) -> dict[str, Any] | None:
    """The agent's row, reduced to bounded numbers and short strings (it is the agent's data, not trusted)."""
    try:
        d = json.loads(raw or "")
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("at"), int):
        return None
    out: dict[str, Any] = {"at": d["at"]}
    for k in _NUM:
        v = d.get(k)
        out[k] = int(v) if isinstance(v, int | float) and 0 <= v < 1e7 else 0
    resp_raw = d.get("responses")
    resp: dict[str, Any] = resp_raw if isinstance(resp_raw, dict) else {}
    out["responses"] = {str(k)[:30]: int(v) for k, v in list(resp.items())[:8]
                        if isinstance(v, int) and 0 <= v < 1e6}
    top_raw = d.get("top")
    top: list[Any] = top_raw if isinstance(top_raw, list) else []
    out["top"] = [{"company": " ".join(str(t.get("company", "")).split())[:80],
                   "title": " ".join(str(t.get("title", "")).split())[:120],
                   "score": t.get("score") if isinstance(t.get("score"), int | float) else None}
                  for t in top[:3] if isinstance(t, dict)]
    return out


def read(db_path: Any, ro: Any) -> dict[str, Any] | None:
    try:
        con = ro(db_path)
        try:
            row = con.execute("SELECT value FROM state WHERE key = 'flight_report_daily'").fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return _clean(row[0] if row else None)


def compose(r: dict[str, Any], url: str) -> tuple[str, str]:
    replies = sum(r["responses"].values())
    subject = (f"Flight report: {r['submitted']} submitted, {r['discovered']} new"
               + (f", {r['needs_review']} need you" if r["needs_review"] else ""))
    lines = ["Your last 24 hours on InternPilot", "",
             f"New internships found: {r['discovered']} ({r['qualified']} good matches)",
             f"Applications submitted: {r['submitted']}",
             f"Filled and waiting for you to send: {r['prepared']}",
             f"Need you: {r['needs_review']}" + (f" ({r['uncertain']} to confirm)" if r["uncertain"] else ""),
             f"Employer replies: {replies}", f"Recruiters found: {r['recruiters_found']}"]
    if r["time_saved_minutes"]:
        lines.append(f"Time saved: about {round(r['time_saved_minutes'] / 60, 1)} hours (an estimate)")
    if r["top"]:
        lines += ["", "Best new matches:"]
        lines += [f"- {t['title']} at {t['company']}" + (f" ({round(t['score'])})" if t["score"] is not None else "")
                  for t in r["top"]]
    lines += ["", f"Open InternPilot: {url}", "",
              "You get this because you turned on the daily report. Turn it off in Account > Notifications."]
    return subject, "\n".join(lines)


def send_due(store: Any, cells: Any, mailer: Any, ro: Any, url: str, now: float | None = None) -> int:
    """Send today's report to everyone who asked and hasn't had it. Returns how many were sent."""
    now = now or time.time()
    when = datetime.fromtimestamp(now, timezone.utc)
    if when.hour < SEND_HOUR_UTC or not mailer.configured:
        return 0
    today, sent = when.date().isoformat(), 0
    for u in store.all(select(users).where(users.c.status == "active")):
        if not enabled(store, u["id"]) or store.get_kv(f"digest_sent:{u['id']}") == today:
            continue
        db = cells.folder(u["id"]) / "internpilot.db"
        r = read(db, ro) if db.exists() else None
        if r is None or now - r["at"] > MAX_AGE_S:
            continue
        subject, body = compose(r, url)
        store.set_kv(f"digest_sent:{u['id']}", today)   # before sending: a crash never sends twice
        if mailer.send(u["email"], subject, body, sensitive=False):
            sent += 1
    return sent
