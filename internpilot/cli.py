"""InternPilot command line: ``python -m internpilot <command>`` (or ``./run.sh``, which also sets things up).

  start                 the whole system: agent (continuous) + dashboard; builds the dashboard if needed  [default]
  run --once            one discover/score/apply cycle, then exit
  discover              discover and score only; never applies
  dashboard             the dashboard only (the agent can run in another process)
  status                mode, heartbeat, dry-run flag and job counts
  pause | resume        pause or resume a running agent (takes effect within ~2 s)
  stop                  emergency stop: in-flight applications abort before their next step; the process stays up
  shutdown              ask a running agent process to exit
  doctor                check the environment (Python, browser, dashboard build, database, profile, LLM key)
  demo                  synthetic end-to-end demo against simulated portals (no personal data, no real sites)
  apply JOB_ID [--live] fill one application (dry run unless --live)
  assist [JOB_ID]       fill + submit in a visible browser; you finish the CAPTCHA/emailed code
  login URL             open a browser, sign in yourself, save the session
  set-credential DOMAIN store a portal login in the OS keychain
  import-json FILE      import postings from a JSON list
  recheck               re-apply eligibility rules to queued jobs (no applying)

The pre-v2 flag style (``python main.py --autonomous``, ``--once``, ``--demo`` ...) still works.
Real submissions stay off unless config.yaml sets ``application.dry_run: false``; ``--dry-run`` forces them off.
"""
from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import uvicorn

from .config import Settings, load_settings
from .container import build
from .logjson import set_redactor, setup_logging

log = logging.getLogger("internpilot.cli")
ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DIST = Path(__file__).parent / "dashboard" / "static" / "dist"


# ------------------------------------------------------------------ helpers
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def serve_dashboard(c: Any, background: bool = True) -> uvicorn.Server:
    from .dashboard.app import create_app

    # Behind the multi-user gateway, X-Forwarded-For must never decide who the client is: only the gateway (on
    # loopback, with its per-start secret) talks to this process.
    behind_gateway = bool(os.environ.get("INTERNPILOT_GATEWAY_SECRET"))
    cfg = uvicorn.Config(create_app(c), host=c.settings.dashboard_host, port=c.settings.dashboard_port,
                         log_level="warning", log_config=None, proxy_headers=not behind_gateway)
    server = uvicorn.Server(cfg)
    if not background:
        print(f"Dashboard: http://{c.settings.dashboard_host}:{c.settings.dashboard_port}", flush=True)
        server.run()
        return server
    threading.Thread(target=server.run, name="dashboard", daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    print(f"Dashboard: http://{c.settings.dashboard_host}:{c.settings.dashboard_port}", flush=True)
    return server


def start_sim_portal() -> str:
    from sim_portal.app import app as sim_app

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(sim_app, host="127.0.0.1", port=port, log_level="warning", log_config=None))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}"


def demo_settings(base: str, data_dir: Path) -> Settings:
    from .pdfutil import write_minimal_pdf

    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "profiles" / "example_profile.yaml", data_dir / "profile.yaml")
    write_minimal_pdf(data_dir / "resume.pdf", "Alex Rivera - synthetic resume")
    s = Settings(data_dir=str(data_dir), profile_path=str(data_dir / "profile.yaml"),
                 db_path=str(data_dir / "demo.db"))
    s.discovery.fixture_url = f"{base}/api/jobs"
    s.discovery.interval_minutes = 10
    s.discovery.directory = False        # the demo reads only the simulated portal, never real employers
    s.discovery.community = False
    s.application.resume_path = str(data_dir / "resume.pdf")
    s.application.auto_submit = True     # submissions only ever reach the local simulated portal
    s.application.dry_run = False
    s.application.min_seconds_between = 0
    s.application.per_host_start_seconds = 0   # every simulated portal is one local host
    s.matching.auto_queue = True         # the demo shows autonomous mode end to end
    s.llm.provider = "none"
    return s


