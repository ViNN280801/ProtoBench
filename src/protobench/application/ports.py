"""Settings ports and compatibility imports for headless program drivers."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from protobench_engine.program_ports import (
    Clock as Clock,
    SessionHandle as SessionHandle,
    Timer as Timer,
    TimerHandle as TimerHandle,
    TransactionHandle as TransactionHandle,
)


class SyncStatus(StrEnum):
    """The outcome of :meth:`SettingsStore.sync`."""

    OK = "ok"
    ACCESS_ERROR = "access_error"  # the file could not be written or read (disk full, read-only)
    FORMAT_ERROR = "format_error"  # the file is not valid for the store


class SettingsStore(Protocol):
    """A flat text store keyed by ``group/sub/key`` (``QSettings`` in production)."""

    def read(self, name: str) -> str | None:
        """Return the stored text or ``None`` when absent or not text."""
        ...

    def write(self, name: str, text: str) -> None:
        """Store ``text`` under ``name``."""
        ...

    def remove(self, name: str) -> None:
        """Remove ``name`` when present."""
        ...

    def names(self) -> list[str]:
        """Return every stored name."""
        ...

    def sync(self) -> SyncStatus:
        """Flush pending writes to the backing file and say whether that worked.

        A failure does not raise: the in-memory values stay, and the caller decides how to
        tell the user.
        """
        ...


class ProfileFile(Protocol):
    """Reads and writes a settings profile file (the INI pre-parser in production)."""

    def load(self, path: Path) -> dict[str, str]:
        """Return the entries of ``path``; raise ``ProfileFormatError`` on a refused file."""
        ...

    def save(self, path: Path, entries: Mapping[str, str]) -> None:
        """Write ``entries`` to ``path`` atomically; raise ``OSError`` on failure."""
        ...
