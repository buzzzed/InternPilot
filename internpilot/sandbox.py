"""Confine one account's agent, and every browser it starts, before any of its code runs.

The gateway starts each person's agent through this launcher:

    python -P -m internpilot.sandbox --rw DIR --ro DIR ... [--oom 500] [--require] -- python -P -m internpilot start

It applies, then `exec`s the command (the confinement is inherited by every child, including Chromium):

* **Landlock** (Linux 5.13+, unprivileged, works inside Docker): the agent may read the system and the app code,
  read and write only its own account folder (and its own temporary folder), and read the shared listing catalog
  and model cache. Another account's folder, the gateway's accounts database and the master key's environment are
  out of reach even for code execution inside the agent (for example a browser exploit from a malicious job page).
  Landlock also blocks ptrace-style access across domains, so one agent cannot read another's `/proc/<pid>/environ`
  or memory, and (ABI 6+) cannot signal processes outside its own domain.
* **Resource limits:** no core dumps (they would contain secrets), a cap on the size of any single file it writes,
  and a raised `oom_score_adj` so that under memory pressure the kernel stops an agent's browser before the
  gateway that everyone signs in through.

Without Landlock (macOS development, very old kernels) the launcher still sets the limits and runs the command; with
`--require` it refuses instead, so a production cell never runs unconfined by accident. `landlock_abi()` lets the
gateway report the isolation level on the admin dashboard.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import signal
import stat
import struct
import sys
import time
from collections.abc import Sequence
from pathlib import Path

# Landlock ABI (include/uapi/linux/landlock.h). The syscall numbers are the same on every architecture.
_SYS_CREATE, _SYS_ADD_RULE, _SYS_RESTRICT = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

EXECUTE, WRITE_FILE, READ_FILE, READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
REMOVE_DIR, REMOVE_FILE, MAKE_CHAR, MAKE_DIR = 1 << 4, 1 << 5, 1 << 6, 1 << 7
MAKE_REG, MAKE_SOCK, MAKE_FIFO, MAKE_BLOCK, MAKE_SYM = 1 << 8, 1 << 9, 1 << 10, 1 << 11, 1 << 12
REFER, TRUNCATE, IOCTL_DEV = 1 << 13, 1 << 14, 1 << 15          # ABI 2, 3, 5
SCOPE_ABSTRACT_UNIX, SCOPE_SIGNAL = 1 << 0, 1 << 1              # ABI 6

_FILE_ONLY = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE | IOCTL_DEV
RO = EXECUTE | READ_FILE | READ_DIR
RW = (RO | WRITE_FILE | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_REG | MAKE_SOCK | MAKE_FIFO | MAKE_SYM
      | REFER | TRUNCATE)
DEV = READ_FILE | WRITE_FILE | READ_DIR | IOCTL_DEV               # /dev/null, /dev/urandom, ...

# System locations every agent may read (and execute from). Missing ones are skipped.
SYSTEM_RO = ("/usr", "/lib", "/lib64", "/lib32", "/bin", "/sbin", "/etc", "/opt", "/var", "/proc", "/sys",
             "/tmp/.X11-unix")


def _handled(abi: int) -> int:
    mask = (1 << 13) - 1                          # ABI 1: bits 0-12
    if abi >= 2:
        mask |= REFER
    if abi >= 3:
        mask |= TRUNCATE
    if abi >= 5:
        mask |= IOCTL_DEV
    return mask


def _libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def landlock_abi() -> int:
    """The kernel's Landlock ABI version, or 0 when unavailable (not Linux, disabled, or blocked by seccomp)."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        r = _libc().syscall(_SYS_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(_CREATE_RULESET_VERSION))
    except (OSError, AttributeError):
        return 0
    return max(0, int(r))


class Ruleset:
    """A Landlock ruleset: everything handled is denied unless a rule below allows it."""

    def __init__(self, abi: int) -> None:
        self.abi = abi
        self.handled = _handled(abi)
        # Signals only: Chromium gives up on X11 when its abstract socket is refused (it doesn't fall back to the
        # path), so displays are protected by their own cookie instead (internpilot/gateway/display.py).
        scoped = SCOPE_SIGNAL if abi >= 6 else 0
        # struct landlock_ruleset_attr grows with the ABI: fs (v1), net (v4), scoped (v6).
        if abi >= 6:
            attr = struct.pack("=QQQ", self.handled, 0, scoped)
        elif abi >= 4:
            attr = struct.pack("=QQ", self.handled, 0)
        else:
            attr = struct.pack("=Q", self.handled)
        buf = ctypes.create_string_buffer(attr, len(attr))
        self.libc = _libc()
        fd = self.libc.syscall(_SYS_CREATE, buf, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0))
        if fd < 0:
            raise OSError(ctypes.get_errno(), "landlock_create_ruleset failed")
        self.fd = int(fd)
        self.scoped = scoped

    def allow(self, path: str | os.PathLike[str], access: int, follow: bool = True) -> bool:
        """Allow `access` beneath `path` (a directory) or on it (a regular file). False when it doesn't exist.

        With follow=False (paths in folders a less trusted process can write) a link is refused rather than
        followed, so nobody can turn a rule for one file into access to another."""
        flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_CLOEXEC | (0 if follow else getattr(os, "O_NOFOLLOW", 0))
        try:
            pfd = os.open(path, flags)
        except OSError:
            return False
        try:
            mode = os.fstat(pfd).st_mode
            if not follow and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                return False
            if not stat.S_ISDIR(mode):
                access &= _FILE_ONLY
            access &= self.handled
            # struct landlock_path_beneath_attr is packed: __u64 allowed_access; __s32 parent_fd.
            attr = ctypes.create_string_buffer(struct.pack("=Qi", access, pfd), 12)
            r = self.libc.syscall(_SYS_ADD_RULE, ctypes.c_int(self.fd), ctypes.c_int(_RULE_PATH_BENEATH), attr,
                                  ctypes.c_uint32(0))
            if r < 0:
                raise OSError(ctypes.get_errno(), f"landlock_add_rule failed for {path}")
            return True
        finally:
            os.close(pfd)

    def enforce(self) -> None:
        if self.libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl(NO_NEW_PRIVS) failed")
        if self.libc.syscall(_SYS_RESTRICT, ctypes.c_int(self.fd), ctypes.c_uint32(0)) < 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
        os.close(self.fd)


