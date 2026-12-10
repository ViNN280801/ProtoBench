"""Evaluator and function whitelist: integer and float semantics, limits, budget, providers."""

from __future__ import annotations

import copy
import math
import pickle
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import SupportsIndex

import pytest

from protobench.domain.expr import (
    BUILTINS,
    DEFAULT_LIMITS,
    UNITS_PER_STEP,
    Budget,
    CallSite,
    Code,
    Environment,
    ExprError,
    FixedClock,
    Function,
    Limits,
    Mode,
    StepCounter,
    Value,
    evaluate,
    parse,
)
from protobench.domain.expr import evaluator
from protobench.domain.expr.evaluator import HINT_CANDIDATES, HINT_NAME_CHARS, nearest
from protobench.application.i18n.catalogue import Catalogue
from protobench.application.i18n.format import format_text
from protobench.application.i18n.plural import category
from protobench.application.i18n.translator import Translator
from protobench.domain.validation import Issue, Level

SCOPE: dict[str, Value] = {
    "x": 7,
    "f": 2.5,
    "t": True,
    "b": b"\x01\x02\xff",
    "s": "abc",
    "frame": b"\x02\x10\x20",
    "role.cmd.field": 4,
}


def run(
    source: str, env: Environment | None = None, scope: Mapping[str, Value] | None = None
) -> Value:
    environment = env or Environment()
    return evaluate(
        parse(source, environment.limits), SCOPE if scope is None else scope, environment
    )


def fails(source: str, env: Environment | None = None) -> ExprError:
    with pytest.raises(ExprError) as info:
        run(source, env)
    return info.value


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("1 + 2 * 3", 7),
        ("x - 10", -3),
        ("7 / 2", 3.5),
        ("8 / 2", 4.0),
        ("7 // 2", 3),
        ("-7 // 2", -4),
        ("7 % -2", -1),
        ("7.5 // 2", 3.0),
        ("7.5 % 2", 1.5),
        ("2 ** 10", 1024),
        ("0xFFFFFFFFFFFFFFFF - 1", 2**64 - 2),
        ("(-2) ** 63", -(2**63)),
        ("2 ** -2", 0.25),
        ("4.0 ** 0.5", 2.0),
        ("(-8.0) ** 2.0", 64.0),
        ("(-2.0) ** 3", -8.0),
        ("(-2) ** -1", -0.5),
        ("(-1.0) ** 1e20", 1.0),
        # Python turns an int exponent into a float, so its parity above 2 ** 53 is lost.
        ("(-1.0) ** 9007199254740992", 1.0),
        ("(-1.0) ** 9007199254740993", 1.0),
        ("(-1.0) ** 0xFFFFFFFFFFFFFFFF", 1.0),
        ("-x", -7),
        ("+f", 2.5),
        ("~0", -1),
        ("0xF0 | 0x0F", 0xFF),
        ("0xFF & 0x0F", 0x0F),
        ("0xFF ^ 0x0F", 0xF0),
        ("1 << 63", 2**63),
        ("-8 >> 1", -4),
        ("x > 5 and x < 10", True),
        ("x < 5 or s == 'abc'", True),
        ("not t", False),
        ("not not t", True),
        ("t and not not t", True),
        ("1 if t else 2", 1),
        ("1 if not t else 2", 2),
        ("1 == 1.0", True),
        ("True == 1", False),
        ("b == b", True),
        ("s != 'abc'", False),
        ("x <= 7", True),
        ("x >= 8", False),
        ("'a' < 'b'", True),
        ('b > x"01"', True),
        ('b + x"00"', b"\x01\x02\xff\x00"),
        ("s + 'd'", "abcd"),
        ('x"ab" * 3', b"\xab\xab\xab"),
        ("2 * 'ab'", "abab"),
        ("'ab' * -1", ""),
        ("'ab' * 0", ""),
        ("'' * 0x7FFFFFFFFFFFFFFF", ""),
        ("'' * 0x8000000000000000", ""),
        ('x"" * 0xFFFFFFFFFFFFFFFF', b""),
        ("0xFFFFFFFFFFFFFFFF * ''", ""),
        ("'ab'[2:] * 9223372036854775808", ""),
        ("b[0]", 1),
        ("b[-1]", 255),
        ("s[1]", "b"),
        ("b[1:]", b"\x02\xff"),
        ("s[:-1]", "ab"),
        ("b[:]", b"\x01\x02\xff"),
        ("role.cmd.field * 2", 8),
        ("pi", math.pi),
        ("e", math.e),
    ],
)
def test_values(source: str, value: Value) -> None:
    result = run(source)
    assert result == value
    assert type(result) is type(value)


