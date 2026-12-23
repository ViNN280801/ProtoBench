"""Validate effective (merged) receive settings and compile the stuffing window."""

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from dataclasses import dataclass, field
from typing import Literal

from protobench.domain.frame.buffer import escape_scheme
from protobench.domain.frame.builder import checksum_algorithm
from protobench.domain.frame.escape import EscapeScheme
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
    Payload,
    Repeat,
    Size,
    default_escape_bounds,
)
from protobench.domain.model.protocol import Receive, Settings, Table
from protobench.domain.model.types import Invalid, bounded, reject, represent
from protobench.domain.resolve.resolver import ResolvedCommand
from protobench.domain.validation import Issue, issue

type Search = Callable[[bytes, float], bool]
type Compiler = Callable[[str, int], Search]

MAX_TIMEOUT_MS = 31622400000
MAX_PATTERN = 1024
DEFAULT_GAP_MS = 50
_MODES = ("none", "idle", "terminator", "start_end", "fixed", "length", "regex")


def _check(ok: bool, key: str) -> None:
    if not ok:
        raise Invalid(issue("receive.error.setting", "receive." + key))


def _number(n: int | None, high: int, low: int = 1) -> bool:
    return type(n) is int and low <= n <= high


def _marker(data: bytes | None, cap: int) -> bool:
    return type(data) is bytes and 0 < len(data) <= cap


def length_width(r: Receive) -> int:
    return (r.size or 0) if r.encoding in (None, "binary") else (r.width or 0)


def _length(r: Receive, cap: int) -> None:
    _check(type(r.size) is int and r.size in (1, 2, 4), "size")
    _check(r.encoding in (None, "binary", "hex_upper", "hex_lower", "decimal"), "encoding")
    _check(r.byte_order in (None, "little", "big"), "byte_order")
    _check(r.adjust is None or type(r.adjust) is int, "adjust")
    _check(_number(length_width(r), cap), "width")
    _check(_number(r.offset, cap - length_width(r), 0), "offset")


def _preamble(r: Receive, cap: int) -> bytes:
    sync = r.sync or b""
    start = (r.start or b"") if r.mode == "start_end" else b""
    if sync.startswith(start):
        return sync
    if start.startswith(sync):
        return start
    _check(len(sync) + len(start) <= cap, "sync")
    return sync + start


def _validate(r: Receive) -> None:
    _check(r.mode is None or r.mode in _MODES, "mode")
    cap = MAX_FRAME if r.max_frame is None else r.max_frame
    _check(_number(cap, MAX_FRAME), "max_frame")
    _check(r.sync is None or _marker(r.sync, cap), "sync")
    if r.mode in ("idle", "none", None) and (r.mode == "idle" or r.gap_ms is not None):
        _check(_number(r.gap_ms, MAX_TIMEOUT_MS), "gap_ms")
    if r.mode in ("terminator", "start_end"):
        _check(_marker(r.terminator, cap), "terminator")
    if r.mode == "start_end":
        _check(_marker(r.start, cap - len(r.terminator or b"")), "start")
    prefix = _preamble(r, cap)
    if r.mode == "start_end":
        _check(len(prefix) + len(r.terminator or b"") <= cap, "sync")
    if r.mode == "fixed":
        _check(_number(r.size, cap), "size")
    if r.mode == "length":
        _length(r, cap)
    if r.mode == "regex":
        _check(type(r.pattern) is str and 0 < len(r.pattern) <= MAX_PATTERN, "pattern")
        _check(_number(r.timeout_ms, MAX_TIMEOUT_MS), "timeout_ms")


def target(r: Receive, data: bytearray, order: Order) -> int:
    """Read a complete logical length field in O(width), with a bounded accumulator."""
    offset = r.offset or 0
    digits = data[offset : offset + length_width(r)]
    if r.encoding in (None, "binary"):
        value = int.from_bytes(digits, r.byte_order or order)
    else:
        alphabet = {
            "decimal": b"0123456789",
            "hex_lower": b"0123456789abcdef",
            "hex_upper": b"0123456789ABCDEF",
        }[r.encoding]
        value = 0
        for c in digits:
            digit = alphabet.find(c)
            value = value * len(alphabet) + digit
            if digit < 0 or value.bit_length() > 8 * (r.size or 0):
                raise Invalid(issue("receive.error.length", "receive"))
    total = value + (r.adjust or 0)
    if not offset + len(digits) <= total <= (r.max_frame or MAX_FRAME):
        raise Invalid(issue("receive.error.length", "receive"))
    return total