def dashboard_stale() -> bool:
    """True when the built dashboard is missing or older than its sources."""
    index = DIST / "index.html"
    if not index.exists():
        return True
    if not (WEB / "src").exists():
        return False  # an installed copy without sources: whatever was built is what there is
    built = index.stat().st_mtime
    srcs = [WEB / "index.html", WEB / "package-lock.json", WEB / "vite.config.ts", *(WEB / "src").rglob("*")]
    return any(p.is_file() and p.stat().st_mtime > built for p in srcs)


def ensure_dashboard(force: bool = False) -> str:
    """Build the React dashboard if it is missing or out of date. Returns what happened, for the log."""
    if not force and not dashboard_stale():
        return "up to date"
    npm = shutil.which("npm")
    if npm is None or not (WEB / "package.json").exists():
        return "not built (Node.js/npm not found); the API works and the page explains how to build it"
    if not (WEB / "node_modules").exists():
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=WEB, check=True)
    subprocess.run([npm, "run", "build"], cwd=WEB, check=True)
    return "built"


@contextlib.contextmanager
def agent_lock(data_dir: Path, wait: bool = False) -> Iterator[None]:
    """One agent process per data directory. The OS drops the lock if the process dies, so a crash never leaves
    a stale lock behind (unlike a PID file). With `wait` (the launchd service) a second copy sleeps until the
    first exits and then takes over, instead of exiting and being restarted in a loop."""
    import fcntl

    data_dir.mkdir(parents=True, exist_ok=True)
    f = open(data_dir / "agent.lock", "a+")  # noqa: SIM115 - held for the life of the process
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if wait:
            log.info("Another InternPilot agent is running on %s; waiting for it to exit", data_dir)
            fcntl.flock(f, fcntl.LOCK_EX)  # blocks without using CPU
        else:
            f.close()
            raise SystemExit(f"Another InternPilot agent is already running on {data_dir} "
                             "(stop it first, or use `python -m internpilot status`).") from None
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()}\n")
    f.flush()
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def _graceful_sigterm(supervisor: Any = None) -> None:
    """SIGTERM (docker stop, launchd, kill) and Ctrl+C.

    With a running agent the first signal winds down gracefully: nothing new starts and in-flight applications
    stop before their next form step or Submit click, back in the queue. A second signal exits at once (anything
    left half-done is recovered on the next start). Without an agent, either signal exits at once."""
    count = {"n": 0}

    def handler(signum: int, frame: object) -> None:
        count["n"] += 1
        if supervisor is not None and count["n"] == 1:
            print("Shutting down after in-flight steps finish (signal again to exit now)…", flush=True)
            supervisor.request_shutdown(f"signal {signal.Signals(signum).name}")
            return
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, handler)
        if supervisor is not None:
            signal.signal(signal.SIGINT, handler)


def _settings(args: argparse.Namespace) -> Settings:
    s = load_settings(args.config)
    if getattr(args, "dry_run", False):
        s.forced["dry_run"] = True
    if getattr(args, "no_llm", False):
        s.forced["llm_off"] = True
    s.apply_forced()
    return s


def _need_profile(s: Settings) -> bool:
    """A missing profile is a new account: the agent starts with an empty one and My Profile (upload a resume,
    answer what it doesn't cover) fills it in. Applications wait until the essentials are there."""
    if not Path(s.profile_path).exists():
        log.info("No profile yet at %s: open My Profile in the dashboard to create it", s.profile_path)
    else:
        # Work authorization and self-identification move out of plain-text profile.yaml into the encrypted store.
        with contextlib.suppress(Exception):
            from .private_store import migrate

            if migrate(s.profile_path):
                log.info("Moved work authorization and self-identification into encrypted storage")
    return True


def _build(s: Settings, **kw: Any) -> Any:
    c = build(s, **kw)
    with contextlib.suppress(Exception):
        from .events import Redactor, profile_secrets

        set_redactor(Redactor(profile_secrets(c.profile.p)))
    return c


