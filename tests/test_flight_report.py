"""Daily Flight Report: counts what happened in the window from the database, labels the time-saved estimate,
and suggests next actions only for things that exist."""
import pytest
from conftest import dashboard_client

from internpilot.dashboard.flight_report import MANUAL_MINUTES_PER_APPLICATION, flight_report

pytestmark = pytest.mark.timeout(180)


def test_flight_report_after_a_discovery_cycle(container):
    container.supervisor.run_cycle(apply=False)  # discover + score the simulated postings, nothing applied
    r = flight_report(container.db, 24)
    assert r["discovered"] > 0
    assert 0 <= r["qualified"] <= r["discovered"]
    assert all(m["score"] >= 60 for m in r["top_matches"]) and len(r["top_matches"]) <= 5
    assert r["submitted"] == 0 and r["time_saved_minutes"] == 0
    assert str(MANUAL_MINUTES_PER_APPLICATION) in r["time_saved_basis"] and "estimate" in r["time_saved_basis"]
    labels = " ".join(a["label"] for a in r["next_actions"])
    assert "Reply to interview" not in labels  # no such email exists


def test_flight_report_window_is_bounded_and_served(container):
    assert flight_report(container.db, 0)["hours"] == 1
    assert flight_report(container.db, 10_000)["hours"] == 24 * 31
    api = dashboard_client(container)
    body = api.get("/api/flight-report?hours=168").json()
    assert body["hours"] == 168 and "next_actions" in body
