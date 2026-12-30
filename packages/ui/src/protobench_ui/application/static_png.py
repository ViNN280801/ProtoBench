"""Bounded static raster validation for embedded device illustrations and photos."""

import struct
import zlib
from collections.abc import Sequence

_PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _image_stream(raw: bytes, color: int, depth: int) -> bytearray:
    """Check the chunk boundaries and CRCs. Permit only static raster data."""
    cursor = 8
    stream = bytearray()
    # Consume each permitted metadata chunk once. No text, embedded profiles or animation.
    sizes: dict[bytes, Sequence[int]] = {b"IHDR": (13,), b"pHYs": (9,)}
    if color == 3:
        sizes[b"PLTE"] = range(3, 3 * (1 << depth) + 1, 3)
    else:
        sizes[b"bKGD"] = (2 if color in (0, 4) else 6,)
        if color in (0, 2):
            sizes[b"tRNS"] = sizes[b"bKGD"]
    while cursor + 12 <= len(raw):
        size, tag = struct.unpack_from(">I4s", raw, cursor)
        end = cursor + 8 + size
        if end + 4 > len(raw) or zlib.crc32(raw[cursor + 4 : end]) != int.from_bytes(
            raw[end : end + 4]
        ):
            break
        if tag == b"IDAT":
            if b"PLTE" in sizes:
                break
            stream.extend(raw[cursor + 8 : end])
        elif tag == b"IEND" and not size and end + 4 == len(raw):
            return stream
        elif stream or size not in sizes.pop(tag, ()):
            break
        elif tag == b"PLTE":
            sizes[b"bKGD"] = (1,)
            sizes[b"tRNS"] = range(1, size // 3 + 1)
        cursor = end + 4
    raise ValueError


def valid_png(raw: bytes, *, max_bytes: int, max_width: int, max_height: int) -> bool:
    """Bound the decoded row size as well as the input, before any GUI image load."""
    if not 45 <= len(raw) <= max_bytes or not raw.startswith(_PNG_HEADER):
        return False
    width, height, depth, color, compression, filtering, interlace = struct.unpack_from(
        ">IIBBBBB", raw, 16
    )
    if not (1 <= width <= max_width and 1 <= height <= max_height):
        return False
    if compression or filtering or interlace:
        return False
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if not channels or depth not in (1, 2, 4, 8, 16):
        return False
    if (color == 3 and depth == 16) or (color not in (0, 3) and depth < 8):
        return False
    stride = 1 + (width * depth * channels + 7) // 8
    expected = stride * height
    inflater = zlib.decompressobj()
    try:
        pixels = inflater.decompress(_image_stream(raw, color, depth), expected + 1)
    except (ValueError, zlib.error):
        return False
    return (
        len(pixels) == expected
        and inflater.eof
        and not inflater.unused_data
        and all(method <= 4 for method in pixels[::stride])
    )
