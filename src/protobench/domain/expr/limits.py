"""Limits of the expression language (architecture A24, A25) and the evaluation budget."""

from __future__ import annotations

from dataclasses import dataclass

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
