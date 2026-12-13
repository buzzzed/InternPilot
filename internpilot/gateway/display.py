"""A private virtual display (Xvfb) for each running agent.

Before this, every agent drew its headed browser windows ("Open browser" sessions) on one shared display, `:99`,
started without access control, so any agent could capture or type into another person's browser. Now the gateway
starts one Xvfb per agent, protected by an MIT-MAGIC-COOKIE that only that agent's folder holds (and its sandbox
keeps every other agent out of that folder), and stops it with the agent.

About 6 MB of framebuffer per display (1440x1000x24). Off where Xvfb isn't installed (macOS development): the agent
then inherits the gateway's DISPLAY, as before.
"""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

FIRST, LAST = 100, 199
SOCKETS = Path("/tmp/.X11-unix")


@dataclass
class Display:
    number: int
    authority: Path
    proc: subprocess.Popen[bytes]

    @property
    def name(self) -> str:
        return f":{self.number}"

    def stop(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGTERM)
                self.proc.wait(5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass
        try:
            self.authority.unlink()
        except OSError:
            pass


def available() -> bool:
    return bool(shutil.which("Xvfb") and shutil.which("xauth")) and os.name == "posix"


def _free_number(taken: set[int]) -> int | None:
    for n in range(FIRST, LAST + 1):
        if n in taken or Path(f"/tmp/.X{n}-lock").exists() or (SOCKETS / f"X{n}").exists():
            continue
        return n
    return None


def start(folder: Path, taken: set[int]) -> Display | None:
    """A new display whose cookie is written to <folder>/.Xauthority (mode 600). None when it can't start."""
    if not available():
        return None
    n = _free_number(taken)
    if n is None:
        log.warning("no free display number for an agent")
        return None
    auth = folder / ".Xauthority"
    try:
        auth.unlink()
    except FileNotFoundError:
        pass
    auth.touch(mode=0o600)
    cookie = secrets.token_hex(16)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    try:
        subprocess.run(["xauth", "-q", "-f", str(auth), "add", f":{n}", "MIT-MAGIC-COOKIE-1", cookie],
                       check=True, env=env, capture_output=True, timeout=10)
        proc = subprocess.Popen(["Xvfb", f":{n}", "-auth", str(auth), "-nolisten", "tcp", "-screen", "0",
                                 "1440x1000x24"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except (OSError, subprocess.SubprocessError):
        log.warning("an agent's display did not start")
        return None
    deadline = time.time() + 5
    while time.time() < deadline and proc.poll() is None:
        if (SOCKETS / f"X{n}").exists():
            return Display(n, auth, proc)
        time.sleep(0.05)
    log.warning("an agent's display did not become ready")
    Display(n, auth, proc).stop()
    return None
