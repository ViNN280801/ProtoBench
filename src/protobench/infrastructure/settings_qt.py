"""``QSettings`` store over a private, validated regular-file snapshot.

The user path is read with the nonblocking descriptor reader in ``profile_ini``. ``QSettings``
only ever opens the private snapshot, including when the user path changes after a start-up
check. Sync compares the current source identity and bytes with the snapshot baseline, writes
the resolved target atomically, and reports replacement or external modification as a conflict.
"""

from __future__ import annotations

import errno
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings

from protobench.application.ports import SyncStatus
from protobench.application.settings.profile import ProfileFormatError
from protobench.infrastructure.profile_ini import (
    FileSnapshot,
    atomic_write,
    parse_ini,
    read_limited,
    read_snapshot,
    render_ini,
)
from protobench.infrastructure.qt_guard import install_pickle_guard

_STATUS = {
    QSettings.Status.NoError: SyncStatus.OK,
    QSettings.Status.AccessError: SyncStatus.ACCESS_ERROR,
    QSettings.Status.FormatError: SyncStatus.FORMAT_ERROR,
}


def _read_source(path: Path) -> FileSnapshot | None:
    """A validated source snapshot, or ``None`` when the path does not exist."""
    try:
        return read_snapshot(path)
    except FileNotFoundError:
        if not path.exists() and not path.is_symlink():
            return None
        raise


