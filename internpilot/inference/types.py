"""Provider-neutral request, result and error types for the inference layer."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class LLMUnavailable(RuntimeError):
    """No model answer: provider disabled or failing, budget reached, or no tier produced a valid answer.
    Every caller has a deterministic fallback for this."""


class ProviderError(LLMUnavailable):
    """A provider failure, classified. `retryable` failures get bounded backoff; `billed` is False only when the
    provider confirmed it rejected the request before doing any work."""

    def __init__(self, message: str, kind: str = "error", retryable: bool = False, billed: bool | None = None,
                 status: int | None = None):
        super().__init__(message)
        self.kind, self.retryable, self.billed, self.status = kind, retryable, billed, status


class BudgetExceeded(LLMUnavailable):
    """A spending or step limit would be crossed. `scope` names which one (application, daily, monthly, ...)."""

    def __init__(self, scope: str, message: str):
        super().__init__(message)
        self.scope = scope


class NoValidAnswer(LLMUnavailable):
    """Every allowed tier answered, and every answer failed the caller's deterministic validation."""


class CachedPrompt(str):
    """A prompt whose first part is stable across calls (instructions, the candidate's facts) and whose rest varies
    (posting, question). It is an ordinary `str` everywhere; providers that support prompt caching mark the stable
    prefix as cacheable, and the others send the same text."""

    prefix_len: int

    def __new__(cls, stable: str, variable: str) -> CachedPrompt:
        obj = super().__new__(cls, stable + variable)
        obj.prefix_len = len(stable)
        return obj

    @property
    def stable(self) -> str:
        return str.__str__(self)[: self.prefix_len]

    @property
    def variable(self) -> str:
        return str.__str__(self)[self.prefix_len:]


@dataclass
class Usage:
    input_tokens: int = 0        # uncached input
    output_tokens: int = 0       # includes any reasoning the provider bills as output
    cache_read: int = 0
    cache_write: int = 0
    reasoning_tokens: int = 0    # reported separately by some providers; already part of output_tokens
    searches: int = 0

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_read + self.cache_write


@dataclass
class Request:
    purpose: str
    system: str
    prompt: str
    max_tokens: int
    effort: str | None = None
    schema: Any = None           # a pydantic model class for structured output, or None for text
    native: bool = True          # send the schema as the provider's own output format; False: the prompt describes it


@dataclass
class Result:
    text: str
    usage: Usage
    model: str
    stop_reason: str = "end_turn"
    parsed: Any = None
    provider: str = ""
    latency_ms: int = 0
    raw: Any = field(default=None, repr=False)
