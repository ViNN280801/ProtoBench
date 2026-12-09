"""Parametric CRC in the Rocksoft (Williams) model, table driven, with stdlib fast paths.

Ross N. Williams, "A Painless Guide to CRC Error Detection Algorithms" (1993), section 15:
a CRC is ``width``, ``poly`` (normal form, top bit implied), ``init``, ``refin``, ``refout``
and ``xorout``. :func:`crc_algorithm` returns the checksum of a parameter set: a stdlib
routine when one computes exactly that CRC, else the byte-wise table engine. Both meet the
same :class:`~protobench.domain.checksums.base.Checksum` interface and give equal results.
"""

from __future__ import annotations

import binascii
from collections.abc import Buffer
from dataclasses import dataclass
from functools import lru_cache

from protobench.domain.checksums.base import (
    Rejected,
    as_bytes,
    byte_size,
    format_hex,
    is_flag,
    is_int,
)
from protobench.domain.validation import issue

MAX_CUSTOM_WIDTH = 64
"""Widest custom CRC (A17). The catalogue itself goes further (CRC-82/DARC)."""


def reflect(value: int, width: int) -> int:
    """``value`` with its lowest ``width`` bits in reverse order."""
    out = 0
    for _ in range(width):
        out = (out << 1) | (value & 1)
        value >>= 1
    return out


@dataclass(frozen=True, slots=True)
class CrcParams:
    """One CRC algorithm in the Williams model. Every value fits ``width`` bits.

    Built from outside data through :func:`make_crc_params`, which refuses bad values with
    issues; the constructor raises ``ValueError`` on a broken invariant (a programming
    error)."""

    width: int
    poly: int
    init: int
    refin: bool
    refout: bool
    xorout: int

    def __post_init__(self) -> None:
        if self.width < 1:
            raise ValueError(f"CRC width {self.width} is below 1")
        top = 1 << self.width
        for name in ("poly", "init", "xorout"):
            value: int = getattr(self, name)
            if not 0 <= value < top:
                raise ValueError(f"CRC {name} {value:#x} does not fit {self.width} bits")
        if self.poly & 1 == 0:
            raise ValueError(f"CRC poly {self.poly:#x} has no x^0 term")

    @property
    def mask(self) -> int:
        """All ``width`` bits set."""
        return (1 << self.width) - 1


def make_crc_params(
    width: int, poly: int, init: int, refin: bool, refout: bool, xorout: int
) -> CrcParams | Rejected:
    """Parameters of a custom CRC, or every reason they are refused (width 1..64, values in
    range, odd polynomial: a CRC polynomial always has the x^0 term). Values of the wrong
    type (a float, ``None``, text, ``True`` for a number, ``1`` for a flag) are refused
    first."""
    wrong = [
        issue("checksum.error.type", name)
        for name, ok in (
            ("width", is_int(width)),
            ("poly", is_int(poly)),
            ("init", is_int(init)),
            ("refin", is_flag(refin)),
            ("refout", is_flag(refout)),
            ("xorout", is_int(xorout)),
        )
        if not ok
    ]
    if wrong:
        return Rejected(tuple(wrong))
    if not 1 <= width <= MAX_CUSTOM_WIDTH:
        return Rejected.of(
            issue("checksum.error.width", "width", value=width, max=MAX_CUSTOM_WIDTH)
        )
    # The field argument is a message key: issues carry keys, never text.
    found = [
        issue("checksum.error.range", name, field=key, value=format_hex(value), width=width)
        for name, key, value in (
            ("poly", "checksum.field.poly", poly),
            ("init", "checksum.field.init", init),
            ("xorout", "checksum.field.xorout", xorout),
        )
        if not 0 <= value < 1 << width
    ]
    if 0 <= poly < 1 << width and poly & 1 == 0:
        found.append(issue("checksum.error.poly_even", "poly", value=format_hex(poly)))
    if found:
        return Rejected(tuple(found))
    return CrcParams(width, poly, init, refin, refout, xorout)


