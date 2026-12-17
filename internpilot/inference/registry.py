"""Central model registry: provider, tier, prices, context limit and capabilities for every model.

Defaults come from `models.yaml` (each entry checked against the provider's pricing page); `llm.models` in the
configuration adds or overrides entries, and the legacy `llm.prices` table still overrides prices. Nothing else in
the code base holds a model price.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .types import Usage

PROVIDERS = ("anthropic", "openai", "gemini", "openai_compatible", "ollama", "vllm", "mock")


@dataclass(frozen=True)
class ModelSpec:
    id: str
    provider: str
    tier: int
    input: float
    output: float
    cached_input: float | None = None
    cache_write: float | None = None
    long_context: dict | None = None
    context: int | None = None
    max_output: int | None = None
    structured: bool = True
    prompt_cache: str = "none"          # explicit | automatic | none
    min_cache_tokens: int = 1024
    vision: bool = False
    web_search: bool = False
    server_fallback: bool = False
    available: bool = True
    source: str = ""
    verified: str = ""
    extra: dict = field(default_factory=dict, compare=False)

    def rates(self, input_tokens: int) -> tuple[float, float]:
        lc = self.long_context
        if lc and input_tokens > int(lc.get("above", 0)):
            return float(lc["input"]), float(lc["output"])
        return self.input, self.output

    def cost(self, u: Usage) -> float:
        """USD for one response's usage. Cache reads and writes are priced at their own rates when known."""
        pin, pout = self.rates(u.total_input)
        read = self.cached_input if self.cached_input is not None else pin
        write = self.cache_write if self.cache_write is not None else pin
        return (u.input_tokens * pin + u.cache_read * read + u.cache_write * write + u.output_tokens * pout) / 1e6

    def upper_bound(self, prompt_chars: int, max_tokens: int, extra_input_tokens: int = 4096) -> float:
        """A cost no response can exceed: every prompt byte counted as a token (real prompts run 2.5-4 characters a
        token), uncached, plus room for schema and system text, plus the full output allowance."""
        tokens = prompt_chars + extra_input_tokens
        pin, pout = self.rates(tokens)
        return (tokens * pin + max_tokens * pout) / 1e6


_FIELDS = {f.name for f in fields(ModelSpec)}


@lru_cache(maxsize=1)
def _defaults() -> dict[str, Any]:
    return yaml.safe_load((Path(__file__).with_name("models.yaml")).read_text())


def _spec(mid: str, data: dict[str, Any]) -> ModelSpec:
    known = {k: v for k, v in data.items() if k in _FIELDS and k != "id"}
    extra = {k: v for k, v in data.items() if k not in _FIELDS}
    if "verified" in known:
        known["verified"] = str(known["verified"])
    return ModelSpec(id=mid, extra=extra, **known)


class Registry:
    def __init__(self, overrides: dict[str, dict] | None = None, prices: dict[str, list[float]] | None = None,
                 unknown_price: tuple[float, float] = (4.0, 20.0)):
        base = _defaults()
        self.models: dict[str, ModelSpec] = {mid: _spec(mid, d) for mid, d in base["models"].items()}
        self.profiles: dict[str, dict[int, str]] = {
            name: {int(k): v for k, v in tiers.items()} for name, tiers in base.get("profiles", {}).items()}
        for mid, d in (overrides or {}).items():
            cur = self.models.get(mid)
            merged = {**({f.name: getattr(cur, f.name) for f in fields(ModelSpec) if f.name not in ("id", "extra")}
                         if cur else {"provider": "openai_compatible", "tier": 1, "input": 0.0, "output": 0.0}),
                      **(d or {})}
            self.models[mid] = _spec(mid, merged)
        for mid, p in (prices or {}).items():
            if p and len(p) == 2:
                cur = self.models.get(mid)
                self.models[mid] = replace(cur, input=float(p[0]), output=float(p[1])) if cur else \
                    ModelSpec(id=mid, provider="anthropic", tier=3, input=float(p[0]), output=float(p[1]))
        self.unknown_price = unknown_price

    def get(self, model: str) -> ModelSpec:
        """The spec for a model id; an unknown id (a provider-returned snapshot name) gets the conservative
        frontier price so it is never under-counted."""
        if model in self.models:
            return self.models[model]
        for mid, spec in self.models.items():  # provider-returned ids can carry a suffix
            if model.startswith(mid):
                return spec
        pin, pout = self.unknown_price
        return ModelSpec(id=model, provider="anthropic", tier=3, input=pin, output=pout)

    def known(self, model: str) -> bool:
        return model in self.models

    def tier_models(self, profile: str, tiers: dict[int, str] | None = None) -> dict[int, str]:
        out = dict(self.profiles.get(profile) or self.profiles["anthropic"])
        out.update({int(k): v for k, v in (tiers or {}).items()})
        return out

    def table(self) -> list[dict[str, Any]]:
        """Every model with its price and capabilities (admin dashboard, docs)."""
        rows = []
        for spec in sorted(self.models.values(), key=lambda s: (s.provider, s.tier, s.input)):
            rows.append({k: getattr(spec, k) for k in ("id", "provider", "tier", "input", "output", "cached_input",
                                                       "cache_write", "context", "max_output", "structured",
                                                       "prompt_cache", "vision", "web_search", "available",
                                                       "source", "verified")})
        return rows
