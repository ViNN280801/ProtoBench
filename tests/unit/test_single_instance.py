"""Unit tests for pure single-instance framing, schema and socket safety helpers."""

from __future__ import annotations

import json
import os
import socket
import stat
import struct
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from protobench.infrastructure import single_instance as si


@pytest.fixture
def short_dir() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(
        prefix="pb-ipc-", dir="/tmp" if si.is_posix() else None
    ) as folder:
        yield Path(folder)


def _frame(body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + body


def test_encode_and_parse_round_trip() -> None:
    message = {"type": "open_session", "files": ["/tmp/a.json", "/tmp/\u0431.json"]}
    encoded = si.encode_message(message)
    result = si.try_parse_frame(encoded)
    assert result.rejected is False
    assert result.remaining == b""
    assert result.message is not None
    assert result.message == {"type": "open_session", "files": ["/tmp/a.json", "/tmp/\u0431.json"]}
    assert si.encode_message(result.message) == encoded


def test_parse_frame_stream_split_and_multiple_frames() -> None:
    first = si.encode_message({"type": "open_session", "files": []})
    second = si.encode_message({"type": "activate", "files": []})
    joined = first + second
    one = si.try_parse_frame(joined)
    assert one.message == {"type": "open_session", "files": []}
    assert one.remaining == second
    two = si.try_parse_frame(one.remaining)
    assert two.message == {"type": "activate", "files": []}
    assert two.remaining == b""
    for cut in range(len(first)):
        partial = si.try_parse_frame(first[:cut])
        assert partial.rejected is False
        assert partial.message is None
        assert partial.remaining == first[:cut]


def test_oversize_prefix_rejected_immediately_without_alloc() -> None:
    huge = struct.pack(">I", 0xFFFFFFFF) + b"tiny"
    result = si.try_parse_frame(huge)
    assert result.rejected is True
    assert result.message is None
    assert result.remaining == b""
    boundary = struct.pack(">I", si.MAX_PAYLOAD + 1)
    assert si.try_parse_frame(boundary).rejected is True
    assert si.try_parse_frame(b"\x00\x00\x00\x00").rejected is True
    exact_max_body = b'"' + b"a" * (si.MAX_PAYLOAD - 2) + b'"'
    frame = _frame(exact_max_body)
    assert len(frame) == 4 + si.MAX_PAYLOAD
    assert si.try_parse_frame(frame).rejected is True  # valid length, invalid schema


def test_bad_json_and_non_object_bodies_rejected() -> None:
    for body in (b"{", b"\xff\xfe", b"[1,2]", b'"str"', b"123", b"null", b"true"):
        result = si.try_parse_frame(_frame(body))
        assert result.rejected is True
        assert result.message is None
        assert result.remaining == b""


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"type": "close_all"},
        {"type": 1},
        {"type": "open_session", "extra": 1},
        {"type": "open_session", "files": "x"},
        {"type": "open_session", "files": ["a"] * 33},
        {"type": "open_session", "files": ["a" * 4097]},
        {"type": "open_session", "files": ["bad\x00path"]},
        {"type": "open_session", "files": [""]},
        {"type": "open_session", "files": [123]},
        {"type": "open_session", "files": [None]},
        {"type": "activate", "files": ["/tmp/a.json"]},
        {1: "open_session"},
        "not a dict",
        42,
    ],
)
def test_validate_request_refuses_invalid(bad: object) -> None:
    with pytest.raises(ValueError):
        si.validate_request(bad)
    with pytest.raises(ValueError):
        si.encode_message(bad)
    body = json.dumps(bad).encode("utf-8")
    assert si.try_parse_frame(_frame(body)).rejected is True


def test_validate_request_boundaries() -> None:
    ok = si.validate_request({"type": "open_session", "files": ["x" * 4096] * 32})
    assert len(ok["files"]) == 32
    assert si.validate_request({"type": "activate"}) == {"type": "activate", "files": []}


def test_encode_frame_limits() -> None:
    with pytest.raises(ValueError):
        si.encode_frame(b"")
    with pytest.raises(ValueError):
        si.encode_frame(b"a" * (si.MAX_PAYLOAD + 1))
    assert si.encode_frame(b"a") == b"\x00\x00\x00\x01a"


