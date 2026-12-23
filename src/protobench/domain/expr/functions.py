"""The function whitelist (architecture section 4) and the providers that stateful functions
read: a counter, a clock and a checksum hook, injected through :class:`Environment`.

``counter()`` and ``now_ms()`` (A26) are read at most once per evaluation, so every call in
one expression sees the same value. In :attr:`Mode.PREVIEW` neither advances: the counter is
peeked and ``now_ms()`` returns ``Environment.preview_now_ms``.

In :attr:`Mode.SEND` the counter advances when ``counter()`` is first read, even if the
evaluation fails later. Committing a reading only after the frame was really sent is the
caller's job: give the evaluation a staging counter and advance the real one after the
send."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable

from protobench.domain.expr.errors import Code, ExprError
from protobench.domain.expr.limits import DEFAULT_LIMITS, Budget, Limits
from protobench.domain.expr.nodes import Value
from protobench.domain.expr.values import (
    check_size,
    checked_float,
    checked_int,
    is_int,
    is_number,
    type_name,
)


class Mode(Enum):
    """PREVIEW never changes provider state; SEND advances the counter."""

    PREVIEW = "preview"
    SEND = "send"


class Counter(Protocol):
    """A message counter; ``peek`` is the value the next ``advance`` returns."""

    def peek(self) -> int: ...

    def advance(self) -> int: ...


class Clock(Protocol):
    """Milliseconds of the injected clock (virtual in a dry run, A69)."""

    def now_ms(self) -> int: ...


class ChecksumHook(Protocol):
    """``crc(name, data)``: the checksum ``name`` of ``data``, or ``None`` for an unknown
    name. The catalogue implementation belongs to the checksums package (W14)."""

    def checksum(self, name: str, data: bytes) -> int | None: ...


@dataclass(slots=True)
class StepCounter:
    """A counter that starts at ``value`` and steps by one, wrapping at ``modulus``."""

    value: int = 0
    modulus: int = 2**32

    def peek(self) -> int:
        """The next value."""
        return self.value

    def advance(self) -> int:
        """Return the next value and step."""
        current = self.value
        self.value = (current + 1) % self.modulus
        return current


@dataclass(frozen=True, slots=True)
class FixedClock:
    """A clock that always reads ``ms``."""

    ms: int = 0

    def now_ms(self) -> int:
        """The fixed reading."""
        return self.ms


@dataclass(frozen=True, slots=True)
class Environment:
    """What an evaluation may read besides its scope. A missing provider makes its function
    fail with :attr:`Code.PROVIDER_UNAVAILABLE`; nothing is silently substituted."""

    mode: Mode = Mode.PREVIEW
    counter: Counter | None = None
    clock: Clock | None = None
    checksums: ChecksumHook | None = None
    preview_now_ms: int = 0
    limits: Limits = DEFAULT_LIMITS
    functions: FunctionRegistry | None = None

    def registry(self) -> FunctionRegistry:
        """``functions`` or the built-in whitelist."""
        return self.functions if self.functions is not None else BUILTINS


@runtime_checkable
class CostedChecksumHook(ChecksumHook, Protocol):
    """A checksum hook reporting budget units before computing (64 units = one step;
    baseline xor8 byte work costs 1 unit per byte)."""

    def cost(self, name: str, data: bytes) -> int: ...


@dataclass(slots=True)
class CallSite:
    """One call being evaluated: its span, the environment, the budget of the evaluation and
    the per-evaluation cache of stateful readings.

    A function whose work grows with a bytes or str argument calls :meth:`charge` with the
    number of units before it does the work; the evaluator charges the call itself."""

    name: str
    start: int
    end: int
    env: Environment
    budget: Budget
    readings: dict[str, int] = field(default_factory=lambda: dict[str, int]())

    @property
    def limits(self) -> Limits:
        """Limits of the evaluation."""
        return self.env.limits

    def charge(self, units: int) -> None:
        """Charge the work over ``units`` bytes or characters to the budget."""
        self.budget.charge_units(self.start, self.end, units)

    def fail(self, code: Code, **args: object) -> ExprError:
        """An error pointing at this call."""
        return ExprError(code, self.start, self.end, **args)

    def int_result(self, value: int) -> int:
        """``value`` checked against the int range."""
        return checked_int(value, self.limits, self.start, self.end)

    def float_result(self, value: float) -> float:
        """``value`` checked to be finite."""
        return checked_float(value, self.start, self.end)


type Impl = Callable[[CallSite, tuple[Value, ...]], Value]


@dataclass(frozen=True, slots=True)
class Function:
    """A whitelisted function: name, arity bounds and implementation."""

    name: str
    min_args: int
    max_args: int
    impl: Impl


class FunctionRegistry(Mapping[str, Function]):
    """An immutable name -> :class:`Function` table; :data:`BUILTINS` is the default."""

    __slots__ = ("_table",)

    def __init__(self, functions: tuple[Function, ...]) -> None:
        self._table = {f.name: f for f in functions}

    def __getitem__(self, name: str) -> Function:
        return self._table[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._table)

    def __len__(self) -> int:
        return len(self._table)

    def extended(self, *functions: Function) -> FunctionRegistry:
        """A new registry with ``functions`` added or replaced."""
        return FunctionRegistry((*self._table.values(), *functions))


# -- argument helpers ---------------------------------------------------------------------


def _arg_error(site: CallSite, index: int, value: Value) -> ExprError:
    return site.fail(Code.ARG_TYPE, name=site.name, index=index + 1, type=type_name(value))


def _num(site: CallSite, args: tuple[Value, ...], index: int) -> int | float:
    value = args[index]
    if not is_number(value):
        raise _arg_error(site, index, value)
    assert isinstance(value, int | float)
    return value


def _int(site: CallSite, args: tuple[Value, ...], index: int) -> int:
    value = args[index]
    if not is_int(value):
        raise _arg_error(site, index, value)
    assert isinstance(value, int)
    return value


def _bytes(site: CallSite, args: tuple[Value, ...], index: int) -> bytes:
    value = args[index]
    if not isinstance(value, bytes):
        raise _arg_error(site, index, value)
    return value


def _str(site: CallSite, args: tuple[Value, ...], index: int) -> str:
    value = args[index]
    if not isinstance(value, str):
        raise _arg_error(site, index, value)
    return value


def _order(site: CallSite, args: tuple[Value, ...], index: int) -> str:
    """Byte order argument: ``"be"`` (the default) or ``"le"``."""
    if index >= len(args):
        return "be"
    order = _str(site, args, index)
    if order not in ("be", "le"):
        raise site.fail(Code.BYTE_ORDER, order=order[:20])
    return order


# -- numbers ------------------------------------------------------------------------------


def _len(site: CallSite, args: tuple[Value, ...]) -> Value:
    value = args[0]
    if not isinstance(value, bytes | str):
        raise _arg_error(site, 0, value)
    return len(value)


def _abs(site: CallSite, args: tuple[Value, ...]) -> Value:
    value = _num(site, args, 0)
    return site.int_result(abs(value)) if isinstance(value, int) else abs(value)


def _extreme(pick: Callable[[list[int | float]], int | float]) -> Impl:
    def impl(site: CallSite, args: tuple[Value, ...]) -> Value:
        return pick([_num(site, args, i) for i in range(len(args))])

    return impl


def _round(site: CallSite, args: tuple[Value, ...]) -> Value:
    value = _num(site, args, 0)
    if len(args) == 1:
        return site.int_result(round(value))
    digits = _int(site, args, 1)
    if isinstance(value, int):
        # As in Python, an int stays an int. Python computes 10 ** -digits, so the digits
        # are bounded first. The bit length bounds the decimal digits of the active range.
        if digits >= 0:
            return value
        int_digits = max(site.limits.int_max, -site.limits.int_min).bit_length()
        if digits < -int_digits:
            return 0
        return site.int_result(round(value, digits))
    # Python's round(x, n) with any int n is cheap and exact; the result is a float. Near the
    # float maximum a negative n rounds up past it, and Python raises OverflowError.
    try:
        rounded = round(float(value), digits)
    except OverflowError:
        raise site.fail(Code.FLOAT_NOT_FINITE) from None
    return site.float_result(float(rounded))


def _to_int(site: CallSite, args: tuple[Value, ...]) -> Value:
    value = args[0]
    if isinstance(value, bool):
        return int(value)
    return site.int_result(int(_num(site, args, 0)))


def _to_float(site: CallSite, args: tuple[Value, ...]) -> Value:
    value = args[0]
    if isinstance(value, bool):
        return float(value)
    try:
        return float(_num(site, args, 0))
    except OverflowError:
        raise site.fail(Code.FLOAT_NOT_FINITE) from None


def _math(fn: Callable[[float], float], valid: Callable[[float], bool]) -> Impl:
    def impl(site: CallSite, args: tuple[Value, ...]) -> Value:
        try:
            x = float(_num(site, args, 0))
            if not valid(x):
                raise site.fail(Code.MATH_DOMAIN, name=site.name)
            return site.float_result(fn(x))
        except OverflowError:
            raise site.fail(Code.FLOAT_NOT_FINITE) from None

    return impl


# -- bytes --------------------------------------------------------------------------------


def _sum8(site: CallSite, args: tuple[Value, ...]) -> Value:
    data = _bytes(site, args, 0)
    site.charge(len(data))
    return sum(data) & 0xFF


def _xor8(site: CallSite, args: tuple[Value, ...]) -> Value:
    data = _bytes(site, args, 0)
    site.charge(len(data))
    acc = 0
    for byte in data:
        acc ^= byte
    return acc


def _crc(site: CallSite, args: tuple[Value, ...]) -> Value:
    name = _str(site, args, 0)
    data = _bytes(site, args, 1)
    hook = site.env.checksums
    if hook is None:
        raise site.fail(Code.PROVIDER_UNAVAILABLE, name=site.name)
    try:
        if isinstance(hook, CostedChecksumHook):
            units = hook.cost(name, data)
            if type(units) is not int or units < 0 or (units == 0 and data):
                raise ValueError("checksum hook returned an invalid work cost")
            site.charge(units)
        else:
            site.charge(len(data))
        value = hook.checksum(name, data)
    except ValueError as exc:
        raise site.fail(Code.PROVIDER_UNAVAILABLE, name=site.name) from exc
    if value is None:
        raise site.fail(Code.CHECKSUM_UNKNOWN, checksum=name[:40])
    if type(value) is not int:
        raise TypeError(f"checksum provider returned {type(value).__name__}")
    return site.int_result(value)


def _fixed(width: int, signed: bool) -> Impl:
    """``u8..u64`` / ``i8..i64``: wrap an int to the width (A24), or decode exactly
    ``width // 8`` bytes in the given order."""
    size = width // 8
    modulus = 1 << width

    def impl(site: CallSite, args: tuple[Value, ...]) -> Value:
        first = args[0]
        if isinstance(first, bytes):
            if len(first) != size:
                raise site.fail(Code.DECODE_SIZE, name=site.name, count=size, actual=len(first))
            order = _order(site, args, 1)
            return int.from_bytes(first, "big" if order == "be" else "little", signed=signed)
        value = _int(site, args, 0)
        if len(args) > 1:
            raise site.fail(Code.BYTE_ORDER_INT, name=site.name)
        value %= modulus
        if signed and value >= modulus >> 1:
            value -= modulus
        return value

    return impl


