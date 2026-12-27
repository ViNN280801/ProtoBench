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
from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from support import needs_read_denial

from protobench import app as app_module
from protobench.application.devices.aliases import ALIASES, AliasRegistry, Fingerprint
from protobench.application.settings import app_keys
from protobench.application.themes import load_theme
from protobench.domain.devices import ChannelKind, DeviceKey
from protobench.infrastructure import qt_guard
from protobench.infrastructure.profile_ini import parse_ini
from protobench.domain.validation import Issue, issue
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.splash import Splash
from protobench.resource_files import read_resource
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


class ShortWatchdog:
    """Keep a broken event-loop test bounded while allowing its first paint to run."""

    @staticmethod
    def singleShot(msec: int, context: QObject, callback: Callable[[], None]) -> None:  # noqa: N802
        QTimer.singleShot(100 if msec == 60_000 else msec, context, callback)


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
    ctx = app_module.build(app, tmp_path / "fresh.ini")
    assert ctx.startup_issues == ()
    assert ctx.version == version()
    assert ctx.settings_path == tmp_path / "fresh.ini"
    assert ctx.translator.language in app_keys.LANGUAGES
    assert ctx.themes.choice == ctx.themes.theme.id == "lagoon"
    assert ctx.licences
    assert ctx.licence_text(ctx.licences[0].text)


