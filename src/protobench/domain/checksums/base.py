"""What every checksum offers the frame engine, and the typed refusal of the factories."""

from __future__ import annotations

from collections.abc import Buffer
from dataclasses import dataclass
from typing import Protocol

from protobench.domain.validation import Issue


class Checksum(Protocol):
    """A checksum over a byte range: a CRC of the catalogue, a custom CRC or a sum.

    ``compute`` is total: any bytes, empty included, give an integer of ``width`` bits. How
    the value is written into the frame (byte order, binary or ASCII hex) is the checksum
    block's business, not the algorithm's."""

    @property
    def name(self) -> str:
        """The catalogue name; empty for a custom CRC."""
        ...

    @property
    def width(self) -> int:
        """Bits of the result."""
        ...

    @property
    def size(self) -> int:
        """Bytes the result takes in a frame: ``ceil(width / 8)``."""
        ...

    def compute(self, data: Buffer) -> int:
        """The checksum of ``data``."""
        ...


@dataclass(frozen=True, slots=True)
class Rejected:
    """A refused request: at least one issue (message keys, never text)."""

    issues: tuple[Issue, ...]

    def __post_init__(self) -> None:
        if not self.issues:
            raise ValueError("a refusal needs at least one issue")

    @classmethod
    def of(cls, first: Issue, *more: Issue) -> Rejected:
        """A refusal of the given issues."""
        return cls((first, *more))


def as_bytes(data: Buffer) -> memoryview | bytes:
    """``data`` as a flat run of bytes: a byte view of a C-contiguous buffer, a copy of any
    other (a strided view such as ``view[::2]`` cannot be cast or read by ``binascii``)."""
    view = memoryview(data)
    if not view.c_contiguous:
        return view.tobytes()
    return view.cast("B")


def byte_size(width: int) -> int:
    """Bytes that hold ``width`` bits."""
    return (width + 7) // 8


def is_int(value: object) -> bool:
    """True for an ``int`` that is not a ``bool``: outside data may hold ``8.0``, ``None``,
    text or ``True``, and ``True`` is no width and no byte."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_flag(value: object) -> bool:
    """True for a ``bool``: ``1`` is no reflection flag."""
    return isinstance(value, bool)


HEX_DIGITS_SHOWN = 20
"""Hex digits of a value an issue shows before the rest is cut off."""


def format_hex(value: int) -> str:
    """A byte or register value as an issue shows it: ``0x1FF``, ``-0x1`` below zero. A
    refused value may be huge, so more than :data:`HEX_DIGITS_SHOWN` digits end in
    ``...``."""
    digits = f"{abs(value):X}"
    if len(digits) > HEX_DIGITS_SHOWN:
        digits = digits[:HEX_DIGITS_SHOWN] + "..."
    return f"{'-' if value < 0 else ''}0x{digits}"