def test_short_circuit_skips_the_failing_side() -> None:
    assert run("not t and 1 / 0 == 1") is False
    assert run("t or 1 / 0 == 1") is True
    assert run("1 if t else 1 / 0") == 1


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("2 ** 64", Code.INT_RANGE),
        ("-(2 ** 63) - 1", Code.INT_RANGE),
        ("2 ** 65", Code.EXPONENT_TOO_LARGE),
        ("10 ** 64", Code.INT_RANGE),
        ("1 << 64", Code.INT_RANGE),
        ("1 << 65", Code.SHIFT_COUNT),
        ("1 >> -1", Code.SHIFT_COUNT),
        ("1 / 0", Code.DIVISION_BY_ZERO),
        ("1 // 0", Code.DIVISION_BY_ZERO),
        ("1 % 0.0", Code.DIVISION_BY_ZERO),
        ("0 ** -1", Code.DIVISION_BY_ZERO),
        ("(-8) ** 0.5", Code.POWER_DOMAIN),
        ("(-1.0) ** 2.5", Code.POWER_DOMAIN),
        ("(-2.0) ** 9007199254740993", Code.FLOAT_NOT_FINITE),
        ("10.0 ** 400", Code.FLOAT_NOT_FINITE),
        ("1e300 * 1e300", Code.FLOAT_NOT_FINITE),
        ("-1e300 * 1e300", Code.FLOAT_NOT_FINITE),
        ("~f", Code.OPERAND_TYPE),
        ("-s", Code.OPERAND_TYPE),
        ("not 1", Code.OPERAND_TYPE),
        ("1 and t", Code.OPERAND_TYPE),
        ("t and 1", Code.OPERAND_TYPE),
        ("1 if 1 else 2", Code.CONDITION_TYPE),
        ("t + 1", Code.OPERAND_TYPES),
        ("s + b", Code.OPERAND_TYPES),
        ("s % 3", Code.OPERAND_TYPES),
        ("f & 1", Code.OPERAND_TYPES),
        ("t | t", Code.OPERAND_TYPES),
        ("s < 1", Code.OPERAND_TYPES),
        ("b < s", Code.OPERAND_TYPES),
        ("s * s", Code.OPERAND_TYPES),
        ("s * 1.5", Code.OPERAND_TYPES),
        ("x[0]", Code.OPERAND_TYPES),
        ("b[f]", Code.OPERAND_TYPES),
        ("x[1:]", Code.OPERAND_TYPES),
        ("b[s:]", Code.OPERAND_TYPES),
        ("b[3]", Code.INDEX_RANGE),
        ("b[-4]", Code.INDEX_RANGE),
        ("nothing_here", Code.UNKNOWN_NAME),
        ("2 ** 64 - 1", Code.INT_RANGE),
        ("frme", Code.UNKNOWN_NAME_HINT),
        ("nosuch()", Code.UNKNOWN_FUNCTION),
        ("lenn(s)", Code.UNKNOWN_FUNCTION_HINT),
        ("len()", Code.ARG_COUNT_EXACT),
        ("len(s, s)", Code.ARG_COUNT_EXACT),
        ("min(1)", Code.ARG_COUNT),
        ("round()", Code.ARG_COUNT),
        ('x"00" * 65537', Code.VALUE_TOO_LARGE),
        ("'a' * 65537", Code.VALUE_TOO_LARGE),
    ],
)
def test_errors(source: str, code: Code) -> None:
    assert fails(source).code is code


class _CountedText(str):
    def __init__(self, value: str) -> None:
        self.reads = 0

    def __getitem__(
        self,
        index: SupportsIndex
        | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None],
    ) -> str:
        self.reads += 1
        return super().__getitem__(index)


def test_unknown_name_hint_has_counted_work_bounds() -> None:
    """The band never becomes a full row, and a row past the limit stops the walk."""
    candidate = _CountedText("a" * 60 + "0000")
    distance = evaluator._distance  # pyright: ignore[reportPrivateUsage]
    assert distance("a" * 60 + "zzzz", candidate, 3) == 4
    assert candidate.reads <= 64 * (2 * 3 + 1)

    early = _CountedText("wxyzab")
    assert distance("abcdef", early, 1) == 2
    assert early.reads == 5


def test_error_arguments_and_issue() -> None:
    error = fails("frme")
    assert error.arguments() == {"hint": "frame", "name": "frme"}
    assert (error.start, error.end) == (0, 4)
    assert error.to_issue("cmd.a") == Issue(
        "expr.error.unknown_name_hint",
        (("hint", "frame"), ("name", "frme"), ("offset", "0")),
        Level.ERROR,
        "cmd.a",
    )
    assert fails("x + s").arguments() == {"left": "int", "op": "+", "right": "str"}


@pytest.mark.parametrize(
    "duplicate",
    [lambda e: pickle.loads(pickle.dumps(e)), copy.copy, copy.deepcopy],
    ids=["pickle", "copy", "deepcopy"],
)
def test_expr_error_survives_pickle_and_copy(duplicate: Callable[[ExprError], object]) -> None:
    """An error crosses a process boundary (a process pool, pytest-xdist) intact."""
    error = ExprError(Code.DECODE_SIZE, 3, 9, name="u16", count=2, actual=1)
    twin = duplicate(error)
    assert isinstance(twin, ExprError)
    assert twin is not error
    assert (twin.code, twin.start, twin.end) == (Code.DECODE_SIZE, 3, 9)
    assert twin.code is Code.DECODE_SIZE
    assert twin.args_ == error.args_
    assert twin.arguments() == {"actual": "1", "count": "2", "name": "u16"}
    assert twin.args == error.args
    assert twin.to_issue("p") == error.to_issue("p")


def test_value_limit_is_inclusive() -> None:
    assert len(run('x"00" * 65536')) == 65536  # type: ignore[arg-type]
    big = {"v": b"\x00" * 65536}
    assert run('len(v + x"")', scope=big) == 65536
    with pytest.raises(ExprError) as info:
        run('len(v + x"00")', scope=big)
    assert info.value.code is Code.VALUE_TOO_LARGE


def test_scope_values_are_checked() -> None:
    for scope, code in (
        ({"v": b"\x00" * 65537}, Code.VALUE_TOO_LARGE),
        ({"v": 2**64}, Code.INT_RANGE),
        ({"v": math.inf}, Code.FLOAT_NOT_FINITE),
    ):
        with pytest.raises(ExprError) as info:
            run("v", scope=scope)
        assert info.value.code is code
    with pytest.raises(TypeError):
        run("v", scope={"v": [1]})  # type: ignore[dict-item]


class _Kind(StrEnum):
    SEND = "send"


class _Number(IntEnum):
    ONE = 1


class _Text(str):
    pass


class _Data(bytes):
    pass


class _Real(float):
    pass


@pytest.mark.parametrize("value", [_Kind.SEND, _Number.ONE, _Text("a"), _Data(b"a"), _Real(1.5)])
def test_scope_values_of_a_subclass_are_refused(value: object) -> None:
    """``kind == 'send'`` would be false for a StrEnum member, and ``+`` would refuse two
    strs: a subclass is a caller bug like any other foreign type."""
    with pytest.raises(TypeError, match="scope value 'v' is"):
        run("v", scope={"v": value})  # type: ignore[dict-item]


