"""The one error type of the expression language: a message key, its arguments and the span
of the source it points at. The domain never builds message text (quality gates section 2);
the presentation formats ``code`` through the dictionaries."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from protobench.domain.validation import Issue, Level


class Code(StrEnum):
    """Message keys of every expression error; each exists in ``ru.toml`` and ``en.toml``."""

    # Lexer
    TOO_LONG = "expr.error.too_long"
    UNEXPECTED_CHAR = "expr.error.unexpected_char"
    UNEXPECTED_CHAR_CODE = "expr.error.unexpected_char_code"
    INVISIBLE_CHAR = "expr.error.invisible_char"
    USE_EQUALS = "expr.error.use_equals"
    BAD_NUMBER = "expr.error.bad_number"
    BAD_ESCAPE = "expr.error.bad_escape"
    UNTERMINATED_STRING = "expr.error.unterminated_string"
    BAD_BYTES_LITERAL = "expr.error.bad_bytes_literal"
    RESERVED_NAME = "expr.error.reserved_name"
    # Parser
    EXPECTED_EXPRESSION = "expr.error.expected_expression"
    EXPECTED_CLOSING = "expr.error.expected_closing"
    UNEXPECTED_TOKEN = "expr.error.unexpected_token"
    CHAINED_COMPARISON = "expr.error.chained_comparison"
    TOO_MANY_NODES = "expr.error.too_many_nodes"
    TOO_DEEP = "expr.error.too_deep"
    NOT_CALLABLE = "expr.error.not_callable"
    # Names and calls
    UNKNOWN_NAME = "expr.error.unknown_name"
    UNKNOWN_NAME_HINT = "expr.error.unknown_name_hint"
    UNKNOWN_FUNCTION = "expr.error.unknown_function"
    UNKNOWN_FUNCTION_HINT = "expr.error.unknown_function_hint"
    ARG_COUNT = "expr.error.arg_count"
    ARG_COUNT_EXACT = "expr.error.arg_count_exact"
    # Evaluation
    OPERAND_TYPE = "expr.error.operand_type"
    CONDITION_TYPE = "expr.error.condition_type"
    OPERAND_TYPES = "expr.error.operand_types"
    ARG_TYPE = "expr.error.arg_type"
    INT_RANGE = "expr.error.int_range"
    DIVISION_BY_ZERO = "expr.error.division_by_zero"
    FLOAT_NOT_FINITE = "expr.error.float_not_finite"
    MATH_DOMAIN = "expr.error.math_domain"
    POWER_DOMAIN = "expr.error.power_domain"
    EXPONENT_TOO_LARGE = "expr.error.exponent_too_large"
    SHIFT_COUNT = "expr.error.shift_count"
    VALUE_TOO_LARGE = "expr.error.value_too_large"
    BUDGET = "expr.error.budget"
    INDEX_RANGE = "expr.error.index_range"
    DECODE_SIZE = "expr.error.decode_size"
    BYTE_ORDER = "expr.error.byte_order"
    BYTE_ORDER_INT = "expr.error.byte_order_int"
    WIDTH = "expr.error.width"
    ENCODE_RANGE = "expr.error.encode_range"
    ENCODING = "expr.error.encoding"
    ENCODE_FAILED = "expr.error.encode_failed"
    PROVIDER_UNAVAILABLE = "expr.error.provider_unavailable"
    CHECKSUM_UNKNOWN = "expr.error.checksum_unknown"
    # Text, in the source or in the scope: half of a UTF-16 surrogate pair, not a character.
    SURROGATE = "expr.error.surrogate"
    # A Python failure that no check caught (a defect of the package, not of the text).
    INTERNAL = "expr.error.internal"


INTERNAL_FAILURES = (ArithmeticError, ValueError, MemoryError, RecursionError)
"""Python exceptions that :func:`parse` and :func:`evaluate` turn into :attr:`Code.INTERNAL`
at their boundary."""


class ExprError(Exception):
    """A lexing, parsing or evaluation failure.

    ``start`` and ``end`` are offsets into the source (end exclusive); ``args`` fill the
    placeholders of the message ``code``. The number a message agrees with is always the
    argument ``count``, from which the translator picks the plural form. Nothing else ever
    leaves the package."""

    __slots__ = ("args_", "code", "end", "start")

    def __init__(self, code: Code, start: int, end: int, /, **args: object) -> None:
        self.code = code
        self.start = start
        self.end = end
        self.args_: tuple[tuple[str, str], ...] = tuple(
            (key, str(value)) for key, value in sorted(args.items())
        )
        super().__init__(code.value, start, end)

    def __reduce__(self) -> tuple[Callable[..., ExprError], tuple[object, ...]]:
        """Pickle and copy through :func:`_rebuild`: the default replays ``self.args`` into
        ``__init__``, which takes a :class:`Code` and keyword arguments instead."""
        return (_rebuild, (self.code, self.start, self.end, self.args_))

    def arguments(self) -> dict[str, str]:
        """Return the message arguments as a mapping for the formatter."""
        return dict(self.args_)

    def to_issue(self, path: str = "") -> Issue:
        """The error as a validation :class:`Issue` (``offset`` added to the arguments)."""
        args = (*self.args_, ("offset", str(self.start)))
        return Issue(self.code.value, tuple(sorted(args)), Level.ERROR, path)


def _rebuild(code: Code, start: int, end: int, args: tuple[tuple[str, str], ...], /) -> ExprError:
    """An :class:`ExprError` from the parts :meth:`ExprError.__reduce__` saved."""
    return ExprError(code, start, end, **dict(args))
