"""Pure framing, message validation and socket path safety for A41/UX10 single instance.

No Qt imports live here: ``infrastructure`` may import only ``PySide6.QtCore`` and these
helpers stay usable and fuzzable without a ``QApplication``. The ``QLocalServer`` and
``QLocalSocket`` transport is wired by the composition root in :mod:`protobench.app`.

Security model (A41, A47/A59 harm resistance, QG 7):
- 4-byte big-endian length prefix, at most ``MAX_PAYLOAD`` bytes per frame. A larger or
  zero length prefix is rejected immediately without slicing or allocating its size.
- Requests are strict JSON objects: ``{"type": "open_session"|"activate", "files": [...]}``
  with bounded count and string lengths and no NUL bytes. Unknown keys or types refuse.
- The POSIX socket lives in a user-private ``0700`` directory (real directory owned by the
  effective user, never a symlink) named after the user and the short sha256 of the
  canonical settings file path. Distinct ``--settings-file`` profiles get distinct
  sockets, so benches and parallel tests never hijack a user session.
- Stale or closing socket files are unlinked only when ``lstat`` proves a non-symlink
  socket owned by the effective user and the device/inode pair matches what this process
  observed or bound.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import struct
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

MAX_PAYLOAD = 65_536
MAX_ACK_PAYLOAD = 1024
MAX_FILES = 32
MAX_FILE_LENGTH = 4096
REQUEST_TYPES = frozenset({"open_session", "activate"})

_LENGTH = struct.Struct(">I")


class SingleInstanceError(Exception):
    """The private socket directory or endpoint failed a security check."""


@dataclass(frozen=True, slots=True)
class SocketEndpoint:
    """Name passed to Qt local IPC and, on POSIX, its filesystem socket path."""

    name: str
    path: Path | None


@dataclass(frozen=True, slots=True)
class FrameResult:
    """Result of trying to decode one length-prefixed request from ``buffer``."""

    message: dict[str, Any] | None
    remaining: bytes
    rejected: bool


def _euid() -> int:
    getter = getattr(os, "geteuid", None)
    return int(getter()) if getter is not None else 0


def is_posix() -> bool:
    return sys.platform != "win32"


def validate_request(data: object) -> dict[str, Any]:
    """Validate a decoded JSON request; raise ``ValueError`` on anything outside the schema."""
    if not isinstance(data, dict):
        raise ValueError("request is not an object")
    mapping = cast("dict[object, object]", data)
    unknown = set(mapping.keys()) - {"type", "files"}
    if unknown:
        raise ValueError("unknown request field")
    kind = mapping.get("type")
    if not isinstance(kind, str) or kind not in REQUEST_TYPES:
        raise ValueError("unknown request type")
    raw_files = mapping.get("files", [])
    if not isinstance(raw_files, list):
        raise ValueError("files is not a list")
    file_items = cast("list[object]", raw_files)
    if len(file_items) > MAX_FILES:
        raise ValueError("too many files")
    files: list[str] = []
    for item in file_items:
        if not isinstance(item, str):
            raise ValueError("file path is not a string")
        if not 0 < len(item) <= MAX_FILE_LENGTH or "\x00" in item:
            raise ValueError("bad file path")
        files.append(item)
    if kind == "activate" and files:
        raise ValueError("activate request carries files")
    return {"type": kind, "files": files}


def make_open_session_request(files: Sequence[str | Path] = ()) -> dict[str, Any]:
    """Client request for a second launch: open one session, resolving given CLI files."""
    if len(files) > MAX_FILES:
        raise ValueError("too many files")
    resolved: list[str] = []
    for item in files:
        path = Path(str(item)).expanduser()
        try:
            target = path.resolve()
        except (OSError, RuntimeError):
            target = path.absolute()
        resolved.append(str(target))
    return validate_request({"type": "open_session", "files": resolved})


def encode_frame(body: bytes) -> bytes:
    if not 0 < len(body) <= MAX_PAYLOAD:
        raise ValueError("bad frame size")
    return _LENGTH.pack(len(body)) + body


def encode_message(message: object) -> bytes:
    clean = validate_request(message)
    body = json.dumps(clean, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return encode_frame(body)


def _json_dict(body: bytes) -> dict[str, Any] | None:
    try:
        text = body.decode("utf-8", errors="strict")
        loaded: object = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        return None
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else None


def parse_request_body(body: bytes) -> dict[str, Any] | None:
    raw = _json_dict(body)
    if raw is None:
        return None
    try:
        return validate_request(raw)
    except ValueError:
        return None


def try_parse_frame(buffer: bytes | bytearray) -> FrameResult:
    """Non-raising parser step; never allocates by the declared prefix before arrival."""
    if len(buffer) < _LENGTH.size:
        return FrameResult(None, bytes(buffer), False)
    (length,) = _LENGTH.unpack_from(buffer, 0)
    if length == 0 or length > MAX_PAYLOAD:
        return FrameResult(None, b"", True)
    end = _LENGTH.size + length
    if len(buffer) < end:
        return FrameResult(None, bytes(buffer), False)
    body = bytes(buffer[_LENGTH.size : end])
    remaining = bytes(buffer[end:])
    message = parse_request_body(body)
    if message is None:
        return FrameResult(None, remaining, True)
    return FrameResult(message, remaining, False)


def try_parse_ack_frame(buffer: bytes | bytearray) -> tuple[bool | None, bytes]:
    """Non-raising client ack check: ``True`` valid ack, ``False`` rejected, ``None`` partial."""
    if len(buffer) < _LENGTH.size:
        return None, bytes(buffer)
    (length,) = _LENGTH.unpack_from(buffer, 0)
    if length == 0 or length > MAX_ACK_PAYLOAD:
        return False, b""
    end = _LENGTH.size + length
    if len(buffer) < end:
        return None, bytes(buffer)
    obj = _json_dict(bytes(buffer[_LENGTH.size : end]))
    ok = obj is not None and obj.get("ok") is True and obj.get("type") == "ack"
    return ok, bytes(buffer[end:])


_ACK_BODY = b'{"type":"ack","ok":true}'
ACK_FRAME = _LENGTH.pack(len(_ACK_BODY)) + _ACK_BODY


def canonical_settings_key(settings_file: str | Path) -> str:
    """Short sha256 hex of the canonical settings path used for per-profile isolation."""
    path = Path(settings_file).expanduser()
    try:
        canonical = path.resolve()
    except (OSError, RuntimeError):
        canonical = path.absolute()
    digest = hashlib.sha256(str(canonical).encode("utf-8")).hexdigest()
    return digest[:16]


def default_socket_base_dir() -> Path:
    """Per-user base directory under the (possibly ``TMPDIR``-overridden) temp root."""
    return Path(tempfile.gettempdir()).resolve() / f"protobench-{_euid()}"


def endpoint_for(settings_file: str | Path, base_dir: Path | None = None) -> SocketEndpoint:
    """Deterministic endpoint per user and canonical settings path (short sun_path)."""
    key = canonical_settings_key(settings_file)
    base = Path(base_dir) if base_dir is not None else default_socket_base_dir()
    if not is_posix():
        return SocketEndpoint(name=f"protobench-{_euid()}-{key}", path=None)
    sock_path = base / f"s{key}.sock"
    return SocketEndpoint(name=str(sock_path), path=sock_path)


def ensure_private_dir(path: Path) -> Path:
    """Create and verify a ``0700`` directory owned by euid that is not a symlink."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise SingleInstanceError(f"not a real directory: {path}")
        if is_posix() and st.st_uid != _euid():
            raise SingleInstanceError("socket directory owner mismatch")
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.chmod(path, 0o700)
            st = os.lstat(path)
        if stat.S_IMODE(st.st_mode) != 0o700:
            raise SingleInstanceError("socket directory mode is not 0700")
    except OSError as exc:
        raise SingleInstanceError(str(exc)) from exc
    return path


def is_safe_stale_socket(st: os.stat_result) -> bool:
    """``lstat`` result names a non-symlink socket owned by the effective user."""
    if not stat.S_ISSOCK(st.st_mode) or stat.S_ISLNK(st.st_mode):
        return False
    return not is_posix() or st.st_uid == _euid()


def unlink_if_same_socket(path: Path, identity: tuple[int, int] | None) -> bool:
    """Unlink ``path`` only if its current inode matches ``identity`` and it is our socket."""
    if identity is None:
        return False
    try:
        st = os.lstat(path)
        if not is_safe_stale_socket(st):
            return False
        if (st.st_dev, st.st_ino) != identity:
            return False
        os.unlink(path)
    except OSError:
        return False
    return True


def remove_stale_socket_file(path: Path) -> bool:
    """Remove a socket file left by a dead server, after type/owner/inode checks."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not is_safe_stale_socket(st):
        return False
    return unlink_if_same_socket(path, (st.st_dev, st.st_ino))


def capture_socket_inode(path: Path | None) -> tuple[int, int] | None:
    if path is None:
        return None
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not is_safe_stale_socket(st):
        return None
    return (st.st_dev, st.st_ino)
