"""Copy every row from one InternPilot database to another, e.g. SQLite -> PostgreSQL.

    python scripts/copy_database.py data/internpilot.db postgresql+psycopg://me@localhost/internpilot

Both ends are brought to the latest schema first (the same migrations the app runs on start). The target must be
empty; nothing is ever deleted from either side. Prints per-table row counts for source and target and exits
non-zero if any differ.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select, text  # noqa: E402

from internpilot.db import Database  # noqa: E402
from internpilot.schema import metadata  # noqa: E402

BATCH = 500


def copy_database(src_path: str, dst_path: str) -> dict[str, tuple[int, int]]:
    src, dst = Database(src_path), Database(dst_path)
    with dst.engine.connect() as c:
        busy = [t.name for t in metadata.sorted_tables if c.execute(select(func.count()).select_from(t)).scalar()]
    if busy:
        raise SystemExit(f"target is not empty ({', '.join(busy)}); refusing to copy")
    out = {}
    with src.engine.connect() as s, dst.engine.begin() as d:
        for t in metadata.sorted_tables:
            rows = [dict(r._mapping) for r in s.execute(select(t))]
            for i in range(0, len(rows), BATCH):
                d.execute(t.insert(), rows[i:i + BATCH])
            if dst.dialect == "postgresql" and "id" in t.c and t.c.id.autoincrement is True:
                d.execute(text(f"SELECT setval(pg_get_serial_sequence('{t.name}', 'id'), "
                               f"COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {t.name}"))
    with src.engine.connect() as s, dst.engine.connect() as d:
        for t in metadata.sorted_tables:
            n = lambda c, t=t: c.execute(select(func.count()).select_from(t)).scalar()  # noqa: E731
            out[t.name] = (n(s), n(d))
    src.close()
    dst.close()
    return out


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    counts = copy_database(sys.argv[1], sys.argv[2])
    for name, (a, b) in counts.items():
        print(f"{name:20s} {a:7d} -> {b:7d}{'' if a == b else '  MISMATCH'}")
    sys.exit(0 if all(a == b for a, b in counts.values()) else 1)
