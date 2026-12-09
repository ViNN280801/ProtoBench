"""Fuzz the expression language (quality gates 1.1, architecture section 4): random text,
random token streams and grammar-built expressions never raise anything but ``ExprError``,
never exceed the budget, the value limits or the depth, and preview never moves a counter."""

from __future__ import annotations

import sys

from hypothesis import example, given
from hypothesis import strategies as st

from protobench.domain.expr import (
    Budget,
    Code,
    Environment,
    ExprError,
    FixedClock,
    Limits,
    Mode,
    StepCounter,
    Value,
    evaluate,
    parse,
)
from protobench.domain.expr.lexer import KEYWORDS

SCOPE: dict[str, Value] = {"x": 3, "y": -1.5, "t": True, "b": b"\x01\xff\x00", "s": "ab"}
SMALL = Limits(max_value_bytes=4096)
TOKENS = st.sampled_from(
    [
        *"+ - * / // % ** << >> & | ^ ~ == != < <= > >= ( ) [ ] , :".split(),
        *KEYWORDS,
        "0",
        "1",
        "64",
        "255",
        "0xFFFFFFFFFFFFFFFF",
        "1e308",
        "1.7e308",
        "308",
        "0x8000000000000000",
        "''",
        'x""',
        "0.5",
        "'ab'",
        'x"00 FF"',
        "x",
        "y",
        "t",
        "b",
        "s",
        "pi",
        "len",
        "u8",
        "i64",
        "be",
        "sum8",
        "bytes_of",
        "round",
        "counter",
        "now_ms",
        "a.__class__",
        "__import__",
    ]
)


class _Clock:
    """Counts its reads: preview must not read the clock."""

    def __init__(self) -> None:
        self.reads = 0

    def now_ms(self) -> int:
        self.reads += 1
        return 1000


def _check(source: str, limits: Limits = SMALL) -> None:
    counter = StepCounter(7)
    clock = _Clock()
    env = Environment(Mode.PREVIEW, counter=counter, clock=clock, limits=limits)
    try:
        expression = parse(source, limits)
    except ExprError as error:
        assert error.code is not Code.INTERNAL, source
        return
    assert expression.node_count <= limits.max_nodes
    assert expression.depth <= limits.max_depth
    try:
        value = evaluate(expression, SCOPE, env)
    except ExprError as error:
        # The boundary guard hides a Python failure from the caller, not from the fuzz.
        assert error.code is not Code.INTERNAL, source
        value = None
    if isinstance(value, bytes | str):
        assert len(value) <= limits.max_value_bytes
    if isinstance(value, int) and not isinstance(value, bool):
        assert limits.int_min <= value < limits.int_max
    if isinstance(value, float):
        assert value == value and abs(value) != float("inf")
    assert counter.value == 7
    assert clock.reads == 0


@given(st.text(max_size=200))
@example("")
@example("(" * 2000)
@example("-" * 999 + "1")
@example("'\\")
@example('x"0')
@example("1." + "0" * 990)
@example("9" * 1000)
def test_random_text_only_raises_expr_error(source: str) -> None:
    _check(source)


@given(st.lists(TOKENS, max_size=60).map(" ".join))
@example('x"00 FF" * 255 * 255')
@example("'ab' * 64 ** 2")
@example("2 ** 64 ** 64")
@example("0xFFFFFFFFFFFFFFFF << 64")
@example("1e308 * 1e308")
@example("round ( 1e308 )")
@example("bytes_of ( 'ab' * 255 * 255 )")
@example("round ( 1.7e308 , - 308 )")
@example("'' * 0xFFFFFFFFFFFFFFFF")
@example('x"" * 0x8000000000000000')
@example("~ 0xFFFFFFFFFFFFFFFF")
@example("- 0xFFFFFFFFFFFFFFFF")
def test_token_streams_only_raise_expr_error(source: str) -> None:
    _check(source)


def _grammar() -> st.SearchStrategy[str]:
    atoms = st.one_of(
        st.integers(-(2**63), 2**64 - 1).map(lambda n: f"({n})"),
        st.floats(allow_nan=False, allow_infinity=False).map(lambda f: f"({f!r})"),
        st.sampled_from(["x", "y", "t", "b", "s", "True", "False", "pi", "'ab'", 'x"01 02"']),
    )
    binary = st.sampled_from("+ - * / // % ** << >> & | ^ == != < <= > >= and or".split())
    unary = st.sampled_from(["-", "+", "~", "not "])
    calls = st.sampled_from(["len", "abs", "int", "float", "sqrt", "u8", "i16", "sum8", "ln"])

    def extend(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
        return st.one_of(
            st.tuples(inner, binary, inner).map(lambda p: f"({p[0]} {p[1]} {p[2]})"),
            st.tuples(unary, inner).map(lambda p: f"({p[0]}{p[1]})"),
            st.tuples(calls, inner).map(lambda p: f"{p[0]}({p[1]})"),
            st.tuples(inner, inner, inner).map(lambda p: f"({p[0]} if {p[1]} else {p[2]})"),
            st.tuples(inner, inner).map(lambda p: f"{p[0]}[{p[1]}]"),
            st.tuples(inner, inner).map(lambda p: f"({p[0]} * {p[1]})"),
        )

    return st.recursive(atoms, extend, max_leaves=40)


@given(_grammar())
@example("(b * (255)) * (255)")
@example("((2) ** (64))")
@example("((-8) ** (0.5))")
@example("u8(((-1) << (64)))")
def test_grammar_expressions_stay_within_limits(source: str) -> None:
    _check(source, Limits(max_value_bytes=4096, max_chars=4000))


@given(_grammar(), st.integers(1, 50))
def test_budget_is_never_exceeded(source: str, steps: int) -> None:
    limits = Limits(max_steps=steps, max_chars=4000)
    try:
        expression = parse(source, limits)
    except ExprError:
        return
    budget = Budget(steps)
    env = Environment(limits=limits, clock=FixedClock(), counter=StepCounter())
    try:
        evaluate(expression, SCOPE, env, budget)
    except ExprError:
        assert budget.used <= steps
        return
    # One step per visited node: a finished evaluation visited at most every node once.
    assert 1 <= budget.used <= min(steps, expression.node_count)


@given(_grammar())
def test_recursion_stays_far_below_the_interpreter_limit(source: str) -> None:
    limits = Limits(max_chars=4000)
    try:
        expression = parse(source, limits)
    except ExprError:
        return
    assert expression.depth <= limits.max_depth < sys.getrecursionlimit() // 8


def _full_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


@given(st.text("abc", max_size=12), st.text("abc", max_size=12), st.integers(0, 4))
@example("ab", "ba", 1)
@example("", "abcd", 3)
def test_banded_distance_agrees_with_the_full_table(a: str, b: str, limit: int) -> None:
    from protobench.domain.expr import evaluator

    distance = evaluator._distance  # pyright: ignore[reportPrivateUsage]
    assert distance(a, b, limit) == min(_full_distance(a, b), limit + 1)