@lru_cache(maxsize=256)
def _table(params: CrcParams) -> tuple[tuple[int, ...], int]:
    """The 256-entry table of ``params`` and the left shift that widens a CRC narrower than
    8 bits to a byte (normal form only; reflected tables need none)."""
    if params.refin:
        rpoly = reflect(params.poly, params.width)
        table: list[int] = []
        for byte in range(256):
            reg = byte
            for _ in range(8):
                reg = (reg >> 1) ^ rpoly if reg & 1 else reg >> 1
            table.append(reg)
        return tuple(table), 0
    shift = max(0, 8 - params.width)
    width = params.width + shift
    top = 1 << (width - 1)
    mask = (1 << width) - 1
    poly = params.poly << shift
    table = []
    for byte in range(256):
        reg = byte << (width - 8)
        for _ in range(8):
            reg = ((reg << 1) ^ poly) & mask if reg & top else (reg << 1) & mask
        table.append(reg)
    return tuple(table), shift


def table_crc(params: CrcParams, data: Buffer) -> int:
    """The CRC of ``data`` by the byte-wise table engine (any width)."""
    table, shift = _table(params)
    view = as_bytes(data)
    if params.refin:
        reg = reflect(params.init, params.width)
        for byte in view:
            reg = (reg >> 8) ^ table[(reg ^ byte) & 0xFF]
        if not params.refout:
            reg = reflect(reg, params.width)
    else:
        width = params.width + shift
        mask = (1 << width) - 1
        down = width - 8
        reg = params.init << shift
        for byte in view:
            reg = ((reg << 8) & mask) ^ table[((reg >> down) ^ byte) & 0xFF]
        reg >>= shift
        if params.refout:
            reg = reflect(reg, params.width)
    return reg ^ params.xorout


@dataclass(frozen=True, slots=True)
class Crc:
    """A CRC as a :class:`~protobench.domain.checksums.base.Checksum`: the table engine."""

    name: str
    params: CrcParams

    @property
    def width(self) -> int:
        """Bits of the result."""
        return self.params.width

    @property
    def size(self) -> int:
        """Bytes the result takes in a frame."""
        return byte_size(self.params.width)

    def compute(self, data: Buffer) -> int:
        """The CRC of ``data``."""
        return table_crc(self.params, data)


@dataclass(frozen=True, slots=True)
class CrcHqx(Crc):
    """Width 16, poly 1021, normal form in and out (XMODEM, IBM-3740, GENIBUS and kin):
    ``binascii.crc_hqx`` with ``init`` as its start value."""

    def compute(self, data: Buffer) -> int:
        """The CRC of ``data``."""
        return binascii.crc_hqx(as_bytes(data), self.params.init) ^ self.params.xorout


@dataclass(frozen=True, slots=True)
class Crc32Reflected(Crc):
    """Width 32, poly 04C11DB7, reflected in and out (ISO-HDLC, JAMCRC): ``binascii.crc32``,
    which keeps its register reflected and inverts its start value and its result."""

    def compute(self, data: Buffer) -> int:
        """The CRC of ``data``."""
        start = reflect(self.params.init, 32) ^ 0xFFFFFFFF
        return binascii.crc32(as_bytes(data), start) ^ 0xFFFFFFFF ^ self.params.xorout


def crc_algorithm(params: CrcParams, name: str = "") -> Crc:
    """The checksum computing ``params``: a stdlib fast path when one fits, else the table
    engine. ``name`` is the catalogue name, empty for a custom CRC."""
    if params.width == 16 and params.poly == 0x1021 and not params.refin and not params.refout:
        return CrcHqx(name, params)
    if params.width == 32 and params.poly == 0x04C11DB7 and params.refin and params.refout:
        return Crc32Reflected(name, params)
    return Crc(name, params)
