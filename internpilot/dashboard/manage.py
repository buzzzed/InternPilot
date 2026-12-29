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

from .. import completeness, profile_changes, resume_check, tenant
from ..agents.profile import CandidateProfile, WorkAuth
from ..agents.resolver import categorize
from ..config import Settings
from ..db import qkey
from ..models import norm_company, utcnow
from ..private_store import FILE as PRIVATE_FILE
from ..private_store import POLICIES, SELF_ID_ITEMS, PrivateStore
from ..private_store import migrate as private_migrate
from ..resumes import SECTIONS as RESUME_SECTIONS
from ..resumes import ResumeError, ResumeStore, proposals
from ..schema import applications, kb_answers
from . import queries

LIVE_PHRASE = "ENABLE LIVE SUBMISSIONS"

# Settings the dashboard may change: section -> fields. Anything else is read-only there (edit config.yaml).
EDITABLE: dict[str, set[str]] = {
    "application": {"auto_submit", "dry_run", "max_per_day", "min_seconds_between", "workers",
                    "per_domain_concurrency", "per_host_start_seconds", "max_retries", "retry_base_minutes", "headless", "human_wait_minutes",
                    "tailor", "autonomy"},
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
# Sections of the profile the dashboard may edit (profile.yaml), and the private ones kept encrypted beside it.
PROFILE_EDITABLE = {"personal", "skills", "interests", "projects", "education", "experience", "summary", "preferences",
                    "certifications", "achievements", "writing", "referrals"}
PRIVATE_SECTIONS = {"work_authorization", "self_id"}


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
    view = {sec: {k: data[sec][k] for k in sorted(fields) if not tenant.locked(sec, k)}
            for sec, fields in EDITABLE.items() if not tenant.locked(sec)}
    return {
        "settings": {sec: f for sec, f in view.items() if f},
        "caps": tenant.caps(),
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
    refused = tenant.check_patch(patch)
    if refused:
        raise ConfigError(403, refused)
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


def resumes(c) -> ResumeStore:  # noqa: ANN001
    store = ResumeStore(c.db, c.settings.application.resume_path, c.settings.data_path)
    store.bootstrap()
    return store


def private_store(c, create: bool = False) -> PrivateStore | None:  # noqa: ANN001
    if create:
        private_migrate(c.settings.profile_path)
    return PrivateStore.for_profile(c.settings.profile_path, create=create)


def self_id_view(c) -> dict[str, dict[str, Any]]:  # noqa: ANN001
    store = private_store(c)
    return store.self_id() if store else {}


def _stated_facts(c) -> list[dict[str, str]]:  # noqa: ANN001
    return [f.model_dump() for f in c.profile.facts.stated.facts]


def saved_answers(c) -> list[dict[str, Any]]:  # noqa: ANN001
    """Every saved answer, newest first. Sensitive answers are shown to you (you are signed in) but never logged."""
    out = []
    for r in c.db.kb_all():
        scope = r.get("scope") or "general"
        out.append({"key": r["qkey"], "question": r["question"], "normalized": qkey(r["question"]),
                    "answer": r["answer"], "category": r.get("category") or categorize(r["question"]),
                    "scope": scope, "company": scope.split(":", 1)[1] if scope.startswith("company:") else "",
                    "reusable": bool(r.get("reusable", 1)), "sensitive": bool(r.get("sensitive")),
                    "enabled": r.get("enabled") is None or bool(r.get("enabled")),
                    "source": r.get("source") or "", "verified_at": r.get("verified_at") or r.get("updated_at"),
                    "expires_at": r.get("expires_at")})
    out.sort(key=lambda r: r["verified_at"] or "", reverse=True)
    return out


def profile_view(c) -> dict[str, Any]:  # noqa: ANN001
    p = c.profile.p
    resume = Path(c.settings.application.resume_path)
    store = resumes(c)
    sid = self_id_view(c)
    prof = p.model_dump(mode="json", exclude={"eeo"})  # self-identification is returned separately, with policies
    open_q = []
    try:
        open_q = [{"id": q["id"], "question": q["question"], "field_type": q["field_type"], "options": q["options"],
                   "applications": len(q["job_ids"]), "companies": q["companies"], "category": q["category"],
                   "reason": q["reason"], "sensitive": q.get("sensitive", q["reason"] in {"sensitive", "attestation"}),
                   "scope": q["scope"], **{k: q[k] for k in ("proposed", "why") if k in q}}
                  for q in queries.questionnaire(c.db, c.application.resolver)]
    except Exception:  # noqa: BLE001 - the checklist must not fail because of a paused application
        open_q = []
    return {
        "profile": prof,
        "editable": sorted(PROFILE_EDITABLE | PRIVATE_SECTIONS),
        "self_id": sid,
        "facts": _stated_facts(c),
        "encrypted": PrivateStore.for_profile(c.settings.profile_path) is not None,
        "resume": {"exists": resume.exists(), "name": resume.name,
                   "bytes": resume.stat().st_size if resume.exists() else 0,
                   "modified": resume.stat().st_mtime if resume.exists() else None,
                   # The exact file every application uploads, and whether profile.yaml still matches it.
                   "sha256": c.profile.resume_sha256() if resume.exists() else None,
                   "check": _resume_check(c, resume)},
        "resumes": [{k: r[k] for k in ("id", "filename", "bytes", "uploaded_at", "active", "sha256",
                                       "extracted_at", "extract_model", "extract_error")} for r in store.rows()],
        "completeness": completeness.check(p, resume.exists(), sid, open_q),
        "rescore_pending": profile_changes.rescore_pending(c.db),
        "kb": c.db.kb_all(),
    }


def _after_change(c, sections: set[str]) -> dict[str, Any]:  # noqa: ANN001
    """Make the running agent see the change now, retire answers written from the old facts, and ask for a
    re-score when the change can affect matching (run by the agent once edits are quiet)."""
    c.reload_profile()
    c.remember_mtimes()
    out: dict[str, Any] = profile_changes.clear_generated(c.db)
    rescore = bool(sections & profile_changes.RESCORE_SECTIONS)
    if rescore:
        profile_changes.request_rescore(c.db)
    out["rescore_requested"] = rescore
    c.profile.invalidate_kb()
    out.update(profile_changes.resolve_open_questions(c.db, c.profile))
    return out


def update_profile(c, section: str, value: Any) -> dict[str, Any]:  # noqa: ANN001
    if section in PRIVATE_SECTIONS:
        return update_private(c, section, value)
    if section not in PROFILE_EDITABLE:
        raise ConfigError(400, f"'{section}' can't be edited here")
    path = Path(c.settings.profile_path)
    raw = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    raw[section] = value
    try:
        CandidateProfile.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(422, [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]) from e
    if path.exists():
        _backup(path, c.settings.data_path, "profile")
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    os.chmod(path, 0o600)
    out = _after_change(c, {section})
    c.db.log(f"Profile section '{section}' updated", "dashboard")
    return {**profile_view(c), "invalidated": out}


def update_private(c, section: str, value: Any) -> dict[str, Any]:  # noqa: ANN001
    """Work authorization and self-identification: validated, then stored encrypted (never in profile.yaml)."""
    store = private_store(c, create=True)
    if store is None:
        raise ConfigError(503, "No encryption key is available, so this sensitive section can't be stored safely")
    if section == "work_authorization":
        try:
            clean = WorkAuth.model_validate(value or {}).model_dump(mode="json")
        except ValidationError as e:
            raise ConfigError(422, [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]) from e
        store.update("work_authorization", clean)
    else:  # self_id
        if not isinstance(value, dict):
            raise ConfigError(422, "self-identification must be an object")
        items: dict[str, dict[str, Any]] = {}
        for k, v in value.items():
            if k not in SELF_ID_ITEMS or not isinstance(v, dict) or v.get("policy") not in POLICIES:
                raise ConfigError(422, f"invalid self-identification item: {k}")
            if v["policy"] == "answer" and v.get("value") in (None, ""):
                raise ConfigError(422, f"choose an answer for {k}, or pick Decline or Ask me")
            items[k] = {"value": v.get("value") if v["policy"] == "answer" else None, "policy": v["policy"]}
        store.update("self_id", items)
    out = _after_change(c, {section})
    c.db.log(f"Private profile section '{section}' updated", "dashboard")  # never the values
    return {**profile_view(c), "invalidated": out}


def update_facts(c, facts: list[dict[str, str]]) -> dict[str, Any]:  # noqa: ANN001
    """Facts you stated that the resume doesn't cover (candidate.yaml): languages, availability, GPA notes..."""
    from ..agents.candidate import CandidateFacts

    path = Path(c.settings.candidate_facts_path)
    raw = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    raw["facts"] = [{"topic": f["topic"], "text": f["text"], "source": f.get("source") or "user"}
                    for f in facts if f.get("topic") and f.get("text")]
    try:
        CandidateFacts.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(422, [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]) from e
    if path.exists():
        _backup(path, c.settings.data_path, "candidate")
    _atomic_write(path, yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    os.chmod(path, 0o600)
    out = _after_change(c, {"facts"})
    return {**profile_view(c), "invalidated": out}


# ------------------------------------------------------------------ resumes
def upload_resume(c, data: bytes, filename: str = "resume.pdf") -> dict[str, Any]:  # noqa: ANN001
    try:
        row = resumes(c).upload(data, filename)
    except ResumeError as e:
        raise ConfigError(e.status, e.detail) from e
    out = _after_change(c, set())  # answers and cover letters may quote the resume
    c.db.log("Resume uploaded and made active", "dashboard")
    return {**profile_view(c), "uploaded": row["id"], "invalidated": out}


def replace_resume(c, data: bytes) -> dict[str, Any]:  # noqa: ANN001 - the original endpoint's name
    return upload_resume(c, data)


def activate_resume(c, rid: int) -> dict[str, Any]:  # noqa: ANN001
    try:
        resumes(c).activate(rid)
    except ResumeError as e:
        raise ConfigError(e.status, e.detail) from e
    out = _after_change(c, set())
    return {**profile_view(c), "invalidated": out}


def delete_resume(c, rid: int) -> dict[str, Any]:  # noqa: ANN001
    try:
        resumes(c).delete(rid)
    except ResumeError as e:
        raise ConfigError(e.status, e.detail) from e
    return profile_view(c)


def resume_review(c, rid: int, force: bool = False) -> dict[str, Any]:  # noqa: ANN001
    """What the resume says, next to the profile, section by section. Nothing is written."""
    store = resumes(c)
    try:
        got = store.extract(rid, c.llm, force=force)
    except ResumeError as e:
        raise ConfigError(e.status, e.detail) from e
    prof = c.profile.p.model_dump(mode="json", exclude={"eeo", "work_authorization"})
    return {"id": rid, "model": got["model"], "error": got["error"], "extract": got["extract"],
            "sections": proposals(got["extract"], prof)}


def resume_apply(c, rid: int, sections: list[str]) -> dict[str, Any]:  # noqa: ANN001
    """Write the accepted sections of the resume's version into the profile."""
    bad = [s for s in sections if s not in RESUME_SECTIONS]
    if bad:
        raise ConfigError(400, f"unknown sections: {bad}")
    review = resume_review(c, rid)
    path = Path(c.settings.profile_path)
    raw = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    for s in sections:
        raw[s] = review["sections"][s]["proposed"]
    try:
        CandidateProfile.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(422, [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]) from e
    if path.exists():
        _backup(path, c.settings.data_path, "profile")
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    os.chmod(path, 0o600)
    out = _after_change(c, set(sections))
    c.db.log(f"Profile updated from the resume: {', '.join(sections)}", "dashboard")
    return {**profile_view(c), "invalidated": out}


# ------------------------------------------------------------------ saved answers
def save_answer(c, body: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN001
    q, a = (body.get("question") or "").strip(), (body.get("answer") or "").strip()
    if not q or not a:
        raise ConfigError(400, "a saved answer needs a question and an answer")
    cat = body.get("category") or categorize(q)
    company = (body.get("company") or "").strip()
    scope = f"company:{norm_company(company)}" if company else "general"
    old = body.get("key")
    if old and old != c.db.kb_key(q, scope):
        c.db.kb_delete(old)  # the question or its employer changed: one entry, not two
    key = c.db.kb_put(q, a, source=body.get("source") or "user", category=cat, scope=scope,
                      reusable=bool(body.get("reusable", scope == "general")),
                      sensitive=body.get("sensitive"), enabled=bool(body.get("enabled", True)),
                      expires_at=body.get("expires_at") or None)
    _after_change(c, set())
    return {"ok": True, "key": key, "answers": saved_answers(c)}


def set_answer_enabled(c, key: str, enabled: bool) -> dict[str, Any]:  # noqa: ANN001
    if not c.db.kb_set_enabled(key, enabled):
        raise ConfigError(404, "no such saved answer")
    c.profile.invalidate_kb()
    return {"ok": True, "answers": saved_answers(c)}


# ------------------------------------------------------------------ export and delete
def export_profile(c) -> bytes:  # noqa: ANN001
    """Everything stored about you, as a zip: profile, stated facts, private sections (decrypted), saved answers
    and every resume version."""
    import io
    import json
    import zipfile

    buf = io.BytesIO()
    s = c.settings
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, path in (("profile.yaml", Path(s.profile_path)), ("candidate.yaml", Path(s.candidate_facts_path))):
            if path.exists():
                z.writestr(name, path.read_text())
        store = private_store(c)
        z.writestr("private.json", json.dumps(store.load() if store else {}, indent=2))
        z.writestr("saved_answers.json", json.dumps(saved_answers(c), indent=2))
        rs = resumes(c)
        for r in rs.rows():
            f = rs.file(r)
            if f.exists():
                z.writestr(f"resumes/{r['id']}-{r['filename']}", f.read_bytes())
    c.db.log("Profile exported", "dashboard")
    return buf.getvalue()


DELETE_PHRASE = "DELETE MY PROFILE"


def delete_profile(c, confirm: str) -> dict[str, Any]:  # noqa: ANN001
    """Erase the candidate profile: profile and stated facts, private sections, saved answers, every resume, and
    generated answers. Application history stays (it is the record of what was sent) unless deleted separately.
    The agent cannot apply until a new profile is complete."""
    if confirm != DELETE_PHRASE:
        raise ConfigError(400, f"type {DELETE_PHRASE} to confirm")
    s = c.settings
    out = {"resumes": resumes(c).wipe()}
    for path in (Path(s.profile_path), Path(s.candidate_facts_path), Path(s.profile_path).parent / PRIVATE_FILE,
                 s.data_path / "candidate_kb.json"):
        path.unlink(missing_ok=True)
    with c.db._tx() as conn:
        out["saved_answers"] = conn.execute(delete(kb_answers)).rowcount
    out.update(profile_changes.clear_generated(c.db, matching=True))
    c.reload_profile()
    c.remember_mtimes()
    c.db.log("Candidate profile deleted by the user", "dashboard", "warn")
    return {"ok": True, "deleted": out}
