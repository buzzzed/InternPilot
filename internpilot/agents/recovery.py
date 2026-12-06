"""Error Recovery Agent: bounded retries, exponential backoff, circuit breaking."""
from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TypeVar

import httpx

T = TypeVar("T")


class TransientError(Exception):
    """Retryable: timeouts, 5xx, connection resets, rate limits."""


class PermanentError(Exception):
    """Not retryable: 4xx, validation, missing data."""


def classify(exc: BaseException) -> type[Exception]:
    name = type(exc).__name__
    if isinstance(exc, TransientError):
        return TransientError
    if isinstance(exc, PermanentError):
        return PermanentError
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return TransientError if code == 429 or code >= 500 else PermanentError
    if isinstance(exc, (httpx.TransportError, ConnectionError, TimeoutError)):
        return TransientError
    if name in {"TimeoutError", "Error"} and "playwright" in type(exc).__module__:
        msg = str(exc)
        # Browser hiccups that a fresh tab fixes: timeouts, network errors, a crashed renderer, a page that
        # navigated (or a frame that detached) mid-action, a closed tab or context.
        if any(s in msg for s in ("Timeout", "net::ERR", "Navigation failed", "Target closed", "ECONNRESET",
                                  "has been closed", "Page crashed", "Execution context was destroyed",
                                  "Frame was detached", "frame got detached")):
            return TransientError
    return PermanentError


def with_retries(fn: Callable[[], T], attempts: int = 3, base: float = 1.5, cap: float = 60.0,
                 on_retry: Callable[[int, BaseException, float], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> T:
    """Run fn; retry transient failures with full-jitter exponential backoff."""
    for i in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if classify(e) is not TransientError or i == attempts:
                raise
            delay = min(cap, base * (2 ** (i - 1))) * (0.5 + random.random() / 2)
            if on_retry:
                on_retry(i, e, delay)
            sleep(delay)
    raise RuntimeError("unreachable")


async def with_retries_async(fn: Callable[[], Awaitable[T]], attempts: int = 3, base: float = 1.5, cap: float = 60.0,
                             on_retry: Callable[[int, BaseException, float], None] | None = None) -> T:
    """Async twin of `with_retries`: the backoff sleep yields to other workers instead of blocking."""
    for i in range(1, attempts + 1):
        try:
            return await fn()
        except Exception as e:  # noqa: BLE001
            if classify(e) is not TransientError or i == attempts:
                raise
            delay = min(cap, base * (2 ** (i - 1))) * (0.5 + random.random() / 2)
            if on_retry:
                on_retry(i, e, delay)
            await asyncio.sleep(delay)
    raise RuntimeError("unreachable")


@dataclass
class CircuitBreaker:
    """Stop hammering a host after repeated failures; reopen after cooldown."""

    threshold: int = 3
    cooldown_s: float = 3600
    failures: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    opened_at: dict[str, float] = field(default_factory=dict)

    def allow(self, key: str) -> bool:
        t = self.opened_at.get(key)
        if t is None:
            return True
        if time.time() - t > self.cooldown_s:
            self.opened_at.pop(key, None)
            self.failures[key] = 0
            return True
        return False

    def success(self, key: str) -> None:
        self.failures[key] = 0
        self.opened_at.pop(key, None)

    def failure(self, key: str) -> None:
        self.failures[key] += 1
        if self.failures[key] >= self.threshold:
            self.opened_at[key] = time.time()
