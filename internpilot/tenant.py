"""Limits the multi-user gateway places on one person's agent (internpilot/gateway).

The gateway starts each beta user's agent with INTERNPILOT_TENANT_POLICY, a JSON object:

    {"role": "user", "locked": ["llm", "discovery", "mail.client_id"], "caps": {"application.max_per_day": 15}}

* locked: settings sections ("llm") or single fields ("mail.client_id") the dashboard may not change.
* caps: upper bounds on numeric settings. They apply to whatever config.yaml says, at every load and reload, so an
  edited file cannot raise them either.

Without the variable (a personal install, or the owner's own agent) nothing is locked or capped.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any


@lru_cache(maxsize=1)
def _load(raw: str) -> dict[str, Any]:
    try:
        p = json.loads(raw) if raw else {}
    except ValueError:
        p = {}
    return p if isinstance(p, dict) else {}


def policy() -> dict[str, Any]:
    return _load(os.environ.get("INTERNPILOT_TENANT_POLICY", ""))


def is_tenant() -> bool:
    return bool(policy())


def locked(section: str, field: str | None = None) -> bool:
    lk = set(policy().get("locked") or [])
    return section in lk or (field is not None and f"{section}.{field}" in lk)


def caps() -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in (policy().get("caps") or {}).items():
        if isinstance(v, (int, float)) and "." in k:
            out[k] = float(v)
    return out


def apply_caps(settings: Any) -> None:
    """Lower any capped setting that is above its cap (never raises one)."""
    for key, cap in caps().items():
        sec, field = key.split(".", 1)
        obj = getattr(settings, sec, None)
        if obj is None or not hasattr(obj, field):
            continue
        cur = getattr(obj, field)
        if isinstance(cur, bool) or not isinstance(cur, (int, float)):
            continue
        if cur > cap:
            setattr(obj, field, type(cur)(cap))


# Changes that only make the agent safer pass even a locked field: the dashboard's "Auto Submit off" sends both.
SAFER = {("application", "dry_run"): True, ("application", "auto_submit"): False}


def check_patch(patch: dict[str, dict[str, Any]]) -> str | None:
    """Why this settings change is refused, or None."""
    lim = caps()
    for sec, fields in patch.items():
        for k, v in fields.items():
            if (sec, k) in SAFER and v is SAFER[(sec, k)]:
                continue
            if locked(sec, k):
                return f"{sec}.{k} is managed by the beta administrator"
            cap = lim.get(f"{sec}.{k}")
            if cap is not None and isinstance(v, (int, float)) and not isinstance(v, bool) and v > cap:
                return f"{sec}.{k} can be at most {cap:g} during the beta"
    return None
