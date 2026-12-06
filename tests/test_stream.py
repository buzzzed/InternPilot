"""Phase 4: the live event stream (SSE) against a real uvicorn server, and the dashboard's effect on a running agent.

Covers: live delivery of log/transition/metrics events, Last-Event-ID resume (including events written while no
client was connected, and across a dashboard restart), gap detection, slow-client cut-off, redaction on the wire,
worker monitoring during a concurrent run, and emergency stop during a run."""
import asyncio
import json
import threading
import time
from collections import Counter

import httpx
import pytest
from conftest import LiveDashboard as Server
from conftest import authorize_queue

from internpilot.agents.discovery import build_sources
from internpilot.events import EventDispatcher, Redactor
from internpilot.models import JobStatus

pytestmark = pytest.mark.timeout(300)


@pytest.fixture
def server(container):
    s = Server(container)
    yield s
    s.stop()


def frames(resp: httpx.Response):
    """Parse an SSE response into (event, id, data) tuples. Comments (keep-alives) are skipped."""
    ev, eid, data = "message", "", []
    for line in resp.iter_lines():
        if line == "":
            if data:
                yield ev, eid, json.loads("\n".join(data))
            ev, eid, data = "message", "", []
        elif line.startswith(":"):
            continue
        else:
            k, _, v = line.partition(":")
            v = v[1:] if v.startswith(" ") else v
            if k == "event":
                ev = v
            elif k == "id":
                eid = v
            elif k == "data":
                data.append(v)


def read_until(it, pred, timeout: float = 8.0) -> list:
    got, end = [], time.time() + timeout
    for f in it:
        got.append(f)
        if pred(f):
            return got
        if time.time() > end:
            break
    raise AssertionError(f"condition not met; received {[(e, d.get('message') or d.get('to_state')) for e, _, d in got]}")


def test_stream_requires_a_session(server):
    raw = httpx.Client(base_url=server.base)
    assert raw.get("/api/stream").status_code == 401


def test_live_log_transition_and_metrics_events(container, server):
    c = container
    c.supervisor.run_cycle(apply=False)
    jid = c.db.list_jobs(status=["queued_auto", "queued_review"], limit=1)[0].id
    with server.client() as cl, cl.stream("GET", "/api/stream") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        it = frames(r)
        ev, _, hello = next(it)
        assert ev == "hello" and hello["resumed"] is False and hello["gap"] is False

        c.db.log("dashboard stream check", "test")
        got = read_until(it, lambda f: f[0] == "log" and f[2]["message"] == "dashboard stream check")
        assert got[-1][1], "every event carries an id for resuming"

        c.db.set_job_status(jid, JobStatus.SKIPPED, actor="user", reason="stream test")
        got = read_until(it, lambda f: f[0] == "transition" and f[2]["job_id"] == jid)
        t = got[-1][2]
        assert t["to_status"] == "skipped" and t["actor"] == "user"

        m = read_until(it, lambda f: f[0] == "metrics")[-1][2]
        assert m["subscribers"] >= 1 and "resources" in m and m["mode"] == "running"


def test_stream_is_redacted(container, server):
    with server.client() as cl, cl.stream("GET", "/api/stream") as r:
        it = frames(r)
        next(it)
        container.db.log("Typed alex.rivera@example.edu into the email field", "application",
                         data={"password": "hunter2", "note": "call 555-010-0199"})
        e = read_until(it, lambda f: f[0] == "log" and "email field" in f[2]["message"])[-1][2]
        wire = json.dumps(e)
        assert "alex.rivera@example.edu" not in wire and "hunter2" not in wire and "555-010-0199" not in wire


def test_reconnect_replays_events_missed_while_disconnected(container, server):
    c = container
    with server.client() as cl:
        with cl.stream("GET", "/api/stream") as r:
            it = frames(r)
            next(it)
            c.db.log("before disconnect", "test")
            last_id = read_until(it, lambda f: f[0] == "log" and f[2]["message"] == "before disconnect")[-1][1]
        # The tab is closed. Events keep happening; the dispatcher, with no clients, moves its cursor on.
        for i in range(3):
            c.db.log(f"while away {i}", "test")
        time.sleep(1.0)
        with cl.stream("GET", "/api/stream", headers={"Last-Event-ID": last_id}) as r:
            it = frames(r)
            ev, _, hello = next(it)
            assert ev == "hello" and hello["resumed"] is True and hello["gap"] is False
            got = read_until(it, lambda f: f[0] == "log" and f[2]["message"] == "while away 2")
            msgs = [d["message"] for e, _, d in got if e == "log"]
            assert msgs == ["while away 0", "while away 1", "while away 2"]  # in order, nothing repeated


def test_reconnect_after_dashboard_restart(container):
    c = container
    first = Server(c)
    with first.client() as cl, cl.stream("GET", "/api/stream") as r:
        it = frames(r)
        next(it)
        c.db.log("before restart", "test")
        last_id = read_until(it, lambda f: f[0] == "log" and f[2]["message"] == "before restart")[-1][1]
    first.stop()
    c.db.log("during restart", "test")
    second = Server(c)
    try:
        with second.client() as cl, cl.stream("GET", "/api/stream", params={"lastEventId": last_id}) as r:
            it = frames(r)
            assert next(it)[2]["resumed"] is True
            read_until(it, lambda f: f[0] == "log" and f[2]["message"] == "during restart")
    finally:
        second.stop()


