"""Tree-walking evaluator. Every node visit charges the :class:`Budget`; every produced value
is checked against :class:`Limits` before the next operation uses it, and sizes are checked
before a bytes or str value is built. Recursion is bounded by the tree depth limit."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import cast

from protobench.domain.expr.errors import INTERNAL_FAILURES, Code, ExprError
from protobench.domain.expr.functions import CallSite, Environment
from protobench.domain.expr.limits import Budget, Limits
from protobench.domain.expr.nodes import (
    Binary,
    Call,
    Conditional,
    Index,
    Literal,
    Logic,
    Name,
    Node,
    Slice,
    Unary,
    Value,
)
from protobench.domain.expr.parser import Expression
from protobench.domain.expr.values import (
    check_size,
    check_text,
    checked,
    checked_float,
    checked_int,
    is_int,
    is_number,
    type_name,
)

CONSTANTS: Mapping[str, Value] = {"pi": math.pi, "e": math.e}
"""Constants of the language; they win over a scope key of the same name."""

_SCOPE_TYPES: frozenset[type] = frozenset({bool, int, float, bytes, str})


def evaluate(
    expression: Expression,
    scope: Mapping[str, Value],
    env: Environment | None = None,
    budget: Budget | None = None,
) -> Value:
    """Evaluate ``expression`` over the read-only ``scope``.

    ``budget`` defaults to a fresh one of ``env.limits.max_steps``; pass one to read the steps
    used or to share a budget between expressions. Raises :class:`ExprError` and nothing else
    for a well-typed scope (values of :data:`Value`); a scope value of another Python type is
    a caller bug (``TypeError``).

    An ``ArithmeticError``, ``ValueError``, ``MemoryError`` or ``RecursionError`` that no
    check of the package caught becomes :attr:`Code.INTERNAL` over the whole source, with
    the Python exception as its ``__cause__``: a backstop for a missed check, not a way to
    report text errors."""
    environment = env if env is not None else Environment()
    if budget is None:
        budget = Budget(environment.limits.max_steps)
    try:
        return _Evaluator(scope, environment, budget).run(expression.root)
    except INTERNAL_FAILURES as exc:
        raise ExprError(Code.INTERNAL, 0, len(expression.source)) from exc


HINT_NAME_CHARS = 64
"""Names and candidates longer than this get no spelling hint."""
HINT_CANDIDATES = 256
"""At most this many candidates of a close length are compared with an unknown name."""


def nearest(name: str, candidates: Iterable[str]) -> str | None:
    """The closest candidate, ties broken alphabetically, or ``None``.

    The cut-off grows with the length of ``name`` (GCC ``spellcheck.cc``): one edit up to 3
    characters, two up to 10, three above. Replacing the whole name is not a hint. Candidates
    are ASCII names of the language. The
    work is bounded whatever the scope: names over :data:`HINT_NAME_CHARS` are skipped, a
    candidate whose length alone puts it past the cut-off costs one comparison, at most
    :data:`HINT_CANDIDATES` others are compared, and each comparison fills only a band of
    the edit-distance table."""
    if len(name) > HINT_NAME_CHARS:
        return None
    limit = 1 if len(name) <= 3 else 2 if len(name) <= 10 else 3
    best: tuple[int, str] | None = None
    examined = 0
    for candidate in candidates:
        if not candidate.isascii():
            continue
        if abs(len(candidate) - len(name)) > limit or len(candidate) > HINT_NAME_CHARS:
            continue
        if examined == HINT_CANDIDATES:
            break
        examined += 1
        distance = _distance(name, candidate, limit)
        if (
            distance <= limit
            and distance < len(name)
            and (best is None or (distance, candidate) < best)
        ):
            best = (distance, candidate)
    return best[1] if best is not None else None


def _distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance of ``a`` and ``b`` when it is at most ``limit``, else
    ``limit + 1``. Only the cells with ``|i - j| <= limit`` are filled, and the walk stops
    when a whole row is past the limit (Ukkonen's cut-off): O(len(a) * limit)."""
    over = limit + 1
    if abs(len(a) - len(b)) > limit:
        return over
    previous = [min(j, over) for j in range(len(b) + 1)]
    for i in range(1, len(a) + 1):
        current = [over] * (len(b) + 1)
        current[0] = min(i, over)
        row_best = current[0]
        ca = a[i - 1]
        for j in range(max(1, i - limit), min(len(b), i + limit) + 1):
            cell = min(
                previous[j - 1] + (ca != b[j - 1]),
                previous[j] + 1,
                current[j - 1] + 1,
                over,
            )
            current[j] = cell
            row_best = min(row_best, cell)
        if row_best > limit:
            return over
        previous = current
    return previous[-1]


