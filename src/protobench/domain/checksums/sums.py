"""Sums and the other checksums that are not CRCs.

Sources: SUM8 / SUM16 are the modular sums of the bytes; XOR is the block check character
(the XOR of the bytes); LRC is the two's complement of SUM8 (Modbus over serial line V1.02,
6.2.1, the same value as the Intel HEX record checksum); RFC1071 is the Internet checksum
(16-bit one's complement of the one's complement sum of big-endian words, an odd byte padded
with zero); FLETCHER-16 is Fletcher's checksum with modulo 255 sums (Fletcher, IEEE Trans.
Commun. 30 (1), 1982); ADLER-32 is RFC 1950 section 8.2.
"""

from __future__ import annotations

import zlib
from collections.abc import Buffer, Callable
from dataclasses import dataclass
from functools import reduce

from protobench.domain.checksums.base import as_bytes, byte_size


def sum8(data: Buffer) -> int:
    """Sum of the bytes modulo 256."""
    return sum(as_bytes(data)) & 0xFF


def sum16(data: Buffer) -> int:
    """Sum of the bytes modulo 65536."""
    return sum(as_bytes(data)) & 0xFFFF


def xor8(data: Buffer) -> int:
    """XOR of the bytes."""
    return reduce(int.__xor__, as_bytes(data), 0)


def lrc8(data: Buffer) -> int:
    """Two's complement of the byte sum modulo 256: the bytes and the LRC sum to zero.

    The checksum some documents call "two's complement" (of SUM8) is this LRC."""
    return -sum(as_bytes(data)) & 0xFF


def rfc1071(data: Buffer) -> int:
    """RFC 1071: one's complement of the one's complement sum of big-endian 16-bit words."""
    view = as_bytes(data)
    # An unpaired final byte is the high octet of a word with a zero low octet.
    total = (sum(view[0::2]) << 8) + sum(view[1::2])
    while total > 0xFFFF:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def fletcher16(data: Buffer) -> int:
    """Fletcher-16: two sums modulo 255, the second of the first; ``second << 8 | first``."""
    first = second = 0
    for byte in as_bytes(data):
        first = (first + byte) % 255
        second = (second + first) % 255
    return second << 8 | first


def adler32(data: Buffer) -> int:
    """Adler-32 (RFC 1950)."""
    return zlib.adler32(as_bytes(data))


@dataclass(frozen=True, slots=True)
class Sum:
    """A checksum that is not a CRC, as a :class:`~protobench.domain.checksums.base.Checksum`."""

    name: str
    width: int
    function: Callable[[Buffer], int]

    @property
    def size(self) -> int:
        """Bytes the result takes in a frame."""
        return byte_size(self.width)

    def compute(self, data: Buffer) -> int:
        """The checksum of ``data``."""
        return self.function(data)


SUMS: tuple[Sum, ...] = (
    Sum("SUM8", 8, sum8),
    Sum("SUM16", 16, sum16),
    Sum("XOR", 8, xor8),
    Sum("LRC", 8, lrc8),
    Sum("RFC1071", 16, rfc1071),
    Sum("FLETCHER-16", 16, fletcher16),
    Sum("ADLER-32", 32, adler32),
)
"""Every sum by name, in the order a picker lists them."""
