"""Wires the agents together (one place to swap implementations)."""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Any

from .agents.application import ApplicationAgent
from .agents.discovery import DiscoveryAgent, build_sources
from .agents.matching import MatchingAgent
from .agents.profile import CandidateProfile, ProfileAgent
from .agents.resolver import QuestionResolver
from .agents.responses import ResponseAgent
from .agents.supervisor import Supervisor
from .browser import BrowserManager
from .config import Settings, load_settings
from .db import Database
from .llm import LLM


@dataclass
class Container:
    settings: Settings
    db: Database
    profile: ProfileAgent
    llm: object
    browser: BrowserManager
    discovery: DiscoveryAgent
    matching: MatchingAgent
    responses: ResponseAgent
    application: ApplicationAgent
    supervisor: Supervisor
    _mtimes: dict[str, float] = field(default_factory=dict)
    mail: Any = None  # read-only Outlook (internpilot.mail.Mail)

    @staticmethod
    def _mtime(path: str | None) -> float:
        try:
            return os.path.getmtime(path) if path else 0.0
        except OSError:
            return 0.0

    def remember_mtimes(self) -> None:
        self._mtimes = {"config": self._mtime(self.settings.config_path),
                        "profile": self._mtime(self.settings.profile_path),
                        "facts": self._mtime(self.settings.candidate_facts_path)}

    def reload_settings(self) -> None:
        """Re-read config.yaml in place: every agent holds this same Settings object."""
        if not self.settings.config_path:
            return
        new = load_settings(self.settings.config_path)
        new.forced = self.settings.forced
        new.apply_forced()
        for name in ("discovery", "targets", "matching", "application", "llm", "mail"):
            setattr(self.settings, name, getattr(new, name))
        object.__setattr__(self.settings, "_config_targets", None)
        apply_profile_targets(self.settings, self.profile.p)
        if self.llm is not None and hasattr(self.llm, "cfg"):
            self.llm.cfg = self.settings.llm
        if self.discovery.sources_browser is not None:  # type: ignore[attr-defined]
            self.discovery.sources = build_sources(self.settings,
                                                   browser_factory=self.discovery.sources_browser)  # type: ignore[attr-defined]
        if self.discovery.use_directory:
            import re

            self.discovery.wanted = re.compile(self.settings.discovery.title_must_match, re.I)
            self.discovery.seed_directory()  # boards added to config.yaml join the directory

    def reload_profile(self) -> None:
        """Re-read profile.yaml: rebuild retrieval chunks and the matcher's view of the candidate."""
        self.profile.p = CandidateProfile.load(self.settings.profile_path)
        apply_profile_targets(self.settings, self.profile.p)
        self.profile.facts_path = self.settings.candidate_facts_path
        self.profile.resume_path = self.settings.application.resume_path
        self.profile.chunks = self.profile._build_chunks()
        self.profile.invalidate_kb()
        self.profile.reload_facts()
        self.snapshot_facts()
        self.matching.__init__(self.settings, self.db, self.profile, self.llm)  # type: ignore[misc]

    def snapshot_facts(self) -> None:
        """A readable copy of everything the agent believes about you, with sources (git-ignored)."""
        try:
            self.profile.facts.snapshot(self.settings.data_path / "candidate_kb.json")
        except Exception as e:  # noqa: BLE001 - an audit copy must never stop the agent
            self.db.log(f"Could not write candidate_kb.json: {e}", "profile", "warn")

    def refresh_if_changed(self) -> list[str]:
        """Called by the supervisor before each cycle: pick up edits made from a dashboard in any process."""
        changed = []
        if self._mtime(self.settings.config_path) != self._mtimes.get("config"):
            self.reload_settings()
            changed.append("config")
        if self._mtime(self.settings.profile_path) != self._mtimes.get("profile") or \
                self._mtime(self.settings.candidate_facts_path) != self._mtimes.get("facts"):
            self.reload_profile()
            changed.append("profile")
        if changed:
            self.remember_mtimes()
            self.db.log(f"Reloaded {' and '.join(changed)}", "supervisor")
        return changed

    def human_session(self, job_id: str) -> None:
        """Headed browser for a job blocked on CAPTCHA/login; waits for the user."""
        job = self.db.get_job(job_id)
        if not job:
            return
        s = self.settings
        live = s.application.auto_submit and not s.application.dry_run
        self.application.apply(job, submit=live, human=True)


