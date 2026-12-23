"""Per-build bindings for parameters, session address and safe expressions."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from time import perf_counter_ns
from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush

from protobench.domain import expr
from protobench.domain.checksums import Rejected, algorithm
from protobench.domain.expr.functions import BUILTINS, ENCODINGS
from protobench.domain.expr.nodes import Name, children
from protobench.domain.frame.buffer import Buffer
from protobench.domain.model.layout import (
    Address,
    BitField,
    Bits,
    Checksum,
    Field,
    Length,
    Order,
    Size,
    SpanRange,
)
from protobench.domain.model.types import Invalid, bounded, encode, reject, represent
from protobench.domain.resolve.layout import valid_id
from protobench.domain.resolve.resolver import ResolvedCommand
from protobench.domain.validation import issue

MAX_EXPANSION_STEPS = 1_000_000


RESERVED_PARAMS = frozenset({"pi", "e", "frame", "blk", "series"}) | frozenset(BUILTINS)
_COST_SAMPLE = bytes(range(256)) * 32


def _xor_baseline(data: bytes) -> int:
    acc = 0
    for byte in data:
        acc ^= byte
    return acc


@dataclass(frozen=True, slots=True)
class Context:
    """A captured instant and counter. Preview reads without advancing; send stages advances."""

    address: expr.Value | None = None
    counter: expr.Counter | None = None
    now_ms: int = 0
    mode: expr.Mode = expr.Mode.PREVIEW
    clock: expr.Clock | None = None


class _Reading:
    def __init__(self, counter: expr.Counter):
        self.counter = counter
        self.value: int | None = None
        self.steps = 0

    def peek(self) -> int:
        self.value = self.counter.peek()
        return self.value

    def advance(self) -> int:
        value = self.counter.peek() + self.steps
        modulus = getattr(self.counter, "modulus", None)
        if type(modulus) is int and modulus > 0:
            value %= modulus
        self.steps += 1
        self.value = value
        return value

    def commit(self) -> None:
        steps, self.steps = self.steps, 0
        for _ in range(steps):
            self.counter.advance()


class _Catalogue:
    """W14 catalogue adapter measuring crc work against the xor8 budget baseline."""

    def __init__(self) -> None:
        self._base_ns: float | None = None
        self._rates: dict[str, float] = {}

    def checksum(self, name: str, data: bytes) -> int | None:
        found = algorithm(name)
        if isinstance(found, Rejected):
            return None
        try:
            return found.compute(data)
        except ValueError:
            return None

    def cost(self, name: str, data: bytes) -> int:
        found = algorithm(name)
        if isinstance(found, Rejected):
            return 0
        if self._base_ns is None:
            runs: list[int] = []
            for _ in range(3):
                t0 = perf_counter_ns()
                _xor_baseline(_COST_SAMPLE)
                runs.append(perf_counter_ns() - t0)
            self._base_ns = min(runs) / len(_COST_SAMPLE)
        rate = self._rates.get(name)
        if rate is None:
            runs = []
            for _ in range(3):
                t0 = perf_counter_ns()
                found.compute(_COST_SAMPLE)
                runs.append(perf_counter_ns() - t0)
            per_byte = min(runs) / len(_COST_SAMPLE)
            base_ns = self._base_ns
            assert base_ns is not None
            rate = max(1.0, per_byte / base_ns)
            self._rates[name] = rate
        return int(len(data) * rate)


def names(expression: expr.Expression) -> Iterator[Name]:
    stack = [expression.root]
    while stack:
        node = stack.pop()
        if isinstance(node, Name):
            yield node
        stack.extend(children(node))


def _sources(block: Field | Bits) -> tuple[Field | BitField, ...]:
    return (block,) if isinstance(block, Field) else block.fields


class Values:
    """Only explicitly referenced spans are copied into an expression scope."""

    def __init__(self, resolved: ResolvedCommand, supplied: Mapping[str, expr.Value], ctx: Context):
        self.resolved = resolved
        self.ctx = ctx
        self.reading = _Reading(ctx.counter) if ctx.counter is not None else None
        self.env = expr.Environment(
            mode=ctx.mode,
            counter=self.reading,
            clock=ctx.clock,
            preview_now_ms=ctx.now_ms,
            checksums=_Catalogue(),
            limits=replace(expr.DEFAULT_LIMITS, max_steps=10000),
        )
        self.tables = {t.id: t.values for t in resolved.protocol.tables}
        self.order: Order = resolved.settings.byte_order or "big"
        self.encoding = resolved.settings.encoding or "ascii"
        if resolved.settings.encoding not in ENCODINGS or resolved.settings.byte_order not in (
            "big",
            "little",
        ):
            reject("settings")
        self.params: dict[str, expr.Value] = {}
        self._parameters(supplied)
        self.pending: dict[str, Field | Bits] = {}
        self.remaining_steps = 1_000_000
        self.expansion = expr.Budget(MAX_EXPANSION_STEPS)
        self.parsed: dict[str, expr.Expression] = {}

    def _member(self, path: str, value: expr.Value, table: str | None) -> None:
        if table is not None and (
            type(value) not in (int, str) or value not in self.tables.get(table, ())
        ):
            raise Invalid(issue("frame.error.table", path))

    def _parameters(self, supplied: Mapping[str, expr.Value]) -> None:
        for p in self.resolved.command.params:
            if p.id in RESERVED_PARAMS:
                raise Invalid(issue("frame.error.parameter", p.id))
            value = supplied.get(p.id, p.default)
            if value is None:
                raise Invalid(issue("frame.error.parameter", p.id))
            encode(Field(p.id, p.type), value, self.order, self.encoding)
            self._member(p.id, value, p.table)
            if p.min is not None or p.max is not None:
                if (
                    type(value) not in (int, float)
                    or not isinstance(value, (int, float))
                    or p.min is not None
                    and not value >= p.min
                    or p.max is not None
                    and not value <= p.max
                ):
                    reject(p.id)
            self.params[p.id] = value
        if supplied.keys() - self.params.keys():
            raise Invalid(issue("frame.error.parameter", "params"))

    def _charge(self, path: str, steps: int) -> None:
        """Bound parsing, graph growth and scope copies independently of evaluation."""
        try:
            self.expansion.charge(0, 0, steps)
        except expr.ExprError as exc:
            raise Invalid(exc.to_issue(path)) from exc

    def _parse(self, source: str, path: str) -> expr.Expression:
        try:
            if source not in self.parsed:
                self._charge(path, len(source))
                self.parsed[source] = expr.parse(source, self.env.limits)
            tree = self.parsed[source]
            self._charge(path, tree.node_count)
            return tree
        except expr.ExprError as exc:
            raise Invalid(exc.to_issue(path)) from exc

    def _eval(self, source: str, path: str, buffer: Buffer | None = None) -> expr.Value:
        tree = self._parse(source, path)
        scope: dict[str, expr.Value] = {}
        for ref in names(tree):
            if ref.name in scope:
                continue
            name = ref.name
            if buffer and name == "frame":
                self._charge(path, 1 + len(buffer.data) // expr.UNITS_PER_STEP)
                scope[name] = bytes(buffer.data)
            elif buffer and name.startswith("blk."):
                key = name[4:]
                lo, hi = buffer.bounds(SpanRange(key, key))
                self._charge(path, 1 + (hi - lo) // expr.UNITS_PER_STEP)
                scope[name] = bytes(memoryview(buffer.data)[lo:hi])
            elif name in self.params:
                scope[name] = self.params[name]
            elif name not in expr.CONSTANTS:
                raise Invalid(issue("frame.error.reference", path))
        try:
            budget = expr.Budget(min(self.remaining_steps, self.env.limits.max_steps))
            value = expr.evaluate(tree, scope, self.env, budget)
            self.remaining_steps -= budget.used
            return value
        except expr.ExprError as exc:
            raise Invalid(exc.to_issue(path)) from exc

    def _value(self, source: Field | BitField, buffer: Buffer | None) -> expr.Value:
        value: expr.Value | None
        session = isinstance(source, Address) and source.source == "session"
        if sum(v is not None for v in (source.param, source.value, source.expr)) + session != 1:
            reject(source.id)
        if source.expr is not None:
            value = self._eval(source.expr, source.id, buffer)
        elif session:
            value = self.ctx.address
        elif source.param is not None:
            value = self.params.get(source.param)
        else:
            value = source.value
        if value is None:
            raise Invalid(issue("frame.error.reference", source.id))
        self._member(source.id, value, source.table)
        return value

    def _bits(self, b: Bits, buffer: Buffer | None) -> bytes:
        if not isinstance(b.size, int) or b.representation not in ("binary", "hex_upper"):
            reject(b.id)
        size = bounded(b.size, b.id, 1)
        occupied = value = 0
        seen: set[str] = set()
        for f in b.fields:
            offset = bounded(f.offset, f.id, 0, 8 * size - 1)
            width = bounded(f.width, f.id, 1, 8 * size - offset)
            mask = ((1 << width) - 1) << offset
            if mask & occupied or not valid_id(f.id) or f.id in seen:
                reject(b.id)
            seen.add(f.id)
            occupied |= mask
            part = self._value(f, buffer)
            if type(part) is not int or part < 0 or part.bit_length() > min(64, width):
                reject(f.id)
            value |= part << offset
        return represent(value.to_bytes(size, b.byte_order or self.order), b.representation, b.id)

    def _data(self, b: Field | Bits, buffer: Buffer | None) -> bytes:
        if isinstance(b, Bits):
            return self._bits(b, buffer)
        return encode(b, self._value(b, buffer), self.order, self.encoding)

    def commit_counter(self) -> None:
        if self.reading is not None:
            self.reading.commit()

    def size(self, expression: Size, path: str) -> int:
        value = self._eval(expression.expr, path)
        if type(value) is not int:
            reject(path)
        return bounded(value, path, 1)

    def initial(self, b: Field | Bits) -> bytes:
        if isinstance(b.size, Size):
            b = replace(b, size=self.size(b.size, b.id))
        if not any(s.expr is not None for s in _sources(b)):
            return self._data(b, None)
        self._charge(b.id, 1)
        self.pending[b.id] = b
        width = b.size
        if isinstance(b, Field):
            if b.text_format:
                width = b.text_format.width if width is None else width
            elif width is None and b.type.startswith(("i", "u", "f")):
                width = len(
                    encode(
                        replace(b, representation="binary"),
                        0.0 if b.type.startswith("f") else 0,
                        self.order,
                    )
                )
        if not isinstance(width, int):
            reject(b.id)
        return bytes(bounded(width * (2 if b.representation == "hex_upper" else 1), b.id, 1))

    def _dependencies(self, b: Field | Bits) -> set[str]:
        spans: set[tuple[int, int]] = set()
        result: set[str] = set()
        for source in _sources(b):
            if source.expr is None:
                continue
            for ref in names(self._parse(source.expr, source.id)):
                if not ref.name.startswith("blk."):
                    continue
                bounds = self.resolved.spans.get(ref.name[4:])
                if bounds is None:
                    raise Invalid(issue("frame.error.reference", source.id))
                if bounds in spans:
                    continue
                self._charge(source.id, bounds[1] - bounds[0])
                spans.add(bounds)
                for index in range(*bounds):
                    dependency = self.resolved.blocks[index]
                    if dependency.id == b.id or isinstance(dependency, (Checksum, Length)):
                        raise Invalid(issue("frame.error.dependency", source.id))
                    if dependency.id in self.pending:
                        result.add(dependency.id)
        return result

    def compute(self, buffer: Buffer) -> None:
        graph: TopologicalSorter[str] = TopologicalSorter()
        for b in self.pending.values():
            graph.add(b.id, *self._dependencies(b))
        try:
            graph.prepare()
            # Among ready fields, keep layout order so frame reads see earlier writes.
            ready: list[tuple[int, str]] = []
            while graph:
                for key in graph.get_ready():
                    heappush(ready, (self.resolved.spans[key][0], key))
                _, key = heappop(ready)
                block = self.pending[key]
                buffer.fill(block, self._data(block, buffer), "computed")
                graph.done(key)
        except CycleError as exc:
            # A cycle spans multiple fields. Keep this aggregate path distinct
            # from any valid field ID, including a field named "layout".
            raise Invalid(issue("frame.error.dependency", "layout.blocks")) from exc
