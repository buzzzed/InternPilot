"""Live discovery audit: for each employer, what its own source lists now vs what the catalog holds.

    python scripts/audit_discovery.py --catalog data/catalog/internpilot.db [--live] [names...]

Without --live: directory status and catalog counts only (no network). With --live: each supported source is read
once (the same readers and pacing as discovery; Workday and other unsupported sites are never contacted) and its
internship ids are compared with the catalog's open postings for that employer: recall = found / listed.
"""
from __future__ import annotations

import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from internpilot.classify import CANDIDATE, LISTED_KINDS, classify  # noqa: E402
from internpilot.models import norm_company  # noqa: E402
from internpilot.sources import directory  # noqa: E402

DEFAULT = ["SpaceX", "Microsoft", "NVIDIA", "Apple", "Google", "Amazon", "Meta", "Tesla", "AMD", "Intel",
           "Caterpillar", "Boeing", "Siemens", "ABB", "AECOM", "Kimley-Horn", "Dow", "Medtronic", "Toyota",
           "GE Vernova", "ExxonMobil", "Lockheed Martin"]


def catalog_open(db: str, emp) -> dict[str, str]:  # noqa: ANN001
    """external_id -> title of the catalog's open internship postings for this employer (by name or alias)."""
    names = {norm_company(n) for n in [emp.name, *emp.aliases]}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT company, external_id, title, kind FROM jobs WHERE status NOT IN "
                           "('expired', 'duplicate') AND closed_at IS NULL").fetchall()
    finally:
        con.close()
    return {str(ext or t): t for c, ext, t, k in rows
            if norm_company(c) in names and (k is None or k in LISTED_KINDS)}


async def live_ids(emp) -> tuple[dict[str, str], str]:  # noqa: ANN001
    import httpx

    from internpilot.sources import policy
    from internpilot.sources.ats_api import READERS, UA, Board

    out: dict[str, str] = {}
    notes = []
    async with httpx.AsyncClient(timeout=40, headers=UA, follow_redirects=True,
                                 event_hooks=policy.ASYNC_HOOKS) as client:
        for s in emp.supported:
            reader = READERS.get(s.ats)
            if reader is None:
                notes.append(f"{s.ats}: no reader")
                continue
            board = Board(ats=s.ats, token=s.token, name=emp.name)
            try:
                res = await reader(client, board, CANDIDATE, {})
            except Exception as e:  # noqa: BLE001 - report and go on
                notes.append(f"{s.ats}: {type(e).__name__}: {e}"[:120])
                continue
            for j in res.jobs:
                if classify(j.title, j.description).kind in LISTED_KINDS:
                    out[str(j.external_id or j.title)] = j.title
            if res.partial:
                notes.append(f"{s.ats}: partial read")
    return out, "; ".join(notes)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=str(ROOT / "data" / "catalog" / "internpilot.db"))
    ap.add_argument("--live", action="store_true")
    ap.add_argument("names", nargs="*")
    a = ap.parse_args()
    print(f"{'employer':18} {'status':28} {'catalog':>8} {'source':>7} {'recall':>7}  notes")
    for name in a.names or DEFAULT:
        found = directory.find(name)
        if not found:
            print(f"{name:18} {'not in directory':28}")
            continue
        emp = found[0]
        have = catalog_open(a.catalog, emp) if Path(a.catalog).exists() else {}
        status = "readable: " + emp.platform if emp.supported else "unsupported"
        src, notes, recall = "", emp.limitations[:60] if not emp.supported else "", ""
        if a.live and emp.supported:
            ids, notes = asyncio.run(live_ids(emp))
            src = str(len(ids))
            if ids:
                recall = f"{len(set(ids) & set(have)) / len(ids):.0%}"
        print(f"{emp.name[:18]:18} {status[:28]:28} {len(have):>8} {src:>7} {recall:>7}  {notes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
