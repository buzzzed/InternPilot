"""InternPilot command line.

  python main.py --autonomous            discover, score and apply continuously + dashboard
  python main.py --once                  one discover/score/apply cycle, then exit
  python main.py --dashboard             dashboard only
  python main.py --demo                  synthetic end-to-end demo against simulated portals
  python main.py --apply JOB_ID [--live] apply to one job (dry run unless --live)
  python main.py --assist [JOB_ID]       fill + submit in a visible browser; you finish the CAPTCHA/emailed code
  python main.py --login URL             open a browser, sign in yourself, save the session
  python main.py --set-credential DOMAIN store a portal login in the OS keychain
  python main.py --import-json FILE      import postings from a JSON list
  python main.py --stop                  emergency stop a running agent
"""
from __future__ import annotations

import argparse
import getpass
import logging
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

from internpilot.config import Settings, load_settings
from internpilot.container import build


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def serve_dashboard(c, background: bool = True):
    from internpilot.dashboard.app import create_app

    cfg = uvicorn.Config(create_app(c), host=c.settings.dashboard_host, port=c.settings.dashboard_port,
                         log_level="warning")
    server = uvicorn.Server(cfg)
    if not background:
        server.run()
        return server
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)
    print(f"Dashboard: http://{c.settings.dashboard_host}:{c.settings.dashboard_port}")
    return server


def start_sim_portal() -> str:
    from sim_portal.app import app as sim_app

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(sim_app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)
    return f"http://127.0.0.1:{port}"


def demo_settings(base: str, data_dir: Path) -> Settings:
    from internpilot.pdfutil import write_minimal_pdf

    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy("profiles/example_profile.yaml", data_dir / "profile.yaml")
    write_minimal_pdf(data_dir / "resume.pdf", "Alex Rivera - synthetic resume")
    s = Settings(data_dir=str(data_dir), profile_path=str(data_dir / "profile.yaml"),
                 db_path=str(data_dir / "demo.db"))
    s.discovery.fixture_url = f"{base}/api/jobs"
    s.discovery.interval_minutes = 10
    s.application.resume_path = str(data_dir / "resume.pdf")
    s.application.auto_submit = True     # submissions only ever reach the local simulated portal
    s.application.dry_run = False
    s.application.min_seconds_between = 0
    s.llm.provider = "none"
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="InternPilot autonomous internship agent")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--autonomous", action="store_true")
    g.add_argument("--once", action="store_true")
    g.add_argument("--dashboard", action="store_true")
    g.add_argument("--demo", action="store_true")
    g.add_argument("--apply", metavar="JOB_ID")
    g.add_argument("--login", metavar="URL")
    g.add_argument("--set-credential", metavar="DOMAIN")
    g.add_argument("--import-json", metavar="FILE")
    g.add_argument("--stop", action="store_true")
    g.add_argument("--recheck", action="store_true",
                   help="re-apply eligibility rules to queued jobs and merge same-role postings (no applying)")
    ap.add_argument("--config", default=None)
    ap.add_argument("--dry-run", action="store_true", help="force dry run (never submit)")
    ap.add_argument("--live", action="store_true", help="with --apply: actually submit")
    g.add_argument("--assist", nargs="?", const="ALL", metavar="JOB_ID",
                   help="fill and submit in a visible browser; you finish the verification step "
                        "(no JOB_ID: every job waiting on a CAPTCHA or emailed code)")
    ap.add_argument("--no-dashboard", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.demo:
        base = start_sim_portal()
        data_dir = Path(tempfile.mkdtemp(prefix="internpilot-demo-"))
        s = demo_settings(base, data_dir)
        c = build(s)
        serve_dashboard(c)
        print(f"Simulated portals: {base}   (data: {data_dir})")
        out = c.supervisor.run_cycle()
        print("Cycle result:", out)
        if args.no_dashboard:
            return 0
        print("Demo finished one cycle. Dashboard stays up; Ctrl+C to exit.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return 0

    s = load_settings(args.config)
    if args.dry_run:
        s.forced["dry_run"] = True
    if args.no_llm:
        s.forced["llm_off"] = True
    s.apply_forced()

    if args.stop:
        s.stop_file.write_text("stop requested\n")
        print(f"Stop file written: {s.stop_file}")
        return 0

    if args.recheck:
        from internpilot.container import build

        c = build(s, llm=None)
        print(c.matching.recheck_queued())
        return 0

    if args.set_credential:
        user = input(f"Username/email for {args.set_credential}: ")
        pw = getpass.getpass("Password (stored in your OS keychain): ")
        from internpilot.browser import set_credential

        set_credential(args.set_credential, user, pw)
        print("Saved to keychain.")
        return 0

    if args.login:
        from internpilot.browser import BrowserManager

        bm = BrowserManager(s.storage_state_path, headless=False)
        ctx = bm.new_context()
        page = ctx.new_page()
        page.goto(args.login)
        input("Sign in in the browser window, then press Enter here to save the session… ")
        bm.save_state(ctx)
        bm.stop()
        print(f"Session saved to {s.storage_state_path}")
        return 0

    if not Path(s.profile_path).exists():
        print(f"No profile at {s.profile_path}. Copy profiles/example_profile.yaml there and edit it.")
        return 2

    c = build(s)

    if args.import_json:
        from internpilot.sources.other import JSONImportSource

        n = sum(1 for j in JSONImportSource(args.import_json).fetch() if c.discovery.ingest(j) == "new")
        print(f"Imported {n} new postings")
        c.matching.score_pending()
        return 0

    if args.assist:
        from internpilot.models import JobStatus

        ids = [args.assist] if args.assist != "ALL" else \
            [j.id for j in c.db.list_jobs(status=JobStatus.NEEDS_HUMAN.value, limit=100)]
        if not ids:
            print("Nothing is waiting on a verification step.")
        for jid in ids:
            job = c.db.get_job(jid)
            if not job:
                print(f"No job {jid}")
                continue
            print(f"\n▶ {job.company}: {job.title}\n  A browser window will open, fill the form and click Submit. Then YOU: enter the"
                  f" emailed code or solve the CAPTCHA (and submit again if asked). Waiting up to "
                  f"{s.application.human_wait_minutes} min…")
            c.human_session(jid)
            print("  →", c.db.get_job(jid).status.value)
        return 0

    if args.apply:
        job = c.db.get_job(args.apply)
        if not job:
            print("Unknown job id")
            return 2
        app = c.application.apply(job, submit=bool(args.live and not args.dry_run))
        print(app.status.value, app.error or app.confirmation or "", app.screenshots[-1:] if app.screenshots else "")
        c.browser.stop()
        return 0

    if args.dashboard:
        serve_dashboard(c, background=False)
        return 0

    if not args.no_dashboard:
        serve_dashboard(c)
    if args.once:
        print(c.supervisor.run_cycle())
        c.browser.stop()
        return 0
    if s.stop_file.exists():
        s.stop_file.unlink()
    c.supervisor.set_mode("running")
    try:
        c.supervisor.run_forever()
    except KeyboardInterrupt:
        print("Stopping…")
    finally:
        c.browser.stop()
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