def _field_width(b: Field) -> int | None:
    if type(b.size) is int:
        return bounded(b.size, b.id, 1)
    if b.size is not None:
        return None
    if b.text_format:
        return b.text_format.width
    if b.type in ("f32", "f64") or (
        b.type[:1] in ("u", "i") and b.type[1:] in ("8", "16", "24", "32", "40", "48", "56", "64")
    ):
        return int(b.type[1:]) // 8
    return None


def width(b: Block, code: bytes | None) -> int | None:
    if isinstance(b, Length):
        return b.size if b.encoding == "binary" else b.width
    if isinstance(b, Checksum):
        return checksum_algorithm(b).size * (1 if b.form == "binary" else 2)
    n: int | None
    if isinstance(b, Const):
        n = len(b.data)
    elif isinstance(b, Code) and code is not None:
        n = len(code)
    elif isinstance(b, Field):
        n = _field_width(b)
    elif isinstance(b, Bits) and type(b.size) is int:
        n = b.size
    else:
        return None
    return None if n is None else n * (1 if b.representation == "binary" else 2)


@dataclass(frozen=True, slots=True)
class Window:
    scheme: EscapeScheme | None = None
    start: int = 0
    suffix: int = 0
    end: int | None = None

    def stop(self, total: int | None) -> int:
        if self.end is not None:
            return self.end
        return MAX_FRAME if total is None else total - self.suffix


def _span_size(blocks: tuple[Block, ...], code: bytes | None) -> int:
    size = 0
    for b in blocks:
        n = width(b, code)
        if n is None or b.optional:
            reject("escaping.range")
        size += bounded(n, b.id)
    return bounded(size, "escaping.range")


def _window(settings: Settings, blocks: tuple[Block, ...] | None, code: bytes | None) -> Window:
    e = settings.escaping
    if not e.enabled:
        return Window()
    scheme = escape_scheme(e)
    r = settings.receive
    if blocks is None:
        if r.mode in ("terminator", "start_end"):
            # Without layout blocks, the wire markers delimit the stuffed body.
            preamble = _preamble(r, r.max_frame or MAX_FRAME)
            return Window(scheme, len(preamble), len(r.terminator or b""))
        return Window(scheme)
    if e.range is None:
        lo, hi = default_escape_bounds(blocks)
    else:
        ids = {b.id: i for i, b in enumerate(blocks)}
        lo, hi = ids.get(e.range.start, -1), ids.get(e.range.end, -1) + 1
        if not 0 <= lo < hi:
            reject("escaping.range")
    prefix = _span_size(blocks[:lo], code)
    if r.mode in ("fixed", "length") and all(
        not b.optional and width(b, code) is not None for b in blocks[lo:hi]
    ):
        return Window(scheme, prefix, end=prefix + _span_size(blocks[lo:hi], code))
    suffix = _span_size(blocks[hi:], code)
    # A variable middle is safe only if the length itself lies in the known prefix
    # or the statically sized leading part of that middle.
    if r.mode == "length" and suffix:
        known = prefix
        for b in blocks[lo:hi]:
            n = width(b, code)
            if b.optional or n is None:
                break
            known += n
        if (r.offset or 0) + length_width(r) > known:
            reject("escaping.range")
    return Window(scheme, prefix, suffix)


def validate_receive(
    settings: Settings, blocks: tuple[Block, ...] | None = None, code: bytes | None = None
) -> tuple[Issue, ...]:
    """Check an effective configuration. Regex syntax requires the compiler at binding."""
    try:
        _validated_window(settings, blocks, code)
    except Invalid as exc:
        return (exc.problem,)
    return ()


def _validated_window(
    settings: Settings, blocks: tuple[Block, ...] | None, code: bytes | None
) -> Window:
    r = settings.receive
    _validate(r)
    _check(settings.byte_order in (None, "big", "little"), "byte_order")
    if r.mode == "fixed" and not settings.escaping.enabled:
        _check(len(r.sync or b"") <= (r.size or 0), "sync")
    return _window(settings, blocks, code)


