"""The simpleeval CVE-2026-32640 class (architecture section 10) against the own expression
language: attribute and dunder chains, calls of non-functions, CPU and memory blow-ups by
power, shift and repetition, format-string injection and Python's own parser limits. Each
attempt ends in ``ExprError`` within the budget, never in Python code or a large allocation."""

from __future__ import annotations

import time

import pytest

from protobench.domain.expr import Code, ExprError, evaluate, parse
from protobench.domain.expr import Value

SCOPE: dict[str, Value] = {"frame": b"\x02\x10", "s": "abc", "n": 5}


def outcome(source: str) -> Code:
    started = time.perf_counter()
    with pytest.raises(ExprError) as info:
        evaluate(parse(source), SCOPE)
    assert time.perf_counter() - started < 0.5
    return info.value.code


@pytest.mark.parametrize(
    ("source", "code"),
    [
        # Attribute access to modules and builtins (the CVE itself): a dot only joins name
        # segments into one scope key, and no segment may start with "_".
        ("frame.__class__.__mro__", Code.RESERVED_NAME),
        ("s.__class__.__base__.__subclasses__()", Code.RESERVED_NAME),
        ("len.__globals__", Code.RESERVED_NAME),
        ("__builtins__", Code.RESERVED_NAME),
        ("__import__('os').system('x')", Code.RESERVED_NAME),
        ("frame.decode", Code.UNKNOWN_NAME),
        ("s.format", Code.UNKNOWN_NAME),
        ("s.upper()", Code.UNKNOWN_FUNCTION),
        ("getattr(s, 'x')", Code.UNKNOWN_FUNCTION),
        ("eval('1')", Code.UNKNOWN_FUNCTION),
        ("exec('1')", Code.UNKNOWN_FUNCTION_HINT),
        ("open('x')", Code.UNKNOWN_FUNCTION_HINT),
        ("type(s)", Code.UNKNOWN_FUNCTION),
        ("lambda: 1", Code.RESERVED_NAME),
        ("[x for x in s]", Code.RESERVED_NAME),
        ("s[0](1)", Code.NOT_CALLABLE),
        ("(s or s)(1)", Code.NOT_CALLABLE),
        # Format-string injection: % is arithmetic only.
        ("'%s%s%s' % s", Code.OPERAND_TYPES),
        ("'{0.__class__}' % 1", Code.OPERAND_TYPES),
        # Huge power and shift: capped before the big int is built.
        ("9 ** 9 ** 9", Code.EXPONENT_TOO_LARGE),
        ("2 ** 100000000", Code.EXPONENT_TOO_LARGE),
        ("10 ** 64", Code.INT_RANGE),
        ("1 << 100000000", Code.SHIFT_COUNT),
        ("1.0000001 ** 1e18", Code.FLOAT_NOT_FINITE),
        # String and bytes repetition: the size is checked before the value exists.
        ("'a' * 1000000000", Code.VALUE_TOO_LARGE),
        ("frame * 2 ** 62", Code.VALUE_TOO_LARGE),
        ("(s * 20000) * 20000", Code.VALUE_TOO_LARGE),
        ("bytes_of(s * 30000, 'utf-16le')", Code.VALUE_TOO_LARGE),
        # Python parser limits (architecture section 4, measured): nesting and length.
        ("(" * 300 + "1" + ")" * 300, Code.TOO_DEEP),
        ("-" * 999 + "1", Code.TOO_DEEP),
        ("1+" * 600 + "1", Code.TOO_LONG),
        ("9" * 999, Code.INT_RANGE),
    ],
)
def test_escape_and_blow_up_attempts_fail_closed(source: str, code: Code) -> None:
    assert outcome(source) is code


def test_byte_work_is_bounded_by_the_budget() -> None:
    """124 passes of xor8 over 64 KiB took 0.14 s with one step per call; the byte work is
    charged now, so the budget stops such an expression after a few passes."""
    scope: dict[str, Value] = {"g": bytes(range(256)) * 256}
    source = "min(" + ",".join(["xor8(g)"] * 124) + ")"
    started = time.perf_counter()
    with pytest.raises(ExprError) as info:
        evaluate(parse(source), scope)
    assert info.value.code is Code.BUDGET
    assert time.perf_counter() - started < 0.1


def test_no_python_evaluation_in_the_package() -> None:
    """The package never hands user text to Python's compiler (architecture A22)."""
    from pathlib import Path

    import protobench.domain.expr as facade
    import protobench_frames.expr as implementation

    sources = [Path(facade.__file__).parent, Path(implementation.__file__).parent]
    for path in (path for root in sources for path in root.rglob("*.py")):
        text = path.read_text("utf-8")
        for banned in ("eval(", "exec(", "compile(", "import ast", "__import__", "getattr("):
            assert banned not in text, f"{path.name}: {banned}"


def test_error_arguments_are_cut_short() -> None:
    """Argument text that reaches a message is bounded (a 1000-character name is shown in
    full only because the source limit bounds it)."""
    with pytest.raises(ExprError) as info:
        evaluate(parse('u16(x"01 02", \'' + "y" * 900 + "')"), SCOPE)
    assert len(info.value.arguments()["order"]) <= 20


def test_an_empty_value_times_a_huge_count_is_empty() -> None:
    """CPython converts the count of ``seq * count`` to an index before it looks at the
    length, so an empty value times 2 ** 63 must not reach that multiplication."""
    started = time.perf_counter()
    assert evaluate(parse("'' * 0xFFFFFFFFFFFFFFFF"), SCOPE) == ""
    assert evaluate(parse('x"" * 0x8000000000000000'), SCOPE) == b""
    assert time.perf_counter() - started < 0.5
