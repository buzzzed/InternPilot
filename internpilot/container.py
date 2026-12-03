"""Wires the agents together (one place to swap implementations)."""
from __future__ import annotations

import threading
from dataclasses import dataclass

from .agents.application import ApplicationAgent
from .agents.discovery import DiscoveryAgent, build_sources
from .agents.matching import MatchingAgent
from .agents.profile import CandidateProfile, ProfileAgent
from .agents.responses import ResponseAgent
from .agents.supervisor import Supervisor
from .browser import BrowserManager
from .config import Settings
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

    def human_session(self, job_id: str) -> None:
        """Headed browser for a job blocked on CAPTCHA/login; waits for the user."""
        job = self.db.get_job(job_id)
        if not job:
            return
        s = self.settings
        hb = BrowserManager(s.storage_state_path, headless=False, timeout_ms=s.application.page_timeout_ms)
        agent = ApplicationAgent(s, self.db, self.profile, self.responses, hb)
        try:
            live = s.application.auto_submit and not s.application.dry_run
            agent.apply(job, submit=live, human=True)
        finally:
            hb.stop()


def build(settings: Settings, llm=None, sources=None) -> Container:
    db = Database(settings.db_path)
    profile = ProfileAgent(CandidateProfile.load(settings.profile_path), db)
    if llm is None:
        llm = LLM(settings.llm, db) if settings.llm.provider != "none" else None
    browser = BrowserManager(settings.storage_state_path, headless=settings.application.headless,
                             timeout_ms=settings.application.page_timeout_ms)
    # Runway reads via its own short-lived browser so it never shares a thread with applications.
    runway_browser = BrowserManager(settings.storage_state_path, headless=True)
    srcs = sources if sources is not None else build_sources(settings, browser_factory=runway_browser.context)
    discovery = DiscoveryAgent(settings, db, srcs)
    matching = MatchingAgent(settings, db, profile, llm)
    responses = ResponseAgent(profile, db, llm)
    application = ApplicationAgent(settings, db, profile, responses, browser)
    c = Container(settings, db, profile, llm, browser, discovery, matching, responses, application, None)  # type: ignore[arg-type]
    c.supervisor = Supervisor(settings, db, discovery, matching, application, human_runner=c.human_session)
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