def _bits(b: Bits) -> None:
    if type(b.size) is not int or b.byte_order not in (None, "big", "little"):
        reject(b.id)
    size = bounded(b.size, b.id, 1)
    occupied = 0
    seen: set[str] = set()
    for f in b.fields:
        offset = bounded(f.offset, f.id, 0, 8 * size - 1)
        count = bounded(f.width, f.id, 1, 8 * size - offset)
        mask = ((1 << count) - 1) << offset
        if f.id in seen or mask & occupied:
            reject(f.id)
        seen.add(f.id)
        occupied |= mask


def _valid_width(b: Block, code: bytes | None) -> int | None:
    if isinstance(b, Repeat):
        reject(b.id)
    if isinstance(b, (Length, Checksum)):
        if b.byte_order not in (None, "big", "little"):
            reject(b.id)
        if isinstance(b, Length):
            if b.size not in (1, 2, 4) or b.encoding not in (
                "binary",
                "decimal",
                "hex_upper",
                "hex_lower",
            ):
                reject(b.id)
        elif b.form not in ("binary", "hex_lower", "hex_upper"):
            reject(b.id)
    elif b.representation not in ("binary", "hex_upper"):
        reject(b.id)
    if isinstance(b, Bits):
        _bits(b)
    n = width(b, code)
    if n is None:
        if not (
            isinstance(b, Payload)
            or isinstance(b, Field)
            and not isinstance(b.size, Size)
            and b.type in ("bytes", "ascii", "text", "hex_text")
        ):
            reject(b.id)
        return None
    return bounded(n, b.id, 0 if isinstance(b, Const) else 1)


def _layout(blocks: tuple[Block, ...], code: bytes | None) -> tuple[int | None, ...]:
    ids = {b.id: i for i, b in enumerate(blocks)}
    if len(ids) != len(blocks) or len(ids) > MAX_FRAME:
        reject("response.layout")
    sizes = tuple(_valid_width(b, code) for b in blocks)
    if sizes.count(None) > 1 or None in sizes and any(b.optional for b in blocks):
        reject("response.layout")
    for i, b in enumerate(blocks):
        if b.optional and i + 1 < len(blocks) and not blocks[i + 1].optional:
            reject(b.id)
        if isinstance(b, Field) and b.size == "rest" and i + 1 < len(blocks):
            reject(b.id)
        if isinstance(b, (Length, Checksum)):
            lo, hi = ids.get(b.range.start, -1), ids.get(b.range.end, -1)
            if not 0 <= lo <= hi or isinstance(b, Checksum) and lo <= i <= hi:
                reject(b.id)
    return sizes


@dataclass(frozen=True, slots=True)
class Trailer:
    """Shift-And masks for the unstuffed bytes immediately before a marker.

    Constants must match, other fields have known widths but arbitrary bytes.
    Two sets of 16 nibble masks need 32 bits per trailer byte.
    """

    masks: tuple[int, ...]
    size: int

    def advance(self, matches: int, c: int, aligned: bool) -> int:
        # Bit i means a possible trailer through byte i ends here.
        return ((matches << 1) | aligned) & self.masks[c >> 4] & self.masks[16 + (c & 15)]


