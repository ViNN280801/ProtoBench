"""Validate represented spans before decoding any hexadecimal body fields."""

from dataclasses import dataclass

from protobench.domain.expr import Value
from protobench.domain.frame.builder import checksum_bytes, length_bytes
from protobench.domain.model.layout import (
    BitField,
    Bits,
    Block,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    Repeat,
    SpanRange,
)
from protobench.domain.model.types import Invalid, bounded, decode, reject, represent
from protobench.domain.receive.settings import ReceivePlan
from protobench.domain.validation import issue


@dataclass(frozen=True, slots=True)
class Reading:
    id: str
    raw: bytes
    value: Value
    fields: tuple[tuple[str, int], ...] = ()


def _positions(plan: ReceivePlan, total: int) -> dict[str, tuple[int, int]]:
    """At most one variable span. Resolve it from the known total and fixed widths."""
    pos = 0
    spans: dict[str, tuple[int, int]] = {}
    for block, n in zip(plan.blocks or (), plan.widths, strict=True):
        size = n if n is not None else total - plan.fixed
        end = pos + size
        if pos == total and block.optional:
            break
        if size < 0 or end > total:
            raise Invalid(issue("receive.error.length", block.id))
        spans[block.id] = (pos, end)
        pos = end
    if pos != total and not plan.padded:
        raise Invalid(issue("receive.error.length"))
    return spans


def _range(spans: dict[str, tuple[int, int]], ref: SpanRange) -> tuple[int, int]:
    if ref.start not in spans or ref.end not in spans:
        reject("response.range")
    return spans[ref.start][0], spans[ref.end][1]


def _verify(plan: ReceivePlan, data: bytes, spans: dict[str, tuple[int, int]]) -> None:
    order = plan.settings.byte_order or "big"
    for b in plan.blocks or ():
        if b.id not in spans:
            break
        i, j = spans[b.id]
        if isinstance(b, Const):
            if data[i:j] != represent(b.data, b.representation, b.id):
                raise Invalid(issue("receive.error.constant", b.id))
        elif isinstance(b, (Length, Checksum)):
            lo, hi = _range(spans, b.range)
            if isinstance(b, Length):
                if data[i:j] != length_bytes(b, hi - lo, order):
                    raise Invalid(issue("receive.error.length", b.id))
            elif data[i:j] != checksum_bytes(b, data[lo:hi], order):
                raise Invalid(issue("receive.error.checksum", b.id))


def _member(plan: ReceivePlan, b: BitField | Field, value: Value) -> None:
    if b.table is not None and value not in plan.members.get(b.table, ()):
        raise Invalid(issue("frame.error.table", b.id))


def _bits(plan: ReceivePlan, b: Bits, value: bytes) -> tuple[tuple[str, int], ...]:
    word = int.from_bytes(value, b.byte_order or plan.settings.byte_order or "big")
    result: list[tuple[str, int]] = []
    for f in b.fields:
        part = (word >> f.offset) & ((1 << f.width) - 1)
        bounded(part, f.id, 0, 2**64 - 1)
        _member(plan, f, part)
        result.append((f.id, part))
    return tuple(result)


def _read(plan: ReceivePlan, b: Block, data: bytes) -> Reading:
    if isinstance(b, Field):
        value = decode(
            b, data, plan.settings.byte_order or "big", plan.settings.encoding or "ascii"
        )
        _member(plan, b, value)
        return Reading(b.id, data, value)
    if isinstance(b, Repeat):
        reject(b.id)
    if isinstance(b, (Checksum, Length)):
        return Reading(b.id, data, data)
    raw = data
    if b.representation == "hex_upper":
        try:
            raw = bytes.fromhex(data.decode("ascii"))
        except ValueError:
            reject(b.id)
        if represent(raw, b.representation, b.id) != data:
            reject(b.id)
    return Reading(b.id, data, raw, _bits(plan, b, raw) if isinstance(b, Bits) else ())


def response(plan: ReceivePlan, data: bytes) -> tuple[tuple[Reading, ...], bool]:
    if plan.blocks is None:
        return (), True
    spans = _positions(plan, len(data))
    _verify(plan, data, spans)
    readings: list[Reading] = []
    matches = plan.match == "next"
    for b in plan.blocks:
        if b.id not in spans:
            break
        start, end = spans[b.id]
        item = _read(plan, b, data[start:end])
        readings.append(item)
        if isinstance(b, Code) and plan.match == "echo":
            matches = item.value == plan.code
    return tuple(readings), matches