def test_too_far_behind_reports_a_gap(container, server):
    for i in range(EventDispatcher.REPLAY_LIMIT + 20):
        container.db.log(f"bulk {i}", "test")
    with server.client() as cl, cl.stream("GET", "/api/stream", headers={"Last-Event-ID": "0.0"}) as r:
        ev, _, hello = next(frames(r))
        assert ev == "hello" and hello["gap"] is True and hello["resumed"] is False
    with server.client() as cl, cl.stream("GET", "/api/stream", headers={"Last-Event-ID": "garbage"}) as r:
        _, _, hello = next(frames(r))
        assert hello["resumed"] is False and hello["gap"] is False  # treated as a fresh connection


def test_slow_client_is_cut_off_not_buffered(db):
    async def run():
        d = EventDispatcher(db, Redactor(), poll_s=60, client_queue=5)
        await d.start()
        sub, _, _ = await d.subscribe(None)
        for i in range(40):
            db.log(f"burst {i}", "test")
        await d._poll()
        assert sub.lagging and sub.queue.qsize() == 1 and sub.queue.get_nowait() is None
        d.unsubscribe(sub)
        assert d.stats["dropped_clients"] == 1 and not d.subs
        assert len(d.buffer) == 40  # the stream itself kept every event for replay
        await d.stop()

    asyncio.run(run())


def _bench(c, base, n, workers):
    c.settings.discovery.fixture_url = f"{base}/api/jobs?bench={n}"
    c.settings.application.auto_submit = True
    c.settings.application.dry_run = False  # simulated portal only: the test server records "submissions"
    c.settings.application.workers = workers
    c.settings.application.per_domain_concurrency = workers
    c.settings.matching.auto_apply_threshold = 60
    c.discovery.sources = build_sources(c.settings)  # the benchmark feed instead of the 12 demo postings
    c.discovery.run()
    c.matching.score_pending()
    authorize_queue(c)  # Apply all with Auto Submit on
    jobs = c.db.list_jobs(status="queued_auto", limit=100)
    assert len(jobs) == n
    return jobs


def test_dashboard_connections_do_not_disturb_a_run_and_show_workers(container, server, reset_portal, submissions):
    c = container
    jobs = _bench(c, reset_portal, 10, workers=3)
    httpx.post(f"{reset_portal}/api/latency", params={"ms": 150})
    result: dict = {}
    t = threading.Thread(target=lambda: result.update(out=c.supervisor.apply_queue()))
    try:
        t.start()
        seen_busy, connects = 0, 0
        with server.client() as cl:
            while t.is_alive():
                # Open and drop stream connections the way tabs and refreshes would.
                with cl.stream("GET", "/api/stream") as r:
                    next(frames(r))
                    connects += 1
                w = cl.get("/api/monitor").json()["workers"]
                if w and w["running"]:
                    seen_busy = max(seen_busy, w["busy"])
                    assert w["busy"] <= 3 and all(n <= 3 for n in w["domains"].values())
                time.sleep(0.1)
        t.join()
    finally:
        httpx.post(f"{reset_portal}/api/latency", params={"ms": 0})
    assert connects >= 2 and seen_busy >= 1
    subs = submissions()
    statuses = Counter(c.db.get_job(j.id).status for j in jobs)
    assert result["out"].get("submitted") == len(subs) == statuses[JobStatus.SUBMITTED] >= len(jobs) // 2, result
    assert max(Counter(str(s) for s in subs).values()) == 1  # nothing submitted twice
    assert statuses[JobStatus.APPLYING] == 0 and statuses[JobStatus.SUBMIT_UNCERTAIN] == 0


def test_emergency_stop_during_a_run(container, server, reset_portal, submissions):
    c = container
    jobs = _bench(c, reset_portal, 12, workers=2)
    httpx.post(f"{reset_portal}/api/latency", params={"ms": 300})
    result: dict = {}
    t = threading.Thread(target=lambda: result.update(out=c.supervisor.apply_queue()))
    try:
        t.start()
        with server.client() as cl:
            for _ in range(400):  # wait until the pool is mid-run
                w = cl.get("/api/monitor").json()["workers"]
                if w and w["running"] and w["busy"]:
                    break
                time.sleep(0.05)
            assert cl.post("/api/control", json={"action": "emergency_stop"}).json()["mode"] == "stopped"
            at_stop = len(submissions())
            t.join(120)
            assert not t.is_alive()
            after = len(submissions())
            statuses = Counter(c.db.get_job(j.id).status for j in jobs)
            # Only applications already past their last halt check (at most one per worker) may finish.
            assert after - at_stop <= 2
            assert after < len(jobs)
            assert statuses[JobStatus.SUBMITTED] == after  # every portal submission is verified in the DB
            assert statuses[JobStatus.SUBMIT_UNCERTAIN] == 0 and statuses[JobStatus.APPLYING] == 0
            assert statuses[JobStatus.QUEUED_AUTO] >= len(jobs) - after - 2  # the rest went back to the queue
            assert c.supervisor.apply_queue() == {}  # still stopped: nothing new starts

            assert cl.post("/api/control", json={"action": "resume"}).json()["mode"] == "running"
            assert c.db.get_state("halt_inflight") != "1"
    finally:
        httpx.post(f"{reset_portal}/api/latency", params={"ms": 0})
