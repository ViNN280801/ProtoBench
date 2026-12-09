"""Input transforms applied to the covered bytes before a checksum is computed."""

from __future__ import annotations

from collections.abc import Buffer

from protobench.domain.checksums.base import Rejected, is_int
from protobench.domain.validation import issue


def reverse_words(data: Buffer, word_size: int = 4) -> bytes | Rejected:
    """``data`` with the byte order of every ``word_size``-byte word reversed.

    A CRC engine that reads 32-bit little-endian words (the STM32 hardware CRC, for one)
    computes the CRC of the bytes in this order. The length must be a multiple of
    ``word_size``: a partial word has no defined order."""
    if not is_int(word_size):
        return Rejected.of(issue("checksum.error.type", "word_size"))
    raw = bytes(memoryview(data).cast("B"))
    if word_size < 1:
        return Rejected.of(issue("checksum.error.word_size", "word_size", value=word_size))
    if len(raw) % word_size:
        return Rejected.of(
            issue("checksum.error.word_length", "data", length=len(raw), word_size=word_size)
        )
    out = bytearray(len(raw))
    for start in range(0, len(raw), word_size):
        out[start : start + word_size] = raw[start : start + word_size][::-1]
    return bytes(out)
