"""TOML translation catalogues (product spec section 10).

A catalogue has the header keys ``format`` (1), ``language`` and ``plural`` (a rule of
:mod:`protobench_ui.application.i18n.plural`); every other table gives dotted keys
(``[menu.file]`` ``open = "..."``). A table whose keys are all CLDR categories and that has
``other`` is a plural message. Every text is checked against the formatter grammar.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass

from protobench_ui.application.i18n.format import TemplateError, parse_template
from protobench_ui.application.i18n.plural import CATEGORIES, RULES, required_categories

FORMAT = 1
MAX_BYTES = 1024 * 1024
MAX_DEPTH = 8
MAX_KEYS = 20000
MAX_TEXT = 4096
_SEGMENT_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_HEADER = ("format", "language", "plural")

type Message = str | Mapping[str, str]


class CatalogueError(ValueError):
    """A refused catalogue: ``code`` names the defect, ``path`` the key."""

    def __init__(self, code: str, path: str = "") -> None:
        super().__init__(f"{code}: {path}" if path else code)
        self.code = code
        self.path = path


@dataclass(frozen=True, slots=True)
class Catalogue:
    """Messages of one language by dotted key."""

    language: str
    plural: str
    messages: Mapping[str, Message]


def _is_plural(table: Mapping[str, object]) -> bool:
    return "other" in table and all(k in CATEGORIES for k in table)


def _check_text(text: object, path: str) -> str:
    if not isinstance(text, str):
        raise CatalogueError("not_text", path)
    if len(text) > MAX_TEXT:
        raise CatalogueError("text_too_long", path)
    try:
        parse_template(text)
    except TemplateError as exc:
        raise CatalogueError("bad_template", path) from exc
    return text


def _flatten(table: Mapping[str, object], prefix: str, depth: int, out: dict[str, Message]) -> None:
    if depth > MAX_DEPTH:
        raise CatalogueError("too_deep", prefix)
    for key, value in table.items():
        if not _SEGMENT_RE.fullmatch(key):
            raise CatalogueError("bad_key", f"{prefix}{key}")
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            sub: dict[str, object] = value  # pyright: ignore[reportUnknownVariableType]
            if _is_plural(sub):
                out[path] = {k: _check_text(v, f"{path}.{k}") for k, v in sub.items()}
            else:
                _flatten(sub, path + ".", depth + 1, out)
        else:
            out[path] = _check_text(value, path)
        if len(out) > MAX_KEYS:
            raise CatalogueError("too_many_keys")


def load_catalogue(data: bytes) -> Catalogue:
    """Parse and check catalogue ``data``; raise :class:`CatalogueError` when refused."""
    if len(data) > MAX_BYTES:
        raise CatalogueError("too_large")
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError) as exc:
        raise CatalogueError("syntax") from exc
    if doc.get("format") != FORMAT:
        raise CatalogueError("format", "format")
    language = doc.get("language")
    plural = doc.get("plural")
    if not isinstance(language, str) or not _SEGMENT_RE.fullmatch(language):
        raise CatalogueError("language", "language")
    if not isinstance(plural, str) or plural not in RULES:
        raise CatalogueError("plural_rule", "plural")
    messages: dict[str, Message] = {}
    body = {k: v for k, v in doc.items() if k not in _HEADER}
    _flatten(body, "", 1, messages)
    needed = required_categories(plural)
    for key, message in messages.items():
        if not isinstance(message, str) and frozenset(message) != needed:
            raise CatalogueError("plural_forms", key)
    return Catalogue(language, plural, messages)