class _Evaluator:
    __slots__ = ("budget", "env", "limits", "readings", "scope")

    def __init__(self, scope: Mapping[str, Value], env: Environment, budget: Budget) -> None:
        self.scope = scope
        self.env = env
        self.limits: Limits = env.limits
        self.budget = budget
        self.readings: dict[str, int] = {}

    def run(self, node: Node) -> Value:
        self.budget.charge(node.start, node.end)
        match node:
            case Literal():
                return node.value
            case Name():
                return self.name(node)
            case Unary():
                return self.unary(node)
            case Binary():
                left = self.run(node.left)
                right = self.run(node.right)
                return self.binary(node, left, right)
            case Logic():
                return self.logic(node)
            case Conditional():
                return self.run(node.then if self.boolean(node.test, None) else node.other)
            case Call():
                return self.call(node)
            case Index():
                return self.index(node)
            case Slice():
                return self.slice(node)

    def boolean(self, node: Node, op: str | None) -> bool:
        """The bool value of ``node``: the operand of ``op`` (``and``, ``or``) or, for
        ``None``, the condition of a conditional expression."""
        value = self.run(node)
        if not isinstance(value, bool):
            if op is None:
                raise ExprError(Code.CONDITION_TYPE, node.start, node.end, type=type_name(value))
            raise ExprError(Code.OPERAND_TYPE, node.start, node.end, op=op, type=type_name(value))
        return value

    def name(self, node: Name) -> Value:
        if node.name in CONSTANTS:
            return CONSTANTS[node.name]
        if node.name in self.scope:
            value = cast(object, self.scope[node.name])
            # The exact type: a subclass such as a StrEnum member would compare unequal to
            # its own text, since equality and order want operands of one type.
            if type(value) not in _SCOPE_TYPES:
                raise TypeError(f"scope value {node.name!r} is {type(value).__name__}")
            assert isinstance(value, bool | int | float | bytes | str)
            value = checked(value, self.limits, node.start, node.end)
            if isinstance(value, str):
                # After the size check, so the scan never runs over a value past the limit.
                check_text(value, node.start, node.end)
            return value
        hint = nearest(node.name, [*CONSTANTS, *self.scope])
        if hint is None:
            raise ExprError(Code.UNKNOWN_NAME, node.start, node.end, name=node.name[:20])
        raise ExprError(
            Code.UNKNOWN_NAME_HINT, node.start, node.end, name=node.name[:20], hint=hint
        )

    def unary(self, node: Unary) -> Value:
        value = self.run(node.operand)
        op = node.op
        if op == "not":
            if not isinstance(value, bool):
                raise self.type_error(node, value)
            return not value
        if op == "~":
            if not is_int(value):
                raise self.type_error(node, value)
            assert isinstance(value, int)
            return checked_int(~int(value), self.limits, node.start, node.end)
        if not is_number(value):
            raise self.type_error(node, value)
        assert isinstance(value, int | float)
        result = -value if op == "-" else value
        return self.number(node, result)

    def type_error(self, node: Unary | Binary, value: Value) -> ExprError:
        return ExprError(Code.OPERAND_TYPE, node.start, node.end, op=node.op, type=type_name(value))

    def types_error(self, node: Binary, left: Value, right: Value) -> ExprError:
        return ExprError(
            Code.OPERAND_TYPES,
            node.start,
            node.end,
            op=node.op,
            left=type_name(left),
            right=type_name(right),
        )

    def number(self, node: Node, value: int | float) -> int | float:
        if isinstance(value, int):
            return checked_int(value, self.limits, node.start, node.end)
        return checked_float(value, node.start, node.end)

    def binary(self, node: Binary, left: Value, right: Value) -> Value:
        op = node.op
        if op in ("==", "!="):
            self.charge_compare(node, left, right)
            same = _equal(left, right)
            return same if op == "==" else not same
        if op in ("<", "<=", ">", ">="):
            return self.order(node, left, right)
        if op == "+" and isinstance(left, bytes | str) and type(left) is type(right):
            assert isinstance(right, bytes | str)
            check_size(len(left) + len(right), self.limits, node.start, node.end)
            self.budget.charge_units(node.start, node.end, len(left) + len(right))
            return left + right  # type: ignore[operator]
        if op == "*" and (isinstance(left, bytes | str) or isinstance(right, bytes | str)):
            return self.repeat(node, left, right)
        if op in ("&", "|", "^", "<<", ">>"):
            return self.bitwise(node, left, right)
        if not (is_number(left) and is_number(right)):
            raise self.types_error(node, left, right)
        assert isinstance(left, int | float) and isinstance(right, int | float)
        return self.arithmetic(node, left, right)

    def order(self, node: Binary, left: Value, right: Value) -> bool:
        comparable = (is_number(left) and is_number(right)) or (
            isinstance(left, bytes | str) and type(left) is type(right)
        )
        if not comparable:
            raise self.types_error(node, left, right)
        self.charge_compare(node, left, right)
        match node.op:
            case "<":
                return left < right  # type: ignore[operator]
            case "<=":
                return left <= right  # type: ignore[operator]
            case ">":
                return left > right  # type: ignore[operator]
            case _:
                return left >= right  # type: ignore[operator]

    def charge_compare(self, node: Binary, left: Value, right: Value) -> None:
        """A comparison of two bytes or two str values walks the shorter one."""
        if isinstance(left, bytes | str) and isinstance(right, bytes | str):
            self.budget.charge_units(node.start, node.end, min(len(left), len(right)))

    def repeat(self, node: Binary, left: Value, right: Value) -> Value:
        """``bytes * int`` and ``str * int`` (either order): the size is checked first."""
        if isinstance(left, bytes | str) and is_int(right):
            seq, count = left, right
        elif isinstance(right, bytes | str) and is_int(left):
            seq, count = right, left
        else:
            raise self.types_error(node, left, right)
        assert isinstance(count, int)
        if not seq or count <= 0:
            # CPython turns the count into an index before it looks at the length, so an
            # empty value times 2 ** 63 would overflow although the result is empty.
            return seq[:0]
        check_size(len(seq) * count, self.limits, node.start, node.end)
        self.budget.charge_units(node.start, node.end, len(seq) * count)
        return seq * count

    def bitwise(self, node: Binary, left: Value, right: Value) -> Value:
        if not (is_int(left) and is_int(right)):
            raise self.types_error(node, left, right)
        assert isinstance(left, int) and isinstance(right, int)
        match node.op:
            case "&":
                result = left & right
            case "|":
                result = left | right
            case "^":
                result = left ^ right
            case _:
                if not 0 <= right <= self.limits.max_shift:
                    raise ExprError(
                        Code.SHIFT_COUNT,
                        node.start,
                        node.end,
                        shift=right,
                        limit=self.limits.max_shift,
                    )
                result = left << right if node.op == "<<" else left >> right
        return checked_int(result, self.limits, node.start, node.end)

    def arithmetic(self, node: Binary, left: int | float, right: int | float) -> int | float:
        op = node.op
        if op in ("/", "//", "%") and right == 0:
            raise ExprError(Code.DIVISION_BY_ZERO, node.start, node.end)
        try:
            match op:
                case "+":
                    result = left + right
                case "-":
                    result = left - right
                case "*":
                    result = left * right
                case "/":
                    result = left / right
                case "//":
                    result = left // right
                case "%":
                    result = left % right
                case _:
                    result = self.power(node, left, right)
        except OverflowError:
            raise ExprError(Code.FLOAT_NOT_FINITE, node.start, node.end) from None
        return self.number(node, result)

    def power(self, node: Binary, base: int | float, exponent: int | float) -> int | float:
        if isinstance(base, int) and isinstance(exponent, int) and exponent >= 0:
            if exponent > self.limits.max_int_exponent:
                raise ExprError(
                    Code.EXPONENT_TOO_LARGE,
                    node.start,
                    node.end,
                    limit=self.limits.max_int_exponent,
                )
            result: int = base**exponent
            return result
        # Float power (a negative int exponent gives a float, as in Python).
        if base == 0 and exponent < 0:
            raise ExprError(Code.DIVISION_BY_ZERO, node.start, node.end)
        if base < 0 and isinstance(exponent, float) and not exponent.is_integer():
            # Python would return a complex number here. An int exponent is integral even
            # above 2 ** 53, where float() would round it.
            raise ExprError(Code.POWER_DOMAIN, node.start, node.end)
        try:
            return float(math.pow(base, exponent))
        except OverflowError:
            raise ExprError(Code.FLOAT_NOT_FINITE, node.start, node.end) from None

    def logic(self, node: Logic) -> bool:
        left = self.boolean(node.left, node.op)
        if node.op == "and" and not left:
            return False
        if node.op == "or" and left:
            return True
        return self.boolean(node.right, node.op)

    def call(self, node: Call) -> Value:
        registry = self.env.registry()
        function = registry.get(node.name)
        if function is None:
            hint = nearest(node.name, list(registry))
            if hint is None:
                raise ExprError(Code.UNKNOWN_FUNCTION, node.start, node.end, name=node.name[:20])
            raise ExprError(
                Code.UNKNOWN_FUNCTION_HINT, node.start, node.end, name=node.name[:20], hint=hint
            )
        if function.min_args == function.max_args != len(node.args):
            raise ExprError(
                Code.ARG_COUNT_EXACT, node.start, node.end, name=node.name, count=function.min_args
            )
        if not function.min_args <= len(node.args) <= function.max_args:
            extra = {"count": function.max_args} if function.max_args <= 1 else {}
            raise ExprError(
                Code.ARG_COUNT,
                node.start,
                node.end,
                name=node.name,
                min=function.min_args,
                max=function.max_args,
                **extra,
            )
        args = tuple(self.run(arg) for arg in node.args)
        site = CallSite(node.name, node.start, node.end, self.env, self.budget, self.readings)
        result = function.impl(site, args)
        if type(result) not in _SCOPE_TYPES:
            raise TypeError(f"function {node.name!r} returned {type(result).__name__}")
        if isinstance(result, str):
            check_text(result, node.start, node.end)
        return checked(result, self.limits, node.start, node.end)

    def index(self, node: Index) -> Value:
        target = self.run(node.target)
        position = self.run(node.index)
        if not isinstance(target, bytes | str) or not is_int(position):
            raise ExprError(
                Code.OPERAND_TYPES,
                node.start,
                node.end,
                op="[]",
                left=type_name(target),
                right=type_name(position),
            )
        assert isinstance(position, int)
        if not -len(target) <= position < len(target):
            raise ExprError(
                Code.INDEX_RANGE, node.start, node.end, index=position, length=len(target)
            )
        return target[position]

    def slice(self, node: Slice) -> Value:
        target = self.run(node.target)
        bounds: list[int | None] = []
        for bound in (node.lower, node.upper):
            if bound is None:
                bounds.append(None)
                continue
            value = self.run(bound)
            if not is_int(value):
                raise ExprError(
                    Code.OPERAND_TYPES,
                    node.start,
                    node.end,
                    op="[:]",
                    left=type_name(target),
                    right=type_name(value),
                )
            assert isinstance(value, int)
            bounds.append(value)
        if not isinstance(target, bytes | str):
            raise ExprError(
                Code.OPERAND_TYPES,
                node.start,
                node.end,
                op="[:]",
                left=type_name(target),
                right="int",
            )
        # The length of the copy, from a range: no copy is made before the charge.
        size = len(range(len(target))[bounds[0] : bounds[1]])
        self.budget.charge_units(node.start, node.end, size)
        return target[bounds[0] : bounds[1]]


def _equal(left: Value, right: Value) -> bool:
    """Numbers compare by value (``1 == 1.0``); other values only within their own type, so
    ``True == 1`` is false."""
    if is_number(left) and is_number(right):
        return left == right
    return type(left) is type(right) and left == right
