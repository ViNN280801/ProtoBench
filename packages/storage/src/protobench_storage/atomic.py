"""Regular-file reads and same-directory atomic replacement."""

from __future__ import annotations

import errno
import os
import stat
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

DEFAULT_READ_LIMIT = 1024 * 1024


def _not_a_file(path: Path, mode: int | None = None) -> OSError:
    if stat.S_ISDIR(mode) if mode is not None else path.is_dir():
        return IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
    return OSError(errno.EINVAL, "not a regular file", str(path))


@dataclass(frozen=True, slots=True)
class FileSnapshot:
    """Validated bytes and the identity of the regular file they came from."""

    data: bytes
    device: int
    inode: int
    target: Path


def read_snapshot(path: Path, limit: int = DEFAULT_READ_LIMIT) -> FileSnapshot:
    """Open without blocking, validate ``fstat`` before reading, and keep the file identity."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except PermissionError:
        if path.is_dir():
            raise _not_a_file(path, stat.S_IFDIR) from None
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _not_a_file(path, info.st_mode)
        target = path.resolve()
        resolved = target.stat()
        if (resolved.st_dev, resolved.st_ino) != (info.st_dev, info.st_ino):
            raise OSError(errno.EBUSY, "file replaced during validation", str(path))
        handle = os.fdopen(fd, "rb")
        fd = -1
        with handle:
            data = handle.read(limit + 1)
        return FileSnapshot(data, info.st_dev, info.st_ino, target)
    finally:
        if fd >= 0:
            os.close(fd)


def read_limited(path: Path, limit: int = DEFAULT_READ_LIMIT) -> bytes:
    """Read at most ``limit + 1`` bytes of a regular file (one more tells it is too large)."""
    try:
        return read_snapshot(path, limit).data
    except FileNotFoundError:
        raise _not_a_file(path) from None


def fsync_directory(path: Path, platform: str = sys.platform) -> None:
    """Best-effort directory fsync; skipped on Windows, OSError tolerated (portable)."""
    if platform.startswith("win"):
        return
    flags = os.O_RDONLY | int(getattr(os, "O_DIRECTORY", 0))
    fd: int | None = None
    try:
        fd = os.open(str(path), flags)
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


@contextmanager
def atomic_output(
    path: Path, *, platform: str = sys.platform, reject_symlink: bool = False
) -> Generator[BinaryIO]:
    """Publish only on success. Close the synced file before replacing it on Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        handle = os.fdopen(fd, "wb")
        fd = -1
        with handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        if reject_symlink and (path.is_symlink() or path.is_junction()):
            raise ValueError("journal.error.path_escape")
        os.replace(tmp, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        tmp.unlink(missing_ok=True)
        raise
    fsync_directory(path.parent, platform)


def atomic_write_bytes(path: Path, data: bytes, *, platform: str = sys.platform) -> None:
    """Flush data to disk and publish the complete file in a single replacement."""
    with atomic_output(path, platform=platform) as handle:
        handle.write(data)