def _encode(order: str) -> Impl:
    """``be(value, size)`` / ``le(value, size)``: an int as ``size`` bytes (1..8); negative
    values in two's complement."""

    def impl(site: CallSite, args: tuple[Value, ...]) -> Value:
        value = _int(site, args, 0)
        size = _int(site, args, 1)
        if not 1 <= size <= 8:
            raise site.fail(Code.WIDTH, size=size)
        bits = 8 * size
        if not -(1 << (bits - 1)) <= value < (1 << bits):
            raise site.fail(Code.ENCODE_RANGE, value=value, count=size)
        raw = value % (1 << bits)
        return raw.to_bytes(size, "big" if order == "be" else "little")

    return impl


ENCODINGS = {
    "ascii": "ascii",
    "utf-8": "utf-8",
    "latin-1": "latin-1",
    "cp1251": "cp1251",
    "utf-16le": "utf-16-le",
    "utf-16be": "utf-16-be",
}


def _bytes_of(site: CallSite, args: tuple[Value, ...]) -> Value:
    text = _str(site, args, 0)
    encoding = _str(site, args, 1) if len(args) > 1 else "utf-8"
    codec = ENCODINGS.get(encoding)
    if codec is None:
        raise site.fail(Code.ENCODING, encoding=encoding[:20])
    site.charge(len(text))
    try:
        data = text.encode(codec)
    except UnicodeEncodeError:
        raise site.fail(Code.ENCODE_FAILED, encoding=encoding) from None
    check_size(len(data), site.limits, site.start, site.end)
    site.charge(len(data))
    return data


