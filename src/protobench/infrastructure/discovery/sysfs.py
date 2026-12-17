"""Read-only access to Linux sysfs and ``/dev`` under a root folder (tests pass a fake tree).

Only regular attribute files are read, and only up to a size limit. Opens are nonblocking and
the descriptor type is checked again before reading; discovered device nodes are not opened (A84).
On Linux the USB strings are world-readable here (mode 0444), while libusb needs write
access to ``/dev/bus/usb`` to read them (pitfalls 2026-12-08).
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from protobench.domain.devices import clean_text

MAX_ATTR = 4096
MAX_BINARY = 65536


def _read_regular(path: Path, limit: int) -> bytes:
    fd: int | None = None
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return b""
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return b""
        return os.read(fd, limit)
    except (OSError, RuntimeError):
        return b""
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


class Sysfs:
    """Reads files under ``root`` (``/`` in production)."""

    def __init__(self, root: Path | str = "/") -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        """The root folder."""
        return self._root

    def path(self, *parts: str) -> Path:
        """``root`` joined with absolute-looking ``parts``."""
        return self._root.joinpath(*(p.lstrip("/") for p in parts))

    def text(self, path: Path) -> str:
        """The stripped text of an attribute file, or an empty string."""
        return clean_text(_read_regular(path, MAX_ATTR), MAX_ATTR)

    def lines(self, path: Path) -> list[str]:
        """The lines of a multi-line attribute (``uevent``), each cleaned; empty on error."""
        text = _read_regular(path, MAX_ATTR).decode("utf-8", errors="replace")
        return [clean_text(line, MAX_ATTR) for line in text.splitlines()]

    def binary(self, path: Path) -> bytes:
        """The bytes of a binary attribute (descriptors), or empty bytes."""
        return _read_regular(path, MAX_BINARY)

    def link_name(self, path: Path) -> str:
        """The last part of a symlink target (a driver name), or an empty string."""
        try:
            return Path(os.readlink(path)).name
        except OSError:
            return ""

    def resolve(self, path: Path) -> Path | None:
        """The real path of ``path``, or ``None`` when it does not exist."""
        try:
            return path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None

    def children(self, path: Path) -> list[Path]:
        """Entries of a folder, sorted; empty when it cannot be listed."""
        try:
            return sorted(path.iterdir())
        except OSError:
            return []

    def symlinks_to(self, folder: Path, target: Path) -> list[str]:
        """Names of the symlinks in ``folder`` that resolve to ``target`` (udev by-id links)."""
        names: list[str] = []
        real = self.resolve(target)
        if real is None:
            return names
        for entry in self.children(folder):
            if self.resolve(entry) == real:
                names.append(entry.name)
        return names


_HEX = re.compile(r"^(?:0x)?([0-9a-fA-F]{1,8})$")


def parse_hex(text: str) -> int | None:
    """``0403`` or ``0x0403`` as a number; ``None`` for anything else."""
    match = _HEX.match(text.strip())
    return int(match.group(1), 16) if match else None


def parse_int(text: str) -> int | None:
    """A decimal integer of up to 12 digits, or ``None``."""
    value = text.strip()
    if re.fullmatch(r"-?[0-9]{1,12}", value):
        return int(value)
    return None


def parse_uevent(lines: list[str]) -> dict[str, str]:
    """``KEY=value`` lines of a ``uevent`` file; malformed lines are skipped."""
    result: dict[str, str] = {}
    for line in lines[:256]:
        key, sep, value = line.partition("=")
        if sep and re.fullmatch(r"[A-Z0-9_]{1,64}", key):
            result[key] = value.strip()
    return result