def test_make_open_session_request_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rel = tmp_path / "sub" / ".." / "p.json"
    req = si.make_open_session_request([rel])
    assert req == {
        "type": "open_session",
        "files": [str((tmp_path / "p.json").resolve())],
    }
    with pytest.raises(ValueError):
        si.make_open_session_request([tmp_path / "x"] * 33)
    too_long = tmp_path / ("a" * 4100)
    with pytest.raises(ValueError):
        si.make_open_session_request([too_long])

    def broken_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("boom")

    monkeypatch.setattr(Path, "resolve", broken_resolve)
    fallback = si.make_open_session_request([rel])
    assert fallback["files"][0].endswith("p.json")


def test_ack_parser_states() -> None:
    assert si.try_parse_ack_frame(si.ACK_FRAME) == (True, b"")
    assert si.try_parse_ack_frame(b"\x00\x00") == (None, b"\x00\x00")
    partial = si.ACK_FRAME[:6]
    assert si.try_parse_ack_frame(partial) == (None, partial)
    no = _frame(b'{"type":"ack","ok":false}')
    assert si.try_parse_ack_frame(no) == (False, b"")
    wrong_type = _frame(b'{"ok":true}')
    assert si.try_parse_ack_frame(wrong_type) == (False, b"")
    bad_json = _frame(b"not json")
    assert si.try_parse_ack_frame(bad_json) == (False, b"")
    oversize = struct.pack(">I", si.MAX_ACK_PAYLOAD + 1)
    assert si.try_parse_ack_frame(oversize) == (False, b"")
    zero = b"\x00\x00\x00\x00"
    assert si.try_parse_ack_frame(zero) == (False, b"")


def test_socket_key_and_endpoint_deterministic_and_short(tmp_path: Path, short_dir: Path) -> None:
    a1 = si.endpoint_for(tmp_path / "a.ini", short_dir)
    a2 = si.endpoint_for(tmp_path / "sub" / ".." / "a.ini", short_dir)
    b = si.endpoint_for(tmp_path / "b.ini", short_dir)
    assert a1 == a2
    assert a1 != b
    if not si.is_posix():
        assert a1.path is None and a1.name.startswith("protobench-")
        assert si.canonical_settings_key(tmp_path / "A.INI") == si.canonical_settings_key(
            tmp_path / "a.ini"
        )
        return
    assert a1.path is not None and a1.path.name.startswith("s") and a1.path.suffix == ".sock"
    assert len(a1.name) < 80
    default_ep = si.endpoint_for(Path.home() / ".config" / "ProtoBench.ini")
    assert default_ep.path is not None
    assert len(str(default_ep.path)) < 80


def test_endpoint_non_posix_pipe_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(si, "is_posix", lambda: False)
    ep = si.endpoint_for("/tmp/s.ini")
    assert ep.path is None
    assert ep.name.startswith("protobench-") and "/" not in ep.name


def test_default_socket_base_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    profile = tmp_path / "settings.ini"
    before = si.endpoint_for(profile)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    assert si.endpoint_for(profile) == before
    if si.is_posix():
        assert si.default_socket_base_dir().name == f"protobench-{si._euid()}"


def test_canonical_settings_key_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: Path, strict: bool = False) -> Path:
        raise RuntimeError("loop")

    monkeypatch.setattr(Path, "resolve", broken)
    assert len(si.canonical_settings_key("relative.ini")) == 16


@pytest.mark.skipif(not si.is_posix(), reason="POSIX socket paths only")
def test_ensure_private_dir_modes_and_errors(tmp_path: Path) -> None:
    fresh = si.ensure_private_dir(tmp_path / "rt")
    assert stat.S_IMODE(os.lstat(fresh).st_mode) == 0o700
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    os.chmod(loose, 0o755)
    si.ensure_private_dir(loose)
    assert stat.S_IMODE(os.lstat(loose).st_mode) == 0o700

    regular = tmp_path / "file"
    regular.write_text("x")
    with pytest.raises(si.SingleInstanceError):
        si.ensure_private_dir(regular)

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(si.SingleInstanceError):
        si.ensure_private_dir(link)


