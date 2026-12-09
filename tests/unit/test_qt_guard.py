"""The process-wide guards of ``QSettings`` (A59), in this process.

``QSettings.setPath`` and the function PySide binds for unpickling are process-wide, so the
steps that change them for real run in their own processes in ``tests/security``. Here the
guard is tested through its stand-in, the real ``pickle.loads`` it must leave in place, and a
fake ``QSettings`` for ``use_private_qt_folder``.
"""

from __future__ import annotations

import logging
import pickle
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QDataStream, QSettings

from protobench.infrastructure import qt_guard
from protobench.infrastructure.qt_guard import (
    GUARD,
    PickleGuardError,
    install_pickle_guard,
    use_private_qt_folder,
)

REFUSED = "a pickled settings value was refused"


class Payload:
    """A value whose pickle opens (creates) a marker file when it is unpickled."""

    def __init__(self, marker: Path) -> None:
        self.marker = marker

    def __reduce__(self) -> tuple[object, tuple[str, str]]:
        return (open, (str(self.marker), "w"))


def stand_in(guard: qt_guard._Guard) -> Callable[..., object]:
    """The stand-in as PySide holds it: a function whose result is whatever it returns."""
    return guard.refuse


def messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == qt_guard.__name__]


def test_the_stand_in_refuses_logs_and_counts(caplog: pytest.LogCaptureFixture) -> None:
    guard = qt_guard._Guard()
    with caplog.at_level(logging.WARNING, logger=qt_guard.__name__):
        assert stand_in(guard)(b"data", fix_imports=True) is None
    assert (guard.refused, guard.probe_calls) == (1, 0)
    assert messages(caplog) == [REFUSED]


def test_the_stand_in_does_not_log_or_count_a_probe_decode(
    caplog: pytest.LogCaptureFixture,
) -> None:
    guard = qt_guard._Guard()
    guard.probing = True
    with caplog.at_level(logging.WARNING, logger=qt_guard.__name__):
        assert stand_in(guard)(b"data") is None
    assert (guard.refused, guard.probe_calls) == (0, 1)
    assert messages(caplog) == []


def test_the_guard_leaves_the_real_pickle_loads_in_place(
    caplog: pytest.LogCaptureFixture,
) -> None:
    real = pickle.loads
    refused = GUARD.refused
    with caplog.at_level(logging.DEBUG, logger=qt_guard.__name__):
        install_pickle_guard()
        assert pickle.loads is real
        install_pickle_guard()  # a second call runs the probe again and passes
    assert pickle.loads is real
    assert pickle.loads(pickle.dumps({"a": [1, 2]})) == {"a": [1, 2]}
    assert GUARD.probing is False
    assert GUARD.refused == refused  # the probe is not a refusal
    assert messages(caplog) == []  # and is not logged as one


def test_a_pickled_value_is_still_refused_and_the_refusal_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    marker = tmp_path / "PWNED"
    written = tmp_path / "written.ini"
    writer = QSettings(str(written), QSettings.Format.IniFormat)
    writer.setValue("ui/theme", Payload(marker))
    writer.sync()
    evil = tmp_path / "evil.ini"  # another name: Qt keeps a parsed file by its name
    evil.write_bytes(written.read_bytes())
    assert b"@Variant(" in evil.read_bytes()
    marker.unlink(missing_ok=True)
    install_pickle_guard()
    refused = GUARD.refused
    with caplog.at_level(logging.WARNING, logger=qt_guard.__name__):
        value = QSettings(str(evil), QSettings.Format.IniFormat).value("ui/theme")
    assert value is None
    assert not marker.exists()
    assert GUARD.refused == refused + 1
    assert messages(caplog) == [REFUSED]


def test_a_guard_that_pyside_does_not_use_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_pickle_guard()  # PySide now holds the stand-in of the real guard
    real = pickle.loads
    other = qt_guard._Guard()
    monkeypatch.setattr(qt_guard, "GUARD", other)
    with pytest.raises(PickleGuardError, match="does not use the pickle guard"):
        install_pickle_guard()
    assert pickle.loads is real
    assert other.probing is False


def test_a_probe_that_unpickles_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    class RealDecode(QDataStream):
        """A stream that calls the stand-in and still gives the real object back."""

        def readQVariant(self) -> object:  # noqa: N802 - the Qt name
            qt_guard.GUARD.refuse(b"")
            return qt_guard._Probe()

    real = pickle.loads
    install_pickle_guard()
    monkeypatch.setattr(qt_guard, "QDataStream", RealDecode)
    with pytest.raises(PickleGuardError):
        install_pickle_guard()
    assert pickle.loads is real
    assert GUARD.probing is False


class FakeQSettings:
    """Records ``setPath`` instead of changing the process."""

    Format = QSettings.Format
    Scope = QSettings.Scope
    calls: list[tuple[QSettings.Format, QSettings.Scope, str]] = []

    @staticmethod
    def setPath(fmt: QSettings.Format, scope: QSettings.Scope, path: str) -> None:  # noqa: N802
        FakeQSettings.calls.append((fmt, scope, path))


@pytest.fixture
def fake_qsettings(monkeypatch: pytest.MonkeyPatch) -> type[FakeQSettings]:
    FakeQSettings.calls = []
    monkeypatch.setattr(qt_guard, "QSettings", FakeQSettings)
    return FakeQSettings


def test_the_private_folder_is_set_for_both_formats_and_both_scopes(
    tmp_path: Path, fake_qsettings: type[FakeQSettings]
) -> None:
    assert use_private_qt_folder(tmp_path / "qt") == []
    folder = str(tmp_path / "qt")
    assert sorted(fake_qsettings.calls, key=repr) == sorted(
        [
            (QSettings.Format.NativeFormat, QSettings.Scope.UserScope, folder),
            (QSettings.Format.NativeFormat, QSettings.Scope.SystemScope, folder),
            (QSettings.Format.IniFormat, QSettings.Scope.UserScope, folder),
            (QSettings.Format.IniFormat, QSettings.Scope.SystemScope, folder),
        ],
        key=repr,
    )


def test_the_scan_of_the_private_folder_reports_what_it_changed(
    tmp_path: Path, fake_qsettings: type[FakeQSettings], caplog: pytest.LogCaptureFixture
) -> None:
    conf = tmp_path / "QtProject.conf"
    conf.write_text("[FileDialog]\nshortcuts=file:, file:///u\nbad=@ByteArray(x)\n", "utf-8")
    with caplog.at_level(logging.WARNING, logger=qt_guard.__name__):
        assert use_private_qt_folder(tmp_path) == [conf]
    assert messages(caplog) == [f"Qt settings file {conf}: refused entries removed"]
    assert conf.read_text("utf-8") == "[FileDialog]\nshortcuts=file:, file:///u\n"


def test_an_unreadable_private_folder_is_logged_and_ignored(
    tmp_path: Path,
    fake_qsettings: type[FakeQSettings],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(_folder: Path) -> list[Path]:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(qt_guard, "check_qt_folder", broken)
    with caplog.at_level(logging.WARNING, logger=qt_guard.__name__):
        assert use_private_qt_folder(tmp_path) == []
    assert len(fake_qsettings.calls) == 4
    assert messages(caplog) == [f"Qt settings folder {tmp_path}: [Errno 13] Permission denied"]
