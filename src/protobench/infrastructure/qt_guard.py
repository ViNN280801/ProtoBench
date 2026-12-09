"""Process-wide guards around ``QSettings`` (architecture A59).

PySide6 decodes a ``@Variant(...PySide::PyObjectWrapper...)`` value of any settings file with
``pickle.loads``, looked up once, on first use, and kept (measured with PySide6 6.9.3). The
pre-parser protects the program's own file at start, but ``QSettings`` also reads Qt's own
settings (the file dialog reads ``QSettings(UserScope, "QtProject")``) and re-reads a file
changed on disk at the next ``sync()``. So, before the first ``QSettings`` exists:

- :func:`install_pickle_guard` puts a refusing function in place of ``pickle.loads`` for the
  time of one decode in memory, which makes PySide take it, and puts the real function back:
  the rest of the process (``multiprocessing``, any library that unpickles) works as before;
- :func:`use_private_qt_folder` points Qt's settings files (per-user and system scope) to a
  private folder of the program and runs the settings scan over it.

Qt's own streaming of a Python object (item drag and drop, the clipboard, ``QDataStream``)
reads ``None`` after the guard: carry plain types (str, int, bytes) in item data.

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
        self.refused = 0
        self.probing = False
        self.probe_calls = 0

    def refuse(self, *_args: object, **_kwargs: object) -> None:
        """The stand-in for ``pickle.loads``: decode nothing, give ``None``.

        A decode of the self-check is counted apart and not logged.
        """
        if self.probing:
            self.probe_calls += 1
            return
        self.refused += 1
        _log.warning("a pickled settings value was refused")


GUARD = _Guard()


def install_pickle_guard() -> None:
    """Make PySide use a refusing ``pickle.loads`` and put the real one back.

    The stand-in is in place only while a variant is decoded in memory (the first decode is
    where PySide takes the function). Raise :class:`PickleGuardError` when that variant still
    unpickles: some code decoded a pickled value before the guard. Safe to call twice: PySide
    keeps the stand-in, the decode finds it again. Call it before another thread unpickles.
    """
    data = QByteArray()
    writer = QDataStream(data, QIODevice.OpenModeFlag.WriteOnly)
    writer.writeQVariant(_Probe())
    real = pickle.loads
    before = GUARD.probe_calls
    pickle.loads = GUARD.refuse
    GUARD.probing = True
    try:
        value: object = QDataStream(data, QIODevice.OpenModeFlag.ReadOnly).readQVariant()
    finally:
        GUARD.probing = False
        pickle.loads = real
    if isinstance(value, _Probe) or GUARD.probe_calls == before:
        raise PickleGuardError("PySide does not use the pickle guard")


def use_private_qt_folder(folder: Path) -> list[Path]:
    """Point Qt's per-user and system settings files to ``folder`` and scan it.

    Both formats and both scopes (per-user and system) read and write ``folder``: one folder
    is enough, a file found through both scopes is the same file for Qt. The INI format moves
    on every OS; the native format moves on Linux only, where it is an INI file too (Windows
    and macOS ignore ``setPath`` of the native format). Return the files the scan changed; an
    ``OSError`` of the scan is logged and ignored (the pickle guard still
    holds).
    """
    for fmt in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):
        for scope in (QSettings.Scope.UserScope, QSettings.Scope.SystemScope):
            QSettings.setPath(fmt, scope, str(folder))
    try:
        changed = check_qt_folder(folder)
    except OSError as exc:
        _log.warning("Qt settings folder %s: %s", folder, exc)
        return []
    for path in changed:
        _log.warning("Qt settings file %s: refused entries removed", path)
    return changed