# -- stateful (A26) -----------------------------------------------------------------------


def _counter(site: CallSite, _args: tuple[Value, ...]) -> Value:
    if "counter" not in site.readings:
        counter = site.env.counter
        if counter is None:
            raise site.fail(Code.PROVIDER_UNAVAILABLE, name=site.name)
        try:
            reading = counter.advance() if site.env.mode is Mode.SEND else counter.peek()
        except ValueError as exc:
            raise site.fail(Code.PROVIDER_UNAVAILABLE, name=site.name) from exc
        if type(reading) is not int:
            raise TypeError(f"counter provider returned {type(reading).__name__}")
        site.readings["counter"] = reading
    return site.int_result(site.readings["counter"])


def _now_ms(site: CallSite, _args: tuple[Value, ...]) -> Value:
    if "now_ms" not in site.readings:
        if site.env.mode is Mode.PREVIEW:
            site.readings["now_ms"] = site.env.preview_now_ms
        else:
            clock = site.env.clock
            if clock is None:
                raise site.fail(Code.PROVIDER_UNAVAILABLE, name=site.name)
            try:
                now = clock.now_ms()
            except ValueError as exc:
                raise site.fail(Code.PROVIDER_UNAVAILABLE, name=site.name) from exc
            if type(now) is not int:
                raise TypeError(f"clock provider returned {type(now).__name__}")
            site.readings["now_ms"] = now
    return site.int_result(site.readings["now_ms"])


