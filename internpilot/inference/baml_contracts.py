"""BAML as a second reader of the model's answers to form questions (decision 088, docs/benchmarks/baml.md).

On by default (`llm.baml`) for one workflow, `QuestionResolver.reason`. BAML (https://github.com/BoundaryML/baml, the v0
`baml-py` runtime) reads JSON that a strict parser rejects, which can save paying a dearer model to ask again.

* **It never sends anything.** `internpilot.llm.LLM` makes every request, so tiers, budgets, caching, retries and
  accounting are unchanged. There is no generated client, the declared BAML client points nowhere, and the runtime
  gets an empty environment, so it sees no API key and no key for BAML's own tracing service.
* **Pydantic stays first and last.** `repair` is called only when the strict parse of a finished answer failed, and
  what it reads must pass the same Pydantic model.
* **A repair may not change the answer.** BAML's parser is lenient by design: it completes a sentence that was cut
  off, picks one of two answers, and drops list items it cannot read. Any of those could put something the model did
  not say into an application, so `_same_words` accepts a reading only when it accounts for every word of the JSON.

Without the package, or with `llm.baml: off`, Pydantic reads alone. It is loaded on first use (about
30 MB of memory), not at start.
"""
from __future__ import annotations

import logging
import re
import types
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
SOURCE = Path(__file__).with_name("baml_src") / "contracts.baml"
# Pydantic model name -> BAML function. A schema that is not listed always keeps the Pydantic path.
CONTRACTS = {"Resolved": "ResolveField"}


class _Read(BaseModel, extra="allow"):
    """Holds whatever BAML read until the real Pydantic model validates it."""


def _reraise_exit(e: BaseException) -> None:
    """A panic in BAML's Rust code reaches Python as a BaseException that `except Exception` misses. It must not end
    an application, but a request to stop must still get through."""
    if isinstance(e, (KeyboardInterrupt, SystemExit, GeneratorExit)):
        raise e


@lru_cache(maxsize=1)
def _load() -> tuple[Any, Any] | None:
    """(runtime, module BAML looks its classes up in), or None when the package is missing or unusable."""
    try:
        from baml_py.baml_py import BamlRuntime, set_log_level

        # Its default level prints prompts and answers. One fixed "Failed to parse JSON object" line still reaches
        # stderr for some unreadable answers whatever the level; it holds no answer text.
        set_log_level("OFF")
        runtime = BamlRuntime.from_files("baml_src", {f"baml_src/{SOURCE.name}": SOURCE.read_text()}, {})
    except BaseException as e:  # noqa: BLE001 - optional: any problem here means the Pydantic path
        _reraise_exit(e)
        log.warning("BAML unavailable (%s); structured answers use Pydantic only", type(e).__name__)
        return None
    classes = types.ModuleType("internpilot_baml_types")
    classes.__getattr__ = lambda name: _Read  # type: ignore[method-assign]
    return runtime, classes


def format_text(schema: type[BaseModel]) -> str | None:
    """How BAML describes the type, or None when `schema` has no contract. Not sent to a model: the tests compare it
    with the Pydantic model, and the benchmark with the size of the JSON schema."""
    fn = CONTRACTS.get(schema.__name__)
    loaded = _load() if fn else None
    if loaded is None:
        return None
    runtime = loaded[0]
    request = runtime.build_request_sync(fn, {"instructions": ""}, runtime.create_context_manager(), None, None, {},
                                         False)
    return str(request.body.json()["messages"][0]["content"]).strip()


def repair(schema: type[T], text: str) -> T | None:
    """Read a finished answer that strict JSON parsing rejected; None unless it can be read without losing, adding or
    changing a word. The caller must not pass an answer that was cut off (a stop reason other than end of turn)."""
    fn = CONTRACTS.get(schema.__name__)
    if not fn or "{" not in text:
        return None
    loaded = _load()
    if loaded is None:
        return None
    runtime, classes = loaded
    try:
        read = runtime.parse_llm_response(fn, text, classes, classes, classes, False,
                                          runtime.create_context_manager(), None, None, {})
        data = _without_nulls(read.model_dump())
        if not _same_words(text, data):
            return None
        return schema.model_validate(data)
    except (ValidationError, ValueError):
        return None
    except BaseException as e:  # noqa: BLE001 - BamlError and anything else: the answer stays unreadable
        _reraise_exit(e)
        log.debug("BAML could not read an answer (%s)", type(e).__name__)
        return None


