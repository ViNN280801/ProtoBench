"""Value checks shared by the evaluator and the functions: every produced value stays inside
:class:`Limits` (A24, A25) or the evaluation fails with :class:`ExprError`."""

from __future__ import annotations

import math

from protobench.domain.expr.errors import Code, ExprError
from protobench.domain.expr.limits import Limits
from protobench.domain.expr.nodes import Value


def type_name(value: object) -> str:
    """The language's name of a value's type (shown in messages, not translated)."""
    match value:
        case bool():
            return "bool"
        case int():
            return "int"
        case float():
            return "float"
        case bytes():
            return "bytes"
        case str():
            return "str"
        case _:
            return type(value).__name__


def is_number(value: object) -> bool:
    """int or float; bool is not a number in this language."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def is_int(value: object) -> bool:
    """An int that is not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def checked_int(value: int, limits: Limits, start: int, end: int) -> int:
    """``value`` if it lies in ``[int_min, int_max)``."""
    if not limits.int_min <= value < limits.int_max:
        raise ExprError(Code.INT_RANGE, start, end, min=limits.int_min, max=limits.int_max - 1)
    return value


def checked_float(value: float, start: int, end: int) -> float:
    """``value`` if it is finite (no inf, no NaN)."""
    if not math.isfinite(value):
        raise ExprError(Code.FLOAT_NOT_FINITE, start, end)
    return value


def check_size(size: int, limits: Limits, start: int, end: int) -> None:
    """Fail when a bytes or str value of ``size`` units would exceed the value limit; called
    before the value is built, so a repeat or a join never allocates past it."""
    if size > limits.max_value_bytes:
        raise ExprError(Code.VALUE_TOO_LARGE, start, end, count=limits.max_value_bytes)


def check_text(text: str, start: int, end: int) -> None:
    """Fail when ``text`` holds a lone surrogate (it came from outside, as a scope value).

    UTF-8 refuses exactly the surrogates, and the codec finds the first one at C speed."""
    if text.isascii():
        return
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        code = f"{ord(text[exc.start]):04X}"
        raise ExprError(Code.SURROGATE, start, end, code=code) from None


def checked(value: Value, limits: Limits, start: int, end: int) -> Value:
    """Any value checked against the limits of its type."""
    if is_int(value):
        assert isinstance(value, int)
        return checked_int(value, limits, start, end)
    if isinstance(value, float):
        return checked_float(value, start, end)
    if isinstance(value, bytes | str):
        check_size(len(value), limits, start, end)
    return value
