"""Optional preview data must never become part of the protocol document."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import struct
import zlib

import pytest

from protobench import lazy
from protobench.application.protocol_editor import Draft, LibraryEntry, Row
from protobench.infrastructure.protocol_editor import EditorFiles

_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(name: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def _png(
    width: int = 1,
    height: int = 1,
    *,
    pixels: bytes | None = None,
    extra: bytes = b"",
    level: int = -1,
    kind: int = 6,
) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, kind, 0, 0, 0)
    if pixels is None:
        pixels = bytes((1 + 4 * width) * height)
    return (
        _SIGNATURE
        + _chunk(b"IHDR", header)
        + extra
        + _chunk(b"IDAT", zlib.compress(pixels, level))
        + _chunk(b"IEND", b"")
    )


def _manifest(root: Path, entry: LibraryEntry, **extra: object) -> None:
    item = {
        "kind": "protocol",
        "id": entry.key,
        "version": entry.version,
        "path": entry.relative,
        "digest": entry.digest,
        "future": {"v": 1},
        **extra,
    }
    (root / "manifest.json").write_text(json.dumps({"entries": [item]}), encoding="utf-8")


def _encoded(png: bytes) -> str:
    return base64.b64encode(png).decode("ascii")


def test_preview_is_optional_and_does_not_change_identity_or_copies(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    draft = Draft.new("Demo", "0.1.0.0").change(Row(), "protocol.version", "v1")
    doc = files.codec.validate(draft.tree())
    expected = LibraryEntry(draft.record(Row())["protocol"]["id"], "v1", doc.digest, "demo.json")
    (root / expected.relative).write_bytes(files.codec.encode(doc))
    _manifest(root, expected)
    (plain,) = files.entries()
    assert plain == expected and plain.preview_png == b""
    image = _png(520, 344, extra=_chunk(b"bKGD", bytes(6)))
    _manifest(root, expected, preview_png=_encoded(image))
    (decorated,) = files.entries()
    assert decorated.preview_png == image
    assert decorated == plain and repr(decorated) == repr(plain)
    assert files.read_entry(plain).digest == doc.digest
    copied = files.copy(decorated)
    assert "preview_png" not in copied.tree()
    assert copied.tree()["x-library"]["digest"] == doc.digest
    target = tmp_path / "user.json"
    files.save(copied, target, None)
    assert b"preview_png" not in target.read_bytes()
    _manifest(root, expected, preview_png="invalid")
    assert files.entries()[0].preview_png == b""
    assert files.read_entry(decorated).digest == doc.digest
    assert files.copy(decorated).tree()["x-library"]["digest"] == doc.digest


def test_preview_size_limit(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    entry = LibraryEntry("demo", "v1", "d" * 64, "demo.json")
    image = _png(96, 170, extra=_chunk(b"bKGD", bytes(6)), level=0)
    assert len(image) == 65536
    _manifest(tmp_path, entry, preview_png=_encoded(image))
    assert files.entries()[0].preview_png == image
    # The next byte fits in the same base64 length, so both limits matter.
    too_large = _png(104, 157, level=0)
    assert len(too_large) == 65537
    for oversized in (too_large, image + bytes(4096)):
        _manifest(tmp_path, entry, preview_png=_encoded(oversized))
        assert files.entries()[0].preview_png == b""


@pytest.mark.parametrize(
    "metadata",
    [
        "",
        1,
        [],
        {"unknown": 1},
        "*",
        "not a PNG",
        "data:image/png;base64," + _encoded(_png()),
        _encoded(b"<svg/>"),
        _encoded(_png()) + "\n",
        _encoded(_png()[:-2]),
        _encoded(_png() + b"x"),
        _encoded(_png(0, 1)),
        _encoded(_png(1, 0)),
        _encoded(_png(521, 1)),
        _encoded(_png(1, 345)),
        _encoded(_png(kind=5)),
        _encoded(_png(kind=3, pixels=bytes(2))),
        _encoded(_png(kind=3, pixels=bytes(2), extra=_chunk(b"PLTE", bytes(769)))),
        _encoded(
            _png(
                kind=3, pixels=bytes(2), extra=_chunk(b"PLTE", bytes(3)) + _chunk(b"tRNS", bytes(2))
            )
        ),
        _encoded(_png()[:33] + b"\xff" * 4 + b"IDAT" + bytes(8)),
        _encoded(
            _png()[:33]
            + _chunk(b"IDAT", zlib.compress(bytes(5)))
            + _chunk(b"pHYs", bytes(9))
            + _chunk(b"IEND", b"")
        ),
        _encoded(_png(pixels=bytes(4))),
        _encoded(_png(pixels=bytes(6))),
        _encoded(_png(pixels=b"\x05" + bytes(4))),
        _encoded(_png(pixels=bytes(1 << 20))),
        _encoded(_png(extra=_chunk(b"iCCP", b"metadata"))),
        _encoded(_png(extra=_chunk(b"acTL", bytes(8)))),
        _encoded(_png(extra=_chunk(b"IHDR", bytes(13)))),
        _encoded(_png()[:-1] + b"\x00"),
        _encoded(_png()[:33] + _chunk(b"IDAT", b"x") + _chunk(b"IEND", b"")),
    ],
    ids=lambda value: None if not isinstance(value, str) else f"text-{len(value)}",
)
def test_bad_preview_does_not_break_manifest(tmp_path: Path, metadata: object) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    entry = LibraryEntry("demo", "v1", "c" * 64, "demo.json")
    _manifest(tmp_path, entry, preview_png=metadata)
    (item,) = files.entries()
    assert item == entry and not item.preview_png


@pytest.mark.parametrize(
    "kind,channels,extra",
    [
        (0, 1, _chunk(b"tRNS", bytes(2))),
        (2, 3, _chunk(b"pHYs", bytes(9))),
        (3, 1, _chunk(b"PLTE", bytes(3)) + _chunk(b"tRNS", b"\xff")),
        (4, 2, b""),
    ],
)
def test_static_png_modes(tmp_path: Path, kind: int, channels: int, extra: bytes) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path)
    image = _png(kind=kind, pixels=bytes(1 + channels), extra=extra)
    entry = LibraryEntry("demo", "v1", "c" * 64, "demo.json")
    _manifest(tmp_path, entry, preview_png=_encoded(image))
    assert files.entries()[0].preview_png == image
