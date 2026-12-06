"""Outreach tables: presets, recruiters (one row per person per company) and the one message each may get."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, insert, or_, select, update

from ..db import Database
from ..logos import company_key
from ..models import utcnow
from ..schema import outreach_contacts as C
from ..schema import outreach_messages as M
from ..schema import outreach_presets as P

# Guidance only: the writer personalizes every message from the facts, the recruiter and the role.
DEFAULT_PRESETS = [
    ("Applied, say hello", "linkedin_note",
     "I've already applied to this internship. Introduce me briefly, mention the role I applied for and one project "
     "that fits it, and ask if they'd be open to connecting. Friendly and low-key, no ask for a referral."),
    ("Interested, before applying", "linkedin_note",
     "I haven't applied yet. Say what kind of internship I'm looking for next summer and one thing I've built that "
     "fits this team, and ask whether they'd suggest a role I should apply to."),
    ("Follow-up after connecting", "linkedin_message",
     "We're connected now. Thank them for connecting, say a little more about one relevant project, and ask if "
     "they have a few minutes for a quick question about the internship process or what their team looks for."),
]
STATUSES = {"draft", "sent", "replied", "skipped"}


def _now() -> str:
    return utcnow().isoformat()


def contact_key(company: str, name: str) -> str:
    return f"{company_key(company)}|{re.sub(r'[^a-z]', '', name.lower())}"


class OutreachStore:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ presets
    def presets(self) -> list[dict[str, Any]]:
        rows = self.db._all(select(P).order_by(P.c.id))
        if not rows:
            now = _now()
            self.db._exec(insert(P), [dict(name=n, channel=ch, guidance=g, is_default=int(i == 0), created_at=now,
                                           updated_at=now) for i, (n, ch, g) in enumerate(DEFAULT_PRESETS)])
            rows = self.db._all(select(P).order_by(P.c.id))
        return rows

    def preset(self, pid: int | None) -> dict[str, Any] | None:
        rows = self.presets()
        if pid is None:
            return next((r for r in rows if r["is_default"]), rows[0] if rows else None)
        return next((r for r in rows if r["id"] == pid), None)

    def save_preset(self, pid: int | None, name: str, guidance: str, channel: str, is_default: bool) -> dict:
        now = _now()
        with self.db._tx() as conn:
            if is_default:
                conn.execute(update(P).values(is_default=0))
            vals: dict[str, Any] = dict(name=name, guidance=guidance, channel=channel, updated_at=now)
            if is_default:
                vals["is_default"] = 1
            if pid is None:
                pid = int(conn.execute(insert(P).values(**vals, created_at=now)).inserted_primary_key[0])  # type: ignore[index]
            else:
                conn.execute(update(P).where(P.c.id == pid).values(**vals))
        out = self.preset(pid)
        assert out is not None
        return out

    def delete_preset(self, pid: int) -> int:
        with self.db._tx() as conn:
            n = conn.execute(delete(P).where(P.c.id == pid)).rowcount
            if not conn.execute(select(func.count()).select_from(P).where(P.c.is_default == 1)).scalar():
                first = conn.execute(select(P.c.id).order_by(P.c.id).limit(1)).scalar()
                if first is not None:
                    conn.execute(update(P).where(P.c.id == first).values(is_default=1))
        return n

    # ------------------------------------------------------------------ contacts
    def upsert_contact(self, company: str, name: str, title: str, source: str, relevance: int, reason: str,
                       linkedin_url: str | None = None, email: str | None = None,
                       source_url: str | None = None) -> int:
        """One row per person per company. A person found again keeps their row; missing details are filled in."""
        key = contact_key(company, name)
        with self.db._tx() as conn:
            row = conn.execute(select(C).where(C.c.contact_key == key)).mappings().first()
            if row is None and linkedin_url:
                row = conn.execute(select(C).where(C.c.linkedin_url == linkedin_url)).mappings().first()
            if row is None:
                return int(conn.execute(insert(C).values(
                    contact_key=key, company=company, company_key=company_key(company), name=name, title=title,
                    linkedin_url=linkedin_url, email=email, source=source, source_url=source_url,
                    relevance=relevance, reason=reason, found_at=_now(), dismissed=0)).inserted_primary_key[0])  # type: ignore[index]
            vals: dict[str, Any] = {}
            if linkedin_url and not row["linkedin_url"]:
                vals["linkedin_url"] = linkedin_url
            if email and not row["email"]:
                vals["email"] = email
            if title and (source == "manual" or not row["title"]):
                vals.update(title=title, relevance=relevance, reason=reason)
            if source == "manual" and row["dismissed"]:
                vals["dismissed"] = 0
            if vals:
                conn.execute(update(C).where(C.c.id == row["id"]).values(**vals))
            return int(row["id"])

    def contact(self, cid: int) -> dict[str, Any] | None:
        rows = self.db._all(select(C).where(C.c.id == cid))
        return rows[0] if rows else None

    def dismiss(self, cid: int) -> None:
        with self.db._tx() as conn:
            conn.execute(update(C).where(C.c.id == cid).values(dismissed=1))
            conn.execute(delete(M).where(M.c.contact_id == cid, M.c.status == "draft", M.c.opened_at.is_(None)))

    def contacts(self, company: str | None = None, include_dismissed: bool = False) -> list[dict[str, Any]]:
        """Recruiters with their message (if any), most relevant first."""
        q = select(C, M.c.id.label("m_id"), M.c.channel, M.c.subject, M.c.body, M.c.status, M.c.preset_id,
                   M.c.job_id, M.c.edited, M.c.created_at.label("m_created"), M.c.updated_at.label("m_updated"),
                   M.c.opened_at, M.c.sent_at).select_from(C.outerjoin(M, M.c.contact_id == C.c.id))
        if company is not None:
            q = q.where(C.c.company_key == company_key(company))
        if not include_dismissed:
            q = q.where(C.c.dismissed == 0)
        return self.db._all(q.order_by(C.c.company, C.c.relevance.desc(), C.c.id))

    # ------------------------------------------------------------------ messages
    def message(self, mid: int) -> dict[str, Any] | None:
        rows = self.db._all(select(M).where(M.c.id == mid))
        return rows[0] if rows else None

    def message_for(self, cid: int) -> dict[str, Any] | None:
        rows = self.db._all(select(M).where(M.c.contact_id == cid))
        return rows[0] if rows else None

    def save_draft(self, cid: int, company: str, job_id: str | None, preset_id: int | None, channel: str,
                   subject: str | None, body: str) -> int:
        """Create the recruiter's message, or replace its text while it is still an unsent draft."""
        now = _now()
        with self.db._tx() as conn:
            row = conn.execute(select(M).where(M.c.contact_id == cid)).mappings().first()
            if row is None:
                return int(conn.execute(insert(M).values(
                    contact_id=cid, company=company, job_id=job_id, preset_id=preset_id, channel=channel,
                    subject=subject, body=body, status="draft", edited=0, created_at=now,
                    updated_at=now)).inserted_primary_key[0])  # type: ignore[index]
            if row["status"] != "draft":
                raise ValueError(f"this recruiter's message is already {row['status']}")
            conn.execute(update(M).where(M.c.id == row["id"]).values(
                job_id=job_id, preset_id=preset_id, channel=channel, subject=subject, body=body, edited=0,
                updated_at=now))
            return int(row["id"])

    def edit(self, mid: int, body: str, subject: str | None) -> None:
        self.db._exec(update(M).where(M.c.id == mid, M.c.status == "draft").values(
            body=body, subject=subject, edited=1, updated_at=_now()))

    def set_status(self, mid: int, status: str) -> None:
        vals: dict[str, Any] = {"status": status, "updated_at": _now()}
        if status == "sent":
            vals["sent_at"] = _now()
        if status == "draft":
            vals["sent_at"] = None
        self.db._exec(update(M).where(M.c.id == mid).values(**vals))

    def mark_opened(self, mid: int) -> None:
        self.db._exec(update(M).where(M.c.id == mid).values(opened_at=_now(), updated_at=_now()))

    def sent_today(self) -> int:
        """Messages sent, or opened to send, since local midnight: what the daily cap counts."""
        start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        since = start.astimezone(timezone.utc).isoformat()
        return int(self.db._all(select(func.count().label("n")).select_from(M).where(
            or_(M.c.sent_at >= since, M.c.opened_at >= since)))[0]["n"])

    def contacted_elsewhere(self, contact: dict[str, Any]) -> bool:
        """The same person (by LinkedIn profile or email) already got a message under another row."""
        conds = []
        if contact.get("linkedin_url"):
            conds.append(C.c.linkedin_url == contact["linkedin_url"])
        if contact.get("email"):
            conds.append(func.lower(C.c.email) == contact["email"].lower())
        if not conds:
            return False
        q = (select(func.count().label("n")).select_from(M.join(C, M.c.contact_id == C.c.id))
             .where(C.c.id != contact["id"], or_(*conds),
                    or_(M.c.status.in_(("sent", "replied")), M.c.opened_at.is_not(None))))
        return bool(self.db._all(q)[0]["n"])

    def history(self, days: int = 3650) -> list[dict[str, Any]]:
        since = (utcnow() - timedelta(days=days)).isoformat()
        q = (select(M, C.c.name, C.c.title, C.c.linkedin_url, C.c.email).select_from(M.join(C, M.c.contact_id == C.c.id))
             .where(M.c.status.in_(("sent", "replied", "skipped")), M.c.updated_at >= since)
             .order_by(M.c.updated_at.desc()))
        return self.db._all(q)

    def counts_by_company(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for r in self.contacts():
            d = out.setdefault(r["company_key"], {"contacts": 0, "drafts": 0, "sent": 0})
            d["contacts"] += 1
            if r["status"] == "draft":
                d["drafts"] += 1
            elif r["status"] in ("sent", "replied"):
                d["sent"] += 1
        return out
