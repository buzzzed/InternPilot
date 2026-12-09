"""Local text embeddings for retrieval and similarity (NumPy-vectorized).

Two embedders share one interface (`embed`, `embed_many` -> L2-normalized float32 arrays):

* `HashingEmbedder` - signed feature hashing over normalized unigrams, bigrams and synonym-expanded technical
  terms. No model, no download, microseconds per text. Used for lexical jobs (KB lookup, option matching,
  sentence ranking) and as the fallback everywhere.
* `SemanticEmbedder` - a local sentence-transformer (BAAI/bge-small-en-v1.5 via ONNX Runtime/fastembed,
  no PyTorch). Vectors are cached in SQLite by content hash, so unchanged text is embedded exactly once.
"""
from __future__ import annotations

import functools
import hashlib
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Protocol

import numpy as np

log = logging.getLogger(__name__)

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
    feats += [f"{a}_{b}" for a, b in zip(words, words[1:], strict=False)]
    return feats


class Embedder(Protocol):
    name: str

    def embed(self, text: str) -> np.ndarray: ...

    def embed_many(self, texts: list[str]) -> np.ndarray: ...

    def release(self) -> None: ...


@functools.lru_cache(maxsize=200_000)
def _feature(f: str, dim: int) -> tuple[int, float]:
    """Bucket and signed weight of one feature (cached: vocabularies repeat heavily across postings)."""
    h = hashlib.blake2b(f.encode(), digest_size=8).digest()
    sign = 1.0 if h[4] & 1 else -1.0
    return int.from_bytes(h[:4], "little") % dim, sign * (2.0 if f.startswith("syn:") else 1.0)


class HashingEmbedder:
    name = "hashing-2048"

    def __init__(self, dim: int = 2048):
        self.dim = dim

    def embed(self, text: str) -> np.ndarray:
        idx: list[int] = []
        val: list[float] = []
        for f in _tokens(text):
            i, w = _feature(f, self.dim)
            idx.append(i)
            val.append(w)
        v = np.zeros(self.dim, dtype=np.float32)
        if idx:
            np.add.at(v, np.asarray(idx), np.asarray(val, dtype=np.float32))
        n = float(np.linalg.norm(v)) or 1.0
        return v / n

    def embed_many(self, texts: list[str]) -> np.ndarray:
        return np.stack([self.embed(t) for t in texts]) if texts else np.zeros((0, self.dim), np.float32)

    def release(self) -> None:
        """Nothing to free: the hashing embedder holds no model."""


class SemanticEmbedder:
    """Local sentence-transformer embeddings with a content-hash cache (see module docstring)."""

    def __init__(self, db=None, model_name: str = "BAAI/bge-small-en-v1.5", max_chars: int = 2000,
                 cache_dir: str | None = None):
        self.model_name = model_name
        self.name = model_name.split("/")[-1]
        self.db = db
        self.max_chars = max_chars
        self.cache_dir = cache_dir or os.environ.get("INTERNPILOT_MODEL_CACHE") or os.path.expanduser("~/.cache/internpilot/models")
        self._model: Any = None  # fastembed.TextEmbedding, loaded lazily
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def available() -> bool:
        try:
            import fastembed  # noqa: F401
            return True
        except ImportError:
            return False

    def _load(self):
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding

                Path(self.cache_dir).mkdir(parents=True, exist_ok=True)
                self._model = TextEmbedding(self.model_name, cache_dir=self.cache_dir,
                                            threads=max(1, min(2, os.cpu_count() or 1)))
        return self._model

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.model_name}\x00{text}".encode()).hexdigest()

    def embed_many(self, texts: list[str]) -> np.ndarray:
        texts = [(t or "")[: self.max_chars] for t in texts]
        keys = [self._key(t) for t in texts]
        found = self.db.emb_get_many(keys) if self.db is not None else {}
        missing = [i for i, k in enumerate(keys) if k not in found]
        self.hits += len(texts) - len(missing)
        self.misses += len(missing)
        if missing:
            vecs = list(self._load().embed([texts[i] for i in missing], batch_size=32))
            new = {}
            for i, v in zip(missing, vecs, strict=True):
                v = np.asarray(v, dtype=np.float32)
                v /= float(np.linalg.norm(v)) or 1.0
                found[keys[i]] = v
                new[keys[i]] = v
            if self.db is not None:
                self.db.emb_put_many(self.model_name, new)
        return np.stack([found[k] for k in keys]) if keys else np.zeros((0, 384), np.float32)

    def embed(self, text: str) -> np.ndarray:
        return self.embed_many([text])[0]

    def release(self) -> None:
        with self._lock:
            self._model = None


def cosine(a, b) -> float:
    return float(np.dot(a, b))


_default = HashingEmbedder()


def embed(text: str) -> np.ndarray:
    return _default.embed(text)


def similarity(a: str, b: str) -> float:
    return cosine(embed(a), embed(b))


def get_embedder(kind: str, db=None) -> Embedder:
    """`semantic` | `hashing` | `auto` (semantic when fastembed is installed)."""
    if kind == "semantic" or (kind == "auto" and SemanticEmbedder.available()):
        if SemanticEmbedder.available():
            return SemanticEmbedder(db)
        log.warning("fastembed not installed; falling back to the hashing embedder")
    return _default
