"""Find which of many phrases a text names, as whole words and ignoring case.

Two implementations with identical results: a Rust one (`rust/internpilot_native`, optional, built with Maturin) and
the Python one below, used whenever the extension is not installed, cannot take the input, or is switched off with
`INTERNPILOT_NATIVE=0`. `phrase_rx` is the definition both are tested against (`tests/test_phrase_scanner.py`).
"""
from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

try:
    import internpilot_native as _native
except ImportError:
    _native = None

# The non-ASCII letters `re.I` treats as equal to an ASCII one (dotted/dotless i, long s, Kelvin sign).
_FOLD = {0x130: "i", 0x131: "i", 0x17F: "s", 0x212A: "k"}


def phrase_rx(phrase: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9+#])" + re.escape(phrase.lower()) + r"(?![a-z0-9+#])", re.I)


class PhraseScanner:
    """`find(text)` returns the phrases for which `phrase_rx(phrase).search(text)` matches."""

    def __init__(self, phrases: Iterable[str], native: bool | None = None):
        self.phrases = sorted({p.lower() for p in phrases})
        self._rx: dict[str, re.Pattern[str]] = {}
        self._scanner: Any = None
        if native is None:
            native = os.environ.get("INTERNPILOT_NATIVE", "1") != "0"
        if native and _native is not None and all(p and p.isascii() for p in self.phrases):
            self._scanner = _native.PhraseScanner(self.phrases)

    @property
    def native(self) -> bool:
        return self._scanner is not None

    def find(self, text: str) -> set[str]:
        if self._scanner is not None:
            try:
                return {self.phrases[i] for i in self._scanner.find(text)}
            except UnicodeEncodeError:  # a lone surrogate (half an emoji) has no UTF-8 form
                pass
        return self._find_python(text)

    def _find_python(self, text: str) -> set[str]:
        # A substring check rules out nearly every phrase far faster than its regex can.
        folded = (text if text.isascii() else text.translate(_FOLD)).lower()
        return {p for p in self.phrases if (p in folded or not p.isascii()) and self._pattern(p).search(text)}

    def _pattern(self, phrase: str) -> re.Pattern[str]:
        rx = self._rx.get(phrase)
        if rx is None:
            rx = self._rx[phrase] = phrase_rx(phrase)
        return rx
