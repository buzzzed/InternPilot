"""Cost-aware routing across four tiers.

Tier 0 is deterministic code (profile facts, the database, ATS adapters, rules, verified-answer reuse). It runs in
the agents before any model is considered, and `count_op` records how often it settles the work. Tiers 1-3 are the
cheap, mid and frontier models of the configured provider profile. A task starts at its policy's tier and moves up
only when the answer fails the caller's deterministic validation (grounding, format, schema), never because a model
says it is unsure. The starting tier rises with a complexity hint from the caller and with a measured history of
failed validation for that task; the per-application and frontier budgets cap how far it may climb.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from .registry import Registry


@dataclass(frozen=True)
class TaskPolicy:
    tier: int              # starting tier
    max_tier: int          # highest tier a failed validation may escalate to
    max_tokens: int        # output cap, reasoning included
    effort: str | None     # reasoning effort where the provider supports it
    agent: str             # dashboard grouping
    application: bool      # counts against the per-application budget and step limit


POLICIES: dict[str, TaskPolicy] = {
    "classify": TaskPolicy(1, 1, 256, "low", "mail", False),
    "matching": TaskPolicy(1, 1, 3000, "low", "matching", False),
    "extract": TaskPolicy(1, 2, 4000, "low", "profile", False),
    "resume_extract": TaskPolicy(1, 2, 12000, "low", "profile", False),
    "resolve": TaskPolicy(1, 2, 1200, "low", "application", True),
    "form_plan": TaskPolicy(1, 2, 2000, "low", "application", True),
    "response": TaskPolicy(1, 3, 1200, "medium", "writing", True),
    "essay": TaskPolicy(1, 3, 1500, "medium", "writing", True),
    "cover_letter": TaskPolicy(2, 3, 2000, "medium", "writing", True),
    "employer_brief": TaskPolicy(1, 1, 1500, "low", "research", False),
    "outreach": TaskPolicy(2, 3, 1500, "medium", "outreach", False),
    "recruiter_research": TaskPolicy(2, 2, 16000, "medium", "outreach", False),
    "eval": TaskPolicy(1, 3, 2000, "low", "benchmark", False),
}
DEFAULT_POLICY = TaskPolicy(2, 3, 4000, None, "other", False)
# What the code routed before this layer (decision 072): the baseline for "savings" on the cost dashboard.
BASELINE_MODEL = {"matching": "claude-haiku-5-5", "extract": "claude-haiku-5-5", "classify": "claude-haiku-5-5",
                  "resolve": "claude-haiku-5-5", "resume_extract": "claude-opus-5-5"}
BASELINE_DEFAULT = "claude-opus-5-5"
LEGACY_ROUTE = {"fast": 1, "mid": 2, "capable": 3}


def policy(purpose: str) -> TaskPolicy:
    return POLICIES.get(purpose, DEFAULT_POLICY)


def agent_of(purpose: str) -> str:
    return policy(purpose).agent


class Breaker:
    """Per-provider circuit breaker: after `threshold` consecutive failures the provider is skipped for a cool-down
    that doubles on every re-trip (60 s up to 15 min), so an outage never turns into a retry storm."""

    def __init__(self, threshold: int = 5, base_s: float = 60.0, max_s: float = 900.0):
        self.threshold, self.base_s, self.max_s = threshold, base_s, max_s
        self._fail: dict[str, int] = {}
        self._open_until: dict[str, float] = {}
        self._trips: dict[str, int] = {}
        self._lock = threading.Lock()

    def allow(self, provider: str) -> bool:
        with self._lock:
            return time.monotonic() >= self._open_until.get(provider, 0.0)

    def success(self, provider: str) -> None:
        with self._lock:
            self._fail[provider] = 0
            self._trips[provider] = 0

    def failure(self, provider: str) -> bool:
        """Record a failure; True when this one opened the circuit."""
        with self._lock:
            n = self._fail.get(provider, 0) + 1
            self._fail[provider] = n
            if n < self.threshold:
                return False
            trips = self._trips.get(provider, 0)
            self._open_until[provider] = time.monotonic() + min(self.max_s, self.base_s * 2 ** trips)
            self._trips[provider] = trips + 1
            self._fail[provider] = 0
            return True

    def state(self) -> dict[str, float]:
        now = time.monotonic()
        with self._lock:
            return {p: round(t - now, 1) for p, t in self._open_until.items() if t > now}


class Router:
    def __init__(self, registry: Registry, profile: str = "anthropic", tiers: dict[int, str] | None = None,
                 routes: dict[str, str] | None = None, min_pass_rate: float = 0.5, min_samples: int = 20):
        self.registry = registry
        self.tiers = registry.tier_models(profile, tiers)
        self.routes = routes or {}
        self.min_pass_rate, self.min_samples = min_pass_rate, min_samples

    def model_for(self, purpose: str) -> str:
        """The first model a call for `purpose` would use (no history, no complexity)."""
        plan = self.plan(purpose)
        return plan[0][1] if plan else self.tiers[policy(purpose).tier]

    def plan(self, purpose: str, complexity: int = 0, stats: dict[str, tuple[int, int]] | None = None,
             usable=lambda model: True) -> list[tuple[int, str]]:
        """Ordered (tier, model) attempts. A route naming a model id pins the task to that model (no escalation)."""
        pol = policy(purpose)
        route = self.routes.get(purpose)
        if route and route not in LEGACY_ROUTE:
            return [(self.registry.get(route).tier, route)] if usable(route) else []
        start = LEGACY_ROUTE.get(route or "", pol.tier)
        top = max(pol.max_tier, start)
        start = max(start, min(top, complexity))
        start = self._adapt(start, top, stats or {})
        out: list[tuple[int, str]] = []
        for tier in range(start, top + 1):
            model = self.tiers.get(tier)
            if model and usable(model) and all(m != model for _, m in out):
                out.append((tier, model))
        return out

    def _adapt(self, start: int, top: int, stats: dict[str, tuple[int, int]]) -> int:
        """Skip a tier whose model has failed validation for this task more often than not (on enough samples)."""
        while start < top:
            n, ok = stats.get(self.tiers.get(start, ""), (0, 0))
            if n >= self.min_samples and ok / n < self.min_pass_rate:
                start += 1
            else:
                break
        return start
