"""Own ``{name}`` formatter (architecture A61).

``str.format`` is not used on dictionary text: it allows attribute and item access such as
``{0.__class__}``. Grammar: ``{name}`` with ``name`` an identifier of ASCII letters, digits
and ``_``; ``{{`` and ``}}`` give literal braces; anything else is a :class:`TemplateError`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass

_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


class TemplateError(ValueError):
    """A template outside the grammar; ``position`` is the offending index."""

    def __init__(self, position: int) -> None:
        super().__init__(f"bad template at {position}")
        self.position = position


@dataclass(frozen=True, slots=True)
class _Field:
    name: str


type _Part = str | _Field


def parse_template(template: str) -> tuple[_Part, ...]:
    """Split ``template`` into literal text and fields."""
    parts: list[_Part] = []
    literal: list[str] = []
    i = 0
    n = len(template)
    while i < n:
        ch = template[i]
        if ch == "{":
            if template.startswith("{{", i):
                literal.append("{")
                i += 2
                continue
            end = template.find("}", i + 1)
            name = template[i + 1 : end] if end > 0 else ""
            if end < 0 or not _NAME_RE.fullmatch(name):
                raise TemplateError(i)
            if literal:
                parts.append("".join(literal))
                literal = []
            parts.append(_Field(name))
            i = end + 1
            continue
        if ch == "}":
            if template.startswith("}}", i):
                literal.append("}")
                i += 2
                continue
            raise TemplateError(i)
        literal.append(ch)
        i += 1
    if literal:
        parts.append("".join(literal))
    return tuple(parts)


def placeholders(template: str) -> frozenset[str]:
    """Return the field names of ``template``."""
    return frozenset(p.name for p in parse_template(template) if isinstance(p, _Field))


def format_text(template: str, args: Mapping[str, object]) -> str:
    """Substitute ``args`` into ``template``; a missing argument stays visible as ``{name}``."""
    out: list[str] = []
    for part in parse_template(template):
        if isinstance(part, _Field):
            out.append(
                format_value(args[part.name]) if part.name in args else "{" + part.name + "}"
            )
        else:
            out.append(part)
    return "".join(out)


def format_value(value: object) -> str:
    """Text of an argument; numbers always with a decimal point (never a comma)."""
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and abs(value) < 1e16:
            return f"{value:.1f}"
        return repr(value)
    return str(value)