class QSettingsStore:
    """Text values in an INI file through ``QSettings`` (IniFormat)."""

    def __init__(self, path: Path) -> None:
        install_pickle_guard()
        self._path = path
        try:
            self._write_path = path.resolve()
        except OSError:
            self._write_path = path.absolute()
        self._source: FileSnapshot | None = None
        self._source_valid = False
        self._pending_output: tuple[Path, bytes] | None = None
        self._refresh_conflicts: set[str] = set()
        data = b""
        try:
            source = _read_source(path)
            data = source.data if source is not None else b""
            parsed = parse_ini(data)
            if parsed.refused:
                raise OSError(errno.EINVAL, "refused settings entry", str(path))
            self._source = source
            self._source_valid = True
            if source is not None:
                self._write_path = source.target
        except (OSError, ProfileFormatError):
            data = b""
        self._scratch = tempfile.TemporaryDirectory(prefix="protobench-qsettings-")
        self._snapshot_path = Path(self._scratch.name) / "settings.ini"
        self._snapshot_path.write_bytes(data)
        self._qs = QSettings(str(self._snapshot_path), QSettings.Format.IniFormat)

    def __del__(self) -> None:
        """Release Qt before removing its private file."""
        try:
            self._qs.sync()
            del self._qs
            self._scratch.cleanup()
        except Exception:
            pass

    @property
    def path(self) -> Path:
        """The user's INI path, kept for display and conflict checks."""
        return self._path

    def read(self, name: str) -> str | None:
        value: object = self._qs.value(name)
        return value if isinstance(value, str) else None

    def write(self, name: str, text: str) -> None:
        self._refresh_conflicts.discard(name)
        self._qs.setValue(name, text)

    def remove(self, name: str) -> None:
        self._refresh_conflicts.discard(name)
        self._qs.remove(name)

    def names(self) -> list[str]:
        return list(self._qs.allKeys())

    def refresh(self) -> SyncStatus:
        """Re-read the validated source, preserving and conflict-checking local edits.

        Values unchanged since the last sync take the new source value. A locally changed
        value stays pending when only it changed; a local and external change of the same key
        blocks later syncs until that key is explicitly written or removed. The new source
        becomes the conflict-check baseline, and Qt still sees only a private regular file.
        """
        try:
            baseline = parse_ini(self._source.data if self._source is not None else b"")
            if baseline.refused:
                return SyncStatus.ACCESS_ERROR
            held: dict[str, str] = {}
            for name in self._qs.allKeys():
                value: object = self._qs.value(name)
                if isinstance(value, str):
                    held[name] = value
            current = _read_source(self._path)
            parsed = parse_ini(current.data if current is not None else b"")
            if parsed.refused:
                return SyncStatus.ACCESS_ERROR
        except (OSError, ProfileFormatError):
            return SyncStatus.ACCESS_ERROR
        merged = dict(parsed.entries)
        conflicts: set[str] = set()
        for name in baseline.entries.keys() | held.keys():
            before = baseline.entries.get(name)
            local = held.get(name)
            if local == before:
                continue
            external = parsed.entries.get(name)
            if external != before and local != external:
                conflicts.add(name)
            if local is None:
                merged.pop(name, None)
            else:
                merged[name] = local
        data = render_ini(merged).encode("utf-8")
        qs = self._qs
        del self._qs
        del qs
        try:
            atomic_write(self._snapshot_path, data)
        except OSError:
            self._qs = QSettings(str(self._snapshot_path), QSettings.Format.IniFormat)
            return SyncStatus.ACCESS_ERROR
        self._qs = QSettings(str(self._snapshot_path), QSettings.Format.IniFormat)
        self._source = current
        self._source_valid = True
        self._pending_output = None
        self._refresh_conflicts = conflicts
        if current is not None:
            self._write_path = current.target
        return SyncStatus.OK

    def sync(self) -> SyncStatus:
        """Save atomically and report conflicts detected before or during sync.

        An arbitrary external write in the final instruction window before the atomic rename
        can be overwritten. The atomic rename itself never opens or follows a swapped FIFO.
        After a post-rename read failure, a retry accepts the attempted baseline only with
        the intended bytes on the same target, then saves any newer private snapshot.
        """
        if self._refresh_conflicts:
            return SyncStatus.ACCESS_ERROR
        if self._accept_intended_output():
            return SyncStatus.OK
        if not self._source_matches():
            return SyncStatus.ACCESS_ERROR
        self._qs.sync()
        status = _STATUS[self._qs.status()]
        if status is not SyncStatus.OK and not self._snapshot_holds_all():
            return status
        if not self._source_matches():
            return SyncStatus.ACCESS_ERROR
        try:
            data = read_limited(self._snapshot_path)
            parsed = parse_ini(data)
            if parsed.refused:
                return SyncStatus.ACCESS_ERROR
            atomic_write(self._write_path, data)
            self._pending_output = (self._write_path, data)
            current = _read_source(self._path)
            if current is None or current.data != data or current.target != self._write_path:
                self._pending_output = None
                return SyncStatus.ACCESS_ERROR
        except (OSError, ProfileFormatError):
            return SyncStatus.ACCESS_ERROR
        self._source = current
        self._source_valid = True
        self._pending_output = None
        return SyncStatus.OK

    def _accept_intended_output(self) -> bool:
        """Adopt the attempted baseline; return whether no newer output needs saving."""
        pending = self._pending_output
        if pending is None:
            return False
        target, data = pending
        try:
            current = _read_source(self._path)
        except OSError:
            return False
        if current is None or current.target != target or current.data != data:
            self._pending_output = None
            return False
        self._source = current
        self._source_valid = True
        self._pending_output = None
        return self._snapshot_holds_all()

    def _source_matches(self) -> bool:
        if not self._source_valid:
            return False
        try:
            return _read_source(self._path) == self._source
        except OSError:
            return False

    def _snapshot_holds_all(self) -> bool:
        """Whether the private file holds exactly what ``QSettings`` holds.

        ``QSettings`` keeps the first error until the object is destroyed. A matching private
        file therefore allows a later atomic save even while Qt's own status stays sticky.
        """
        try:
            stored = parse_ini(read_limited(self._snapshot_path))
        except (OSError, ProfileFormatError):
            return False
        held: dict[str, object] = {name: self._qs.value(name) for name in self._qs.allKeys()}
        return not stored.refused and held == stored.entries