def apply_profile_targets(settings: Settings, profile: CandidateProfile) -> None:
    """Career preferences from the profile drive discovery and matching; config.yaml `targets` remain the defaults
    for anything the profile leaves empty."""
    import re

    base = getattr(settings, "_config_targets", None)
    if base is None:
        base = settings.targets.model_copy(deep=True)
        object.__setattr__(settings, "_config_targets", base)
    t = base.model_copy(deep=True)
    pr = profile.preferences
    if pr.roles:
        t.interests = list(pr.roles)
    if pr.locations:
        t.preferred_locations = list(pr.locations)
    if pr.companies:
        t.preferred_companies = list(pr.companies)
    if pr.excluded_companies:
        t.excluded_companies = sorted({*t.excluded_companies, *pr.excluded_companies})
    if pr.target_terms:
        seasons = sorted({m.group(1).lower() for x in pr.target_terms
                          if (m := re.match(r"\s*(summer|fall|autumn|spring|winter)", x, re.I))})
        years = [int(y) for x in pr.target_terms for y in re.findall(r"\b(20\d\d)\b", x)]
        if seasons:
            t.terms = seasons
        if years:
            t.target_year = min(years)
    settings.targets = t


def build(settings: Settings, llm=None, sources=None) -> Container:
    db = Database(settings.db_path)
    profile = ProfileAgent(CandidateProfile.load(settings.profile_path), db, settings.candidate_facts_path,
                           settings.application.resume_path)
    apply_profile_targets(settings, profile.p)
    if llm is None:
        llm = LLM(settings.llm, db) if settings.llm.provider != "none" else None
    browser = BrowserManager(settings.storage_state_path, headless=settings.application.headless,
                             timeout_ms=settings.application.page_timeout_ms)
    # Runway reads via its own short-lived browser so it never shares a thread with applications.
    runway_browser = BrowserManager(settings.storage_state_path, headless=True)
    srcs = sources if sources is not None else build_sources(settings, browser_factory=runway_browser.context)
    if sources is None and settings.discovery.directory:
        from .sources.community import CommunityList

        discovery = DiscoveryAgent(settings, db, srcs, directory=True,
                                   community=CommunityList(settings.data_path) if settings.discovery.community else None)
        discovery.seed_directory()
    else:
        discovery = DiscoveryAgent(settings, db, srcs)
    # None when sources were injected (tests): a settings reload then leaves them alone.
    discovery.sources_browser = runway_browser.context if sources is None else None  # type: ignore[attr-defined]
    matching = MatchingAgent(settings, db, profile, llm)
    responses = ResponseAgent(profile, db, llm)
    # One resolver for every worker: shares the candidate facts, the verified answers and the embedding cache.
    resolver = QuestionResolver(profile, responses, db, llm, embedder=matching.embedder)
    application = ApplicationAgent(settings, db, profile, responses, resolver=resolver)
    from .remote_view import RemoteViews

    application.remote_views = RemoteViews()
    c = Container(settings, db, profile, llm, browser, discovery, matching, responses, application, None)  # type: ignore[arg-type]
    c.supervisor = Supervisor(settings, db, discovery, matching, application, human_runner=c.human_session)
    c.supervisor.reloader = c.refresh_if_changed
    from .mail import Mail

    c.mail = Mail(settings, db, llm)
    c.supervisor.mail = c.mail
    c.remember_mtimes()
    c.snapshot_facts()
    return c


class AgentThread(threading.Thread):
    """Runs the supervisor loop off the main thread (used by the dashboard's Start)."""

    def __init__(self, container: Container):
        super().__init__(daemon=True)
        self.c = container

    def run(self) -> None:
        try:
            self.c.supervisor.run_forever()
        finally:
            self.c.browser.stop()
