"""Process-wide guards around ``QSettings`` (architecture A59).

PySide6 decodes a ``@Variant(...PySide::PyObjectWrapper...)`` value of any settings file with
``pickle.loads``, looked up once, on first use, and kept (measured with PySide6 6.9.3). The
pre-parser protects the program's own file at start, but ``QSettings`` also reads Qt's own
settings (the file dialog reads ``QSettings(UserScope, "QtProject")``) and re-reads a file
changed on disk at the next ``sync()``. So, before the first ``QSettings`` exists:

- :func:`install_pickle_guard` puts a refusing function in place of ``pickle.loads`` and
  proves, with a value decoded in memory, that PySide took it;
- :func:`use_private_qt_folder` points Qt's per-user settings files to a private folder of
  the program and runs the settings scan over it.

The file dialog's settings are always in the native format (that constructor ignores
``QSettings.setDefaultFormat``). On Linux the native format is an INI file, ``QtProject.conf``,
which the private folder holds. On Windows (the ``HKEY_CURRENT_USER`` registry) and macOS
(CFPreferences) ``QSettings.setPath`` cannot move the native store, so there the pickle guard
is the only protection of the file dialog's settings.
"""

from __future__ import annotations

import logging
import pickle
from pathlib import Path

from PySide6.QtCore import QByteArray, QDataStream, QIODevice, QSettings

from protobench.infrastructure.profile_ini import check_qt_folder

_log = logging.getLogger(__name__)
QT_FOLDER = "qt"
"""Name of the private folder of Qt's own settings files, inside the configuration folder."""


class _Probe:
    """A harmless object whose pickle the self-check decodes."""


class PickleGuardError(RuntimeError):
    """PySide already holds the real ``pickle.loads``: the guard cannot take effect."""


class _Guard:
    def __init__(self) -> None:
        self.installed = False
        self.refused = 0

    def refuse(self, *_args: object, **_kwargs: object) -> None:
        """The stand-in for ``pickle.loads``: decode nothing, give ``None``."""
        self.refused += 1
        _log.warning("a pickled settings value was refused")


GUARD = _Guard()


def install_pickle_guard() -> None:
    """Replace ``pickle.loads`` for the process and check that PySide uses the stand-in.

    Raise :class:`PickleGuardError` when a variant decoded in memory still unpickles (some
    code read a pickled value before the guard). Safe to call twice.
    """
    if not GUARD.installed:
        pickle.loads = GUARD.refuse
        GUARD.installed = True
    if pickle.loads != GUARD.refuse:  # a bound method is a new object on each access
        raise PickleGuardError("pickle.loads was replaced after the guard")
    data = QByteArray()
    writer = QDataStream(data, QIODevice.OpenModeFlag.WriteOnly)
    writer.writeQVariant(_Probe())
    before = GUARD.refused
    value: object = QDataStream(data, QIODevice.OpenModeFlag.ReadOnly).readQVariant()
    if isinstance(value, _Probe) or GUARD.refused == before:
        raise PickleGuardError("PySide does not use the pickle guard")


def use_private_qt_folder(folder: Path) -> list[Path]:
    """Point Qt's per-user settings files to ``folder`` and scan it.

    The INI format moves on every OS; the native format moves on Linux only, where it is an
    INI file too (Windows and macOS ignore ``setPath`` of the native format). Return the files
    the scan changed; an ``OSError`` of the scan is logged and ignored (the pickle guard still
    holds).
    """
    for fmt in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):
        QSettings.setPath(fmt, QSettings.Scope.UserScope, str(folder))
    try:
        changed = check_qt_folder(folder)
    except OSError as exc:
        _log.warning("Qt settings folder %s: %s", folder, exc)
        return []
    for path in changed:
        _log.warning("Qt settings file %s: refused entries removed", path)
    return changed