def test_build_reports_a_refused_file(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "bad.ini"
    path.write_bytes(b"\xff\xfe not utf-8 \x00")
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = app_module.build(app, path)
    assert ctx.startup_issues == (issue("settings.startup.reset"),)
    assert ctx.issue_text(ctx.startup_issues[0]) == ctx.t("settings.startup.reset")
    assert list(tmp_path.glob("bad.ini.rejected-*"))


def test_build_reports_dropped_entries(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "extra.ini"
    path.write_text('[ui]\ntheme="dark"\nbogus="1"\n', "utf-8")
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = app_module.build(app, path)
    assert ctx.startup_issues == (issue("settings.startup.dropped", count=1),)
    assert ctx.settings.get(app_keys.THEME) == "dark"
    assert ctx.themes.choice == "dark"


def test_build_applies_stored_language(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "ru.ini"
    path.write_text('[ui]\nlanguage="ru"\n', "utf-8")
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = app_module.build(app, path)
    assert ctx.translator.language == "ru"
    assert ctx.t("common.close") != "Close"


def test_main_version_prints_and_returns_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert app_module.main(["--version"]) == 0
    assert capsys.readouterr().out == version() + "\n"


def test_main_check_start_failure_returns_nonzero_with_a_diagnostic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_args: argparse.Namespace, _started: float) -> int:
        raise RuntimeError("injected startup failure")

    monkeypatch.setattr(app_module, "run", fail)
    assert app_module.main(["--check-start"]) != 0
    diagnostic = capsys.readouterr().err
    assert app_module.CHECK_START_FAILED in diagnostic
    assert "RuntimeError: injected startup failure" in diagnostic


def test_main_regular_start_failure_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_args: argparse.Namespace, _started: float) -> int:
        raise RuntimeError("ordinary startup failure")

    monkeypatch.setattr(app_module, "run", fail)
    with pytest.raises(RuntimeError, match="ordinary startup failure"):
        app_module.main([])


CHECK_START_FAILURE_SCRIPT = """
import sys
from protobench import app

def fail(_args, _started):
    raise RuntimeError("windowed startup failure")

app.run = fail
sys.stdout = None
sys.stderr = None
sys.exit(app.main(["--check-start"]))
"""


def test_windowed_check_start_failure_is_prompt_and_diagnostic() -> None:
    result = subprocess.run(
        [sys.executable, "-c", CHECK_START_FAILURE_SCRIPT],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    assert result.returncode != 0
    assert app_module.CHECK_START_FAILED in result.stderr
    assert "RuntimeError: windowed startup failure" in result.stderr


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
    assert "simulator=ok protocol=ok" in out
    assert RecordingTimer.shots == [60_000]
    assert len(windows) == 1
    assert not windows[0].isVisible()
    windows[0].close()


def test_run_check_start_reports_a_qt_slot_failure_without_waiting(
    qtbot: QtBot,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    no_confirm: None,
) -> None:
    class FailingWindow(MainWindow):
        def show(self) -> None:
            QTimer.singleShot(0, self, self.fail_during_paint)
            super().show()

        def fail_during_paint(self) -> None:
            raise RuntimeError("event-loop startup failure")

    monkeypatch.setattr(app_module, "QTimer", ShortWatchdog)
    monkeypatch.setattr(app_module, "MainWindow", FailingWindow)
    args = argparse.Namespace(settings_file=tmp_path / "check.ini", check_start=True, version=False)

    code = app_module.run(args, time.perf_counter())
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    assert code == 1
    diagnostic = capsys.readouterr().err
    assert app_module.CHECK_START_FAILED in diagnostic
    assert "RuntimeError: event-loop startup failure" in diagnostic


def test_run_check_start_without_python_stdout_uses_the_output_descriptor(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_confirm: None,
) -> None:
    written: list[tuple[int, str]] = []

    def write(fd: int, data: bytes) -> int:
        written.append((fd, data.decode("utf-8")))
        return len(data)

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(os, "write", write)
    # Keep the normal startup watchdog. First paint can take longer than
    # 100 ms under load and this test checks output delivery.
    args = argparse.Namespace(settings_file=tmp_path / "check.ini", check_start=True, version=False)

    code = app_module.run(args, time.perf_counter())
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    assert code == 0
    assert any(fd == 1 and text.startswith(app_module.CHECK_START_OK) for fd, text in written)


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

    def spy(app: QApplication, path: Path) -> UiContext:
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


def test_check_start_flushes_dirty_aliases_before_the_final_sync(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_confirm: None,
) -> None:
    monkeypatch.setattr(app_module, "QTimer", RecordingTimer)
    events: list[tuple[str, str]] = []
    device_key = DeviceKey("path", "COM17")

    class DirtyAliases(MainWindow):
        def __init__(self, ctx: UiContext) -> None:
            super().__init__(ctx)

            def changed(name: str) -> None:
                if name == ALIASES.name:
                    events.append(("alias", ctx.settings.get(ALIASES)))

            ctx.settings.subscribe(changed)
            real_sync = ctx.settings.sync

            def sync() -> Issue | None:
                events.append(("sync", ""))
                return real_sync()

            monkeypatch.setattr(ctx.settings, "sync", sync)
            assert ctx.aliases is not None
            ctx.aliases.rename(ChannelKind.SERIAL, device_key, "Bench", Fingerprint("COM17"), 1)
            ctx.aliases.observe(ChannelKind.SERIAL, (device_key,), 2)
            events.clear()

    monkeypatch.setattr(app_module, "MainWindow", DirtyAliases)
    args = argparse.Namespace(settings_file=tmp_path / "check.ini", check_start=True, version=False)
    assert app_module.run(args, time.perf_counter()) == 0

    # The alias flush syncs immediately, then the main window performs its final sync.
    assert [kind for kind, _value in events] == ["alias", "sync", "sync"]
    registry = AliasRegistry.from_json(events[0][1])
    record = registry.get(ChannelKind.SERIAL, device_key)
    assert record is not None and record.last_seen == 2
    entries = parse_ini((tmp_path / "check.ini").read_bytes()).entries
    persisted = AliasRegistry.from_json(entries[ALIASES.name])
    record = persisted.get(ChannelKind.SERIAL, device_key)
    assert record is not None and record.last_seen == 2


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


@pytest.mark.parametrize("kind", ["directory", pytest.param("unreadable", marks=needs_read_denial)])
def test_build_with_an_unusable_settings_path_starts_on_defaults(
    qtbot: QtBot, tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "s.ini"
    if kind == "directory":
        path.mkdir()
    else:
        path.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
        path.chmod(0)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    try:
        ctx = app_module.build(app, path)
        assert [i.code for i in ctx.startup_issues] == ["settings.startup.unreadable"]
        assert ctx.issue_text(ctx.startup_issues[0])
        assert ctx.settings.get(app_keys.THEME) == app_keys.THEME.default
        ctx.settings.set(app_keys.THEME, "dark")
        assert ctx.settings.get(app_keys.THEME) == "dark"
        assert ctx.settings.sync() is None
    finally:
        if kind == "unreadable":
            path.chmod(0o644)
    assert path.is_dir() if kind == "directory" else path.read_text(encoding="utf-8")


def test_run_installs_the_guard_first_and_uses_the_real_private_folder(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_confirm: None
) -> None:
    """The guard comes before ``QApplication`` and the private folder; a normal start (not
    ``--check-start``) points Qt to ``<config>/qt``; the splash shows before ``build()``."""
    import pickle

    real_loads = pickle.loads
    order: list[str] = []
    real_instance = QApplication.instance
    real_guard = qt_guard.install_pickle_guard
    real_build = app_module.build
    real_start = Splash.start

    def guard() -> None:
        order.append("guard")
        real_guard()

    def instance() -> object:
        order.append("app")
        return real_instance()

    def folder(path: Path) -> list[Path]:
        order.append(f"folder {path}")
        return []

    def build(app: QApplication, path: Path) -> UiContext:
        order.append("build")
        return real_build(app, path)

    def start(splash: object) -> None:
        order.append("splash")
        real_start(splash)  # type: ignore[arg-type]

    monkeypatch.setattr(app_module, "install_pickle_guard", guard)
    monkeypatch.setattr(QApplication, "instance", staticmethod(instance))
    monkeypatch.setattr(app_module, "use_private_qt_folder", folder)
    monkeypatch.setattr(app_module, "build", build)
    monkeypatch.setattr(Splash, "start", start)
    monkeypatch.setattr(app_module, "config_dir", lambda: tmp_path / "cfg")
    monkeypatch.setattr(QApplication, "exec", lambda _self: 0)
    args = argparse.Namespace(settings_file=tmp_path / "s.ini", check_start=False, version=False)
    try:
        assert app_module.run(args, time.perf_counter()) == 0
    finally:
        for widget in real_instance().topLevelWidgets():  # type: ignore[union-attr]
            widget.close()
    first = [step for i, step in enumerate(order) if step != "app" or order.index("app") == i]
    assert first == ["guard", "app", f"folder {tmp_path / 'cfg' / 'qt'}", "splash", "build"]
    assert pickle.loads is real_loads


def test_run_check_start_uses_a_scratch_private_folder(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_confirm: None
) -> None:
    folders: list[Path] = []
    monkeypatch.setattr(app_module, "use_private_qt_folder", folders.append)
    monkeypatch.setattr(app_module, "QTimer", RecordingTimer)
    monkeypatch.setattr(app_module, "config_dir", lambda: tmp_path / "cfg")
    args = argparse.Namespace(settings_file=tmp_path / "check.ini", check_start=True, version=False)
    assert app_module.run(args, time.perf_counter()) == 0
    assert len(folders) == 1
    assert folders[0].name == "qt"
    assert folders[0].parent.name.startswith("protobench-check-")


def test_splash_choices_read_the_stored_language_and_theme(tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    path.write_text('[ui]\nlanguage="ru"\ntheme="ocean"\n', "utf-8")
    assert app_module.splash_choices(path) == ("ru", "ocean")
    path.write_text('[ui]\nlanguage="xx"\ntheme="nope"\n', "utf-8")
    assert app_module.splash_choices(path) == (None, None)
    path.write_bytes(b"\xff\xfe")
    assert app_module.splash_choices(path) == (None, None)
    assert app_module.splash_choices(tmp_path / "missing.ini") == (None, None)
    assert app_module.splash_choices(tmp_path) == (None, None)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_splash_choices_refuse_a_fifo(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe.ini"
    mkfifo = getattr(os, "mkfifo", None)
    if mkfifo is None:
        pytest.skip("no named pipes")
    mkfifo(fifo)
    assert app_module.splash_choices(fifo) == (None, None)


def test_splash_choices_survive_an_unreadable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "s.ini"
    path.write_text('[ui]\nlanguage="ru"\n', "utf-8")

    def refuse(_path: Path) -> bytes:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(app_module, "read_limited", refuse)
    assert app_module.splash_choices(path) == (None, None)


def test_splash_uses_the_new_profile_theme_and_honors_explicit_system(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.ini"
    monkeypatch.setattr(app_module, "os_prefers_dark", lambda: True)
    for theme_id in ("lagoon", "dark"):
        splash = app_module.make_splash(path)
        qtbot.addWidget(splash)
        expected = load_theme(read_resource("themes", f"{theme_id}.toml"), theme_id)
        assert splash._colors == expected.colors
        path.write_text("[ui]\ntheme=system\n", "utf-8")


def test_splash_and_window_parse_each_catalogue_once(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.i18n.catalogue import Catalogue, load_catalogue

    path = tmp_path / "settings.ini"
    path.write_text("[ui]\nlanguage=ru\n", "utf-8")
    languages: list[str] = []

    def read(*parts: str) -> bytes:
        data = read_resource(*parts)
        # Supply fresh but valid dictionary contents independently of test order.
        return data + b"\n# instance\n" if parts[0] == "locales" else data

    def record(data: bytes) -> Catalogue:
        catalogue = load_catalogue(data)
        languages.append(catalogue.language)
        return catalogue

    monkeypatch.setattr(app_module, "read_resource", read)
    monkeypatch.setattr(app_module, "load_catalogue", record)
    qtbot.addWidget(app_module.make_splash(path))
    assert sorted(languages) == sorted(app_keys.LANGUAGES)
    assert app_module.load_catalogues().keys() == set(app_keys.LANGUAGES)
    assert sorted(languages) == sorted(app_keys.LANGUAGES)


def test_make_splash_uses_the_stored_language_and_theme(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    path.write_text('[ui]\nlanguage="ru"\ntheme="ocean"\n', "utf-8")
    splash = app_module.make_splash(path)
    qtbot.addWidget(splash)
    assert splash.accessibleName() == "ProtoBench"
    assert splash._version.startswith("\u0412\u0435\u0440\u0441\u0438\u044f ")  # pyright: ignore[reportPrivateUsage]
    assert version() in splash._version  # pyright: ignore[reportPrivateUsage]
    ocean = load_theme(read_resource("themes", "ocean.toml"), "ocean")
    assert splash._colors == ocean.colors  # pyright: ignore[reportPrivateUsage]


def test_build_keeps_unknown_keys_of_a_newer_settings_file(qtbot: QtBot, tmp_path: Path) -> None:
    """``build()`` passes the current format: a file of a newer version keeps its keys."""
    path = tmp_path / "newer.ini"
    path.write_text('[meta]\nformat="2"\n\n[ui]\nnew_feature="on"\ntheme="dark"\n', "utf-8")
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = app_module.build(app, path)
    assert ctx.startup_issues == ()
    assert "new_feature" in path.read_text("utf-8")
    assert not list(tmp_path.glob("newer.ini.rejected-*"))


def test_make_splash_installs_the_application_icon(qtbot: QtBot, tmp_path: Path) -> None:
    splash = app_module.make_splash(tmp_path / "fresh.ini")
    try:
        app = QApplication.instance()
        assert isinstance(app, QApplication)
        assert not app.windowIcon().isNull()
        assert not app.windowIcon().pixmap(16, 16).isNull()
        assert not app.windowIcon().pixmap(256, 256).isNull()
    finally:
        splash.finish()


def test_check_start_rejects_bad_simulator_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.infrastructure.transports.loopback import LoopbackBackend

    monkeypatch.setattr(LoopbackBackend, "read", lambda *_: None)
    with pytest.raises(RuntimeError, match="simulator exchange failed"):
        app_module._check_simulator()


def test_check_start_rejects_a_raw_echo_in_place_of_protocol_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from protobench.domain.transport import Chunk
    from protobench.infrastructure.transports.loopback import LoopbackBackend

    original = LoopbackBackend.read
    received: list[bytes] = []

    def read(backend: LoopbackBackend, size: int, timeout: float) -> Chunk | None:
        reply = original(backend, size, timeout)
        if reply is not None:
            received.append(reply.data)
        return reply if len(received) == 1 else Chunk(b"Q")

    monkeypatch.setattr(LoopbackBackend, "read", read)
    with pytest.raises(RuntimeError, match="simulator exchange failed"):
        app_module._check_simulator()
    assert received == [b"\x00\x16[\xff", b"Q*{\r"]