def test_scope_text_with_a_lone_surrogate_is_refused() -> None:
    with pytest.raises(ExprError) as info:
        run("1 if len(v) > 0 else 2", scope={"v": "ab\udc80"})
    error = info.value
    assert (error.code, error.start, error.end) == (Code.SURROGATE, 9, 10)
    assert error.arguments() == {"code": "DC80"}
    assert run("v + 'a'", scope={"v": "\U0001f600"}) == "\U0001f600a"
    # The size is checked first: no scan over a value past the limit.
    with pytest.raises(ExprError) as info:
        run("v", scope={"v": "\udc80" * 65537})
    assert info.value.code is Code.VALUE_TOO_LARGE


def test_unknown_name_skips_non_ascii_candidates() -> None:
    with pytest.raises(ExprError) as info:
        run("abc", scope={"ab\ud800": 1})
    assert info.value.code is Code.UNKNOWN_NAME
    assert info.value.arguments() == {"name": "abc"}


def test_constants_win_over_scope() -> None:
    assert run("pi", scope={"pi": 3}) == math.pi


def test_budget_counts_every_visit() -> None:
    env = Environment(limits=Limits(max_steps=3))
    assert run("1 + 2", env) == 3
    error = fails("1 + 2 + 3", env)
    assert error.code is Code.BUDGET
    assert error.arguments() == {"count": "3"}


def steps_of(source: str, scope: Mapping[str, Value], env: Environment | None = None) -> int:
    """Steps that one evaluation of ``source`` charges."""
    environment = env or Environment(checksums=Table())
    budget = Budget(environment.limits.max_steps)
    evaluate(parse(source), scope, environment, budget)
    return budget.used


@pytest.mark.parametrize(
    ("size", "extra"), [(0, 0), (63, 0), (64, 1), (127, 1), (128, 2), (65536, 1024)]
)
def test_byte_work_costs_a_step_per_64_units(size: int, extra: int) -> None:
    assert UNITS_PER_STEP == 64
    data = {"v": b"\x01" * size}
    # xor8(v): the call and the name are two visits.
    assert steps_of("xor8(v)", data) == 2 + extra
    assert steps_of("sum8(v)", data) == 2 + extra
    assert steps_of("crc('SUM', v)", data) == 3 + extra
    assert steps_of("len(v)", data) == 2