def set_limits(oom: int | None, max_file_mb: int | None) -> None:
    try:
        import resource
    except ImportError:  # pragma: no cover - not POSIX
        return
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))   # a core dump would hold decrypted secrets
    if max_file_mb:
        lim = max_file_mb * 1024 * 1024
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        if hard == resource.RLIM_INFINITY or hard > lim:
            resource.setrlimit(resource.RLIMIT_FSIZE, (lim, lim))
    if oom is not None:
        try:  # raising your own score needs no privilege; the gateway stays at its default and survives
            Path("/proc/self/oom_score_adj").write_text(str(int(oom)))
        except OSError:
            pass


def confine(rw: Sequence[str], ro: Sequence[str], rw_files: Sequence[str] = (), require: bool = False) -> int:
    """Apply the Landlock rules to this process (and everything it later starts). Returns the ABI used (0 = none)."""
    abi = landlock_abi()
    if abi < 1:
        if require:
            raise RuntimeError("Landlock is not available: refusing to start an unconfined agent")
        return 0
    rs = Ruleset(abi)
    for p in SYSTEM_RO:
        rs.allow(p, RO)
    rs.allow("/dev", DEV)
    rs.allow("/dev/shm", RW)          # Chromium's shared memory (names are random; see docs/BETA.md)
    for p in ro:
        rs.allow(p, RO)
    for p in rw_files:
        rs.allow(p, READ_FILE | WRITE_FILE, follow=False)
    for p in rw:
        if not rs.allow(p, RW) and require:
            raise RuntimeError("a confined agent's own folder is missing")
    rs.enforce()
    return abi


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m internpilot.sandbox")
    ap.add_argument("--rw", action="append", default=[], help="read-write directory (the account's own folder)")
    ap.add_argument("--ro", action="append", default=[], help="read-only directory or file")
    ap.add_argument("--rw-file", action="append", default=[], help="a single file it may read and write")
    ap.add_argument("--oom", type=int, default=None, help="oom_score_adj for the agent and its browsers")
    ap.add_argument("--max-file-mb", type=int, default=None, help="largest single file it may write")
    ap.add_argument("--require", action="store_true", help="refuse to run without Landlock")
    ap.add_argument("--grace", type=float, default=50.0, help="seconds to wind down after SIGTERM (Linux)")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("no command")
    set_limits(a.oom, a.max_file_mb)
    try:
        abi = confine(a.rw, a.ro, a.rw_file, require=a.require)
    except (OSError, RuntimeError) as e:
        print(f"sandbox: {e}", file=sys.stderr, flush=True)
        return 70
    os.environ["INTERNPILOT_SANDBOX"] = f"landlock-{abi}" if abi else "none"
    if not sys.platform.startswith("linux"):
        os.execvpe(cmd[0], cmd, os.environ)
    return supervise(cmd, a.grace)


_PR_SET_CHILD_SUBREAPER = 36


def _children(me: int) -> list[int]:
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if ppid == me:
            out.append(int(d))
    return out


def sweep() -> int:
    """Kill every remaining descendant. As a subreaper, orphans (including processes that called setsid() to leave
    the process group the gateway signals) are re-parented to this launcher, so nothing the agent started outlives
    it. Returns how many were killed."""
    me, killed = os.getpid(), 0
    for _ in range(50):
        kids = _children(me)
        if not kids:
            break
        for pid in kids:
            try:
                os.kill(pid, signal.SIGKILL)
                killed += 1
            except ProcessLookupError:
                pass
        deadline = time.time() + 2
        while time.time() < deadline:
            try:
                if os.waitpid(-1, os.WNOHANG) == (0, 0):
                    time.sleep(0.02)
            except ChildProcessError:
                break
    return killed


def supervise(cmd: Sequence[str], grace: float) -> int:
    """Run the command as a child and stay as its subreaper (Linux). On SIGTERM the child gets `grace` seconds to
    wind down (the gateway's own SIGKILL comes later), then it and every leftover descendant are killed."""
    _libc().prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    pid = os.fork()
    if pid == 0:
        try:
            os.execvpe(cmd[0], list(cmd), os.environ)
        finally:
            os._exit(127)
    deadline: list[float] = []

    def on_term(signum: int, _frame: object) -> None:
        if not deadline:
            deadline.append(time.time() + grace)
        try:
            os.kill(pid, signum)  # also delivered by the gateway's group signal; harmless twice
        except ProcessLookupError:
            pass

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, on_term)
    status = None
    while status is None:
        try:
            got, st = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if got == pid:
            status = st
        elif got == 0:
            if deadline and time.time() > deadline[0]:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(0.1)
    sweep()
    if status is None:
        return 1
    return os.waitstatus_to_exitcode(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)


if __name__ == "__main__":
    sys.exit(main())
