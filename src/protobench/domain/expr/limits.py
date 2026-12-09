"""Limits of the expression language (architecture A24, A25) and the evaluation budget."""

from __future__ import annotations

import sys
from dataclasses import asdict, dataclass

from protobench.domain.expr.errors import Code, ExprError


@dataclass(frozen=True, slots=True)
class Limits:
    """Every bound the lexer, parser and evaluator enforce.

    ``int_min`` is inclusive and ``int_max`` exclusive: every int a literal, an operation or a
    function yields lies in ``[int_min, int_max)``, else the evaluation fails (A24)."""

    max_chars: int = 1000
    max_nodes: int = 256
    max_depth: int = 32
    max_value_bytes: int = 64 * 1024
    max_steps: int = 10_000
    max_int_exponent: int = 64
    max_shift: int = 64
    int_min: int = -(2**63)
    int_max: int = 2**64

    def __post_init__(self) -> None:
        """Refuse limits the package cannot keep: ``TypeError`` for a field that is not an
        int, ``ValueError`` for one out of its range. Limits are set by code, never by the
        text of an expression, so a bad value is a programming error, not a message.

        - ``max_chars`` at most ``sys.get_int_max_str_digits()`` (when it is not 0): CPython
          refuses to convert a longer decimal literal.
        - ``max_depth`` at most :data:`MAX_DEPTH`: the parser and the evaluator recurse a
          few frames per level, far below Python's recursion limit.
        - ``max_int_exponent`` and ``max_shift`` in ``0..MAX_BITS``, ``int_min`` in
          ``-2 ** MAX_BITS..0`` and ``int_max`` in ``1..2 ** MAX_BITS``: a power or a shift is
          built before its range check, and a message shows the bounds as text.
        - every other limit at least 1."""
        values = asdict(self)
        for name, value in values.items():
            if type(value) is not int:
                raise TypeError(f"Limits.{name} must be an int, not {type(value).__name__}")
        digits = sys.get_int_max_str_digits()
        bounds = {
            "max_chars": (1, digits if digits else None),
            "max_nodes": (1, None),
            "max_depth": (1, MAX_DEPTH),
            "max_value_bytes": (1, None),
            "max_steps": (1, None),
            "max_int_exponent": (0, MAX_BITS),
            "max_shift": (0, MAX_BITS),
            "int_min": (-(2**MAX_BITS), 0),
            "int_max": (1, 2**MAX_BITS),
        }
        for name, (low, high) in bounds.items():
            value = values[name]
            if value < low or (high is not None and value > high):
                upper = "" if high is None else f" and at most {high}"
                raise ValueError(f"Limits.{name} must be at least {low}{upper}")


MAX_DEPTH = 128
"""Upper bound of :attr:`Limits.max_depth`."""
MAX_BITS = 1024
"""Upper bound of the int range, the int exponent and the shift count of :class:`Limits`."""


DEFAULT_LIMITS = Limits()


class Budget:
    """Steps left for one evaluation; every node visit charges one step.

    Mutable on purpose: one budget object travels through one evaluation and is not shared."""

    __slots__ = ("_left", "limit")

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._left = limit

    @property
    def used(self) -> int:
        """Steps charged so far."""
        return self.limit - self._left

    def charge(self, start: int, end: int, steps: int = 1) -> None:
        """Take ``steps``; fail with :attr:`Code.BUDGET` at the node ``start..end`` when the
        budget runs out."""
        if steps > self._left:
            self._left = 0
            raise ExprError(Code.BUDGET, start, end, limit=self.limit)
        self._left -= steps