@pytest.mark.parametrize(
    ("source", "visits", "charges"),
    [
        ("v + v", 3, [2 * 6400]),
        ("t + t", 3, [2 * 6400]),
        ("v * 3", 3, [3 * 6400]),
        ("2 * t", 3, [2 * 6400]),
        ("v[100:]", 3, [6300]),
        ("t[:-100]", 4, [6300]),
        ("v[7000:]", 3, [0]),
        ("v == v", 3, [6400]),
        ("t != t[1:]", 5, [6399, 6399]),
        ("v < v[:640]", 5, [640, 640]),
        ("bytes_of(t)", 2, [6400, 6400]),
        ("bytes_of(t, 'utf-16le')", 3, [6400, 2 * 6400]),
        ("len(t)", 2, []),
        ("u16(v[:2])", 4, [2]),
    ],
)
def test_each_operation_over_bytes_or_text_charges_its_size(
    source: str, visits: int, charges: list[int]
) -> None:
    scope: dict[str, Value] = {"v": b"" * 6400, "t": "a" * 6400}
    assert steps_of(source, scope) == visits + sum(c // UNITS_PER_STEP for c in charges)


def test_byte_work_runs_out_of_budget_at_the_call() -> None:
    env = Environment(limits=Limits(max_steps=1500))
    data = {"v": b"\x00" * 65536}
    assert steps_of("xor8(v)", data, env) == 1026
    with pytest.raises(ExprError) as info:
        steps_of("xor8(v) + xor8(v)", data, env)
    error = info.value
    assert (error.code, error.start, error.end) == (Code.BUDGET, 10, 17)


def test_the_default_budget_fits_frame_expressions_over_64_kib() -> None:
    """Building and checking a frame around a payload of almost 64 KiB walks it a handful
    of times, well inside the default budget."""
    payload = bytes(range(250)) * 260
    scope: dict[str, Value] = {"payload": payload, "text": "a" * 32768}
    source = (
        "len(be(len(payload), 2) + payload + be(crc('SUM', be(len(payload), 2) + payload)"
        " & 0xFFFF, 2)) == 65004 and sum8(payload[1:]) >= 0 and xor8(payload) >= 0 and"
        " len(bytes_of(text, 'utf-16le')) == 65536 and payload[:-1] < payload"
    )
    used = steps_of(source, scope)
    assert used > 8 * 1024
    assert used < DEFAULT_LIMITS.max_steps


def test_budget_object() -> None:
    budget = Budget(2)
    budget.charge(0, 1)
    assert budget.used == 1
    budget.charge(0, 1)
    with pytest.raises(ExprError):
        budget.charge(0, 1)
    assert budget.used == 2


def test_failed_charge_consumes_the_remaining_shared_budget() -> None:
    budget = Budget(10)
    with pytest.raises(ExprError):
        budget.charge(0, 1, 20)
    assert budget.used == 10
    with pytest.raises(ExprError):
        budget.charge(0, 1)
    assert budget.used == 10


def test_negative_budget_charges_are_refused() -> None:
    budget = Budget(10)
    with pytest.raises(ValueError, match="negative"):
        budget.charge(0, 1, -1)
    assert budget.used == 0

    def negative(site: CallSite, _args: tuple[Value, ...]) -> Value:
        site.charge(-64_000_000)
        return 0

    env = Environment(functions=BUILTINS.extended(Function("negative", 0, 0, negative)))
    error = fails("negative()", env)
    assert error.code is Code.INTERNAL
    assert isinstance(error.__cause__, ValueError)


def test_nearest() -> None:
    assert nearest("lne", ["len", "ln"]) == "ln"
    assert nearest("ab", ["abc", "xyz"]) == "abc"
    assert nearest("ab", ["az", "ac"]) == "ac"
    assert nearest("ab", ["abcd"]) is None
    assert nearest("frame1", ["frame", "frames"]) == "frame"
    assert nearest("abcd", ["wxyz"]) is None
    assert nearest("abcd", ["abcd"]) == "abcd"


@pytest.mark.parametrize("name", ["x", "n", "q", "i"])
def test_one_letter_names_have_no_whole_name_hint(name: str) -> None:
    assert nearest(name, ["e", "id"]) is None
    with pytest.raises(ExprError) as info:
        run(name, scope={"id": 1})
    assert info.value.code is Code.UNKNOWN_NAME
    assert info.value.arguments() == {"name": name}


@pytest.mark.parametrize(
    ("name", "candidate", "found"),
    [
        # Up to 3 characters: one edit.
        ("abc", "abd", True),
        ("abc", "axy", False),
        ("abc", "abcd", True),
        ("abc", "abcde", False),
        # 4 to 10 characters: two edits.
        ("abcd", "abxy", True),
        ("abcd", "axyz", False),
        ("abcd", "abcdef", True),
        ("abcd", "abcdefg", False),
        ("abcdefghij", "abcdefghxy", True),
        ("abcdefghij", "abcdefgxyz", False),
        # 11 characters and more: three edits.
        ("abcdefghijk", "abcdefghxyz", True),
        ("abcdefghijk", "abcdefgwxyz", False),
        ("abcdefghijk", "abcdefghijkxyz", True),
        ("abcdefghijk", "abcdefghijkwxyz", False),
        ("abcdefghijk", "bcdefghij", True),
    ],
)
def test_nearest_cut_off_by_length(name: str, candidate: str, found: bool) -> None:
    assert (nearest(name, [candidate]) == candidate) is found


def test_nearest_skips_long_names() -> None:
    longest = "a" * HINT_NAME_CHARS
    assert nearest(longest[:-1] + "b", [longest]) == longest
    assert nearest(longest + "b", [longest]) is None
    assert nearest(longest, [longest + "b"]) is None


def test_nearest_examines_a_bounded_number_of_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    distance = evaluator._distance  # pyright: ignore[reportPrivateUsage]

    def counted(a: str, b: str, limit: int) -> int:
        calls.append(b)
        return distance(a, b, limit)

    monkeypatch.setattr(evaluator, "_distance", counted)
    far = [f"q{i:05d}" for i in range(HINT_CANDIDATES)]
    assert nearest("abcdef", [*far, "abcdeg"]) is None
    assert len(calls) == HINT_CANDIDATES
    # Candidates of a far length cost no distance at all.
    calls.clear()
    assert nearest("abcdef", ["x" * 20] * 10_000 + ["abcdeg"]) == "abcdeg"
    assert calls == ["abcdeg"]


def _full_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("kitten", "sitting"),
        ("abc", "abc"),
        ("abc", ""),
        ("", "abc"),
        ("flaw", "lawn"),
        ("abcdef", "badcfe"),
        ("aaaa", "aaab"),
        ("ab", "ba"),
        ("abcdefgh", "xbcdefgy"),
        ("a" * 10, "a" * 7),
    ],
)
def test_nearest_distance_is_the_edit_distance_up_to_the_limit(a: str, b: str) -> None:
    distance = evaluator._distance  # pyright: ignore[reportPrivateUsage]
    full = _full_distance(a, b)
    for limit in range(5):
        assert distance(a, b, limit) == min(full, limit + 1), limit
        assert distance(b, a, limit) == min(full, limit + 1), limit


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("len(b)", 3),
        ("len(s)", 3),
        ("abs(-x)", 7),
        ("abs(-2.5)", 2.5),
        ("min(3, 1.5, 2)", 1.5),
        ("max(3, 1, 2)", 3),
        ("round(2.5)", 2),
        ("round(3.5)", 4),
        ("round(2.675, 2)", 2.67),
        ("round(1.4e308, -308)", 1e308),
        ("round(7)", 7),
        ("round(7, 1)", 7),
        ("round(1234, -2)", 1200),
        ("round(-1250, -2)", -1200),
        ("round(1350, -2)", 1400),
        ("round(9007199254740993, 0)", 9007199254740993),
        ("round(0xFFFFFFFFFFFFFFFF, 0)", 2**64 - 1),
        ("round(0xFFFFFFFFFFFFFFFF, -18)", 18 * 10**18),
        ("round(0xFFFFFFFFFFFFFFFF, -20)", 0),
        ("round(-(2 ** 63), -0x7FFFFFFFFFFFFFFF)", 0),
        ("round(5, 0x7FFFFFFFFFFFFFFF)", 5),
        ("round(2.5, 0)", 2.0),
        ("int(-2.9)", -2),
        ("int(t)", 1),
        ("float(3)", 3.0),
        ("float(False)", 0.0),
        ("log10(1000)", 3.0),
        ("ln(1)", 0.0),
        ("exp(0)", 1.0),
        ("sqrt(16)", 4.0),
        ('sum8(x"FF 02")', 1),
        ('xor8(x"0F F1")', 0xFE),
        ('xor8(x"")', 0),
        ("u8(300)", 44),
        ("u8(-1)", 255),
        ("i8(200)", -56),
        ("i8(127)", 127),
        ("i8(128)", -128),
        ("u16(70000)", 70000 - 65536),
        ("i16(65535)", -1),
        ("u32(-1)", 2**32 - 1),
        ("i32(2 ** 31)", -(2**31)),
        ("u64(-1)", 2**64 - 1),
        ("i64(2 ** 63)", -(2**63)),
        ('u16(x"01 02")', 0x0102),
        ('u16(x"01 02", "le")', 0x0201),
        ('i16(x"FF FE", "be")', -2),
        ('u8(x"80")', 128),
        ('i8(x"80")', -128),
        ('u32(x"00 00 01 00", "le")', 0x00010000),
        ('i64(x"FF FF FF FF FF FF FF FF")', -1),
        ("be(258, 2)", b"\x01\x02"),
        ("le(258, 2)", b"\x02\x01"),
        ("be(-1, 1)", b"\xff"),
        ("be(-128, 1)", b"\x80"),
        ("le(0xFFFFFFFFFFFFFFFF, 8)", b"\xff" * 8),
        ("bytes_of('AB')", b"AB"),
        ("bytes_of('\\xe9', 'latin-1')", b"\xe9"),
        ("bytes_of('A', 'utf-16le')", b"A\x00"),
        ("bytes_of('A', 'utf-16be')", b"\x00A"),
        ("bytes_of('A', 'ascii')", b"A"),
        ("bytes_of('A', 'cp1251')", b"A"),
    ],
)
def test_functions(source: str, value: Value) -> None:
    result = run(source)
    assert result == value
    assert type(result) is type(value)


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("len(1)", Code.ARG_TYPE),
        ("abs(s)", Code.ARG_TYPE),
        ("abs(t)", Code.ARG_TYPE),
        ("min(1, s)", Code.ARG_TYPE),
        ("round(1.5, 1.5)", Code.ARG_TYPE),
        ("round(1e300)", Code.INT_RANGE),
        ("round(0xFFFFFFFFFFFFFFFF, -1)", Code.INT_RANGE),
        ("round(0xFFFFFFFFFFFFFFFF, -19)", Code.INT_RANGE),
        ("round(t, 1)", Code.ARG_TYPE),
        ("int(1e30)", Code.INT_RANGE),
        ("int(s)", Code.ARG_TYPE),
        ("float(b)", Code.ARG_TYPE),
        ("log10(0)", Code.MATH_DOMAIN),
        ("ln(-1)", Code.MATH_DOMAIN),
        ("sqrt(-1)", Code.MATH_DOMAIN),
        ("exp(1000)", Code.FLOAT_NOT_FINITE),
        ("round(1.7e308, -308)", Code.FLOAT_NOT_FINITE),
        ("round(-1.7e308, -308)", Code.FLOAT_NOT_FINITE),
        ("round(1.79e308, -307)", Code.FLOAT_NOT_FINITE),
        ("sum8(s)", Code.ARG_TYPE),
        ("xor8(1)", Code.ARG_TYPE),
        ('u16(x"01")', Code.DECODE_SIZE),
        ('u8(x"01 02")', Code.DECODE_SIZE),
        ('u16(x"01 02", "xx")', Code.BYTE_ORDER),
        ('u16(x"01 02", 1)', Code.ARG_TYPE),
        ("u8(1, 'be')", Code.BYTE_ORDER_INT),
        ("u8(1.5)", Code.ARG_TYPE),
        ("u8(t)", Code.ARG_TYPE),
        ("be(1, 0)", Code.WIDTH),
        ("be(1, 9)", Code.WIDTH),
        ("be(256, 1)", Code.ENCODE_RANGE),
        ("le(-129, 1)", Code.ENCODE_RANGE),
        ("be(f, 1)", Code.ARG_TYPE),
        ("bytes_of('a', 'koi8')", Code.ENCODING),
        ("bytes_of('\\xe9', 'ascii')", Code.ENCODE_FAILED),
        ("bytes_of(b)", Code.ARG_TYPE),
        ("crc('CRC-8', b)", Code.PROVIDER_UNAVAILABLE),
        ("counter()", Code.PROVIDER_UNAVAILABLE),
    ],
)
def test_function_errors(source: str, code: Code) -> None:
    assert fails(source).code is code


