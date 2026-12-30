"""Compile display predicates once for a live exchange or an opened trace."""

from __future__ import annotations

import codecs
from collections.abc import Callable
from dataclasses import dataclass
from string import hexdigits

from protobench_observation.exchange import Record, display_bytes
from protobench_observation.observation import Source
from protobench_core import ChannelKind

MAX_QUERY = 4096
MAX_MASK_BYTES = 256
MAX_RULES = 64
_TEXT_CHUNK = 64 * 1024


class FilterError(ValueError):
    """One-based character position in the original, unmodified query."""

    def __init__(self, position: int = 1) -> None:
        self.position = position
        super().__init__(position)


def transfer_size(source: Source, row: Record) -> int | None:
    """USBPcap can report a transfer length without retaining its contents."""
    if source.origin != "USBPcap" or source.coverage != "metadata" or row.direction == "event":
        return len(row.raw)
    # A trace may supply arbitrary strings. Only accept USBPcap's unsigned 32-bit length.
    value = dict(row.args).get("length", "")
    if len(value) <= 10 and value.isascii() and value.isdecimal():
        size = int(value)
        if size <= 0xFFFFFFFF:
            return size
    return None


type Predicate = Callable[[Source, Record], bool]
type _Search = Callable[[bytes], bool]
_FIELDS: dict[str, Callable[[Source, Record], str]] = {
    "name": lambda s, r: s.name,
    "manufacturer": lambda s, r: s.manufacturer,
    "model": lambda s, r: s.model,
    "vid": lambda s, r: s.vid,
    "pid": lambda s, r: s.pid,
    "serial": lambda s, r: s.serial,
    "address": lambda s, r: s.address,
    "protocol": lambda s, r: s.protocol,
    "command": lambda s, r: r.command_id or "",
    "delta": lambda s, r: f"{r.delta / 1_000_000:.3f}",
    "length": lambda s, r: str(n) if (n := transfer_size(s, r)) is not None else "",
    "direction": lambda s, r: r.direction,
    "channel": lambda s, r: (
        "TCP" if s.origin == "pcapng" and s.protocol == "TCP" else r.channel.value
    ),
    "event": lambda s, r: r.problem or r.event or ("error" if r.error else ""),
    "peer": lambda s, r: r.peer,
    "local": lambda s, r: r.local,
    "tx_ref": lambda s, r: "" if r.tx_ref is None else str(r.tx_ref),
    "data": lambda s, r: display_bytes(r.raw, "hex"),
}
FIELDS = tuple(_FIELDS)


def field_value(field: str, source: Source, record: Record) -> str:
    """Canonical cell value, independent of translations and visual elision."""
    if field not in _FIELDS:
        raise FilterError()
    return _FIELDS[field](source, record)


@dataclass(frozen=True, slots=True)
class Rule:
    field: str
    value: str
    exclude: bool = False


def _compile_rules(rules: tuple[Rule, ...]) -> Predicate:
    """Any allowed value per field, with exclusions taking precedence."""
    if len(rules) > MAX_RULES:
        raise FilterError()
    groups: dict[str, tuple[set[str], set[str]]] = {}
    for rule in rules:
        if rule.field not in _FIELDS:
            raise FilterError()
        allowed, denied = groups.setdefault(rule.field, (set(), set()))
        (denied if rule.exclude else allowed).add(rule.value)

    def matches(source: Source, record: Record) -> bool:
        for field, (allowed, denied) in groups.items():
            value = field_value(field, source, record)
            if value in denied or (allowed and value not in allowed):
                return False
        return True

    return matches


def _contains_field(query: str, source: Source, row: Record) -> bool:
    if any(query in field_value(key, source, row).casefold() for key in FIELDS if key != "data"):
        return True
    if any(query in f"{key} {value}".casefold() for key, value in row.args):
        return True
    for frame in row.frames:
        if query in (frame.command_id or "").casefold():
            return True
    groups = (frame.decoded for frame in row.frames) if row.frames else iter((row.decoded,))
    return any(
        query in f"{v.id} {v.path} {str(v.value)} {v.unit or ''}".casefold()
        for values in groups
        for v in values
    )


def _text_search(query: str) -> _Search:
    needle = query.casefold()
    overlap = len(needle) - 1

    def matches(raw: bytes) -> bool:
        # Surrogate escapes keep invalid bytes from joining unrelated text fragments.
        if len(raw) <= _TEXT_CHUNK:
            return needle in raw.decode("utf-8", "surrogateescape").casefold()
        decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")
        tail = ""
        for offset in range(0, len(raw), _TEXT_CHUNK):
            end = offset + _TEXT_CHUNK
            part = tail + decoder.decode(raw[offset:end], final=end >= len(raw)).casefold()
            if needle in part:
                return True
            tail = part[-overlap:] if overlap else ""
        return False

    return matches