def _run_agent(c: Any, s: Settings, dashboard: bool, once: bool) -> int:
    mode = "DRY RUN (nothing is submitted)" if c.settings.application.dry_run else "LIVE SUBMISSIONS ENABLED"
    log.info("InternPilot starting: %s; data in %s", mode, s.data_path)
    if dashboard:
        serve_dashboard(c)
    if once:
        try:
            print(c.supervisor.run_cycle())
        finally:
            c.browser.stop()
        return 0
    if s.stop_file.exists():
        s.stop_file.unlink()
    _graceful_sigterm(c.supervisor)
    # Keep the mode the person chose. A restart (login, crash recovery, update) must not undo a Pause or an
    # emergency stop, and starting never queues anything: only internships the person chose are applied to.
    if c.supervisor.mode != "running":
        log.info("Agent is %s; resume it from the dashboard or the extension", c.supervisor.mode)
    try:
        c.supervisor.run_forever()
    except KeyboardInterrupt:
        print("Stopping…", flush=True)
    finally:
        c.browser.stop()
        log.info("InternPilot stopped")
    return 0


# ------------------------------------------------------------------ commands
def cmd_start(args: argparse.Namespace) -> int:
    s = _settings(args)
    if not _need_profile(s):
        return 2
    if not args.no_dashboard and not args.skip_build:
        try:
            log.info("Dashboard: %s", ensure_dashboard())
        except subprocess.CalledProcessError as e:
            log.warning("Dashboard build failed (%s); continuing with the API only", e)
    with agent_lock(s.data_path, wait=getattr(args, "wait_for_lock", False)):
        if getattr(args, "keep_awake", False) and shutil.which("caffeinate"):
            # -i: no idle sleep; -w: ends with this process, even if it is killed.
            subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
            log.info("Keeping the Mac awake while the agent runs")
        c = _build(s)
        if args.open and not args.no_dashboard:
            import webbrowser

            threading.Timer(1.5, webbrowser.open,
                            args=(f"http://{s.dashboard_host}:{s.dashboard_port}",)).start()
        return _run_agent(c, s, dashboard=not args.no_dashboard, once=args.once)


def cmd_discover(args: argparse.Namespace) -> int:
    s = _settings(args)
    if not _need_profile(s):
        return 2
    c = _build(s)
    print(c.supervisor.run_cycle(apply=False))
    return 0


def cmd_catalog(args: argparse.Namespace) -> int:
    """Multi-user beta: the one process that reads employer boards for everyone. It keeps public listings in its own
    database (no profile, no applications, no AI calls); each person's agent copies them from there."""
    s = _settings(args)
    s.llm.provider = "none"
    s.discovery.catalog_db = None
    with agent_lock(s.data_path):
        c = _build(s)
        _graceful_sigterm()
        try:
            while True:
                c.discovery.run(full=False)
                if args.once:
                    return 0
                for _ in range(max(60, s.discovery.interval_minutes * 60) // 5):
                    if s.stop_file.exists():
                        return 0
                    time.sleep(5)
        except KeyboardInterrupt:
            return 0


def cmd_gateway(args: argparse.Namespace) -> int:
    """Multi-user beta: accounts, invitations and the admin dashboard in front of one agent per person."""
    from .gateway.server import serve

    return serve(args.root)


def cmd_dashboard(args: argparse.Namespace) -> int:
    s = _settings(args)
    if not _need_profile(s):
        return 2
    if not args.skip_build:
        with contextlib.suppress(subprocess.CalledProcessError):
            log.info("Dashboard: %s", ensure_dashboard())
    serve_dashboard(_build(s), background=False)
    return 0


def _db(s: Settings) -> Any:
    from .db import Database

    return Database(s.db_path)


def cmd_status(args: argparse.Namespace) -> int:
    s = _settings(args)
    db = _db(s)
    beat = db.get_state("agent_heartbeat")
    age = time.time() - float(beat) if beat else None
    mode = "stopped" if s.stop_file.exists() else (db.get_state("mode") or "running")
    alive = age is not None and age < 30
    print(f"Agent:      {'running' if alive else 'not running'}"
          + (f" (heartbeat {age:.0f}s ago)" if age is not None else ""))
    print(f"Mode:       {mode}{' (in-flight halt requested)' if db.get_state('halt_inflight') == '1' else ''}")
    print(f"Activity:   {db.get_state('activity') or '-'}")
    print(f"Submission: {'DRY RUN' if s.application.dry_run else 'LIVE'}"
          f"{' / auto-submit on' if s.application.auto_submit else ''}")
    print(f"Database:   {s.db_path if '://' not in s.db_path else s.db_path.split('@')[-1]}")
    counts = db.job_counts()
    print("Jobs:       " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])) or "none"))
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    """Internal autonomy metrics: how application questions were resolved."""
    from .dashboard.queries import autonomy

    s = _settings(args)
    m = autonomy(_db(s), args.since)
    if args.json:
        print(json.dumps(m, indent=2))
        return 0
    t = m["questions_total"]

    def pct(n: int) -> str:
        return f"{n} ({100 * n / t:.0f}%)" if t else str(n)

    r = m["resolved"]
    print(f"Questions encountered:        {t}" + (f" since {m['since']}" if m["since"] else ""))
    print(f"  deterministic (profile):    {pct(r['deterministic'])}")
    print(f"  verified memory:            {pct(r['memory'])}")
    print(f"  retrieval (resume):         {pct(r['rag'])}")
    print(f"  LLM reasoning / writing:    {pct(r['llm'])}")
    print(f"  optional, left blank:       {pct(m['left_blank_optional'])}")
    print(f"  needed you:                 {pct(m['needed_human'])}")
    print(f"Asked again after you answered (should have been remembered): {m['repeated_should_have_remembered']}")
    print(f"Asked on several applications (one questionnaire item each):  {m['asked_on_several_applications']}")
    print(f"Applications seen:            {m['applications_seen']}")
    print(f"  completed with no help:     {m['applications_completed_without_human']}")
    print(f"  blocked by verification:    {m['applications_blocked_by_external_verification']}")
    if m["top_escalations"]:
        print("Most common questions sent to you:")
        for e in m["top_escalations"][:10]:
            print(f"  {e['count']:3d}  [{e['category']}] {e['question'][:90]}")
    return 0