def test_round_int_digit_bound_follows_active_limits() -> None:
    env = Environment(limits=Limits(int_max=2**128))
    result = run("round(10 ** 30, -25)", env)
    assert result == 10**30
    assert type(result) is int


@pytest.mark.parametrize(
    "source",
    [
        "x + 0.5",
        "x * 1.0",
        "x / 1",
        "x // 1.0",
        "x % 2.0",
        "float(x)",
        "sqrt(x)",
        "round(x + 0.0)",
    ],
)
def test_wide_int_float_overflow_is_an_expression_error(source: str) -> None:
    wide = Limits(int_max=2**1024, int_min=-(2**1024))
    with pytest.raises(ExprError) as info:
        evaluate(parse(source, wide), {"x": 2**1024 - 1}, Environment(limits=wide))
    assert info.value.code is Code.FLOAT_NOT_FINITE


def test_arg_type_names_the_argument() -> None:
    assert fails("be(1, s)").arguments() == {"index": "2", "name": "be", "type": "str"}


@dataclass
class Table:
    """A checksum hook knowing one name."""

    def checksum(self, name: str, data: bytes) -> int | None:
        return sum(data) + 1000 if name == "SUM" else None


def test_crc_through_the_hook() -> None:
    env = Environment(checksums=Table())
    assert run("crc('SUM', b)", env) == 1258
    assert fails("crc('NOPE', b)", env).code is Code.CHECKSUM_UNKNOWN
    assert fails("crc(b, b)", env).code is Code.ARG_TYPE
    assert fails("crc('SUM', s)", env).code is Code.ARG_TYPE


def test_counter_preview_does_not_advance() -> None:
    counter = StepCounter(5)
    preview = Environment(Mode.PREVIEW, counter=counter)
    assert run("counter()", preview) == 5
    assert run("counter() + counter()", preview) == 10
    assert counter.value == 5
    send = Environment(Mode.SEND, counter=counter)
    assert run("counter() * 10 + counter()", send) == 55
    assert counter.value == 6
    assert run("counter()", send) == 6
    assert counter.peek() == 7