def _trailer(
    window: Window, end: bytes, blocks: tuple[Block, ...], widths: tuple[int | None, ...]
) -> Trailer | None:
    size = window.suffix - len(end)
    if size <= 0:
        return None
    masks = [bytearray((size + 7) // 8) for _ in range(32)]
    any_byte = bytearray((size + 7) // 8)
    pos = window.suffix
    for b, n in zip(reversed(blocks), reversed(widths), strict=True):
        assert n is not None  # _span_size checked the entire trailer.
        pos -= n
        if pos < size:
            data = represent(b.data, b.representation, b.id) if isinstance(b, Const) else None
            for i in range(pos, min(pos + n, size)):
                byte, bit = divmod(i, 8)
                if data is None:
                    any_byte[byte] |= 1 << bit
                else:
                    c = data[i - pos]
                    masks[c >> 4][byte] |= 1 << bit
                    masks[16 + (c & 15)][byte] |= 1 << bit
        if not pos:
            break
    wildcard = int.from_bytes(any_byte, "little")
    return Trailer(tuple(int.from_bytes(m, "little") | wildcard for m in masks), size)


@dataclass(frozen=True, slots=True)
class Marker:
    """One immutable KMP fallback table per marker, shared across all peers."""

    data: bytes
    back: tuple[int, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        table = [0] * len(self.data)
        for i in range(1, len(self.data)):
            table[i] = self.advance(table, table[i - 1], self.data[i])
        object.__setattr__(self, "back", tuple(table))

    def advance(self, table: Sequence[int], index: int, c: int) -> int:
        while index and self.data[index] != c:
            index = table[index - 1]
        return index + (self.data[index] == c)


@dataclass(frozen=True, slots=True)
class ReceivePlan:
    """Immutable, compiled for one command and channel. Create a fresh parser per attempt."""

    settings: Settings
    blocks: tuple[Block, ...] | None = None
    code: bytes | None = None
    match: Literal["next", "echo"] = "next"
    tables: tuple[Table, ...] = ()
    message: bool = False
    padded: bool = False
    compiler: Compiler | None = None
    framing_only: bool = False
    window: Window = field(init=False)
    prefix: Marker = field(init=False, repr=False)
    delimiter: Marker = field(init=False, repr=False)
    guard_escape: int | None = field(init=False, repr=False)
    trailer: Trailer | None = field(init=False, repr=False)
    search: Search | None = field(init=False, default=None)

    widths: tuple[int | None, ...] = field(init=False)
    fixed: int = field(init=False)
    members: Mapping[str, frozenset[int | str]] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        widths = (
            tuple(width(b, self.code) for b in self.blocks or ())
            if self.framing_only
            else _layout(self.blocks or (), self.code)
        )
        if (
            self.padded
            and not self.framing_only
            and (
                not self.message
                or None in widths
                or not any(isinstance(b, Length) for b in self.blocks or ())
            )
        ):
            reject("response.layout")
        object.__setattr__(self, "widths", widths)
        object.__setattr__(self, "fixed", bounded(sum(n or 0 for n in widths), "response.layout"))
        object.__setattr__(
            self, "members", MappingProxyType({t.id: frozenset(t.values) for t in self.tables})
        )

        r = self.settings.receive
        if self.blocks is None and self.settings.escaping.enabled and self.settings.escaping.range:
            reject("escaping.range")
        object.__setattr__(self, "window", _validated_window(self.settings, self.blocks, self.code))
        end = (r.terminator or b"") if r.mode in ("start_end", "terminator") else b""
        object.__setattr__(self, "prefix", Marker(_preamble(r, r.max_frame or MAX_FRAME)))
        object.__setattr__(self, "delimiter", Marker(end))
        scheme = self.window.scheme
        guard = None
        trailer = None
        if not self.framing_only and scheme and end and any(y == end[0] for _, y in scheme.table):
            guard = scheme.escape
            trailer = _trailer(self.window, end, self.blocks or (), widths)
        object.__setattr__(self, "guard_escape", guard)
        object.__setattr__(self, "trailer", trailer)
        if r.mode == "regex":
            if self.compiler is None:
                reject("receive.pattern")
            object.__setattr__(self, "search", self.compiler(r.pattern or "", r.timeout_ms or 0))
        if self.framing_only:
            return
        if self.match == "echo" and (
            not self.code or sum(isinstance(b, Code) for b in self.blocks or ()) != 1
        ):
            reject("response.match")
        if self.match not in ("echo", "next"):
            reject("response.match")

    @classmethod
    def for_command(
        cls,
        resolved: ResolvedCommand,
        *,
        match: Literal["echo", "next"] = "echo",
        message: bool = False,
        padded: bool = False,
        compiler: Compiler | None = None,
    ) -> "ReceivePlan":
        if resolved.issues:
            raise Invalid(resolved.issues[0])
        if resolved.response is None or resolved.alternatives:
            reject("response.layout")
        return cls(
            resolved.settings,
            resolved.response,
            resolved.command.code,
            match,
            resolved.protocol.tables,
            message,
            padded,
            compiler,
        )