# ------------------------------------------------------------------ nothing lost, added or changed
def _without_nulls(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _without_nulls(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_without_nulls(x) for x in v if x is not None]
    return v


def _names_and_values(v: Any, names: set[str], values: list[str]) -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            names.add(k)
            _names_and_values(x, names, values)
    elif isinstance(v, list):
        for x in v:
            _names_and_values(x, names, values)
    else:
        values.append(_plain(str(v)))


_ESCAPE = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(.))', re.S)


def _unescape(text: str) -> str:
    return _ESCAPE.sub(lambda m: chr(int(m[1], 16)) if m[1] else {"n": "\n", "t": "\t", "r": "\r", "b": "\b",
                                                                "f": "\f"}.get(m[2], m[2]), text)


# Quotation marks that belong in a sentence: "like this", 'like this', don't, students' work. Not beside a comma: with
# the quotes of a list damaged, `a, "b", c` may be one item or three.
_QUOTED = re.compile(r"""(?:(?<=^)|(?<=[\s(]))(["'])(?=[^\s"',:])[^"{}\[\]]*?[^\s"'{\[:]\1(?=$|[\s.;:!?)])""")
_BESIDE_COMMA = re.compile(r"""["']\s*,|,\s*["']""")
_INNER = re.compile(r"(?<=\w)'(?=\w)")
_APOSTROPHE = re.compile(r"(?<=\w)'(?=\w)|(?<=s)'(?=\s\w)")
# More of the answer after the last closing brace: a list, or a quoted field name.
_MORE_JSON = re.compile(r"""[{\[\]]|\w["']\s*:""")


def _stray_syntax(value: str, single_quoted: bool) -> bool:
    """True when JSON punctuation ended up inside a value: a quote with no partner (two strings read as one, or a
    string that began or ended in the wrong place), or a separator or bracket at either end. In an answer written
    with single quotes, `students' work` could be the end of a string, so only an apostrophe inside a word is safe."""
    if value[:1] in tuple(",:]}") or value[-1:] in tuple(",:[{]}"):
        return True
    value = (_INNER if single_quoted else _APOSTROPHE).sub("", value)
    return bool(_BESIDE_COMMA.search(value) or re.search(r"""["']""", _QUOTED.sub(" ", value)))


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def _same_words(text: str, data: Any) -> bool:
    """True when `data` is the whole JSON part of `text`: every bracket is closed (nothing was cut off), every value
    appears in it word for word, and once the values and field names are taken out no word is left over (nothing was
    dropped, and there was no second answer). A value holding stray JSON punctuation counts as changed."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start or _MORE_JSON.search(text[end:]):
        return False
    region = text[start:end + 1]
    if region.count("{") != region.count("}") or region.count("[") != region.count("]"):
        return False
    names: set[str] = set()
    values: list[str] = []
    _names_and_values(data, names, values)
    if not names:
        return False
    rest = _plain(_unescape(region))
    # A null field was left out of `data`; its name is still in the text, with nothing after it but null.
    rest = re.sub(r"""["']?\w+["']?\s*:\s*(?:null|none)(?=\s*[,}])""", " ", rest)
    keys = "|".join(re.escape(n.casefold()) for n in names)
    rest = re.sub(rf"""["'](?:{keys})["']\s*:|(?<=[{{,])\s*(?:{keys})\s*:""", " ", rest)
    single_quoted = bool(re.search(r"\w'\s*:", region))
    for value in sorted(values, key=len, reverse=True):
        if value not in rest or _stray_syntax(value, single_quoted):
            return False
        rest = rest.replace(value, "\x00", 1)
    return not re.search(r"\w", rest)
