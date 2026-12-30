"""Non-blocking directory locks for document and connection file writers.

Cooperating processes lock a stable, empty file in the backups directory.
Never remove that file while writers may open it. Removing it can create
two separately locked files with the same name. The OS releases the lock
on close, including abrupt process termination.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Protocol


class LockConflict(ValueError):
    """Another writer owns the directory."""


class DirectoryLock(Protocol):
    """Acquire exclusive access to a folder or raise LockConflict without waiting."""

    def __call__(self, folder: Path, /) -> AbstractContextManager[None]: ...


def _no_link(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError("link")


def backup_directory(folder: Path) -> Path:
    backups = folder / "backups"
    _no_link(backups)
    backups.mkdir(parents=True, exist_ok=True)
    return backups


def _acquire(fd: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise LockConflict("conflict") from exc
        raise


@contextmanager
def writer_guard(folder: Path) -> Generator[Path]:
    """Lock the shared guard and yield the separate desktop lock path."""
    backups = backup_directory(folder)
    lock_path = backups / ".protobench-writer.lock"
    guard = backups / ".protobench-writer.guard"
    _no_link(lock_path)
    _no_link(guard)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(guard, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("invalid writer guard")
        _acquire(fd)
        if not os.path.samestat(info, guard.lstat()):
            raise OSError("writer guard replaced")
        yield lock_path
    finally:
        os.close(fd)


@contextmanager
def directory_writer(folder: Path) -> Generator[None]:
    """Also respect pre-existing desktop locks, leaving stale detection to the desktop.

    Older clients that only use the desktop lock cannot observe a new standalone
    writer. Avoid running such clients alongside standalone saves.
    """
    with writer_guard(folder) as lock_path:
        if lock_path.exists():
            raise LockConflict("conflict")
        yield
