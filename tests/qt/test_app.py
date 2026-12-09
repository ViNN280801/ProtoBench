"""Composition root: command line, start-up issues, build, --version and --check-start."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench import app as app_module
from protobench.application.settings import app_keys
from protobench.domain.validation import issue
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.version import version

pytestmark = pytest.mark.qt


class RecordingTimer:
    """Stand-in for ``QTimer`` in app.py: remembers the single shots, runs none."""

    shots: list[int] = []

    @staticmethod
    def singleShot(msec: int, _context: object, _callback: object) -> None:  # noqa: N802 - Qt name
        RecordingTimer.shots.append(msec)


class QuickTimeout:
    """Stand-in for ``QTimer``: the long watchdog fires at once instead of after 60 s."""

    @staticmethod
    def singleShot(  # noqa: N802 - Qt name
        _msec: int, _context: object, callback: Callable[[], None]
    ) -> None:
        QTimer.singleShot(0, callback)


@pytest.fixture
def no_confirm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Closing a main window must never open a box."""
    monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)


def test_parse_args_defaults() -> None:
    args = app_module.parse_args([])
    assert args.settings_file is None
    assert args.check_start is False
    assert args.version is False


def test_parse_args_options(tmp_path: Path) -> None:
    args = app_module.parse_args(["--settings-file", str(tmp_path / "x.ini"), "--check-start"])
    assert args.settings_file == tmp_path / "x.ini"
    assert args.check_start is True
    assert app_module.parse_args(["--version"]).version is True


def test_parse_args_unknown_option_exits() -> None:
    with pytest.raises(SystemExit) as info:
        app_module.parse_args(["--no-such-option"])
    assert info.value.code == 2


def test_startup_issues_cases() -> None:
    dropped = (issue("profile.error.unknown_key", "a", key="a"),)
    format_error = issue("profile.error.encoding")
    assert app_module.startup_issues((), None) == ()
    assert app_module.startup_issues(dropped, None) == (issue("settings.startup.dropped", count=1),)
    assert app_module.startup_issues(dropped, format_error) == (issue("settings.startup.reset"),)
    assert app_module.startup_issues((), format_error) == (issue("settings.startup.reset"),)


def test_load_catalogues_has_every_language() -> None:
    assert set(app_module.load_catalogues()) == set(app_keys.LANGUAGES)


def test_build_with_clean_file(qtbot: QtBot, tmp_path: Path) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx, splash = app_module.build(app, tmp_path / "fresh.ini")
    splash.close()
    assert ctx.startup_issues == ()
    assert ctx.version == version()
    assert ctx.settings_path == tmp_path / "fresh.ini"
    assert ctx.translator.language in app_keys.LANGUAGES
    assert ctx.themes.theme.id in {"light", "dark"} or ctx.themes.choice != "system"
    assert ctx.licences
    assert ctx.licence_text(ctx.licences[0].text)


