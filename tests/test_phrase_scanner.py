"""The Rust and Python phrase scanners against the regex that defines them, and the callers against their old loops."""
from __future__ import annotations

import random
import re
import subprocess
import sys

import pytest

from internpilot.knowledge import _LIST_CTX, kb, phrases
from internpilot.knowledge.phrases import PhraseScanner, phrase_rx

BACKENDS = [False, pytest.param(True, marks=pytest.mark.skipif(phrases._native is None, reason="extension not built"))]
EDGES = ["", " ", "c", "C++", "c+", "c#", "C/C++, Go", "a.net .NET x.net", "ci/cd", "(rf)", "R&D", "python3 python", "python\n",
         "Pytho\u0144 python\u0301", "\u212aubernetes", "F\u0130RMWARE f\u0131rmware", "\u017fql \u017fpice",
         "\u0130python python\u0131", "\u00e9python\u00e9", "python\u00a0sql", "machine  learning", "machine learning",
         "\U0001f600python\U0001f600", "\x00python\x00", "\ud83d python", "\u00df \ufb01rmware", "python_sql"]


def phrase_list() -> list[str]:
    k = kb()
    return sorted(set(k.canon) | {w for d in k.disciplines.values() for w in d.roles + d.keywords})


def random_texts(n: int, seed: int) -> list[str]:
    """Phrases, near misses and odd characters glued together, so matches start, end and overlap everywhere."""
    rng = random.Random(seed)
    vocab = phrase_list()
    glue = [" ", " ", ", ", "", "+", "#", "/", "-", ".", "\n", "\t", "\u00a0", "0", "x", "\u0130", "\u0131", "\u017f",
            "\u212a", "\u00e9", "\u4e2d", "\U0001f600", "\ud83d"]
    swap = {"i": "\u0130\u0131", "s": "\u017f", "k": "\u212a"}
    out = []
    for _ in range(n):
        parts = []
        for _ in range(rng.randint(1, 40)):
            w = rng.choice(vocab)
            how = rng.random()
            if how < 0.3:
                w = rng.choice([w.upper(), w.title(), w[:-1], w[1:], w + w])
            elif how < 0.4:
                w = "".join(rng.choice(swap.get(c, c)) for c in w)
            parts += [w, rng.choice(glue)]
        out.append("".join(parts))
    return out


@pytest.mark.parametrize("native", BACKENDS)
def test_scanner_equals_the_regex_for_every_phrase(native):
    vocab = phrase_list()
    scanner = PhraseScanner(vocab, native=native)
    assert scanner.native is native
    rx = [(p, phrase_rx(p)) for p in vocab]
    for text in EDGES + random_texts(150, seed=11):
        assert scanner.find(text) == {p for p, r in rx if r.search(text)}, repr(text)


@pytest.mark.parametrize("native", BACKENDS)
def test_scanner_folds_every_character_like_the_regex(native):
    letters = [*"abcdefghijklmnopqrstuvwxyz0123456789", "+", "#", ".", "-", "a b"]
    scanner = PhraseScanner(letters, native=native)
    everything = "".join(map(chr, range(0x110000)))
    special = set(re.findall(r"[a-z0-9+#.-]", everything, re.I))
    for c in special | {"\u00e9", "\u0307", "\u4e2d"}:
        for text in (c, f"a{c}", f"{c}a", f"a {c}", f"a{c}b"):
            assert scanner.find(text) == {p for p in letters if phrase_rx(p).search(text)}, repr(text)


def test_input_the_extension_cannot_hold_uses_python():
    for vocab in (["\u00e9l\u00e9ment", "sql"], ["", "sql"]):
        scanner = PhraseScanner(vocab)
        assert not scanner.native
        for text in ("\u00c9L\u00c9MENT sql", "", "x"):
            assert scanner.find(text) == {p for p in vocab if phrase_rx(p).search(text)}


def test_switch_turns_the_extension_off():
    code = "from internpilot.knowledge import kb; k = kb(); print(k._skill_scanner.native, sorted(k.skills_in('Python, C++')))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         env={"INTERNPILOT_NATIVE": "0", "PATH": ""})
    assert out.stdout.strip() == "False ['c++', 'python']"


def old_skills_in(text: str) -> set[str]:
    k = kb()
    found: set[str] = set()
    for name, rx, ambiguous in k._phrases:
        if name in found or not rx.search(text):
            continue
        if ambiguous and not re.search(_LIST_CTX.format(s=re.escape(name)), text, re.I | re.M):
            continue
        found.add(name)
    return found


def old_job_disciplines(title: str, text: str) -> dict[str, float]:
    t, body, out = f" {title.lower()} ", text.lower()[:6000], {}
    for key, d in kb().disciplines.items():
        if any(phrase_rx(r).search(t) for r in d.roles):
            out[key] = 1.0
            continue
        n = sum(1 for w in d.keywords + d.roles if phrase_rx(w).search(body))
        if n >= 2:
            out[key] = min(0.6, 0.2 * n)
    return out


@pytest.mark.parametrize("native", BACKENDS)
def test_skills_and_fields_equal_the_old_loops(native, monkeypatch):
    k = kb()
    monkeypatch.setitem(k.__dict__, "_skill_scanner", PhraseScanner(k.canon, native=native))
    monkeypatch.setitem(k.__dict__, "_field_scanner", PhraseScanner(
        (w for d in k.disciplines.values() for w in d.roles + d.keywords), native=native))
    texts = EDGES + ["Languages: C, Go, R", "go to the spring fair and rest", "Swift or Ruby", "in C and Excel."] + random_texts(40, seed=5)
    for title, text in zip(texts[1:] + texts[:1], texts, strict=True):
        assert k.skills_in(text) == old_skills_in(text), repr(text)
        new = k.job_disciplines(title, text)
        assert list(new.items()) == list(old_job_disciplines(title, text).items()), repr(text)
