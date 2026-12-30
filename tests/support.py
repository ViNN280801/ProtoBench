"""Helpers shared by the tests (``tests`` is on ``sys.path``: pytest ``pythonpath``)."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from typing import Any

import pytest

from protobench.application.ports import SyncStatus


def source_pythonpath(*extra: Path) -> str:
    """An isolated PYTHONPATH for a Python subprocess testing this source tree."""
    from buildtools.workspace import source_roots

    roots = source_roots(Path(__file__).resolve().parents[1])
    return os.pathsep.join(map(str, (*roots, *extra)))


def _is_root() -> bool:
    """True for the POSIX superuser, who ignores file modes."""
    if sys.platform == "win32":
        return False
    else:
        return os.geteuid() == 0


def _chmod_denies_reading() -> bool:
    """True where ``chmod(0)`` makes a file unreadable for this process: POSIX, not root.
    Windows has no POSIX modes: ``chmod`` sets only the read-only attribute."""
    return sys.platform != "win32" and not _is_root()


def _symlinks_allowed() -> bool:
    """True when this process may create a symlink (Windows: Developer Mode or admin)."""
    with tempfile.TemporaryDirectory() as scratch:
        try:
            (Path(scratch) / "link").symlink_to(scratch, target_is_directory=True)
        except OSError:
            return False
    return True


#: Tests that make a file unreadable with ``chmod``.
needs_read_denial = pytest.mark.skipif(
    not _chmod_denies_reading(),
    reason="chmod cannot make a file unreadable here (Windows has only the read-only "
    "attribute; root ignores modes)",
)

#: Tests that make a settings file unwritable with ``chmod`` (on Windows the read-only
#: attribute of the file is enough: the save cannot replace it).
needs_write_denial = pytest.mark.skipif(_is_root(), reason="root ignores file modes")

#: Tests that build a tree with symlinks.
needs_symlinks = pytest.mark.skipif(
    not _symlinks_allowed(),
    reason="this process may not create symlinks (Windows without Developer Mode or admin)",
)

needs_pty = pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "openpty") or not hasattr(os, "ttyname"),
    reason="Serial integration requires POSIX openpty and ttyname",
)

#: Tests of the Linux sysfs readers over a fake tree in ``tmp_path``. The tree has ``:`` in
#: file names and symlinks, which Windows file systems refuse; the Windows branches of the
#: same readers have their own tests.
linux_sysfs_tree = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the fake sysfs tree needs ':' in file names and symlinks (refused on Windows)",
)


def private_attribute(target: object, name: str) -> Any:
    """Read a private attribute or method for a white-box test without a literal getattr."""
    return getattr(target, name)


class MemoryStore:
    """In-memory :class:`~protobench.application.ports.SettingsStore` for unit tests."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values: dict[str, str] = dict(values or {})
        self.syncs = 0
        self.sync_status = SyncStatus.OK  # a test sets a failure here

    def read(self, name: str) -> str | None:
        return self.values.get(name)

    def write(self, name: str, text: str) -> None:
        self.values[name] = text

    def remove(self, name: str) -> None:
        self.values.pop(name, None)

    def names(self) -> list[str]:
        return list(self.values)

    def sync(self) -> SyncStatus:
        self.syncs += 1
        return self.sync_status
