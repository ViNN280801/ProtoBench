"""Portable photos follow the profile through edits, exports and recovery."""

from __future__ import annotations

import base64
import json
import struct
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from protobench.application.connection_profiles import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_SIDE,
    MAX_PHOTO_FILE_BYTES,
    ChannelDraft,
    ConnectionProfile,
    ImportIssue,
    ProfileConflict,
)
from protobench.domain.network import TcpSettings
from protobench.infrastructure.connection_files import ConnectionFiles
from protobench.infrastructure.connection_json import decode_profile, encode_profile, schema_text

_VERSION = "0.1.0.0"
_PROFILE = ConnectionProfile("Meter", ChannelDraft(TcpSettings()))


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _png(width: int = 2, height: int = 3, metadata: bytes = b"") -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    rows = bytes(1 + 4 * width) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + metadata
        + _chunk(b"IDAT", zlib.compress(rows, 0))
        + _chunk(b"IEND", b"")
    )


def test_portable_photo_and_legacy_profile() -> None:
    from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

    legacy = encode_profile(_PROFILE, _VERSION)
    assert b"image_png" not in legacy and decode_profile(legacy) == (_PROFILE, False)
    photo = _png(MAX_IMAGE_SIDE, MAX_IMAGE_SIDE, _chunk(b"pHYs", bytes(9)))
    profile = replace(_PROFILE, image_png=photo, extras='{"extra":"kept"}')
    encoded = encode_profile(profile, _VERSION)
    tree = json.loads(encoded)
    Draft202012Validator(json.loads(schema_text("profile"))).validate(tree)
    assert tree["image_png"] == base64.b64encode(photo).decode("ascii")
    assert decode_profile(encoded) == (profile, False)
    assert "image_png" not in json.loads(encode_profile(replace(profile, image_png=None), _VERSION))


def test_photo_edit_export_and_rollback(tmp_path: Path) -> None:
    store = ConnectionFiles(tmp_path / "profiles", _VERSION)
    path = store.new_path()
    profile = replace(_PROFILE, image_png=_png())
    store.change(path, None, profile)
    assert store.list_profiles()[0][0].profile == profile
    edited = replace(profile, image_png=_png(4, 5))
    store.change(path, profile, edited)
    with pytest.raises(ProfileConflict):
        store.change(path, profile, _PROFILE)
    backup, _ = store.read(store.copies(path)[0])
    assert backup == profile
    store.change(path, edited, backup)
    target = tmp_path / "export.json"
    store.export(target, store.read(path)[0])
    assert store.read(target) == (profile, False)
    store.change(path, profile, _PROFILE)
    assert store.read(path) == (_PROFILE, False)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        _png(385, 1),
        _png(1, 385),
        _png()[:-1],
        _png() + b"extra",
        _png(metadata=_chunk(b"tEXt", b"metadata")),
        _png(metadata=_chunk(b"acTL", bytes(8))),
        _png(metadata=_chunk(b"IDAT", b"broken")),
    ],
)
def test_reject_invalid_image_data(data: bytes) -> None:
    with pytest.raises(ValueError, match="image_png"):
        replace(_PROFILE, image_png=data)


def test_reject_oversized_image() -> None:
    with pytest.raises(ValueError, match="image_png"):
        replace(_PROFILE, image_png=bytes(MAX_IMAGE_BYTES + 1))


@pytest.mark.parametrize(
    "value", [False, "", "*", "Zm9v", "Zh==", "file.png", "data:image/png;base64,"]
)
def test_rejected_photo_reports_field_and_does_not_change_profile(
    tmp_path: Path, value: object
) -> None:
    store = ConnectionFiles(tmp_path / "profiles", _VERSION)
    tree = json.loads(encode_profile(_PROFILE, _VERSION))
    tree["image_png"] = value
    path = tmp_path / "incoming.json"
    path.write_text(json.dumps(tree, indent=2), encoding="utf-8")
    with pytest.raises(ImportIssue) as error:
        store.read(path)
    assert error.value.path == "$.image_png"
    assert error.value.line > 1
    assert store.list_profiles() == ([], 0)


def test_photo_input_limit_and_unreadable_file(tmp_path: Path) -> None:
    store = ConnectionFiles(tmp_path / "profiles", _VERSION)
    path = tmp_path / "input.png"
    with pytest.raises(OSError):
        store.read_photo(path)
    path.write_bytes(_png())
    assert store.read_photo(path) == _png()
    with path.open("wb") as stream:
        stream.truncate(MAX_PHOTO_FILE_BYTES + 1)
    with pytest.raises(ValueError):
        store.read_photo(path)
