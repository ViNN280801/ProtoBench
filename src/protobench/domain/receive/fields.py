"""Decode validated response blocks with positions, tokens, scale, variants and repeats."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
import math
import re
import struct

from protobench.domain import expr
from protobench.domain.expr.functions import ENCODINGS
from protobench.domain.frame.builder import checksum_bytes, length_bytes
from protobench.domain.model.layout import (
    MAX_FRAME,
    Bits,
    Block,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    Order,
    Repeat,
    Size,
    SpanRange,
)
from protobench.domain.model.protocol import Settings
from protobench.domain.model.types import Invalid, decode, represent
from protobench.domain.receive.decoder import Reading
from protobench.domain.receive.settings import width
from protobench.domain.validation import issue

MAX_REPEAT_DEPTH = 8
MAX_REPEAT_COUNT = 4096
MAX_FRAME_NODES = 16384
MAX_UNIT = 128
MAX_SEPARATOR = 64

_INT_RE = re.compile(r"[+-]?[0-9]+")
_FLOAT_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")


@dataclass(frozen=True, slots=True)
class BlockValue:
    """One decoded block instance (or bit component) with its span in logical bytes."""

    id: str
    path: str
    kind: str
    start: int
    end: int
    value: expr.Value
    raw: bytes
    unit: str | None = None
    field: bool = False


@dataclass(frozen=True, slots=True)
class DecodeResult:
    values: tuple[BlockValue, ...] = ()
    readings: tuple[Reading, ...] = ()
    code: bytes | None = None


@lru_cache(maxsize=512)
def cached_expression(source: str) -> expr.Expression:
    return expr.parse(source)


def _constant_matches(kind: str, value: expr.Value, expected: expr.Value) -> bool:
    if (
        kind in ("f32", "f64")
        and isinstance(value, float)
        and not isinstance(expected, bool)
        and isinstance(expected, (int, float))
    ):
        try:
            target = (
                struct.unpack(">f", struct.pack(">f", expected))[0] if kind == "f32" else expected
            )
        except (OverflowError, struct.error, ValueError):
            return False
        return value == target
    return value == expected


def _fail(path: str, key: str = "receive.error.field") -> Invalid:
    return Invalid(issue(key, path))


def _eval(
    source: str, scope: Mapping[str, expr.Value], budget: expr.Budget, path: str
) -> expr.Value:
    try:
        return expr.evaluate(
            cached_expression(source),
            scope,
            expr.Environment(mode=expr.Mode.PREVIEW),
            budget,
        )
    except expr.ExprError as exc:
        raise Invalid(exc.to_issue(path)) from exc


def finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float):
        return math.isfinite(value)
    return abs(value) <= 10**308


def _int_value(value: expr.Value, low: int, high: int, path: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise _fail(path, "receive.error.expression")
    return value


def _codec_name(settings: Settings, b: Field) -> str:
    if b.type == "ascii":
        return "ascii"
    name = b.encoding if b.encoding is not None else (settings.encoding or "ascii")
    return ENCODINGS.get(name, name)


def _parse_decimal(text: str, kind: str, path: str) -> int | float:
    if kind == "int":
        if len(text) > 64 or not _INT_RE.fullmatch(text):
            raise _fail(path)
        value = int(text, 10)
        if not expr.DEFAULT_LIMITS.int_min <= value < expr.DEFAULT_LIMITS.int_max:
            raise _fail(path)
        return value
    if len(text) > 128 or not _FLOAT_RE.fullmatch(text):
        raise _fail(path)
    result = float(text)
    if not math.isfinite(result):
        raise _fail(path)
    return result


def _unrepresented(data: bytes, form: str, path: str) -> bytes:
    if form == "hex_upper":
        try:
            raw = bytes.fromhex(data.decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            raise _fail(path) from None
        if represent(raw, form, path) != data:
            raise _fail(path)
        return raw
    return data


def _length_number(b: Length, data: bytes, order: Order) -> int:
    try:
        if b.encoding == "binary":
            return int.from_bytes(data, b.byte_order or order)
        return int(data.decode("ascii"), 16 if b.encoding.startswith("hex") else 10)
    except ValueError:
        raise _fail(b.id, "receive.error.length") from None


def _range_bounds(
    spans: Mapping[str, tuple[int, int]], ref: SpanRange, path: str
) -> tuple[int, int]:
    if ref.start not in spans or ref.end not in spans:
        raise _fail(path, "frame.error.range")
    lo, hi = spans[ref.start][0], spans[ref.end][1]
    if lo > hi:
        raise _fail(path, "frame.error.range")
    return lo, hi


@dataclass(slots=True)
class DecodeShared:
    data: bytes
    budget: expr.Budget
    nodes: int = 0
    token_spans: list[tuple[int, int]] | None = None
    max_nodes: int = MAX_FRAME_NODES


@dataclass(frozen=True, slots=True)
class _Step:
    cursor: int
    span: tuple[int, int]
    values: tuple[BlockValue, ...]
    readings: tuple[Reading, ...]
    updates: Mapping[str, expr.Value]
    code: bytes | None = None
    next_marker: int | None = None


class LayoutDecoder:
    """Decode one layout against already delimited logical bytes. Never reads past `len(data)`."""

    def __init__(
        self,
        settings: Settings,
        members: Mapping[str, frozenset[int | str]],
        params: Mapping[str, expr.Value],
        separator: str,
        code: bytes | None,
        padded: bool,
        shared: DecodeShared,
        guard: Callable[[Mapping[str, expr.Value], bool], bool] | None = None,
    ) -> None:
        self.settings = settings
        self.order: Order = settings.byte_order or "big"
        self.members = members
        self.params = params
        self.separator = separator
        self.code = code
        self.padded = padded
        self.shared = shared
        self.data = shared.data
        self.guard = guard

    def decode(self, blocks: tuple[Block, ...], strict_tail: bool) -> DecodeResult:
        cursor, _, values, readings, local, code = self._level(blocks, "", {}, 0, 0, 0)
        if self.guard is not None and not self.guard(self._scope(local), True):
            raise _fail("response.variants.when", "receive.error.variant")
        if strict_tail and not self.padded and cursor != len(self.data):
            raise _fail("response.layout", "receive.error.length")
        return DecodeResult(tuple(values), tuple(readings), code)

    def _scope(self, local: Mapping[str, expr.Value]) -> dict[str, expr.Value]:
        return {**self.params, **local, "frame": self.data}

    def _check_guard(self, local: Mapping[str, expr.Value]) -> None:
        if self.guard is not None and not self.guard(self._scope(local), False):
            raise _fail("response.variants.when", "receive.error.variant")

    def _level(
        self,
        blocks: tuple[Block, ...],
        prefix: str,
        inherited: Mapping[str, expr.Value],
        cursor: int,
        marker_from: int,
        depth: int,
    ) -> tuple[int, int, list[BlockValue], list[Reading], dict[str, expr.Value], bytes | None]:
        if depth > MAX_REPEAT_DEPTH:
            raise _fail(prefix or "response", "receive.error.repeat")
        spans: dict[str, tuple[int, int]] = {}
        local: dict[str, expr.Value] = dict(inherited)
        values: list[BlockValue] = []
        readings: list[Reading] = []
        steps: list[tuple[Block, _Step]] = []
        code: bytes | None = None
        if not prefix:
            self._check_guard(local)
        for b in blocks:
            self.shared.nodes += 1
            if self.shared.nodes > self.shared.max_nodes:
                raise _fail(prefix + b.id, "receive.error.limit")
            free = isinstance(b, Field) and (
                b.offset is not None or b.after_marker is not None or b.token is not None
            )
            if b.optional and not free and cursor >= len(self.data):
                spans[b.id] = (cursor, cursor)
                if not prefix:
                    self._check_guard(local)
                continue
            step = self._block(b, cursor, prefix, local, depth, marker_from)
            steps.append((b, step))
            cursor = step.cursor
            if step.next_marker is not None:
                marker_from = step.next_marker
            spans[b.id] = step.span
            values.extend(step.values)
            readings.extend(step.readings)
            local.update(step.updates)
            if not prefix:
                self._check_guard(local)
            if step.code is not None:
                code = step.code
        for b, step in steps:
            if isinstance(b, (Length, Checksum)):
                lo, hi = _range_bounds(spans, b.range, prefix + b.id)
                self._verify_span(b, step.span, lo, hi)
        return cursor, marker_from, values, readings, local, code

    def _verify_span(self, b: Block, span: tuple[int, int], lo: int, hi: int) -> None:
        start, end = span
        if isinstance(b, Length):
            expected = length_bytes(b, hi - lo, self.order)
            if self.data[start:end] != expected:
                raise _fail(b.id, "receive.error.length")
        elif isinstance(b, Checksum):
            expected = checksum_bytes(b, self.data[lo:hi], self.order)
            if self.data[start:end] != expected:
                raise _fail(b.id, "receive.error.checksum")

    def _block(
        self,
        b: Block,
        cursor: int,
        prefix: str,
        local: Mapping[str, expr.Value],
        depth: int,
        marker_from: int,
    ) -> _Step:
        path = prefix + b.id
        if isinstance(b, Const):
            return self._const(b, cursor, path)
        if isinstance(b, Length):
            return self._length(b, cursor, path)
        if isinstance(b, Checksum):
            return self._checksum(b, cursor, path)
        if isinstance(b, Code):
            return self._code(b, cursor, path)
        if isinstance(b, Repeat):
            return self._repeat(b, cursor, path, local, depth, marker_from)
        if isinstance(b, Field):
            return self._field(b, cursor, path, local, marker_from)
        if isinstance(b, Bits):
            return self._bits(b, cursor, path)
        raise _fail(path, "frame.error.payload")

    @staticmethod
    def _slice(data: bytes, start: int, end: int, path: str) -> bytes:
        if start < 0 or end < start or end > len(data):
            raise _fail(path, "receive.error.length")
        return data[start:end]

    def _const(self, b: Const, cursor: int, path: str) -> _Step:
        expected = represent(b.data, b.representation, b.id)
        end = cursor + len(expected)
        part = self._slice(self.data, cursor, end, path)
        if part != expected:
            raise _fail(path, "receive.error.constant")
        item = BlockValue(b.id, path, b.kind, cursor, end, b.data, part)
        return _Step(end, (cursor, end), (item,), (Reading(b.id, part, b.data),), {})

    def _length(self, b: Length, cursor: int, path: str) -> _Step:
        n = width(b, self.code)
        if n is None:
            raise _fail(path, "receive.error.length")
        end = cursor + n
        part = self._slice(self.data, cursor, end, path)
        value = _length_number(b, part, self.order)
        item = BlockValue(b.id, path, b.kind, cursor, end, value, part)
        return _Step(end, (cursor, end), (item,), (Reading(b.id, part, part),), {})

    def _checksum(self, b: Checksum, cursor: int, path: str) -> _Step:
        n = width(b, self.code)
        if n is None:
            raise _fail(path, "receive.error.checksum")
        end = cursor + n
        part = self._slice(self.data, cursor, end, path)
        item = BlockValue(b.id, path, b.kind, cursor, end, part, part)
        return _Step(end, (cursor, end), (item,), (Reading(b.id, part, part),), {})

    def _code(self, b: Code, cursor: int, path: str) -> _Step:
        n = width(b, self.code)
        if n is None or self.code is None:
            raise _fail(path, "receive.error.match")
        end = cursor + n
        part = self._slice(self.data, cursor, end, path)
        raw = _unrepresented(part, b.representation, path)
        item = BlockValue(b.id, path, b.kind, cursor, end, raw, part)
        return _Step(end, (cursor, end), (item,), (Reading(b.id, part, raw),), {}, raw)

    def _repeat(
        self,
        b: Repeat,
        cursor: int,
        path: str,
        local: Mapping[str, expr.Value],
        depth: int,
        marker_from: int,
    ) -> _Step:
        scope = {**self.params, **local, "frame": self.data}
        value = _eval(b.count_expr, scope, self.shared.budget, path)
        count = _int_value(value, 0, MAX_REPEAT_COUNT, path)
        start = cursor
        values: list[BlockValue] = []
        readings: list[Reading] = []
        updates: dict[str, expr.Value] = {}
        code: bytes | None = None
        merged: dict[str, expr.Value] = dict(local)
        for index in range(count):
            item_prefix = f"{path}[{index}]."
            cursor, marker_from, vals, rds, sub_local, sub_code = self._level(
                b.blocks, item_prefix, merged, cursor, marker_from, depth + 1
            )
            values.extend(vals)
            readings.extend(rds)
            merged = sub_local
            if sub_code is not None:
                code = sub_code
        updates.update(merged)
        return _Step(
            cursor,
            (start, cursor),
            tuple(values),
            tuple(readings),
            updates,
            code,
            next_marker=marker_from,
        )

    def _tokens(self) -> list[tuple[int, int]]:
        if self.shared.token_spans is not None:
            return self.shared.token_spans
        codec = self.settings.encoding or "ascii"
        codec = ENCODINGS.get(codec, codec)
        body = self.data
        r = self.settings.receive
        if r.mode in ("terminator", "start_end") and r.terminator and len(body) > len(r.terminator):
            if body.endswith(r.terminator):
                body = body[: len(body) - len(r.terminator)]
        try:
            text = body.decode(codec)
            parts = text.split(self.separator)
            sep_len = len(self.separator.encode(codec))
            raw_lens = [len(part.encode(codec)) for part in parts]
        except (UnicodeDecodeError, LookupError, ValueError):
            raise _fail("response.token", "receive.error.token") from None
        spans: list[tuple[int, int]] = []
        pos = 0
        for blen in raw_lens:
            spans.append((pos, pos + blen))
            pos += blen + sep_len
        self.shared.token_spans = spans
        return spans

    def _field_start(self, b: Field, marker_from: int, cursor: int, path: str) -> int:
        if b.offset is not None:
            return b.offset
        if b.after_marker is not None:
            idx = self.data.find(b.after_marker, marker_from)
            if idx < 0:
                raise _fail(path, "receive.error.marker")
            return idx + len(b.after_marker)
        return cursor

    def _field(
        self,
        b: Field,
        cursor: int,
        path: str,
        local: Mapping[str, expr.Value],
        marker_from: int,
    ) -> _Step:
        token_text: str | None = None
        size_int: int | None = None
        if b.token is not None:
            spans = self._tokens()
            if not 0 <= b.token < len(spans):
                raise _fail(path, "receive.error.token")
            start, end = spans[b.token]
            codec = _codec_name(self.settings, b)
            try:
                token_text = self._slice(self.data, start, end, path).decode(
                    ENCODINGS.get(codec, codec)
                )
            except (UnicodeDecodeError, LookupError, ValueError):
                raise _fail(path, "receive.error.token") from None
        else:
            start = self._field_start(b, marker_from, cursor, path)
            end, size_int = self._field_end(b, start, local, path)
        part = self._slice(self.data, start, end, path)
        raw_value = self._raw_field_value(b, part, token_text, size_int, path)
        self._check_field_rules(b, raw_value, path)
        published = self._publish(b, raw_value, path)
        next_cursor = (
            cursor
            if b.token is not None or b.offset is not None or b.after_marker is not None
            else end
        )
        next_marker = max(end, start) if b.after_marker is not None else None
        item = BlockValue(b.id, path, b.kind, start, end, published, part, b.unit, True)
        return _Step(
            next_cursor,
            (start, end),
            (item,),
            (Reading(b.id, part, published),),
            {b.id: published},
            next_marker=next_marker,
        )

    def _field_end(
        self, b: Field, start: int, local: Mapping[str, expr.Value], path: str
    ) -> tuple[int, int | None]:
        size_int: int | None = None
        if isinstance(b.size, Size):
            scope = {**self.params, **local, "frame": self.data}
            size_int = _int_value(
                _eval(b.size.expr, scope, self.shared.budget, path), 0, MAX_FRAME, path
            )
            w: int | None = size_int * (2 if b.representation == "hex_upper" else 1)
        elif b.size == "rest":
            return len(self.data), None
        else:
            w = width(b, self.code)
        if w is None:
            if b.offset is not None or b.after_marker is not None:
                raise _fail(path)
            return len(self.data), None
        return start + w, size_int

    def _raw_field_value(
        self,
        b: Field,
        part: bytes,
        token_text: str | None,
        size_int: int | None,
        path: str,
    ) -> expr.Value:
        if token_text is not None:
            return self._token_value(b, token_text, part, path)
        field = replace(b, size=size_int) if size_int is not None else b
        try:
            value = decode(field, part, self.order, self.settings.encoding or "ascii")
        except (ValueError, LookupError, ArithmeticError, struct.error):
            raise _fail(path) from None
        if b.text_parse is not None:
            text = value if isinstance(value, str) else self._bytes_text(b, value, part)
            return _parse_decimal(text, b.text_parse, path)
        return value

    def _token_value(self, b: Field, token_text: str, part: bytes, path: str) -> expr.Value:
        if b.text_parse is not None:
            return _parse_decimal(token_text, b.text_parse, path)
        if b.type == "bytes":
            return part
        return token_text

    @staticmethod
    def _bytes_text(b: Field, value: expr.Value, part: bytes) -> str:
        raw = value if isinstance(value, bytes) else part
        try:
            codec = ENCODINGS.get(b.encoding or "ascii", b.encoding or "ascii")
            return raw.decode(codec)
        except (LookupError, UnicodeDecodeError):
            raise _fail(b.id) from None

    def _check_field_rules(self, b: Field, value: expr.Value, path: str) -> None:
        if b.table is not None and value not in self.members.get(b.table, frozenset()):
            raise _fail(path, "frame.error.table")
        if b.value is not None and not _constant_matches(b.type, value, b.value):
            raise _fail(path, "receive.error.constant")
        if b.param is not None:
            if b.param not in self.params:
                raise _fail(path, "frame.error.parameter")
            if value != self.params[b.param]:
                raise _fail(path, "receive.error.constant")

    @staticmethod
    def _publish(b: Field, value: expr.Value, path: str) -> expr.Value:
        if b.scale is None and b.offset_value is None:
            return value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _fail(path)
        k = b.scale if b.scale is not None else 1
        bias = b.offset_value if b.offset_value is not None else 0
        try:
            published = value * k + bias
        except (ArithmeticError, TypeError, ValueError):
            raise _fail(path) from None
        if isinstance(published, float) and not math.isfinite(published):
            raise _fail(path)
        return published

    def _bits(self, b: Bits, cursor: int, path: str) -> _Step:
        n = width(b, self.code)
        if n is None:
            raise _fail(path, "receive.error.length")
        end = cursor + n
        part = self._slice(self.data, cursor, end, path)
        raw = _unrepresented(part, b.representation, path)
        try:
            word = int.from_bytes(raw, b.byte_order or self.order)
        except ValueError:
            raise _fail(path) from None
        items: list[BlockValue] = [BlockValue(b.id, path, b.kind, cursor, end, raw, part)]
        updates: dict[str, expr.Value] = {}
        components: list[tuple[str, int]] = []
        for f in b.fields:
            piece = (word >> f.offset) & ((1 << f.width) - 1)
            if f.table is not None and piece not in self.members.get(f.table, frozenset()):
                raise _fail(f"{path}.{f.id}", "frame.error.table")
            if f.value is not None and piece != f.value:
                raise _fail(f"{path}.{f.id}", "receive.error.constant")
            items.append(
                BlockValue(f.id, f"{path}.{f.id}", "bit", cursor, end, piece, part, field=True)
            )
            updates[f.id] = piece
            components.append((f.id, piece))
        return _Step(
            end,
            (cursor, end),
            tuple(items),
            (Reading(b.id, part, raw, tuple(components)),),
            updates,
        )


def has_free_position(blocks: Sequence[Block]) -> bool:
    for b in blocks:
        if isinstance(b, Field) and (
            b.offset is not None or b.after_marker is not None or b.token is not None
        ):
            return True
        if isinstance(b, Repeat) and has_free_position(b.blocks):
            return True
    return False
