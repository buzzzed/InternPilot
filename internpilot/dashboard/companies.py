"""Companies page: every employer InternPilot knows about, its open internships and how it's monitored.

An employer's identity (sources/employers.yaml) is separate from how its postings are read (an ATS board, an
official careers API) and from the result of the last read. Status says which applies, so an employer we can't read
is never shown as having zero openings:

  monitored         read directly from the employer's own board; has open internships
  verified_none     read successfully; lists no internships right now
  unavailable       the last reads failed (a temporary problem, postings are kept)
  pending           supported, not read yet (a new employer gets a full read on the next pass)
  unsupported       its careers site can't be read automatically (e.g. Workday bot protection): link only
  supplemental      known only from third-party lists, not verified against the employer
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from ..models import norm_company
from ..schema import employers, jobs
from ..sources import directory

STATUSES = ("monitored", "verified_none", "unavailable", "pending", "unsupported", "supplemental")
OPEN_EXCLUDED = ("expired", "duplicate")


def _employer_rows(db, catalog_db: str | None) -> list[dict[str, Any]]:  # noqa: ANN001
    """Sync state of every board: the shared catalog's when this account reads from it, else this database's."""
    E = employers.c
    cols = [E.name, E.ats, E.token, E.enabled, E.last_success_at, E.last_attempt_at, E.failures, E.internships,
            E.flag, E.tier, E.industry, E.domain]
    if catalog_db and Path(catalog_db).exists():
        from sqlalchemy import create_engine

        eng = create_engine(f"sqlite:///file:{catalog_db}?mode=ro&uri=true", connect_args={"uri": True})
        try:
            with eng.connect() as conn:
                return [dict(r._mapping) for r in conn.execute(select(*cols))]
        finally:
            eng.dispose()
    return db._all(select(*cols))


def _status(rows: list[dict[str, Any]], supported: bool, open_n: int, third_party_only: bool) -> str:
    live = [r for r in rows if r.get("enabled", 1)]
    if live:
        ok = [r for r in live if r.get("last_success_at")]
        failing = [r for r in live if (r.get("failures") or 0) > 0]
        if failing and len(failing) == len(live):
            return "unavailable"
        if not ok:
            return "pending"
        return "monitored" if (open_n or any((r.get("internships") or 0) > 0 for r in ok)) else "verified_none"
    if supported:
        return "pending"
    if open_n and third_party_only:
        return "supplemental"
    return "unsupported" if not open_n else "supplemental"


def companies_page(db, catalog_db: str | None = None, q: str = "", industry: str = "", status: str = "",  # noqa: ANN001
                   discipline: str = "", offset: int = 0, limit: int = 100) -> dict[str, Any]:
    J = jobs.c
    idx = directory.alias_index()
    counts: dict[str, dict[str, Any]] = {}
    for r in db._all(select(J.company, J.source, func.count().label("n"), func.max(J.discovered_at).label("newest"))
                     .where(J.status.not_in(OPEN_EXCLUDED), J.closed_at.is_(None))
                     .group_by(J.company, J.source)):
        key = norm_company(directory.canonical(r["company"], idx))
        c = counts.setdefault(key, {"name": directory.canonical(r["company"], idx), "n": 0, "sources": set(),
                                    "newest": None})
        c["n"] += r["n"]
        c["sources"].add((r["source"] or "").split(":")[0])
        c["newest"] = max(filter(None, [c["newest"], r["newest"]]), default=None)
    boards: dict[str, list[dict[str, Any]]] = {}
    for r in _employer_rows(db, catalog_db):
        boards.setdefault(norm_company(directory.canonical(r["name"] or r["token"], idx)), []).append(r)

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for e in directory.load():
        key = norm_company(e.name)
        seen.add(key)
        c = counts.get(key, {})
        rows = boards.get(key, [])
        last = max((r["last_success_at"] for r in rows if r.get("last_success_at")), default=None)
        out.append({"name": e.name, "domain": e.domain, "industry": e.industry, "disciplines": e.disciplines,
                    "tier": e.tier, "careers_url": e.careers_url, "university_url": e.university_url,
                    "platform": e.platform, "open": c.get("n", 0), "newest": c.get("newest"),
                    "status": _status(rows, bool(e.supported), c.get("n", 0), False),
                    "last_verified_at": last, "limitations": e.limitations})
    for key, rows in boards.items():          # boards added by people or found automatically, not in the YAML
        if key in seen:
            continue
        seen.add(key)
        c = counts.get(key, {})
        last = max((r["last_success_at"] for r in rows if r.get("last_success_at")), default=None)
        out.append({"name": rows[0]["name"] or rows[0]["token"], "domain": rows[0].get("domain") or "",
                    "industry": rows[0].get("industry") or "", "disciplines": [], "tier": rows[0].get("tier") or "",
                    "careers_url": "", "university_url": "", "platform": rows[0]["ats"], "open": c.get("n", 0),
                    "newest": c.get("newest"), "status": _status(rows, True, c.get("n", 0), False),
                    "last_verified_at": last, "limitations": ""})
    for key, c in counts.items():             # employers seen only through third-party lists
        if key in seen:
            continue
        third = c["sources"] <= {"community", "simplify", "github", "list"}
        out.append({"name": c["name"], "domain": "", "industry": "", "disciplines": [], "tier": "", "careers_url": "",
                    "university_url": "", "platform": "", "open": c["n"], "newest": c["newest"],
                    "status": "supplemental" if third else "monitored", "last_verified_at": None, "limitations": ""})

    facets = {"status": {s: sum(1 for x in out if x["status"] == s) for s in STATUSES},
              "industry": {}}
    for x in out:
        if x["industry"]:
            facets["industry"][x["industry"]] = facets["industry"].get(x["industry"], 0) + 1
    ql = q.strip().lower()
    if ql:
        out = [x for x in out if ql in x["name"].lower() or ql in (x["domain"] or "")]
    if industry:
        out = [x for x in out if (x["industry"] or "").lower() == industry.lower()]
    if status:
        out = [x for x in out if x["status"] == status]
    if discipline:
        out = [x for x in out if discipline in (x["disciplines"] or [])]
    out.sort(key=lambda x: (-x["open"], x["status"] != "monitored", x["name"].lower()))
    return {"total": len(out), "items": out[offset:offset + limit], "facets": facets,
            "as_of": datetime.now(timezone.utc).isoformat()}

