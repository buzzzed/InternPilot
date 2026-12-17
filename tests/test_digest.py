"""Daily Flight Report emails: opt-in, once a day, only fresh reports, agent values cleaned, nothing without SMTP."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest
from test_gateway import KEY, invite, make_admin, register

from internpilot.gateway import digest
from internpilot.gateway.cells import _ro_db
from internpilot.gateway.server import create_app


@pytest.fixture()
def beta(tmp_path):
    app = create_app(tmp_path, KEY, "https://testserver", start_background=False)
    admin, _ = make_admin(app)
    person = register(app, invite(admin)["token"], "student@example.org")
    uid = person.get("/gw/me").json()["user"]["id"]
    return app, person, uid


def _report(app, uid, at, **over):
    db = app.state.cells.folder(uid) / "internpilot.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)")
    r = {"at": int(at), "discovered": 12, "qualified": 4, "submitted": 3, "prepared": 1, "failed": 0, "uncertain": 1,
         "needs_review": 2, "recruiters_found": 1, "time_saved_minutes": 80, "responses": {"interview": 1},
         "top": [{"company": "Acme", "title": "Firmware Intern", "score": 91.2}], **over}
    con.execute("INSERT OR REPLACE INTO state VALUES ('flight_report_daily', ?)", (json.dumps(r),))
    con.commit()
    con.close()


class FakeMailer:
    configured = True

    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, sensitive=True):
        self.sent.append((to, subject, body))
        return True


def test_opt_in_once_a_day_and_only_fresh(beta):
    app, person, uid = beta
    store, cells = app.state.store, app.state.cells
    noon = datetime(2026, 12, 17, 14, tzinfo=timezone.utc).timestamp()
    mail = FakeMailer()
    _report(app, uid, noon - 3600)
    assert digest.send_due(store, cells, mail, _ro_db, "https://x", noon) == 0          # not turned on
    r = person.put("/gw/me/notifications", json={"flight_report": True})
    assert r.status_code == 200 and r.json()["flight_report"] is True
    assert digest.send_due(store, cells, mail, _ro_db, "https://x", noon - 4 * 3600) == 0   # before 13:00 UTC
    assert digest.send_due(store, cells, mail, _ro_db, "https://x", noon) == 1
    to, subject, body = mail.sent[0]
    assert to == "student@example.org" and subject == "Flight report: 3 submitted, 12 new, 2 need you"
    assert "Firmware Intern at Acme (91)" in body and "an estimate" in body and "Turn it off" in body
    assert digest.send_due(store, cells, mail, _ro_db, "https://x", noon + 600) == 0    # once a day
    _report(app, uid, noon - 40 * 3600)                                                  # agent hasn't run
    assert digest.send_due(store, cells, mail, _ro_db, "https://x", noon + 86400) == 0
    person.put("/gw/me/notifications", json={"flight_report": False})
    assert person.get("/gw/me/notifications").json()["flight_report"] is False


def test_agent_values_are_cleaned_and_nothing_without_smtp(beta):
    app, person, uid = beta
    store, cells = app.state.store, app.state.cells
    person.put("/gw/me/notifications", json={"flight_report": True})
    now = datetime(2026, 12, 18, 15, tzinfo=timezone.utc).timestamp()
    _report(app, uid, now, submitted="lots", discovered=-5, top=[{"company": "A\nB" * 200, "title": 7}],
            responses={"interview": "x", "rejection": 2})
    r = digest.read(cells.folder(uid) / "internpilot.db", _ro_db)
    assert r["submitted"] == 0 and r["discovered"] == 0 and r["responses"] == {"rejection": 2}
    assert len(r["top"][0]["company"]) <= 80 and "\n" not in r["top"][0]["company"]
    off = FakeMailer()
    off.configured = False
    assert digest.send_due(store, cells, off, _ro_db, "https://x", now) == 0 and not off.sent
    assert person.get("/gw/me/notifications").json()["email_ready"] in (True, False)


def test_agent_snapshots_its_report(container):
    sup = container.supervisor
    sup.snapshot_report(time.time())
    raw = json.loads(container.db.get_state("flight_report_daily"))
    assert {"discovered", "submitted", "top", "at"} <= raw.keys()
    before = container.db.get_state("flight_report_daily_at")
    sup.snapshot_report(time.time() + 60)                      # within 6 hours: not recomputed
    assert container.db.get_state("flight_report_daily_at") == before