def _set_mode(args: argparse.Namespace, mode: str) -> int:
    s = _settings(args)
    db = _db(s)
    if mode == "stopped":
        db.set_state("halt_inflight", "1")
        db.log("EMERGENCY STOP: command line", "supervisor", "warn")
    elif mode == "running":
        if s.stop_file.exists():
            s.stop_file.unlink()
        db.set_state("halt_inflight", "0")
        db.log("Agent running (command line)", "supervisor")
    else:
        db.log(f"Agent {mode} (command line)", "supervisor")
    db.set_state("mode", mode)
    print(f"Mode set to {mode}; a running agent picks it up within ~2 s.")
    return 0


def cmd_shutdown(args: argparse.Namespace) -> int:
    s = _settings(args)
    s.stop_file.write_text("stop requested\n")
    print(f"Stop file written: {s.stop_file} (the agent process exits at its next check)")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    s = _settings(args)
    ok = True

    def check(name: str, good: bool, detail: str = "", fatal: bool = True) -> None:
        nonlocal ok
        ok = ok and (good or not fatal)
        print(f"  [{'ok' if good else ('!!' if fatal else '--')}] {name}{': ' + detail if detail else ''}")

    print("InternPilot doctor")
    check("Python", sys.version_info >= (3, 11), sys.version.split()[0])
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = Path(p.chromium.executable_path)
        check("Chromium for Playwright", exe.exists(), str(exe) if exe.exists() else "run: playwright install chromium")
    except Exception as e:  # noqa: BLE001
        check("Chromium for Playwright", False, f"{type(e).__name__}: {e}")
    stale = dashboard_stale()
    check("Dashboard build", not stale, "up to date" if not stale else
          ("will be built by `start`" if shutil.which("npm") else "Node.js not found: API only"), fatal=False)
    try:
        db = _db(s)
        check("Database", True, f"{db.dialect}, {db.job_count()} jobs")
    except Exception as e:  # noqa: BLE001
        check("Database", False, f"{type(e).__name__}: {e}")
    check("Profile", Path(s.profile_path).exists(), s.profile_path)
    check("Resume", bool(s.application.resume_path) and Path(s.application.resume_path).exists(),
          s.application.resume_path or "not set", fatal=False)
    from .secrets import key_source

    src = key_source()
    check("Anthropic API key", src != "none" or s.llm.provider == "none",
          f"found ({src})" if src != "none" else "not set: deterministic rules only (internpilot set-api-key)",
          fatal=False)
    check("Submission mode", True, "DRY RUN" if s.application.dry_run else "LIVE (real applications are submitted)")
    return 0 if ok else 1


