"""CLDR plural categories for the shipped languages.

Rules from unicode-org/cldr ``common/supplemental/plurals.xml``:

- ru: one ``v = 0 and i % 10 = 1 and i % 100 != 11``; few ``v = 0 and i % 10 = 2..4 and
  i % 100 != 12..14``; many ``v = 0 and (i % 10 = 0 or i % 10 = 5..9 or i % 100 = 11..14)``;
  other for everything else (fractions).
- en: one ``i = 1 and v = 0``; other.

``i`` is the integer part, ``v`` the number of visible fraction digits.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

CATEGORIES = ("zero", "one", "two", "few", "many", "other")


def operands(number: int | float | str) -> tuple[int, int]:
    """Return ``(i, v)`` of ``number``; a string keeps its fraction digits (``"1.0"``: v=1)."""
    if isinstance(number, bool):
        raise ValueError("bool is not a number")
    if isinstance(number, int):
        return abs(number), 0
    text = repr(number) if isinstance(number, float) else number.strip()
    if isinstance(number, float) and not math.isfinite(number):
        raise ValueError("not a finite number")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {text!r}") from exc
    if not dec.is_finite():
        raise ValueError("not a finite number")
    exponent = dec.as_tuple().exponent
    assert isinstance(exponent, int)
    visible = max(0, -exponent)
    return int(abs(dec)), visible


def _ru(i: int, v: int) -> str:
    if v != 0:
        return "other"
    if i % 10 == 1 and i % 100 != 11:
        return "one"
    if 2 <= i % 10 <= 4 and not 12 <= i % 100 <= 14:
        return "few"
    return "many"


def _en(i: int, v: int) -> str:
    return "one" if i == 1 and v == 0 else "other"


RULES: dict[str, tuple[frozenset[str], Callable[[int, int], str]]] = {
    "ru": (frozenset({"one", "few", "many", "other"}), _ru),
    "en": (frozenset({"one", "other"}), _en),
}


def category(rule: str, number: int | float | str) -> str:
    """Return the CLDR category of ``number`` under ``rule``."""
    _, func = RULES[rule]
    i, v = operands(number)
    return func(i, v)


def required_categories(rule: str) -> frozenset[str]:
    """Return the categories a plural message must have under ``rule``."""
    return RULES[rule][0]