def test_step_counter_wraps() -> None:
    counter = StepCounter(255, modulus=256)
    assert counter.advance() == 255
    assert counter.advance() == 0


def test_now_ms_frozen_in_preview() -> None:
    clock = FixedClock(123)
    assert run("now_ms()", Environment(Mode.PREVIEW, clock=clock, preview_now_ms=7)) == 7
    assert run("now_ms() + now_ms()", Environment(Mode.SEND, clock=clock)) == 246
    assert fails("now_ms()", Environment(Mode.SEND)).code is Code.PROVIDER_UNAVAILABLE
    assert fails("now_ms()", Environment(Mode.SEND, clock=FixedClock(2**64))).code is Code.INT_RANGE


def test_registry_extension() -> None:
    def twice(site: CallSite, args: tuple[Value, ...]) -> Value:
        assert site.name == "twice"
        return site.int_result(2 * int(args[0]))

    registry = BUILTINS.extended(Function("twice", 1, 1, twice))
    env = Environment(functions=registry)
    assert run("twice(21)", env) == 42
    assert fails("twice(2 ** 63)", env).code is Code.INT_RANGE
    assert "twice" not in BUILTINS
    assert len(registry) == len(BUILTINS) + 1
    assert set(BUILTINS) >= {"len", "crc", "u64", "i8", "counter", "now_ms"}


def test_function_results_are_checked() -> None:
    def huge(_site: CallSite, _args: tuple[Value, ...]) -> Value:
        return b"\x00" * 70000

    env = Environment(functions=BUILTINS.extended(Function("huge", 0, 0, huge)))
    assert fails("huge()", env).code is Code.VALUE_TOO_LARGE


def _message(translator: Translator, error: ExprError) -> str:
    return translator.t(error.code.value, **error.arguments())


@pytest.mark.parametrize(
    ("source", "limits", "en"),
    [
        ('u8(x"01 02")', Limits(), "u8() takes exactly 1 byte, got 2."),
        ('u16(x"01")', Limits(), "u16() takes exactly 2 bytes, got 1."),
        ("be(256, 1)", Limits(), "The value 256 does not fit in 1 byte."),
        ("be(70000, 2)", Limits(), "The value 70000 does not fit in 2 bytes."),
        ("'a' + 'b'", Limits(max_value_bytes=1), "The value is larger than 1 byte."),
        ("'ab' + 'c'", Limits(max_value_bytes=2), "The value is larger than 2 bytes."),
        ("1", Limits(max_steps=1, max_chars=1), ""),
        ("1 + 2", Limits(max_steps=1), "The expression takes more than 1 step."),
        ("1 + 2", Limits(max_steps=2), "The expression takes more than 2 steps."),
        ("12", Limits(max_chars=1), "The expression is longer than 1 character."),
        ("123", Limits(max_chars=2), "The expression is longer than 2 characters."),
        ("-1", Limits(max_nodes=1), "The expression has more than 1 element."),
        ("-1", Limits(max_depth=1), "The expression is nested deeper than 1 level."),
        ("--1", Limits(max_depth=2), "The expression is nested deeper than 2 levels."),
    ],
)
def test_messages_with_a_number_take_its_plural_form(
    catalogues: dict[str, Catalogue], source: str, limits: Limits, en: str
) -> None:
    """The number of a message is its ``count`` argument, so the translator picks the CLDR
    form of every language (en: one, other; ru: one, few, many, other)."""
    env = Environment(limits=limits)
    try:
        evaluate(parse(source, limits), {}, env)
    except ExprError as error:
        assert _message(Translator(catalogues, "en"), error) == en
        ru = catalogues["ru"]
        forms = ru.messages[error.code.value]
        assert not isinstance(forms, str)
        count = int(error.arguments()["count"])
        form = forms[category("ru", count)]
        assert _message(Translator(catalogues, "ru"), error) == format_text(form, error.arguments())
    else:
        assert en == ""


@pytest.mark.parametrize(
    ("count", "form"), [(1, "one"), (2, "few"), (4, "few"), (5, "many"), (11, "many"), (21, "one")]
)
def test_russian_byte_counts_agree_with_the_number(
    catalogues: dict[str, Catalogue], count: int, form: str
) -> None:
    error = ExprError(Code.DECODE_SIZE, 0, 1, name="f", count=count, actual=0)
    forms = catalogues["ru"].messages[error.code.value]
    assert not isinstance(forms, str)
    assert _message(Translator(catalogues, "ru"), error) == format_text(
        forms[form], error.arguments()
    )


