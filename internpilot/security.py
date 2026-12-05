"""Defences against prompt injection and data leakage.

Job descriptions and web pages are *untrusted data*. The agent never takes
actions based on their text: every action (which field to fill, whether to
submit) is decided by deterministic code. Untrusted text only reaches the LLM
inside clearly delimited blocks, and LLM output is validated before use.
"""
from __future__ import annotations

import html
import re
import unicodedata

INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) (instructions|prompts|rules)",
    r"disregard (the |all )?(previous|prior|above|system)",
    r"you are (now )?(an? )?(ai|assistant|language model|chatgpt|claude)",
    r"(system|developer) (prompt|message|instructions)",
    r"\b(as an ai|language model)\b.*\b(must|should)\b",
    r"(reveal|print|output|send|email) (your|the) (system prompt|instructions|api key|password|ssn|social security)",
    r"social security (number)?",
    r"\bssn\b",
    r"bank (account|routing)",
    r"<\s*/?\s*(system|assistant|instructions?)\s*>",
    r"if you are an? (ai|llm|bot|language model)",
    r"include the (word|phrase) .{1,40} in your (answer|response|application)",
]
_inj = [re.compile(p, re.I) for p in INJECTION_PATTERNS]
_zero_width = re.compile("[​-‏⁠-⁤﻿]")
_tags = re.compile(r"<[^>]+>")
_url = re.compile(r"https?://[^\s)>\]]+", re.I)
_email = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_phone = re.compile(r"\+?\d[\d\s().-]{8,}\d")


def html_to_text(raw: str) -> str:
    """Greenhouse returns HTML-escaped HTML; unescape twice, strip tags."""
    t = html.unescape(html.unescape(raw or ""))
    t = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", t)
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", t)
    t = _tags.sub(" ", t)
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def sanitize_untrusted(text: str, max_len: int = 12_000) -> tuple[str, list[str]]:
    """Normalise untrusted text and report injection indicators.

    Returns (clean_text, flags). Suspicious sentences are *redacted*, not merely
    flagged, so they never reach a model verbatim."""
    t = unicodedata.normalize("NFKC", text or "")
    t = _zero_width.sub("", t)
    flags: list[str] = []
    for rx in _inj:
        if rx.search(t):
            flags.append(f"injection:{rx.pattern[:40]}")
            t = rx.sub("[redacted-suspicious-text]", t)
    if len(t) > max_len:
        t = t[:max_len] + " …[truncated]"
    return t, flags


def wrap_untrusted(text: str, tag: str = "job_posting") -> str:
    """Delimit untrusted content; neutralise any attempt to close the tag early."""
    safe = text.replace(f"</{tag}>", f"</ {tag}>")
    return f"<{tag}>\n{safe}\n</{tag}>"


def validate_generated_answer(answer: str, allowed_urls: list[str], allowed_emails: list[str],
                              allowed_phones: list[str], max_chars: int = 3000) -> tuple[bool, str]:
    """Reject LLM output that leaks or invents contact data, or reads like a bot."""
    a = (answer or "").strip()
    if not a:
        return False, "empty"
    if len(a) > max_chars:
        return False, "too long"
    allowed_u = {u.rstrip("/").lower() for u in allowed_urls}
    for u in _url.findall(a):
        if u.rstrip("/.").lower() not in allowed_u:
            return False, f"unexpected url {u}"
    allowed_e = {e.lower() for e in allowed_emails}
    for e in _email.findall(a):
        if e.lower() not in allowed_e:
            return False, f"unexpected email {e}"
    allowed_p = {re.sub(r"\D", "", p) for p in allowed_phones}
    for p in _phone.findall(a):
        digits = re.sub(r"\D", "", p)
        if len(digits) >= 10 and digits not in allowed_p:
            return False, "unexpected phone number"
    # "No, I cannot complete a 6-month co-op" is an honest answer; refusals to help are not.
    if re.search(r"(?i)\b(as an ai|language model|i (cannot|can't|am unable to) (help|assist|answer|provide|comply))\b", a):
        return False, "meta/AI language"
    if re.search(r"\[(redacted|insert|your)[^\]]*\]|\{\{|lorem ipsum", a, re.I):
        return False, "placeholder text"
    return True, "ok"
