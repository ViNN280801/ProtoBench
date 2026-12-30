"""Bounded, validated PEM reads and owner-only snapshots for OpenSSL (W6 answer 6).

OpenSSL takes file names, so a certificate or key is read once as a bounded regular file
and copied into a private temporary directory that is deleted right after loading. The
original path is never handed to OpenSSL, symlinks and FIFOs are refused and a replaced
file is detected by its identity.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from protobench_transports.network import NetworkError

MAX_PEM_BYTES = 16 * 1024 * 1024
_READ_CHUNK = 65536


def read_pem_bytes(path: str, *, limit: int = MAX_PEM_BYTES) -> bytes:
    """Read one validated regular PEM file without following symlinks or blocking on FIFOs."""
    if not path:
        raise NetworkError("network.error.tls_file_required", permanent=True)
    expected = _inspect_before_open(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise NetworkError("network.error.tls_file_symlink", permanent=True) from exc
        raise NetworkError("network.error.tls_file_unreadable", permanent=True) from exc
    try:
        return _read_open(descriptor, expected, limit)
    finally:
        os.close(descriptor)


def _inspect_before_open(path: str) -> tuple[int, int] | None:
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        raise NetworkError("network.error.tls_file_unreadable", permanent=True) from exc
    if stat.S_ISLNK(info.st_mode):
        raise NetworkError("network.error.tls_file_symlink", permanent=True)
    if not stat.S_ISREG(info.st_mode):
        raise NetworkError("network.error.tls_file_not_regular", permanent=True)
    return (info.st_dev, info.st_ino)


def _read_open(descriptor: int, expected: tuple[int, int] | None, limit: int) -> bytes:
    try:
        info = os.fstat(descriptor)
    except OSError as exc:
        raise NetworkError("network.error.tls_file_unreadable", permanent=True) from exc
    if not stat.S_ISREG(info.st_mode):
        raise NetworkError("network.error.tls_file_not_regular", permanent=True)
    if expected is not None and (info.st_dev, info.st_ino) != expected:
        raise NetworkError("network.error.tls_file_replaced", permanent=True)
    if info.st_size > limit:
        raise NetworkError("network.error.tls_file_too_large", permanent=True)
    chunks: list[bytes] = []
    remaining = limit + 1
    while remaining > 0:
        try:
            part = os.read(descriptor, min(remaining, _READ_CHUNK))
        except OSError as exc:
            raise NetworkError("network.error.tls_file_unreadable", permanent=True) from exc
        if not part:
            break
        chunks.append(part)
        remaining -= len(part)
    data = b"".join(chunks)
    if len(data) > limit:
        raise NetworkError("network.error.tls_file_too_large", permanent=True)
    return data


@contextmanager
def private_snapshot(files: dict[str, bytes]) -> Generator[Path]:
    """Write validated PEM bytes into an owner-only directory; delete it on every exit."""
    directory = Path(tempfile.mkdtemp(prefix="protobench-tls-"))
    try:
        _restrict(directory, 0o700)
        for name, data in files.items():
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                raise ValueError("invalid snapshot name")
            target = directory / name
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            descriptor = os.open(target, flags, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
            _restrict(target, 0o600)
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _restrict(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass
