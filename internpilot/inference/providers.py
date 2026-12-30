"""Provider adapters behind one interface: `complete(spec, request) -> Result`.

* AnthropicProvider: the official SDK, structured output via `output_config.format`, explicit prompt caching
  (`cache_control` on the stable prefix), server-side refusal fallback where the model supports it.
* OpenAICompatibleProvider: OpenAI's Chat Completions shape; also serves vLLM, Ollama and any compatible server
  through `base_url`. OpenAI caches stable prefixes automatically, so the stable part is simply sent first.
* GeminiProvider: Gemini's `generateContent` REST endpoint; implicit caching of stable prefixes.
* MockProvider: deterministic, free, offline; replays recorded responses and simulates prompt-cache reads.

Adapters never decide routing, budgets or retries: `internpilot.llm.LLM` does, the same way for every provider.
The OpenAI and Gemini adapters follow the providers' documented request shapes but have not been run against the
live services from this project (no keys); verify with one small call before enabling them in production.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .registry import ModelSpec
from .types import CachedPrompt, ProviderError, Request, Result, Usage

# Statuses at which the provider confirms it did no billable work.
NOT_BILLED = (400, 401, 403, 404, 413, 422, 429)


def estimate_tokens(text: str) -> int:
    """Upper-side estimate without an API call: the facts-heavy prompts here run about 2.5 characters a token."""
    return len(text) * 2 // 5 + 1


def classify(exc: BaseException) -> ProviderError:
    """Turn any provider/transport exception into a ProviderError with a kind for health pages (never the message,
    which can quote the prompt)."""
    if isinstance(exc, ProviderError):
        return exc
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    name = type(exc).__name__
    text = str(getattr(exc, "message", "") or exc).lower()
    if "credit balance" in text or "billing" in text or "quota" in text:
        kind, retry = "no_credit", False
    elif name == "RateLimitError" or status == 429:
        kind, retry = "rate_limited", True
    elif name in ("APIConnectionError", "APITimeoutError", "ConnectError", "ReadTimeout", "ConnectTimeout",
                  "TimeoutException") or isinstance(exc, (ConnectionError, TimeoutError)):
        kind, retry = "unreachable", True
    elif status == 401:
        kind, retry = "invalid_key", False
    elif status == 403:
        kind, retry = "forbidden", False
    elif name == "InternalServerError" or (isinstance(status, int) and status >= 500):
        kind, retry = "provider_outage", True
    else:
        kind, retry = (f"error_{status}" if status else "error"), False
    # An HTTP error status means the provider answered with an error instead of a completion: nothing billed.
    # A transport failure (no status) may have been processed, so its cost is unknown.
    billed = False if status is not None else None
    err = ProviderError(f"{kind}: {name}", kind=kind, retryable=retry, billed=billed, status=status)
    err.__cause__ = exc
    return err


def _is_provider_exception(exc: BaseException) -> bool:
    mod = type(exc).__module__ or ""
    return (mod.startswith(("anthropic", "httpx", "httpcore")) or hasattr(exc, "status_code")
            or isinstance(exc, OSError))


class Provider:
    name = "base"

    def configured(self) -> bool:
        return True

    def complete(self, spec: ModelSpec, req: Request) -> Result:  # pragma: no cover - interface
        raise NotImplementedError

    def count_tokens(self, spec: ModelSpec, system: str, prompt: str) -> int | None:
        return None


# --------------------------------------------------------------------------- Anthropic
class AnthropicProvider(Provider):
    """`owner` exposes `_client` (an `anthropic.Anthropic`) and `_anthropic` (the module); both are read on every
    call so tests and key rotation can swap them."""

    name = "anthropic"

    def __init__(self, owner: Any):
        self.owner = owner

    def configured(self) -> bool:
        return getattr(self.owner, "_client", None) is not None

    @staticmethod
    def user_content(prompt: str, spec: ModelSpec) -> Any:
        if isinstance(prompt, CachedPrompt) and spec.prompt_cache == "explicit" and prompt.prefix_len:
            if estimate_tokens(prompt.stable) >= spec.min_cache_tokens:
                return [{"type": "text", "text": prompt.stable, "cache_control": {"type": "ephemeral"}},
                        {"type": "text", "text": prompt.variable or " "}]
        return str(prompt)

    def _extra(self, spec: ModelSpec) -> dict:
        return {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"} if spec.server_fallback else {}

    def complete(self, spec: ModelSpec, req: Request) -> Result:
        client = self.owner._client
        if client is None:
            raise ProviderError("anthropic not configured", kind="not_configured", billed=False)
        kw: dict[str, Any] = dict(model=spec.id, max_tokens=req.max_tokens, system=req.system,
                                  messages=[{"role": "user", "content": self.user_content(req.prompt, spec)}],
                                  **self._extra(spec))
        if req.effort:
            kw["output_config"] = {"effort": req.effort}
        if req.schema is not None and req.native:
            # The same request `messages.parse` sends, but parsed here: that helper raises on a cut-off, refused or
            # malformed answer before its usage can be read, so a billed call would be missing from the books.
            from anthropic import transform_schema

            kw["output_config"] = {**kw.get("output_config", {}),
                                   "format": {"type": "json_schema", "schema": transform_schema(req.schema)}}
        t0 = time.monotonic()
        try:
            resp = client.beta.messages.create(**kw)
        except Exception as exc:  # noqa: BLE001 - classified below; programming errors re-raise
            if _is_provider_exception(exc):
                raise classify(exc) from exc
            raise
        ms = int((time.monotonic() - t0) * 1000)
        text = self.text_of(resp)
        stop = getattr(resp, "stop_reason", "end_turn") or "end_turn"
        parsed = _parse(req.schema, text) if req.schema is not None and stop == "end_turn" else None
        return Result(text=text, usage=self.usage_of(resp.usage), model=getattr(resp, "model", None) or spec.id,
                      stop_reason=stop, parsed=parsed, provider=self.name, latency_ms=ms, raw=resp)

    def tool_turn(self, spec: ModelSpec, system: str, messages: list, tools: list, effort: str,
                  max_tokens: int) -> Any:
        client = self.owner._client
        try:
            return client.beta.messages.create(model=spec.id, max_tokens=max_tokens, system=system, messages=messages,
                                               tools=tools, output_config={"effort": effort}, **self._extra(spec))
        except Exception as exc:  # noqa: BLE001
            if _is_provider_exception(exc):
                raise classify(exc) from exc
            raise

    @staticmethod
    def text_of(resp: Any) -> str:
        return "".join(getattr(b, "text", "") for b in (getattr(resp, "content", None) or [])
                       if getattr(b, "type", "") == "text").strip()

    @staticmethod
    def usage_of(u: Any) -> Usage:
        stu = getattr(u, "server_tool_use", None)
        return Usage(input_tokens=int(getattr(u, "input_tokens", 0) or 0),
                     output_tokens=int(getattr(u, "output_tokens", 0) or 0),
                     cache_read=int(getattr(u, "cache_read_input_tokens", 0) or 0),
                     cache_write=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
                     searches=int(getattr(stu, "web_search_requests", 0) or 0) if stu else 0)

    def count_tokens(self, spec: ModelSpec, system: str, prompt: str) -> int | None:
        client = self.owner._client
        if client is None:
            return None
        r = client.messages.count_tokens(model=spec.id, system=system,
                                         messages=[{"role": "user", "content": str(prompt)}])
        return int(r.input_tokens)


# --------------------------------------------------------------------------- HTTP providers
def _http():
    import httpx

    return httpx


class OpenAICompatibleProvider(Provider):
    """OpenAI Chat Completions, or any server speaking it (vLLM, Ollama's /v1, hosted gateways)."""

    def __init__(self, name: str, base_url: str, key_env: str | None = None, timeout: float = 120.0,
                 transport: Any = None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.key_env = key_env
        self.timeout = timeout
        self.transport = transport  # httpx transport for tests

    def configured(self) -> bool:
        return bool(self.base_url) and (self.key_env is None or bool(os.environ.get(self.key_env)))

    def complete(self, spec: ModelSpec, req: Request) -> Result:
        httpx = _http()
        headers = {"Content-Type": "application/json"}
        if self.key_env and (key := os.environ.get(self.key_env)):
            headers["Authorization"] = f"Bearer {key}"
        body: dict[str, Any] = {"model": spec.id, "messages": [
            {"role": "system", "content": req.system}, {"role": "user", "content": str(req.prompt)}]}
        body["max_completion_tokens" if self.name == "openai" else "max_tokens"] = req.max_tokens
        if req.effort and self.name == "openai":
            body["reasoning_effort"] = {"xhigh": "high", "max": "high"}.get(req.effort, req.effort)
        if req.schema is not None and req.native:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": req.schema.__name__, "schema": req.schema.model_json_schema(), "strict": False}}
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as c:
                r = c.post(f"{self.base_url}/chat/completions", headers=headers, json=body)
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise classify(exc) from exc
        ms = int((time.monotonic() - t0) * 1000)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        finish = choice.get("finish_reason") or "stop"
        stop = {"length": "max_tokens", "content_filter": "refusal"}.get(finish, "end_turn")
        if msg.get("refusal"):
            stop = "refusal"
        u = data.get("usage") or {}
        cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        usage = Usage(input_tokens=max(0, int(u.get("prompt_tokens") or 0) - cached),
                      output_tokens=int(u.get("completion_tokens") or 0), cache_read=cached,
                      reasoning_tokens=int((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0))
        text = (msg.get("content") or "").strip()
        parsed = None
        if req.schema is not None and stop == "end_turn":
            parsed = _parse(req.schema, text)
        return Result(text=text, usage=usage, model=data.get("model") or spec.id, stop_reason=stop, parsed=parsed,
                      provider=self.name, latency_ms=ms)


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(self, key_env: str = "GEMINI_API_KEY",
                 base_url: str = "https://generativelanguage.googleapis.com/v1beta", timeout: float = 120.0,
                 transport: Any = None):
        self.key_env, self.base_url, self.timeout, self.transport = key_env, base_url.rstrip("/"), timeout, transport

    def configured(self) -> bool:
        return bool(os.environ.get(self.key_env))

    def complete(self, spec: ModelSpec, req: Request) -> Result:
        httpx = _http()
        gen: dict[str, Any] = {"maxOutputTokens": req.max_tokens}
        if req.schema is not None and req.native:
            gen.update(responseMimeType="application/json", responseJsonSchema=req.schema.model_json_schema())
        body = {"systemInstruction": {"parts": [{"text": req.system}]},
                "contents": [{"role": "user", "parts": [{"text": str(req.prompt)}]}], "generationConfig": gen}
        t0 = time.monotonic()
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as c:
                r = c.post(f"{self.base_url}/models/{spec.id}:generateContent",
                           headers={"x-goog-api-key": os.environ.get(self.key_env, ""),
                                    "Content-Type": "application/json"}, json=body)
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise classify(exc) from exc
        ms = int((time.monotonic() - t0) * 1000)
        cand = (data.get("candidates") or [{}])[0]
        finish = cand.get("finishReason") or "STOP"
        stop = {"MAX_TOKENS": "max_tokens", "SAFETY": "refusal", "PROHIBITED_CONTENT": "refusal"}.get(finish, "end_turn")
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
        m = data.get("usageMetadata") or {}
        cached = int(m.get("cachedContentTokenCount") or 0)
        thoughts = int(m.get("thoughtsTokenCount") or 0)
        usage = Usage(input_tokens=max(0, int(m.get("promptTokenCount") or 0) - cached), cache_read=cached,
                      output_tokens=int(m.get("candidatesTokenCount") or 0) + thoughts, reasoning_tokens=thoughts)
        parsed = _parse(req.schema, text.strip()) if req.schema is not None and stop == "end_turn" else None
        return Result(text=text.strip(), usage=usage, model=spec.id, stop_reason=stop, parsed=parsed,
                      provider=self.name, latency_ms=ms)


def _parse(schema: Any, text: str) -> Any:
    """Validate JSON text against the pydantic schema; None (a validation failure) when it does not fit."""
    try:
        return schema.model_validate_json(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                return schema.model_validate_json(text[start:end + 1])
            except ValueError:
                return None
        return None


# --------------------------------------------------------------------------- mock
def recording_key(model: str, purpose: str, prompt: str, schema: Any) -> str:
    h = hashlib.sha256()
    for part in (model, purpose, getattr(schema, "__name__", "") if schema else "", str(prompt)):
        h.update(part.encode())
        h.update(b"\x00")
    return h.hexdigest()


class MockProvider(Provider):
    """Offline provider for development, tests and benchmarks. Answers come from, in order: a `script` callable
    (spec, request) -> text | dict | Exception, recorded responses (JSONL of {key, text}), or a deterministic default.
    Usage is the local token estimate; a stable CachedPrompt prefix seen for the same model within five minutes is
    billed as a cache read, the way providers with prompt caching bill it. Everything it reports is an estimate."""

    name = "mock"

    def __init__(self, script: Callable[[ModelSpec, Request], Any] | None = None,
                 recordings: str | Path | None = None, latency_ms: int = 0):
        self.script = script
        self.recorded: dict[str, str] = {}
        if recordings and Path(recordings).exists():
            for line in Path(recordings).read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    self.recorded[r["key"]] = r["text"]
        self.latency_ms = latency_ms
        self._warm: dict[tuple[str, str], float] = {}
        self.calls: list[tuple[str, str]] = []

    def complete(self, spec: ModelSpec, req: Request) -> Result:
        self.calls.append((spec.id, req.purpose))
        out: Any = None
        if self.script is not None:
            out = self.script(spec, req)
            if isinstance(out, BaseException):
                raise out
        if out is None:
            out = self.recorded.get(recording_key(spec.id, req.purpose, req.prompt, req.schema))
        if out is None:
            out = default_answer(req)
        text = out if isinstance(out, str) else json.dumps(out)
        prompt = str(req.prompt)
        total = estimate_tokens(req.system + prompt)
        read = 0
        if isinstance(req.prompt, CachedPrompt) and spec.prompt_cache != "none" and req.prompt.prefix_len:
            stable = estimate_tokens(req.system + req.prompt.stable)
            if stable >= spec.min_cache_tokens:
                k = (spec.id, hashlib.sha256(req.prompt.stable.encode()).hexdigest())
                now = time.monotonic()
                if now - self._warm.get(k, -1e9) < 300:
                    read = stable
                self._warm[k] = now
        usage = Usage(input_tokens=total - read, cache_read=read,
                      output_tokens=min(req.max_tokens, estimate_tokens(text)))
        parsed = _parse(req.schema, text) if req.schema is not None else None
        return Result(text=text, usage=usage, model=spec.id, parsed=parsed, provider=self.name,
                      latency_ms=self.latency_ms)


def default_answer(req: Request) -> Any:
    if req.schema is None:
        return ("I'm excited about this role because it lines up with the projects I've built, "
                "and I'd like to keep growing as an engineer on a team that ships real systems.")
    data: dict[str, Any] = {}
    for name, f in req.schema.model_fields.items():
        ann = str(f.annotation)
        if f.default is not None and not callable(f.default) and str(f.default) != "PydanticUndefined":
            data[name] = f.default
        elif "bool" in ann:
            data[name] = True
        elif "int" in ann or "float" in ann:
            data[name] = 0
        elif "list" in ann:
            data[name] = []
        else:
            data[name] = "Deterministic test rationale."
    return data
