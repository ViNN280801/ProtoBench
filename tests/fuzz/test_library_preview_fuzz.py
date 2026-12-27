"""Manifest pictures are optional, bounded and independent from protocol identity."""

from __future__ import annotations

import base64
import struct
import zlib

from hypothesis import given, strategies as st

from protobench.application.protocol_editor import LibraryEntry
from protobench.infrastructure.protocol_editor import _entry

_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(name: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def _read(value: object) -> bytes:
    entry = _entry(
        {
            "kind": "protocol",
            "id": "demo",
            "version": "1",
            "digest": "c" * 64,
            "path": "demo.json",
            "preview_png": value,
        }
    )
    assert entry == LibraryEntry("demo", "1", "c" * 64, "demo.json")
    return entry.preview_png


@given(
    st.one_of(
        st.none(),
        st.text(max_size=60),
        st.integers(),
        st.binary(max_size=800),
        st.lists(st.text(max_size=8), max_size=8),
    )
)
def test_optional_preview_metadata(value: object) -> None:
    result = _read(value)
    assert result == b""


@given(
    width=st.integers(0, 550),
    height=st.integers(0, 370),
    filter_id=st.integers(0, 8),
    suffix=st.binary(max_size=30),
    damaged=st.booleans(),
)
def test_bounded_png_scanlines(
    width: int, height: int, filter_id: int, suffix: bytes, damaged: bool
) -> None:
    head = _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    stream = zlib.compress((bytes([filter_id]) + bytes(4 * width)) * height)
    data = (stream[:-1] if damaged else stream) + suffix
    image = _SIGNATURE + head + _chunk(b"IDAT", data) + _chunk(b"IEND", b"")
    valid = 1 <= width <= 520 and 1 <= height <= 344 and filter_id <= 4 and data == stream
    assert _read(base64.b64encode(image).decode("ascii")) == (image if valid else b"")
