"""``QSettings`` store: the production :class:`~protobench.application.ports.SettingsStore`.

Open it only on a file that :func:`protobench.infrastructure.profile_ini.check_settings_file`
has checked: ``QSettings`` unpickles ``@Variant`` values while it loads the file.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings

from protobench.application.ports import SyncStatus

_STATUS = {
    QSettings.Status.NoError: SyncStatus.OK,
    QSettings.Status.AccessError: SyncStatus.ACCESS_ERROR,
    QSettings.Status.FormatError: SyncStatus.FORMAT_ERROR,
}


class QSettingsStore:
    """Text values in an INI file through ``QSettings`` (IniFormat)."""

    def __init__(self, path: Path) -> None:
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
        # ``QSettings`` keeps the first error until the object is destroyed, so after one
        # failure every later ``sync`` reports it too, even when the file works again.
        return _STATUS[self._qs.status()]
