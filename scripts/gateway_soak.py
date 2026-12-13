"""Multi-user soak of the real gateway: real agents for synthetic students, concurrent visits, crashes, restarts.

    python scripts/gateway_soak.py --users 4 --max-running 2 [--catalog PATH] [--minutes 3] [--label NAME]

What it does, all in a throwaway folder with synthetic accounts (profiles/benchmark/*, one discipline each):

1. Starts the gateway on a loopback port (no listing crawler: with --catalog, a copy of a public listing catalog is
   used instead, so agents copy and score real public listings without contacting any employer).
2. Every student visits at once (signed in, through the gateway's proxy). Measures cold-start and warm latency,
   how many visits had to wait for a free agent slot, and that nobody ever saw another account's data.
3. Kills one running agent with SIGKILL (a crash or an OOM kill) and measures recovery on the next visit.
4. Restarts the gateway itself and checks that sessions and agents come back.
5. Samples memory of every agent's process tree throughout, and reports the gateway's own health page.

Writes docs/benchmarks/gateway-soak-<label>.json. Never submits anything: every account is in dry run and no
application is queued. Network access is not needed (and in the container, --network none is recommended).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import socket
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psutil
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

KEY = "soak-" + "k" * 43
PW = "a long synthetic soak password"
DISCIPLINES = ["mechanical", "electrical", "civil", "biomedical", "chemical", "computer", "aerospace", "industrial",
               "materials", "environmental", "nuclear", "manufacturing"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Gateway:
    def __init__(self, root: Path, port: int) -> None:
        import uvicorn

        from internpilot.gateway.server import create_app

        self.app = create_app(root, KEY, "", start_background=False)
        self.app.state.cells.start_background(catalog=False)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="warning",
                                                    lifespan="on"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 30
        while not self.server.started and time.time() < deadline:
            time.sleep(0.1)
        self.base = f"http://127.0.0.1:{port}"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(120)


def make_accounts(gw: Gateway, n: int) -> list[dict]:
    from sqlalchemy import update

    from internpilot.dashboard.auth import totp_code
    from internpilot.gateway import crypto
    from internpilot.gateway.store import users

    store = gw.app.state.store
    store.set_kv("setup_token_hash", crypto.token_hash("soak-setup"))
    admin = httpx.Client(base_url=gw.base, timeout=120)
    admin.post("/gw/setup", json={"token": "soak-setup", "email": "owner@example.test", "password": PW,
                                  "name": "Owner"}).raise_for_status()
    secret = admin.post("/gw/account/mfa/begin", json={"password": PW}).json()["secret"]
    admin.post("/gw/account/mfa/enable", json={"code": totp_code(secret, int(time.time()) // 30)}).raise_for_status()
    out = []
    for i in range(n):
        disc = DISCIPLINES[i % len(DISCIPLINES)]
        inv = admin.post("/gw/admin/invitations", json={}).json()
        c = httpx.Client(base_url=gw.base, timeout=180)
        email = f"student{i}@example.test"
        c.post("/gw/register", json={"invite": inv["token"], "email": email, "password": PW, "name": f"S{i}",
                                     "accept_terms": True}).raise_for_status()
        uid = c.get("/gw/me").json()["user"]["id"]
        with store.tx() as conn:  # the soak skips the emailed confirmation link
            conn.execute(update(users).where(users.c.id == uid).values(email_verified=1))
        folder = gw.app.state.cells.provision(uid)
        prof = yaml.safe_load((ROOT / "profiles" / "benchmark" / f"{disc}.yaml").read_text())
        prof["personal"]["email"] = email
        (folder / "profile.yaml").write_text(yaml.safe_dump(prof, sort_keys=False))
        out.append({"uid": uid, "email": email, "discipline": disc, "client": c})
    admin.close()
    return out


def visit(acct: dict, path: str = "/api/profile", deadline_s: float = 240) -> dict:
    """Keep trying like a patient person would (the page retries on 503 'busy')."""
    start = time.time()
    waits = 0
    while True:
        t = time.time()
        try:
            r = acct["client"].get(path)
        except httpx.HTTPError as e:
            r = None
            err = type(e).__name__
        if r is not None and r.status_code == 200:
            leak = any(o != acct["email"] and o in r.text for o in acct.get("others", []))
            return {"ok": True, "total_s": round(time.time() - start, 2), "last_s": round(time.time() - t, 2),
                    "waited": waits, "leak": leak}
        waits += 1
        if time.time() - start > deadline_s:
            return {"ok": False, "total_s": round(time.time() - start, 2), "waited": waits,
                    "status": r.status_code if r is not None else err}
        time.sleep(2)


class Sampler(threading.Thread):
    def __init__(self, cells) -> None:  # noqa: ANN001
        super().__init__(daemon=True)
        self.cells, self.samples, self.stop_ev = cells, [], threading.Event()

    def run(self) -> None:
        from internpilot.gateway.cells import _rss_mb, memory_headroom_mb

        me = psutil.Process()
        while not self.stop_ev.wait(2):
            per = {c.user_id[:6]: _rss_mb(c.proc.pid) for c in list(self.cells.cells.values()) if c.proc.poll() is None}
            self.samples.append({"t": time.time(), "agents": per, "total_agents_mb": round(sum(per.values()), 1),
                                 "gateway_mb": round(me.memory_info().rss / 1_048_576, 1),
                                 "headroom_mb": memory_headroom_mb()})


def sandbox_of(pid: int) -> str:
    """The agent's sandbox mode. On Linux the launcher stays as its supervisor, so the agent is the launcher's child."""
    try:
        p = psutil.Process(pid)
        for q in [*p.children(), p]:
            mode = q.environ().get("INTERNPILOT_SANDBOX")
            if mode:
                return mode
        return "?"
    except psutil.Error:
        return "unreadable"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=4)
    ap.add_argument("--max-running", type=int, default=2)
    ap.add_argument("--catalog", help="a copy of a public listing catalog (data/catalog/internpilot.db)")
    ap.add_argument("--minutes", type=float, default=2.0, help="how long to let agents copy and score listings")
    ap.add_argument("--label", default=platform.system().lower())
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="gwsoak-"))
    root = tmp / "d"
    root.mkdir()
    if a.catalog:
        (root / "catalog").mkdir()
        shutil.copy(a.catalog, root / "catalog" / "internpilot.db")
    os.environ.pop("ANTHROPIC_API_KEY", None)  # no paid calls in a soak
    report: dict = {"label": a.label, "platform": platform.platform(), "users": a.users,
                    "max_running": a.max_running, "started": time.time()}
    gw = Gateway(root, free_port())
    gw.app.state.store.set_setting("max_running_agents", a.max_running)
    cells = gw.app.state.cells
    report["landlock_abi"] = cells.sandbox_abi
    sampler = Sampler(cells)
    sampler.start()
    accts = make_accounts(gw, a.users)
    for x in accts:
        x["others"] = [y["email"] for y in accts if y is not x]
    try:
        # 1. everyone at once
        with ThreadPoolExecutor(len(accts)) as pool:
            cold = list(pool.map(visit, accts))
        report["concurrent_cold"] = {"ok": sum(r["ok"] for r in cold), "of": len(cold),
                                     "seconds_p50": statistics.median(r["total_s"] for r in cold),
                                     "seconds_max": max(r["total_s"] for r in cold),
                                     "visits_that_waited": sum(1 for r in cold if r["waited"]),
                                     "cross_account_leaks": sum(r.get("leak", False) for r in cold)}
        running = list(cells.cells.values())
        report["sandbox"] = sorted({sandbox_of(c.proc.pid) for c in running})
        warm = [visit(next(x for x in accts if x["uid"] == c.user_id)) for c in running]
        report["warm_seconds_max"] = max((r["last_s"] for r in warm), default=None)
        # Isolation through the gateway: asking for another account's data by id returns only your own.
        x, y = accts[0], accts[1]
        r = x["client"].get("/api/profile", params={"user_id": y["uid"]})
        report["cross_account_request_leaks"] = y["email"] in r.text

        # 2. let the running agents copy and score listings
        time.sleep(a.minutes * 60)
        disc = {}
        for c in list(cells.cells.values()):
            acct = next(x for x in accts if x["uid"] == c.user_id)
            db = cells.folder(c.user_id) / "internpilot.db"
            import sqlite3
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                n, scored = con.execute("SELECT COUNT(*), COUNT(score) FROM jobs").fetchone()
                top = [t for (t,) in con.execute("SELECT title FROM jobs WHERE score IS NOT NULL "
                                                 "ORDER BY score DESC LIMIT 5")]
            finally:
                con.close()
            disc[acct["discipline"]] = {"listings": n, "scored": scored, "top": top}
        report["discovery_by_discipline"] = disc

        # 3. crash one agent (as the OOM killer would) and come back
        victim = next(iter(cells.cells.values()))
        acct = next(x for x in accts if x["uid"] == victim.user_id)
        os.killpg(victim.proc.pid, signal.SIGKILL)
        time.sleep(1)
        rec = visit(acct)
        report["crash_recovery"] = {**rec, "recorded": [e["detail"] for e in cells.events if e["kind"] == "crashed"]}

        # 4. restart the gateway itself (deploy, container restart)
        t = time.time()
        port = int(gw.base.rsplit(":", 1)[1])
        gw.stop()
        report["gateway_stop_seconds"] = round(time.time() - t, 1)
        left = [p for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] and
                any(str(root) in part for part in p.info["cmdline"])]
        report["processes_left_after_stop"] = len(left)
        sampler.stop_ev.set()
        gw = Gateway(root, port)
        cells = gw.app.state.cells
        sampler = Sampler(cells)
        sampler.start()
        after = visit(accts[0])
        report["after_gateway_restart"] = after
        rep = gw.app.state.health.report()
        report["health"] = {c["key"]: c["status"] for c in rep["cards"]}
    finally:
        sampler.stop_ev.set()
        gw.stop()
        for x in accts:
            x["client"].close()
    samples = sampler.samples
    per_agent = [v for s in samples for v in s["agents"].values() if v]
    report["memory"] = {"agent_mb_p50": statistics.median(per_agent) if per_agent else None,
                        "agent_mb_max": max(per_agent, default=None),
                        "all_agents_mb_max": max((s["total_agents_mb"] for s in samples), default=None),
                        "gateway_mb_max": max((s["gateway_mb"] for s in samples), default=None),
                        "headroom_mb_min": min((s["headroom_mb"] for s in samples if s["headroom_mb"] is not None),
                                               default=None)}
    report["events"] = [{k: e[k] for k in ("kind", "detail")} for e in cells.events][-30:]
    report["seconds"] = round(time.time() - report["started"], 1)
    out = ROOT / "docs" / "benchmarks" / f"gateway-soak-{a.label}.json"
    try:
        out.write_text(json.dumps(report, indent=2))
    except OSError:
        out = tmp / "report.json"
        out.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k not in ("events",)}, indent=2))
    print("written to", out)
    if not a.keep:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = (report["concurrent_cold"]["ok"] == a.users and not report["concurrent_cold"]["cross_account_leaks"]
          and not report["cross_account_request_leaks"] and report["crash_recovery"]["ok"]
          and report["after_gateway_restart"]["ok"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