@pytest.mark.parametrize(
    ("source", "code", "span", "args", "en"),
    [
        (
            "1 if 1 else 2",
            Code.CONDITION_TYPE,
            (5, 6),
            {"type": "int"},
            "A condition must be bool, not int.",
        ),
        (
            "1 and t",
            Code.OPERAND_TYPE,
            (0, 1),
            {"op": "and", "type": "int"},
            'The operation "and" does not apply to int.',
        ),
        (
            "not t or 's'",
            Code.OPERAND_TYPE,
            (9, 12),
            {"op": "or", "type": "str"},
            'The operation "or" does not apply to str.',
        ),
        (
            "len()",
            Code.ARG_COUNT_EXACT,
            (0, 5),
            {"name": "len", "count": "1"},
            "len() takes 1 argument.",
        ),
        (
            "be(1)",
            Code.ARG_COUNT_EXACT,
            (0, 5),
            {"name": "be", "count": "2"},
            "be() takes 2 arguments.",
        ),
        (
            "counter(1)",
            Code.ARG_COUNT_EXACT,
            (0, 10),
            {"name": "counter", "count": "0"},
            "counter() takes 0 arguments.",
        ),
        (
            "min(1)",
            Code.ARG_COUNT,
            (0, 6),
            {"name": "min", "min": "2", "max": "255"},
            "min() takes from 2 to 255 arguments.",
        ),
        (
            "u8(1, 'be')",
            Code.BYTE_ORDER_INT,
            (0, 11),
            {"name": "u8"},
            "u8() takes a byte order only with a bytes argument.",
        ),
        (
            "(-8) ** 0.5",
            Code.POWER_DOMAIN,
            (1, 11),
            {},
            "The operation ** is not defined for these values.",
        ),
        (
            "log10(0)",
            Code.MATH_DOMAIN,
            (0, 8),
            {"name": "log10"},
            "log10() is not defined for this value.",
        ),
        (
            "1 << 65",
            Code.SHIFT_COUNT,
            (0, 7),
            {"shift": "65", "limit": "64"},
            "The shift count 65 is out of range: from 0 to 64.",
        ),
    ],
)
def test_message_wording(
    catalogues: dict[str, Catalogue],
    source: str,
    code: Code,
    span: tuple[int, int],
    args: dict[str, str],
    en: str,
) -> None:
    error = fails(source)
    assert (error.code, (error.start, error.end), error.arguments()) == (code, span, args)
    assert _message(Translator(catalogues, "en"), error) == en
    assert "{" not in _message(Translator(catalogues, "ru"), error)


def test_every_code_is_in_both_dictionaries() -> None:
    import tomllib
    from pathlib import Path

    import protobench

    locales = Path(protobench.__file__).parent / "resources" / "locales"
    for language in ("en", "ru"):
        table = tomllib.loads((locales / f"{language}.toml").read_text("utf-8"))["expr"]["error"]
        assert {f"expr.error.{key}" for key in table} == {code.value for code in Code}


def test_budget_is_shared_when_passed() -> None:
    budget = Budget(10)
    evaluate(parse("1 + 2"), {}, None, budget)
    assert budget.used == 3
    evaluate(parse("-x"), SCOPE, None, budget)
    assert budget.used == 5
    with pytest.raises(ExprError):
        evaluate(parse("1 + 2 + 3 + 4"), {}, None, budget)


def test_type_name_of_a_foreign_object() -> None:
    from protobench.domain.expr.values import type_name

    assert type_name([1]) == "list"


@pytest.mark.parametrize(
    "raised", [ArithmeticError, OverflowError, ValueError, MemoryError, RecursionError]
)
def test_evaluate_turns_a_python_failure_into_an_internal_error(
    raised: type[Exception],
) -> None:
    def broken(_site: CallSite, _args: tuple[Value, ...]) -> Value:
        raise raised("boom")

    env = Environment(functions=BUILTINS.extended(Function("broken", 0, 0, broken)))
    error = fails("1 + broken()", env)
    assert (error.code, error.start, error.end) == (Code.INTERNAL, 0, 12)
    assert error.arguments() == {}
    assert isinstance(error.__cause__, raised)


def test_evaluate_lets_a_type_error_through() -> None:
    def broken(_site: CallSite, _args: tuple[Value, ...]) -> Value:
        raise TypeError("caller bug")

    env = Environment(functions=BUILTINS.extended(Function("broken", 0, 0, broken)))
    with pytest.raises(TypeError):
        run("broken()", env)


def test_parse_turns_a_python_failure_into_an_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import protobench.domain.expr.parser as parser_module

    def broken(_source: str, _limits: Limits) -> object:
        raise ValueError("boom")

    monkeypatch.setattr(parser_module, "tokenize", broken)
    with pytest.raises(ExprError) as info:
        parse("1 + 2")
    assert (info.value.code, info.value.start, info.value.end) == (Code.INTERNAL, 0, 5)
    assert isinstance(info.value.__cause__, ValueError)


