"""Slow reference implementations for the checksum tests: one bit at a time, written from the
definitions and sharing no code with ``protobench.domain.checksums``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

CATALOGUE_FILE = Path(__file__).resolve().parent / "data" / "crc_catalogue.txt"


def reflect_bits(value: int, width: int) -> int:
    """Bit ``i`` of ``value`` moved to bit ``width - 1 - i``."""
    return sum(1 << (width - 1 - i) for i in range(width) if value >> i & 1)


def crc_bitwise(
    width: int, poly: int, init: int, refin: bool, refout: bool, xorout: int, data: bytes
) -> int:
    """Williams model, one message bit per step, any width."""
    mask = (1 << width) - 1
    reg = init
    for byte in data:
        if refin:
            byte = reflect_bits(byte, 8)
        for i in range(7, -1, -1):
            feedback = (reg >> (width - 1) & 1) ^ (byte >> i & 1)
            reg = reg << 1 & mask
            if feedback:
                reg ^= poly
    if refout:
        reg = reflect_bits(reg, width)
    return reg ^ xorout


def internet_reference(data: bytes) -> int:
    """RFC 1071 section 4.1 (the C routine), word by word with end-around carry."""
    if len(data) % 2:
        data += b"\x00"
    total = 0
    for i in range(0, len(data), 2):
        total += data[i] << 8 | data[i + 1]
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def fletcher16_reference(data: bytes) -> int:
    """Fletcher-16 as the Wikipedia article's straightforward routine."""
    s1 = s2 = 0
    for byte in data:
        s1 = (s1 + byte) % 255
        s2 = (s2 + s1) % 255
    return s2 * 256 + s1


def adler32_reference(data: bytes) -> int:
    """RFC 1950 section 9 sample code."""
    a, b = 1, 0
    for byte in data:
        a = (a + byte) % 65521
        b = (b + a) % 65521
    return b * 65536 + a


@dataclass(frozen=True)
class CatalogueLine:
    """One parameter line of the catalogue text."""

    name: str
    width: int
    poly: int
    init: int
    refin: bool
    refout: bool
    xorout: int
    check: int
    residue: int


def catalogue_lines() -> list[CatalogueLine]:
    """Parse ``tests/data/crc_catalogue.txt`` (the catalogue's own notation)."""
    out: list[CatalogueLine] = []
    for line in CATALOGUE_FILE.read_text("utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        f = dict(re.findall(r'(\w+)=("[^"]*"|\S+)', line))
        out.append(
            CatalogueLine(
                f["name"].strip('"'),
                int(f["width"]),
                int(f["poly"], 16),
                int(f["init"], 16),
                f["refin"] == "true",
                f["refout"] == "true",
                int(f["xorout"], 16),
                int(f["check"], 16),
                int(f["residue"], 16),
            )
        )
    return out
