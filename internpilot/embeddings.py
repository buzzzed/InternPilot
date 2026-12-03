"""Local, dependency-free text embeddings for retrieval and similarity.

A signed feature-hashing embedder over normalised unigrams, bigrams and
synonym-expanded technical terms. It runs offline in microseconds, which keeps
scoring hundreds of postings free; the `Embedder` protocol lets a hosted
embedding model drop in without touching callers.
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

SYNONYMS = {
    "ml": "machine_learning", "machine learning": "machine_learning", "deep learning": "machine_learning",
    "ai": "artificial_intelligence", "artificial intelligence": "artificial_intelligence",
    "llm": "large_language_model", "llms": "large_language_model", "large language model": "large_language_model",
    "large language models": "large_language_model", "genai": "large_language_model", "generative ai": "large_language_model",
    "agentic": "ai_agent", "agents": "ai_agent", "agent": "ai_agent",
    "rag": "retrieval", "retrieval augmented generation": "retrieval", "retrieval-augmented": "retrieval",
    "nlp": "natural_language", "embedded": "embedded_systems", "embedded systems": "embedded_systems",
    "firmware": "embedded_systems", "microcontroller": "embedded_systems", "microcontrollers": "embedded_systems",
    "mcu": "embedded_systems", "raspberry pi": "embedded_systems", "arduino": "embedded_systems",
    "fpga": "digital_hardware", "verilog": "digital_hardware", "vhdl": "digital_hardware", "rtl": "digital_hardware",
    "asic": "digital_hardware", "digital logic": "digital_hardware", "systemverilog": "digital_hardware",
    "i2c": "hw_protocols", "spi": "hw_protocols", "uart": "hw_protocols", "gpio": "hw_protocols",
    "backend": "backend", "back-end": "backend", "back end": "backend", "api": "backend", "apis": "backend",
    "rest": "backend", "fastapi": "backend", "flask": "backend", "django": "backend",
    "frontend": "frontend", "front-end": "frontend", "react": "frontend", "react native": "mobile",
    "ios": "mobile", "android": "mobile", "mobile": "mobile",
    "c++": "cpp", "cpp": "cpp", "c/c++": "cpp", "golang": "go", "js": "javascript", "ts": "typescript",
    "postgres": "sql", "postgresql": "sql", "sqlite": "sql", "mysql": "sql",
    "distributed systems": "distributed", "distributed": "distributed", "cloud": "cloud", "aws": "cloud",
    "gcp": "cloud", "azure": "cloud", "linux": "linux", "unix": "linux",
    "robotics": "robotics", "ros": "robotics", "autonomy": "robotics", "perception": "robotics",
    "semiconductor": "semiconductor", "silicon": "semiconductor", "chip": "semiconductor", "soc": "semiconductor",
}

_token = re.compile(r"[a-z0-9][a-z0-9+#./-]*")
_STOP = set("""a an the and or of to in for on with at by from as is are be this that we you our your will
can using use used work working team teams role intern internship strong experience ability skills""".split())


def _tokens(text: str) -> list[str]:
    t = text.lower()
    feats: list[str] = []
    for phrase, canon in SYNONYMS.items():
        if " " in phrase or "-" in phrase or "/" in phrase or "+" in phrase:
            if phrase in t:
                feats.append("syn:" + canon)
    words = [w.strip(".,;:/") for w in _token.findall(t)]
    words = [w for w in words if w and w not in _STOP]
    for w in words:
        feats.append(w)
        if w in SYNONYMS:
            feats.append("syn:" + SYNONYMS[w])
    feats += [f"{a}_{b}" for a, b in zip(words, words[1:])]
    return feats


class Embedder(Protocol):
    def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    def __init__(self, dim: int = 2048):
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for f in _tokens(text):
            h = hashlib.blake2b(f.encode(), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % self.dim
            sign = 1.0 if h[4] & 1 else -1.0
            weight = 2.0 if f.startswith("syn:") else 1.0
            v[idx] += sign * weight
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


_default = HashingEmbedder()


def embed(text: str) -> list[float]:
    return _default.embed(text)


def similarity(a: str, b: str) -> float:
    return cosine(embed(a), embed(b))