# One source per error code with the span it points at (start, end exclusive). The
# internal error is pinned by the boundary tests above.
_SURROGATE_SCOPE: dict[str, Value] = {**SCOPE, "v": "a\udc80"}
SPANS: list[tuple[Code, str, Limits, int, int]] = [
    (Code.TOO_LONG, "1" * 1001, Limits(), 0, 1001),
    (Code.UNEXPECTED_CHAR, "x + $", Limits(), 4, 5),
    (Code.UNEXPECTED_CHAR_CODE, "x + \u0441", Limits(), 4, 5),
    (Code.INVISIBLE_CHAR, "x +\u00a01", Limits(), 3, 4),
    (Code.USE_EQUALS, "x = 1", Limits(), 2, 3),
    (Code.BAD_NUMBER, "x + 12ab", Limits(), 4, 8),
    (Code.BAD_ESCAPE, "x + 'a\\q'", Limits(), 6, 8),
    (Code.UNTERMINATED_STRING, "x + 'ab", Limits(), 4, 7),
    (Code.BAD_BYTES_LITERAL, 'x + x"0g"', Limits(), 6, 8),
    (Code.RESERVED_NAME, "x + is", Limits(), 4, 6),
    (Code.EXPECTED_EXPRESSION, "x + ", Limits(), 4, 4),
    (Code.EXPECTED_CLOSING, "x + (1 + 2", Limits(), 4, 10),
    (Code.UNEXPECTED_TOKEN, "x + 1 2", Limits(), 6, 7),
    (Code.CHAINED_COMPARISON, "x + 1 < 2 < 3", Limits(), 0, 11),
    (Code.TOO_MANY_NODES, "1 + 2 + 3", Limits(max_nodes=4), 0, 9),
    (Code.TOO_DEEP, "x + -(-1)", Limits(max_depth=3), 6, 7),
    (Code.NOT_CALLABLE, "x + (1)(2)", Limits(), 5, 8),
    (Code.UNKNOWN_NAME, "x + nothing", Limits(), 4, 11),
    (Code.UNKNOWN_NAME_HINT, "x + xx", Limits(), 4, 6),
    (Code.UNKNOWN_FUNCTION, "x + nosuch()", Limits(), 4, 12),
    (Code.UNKNOWN_FUNCTION_HINT, "x + lenn(s)", Limits(), 4, 11),
    (Code.ARG_COUNT, "x + min(1)", Limits(), 4, 10),
    (Code.ARG_COUNT_EXACT, "x + len()", Limits(), 4, 9),
    (Code.OPERAND_TYPE, "x + -s", Limits(), 4, 6),
    (Code.CONDITION_TYPE, "x + (1 if x else 2)", Limits(), 10, 11),
    (Code.OPERAND_TYPES, "x + s", Limits(), 0, 5),
    (Code.ARG_TYPE, "x + len(1)", Limits(), 4, 10),
    (Code.INT_RANGE, "x + 0xFFFFFFFFFFFFFFFF", Limits(), 0, 22),
    (Code.DIVISION_BY_ZERO, "x + 1 / 0", Limits(), 4, 9),
    (Code.FLOAT_NOT_FINITE, "x + 1e300 * 1e300", Limits(), 4, 17),
    (Code.MATH_DOMAIN, "x + sqrt(-1)", Limits(), 4, 12),
    (Code.POWER_DOMAIN, "x + (-8) ** 0.5", Limits(), 5, 15),
    (Code.EXPONENT_TOO_LARGE, "x + 2 ** 65", Limits(), 4, 11),
    (Code.SHIFT_COUNT, "x + (1 << 65)", Limits(), 5, 12),
    (Code.VALUE_TOO_LARGE, "len(s * 30000)", Limits(), 4, 13),
    (Code.BUDGET, "x + 1 + 2", Limits(max_steps=4), 8, 9),
    (Code.INDEX_RANGE, "x + b[3]", Limits(), 4, 8),
    (Code.DECODE_SIZE, 'x + u16(x"01")', Limits(), 4, 14),
    (Code.BYTE_ORDER, "x + u16(b[:2], 'xx')", Limits(), 4, 20),
    (Code.BYTE_ORDER_INT, "x + u8(1, 'be')", Limits(), 4, 15),
    (Code.WIDTH, "len(be(1, 9))", Limits(), 4, 12),
    (Code.ENCODE_RANGE, "len(be(256, 1))", Limits(), 4, 14),
    (Code.ENCODING, "len(bytes_of(s, 'koi8'))", Limits(), 4, 23),
    (Code.ENCODE_FAILED, "len(bytes_of('\\xe9', 'ascii'))", Limits(), 4, 29),
    (Code.PROVIDER_UNAVAILABLE, "x + counter()", Limits(), 4, 13),
    (Code.CHECKSUM_UNKNOWN, "x + crc('NOPE', b)", Limits(), 4, 18),
    (Code.SURROGATE, "len(v)", Limits(), 4, 5),
]


def test_the_span_table_covers_every_code() -> None:
    assert {row[0] for row in SPANS} | {Code.INTERNAL} == set(Code)
    assert len(SPANS) == len(Code) - 1


@pytest.mark.parametrize(
    ("code", "source", "limits", "start", "end"), SPANS, ids=[row[0].name for row in SPANS]
)
def test_every_error_code_has_its_span(
    code: Code, source: str, limits: Limits, start: int, end: int
) -> None:
    env = Environment(limits=limits, checksums=Table())
    with pytest.raises(ExprError) as info:
        evaluate(parse(source, limits), _SURROGATE_SCOPE, env)
    assert (info.value.code, info.value.start, info.value.end) == (code, start, end)


# Killers of hand mutants that survived the unit suite.


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("~2 * 3", -9),
        ("-7 % 2", 1),
        ("b[-3]", 1),
        ("x >= 7", True),
        ("x >= 7.5", False),
        ("sqrt(0)", 0.0),
        ("ln(e)", 1.0),
        ("ln(e ** 3)", 3.0),
        ("bytes_of('\\xe9')", b"\xc3\xa9"),
        ("bytes_of('\u0416', 'cp1251')", b"\xc6"),
    ],
)
def test_boundary_values(source: str, value: Value) -> None:
    result = run(source)
    assert result == value
    assert type(result) is type(value)


@pytest.mark.parametrize(
    "source",
    ["~0xFFFFFFFFFFFFFFFF", "-0xFFFFFFFFFFFFFFFF", "-(0x8000000000000001)"],
)
def test_unary_results_are_range_checked(source: str) -> None:
    assert fails(source).code is Code.INT_RANGE


@pytest.mark.parametrize("source", ["'ab' * True", "True & 1", "1 | False", "b[True]", "b[True:]"])
def test_bool_is_not_an_int_operand(source: str) -> None:
    assert fails(source).code is Code.OPERAND_TYPES


def test_int_range_names_the_largest_int() -> None:
    assert fails("2 ** 64").arguments() == {"max": str(2**64 - 1), "min": str(-(2**63))}


def test_names_from_the_text_are_cut_in_arguments() -> None:
    env = Environment(checksums=Table())
    order = fails('u16(x"01 02", "' + "y" * 900 + '")').arguments()["order"]
    assert order == "y" * 20
    checksum = fails("crc('" + "N" * 100 + "', b)", env).arguments()["checksum"]
    assert checksum == "N" * 40
    assert fails("bytes_of('a', '" + "k" * 100 + "')").arguments()["encoding"] == "k" * 20
    assert fails("n" * 100).arguments()["name"] == "n" * 20
    assert fails("n" * 100 + "()").arguments()["name"] == "n" * 20


def test_now_ms_is_read_once_per_evaluation() -> None:
    class Moving:
        def __init__(self) -> None:
            self.reads = 0

        def now_ms(self) -> int:
            self.reads += 1
            return 1000 * self.reads

    clock = Moving()
    assert run("now_ms() + now_ms() * 2", Environment(Mode.SEND, clock=clock)) == 3000
    assert clock.reads == 1
