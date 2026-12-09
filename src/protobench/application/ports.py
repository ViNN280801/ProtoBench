"""Ports: what the application needs from the outside, as ``typing.Protocol``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Protocol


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

    def sync(self) -> None:
        """Flush pending writes to the backing file."""
        ...


class ProfileFile(Protocol):
    """Reads and writes a settings profile file (the INI pre-parser in production)."""

    def load(self, path: Path) -> dict[str, str]:
        """Return the entries of ``path``; raise ``ProfileFormatError`` on a refused file."""
        ...

    def save(self, path: Path, entries: Mapping[str, str]) -> None:
        """Write ``entries`` to ``path`` atomically; raise ``OSError`` on failure."""
        ...
