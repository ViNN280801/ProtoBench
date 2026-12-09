"""Byte stuffing: an escape byte followed by a substitute replaces every byte of the escaped
set. Presets with their sources:

- SLIP, RFC 1055: END C0 -> DB DC, ESC DB -> DB DD.
- HDLC-like (PPP), RFC 1662 4.2: flag 7E and control escape 7D are sent as 7D followed by the
  byte XOR 20. The control characters below 20 that the ACCM may add are a custom set.
- DLE doubling: DLE 10 is sent as 10 10; more bytes can be added as a custom set.
"""

from __future__ import annotations

from collections.abc import Buffer, Container, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from protobench.domain.checksums.base import Rejected, format_hex, is_int
from protobench.domain.validation import issue


@dataclass(frozen=True, slots=True)
class EscapeScheme:
    """``escape`` and the map from each escaped byte to the substitute sent after it.

    Invariants (checked by :func:`make_escape_scheme`): the escape byte is itself escaped, no
    two bytes share a substitute, so unescaping is unambiguous, and no substitute is an
    escaped byte except the escape byte standing for itself (DLE doubling), so no escaped
    byte reaches the wire alone."""

    escape: int
    table: tuple[tuple[int, int], ...]
    _out: tuple[bytes, ...] = field(init=False, repr=False, compare=False)
    _back: Mapping[int, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        originals = {o for o, _ in self.table}
        substitutes = {s for _, s in self.table}
        if (
            self.escape not in originals
            or len(substitutes) != len(self.table)
            or any(_escaped_substitute(o, s, self.escape, originals) for o, s in self.table)
        ):
            raise ValueError("escape scheme breaks its invariants: use make_escape_scheme")
        out = [bytes((b,)) for b in range(256)]
        for original, substitute in self.table:
            out[original] = bytes((self.escape, substitute))
        object.__setattr__(self, "_out", tuple(out))
        object.__setattr__(self, "_back", {s: o for o, s in self.table})

    @property
    def escaped(self) -> frozenset[int]:
        """The bytes that never go on the wire alone: each is sent as the escape byte and its
        substitute. A substitute is never one of them, except the escape byte standing for
        itself (DLE doubling: 10 is sent as 10 10)."""
        return frozenset(o for o, _ in self.table)

    def apply(self, data: Buffer) -> bytes:
        """``data`` with every escaped byte replaced by the escape byte and its substitute."""
        out = self._out
        return b"".join([out[b] for b in memoryview(data).cast("B")])

    def remove(self, data: Buffer) -> bytes | Rejected:
        """The bytes before :meth:`apply`; refused when an escape byte ends the data or is
        followed by a byte that is no substitute. Other bytes pass unchanged."""
        view = memoryview(data).cast("B")
        out = bytearray()
        i, n = 0, len(view)
        while i < n:
            byte = view[i]
            if byte != self.escape:
                out.append(byte)
                i += 1
                continue
            if i + 1 == n:
                return Rejected.of(issue("escape.error.dangling", "data", offset=i))
            original = self._back.get(view[i + 1])
            if original is None:
                return Rejected.of(
                    issue(
                        "escape.error.substitute",
                        "data",
                        offset=i + 1,
                        value=format_hex(view[i + 1]),
                    )
                )
            out.append(original)
            i += 2
        return bytes(out)


def _escaped_substitute(
    original: int, substitute: int, escape: int, escaped: Container[int]
) -> bool:
    """True when ``substitute`` would put an escaped byte on the wire: it is one of
    ``escaped`` and not the escape byte standing for itself."""
    return substitute in escaped and not original == substitute == escape


def make_escape_scheme(escape: int, table: Mapping[int, int]) -> EscapeScheme | Rejected:
    """A scheme from outside data, or why it is refused: bytes out of 0..255, the escape
    byte not in the escaped set, two bytes with one substitute, or a substitute that is an
    escaped byte (only the escape byte may stand for itself). A value that is no
    ``int`` (``True`` included) is refused first."""
    wrong = [
        issue("escape.error.type", path)
        for path, values in (("escape", (escape,)), ("table", (*table.keys(), *table.values())))
        for v in values
        if not is_int(v)
    ]
    if wrong:
        return Rejected(tuple(wrong))
    found = [
        issue("escape.error.byte", path, value=format_hex(v))
        for path, values in (("escape", (escape,)), ("table", (*table.keys(), *table.values())))
        for v in values
        if not 0 <= v <= 0xFF
    ]
    if 0 <= escape <= 0xFF and escape not in table:
        found.append(issue("escape.error.escape_not_escaped", "table", value=format_hex(escape)))
    if 0 <= escape <= 0xFF:
        found.extend(
            issue("escape.error.substitute_escaped", "table", value=format_hex(s))
            for o, s in sorted(table.items())
            if _escaped_substitute(o, s, escape, table)
        )
    if len(set(table.values())) != len(table):
        found.append(issue("escape.error.shared_substitute", "table"))
    if found:
        return Rejected(tuple(found))
    return EscapeScheme(escape, tuple(sorted(table.items())))


def xor_scheme(escape: int, escaped: Iterable[int], mask: int) -> EscapeScheme | Rejected:
    """A scheme whose substitute is the byte XOR ``mask`` (HDLC-like); ``escaped`` gets the
    escape byte added."""
    items = tuple(escaped)
    wrong = [
        issue("escape.error.type", path)
        for path, values in (("escape", (escape,)), ("escaped", items), ("mask", (mask,)))
        for v in values
        if not is_int(v)
    ]
    if wrong:
        return Rejected(tuple(wrong))
    if not 0 <= mask <= 0xFF:
        return Rejected.of(issue("escape.error.byte", "mask", value=format_hex(mask)))
    return make_escape_scheme(escape, {b: b ^ mask for b in {*items, escape}})


SLIP = EscapeScheme(0xDB, ((0xC0, 0xDC), (0xDB, 0xDD)))
"""RFC 1055."""

HDLC = EscapeScheme(0x7D, ((0x7D, 0x5D), (0x7E, 0x5E)))
"""RFC 1662 4.2, flag and control escape only."""

DLE = EscapeScheme(0x10, ((0x10, 0x10),))
"""DLE doubling."""

PRESETS: Mapping[str, EscapeScheme] = MappingProxyType({"SLIP": SLIP, "HDLC": HDLC, "DLE": DLE})
"""Escape presets by name."""