def _longest_literal(pattern: str) -> tuple[bytes, int]:
    """Return the longest run of whole known bytes and the offset of its last byte."""
    start = stop = length = 0
    for end in range(2, len(pattern) + 1, 2):
        if "?" in pattern[end - 2 : end]:
            start = end
        elif end - start > length:
            stop, length = end, end - start
    return bytes.fromhex(pattern[stop - length : stop]), stop // 2 - 1


def _masked_search(pattern: str) -> _Search:
    """Shift-And with one bit per byte and a fixed maximum state width."""
    size = len(pattern) // 2
    if pattern.count("?") == len(pattern):
        return lambda raw: len(raw) >= size
    high, low = [0] * 17, [0] * 17
    for i, c in enumerate(pattern):
        masks = low if i % 2 else high
        masks[16 if c == "?" else int(c, 16)] |= 1 << (i // 2)
    masks_by_byte = tuple((high[b >> 4] | high[16]) & (low[b & 15] | low[16]) for b in range(256))
    complete = 1 << (size - 1)
    literal, last = _longest_literal(pattern)
    expected = literal[-1] if literal else None

    def matches(raw: bytes) -> bool:
        if len(raw) < size:
            return False
        # Skip the extra search for likely matches at offset zero. Otherwise a
        # missing literal rules out every offset without iterating in Python.
        if expected is not None and raw[last] != expected and raw.find(literal) < 0:
            return False
        state = 0
        for byte in raw:
            state = ((state << 1) | 1) & masks_by_byte[byte]
            if state & complete:
                return True
        return False

    return matches


def _hex_search(query: str) -> _Search | None:
    digits: list[str] = []
    positions: list[int] = []
    for position, c in enumerate(query, 1):
        if c.isspace() and len(digits) % 2 == 0:
            continue
        if c not in hexdigits and c != "?":
            raise FilterError(position)
        digits.append(c)
        positions.append(position)
    if not digits:
        return None
    if len(digits) % 2:
        raise FilterError(positions[-1])
    pattern = "".join(digits)
    if "?" not in pattern:
        needle = bytes.fromhex(pattern)
        return lambda raw: needle in raw
    if len(pattern) > 2 * MAX_MASK_BYTES:
        raise FilterError(positions[2 * MAX_MASK_BYTES])
    return _masked_search(pattern)


@dataclass(frozen=True, slots=True)
class Filters:
    query: str = ""
    mode: str = "text"
    direction: str = ""
    manufacturer: str = ""
    channel: str = ""
    after_ns: int | None = None
    before_ns: int | None = None
    min_bytes: int | None = None
    max_bytes: int | None = None
    errors_only: bool = False
    rules: tuple[Rule, ...] = ()

    def _validate(self) -> None:
        if self.mode not in ("text", "hex", "fields") or self.direction not in (
            "",
            "rx",
            "tx",
            "event",
        ):
            raise FilterError()
        if self.channel and self.channel not in ChannelKind:
            raise FilterError()
        if len(self.query) > MAX_QUERY:
            raise FilterError(MAX_QUERY + 1)
        if self.after_ns is not None and self.before_ns is not None:
            if self.after_ns > self.before_ns:
                raise FilterError()
        minimum = self.min_bytes or 0
        if minimum < 0 or (self.max_bytes is not None and self.max_bytes < minimum):
            raise FilterError()

    def _matches_record(self, source: Source, record: Record) -> bool:
        if self.min_bytes is not None or self.max_bytes is not None:
            size = transfer_size(source, record)
            if size is None or size < (self.min_bytes or 0):
                return False
            if self.max_bytes is not None and size > self.max_bytes:
                return False
        return (
            (not self.direction or self.direction == record.direction)
            and (self.after_ns is None or record.wall_ns >= self.after_ns)
            and (self.before_ns is None or record.wall_ns <= self.before_ns)
            and (
                not self.errors_only
                or record.error
                or bool(record.problem)
                or any(frame.problem for frame in record.frames)
            )
        )

    def compile(self) -> Predicate:
        """Validate all input before the caller replaces its last valid predicate."""
        self._validate()
        groups = _compile_rules(self.rules)
        manufacturer = self.manufacturer.strip().casefold()
        search: _Search | None = None
        field_query = self.query.casefold() if self.mode == "fields" else ""
        if self.query and not field_query:
            search = _hex_search(self.query) if self.mode == "hex" else _text_search(self.query)

        def matches(source: Source, record: Record) -> bool:
            if manufacturer == "?":
                if source.manufacturer.strip():
                    return False
            elif manufacturer and manufacturer not in source.manufacturer.casefold():
                return False
            return (
                self._matches_record(source, record)
                and (not self.channel or self.channel == field_value("channel", source, record))
                and (not self.rules or groups(source, record))
                and (not field_query or _contains_field(field_query, source, record))
                and (search is None or search(record.raw))
            )

        return matches
