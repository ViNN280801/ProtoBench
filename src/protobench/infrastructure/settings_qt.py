"""``QSettings`` store: the production :class:`~protobench.application.ports.SettingsStore`.

Open it only on a file that :func:`protobench.infrastructure.profile_ini.check_settings_file`
has checked: ``QSettings`` unpickles ``@Variant`` values while it loads the file. Creating a
store also installs the pickle guard, so a store made without ``protobench.app.run`` is
guarded too.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings

from protobench.application.ports import SyncStatus
from protobench.application.settings.profile import ProfileFormatError
from protobench.infrastructure.profile_ini import parse_ini, read_limited
from protobench.infrastructure.qt_guard import install_pickle_guard

_STATUS = {
    QSettings.Status.NoError: SyncStatus.OK,
    QSettings.Status.AccessError: SyncStatus.ACCESS_ERROR,
    QSettings.Status.FormatError: SyncStatus.FORMAT_ERROR,
}


class QSettingsStore:
    """Text values in an INI file through ``QSettings`` (IniFormat)."""

    def __init__(self, path: Path) -> None:
        install_pickle_guard()
        self._path = path
        self._qs = QSettings(str(path), QSettings.Format.IniFormat)

    @property
    def path(self) -> Path:
        """The INI file."""
        return self._path

    def read(self, name: str) -> str | None:
        value: object = self._qs.value(name)
        return value if isinstance(value, str) else None

    def write(self, name: str, text: str) -> None:
        self._qs.setValue(name, text)

    def remove(self, name: str) -> None:
        self._qs.remove(name)

    def names(self) -> list[str]:
        return list(self._qs.allKeys())

    def sync(self) -> SyncStatus:
        self._qs.sync()
        status = _STATUS[self._qs.status()]
        if status is SyncStatus.OK or self._file_holds_all():
            return SyncStatus.OK
        return status

    def _file_holds_all(self) -> bool:
        """Whether the file holds exactly what ``QSettings`` holds.

        ``QSettings`` keeps the first error until the object is destroyed, so after one
        failure every later ``sync`` reports it too, even when the file works again; the file
        decides then. A missing file holds no keys.
        """
        path = self._path
        if path.exists() and not path.is_file():
            return False
        try:
            stored = parse_ini(read_limited(path) if path.exists() else b"")
        except (OSError, ProfileFormatError):
            return False
        held: dict[str, object] = {name: self._qs.value(name) for name in self._qs.allKeys()}
        return not stored.refused and held == stored.entries
