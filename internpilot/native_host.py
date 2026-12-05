"""Chrome native messaging host for the InternPilot extension.

Chrome starts this program only for the extension listed in its host manifest (allowed_origins), talking over
stdin/stdout: each message is a 4-byte little-endian length followed by UTF-8 JSON. It does two things:

  {"cmd": "hello"}  ->  where the local backend listens and the token the extension must send to it
  {"cmd": "start"}  ->  asks launchd to start the background service if it is not running

It never reads or returns anything else (no profile, no credentials, no application data). `scripts/install.sh`
registers it; the wrapper it writes runs this module from the repository with the project's virtualenv.
"""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, BinaryIO

HOST_NAME = "com.internpilot.host"
SERVICE_LABEL = "com.internpilot.agent"
MAX_MESSAGE = 64 * 1024


def read_message(stream: BinaryIO) -> dict[str, Any] | None:
    raw = stream.read(4)
    if len(raw) < 4:
        return None
    (n,) = struct.unpack("<I", raw)
    if n > MAX_MESSAGE:
        raise ValueError("message too large")
    msg = json.loads(stream.read(n).decode("utf-8"))
    return msg if isinstance(msg, dict) else {}


def write_message(stream: BinaryIO, obj: dict[str, Any]) -> None:
    data = json.dumps(obj).encode("utf-8")
    stream.write(struct.pack("<I", len(data)))
    stream.write(data)
    stream.flush()


def _settings() -> Any:
    from .config import load_settings

    cfg = os.environ.get("INTERNPILOT_CONFIG", "config.yaml")
    return load_settings(cfg if Path(cfg).exists() else "config.example.yaml")


def handle(msg: dict[str, Any]) -> dict[str, Any]:
    cmd = msg.get("cmd")
    if cmd == "hello":
        from .dashboard.security import load_secret

        s = _settings()
        return {"ok": True, "base": f"http://127.0.0.1:{s.dashboard_port}",
                "token": load_secret(s.data_path, ".extension_token")}
    if cmd == "start":
        if sys.platform != "darwin":
            return {"ok": False, "error": "background service is managed by launchd on macOS only"}
        r = subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{SERVICE_LABEL}"],
                           capture_output=True, text=True, timeout=10)
        return {"ok": r.returncode == 0, "error": (r.stderr or r.stdout).strip()[:200] or None}
    return {"ok": False, "error": "unknown command"}


def main() -> int:
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        try:
            msg = read_message(stdin)
        except (ValueError, json.JSONDecodeError):
            write_message(stdout, {"ok": False, "error": "bad message"})
            return 1
        if msg is None:
            return 0
        try:
            write_message(stdout, handle(msg))
        except Exception as e:  # noqa: BLE001 - always answer; Chrome shows nothing useful otherwise
            write_message(stdout, {"ok": False, "error": f"{type(e).__name__}"})


if __name__ == "__main__":
    sys.exit(main())
