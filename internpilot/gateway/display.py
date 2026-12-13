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
import struct
import subprocess
import time
from collections.abc import Callable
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
                try:  # its own session: the sandbox launcher and the server together
                    os.killpg(self.proc.pid, signal.SIGKILL)
                    self.proc.wait(5)
                except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
                    pass
        try:
            self.authority.unlink()
        except OSError:
            pass


def available() -> bool:
    return bool(shutil.which("Xvfb")) and os.name == "posix"


def write_authority(path: Path, number: int, cookie: bytes) -> None:
    """An Xauthority file with one MIT-MAGIC-COOKIE-1 entry for display `number` (any host).

    Written by the gateway directly, never by `xauth`, and created exclusively without following links: the file
    lives in the account's folder, which that account's agent can write."""
    def field(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b
    entry = struct.pack(">H", 0xFFFF) + field(b"") + field(str(number).encode()) + field(b"MIT-MAGIC-COOKIE-1") + field(cookie)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(entry)


def _free_number(taken: set[int]) -> int | None:
    for n in range(FIRST, LAST + 1):
        if n in taken or Path(f"/tmp/.X{n}-lock").exists() or (SOCKETS / f"X{n}").exists():
            continue
        return n
    return None


def start(folder: Path, taken: set[int], wrap: Callable[[Path, list[str]], list[str]] | None = None,
          extra_env: dict[str, str] | None = None) -> Display | None:
    """A new display whose cookie is written to <folder>/.Xauthority (mode 600). None when it can't start.

    `wrap` runs the server through the sandbox launcher: it is a client-facing program serving an untrusted agent,
    so it gets no more of the filesystem than it needs (/tmp for its socket and lock, the cookie file to read)."""
    if not available():
        return None
    n = _free_number(taken)
    if n is None:
        log.warning("no free display number for an agent")
        return None
    auth = folder / ".Xauthority"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **(extra_env or {})}
    try:
        if auth.is_symlink() or auth.exists():
            auth.unlink()
        write_authority(auth, n, secrets.token_bytes(16))
        cmd = ["Xvfb", f":{n}", "-auth", str(auth), "-nolisten", "tcp", "-screen", "0", "1440x1000x24"]
        proc = subprocess.Popen(wrap(auth, cmd) if wrap else cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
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