def _builtins() -> tuple[Function, ...]:
    many = 255
    table = [
        Function("len", 1, 1, _len),
        Function("abs", 1, 1, _abs),
        Function("min", 2, many, _extreme(min)),
        Function("max", 2, many, _extreme(max)),
        Function("round", 1, 2, _round),
        Function("int", 1, 1, _to_int),
        Function("float", 1, 1, _to_float),
        Function("log10", 1, 1, _math(math.log10, lambda x: x > 0)),
        Function("ln", 1, 1, _math(math.log, lambda x: x > 0)),
        Function("exp", 1, 1, _math(math.exp, lambda _x: True)),
        Function("sqrt", 1, 1, _math(math.sqrt, lambda x: x >= 0)),
        Function("sum8", 1, 1, _sum8),
        Function("xor8", 1, 1, _xor8),
        Function("crc", 2, 2, _crc),
        Function("be", 2, 2, _encode("be")),
        Function("le", 2, 2, _encode("le")),
        Function("bytes_of", 1, 2, _bytes_of),
        Function("counter", 0, 0, _counter),
        Function("now_ms", 0, 0, _now_ms),
    ]
    for width in (8, 16, 32, 64):
        table.append(Function(f"u{width}", 1, 2, _fixed(width, signed=False)))
        table.append(Function(f"i{width}", 1, 2, _fixed(width, signed=True)))
    return tuple(table)


BUILTINS = FunctionRegistry(_builtins())
"""The whitelist of architecture section 4."""
