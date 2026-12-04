"""Structured, redacted logging.

Two sinks, both passed through the same Redactor the dashboard stream uses (secrets, tokens, e-mail addresses,
phone numbers and, once the profile is loaded, the candidate's own contact details):

* the console: human-readable by default, one JSON object per line with ``--log-json`` or
  ``INTERNPILOT_LOG_FORMAT=json`` (what you want under Docker or a log shipper);
* ``data/logs/internpilot.jsonl``: always JSON, rotated at 5 MB x 3 files, so a crash or a restart can be
  investigated after the fact. The directory is under data/, which is git-ignored.

The agent's audit trail (``Database.log``) is also emitted on the ``internpilot.audit`` logger, so what the
dashboard shows is in the log file too.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import time
from pathlib import Path
from typing import Any

from .events import Redactor

_STD = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}
_redactor: Redactor = Redactor()


def set_redactor(r: Redactor) -> None:
    """Swap in a redactor that also knows the candidate's contact details (called once the profile loads)."""
    global _redactor
    _redactor = r


def _extras(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in vars(record).items() if k not in _STD and not k.startswith("_")}


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": _redactor.text(record.getMessage()),
        }
        extra = _extras(record)
        if extra:
            out.update(_redactor.value({k: v if isinstance(v, (str, int, float, bool, list, dict)) or v is None
                                        else str(v) for k, v in extra.items()}))
        if record.exc_info:
            out["exc"] = _redactor.text(self.formatException(record.exc_info))
        return json.dumps(out, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-5s %(name)s: %(message)s", "%H:%M:%S")

    def format(self, record: logging.LogRecord) -> str:
        return _redactor.text(super().format(record)) or ""


def setup_logging(level: str | int = "INFO", json_console: bool | None = None, log_dir: str | Path | None = None,
                  file_bytes: int = 5 * 2**20, backups: int = 3) -> Path | None:
    """Configure the root logger once (safe to call again: replaces InternPilot's own handlers)."""
    if json_console is None:
        json_console = os.environ.get("INTERNPILOT_LOG_FORMAT", "").lower() == "json"
    root = logging.getLogger()
    for h in [h for h in root.handlers if getattr(h, "_internpilot", False)]:
        root.removeHandler(h)
        h.close()
    root.setLevel(level if isinstance(level, int) else getattr(logging, str(level).upper(), logging.INFO))

    console = logging.StreamHandler()
    console.setFormatter(JSONFormatter() if json_console else TextFormatter())
    console._internpilot = True  # type: ignore[attr-defined]
    root.addHandler(console)

    path: Path | None = None
    if log_dir is not None:
        d = Path(log_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / "internpilot.jsonl"
        fh = logging.handlers.RotatingFileHandler(path, maxBytes=file_bytes, backupCount=backups, encoding="utf-8")
        fh.setFormatter(JSONFormatter())
        fh._internpilot = True  # type: ignore[attr-defined]
        root.addHandler(fh)
    # Third-party chatter that would drown the agent's own lines.
    for noisy in ("httpx", "httpcore", "uvicorn.access", "alembic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return path