def test_build_reports_a_refused_file(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "bad.ini"
    path.write_bytes(b"\xff\xfe not utf-8 \x00")
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx, splash = app_module.build(app, path)
    splash.close()
    assert ctx.startup_issues == (issue("settings.startup.reset"),)
    assert ctx.issue_text(ctx.startup_issues[0]) == ctx.t("settings.startup.reset")
    assert list(tmp_path.glob("bad.ini.rejected-*"))


def test_build_reports_dropped_entries(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "extra.ini"
    path.write_text('[ui]\ntheme="dark"\nbogus="1"\n', "utf-8")
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx, splash = app_module.build(app, path)
    splash.close()
    assert ctx.startup_issues == (issue("settings.startup.dropped", count=1),)
    assert ctx.settings.get(app_keys.THEME) == "dark"
    assert ctx.themes.choice == "dark"


def test_build_applies_stored_language(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "ru.ini"
    path.write_text('[ui]\nlanguage="ru"\n', "utf-8")
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx, splash = app_module.build(app, path)
    splash.close()
    assert ctx.translator.language == "ru"
    assert ctx.t("common.close") != "Close"


def test_main_version_prints_and_returns_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert app_module.main(["--version"]) == 0
    assert capsys.readouterr().out == version() + "\n"


def test_python_dash_m_prints_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "protobench", "--version"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    assert result.returncode == 0
    assert result.stdout == version() + "\n"


def test_run_check_start_prints_ok_and_exits_zero(
    qtbot: QtBot,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    no_confirm: None,
) -> None:
    RecordingTimer.shots = []
    monkeypatch.setattr(app_module, "QTimer", RecordingTimer)
    windows: list[MainWindow] = []

    class Recorded(MainWindow):
        def __init__(self, ctx: UiContext) -> None:
            super().__init__(ctx)
            windows.append(self)

    monkeypatch.setattr(app_module, "MainWindow", Recorded)
    args = argparse.Namespace(settings_file=tmp_path / "check.ini", check_start=True, version=False)
    code = app_module.run(args, time.perf_counter())
    assert code == 0
    out = capsys.readouterr().out
    assert out.startswith(app_module.CHECK_START_OK)
    assert "first_paint_ms=" in out
    assert RecordingTimer.shots == [60_000]
    assert len(windows) == 1
    assert not windows[0].isVisible()
    windows[0].close()


def test_run_check_start_watchdog_gives_code_three(
    qtbot: QtBot,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    no_confirm: None,
) -> None:
    monkeypatch.setattr(app_module, "QTimer", QuickTimeout)
    windows: list[MainWindow] = []

    class Recorded(MainWindow):
        def __init__(self, ctx: UiContext) -> None:
            super().__init__(ctx)
            windows.append(self)

    monkeypatch.setattr(app_module, "MainWindow", Recorded)
    args = argparse.Namespace(settings_file=tmp_path / "check.ini", check_start=True, version=False)
    assert app_module.run(args, time.perf_counter()) == 3
    assert app_module.CHECK_START_OK not in capsys.readouterr().out
    windows[0].first_painted.disconnect()
    windows[0].close()


def test_run_check_start_without_settings_file_uses_scratch_folder(
    qtbot: QtBot,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    no_confirm: None,
) -> None:
    RecordingTimer.shots = []
    monkeypatch.setattr(app_module, "QTimer", RecordingTimer)
    seen: list[Path] = []
    real_build = app_module.build

    def spy(app: QApplication, path: Path) -> tuple[UiContext, object]:
        seen.append(path)
        return real_build(app, path)

    monkeypatch.setattr(app_module, "build", spy)
    windows: list[MainWindow] = []

    class Recorded(MainWindow):
        def __init__(self, ctx: UiContext) -> None:
            super().__init__(ctx)
            windows.append(self)

    monkeypatch.setattr(app_module, "MainWindow", Recorded)
    args = argparse.Namespace(settings_file=None, check_start=True, version=False)
    assert app_module.run(args, time.perf_counter()) == 0
    assert seen[0].name == "check.ini"
    assert "protobench-check-" in str(seen[0])
    windows[0].close()


def test_run_check_start_leaves_no_scratch_folder_behind(
    qtbot: QtBot,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    no_confirm: None,
) -> None:
    """Nothing writes the settings after the last sync: a late write of the scratch
    ``check.ini`` (QSettings syncs on destruction) would recreate the removed folder."""
    import gc
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(app_module, "QTimer", RecordingTimer)
    windows: list[MainWindow] = []

    class Recorded(MainWindow):
        def __init__(self, ctx: UiContext) -> None:
            super().__init__(ctx)
            windows.append(self)

    monkeypatch.setattr(app_module, "MainWindow", Recorded)
    args = argparse.Namespace(settings_file=None, check_start=True, version=False)
    assert app_module.run(args, time.perf_counter()) == 0
    window = windows.pop()
    window.close()
    window.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    del window
    gc.collect()
    assert list(tmp_path.glob("protobench-check-*")) == []


def test_python_dash_m_entry_point_in_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import runpy

    monkeypatch.setattr(sys, "argv", ["protobench", "--version"])
    with pytest.raises(SystemExit) as info:
        runpy.run_module("protobench", run_name="__main__")
    assert info.value.code == 0
    assert capsys.readouterr().out == version() + "\n"


def test_main_version_without_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    """A windowed build started without a console has ``sys.stdout = None``."""
    monkeypatch.setattr(sys, "stdout", None)
    assert app_module.main(["--version"]) == 0


@pytest.mark.parametrize("kind", ["directory", "unreadable"])
def test_build_with_an_unusable_settings_path_starts_on_defaults(
    qtbot: QtBot, tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "s.ini"
    if kind == "directory":
        path.mkdir()
    else:
        if os.geteuid() == 0:
            pytest.skip("root reads any file")
        path.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
        path.chmod(0)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    try:
        ctx, splash = app_module.build(app, path)
        splash.close()
        assert [i.code for i in ctx.startup_issues] == ["settings.startup.unreadable"]
        assert ctx.issue_text(ctx.startup_issues[0])
        assert ctx.settings.get(app_keys.THEME) == "system"
        ctx.settings.set(app_keys.THEME, "dark")
        assert ctx.settings.get(app_keys.THEME) == "dark"
        assert ctx.settings.sync() is None
    finally:
        if kind == "unreadable":
            path.chmod(0o644)
    assert path.is_dir() if kind == "directory" else path.read_text(encoding="utf-8")


def test_run_installs_the_pickle_guard_and_the_private_qt_folder(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_confirm: None
) -> None:
    import pickle

    from protobench.infrastructure.qt_guard import GUARD

    folders: list[Path] = []
    monkeypatch.setattr(app_module, "use_private_qt_folder", folders.append)
    monkeypatch.setattr(app_module, "QTimer", RecordingTimer)
    args = argparse.Namespace(settings_file=tmp_path / "check.ini", check_start=True, version=False)
    assert app_module.run(args, time.perf_counter()) == 0
    assert pickle.loads == GUARD.refuse
    assert [f.name for f in folders] == ["qt"]