def cmd_demo(args: argparse.Namespace) -> int:
    base = start_sim_portal()
    data_dir = Path(tempfile.mkdtemp(prefix="internpilot-demo-"))
    s = demo_settings(base, data_dir)
    c = build(s)
    if not args.no_dashboard:
        serve_dashboard(c)
    print(f"Simulated portals: {base}   (data: {data_dir})")
    out = c.supervisor.run_cycle(apply=False)
    # The demo stands in for you pressing Apply all with Auto Submit on (simulated portals only).
    from .models import JobStatus

    queued = [j.id for j in c.db.list_jobs(status=JobStatus.QUEUED_AUTO.value, limit=500)]
    c.db.authorize(queued, "demo", "demo")
    out.update(c.supervisor.run_cycle(discover=False))
    print("Cycle result:", out)
    if args.no_dashboard:
        c.browser.stop()
        return 0
    print("Demo finished one cycle. Dashboard stays up; Ctrl+C to exit.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


def cmd_apply(args: argparse.Namespace) -> int:
    s = _settings(args)
    if not _need_profile(s):
        return 2
    c = _build(s)
    job = c.db.get_job(args.job_id)
    if not job:
        print("Unknown job id")
        return 2
    try:
        live = bool(args.live and not args.dry_run)
        c.db.clear_cancel(job.id)  # naming the job is choosing it again after a Cancel
        if live:  # typing `apply <id> --live` authorizes that one job, like an Apply click with Auto Submit on
            import uuid

            c.db.authorize([job.id], f"cli-{uuid.uuid4().hex[:8]}", "cli:apply")
        app = c.application.apply(job, submit=live)
        print(app.status.value, app.error or app.confirmation or "", app.screenshots[-1:] if app.screenshots else "")
    finally:
        c.browser.stop()
    return 0


def cmd_assist(args: argparse.Namespace) -> int:
    from .models import JobStatus

    s = _settings(args)
    if not _need_profile(s):
        return 2
    c = _build(s)
    ids = [args.job_id] if args.job_id else \
        [j.id for j in c.db.list_jobs(status=JobStatus.NEEDS_HUMAN.value, limit=100)]
    if not ids:
        print("Nothing is waiting on a verification step.")
    for jid in ids:
        job = c.db.get_job(jid)
        if not job:
            print(f"No job {jid}")
            continue
        print(f"\n▶ {job.company}: {job.title}\n  A browser window will open, fill the form and click Submit. Then YOU:"
              f" enter the emailed code or solve the CAPTCHA (and submit again if asked). Waiting up to "
              f"{s.application.human_wait_minutes} min…")
        c.human_session(jid)
        after = c.db.get_job(jid)
        print("  →", after.status.value if after else "removed")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    from .browser import BrowserManager

    s = _settings(args)
    bm = BrowserManager(s.storage_state_path, headless=False)
    ctx = bm.new_context()
    page = ctx.new_page()
    page.goto(args.url)
    input("Sign in in the browser window, then press Enter here to save the session… ")
    bm.save_state(ctx)
    bm.stop()
    print(f"Session saved to {s.storage_state_path}")
    return 0


def cmd_set_credential(args: argparse.Namespace) -> int:
    from .browser import set_credential

    user = input(f"Username/email for {args.domain}: ")
    pw = getpass.getpass("Password (stored in your OS keychain): ")
    set_credential(args.domain, user, pw)
    print("Saved to keychain.")
    return 0


def cmd_set_api_key(args: argparse.Namespace) -> int:
    """Store the Anthropic API key in the login Keychain, so the background service can use it."""
    from .secrets import store_anthropic_key

    if args.from_env:
        key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            print("ANTHROPIC_API_KEY is not set in this shell.")
            return 2
    else:
        key = getpass.getpass("Anthropic API key (stored in your macOS Keychain, never in a file): ")
    if not key.strip().startswith("sk-"):
        print("That does not look like an Anthropic API key (they start with sk-). Nothing saved.")
        return 2
    store_anthropic_key(key)
    print("Saved to the Keychain (service InternPilot). The background service will use it.")
    return 0


def cmd_mail(args: argparse.Namespace) -> int:
    """Outlook or Gmail from the terminal (works while the service runs: same database and Keychain, no restart).

    status: connection and last sync. connect: Outlook shows a device code you type on Microsoft's page; Gmail opens
    Google's sign-in page. sync: one check now. recent: the latest matched emails (no bodies). rematch: label and
    link stored emails again with the current rules (from their snippets; no status changes). gmail-secret: store
    the Google OAuth client secret in the Keychain (typed at a hidden prompt)."""
    from .db import Database
    from .mail import Mail, MailError

    s = _settings(args)
    db = Database(s.db_path)
    m = Mail(s, db, None)
    try:
        if args.action == "gmail-secret":
            import getpass

            from .mail.service import GMAIL_SECRET
            from .secrets import store_secret

            value = getpass.getpass("Google OAuth client secret (input hidden): ").strip()
            half = len(value) // 2
            if value.count("GOCSPX-") == 2 and value[:half] == value[half:]:
                value = value[:half]  # pasted twice at the hidden prompt: keep one copy
                print("It was pasted twice; keeping one copy.")
            if not value or len(value) > 200 or any(c.isspace() for c in value):
                print("That doesn't look like a client secret; nothing was stored.")
                return 1
            if value.endswith(".apps.googleusercontent.com"):
                print("That is the client ID, not the secret. Copy the Client secret (it usually starts with "
                      "GOCSPX-); nothing was stored.")
                return 1
            store_secret(GMAIL_SECRET[1], value)
            print("Stored in the Keychain (InternPilot / gmail_client_secret).")
            return 0
        if args.action == "connect":
            st = m.connect()
            si = st["sign_in"] or {}
            if si.get("auth_url"):
                import webbrowser

                print("Opening Google's sign-in page. If it doesn't open, paste this link into your browser:")
                print(si["auth_url"], flush=True)
                webbrowser.open(si["auth_url"])
                print("Sign in there and allow read-only access (InternPilot never sees your password). Waiting…",
                      flush=True)
            else:
                print(f"Open {si.get('verification_uri')} in your browser and enter the code {si.get('user_code')}.")
                print("Sign in there with your account (InternPilot never sees your password). Waiting…", flush=True)
            while True:
                time.sleep(2)
                st = m.status()
                if st["connected"] and not st["sign_in"]:
                    print(f"Connected{' as ' + st['account'] if st['account'] else ''}. First sync:", flush=True)
                    out = m.sync()
                    for _ in range(300):  # the sign-in started a first sync in the background: wait for it here
                        if "skipped" not in out:
                            break
                        time.sleep(2)
                        out = m.sync()
                    print(json.dumps(out))
                    return 0
                if st["sign_in"] and st["sign_in"].get("state") == "error":
                    print(st["sign_in"]["message"])
                    return 1
        if args.action == "sync":
            print(json.dumps(m.sync()))
            return 0
        if args.action == "rematch":
            print(json.dumps(m.rematch()))
            return 0
        if args.action == "recent":
            for e in m.recent(args.limit):
                print(f"{e['received_at'][:16]}  {e['kind']:<18} {e['match']:<9} {(e['company'] or '-')[:24]:<24} "
                      f"{(e['title'] or '-')[:34]:<34} {e['action'] or ''}")
            return 0
        st = m.status()
        last = st["last_sync"]
        where = (st["google_client_id"] or "no client ID") if st["provider"] == "gmail" else f"tenant {st['tenant']}"
        hint = ("no (set mail.google_client_id, then `mail gmail-secret`)" if st["provider"] == "gmail"
                else "no (set mail.client_id in config.yaml)")
        print(f"Provider:   {st['label']}")
        print(f"Configured: {'yes' if st['configured'] else hint}  {where}")
        print(f"Connected:  {'yes' if st['connected'] else 'no'}{' as ' + st['account'] if st['account'] else ''}")
        print(f"Last sync:  {time.strftime('%Y-%m-%d %H:%M', time.localtime(last)) if last else 'never'}"
              f"{'  ' + json.dumps(st['last_result']) if st['last_result'] else ''}")
        if st["last_error"]:
            print(f"Last error: {st['last_error']}")
        return 0
    except MailError as e:
        print(e.detail)
        return 1
    finally:
        db.close()


def cmd_import_json(args: argparse.Namespace) -> int:
    from .sources.other import JSONImportSource

    s = _settings(args)
    if not _need_profile(s):
        return 2
    c = _build(s)
    n = sum(1 for j in JSONImportSource(args.file).fetch() if c.discovery.ingest(j) == "new")
    print(f"Imported {n} new postings")
    c.matching.score_pending()
    return 0


def cmd_recheck(args: argparse.Namespace) -> int:
    s = _settings(args)
    c = _build(s, llm=None)
    print(c.matching.recheck_queued())
    return 0


def cmd_recover(args: argparse.Namespace) -> int:
    """Stale failed or paused applications: show the recovery plan (default, read-only) or run it (--apply).
    Re-runs are dry runs only; unconfirmed submissions and anything with a submit intent are left to you."""
    from .agents.recovery_review import execute, plan

    s = _settings(args)
    c = _build(s, llm=None)
    steps = plan(c)
    if args.json:
        print(json.dumps([st.view() for st in steps], indent=1))
    else:
        for st in steps:
            print(f"{st.action:<24} {st.status:<16} {st.company[:28]:<28} {st.title[:40]:<40} {st.why}")
        counts: dict[str, int] = {}
        for st in steps:
            counts[st.action] = counts.get(st.action, 0) + 1
        print("plan: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to recover"))
    if args.apply and steps:
        print("done: " + ", ".join(f"{k} {v}" for k, v in execute(c, steps).items() if v))
    elif steps:
        print("read-only: run with --apply to carry it out (re-runs are dry runs; nothing is submitted)")
    return 0


