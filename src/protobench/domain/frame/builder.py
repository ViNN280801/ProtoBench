"""Construct one frame with optional recording of the exact same execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from protobench.domain import checksums
from protobench.domain.expr import Value
from protobench.domain.frame.buffer import Buffer, ByteOrigin, Snapshot
from protobench.domain.frame.values import Context as Context
from protobench.domain.frame.values import Values
from protobench.domain.model.layout import (
    Bits,
    Block,
    Checksum,
    Const,
    Field,
    Length,
    Order,
    Payload,
    Repeat,
)
from protobench.domain.model.types import Invalid, bounded, reject, represent
from protobench.domain.resolve.resolver import ResolvedCommand
from protobench.domain.validation import Issue, issue


@dataclass(frozen=True, slots=True)
class BuiltFrame:
    wire: bytes = b""
    logical: bytes = b""
    origins: tuple[ByteOrigin, ...] = ()
    stages: tuple[Snapshot, ...] = ()
    issues: tuple[Issue, ...] = ()
    counter_used: bool = False
    _commit: Callable[[], None] | None = field(default=None, repr=False, compare=False)

    def commit_counter(self) -> None:
        if self._commit is not None:
            self._commit()


def length_bytes(b: Length, count: int, order: Order) -> bytes:
    if type(b.size) is not int or b.size not in (1, 2, 4) or type(b.adjust) is not int:
        reject(b.id)
    n = count + b.adjust
    if n < 0 or n.bit_length() > 8 * b.size:
        reject(b.id)
    if b.encoding == "binary":
        return n.to_bytes(b.size, b.byte_order or order)
    fmt = {"hex_upper": "X", "hex_lower": "x", "decimal": "d"}.get(b.encoding)
    if fmt is None or b.width is None:
        reject(b.id)
    width = bounded(b.width, b.id, 1)
    digits = format(n, fmt)
    if len(digits) > width:
        reject(b.id)
    return digits.zfill(width).encode("ascii")


def checksum_algorithm(b: Checksum) -> checksums.Checksum:
    a = b.algorithm
    if isinstance(a, str):
        found = checksums.algorithm(a)
        if isinstance(found, checksums.Rejected):
            raise Invalid(replace(found.issues[0], path=b.id))
        return found
    params = checksums.make_crc_params(a.width, a.poly, a.init, a.refin, a.refout, a.xorout)
    if isinstance(params, checksums.Rejected):
        raise Invalid(replace(params.issues[0], path=b.id))
    return checksums.crc_algorithm(params)


def _sum(b: Checksum, method: checksums.Checksum, data: bytes, order: Order) -> bytes:
    bounded(len(data), b.id)
    if b.input_word_reverse is not None:
        bounded(b.input_word_reverse, b.id, 1)
        transformed = checksums.reverse_words(data, b.input_word_reverse)
        if isinstance(transformed, checksums.Rejected):
            raise Invalid(replace(transformed.issues[0], path=b.id))
        data = transformed
    return method.compute(data).to_bytes(method.size, order)


def checksum_bytes(b: Checksum, data: bytes, order: Order) -> bytes:
    method = checksum_algorithm(b)
    if b.check is not None:
        if b.check_input is None and b.input_word_reverse is not None:
            reject(b.id)
        vector = b"123456789" if b.check_input is None else b.check_input
        if _sum(b, method, vector, "big") != b.check:
            raise Invalid(issue("frame.error.check", b.id))
    elif b.check_input is not None:
        reject(b.id)
    return represent(_sum(b, method, data, b.byte_order or order), b.form, b.id)


def _payload_form(resolved: ResolvedCommand, block: Length | Checksum, data: bytes) -> bytes:
    # These two kinds have no representation property of their own. Only the slot sets it.
    if f"layout.{block.id}.representation" in resolved.provenance:
        return represent(data, "hex_upper", block.id)
    return data


def _initial(block: Block, values: Values) -> bytes:
    if isinstance(block, Payload):
        return b""
    if isinstance(block, (Field, Bits)):
        return values.initial(block)
    if isinstance(block, (Length, Checksum)):
        # Reserve the represented width without exposing ASCII digits to frame reads.
        if isinstance(block, Length):
            if block.encoding != "binary":
                return bytes(bounded(block.width or 0, block.id, 1))
            width = bounded(block.size, block.id, 1, 4)
        else:
            width = checksum_algorithm(block).size * (1 if block.form == "binary" else 2)
        if f"layout.{block.id}.representation" in values.resolved.provenance:
            width *= 2
        return bytes(width)
    if isinstance(block, Repeat):
        reject(block.id)
    if block.representation in ("binary", "hex_upper"):
        data = block.data if isinstance(block, Const) else values.resolved.command.code
        if data is not None:
            return represent(data, block.representation, block.id)
    reject(block.id)


def _fill(resolved: ResolvedCommand, buffer: Buffer, order: Order) -> None:
    for block in resolved.blocks:
        if isinstance(block, Length):
            lo, hi = buffer.bounds(block.range)
            buffer.fill(
                block, _payload_form(resolved, block, length_bytes(block, hi - lo, order)), "length"
            )
    buffer.snapshot("length")
    for i, block in enumerate(resolved.blocks):
        if isinstance(block, Checksum):
            start = resolved.spans[block.range.start][0]
            end = resolved.spans[block.range.end][1]
            if any(isinstance(c, Checksum) for c in resolved.blocks[max(i, start) : end]):
                raise Invalid(issue("frame.error.dependency", block.id))
            buffer.fill(
                block,
                _payload_form(
                    resolved, block, checksum_bytes(block, buffer.read(block.range), order)
                ),
                "checksum",
            )
    buffer.snapshot("checksum")


DEFAULT_CONTEXT = Context()


def build(
    resolved: ResolvedCommand,
    values: Mapping[str, Value] = MappingProxyType({}),
    ctx: Context = DEFAULT_CONTEXT,
    *,
    trace: bool = False,
) -> BuiltFrame:
    """On error return issues only. An empty successful frame is distinct from a refusal."""
    if resolved.issues:
        return BuiltFrame(issues=resolved.issues)
    try:
        bindings = Values(resolved, values, ctx)
        buffer = Buffer(resolved, trace)
        for i, block in enumerate(resolved.blocks):
            buffer.append(i, block, _initial(block, bindings))
        buffer.snapshot("encode")
        buffer.edit("logical")
        bindings.compute(buffer)
        buffer.snapshot("computed")
        _fill(resolved, buffer, bindings.order)
        buffer.edit("framed")
        logical = bytes(buffer.data)
        buffer.escape(resolved.settings.escaping)
        buffer.edit("wire")
        used = bindings.reading is not None and bindings.reading.value is not None
        return BuiltFrame(
            bytes(buffer.data),
            logical,
            tuple(buffer.origins),
            tuple(buffer.stages),
            counter_used=used,
            _commit=bindings.commit_counter,
        )
    except Invalid as exc:
        return BuiltFrame(issues=(exc.problem,))
