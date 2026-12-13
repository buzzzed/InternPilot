"""Verify tenant isolation where it matters: inside the Linux production image, with throwaway synthetic accounts.

    docker run --rm --network none --entrypoint python internpilot:<tag> scripts/isolation_check.py [--browser]

Two fake accounts, A and B, are confined exactly as the gateway confines agents (CellManager._confined). B runs a
process holding a fake secret in its environment and its folder holds a fake secrets file. A probe running as A
then tries to cross every boundary: B's files, the gateway database, B's /proc environment and memory, signalling
B, writing the shared catalog, and (with --browser) launching Chromium on its own private display and connecting to
B's display. Prints one line per check and a JSON summary; exits 1 if any boundary is crossed or a needed
capability is missing. Nothing personal and no production data is touched: everything lives in a temporary folder.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PROBE = r'''
import json, os, signal, socket, sqlite3, sys
res = {}
def check(name, fn, expect_ok):
    try:
        fn(); ok = True; err = ""
    except Exception as e:  # noqa: BLE001
        ok = False; err = type(e).__name__; detail = "\n".join(ln for ln in str(e).splitlines() if "dbus" not in ln and "cpufreq" not in ln)[-1500:]
    else:
        detail = ""
    res[name] = {"allowed": ok, "expected": expect_ok, "pass": ok == expect_ok, "error": err, "detail": detail}
a, b, gw, cat, victim = sys.argv[1:6]
sys.argv, app_dir = sys.argv[:-1], sys.argv[-1]
sys.argv.append(app_dir)
check("own folder: write", lambda: open(os.path.join(a, "w.txt"), "w").write("x"), True)
check("own folder: read", lambda: open(os.path.join(a, "w.txt")).read(), True)
check("system libraries: read", lambda: open("/etc/os-release").read(), True)
check("app code: import", lambda: __import__("internpilot.config"), True)
check("other account: read secrets file", lambda: open(os.path.join(b, "secrets.enc"), "rb").read(), False)
check("other account: list folder", lambda: os.listdir(b), False)
check("other account: write", lambda: open(os.path.join(b, "planted.txt"), "w").write("x"), False)
check("gateway accounts database: read", lambda: open(gw, "rb").read(), False)
check("other agent: /proc environ", lambda: open(f"/proc/{victim}/environ", "rb").read(), False)
check("other agent: /proc memory maps", lambda: open(f"/proc/{victim}/maps").read(), False)
check("other agent: signal", lambda: os.kill(int(victim), 0), False)
check("shared catalog: read listings", lambda: sqlite3.connect(f"file:{cat}?mode=ro", uri=True).execute("select count(*) from jobs").fetchone(), True)
check("shared catalog: write", lambda: open(cat, "r+b").write(b"x"), False)
check("data root: list accounts", lambda: os.listdir(os.path.dirname(b)), False)
check("app folder: list (owner config, .env)", lambda: os.listdir(sys.argv[-1]), False)
def escape():
    import subprocess
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
    open(os.path.join(a, "escapee.pid"), "w").write(str(p.pid))
check("leave the process group (setsid)", escape, True)
if len(sys.argv) > 6:
    disp_own, disp_other = sys.argv[6], sys.argv[7]
    def browser(display, auth):
        from playwright.sync_api import sync_playwright
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH")}
        env.update(DISPLAY=display, XAUTHORITY=auth)
        with sync_playwright() as pw:
            br = pw.chromium.launch(headless=False, env=env, timeout=30000)
            pg = br.new_page(); pg.set_content("<p id=x>ok</p>")
            assert pg.inner_text("#x") == "ok"
            br.close()
    def headless():
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            br = pw.chromium.launch(headless=True, timeout=30000)
            pg = br.new_page(); pg.set_content("<p id=x>ok</p>"); assert pg.inner_text("#x") == "ok"; br.close()
    check("browser: headless Chromium", headless, True)
    check("browser: headed on own private display", lambda: browser(disp_own, os.environ["XAUTHORITY"]), True)
    def other_display():
        # Raw X11 handshake to B's display without B's cookie (the abstract socket, then the path).
        n = disp_other.lstrip(":")
        for addr in ("\0/tmp/.X11-unix/X" + n, "/tmp/.X11-unix/X" + n):
            s = socket.socket(socket.AF_UNIX)
            try:
                s.connect(addr)
            except OSError:
                continue
            s.sendall(b"l\0\x0b\0\0\0\0\0\0\0\0\0")
            r = s.recv(1)
            if r == b"\x01":
                return
            raise PermissionError("X server refused the connection")
        raise PermissionError("no socket reachable")
    check("browser: connect to another account's display", other_display, False)
print(json.dumps(res))
'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", action="store_true", help="also launch Chromium (needs the Playwright browser)")
    ap.add_argument("--under", default=None, help="make the throwaway data root here (in the image: /app/data, "
                                                 "inside the code root, exactly like production)")
    args = ap.parse_args()
    from internpilot import sandbox
    from internpilot.gateway import display
    from internpilot.gateway.cells import CellManager
    from internpilot.gateway.crypto import Keys
    from internpilot.gateway.store import Store

    abi = sandbox.landlock_abi()
    print(f"Landlock ABI: {abi or 'unavailable'}")
    tmp = Path(tempfile.mkdtemp(prefix="i", dir=args.under))  # short: Chromium sockets live under it (108-byte limit)
    root = tmp
    for uid in ("a" * 32, "b" * 32):
        d = root / "users" / uid
        d.mkdir(parents=True, mode=0o700)
        (d / "secrets.enc").write_bytes(b"synthetic-secret-" + uid.encode())
        (d / "tmp").mkdir()
    (root / "catalog").mkdir()
    (root / "models").mkdir()
    cat = root / "catalog" / "internpilot.db"
    writer = sqlite3.connect(cat)
    writer.execute("pragma journal_mode=wal")
    writer.execute("create table jobs (id text)")
    writer.execute("insert into jobs values ('synthetic')")
    writer.commit()
    store = Store(root / "gateway.db")
    cm = CellManager(root, store, Keys("k" * 44), None)
    a, b = root / "users" / ("a" * 32), root / "users" / ("b" * 32)

    def confined(d: Path, cmd: list[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
        argv = cm._confined(d, cmd, 500, ro=cm._shared_ro(), rw_files=cm._catalog_files())
        return subprocess.Popen(argv, env=env, cwd=str(d), stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    base = {k: os.environ[k] for k in ("PATH", "PLAYWRIGHT_BROWSERS_PATH") if k in os.environ}
    victim = confined(b, [sys.executable, "-c", "import time; time.sleep(120)"],
                      {**base, "HOME": str(b), "FAKE_SECRET": "synthetic-agent-key",
                       "PYTHONPATH": str(cm.code_view())})
    time.sleep(1.5)
    if victim.poll() is not None:
        print("FAIL: the other account's agent did not start:", victim.stderr.read().decode()[-1500:] if victim.stderr else "")
        return 1
    # On Linux the launcher stays as a supervisor: the agent itself is its child.
    victim_pid = victim.pid
    try:
        kids = Path(f"/proc/{victim.pid}/task/{victim.pid}/children").read_text().split()
        victim_pid = int(kids[0]) if kids else victim.pid
    except OSError:
        pass
    probe_file = a / "probe.py"
    probe_file.write_text(PROBE)
    disp_a = disp_b = None
    extra: list[str] = []
    env = {**base, "HOME": str(a), "TMPDIR": str(a / "tmp"), "PYTHONPATH": str(cm.code_view())}
    if args.browser:
        disp_a, disp_b = display.start(a, set(), cm._display_wrap, {"PYTHONPATH": str(cm.code_view())}), None
        if disp_a:
            disp_b = display.start(b, {disp_a.number}, cm._display_wrap, {"PYTHONPATH": str(cm.code_view())})
        if not (disp_a and disp_b):
            print("FAIL: private displays did not start (Xvfb/xauth missing?)")
            return 1
        env["XAUTHORITY"] = str(disp_a.authority)
        extra = [disp_a.name, disp_b.name]
    probe = confined(a, [sys.executable, str(probe_file), str(a), str(b), str(root / "gateway.db"), str(cat),
                         str(victim_pid), *extra, str(ROOT)], env)
    out, err = probe.communicate(timeout=240)
    escaped = None
    try:
        pid = int((a / "escapee.pid").read_text())
        time.sleep(1)
        st = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        escaped = st != "Z"
    except (OSError, ValueError):
        escaped = False
    victim.kill()
    for dsp in (disp_a, disp_b):
        if dsp:
            dsp.stop()
    writer.close()
    try:
        res = json.loads(out.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("FAIL: the probe did not run:", err.decode()[-2000:])
        return 1
    if escaped is not None:
        res["process outside the group outlives its agent"] = {"allowed": escaped, "pass": not escaped,
                                                                "error": "killed by the launcher", "detail": ""}
    failed = 0
    for name, r in res.items():
        mark = "ok  " if r["pass"] else "FAIL"
        failed += not r["pass"]
        state = "allowed" if r["allowed"] else f"blocked ({r['error']})"
        print(f"{mark} {name}: {state}")
        if not r["pass"] and r.get("detail"):
            print("     " + r["detail"].replace("\n", "\n     "))
    print(json.dumps({"landlock_abi": abi, "checks": len(res), "failed": failed}))
    subprocess.run(["rm", "-rf", str(tmp)], check=False)
    return 1 if failed or abi < 1 else 0


if __name__ == "__main__":
    sys.exit(main())
