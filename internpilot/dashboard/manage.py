"""Configuration and candidate-profile management for the dashboard.

Writes are atomic (temp file + rename), keep the previous version in data/backups/, and are validated against the
same Pydantic models the agent loads, so the dashboard can never save something the agent would refuse.

Live submissions have their own gate: turning them on needs the operating rules below, plus a typed confirmation
when done through the raw settings API. The Auto Submit switch (side panel, Explore, Settings) is that confirmation
itself, and it only makes submissions possible: a job is submitted only if an Apply click made while it was on
authorized it. Turning it off is always allowed and withdraws every authorization not used yet.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from sqlalchemy import delete, func, select

from .. import resume_check
from ..agents.profile import CandidateProfile
from ..config import Settings
from ..models import JobStatus, utcnow
from ..schema import answer_cache, applications, llm_cache

LIVE_PHRASE = "ENABLE LIVE SUBMISSIONS"

# Settings the dashboard may change: section -> fields. Anything else is read-only there (edit config.yaml).
EDITABLE: dict[str, set[str]] = {
    "application": {"auto_submit", "dry_run", "max_per_day", "min_seconds_between", "workers",
                    "per_domain_concurrency", "per_host_start_seconds", "max_retries", "retry_base_minutes", "headless", "human_wait_minutes"},
    "matching": {"priority_threshold", "auto_apply_threshold", "auto_queue", "review_threshold", "use_llm", "llm_band_low",
                 "llm_band_high"},
    "llm": {"model", "fast_model", "daily_budget_usd", "routes", "cache", "compress_context"},
    "discovery": {"interval_minutes", "greenhouse_boards", "lever_companies", "ashby_orgs", "max_age_days"},
    "targets": {"preferred_locations", "excluded_companies", "preferred_companies", "interests", "terms",
                "target_year", "countries_allowed"},
    "mail": {"provider", "client_id", "tenant", "google_client_id", "poll_seconds"},
}
LIMITS = {("application", "workers"): (1, 8), ("application", "per_domain_concurrency"): (1, 4),
          ("application", "max_per_day"): (0, 100), ("application", "per_host_start_seconds"): (0, 600), ("application", "max_retries"): (0, 10),
          ("llm", "daily_budget_usd"): (0, 50), ("discovery", "interval_minutes"): (5, 1440),
          ("mail", "poll_seconds"): (30, 3600)}
# Sections of the profile the dashboard may edit. Identity, work authorization and EEO answers are personal
# attestations: they are shown read-only and changed only in data/profile.yaml.
PROFILE_EDITABLE = {"skills", "interests", "projects", "education", "experience", "summary", "preferences"}


class ConfigError(ValueError):
    def __init__(self, status: int, detail: Any):
        super().__init__(str(detail))
        self.status, self.detail = status, detail


def _backup(path: Path, data_dir: Path, prefix: str) -> Path | None:
    if not path.exists():
        return None
    d = data_dir / "backups"
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}"
    shutil.copy2(path, dst)
    os.chmod(dst, 0o600)
    return dst


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ------------------------------------------------------------------ configuration

def config_view(c) -> dict[str, Any]:  # noqa: ANN001
    s: Settings = c.settings
    data = s.model_dump(mode="json")
    return {
        "settings": {sec: {k: data[sec][k] for k in sorted(fields)} for sec, fields in EDITABLE.items()},
        "readonly": {"llm_provider": s.llm.provider, "dashboard_host": s.dashboard_host,
                     "config_path": s.config_path, "forced": dict(s.forced)},
        "live": s.application.auto_submit and not s.application.dry_run,
        "live_gate": live_gate(c, None),
        "live_phrase": LIVE_PHRASE,
    }


def live_gate(c, proposed: Settings | None) -> list[str]:  # noqa: ANN001
    """Reasons live submissions may not be switched on now (empty list: allowed)."""
    s = proposed or c.settings
    problems = []
    if c.settings.forced.get("dry_run"):
        problems.append("the agent was started with --dry-run (or INTERNPILOT_DRY_RUN=1)")
    since = (utcnow() - timedelta(days=14)).isoformat()
    ok = c.db._one(select(func.count().label("n")).select_from(applications).where(
        applications.c.status == "dry_run_ok", applications.c.started_at >= since))["n"]
    if not ok:
        problems.append("no successful dry run in the last 14 days")
    if not 0 < s.application.max_per_day <= 50:
        problems.append("set a daily application limit between 1 and 50")
    if s.llm.daily_budget_usd <= 0:
        problems.append("set a daily API spending limit")
    return problems


def set_auto_submit(c, on: bool) -> dict[str, Any]:  # noqa: ANN001
    """The Auto Submit switch. On: live submissions for jobs you then Apply to. Off: back to dry run, and every
    unused authorization is withdrawn, so nothing already queued is submitted."""
    if on:
        problems = live_gate(c, None)
        if problems:
            raise ConfigError(409, {"message": "Auto Submit stays off", "reasons": problems})
        return update_config(c, {"application": {"auto_submit": True, "dry_run": False}}, confirm=LIVE_PHRASE)
    return update_config(c, {"application": {"auto_submit": False, "dry_run": True}})


def update_config(c, patch: dict[str, dict[str, Any]], confirm: str | None = None) -> dict[str, Any]:  # noqa: ANN001
    s: Settings = c.settings
    for sec, fields in patch.items():
        if sec not in EDITABLE:
            raise ConfigError(400, f"section '{sec}' cannot be changed from the dashboard")
        bad = set(fields) - EDITABLE[sec]
        if bad:
            raise ConfigError(400, f"{sec}.{', '.join(sorted(bad))} cannot be changed from the dashboard")
        for k, v in fields.items():
            lim = LIMITS.get((sec, k))
            if lim and isinstance(v, (int, float)) and not lim[0] <= v <= lim[1]:
                raise ConfigError(422, f"{sec}.{k} must be between {lim[0]} and {lim[1]}")
    merged = s.model_dump(mode="json")
    for sec, fields in patch.items():
        merged[sec].update(fields)
    try:
        new = Settings.model_validate(merged)
    except ValidationError as e:
        raise ConfigError(422, [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]) from e
    m = new.matching
    if not m.review_threshold <= m.auto_apply_threshold <= m.priority_threshold:
        raise ConfigError(422, "thresholds must satisfy review ≤ auto-apply ≤ priority")
    was_live = s.application.auto_submit and not s.application.dry_run
    will_live = new.application.auto_submit and not new.application.dry_run
    if will_live and not was_live:
        problems = live_gate(c, new)
        if confirm != LIVE_PHRASE:
            problems.insert(0, f"type '{LIVE_PHRASE}' to confirm")
        if problems:
            raise ConfigError(409, {"message": "live submissions stay off", "reasons": problems})
    if was_live and not will_live:
        # Before the file is written: an application about to click Submit re-checks its authorization.
        n = c.db.revoke_authorizations("Auto Submit turned off")
        if n:
            c.db.log(f"Auto Submit off: withdrew {n} unused submit authorization(s)", "dashboard", "warn")

    if s.config_path:
        path = Path(s.config_path)
        raw = yaml.safe_load(path.read_text()) if path.exists() else {}
        raw = raw or {}
        for sec, fields in patch.items():
            raw.setdefault(sec, {})
            raw[sec].update(fields)
        _backup(path, s.data_path, "config")
        _atomic_write(path, yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    for sec in patch:
        setattr(s, sec, getattr(new, sec))
    s.apply_forced()
    if c.llm is not None and hasattr(c.llm, "cfg"):
        c.llm.cfg = s.llm
    c.remember_mtimes()
    c.db.log(f"Settings changed from the dashboard: {', '.join(f'{a}.{b}' for a in patch for b in patch[a])}"
             + (" — LIVE SUBMISSIONS ENABLED" if will_live and not was_live else ""), "dashboard",
             "warn" if will_live != was_live else "info")
    return config_view(c)


# ------------------------------------------------------------------ candidate profile

_CHECK_CACHE: dict[tuple, dict[str, Any]] = {}


def _resume_check(c, resume: Path) -> dict[str, Any] | None:  # noqa: ANN001
    if not resume.exists():
        return None
    key = (str(resume), resume.stat().st_mtime, resume.stat().st_size, c.profile.fingerprint)
    if key not in _CHECK_CACHE:
        _CHECK_CACHE.clear()
        _CHECK_CACHE[key] = resume_check.check(c.profile.p, resume_check.resume_text(resume))
    return _CHECK_CACHE[key]


def profile_view(c) -> dict[str, Any]:  # noqa: ANN001
    p = c.profile.p
    resume = Path(c.settings.application.resume_path)
    return {
        "profile": p.model_dump(mode="json"),
        "editable": sorted(PROFILE_EDITABLE),
        "resume": {"exists": resume.exists(), "name": resume.name,
                   "bytes": resume.stat().st_size if resume.exists() else 0,
                   "modified": resume.stat().st_mtime if resume.exists() else None,
                   # The exact file every application uploads, and whether profile.yaml still matches it.
                   "sha256": c.profile.resume_sha256() if resume.exists() else None,
                   "check": _resume_check(c, resume)},
        "kb": c.db.kb_all(),
    }


def invalidate_after_profile_change(c, rescore: bool = True) -> dict[str, int]:  # noqa: ANN001
    """Verified facts changed: generated answers and match evaluations built on the old facts are stale."""
    with c.db._tx() as conn:
        answers = conn.execute(delete(answer_cache)).rowcount
        cached = conn.execute(delete(llm_cache).where(
            llm_cache.c.purpose.in_(("matching", "response", "cover_letter")))).rowcount
    n = 0
    if rescore:
        for j in c.db.list_jobs(status=[JobStatus.QUEUED_AUTO.value, JobStatus.QUEUED_REVIEW.value,
                                        JobStatus.SKIPPED.value, JobStatus.REJECTED.value], limit=10000):
            c.db.set_job_status(j.id, JobStatus.NEW, reason="profile changed: re-score")
            n += 1
    c.profile.invalidate_kb()
    return {"generated_answers_cleared": answers, "llm_cache_cleared": cached, "jobs_to_rescore": n}


def update_profile(c, section: str, value: Any) -> dict[str, Any]:  # noqa: ANN001
    if section not in PROFILE_EDITABLE:
        raise ConfigError(400, f"'{section}' is read-only here: edit data/profile.yaml")
    path = Path(c.settings.profile_path)
    raw = yaml.safe_load(path.read_text()) or {}
    raw[section] = value
    try:
        CandidateProfile.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(422, [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]) from e
    _backup(path, c.settings.data_path, "profile")
    _atomic_write(path, yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    c.reload_profile()
    c.remember_mtimes()
    out = invalidate_after_profile_change(c)
    c.db.log(f"Profile section '{section}' updated; {out['jobs_to_rescore']} jobs will be re-scored", "dashboard")
    return {**profile_view(c), "invalidated": out}


def replace_resume(c, data: bytes) -> dict[str, Any]:  # noqa: ANN001
    if not data.startswith(b"%PDF-"):
        raise ConfigError(422, "the resume must be a PDF")
    if len(data) > 10 * 1024 * 1024:
        raise ConfigError(413, "the resume must be under 10 MB")
    path = Path(c.settings.application.resume_path)
    _backup(path, c.settings.data_path, "resume")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".resume.")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    out = invalidate_after_profile_change(c, rescore=False)  # cover letters and answers may quote the resume
    c.db.log("Resume replaced from the dashboard", "dashboard")
    return {**profile_view(c), "invalidated": out}