@pytest.mark.skipif(not si.is_posix(), reason="POSIX socket paths only")
def test_ensure_private_dir_owner_and_chmod_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_euid = si._euid()
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    monkeypatch.setattr(si, "_euid", lambda: real_euid + 1)
    with pytest.raises(si.SingleInstanceError):
        si.ensure_private_dir(foreign)
    monkeypatch.setattr(si, "_euid", lambda: real_euid)

    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    os.chmod(loose, 0o755)

    def deny_chmod(path: Path, mode: int) -> None:
        raise PermissionError("no")

    monkeypatch.setattr(os, "chmod", deny_chmod)
    with pytest.raises(si.SingleInstanceError):
        si.ensure_private_dir(loose)

    monkeypatch.setattr(os, "chmod", lambda path, mode: None)
    with pytest.raises(si.SingleInstanceError):
        si.ensure_private_dir(loose)


@pytest.mark.skipif(not si.is_posix(), reason="POSIX socket paths only")
def test_unlink_guards_on_regular_symlink_and_inode_mismatch(tmp_path: Path) -> None:
    regular = tmp_path / "regular.sock"
    regular.write_text("keep me")
    assert si.unlink_if_same_socket(regular, None) is False
    st = os.lstat(regular)
    assert si.unlink_if_same_socket(regular, (st.st_dev, st.st_ino)) is False
    assert regular.read_text() == "keep me"

    missing = tmp_path / "missing.sock"
    assert si.unlink_if_same_socket(missing, (1, 2)) is False
    assert si.capture_socket_inode(None) is None
    assert si.capture_socket_inode(missing) is None
    assert si.capture_socket_inode(regular) is None

    link = tmp_path / "link.sock"
    link.symlink_to(regular)
    assert si.capture_socket_inode(link) is None
    assert os.path.lexists(link) and regular.read_text() == "keep me"
    assert not si.is_safe_stale_socket(os.lstat(link))


@pytest.mark.skipif(
    not si.is_posix() or not hasattr(socket, "AF_UNIX"), reason="unix domain sockets only"
)
def test_stale_socket_unlink_and_inode_guard(short_dir: Path) -> None:
    tmp_path = short_dir
    unix_family = getattr(socket, "AF_UNIX", None)
    assert unix_family is not None
    raw = socket.socket(unix_family, socket.SOCK_STREAM)
    sock_path = tmp_path / "stale.sock"
    raw.bind(str(sock_path))
    raw.close()
    assert stat.S_ISSOCK(os.lstat(sock_path).st_mode)
    assert si.capture_socket_inode(sock_path) is not None
    assert si.unlink_if_same_socket(sock_path, si.capture_socket_inode(sock_path))
    assert not sock_path.exists()

    raw2 = socket.socket(unix_family, socket.SOCK_STREAM)
    raw2.bind(str(sock_path))
    raw2.close()
    inode = si.capture_socket_inode(sock_path)
    assert inode is not None
    # Replacement socket at the same path has a different inode.
    replacement = tmp_path / "replacement_target.sock"
    other = socket.socket(unix_family, socket.SOCK_STREAM)
    other.bind(str(replacement))
    other.close()
    os.unlink(sock_path)
    os.rename(replacement, sock_path)
    assert si.unlink_if_same_socket(sock_path, inode) is False
    assert sock_path.exists()
    assert si.unlink_if_same_socket(sock_path, si.capture_socket_inode(sock_path)) is True
    assert not sock_path.exists()

    # A regular file placed after inode capture is never unlinked.
    raw3 = socket.socket(unix_family, socket.SOCK_STREAM)
    raw3.bind(str(sock_path))
    raw3.close()
    inode3 = si.capture_socket_inode(sock_path)
    os.unlink(sock_path)
    sock_path.write_text("planted")
    assert si.unlink_if_same_socket(sock_path, inode3) is False
    assert sock_path.read_text() == "planted"