# ------------------------------------------------------------------ parsing
def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", default=None, help="config file (default: $INTERNPILOT_CONFIG or ./config.yaml)")
    p.add_argument("--dry-run", action="store_true", help="force dry run (never submit)")
    p.add_argument("--no-llm", action="store_true", help="deterministic rules only; no API calls")
    p.add_argument("--log-json", action="store_true", help="JSON log lines on the console")
    p.add_argument("--log-level", default=os.environ.get("INTERNPILOT_LOG_LEVEL", "INFO"))


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="internpilot", description="InternPilot autonomous internship agent")
    sub = ap.add_subparsers(dest="command")

    def add(name: str, fn: Any, help_: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_)
        _common(p)
        p.set_defaults(fn=fn)
        return p

    for name in ("start", "run"):
        p = add(name, cmd_start, "agent + dashboard" if name == "start" else "the agent (same as start)")
        p.add_argument("--once", action="store_true", help="one cycle, then exit")
        p.add_argument("--no-dashboard", action="store_true")
        p.add_argument("--skip-build", action="store_true", help="do not build the dashboard even if out of date")
        p.add_argument("--open", action="store_true", help="open the dashboard in a browser")
        p.add_argument("--keep-awake", action="store_true",
                       help="macOS: keep the Mac from sleeping while the agent runs (caffeinate)")
        p.add_argument("--wait-for-lock", action="store_true",
                       help="if another agent is running, wait for it to exit instead of quitting (launchd)")
    add("discover", cmd_discover, "discover and score only")
    add("catalog", cmd_catalog, "multi-user: shared listings for every account").add_argument("--once", action="store_true")
    add("gateway", cmd_gateway, "multi-user: invitation-only accounts in front of one agent per person") \
        .add_argument("--root", default=os.environ.get("INTERNPILOT_ROOT", "data"),
                      help="the data root (gateway.db, users/, catalog/)")
    add("dashboard", cmd_dashboard, "dashboard only").add_argument("--skip-build", action="store_true")
    add("status", cmd_status, "show the agent's state")
    add("pause", lambda a: _set_mode(a, "paused"), "pause a running agent")
    add("resume", lambda a: _set_mode(a, "running"), "resume a paused or stopped agent")
    add("stop", lambda a: _set_mode(a, "stopped"), "emergency stop (process stays up)")
    add("shutdown", cmd_shutdown, "ask a running agent process to exit")
    add("doctor", cmd_doctor, "check the environment")
    add("demo", cmd_demo, "synthetic demo against simulated portals").add_argument("--no-dashboard",
                                                                                   action="store_true")
    p = add("apply", cmd_apply, "fill one application")
    p.add_argument("job_id")
    p.add_argument("--live", action="store_true", help="actually submit")
    add("assist", cmd_assist, "guided submission in a visible browser").add_argument("job_id", nargs="?")
    add("login", cmd_login, "sign in to a portal and save the session").add_argument("url")
    add("set-credential", cmd_set_credential, "store a portal login in the OS keychain").add_argument("domain")
    add("set-api-key", cmd_set_api_key, "store the Anthropic API key in the Keychain").add_argument(
        "--from-env", action="store_true", help="copy ANTHROPIC_API_KEY from this shell instead of prompting")
    add("import-json", cmd_import_json, "import postings from a JSON list").add_argument("file")
    p = add("mail", cmd_mail, "read-only Outlook or Gmail: status, connect, sync, recent, rematch, gmail-secret")
    p.add_argument("action", nargs="?", default="status", choices=["status", "connect", "sync", "recent", "rematch", "gmail-secret"])
    p.add_argument("--limit", type=int, default=20)
    add("recheck", cmd_recheck, "re-apply eligibility rules to queued jobs")
    p = add("recover", cmd_recover, "plan (or --apply) a safe recovery of stale failed or paused applications")
    p.add_argument("--apply", action="store_true", help="carry out the plan (re-runs are dry runs only)")
    p.add_argument("--json", action="store_true")
    p = add("metrics", cmd_metrics, "how application questions were resolved (autonomy metrics)")
    p.add_argument("--since", default=None, help="ISO timestamp, e.g. 2026-12-05T00:00")
    p.add_argument("--json", action="store_true")
    return ap


