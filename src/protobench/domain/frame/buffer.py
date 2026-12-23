"""One bounded byte sequence through all eight stages of the builder."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field, replace

from protobench.domain.checksums import Rejected
from protobench.domain.frame.escape import PRESETS, EscapeScheme, xor_scheme
from protobench.domain.model.layout import (
    Address,
    Bits,
    Block,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    SpanRange,
    default_escape_bounds,
)
from protobench.domain.model.protocol import Escaping
from protobench.domain.model.rules import ByteRule, InsertBytes, SetByte
from protobench.domain.model.types import Invalid, bounded, reject
from protobench.domain.resolve.resolver import ResolvedCommand
from protobench.domain.validation import issue

_SCOPE_ORDER = ("protocol", "variant", "group", "command", "send")


@dataclass(frozen=True, slots=True)
class ByteOrigin:
    block: str
    kind: str
    scope: str
    stage: str
    rule: str | None = None
    added: bool = False


@dataclass(frozen=True, slots=True)
class Snapshot:
    stage: str
    data: bytes
    origins: tuple[ByteOrigin, ...] = field(default=(), compare=False, repr=False)


def escape_scheme(options: Escaping) -> EscapeScheme:
    if options.preset in ("dle", "slip", "hdlc"):
        return PRESETS[options.preset.upper()]
    if (
        options.preset != "custom"
        or options.escape is None
        or options.set is None
        or options.xor is None
    ):
        reject("escaping")
    bounded(len(options.set), "escaping.set")
    scheme = xor_scheme(options.escape, options.set, options.xor)
    if isinstance(scheme, Rejected):
        raise Invalid(scheme.issues[0])
    return scheme


class Buffer:
    """Sorted block indices give O(log n) span lookup, O(n) insertion and O(n) space.

    The slot flags distinguish inserted bytes from the original placeholders.
    """

    def __init__(self, resolved: ResolvedCommand, trace: bool):
        self.resolved = resolved
        self.trace = trace
        self.data = bytearray()
        self.owners: list[int] = []
        self.slots = bytearray()
        self.origins: list[ByteOrigin] = []
        self.stages: list[Snapshot] = []

    def snapshot(self, stage: str) -> None:
        if self.trace:
            self.stages.append(Snapshot(stage, bytes(self.data), tuple(self.origins)))

    def _origin(self, block: Block, stage: str) -> ByteOrigin:
        origins = self.resolved.provenance
        key = "layout." + block.id
        scope = origins[key]
        if isinstance(block, Code):
            scope = "command"
        elif isinstance(block, Field):
            if block.param is not None:
                scope = origins.get(f"{key}.param", "command")
            elif block.expr is not None:
                scope = origins.get(f"{key}.expr", scope)
            elif isinstance(block, Address) and block.source is not None:
                scope = origins.get(f"{key}.source", scope)
            else:
                scope = origins.get(f"{key}.value", scope)
        elif isinstance(block, Const):
            scope = origins.get(f"{key}.data", scope)
        elif isinstance(block, Bits):
            scope = origins.get(f"{key}.fields", scope)
        elif isinstance(block, (Length, Checksum)):
            props = (
                ("range", "adjust")
                if isinstance(block, Length)
                else ("range", "algorithm", "input_word_reverse")
            )
            scope = max(
                (origins.get(f"{key}.{prop}", scope) for prop in props), key=_SCOPE_ORDER.index
            )
        return ByteOrigin(block.id, block.kind, scope, stage)

    def _origins(self, block: Block, stage: str, size: int) -> list[ByteOrigin]:
        origin = self._origin(block, stage)
        result = [origin] * size
        if not isinstance(block, Bits):
            return result
        if stage == "encode" and any(f.expr is not None for f in block.fields):
            # Pending fields still have unvalidated offsets. Assign sources at fill.
            return result
        # An output byte (or hex digit) reports its narrowest contributing scope.
        # A patch replacing the entire field list defines all of its bindings.
        if f"layout.{block.id}.fields" in self.resolved.provenance or origin.scope in (
            "command",
            "send",
        ):
            return result
        order = block.byte_order or self.resolved.settings.byte_order
        unit = 4 if block.representation == "hex_upper" else 8
        bound = replace(origin, scope="command")
        for f in block.fields:
            if f.param is None:
                continue
            for part in range(f.offset // unit, (f.offset + f.width - 1) // unit + 1):
                if order == "big":
                    index = size - part - 1
                else:
                    index = part ^ 1 if unit == 4 else part
                result[index] = bound
        return result

    def append(self, index: int, block: Block, data: bytes) -> None:
        n = len(data)
        bounded(len(self.data) + n, block.id)
        self.data.extend(data)
        self.owners.extend([index] * n)
        self.slots.extend(b"\x01" * n)
        if self.trace:
            self.origins.extend(self._origins(block, "encode", n))

    def bounds(self, span: SpanRange) -> tuple[int, int]:
        spans = self.resolved.spans
        return (
            bisect_left(self.owners, spans[span.start][0]),
            bisect_left(self.owners, spans[span.end][1]),
        )

    def read(self, span: SpanRange) -> bytes:
        lo, hi = self.bounds(span)
        return bytes(self.data[lo:hi])

    def fill(self, block: Block, data: bytes, stage: str) -> None:
        lo, hi = self.bounds(SpanRange(block.id, block.id))
        if self.slots.count(1, lo, hi) != len(data):
            raise Invalid(issue("frame.error.slot", block.id))
        origins = self._origins(block, stage, len(data)) if self.trace else None
        j = 0
        for i in range(lo, hi):
            if self.slots[i]:
                self.data[i] = data[j]
                if origins:
                    self.origins[i] = origins[j]
                j += 1

    def edit(self, stage: str) -> None:
        for rule in self.resolved.rules:
            if rule.stage not in ("logical", "framed", "wire"):
                reject(rule.id)
            if rule.stage == stage:
                self._apply(rule)
        self.snapshot(stage)

    def _rule_origin(self, rule: ByteRule, index: int) -> ByteOrigin:
        block = self.resolved.blocks[index]
        scope = self.resolved.provenance[f"rules.{rule.id}"]
        return ByteOrigin(block.id, block.kind, scope, rule.stage, rule.id)

    def _apply(self, rule: ByteRule) -> None:
        n = len(self.data)
        points = n + int(isinstance(rule, InsertBytes))
        pos = bounded(rule.index, rule.id, -points, points - 1) % points
        if isinstance(rule, SetByte):
            mask = bounded(rule.mask, rule.id, maximum=255)
            value = bounded(rule.value, rule.id, maximum=255)
            self.data[pos] = (self.data[pos] & ~mask) | (value & mask)
            if self.trace:
                origin = self._rule_origin(rule, self.owners[pos])
                self.origins[pos] = replace(origin, added=self.origins[pos].added)
        elif isinstance(rule, InsertBytes):
            size = bounded(len(rule.data), rule.id, 1)
            bounded(n + size, rule.id)
            if not self.resolved.blocks:
                reject(rule.id)
            index = self.owners[pos] if pos < n else len(self.resolved.blocks) - 1
            self.data[pos:pos] = rule.data
            self.owners[pos:pos] = [index] * size
            self.slots[pos:pos] = bytes(size)
            if self.trace:
                self.origins[pos:pos] = [self._rule_origin(rule, index)] * size
        else:
            end = pos + bounded(rule.count, rule.id, 1, n - pos)
            del self.data[pos:end], self.owners[pos:end], self.slots[pos:end]
            del self.origins[pos:end]

    def escape(self, options: Escaping) -> None:
        if options.enabled:
            scheme = escape_scheme(options)
            if options.range:
                lo, hi = self.bounds(options.range)
            else:
                start, end = default_escape_bounds(self.resolved.blocks)
                lo = bisect_left(self.owners, start)
                hi = bisect_left(self.owners, end)
            if lo < hi:
                self._stuff(lo, hi, scheme)
        self.snapshot("escape")

    def _stuff(self, lo: int, hi: int, scheme: EscapeScheme) -> None:
        escaped = scheme.escaped
        extra = [i for i in range(lo, hi) if self.data[i] in escaped]
        bounded(len(self.data) + len(extra), "escaping")
        if not extra:
            return
        self.data[lo:hi] = scheme.apply(self.data[lo:hi])
        owners: list[int] = []
        origins: list[ByteOrigin] = []
        mark = iter(extra)
        current = next(mark, None)
        for i in range(lo, hi):
            if i == current:
                owners.append(self.owners[i])
                if self.trace:
                    origins.append(replace(self.origins[i], stage="escape", added=True))
                current = next(mark, None)
            owners.append(self.owners[i])
            if self.trace:
                origins.append(self.origins[i])
        self.owners[lo:hi] = owners
        self.origins[lo:hi] = origins