LEGACY = {"--autonomous": ["start"], "--once": ["start", "--once"], "--dashboard": ["dashboard"],
          "--demo": ["demo"], "--stop": ["shutdown"], "--recheck": ["recheck"]}
LEGACY_ARG = {"--apply": "apply", "--login": "login", "--set-credential": "set-credential",
              "--import-json": "import-json"}


def translate_legacy(argv: list[str]) -> list[str]:
    """Map the pre-v2 flag style (`main.py --autonomous --no-dashboard`) onto subcommands."""
    for i, a in enumerate(argv):
        if a in LEGACY:
            return [*LEGACY[a], *argv[:i], *argv[i + 1:]]
        if a in LEGACY_ARG and i + 1 < len(argv):
            return [LEGACY_ARG[a], argv[i + 1], *argv[:i], *argv[i + 2:]]
        if a == "--assist":
            nxt = argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("-") else None
            return ["assist", *([nxt] if nxt else []), *argv[:i], *argv[i + (2 if nxt else 1):]]
    return ["start", *argv]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in ("-h", "--help") and argv[0].startswith("--"):
        argv = translate_legacy(argv)
    if not argv:
        argv = ["start"]
    args = parser().parse_args(argv)
    if not getattr(args, "fn", None):
        parser().print_help()
        return 2
    data_dir = None
    if args.command in {"start", "run", "discover", "dashboard", "apply", "assist", "catalog"}:
        with contextlib.suppress(Exception):
            data_dir = load_settings(args.config).data_path / "logs"
    setup_logging(args.log_level, json_console=True if args.log_json else None, log_dir=data_dir)
    from .secrets import install_backend

    try:
        secrets_dir = load_settings(args.config).data_path
    except Exception:  # noqa: BLE001 - the command itself reports a broken config
        secrets_dir = Path("data")
    if args.command != "gateway":  # the gateway keeps no keyring secrets; each agent has its own file and key
        install_backend(secrets_dir)  # a server has no keychain: the encrypted file (a wrong key fails loudly here)
    _graceful_sigterm()
    return int(args.fn(args) or 0)
