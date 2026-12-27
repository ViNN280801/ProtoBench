"""Layout: no clipped text and no widget outside its window, per size, language and theme.

The main window and every page of the settings window are shown at their smallest size and at
1920x1080, in English and Russian, in the light and the dark theme. One more test runs the
main window at its minimum size in a process with ``QT_SCALE_FACTOR=2`` (200 % scaling).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from qt.layout_probe import clipped_widgets

from protobench.application.devices.device_list import DeviceEntry
from protobench.application.settings import app_keys as keys
from protobench.domain.devices import ChannelKind, DeviceInfo, Prop
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MIN_SIZE, MainWindow
from protobench.presentation.session_tab import SessionTab
from protobench.presentation.settings_window import SettingsWindow

pytestmark = pytest.mark.qt

LANGUAGE_IDS = ["en", "ru"]
THEME_IDS = ["light", "dark"]
FULL_HD = QSize(1920, 1080)
SIZES = {"min": None, "full_hd": FULL_HD}
TESTS_DIR = Path(__file__).resolve().parents[1]


def prepare(ctx: UiContext, language: str, theme: str) -> None:
    """Language and theme in force before a window is built."""
    ctx.translator.set_language(language)
    ctx.themes.apply(theme)
    ctx.icons.set_theme(ctx.themes.theme)


def show(qtbot: QtBot, window: MainWindow | SettingsWindow, size: QSize) -> None:
    """Resize, show and let the layout settle."""
    window.resize(size)
    window.show()
    qtbot.waitExposed(window)
    QApplication.processEvents()
    QApplication.processEvents()


def open_details(window: MainWindow) -> SessionTab:
    """Open the existing details frame with enough content to exercise its columns."""
    tab = window.tab_for(window.sessions.sessions[0])
    info = DeviceInfo(
        ChannelKind.SERIAL,
        (),
        "FT232R USB UART with a long device name",
        "COM17",
        "FTDI serial adapter",
        (
            Prop("identity", "vid", "0403", "pyserial"),
            Prop("identity", "pid", "6001", "pyserial"),
            Prop("identity", "manufacturer", "FTDI with a long manufacturer name", "pyserial"),
            Prop("location", "device", "COM17", "pyserial"),
        ),
    )
    tab.show_details()
    tab.details.show_entry(DeviceEntry(ChannelKind.SERIAL, None, info, None, True))
    QApplication.processEvents()
    QApplication.processEvents()
    return tab


@pytest.mark.parametrize("theme", THEME_IDS)
@pytest.mark.parametrize("language", LANGUAGE_IDS)
@pytest.mark.parametrize("size_name", list(SIZES))
def test_main_window_has_no_clipped_widgets(
    qtbot: QtBot, ui_ctx: UiContext, size_name: str, language: str, theme: str
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    prepare(ui_ctx, language, theme)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.new_session()
    window.rename_session(window.sessions.sessions[1], "A fairly long session name for a tab")
    window.tabs.setCurrentIndex(0)
    wanted = SIZES[size_name] or MIN_SIZE
    show(qtbot, window, wanted)
    assert window.size() == wanted
    assert clipped_widgets(window) == []


@pytest.mark.parametrize("theme", THEME_IDS)
@pytest.mark.parametrize("language", LANGUAGE_IDS)
@pytest.mark.parametrize("size_name", list(SIZES))
def test_frame_open_has_no_clipped_widgets(
    qtbot: QtBot, ui_ctx: UiContext, size_name: str, language: str, theme: str
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    prepare(ui_ctx, language, theme)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    wanted = SIZES[size_name] or MIN_SIZE
    show(qtbot, window, wanted)
    tab = open_details(window)

    assert tab.details.isVisible()
    assert tab.details_overlay.isVisible() is (size_name == "min")
    assert clipped_widgets(window) == []


@pytest.mark.parametrize("theme", THEME_IDS)
@pytest.mark.parametrize("language", LANGUAGE_IDS)
@pytest.mark.parametrize("size_name", list(SIZES))
@pytest.mark.parametrize("page", keys.SETTINGS_PAGES)
def test_settings_window_pages_have_no_clipped_widgets(
    qtbot: QtBot, ui_ctx: UiContext, page: str, size_name: str, language: str, theme: str
) -> None:
    prepare(ui_ctx, language, theme)
    window = SettingsWindow(ui_ctx, page=page)
    qtbot.addWidget(window)
    window.show()
    smallest = window.minimumSizeHint().expandedTo(window.minimumSize())
    wanted = SIZES[size_name] or smallest
    show(qtbot, window, wanted)
    assert window.stack.currentIndex() == keys.SETTINGS_PAGES.index(page)
    assert window.width() >= min(wanted.width(), smallest.width())
    assert clipped_widgets(window) == []


@pytest.mark.parametrize("language", LANGUAGE_IDS)
@pytest.mark.parametrize("size_name", list(SIZES))
def test_start_card_is_not_clipped(
    qtbot: QtBot, ui_ctx: UiContext, size_name: str, language: str
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    prepare(ui_ctx, language, "light")
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    show(qtbot, window, SIZES[size_name] or MIN_SIZE)
    tab = window.tab_for(window.sessions.sessions[0])
    assert clipped_widgets(tab) == []


@pytest.mark.parametrize("language", LANGUAGE_IDS)
def test_settings_page_list_fits_at_minimum_size(
    qtbot: QtBot, ui_ctx: UiContext, language: str
) -> None:
    prepare(ui_ctx, language, "light")
    window = SettingsWindow(ui_ctx)
    qtbot.addWidget(window)
    window.show()
    show(qtbot, window, window.minimumSizeHint())
    assert [p for p in clipped_widgets(window) if "settings_nav" in p] == []


def test_probe_reports_a_clipped_button(qtbot: QtBot, ui_ctx: UiContext) -> None:
    """The probe itself: a squeezed button and a label outside the window are found."""
    from PySide6.QtWidgets import QLabel, QPushButton, QWidget

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(200, 100)
    button = QPushButton("A very long button caption indeed", host)
    button.setGeometry(0, 0, 40, 30)
    label = QLabel("outside", host)
    label.setGeometry(150, 60, 120, 30)
    host.show()
    qtbot.waitExposed(host)
    problems = clipped_widgets(host)
    assert any("QPushButton" in p and "needs width" in p for p in problems)
    assert any("QLabel" in p and "outside" in p for p in problems)


SCALE_SCRIPT = textwrap.dedent(
    """
    import json, sys, tempfile
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.presentation.main_window import MIN_SIZE, MainWindow
    from qt.layout_probe import clipped_widgets
    from qt.offscreen import configure_offscreen_font

    configure_offscreen_font()
    app = QApplication(sys.argv[:1])
    with tempfile.TemporaryDirectory() as scratch:
        ctx = build(app, Path(scratch) / "s.ini")
        ctx.translator.set_language(sys.argv[1])
        window = MainWindow(ctx)
        window.resize(MIN_SIZE)
        window.show()
        for _ in range(3):
            app.processEvents()
        report = {
            "ratio": window.devicePixelRatioF(),
            "size": [window.width(), window.height()],
            "clipped": clipped_widgets(window),
        }
        sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
        window._closing_confirmed = True
        window.close()
    """
)


@pytest.mark.parametrize("language", LANGUAGE_IDS)
def test_main_window_at_200_percent_scaling(language: str) -> None:
    env = {
        **os.environ,
        "QT_SCALE_FACTOR": "2",
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join([str(TESTS_DIR), os.environ.get("PYTHONPATH", "")]),
    }
    result = subprocess.run(
        [sys.executable, "-c", SCALE_SCRIPT, language],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    line = next(ln for ln in result.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(line.removeprefix("REPORT "))
    assert report["ratio"] == 2.0
    assert report["size"] == [MIN_SIZE.width(), MIN_SIZE.height()]
    assert report["clipped"] == []


FRAME_OPEN_SCALE_SCRIPT = textwrap.dedent(
    """
    import json, sys, tempfile
    from pathlib import Path
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.devices.device_list import DeviceEntry
    from protobench.domain.devices import ChannelKind, DeviceInfo, Prop
    from protobench.presentation.main_window import MIN_SIZE, MainWindow
    from qt.layout_probe import clipped_widgets
    from qt.offscreen import configure_offscreen_font

    configure_offscreen_font()
    app = QApplication(sys.argv[:1])
    with tempfile.TemporaryDirectory() as scratch:
        ctx = build(app, Path(scratch) / "s.ini")
        ctx.translator.set_language(sys.argv[1])
        ctx.themes.apply(sys.argv[2])
        ctx.icons.set_theme(ctx.themes.theme)
        window = MainWindow(ctx)
        wanted = MIN_SIZE if sys.argv[3] == "min" else QSize(1920, 1080)
        window.resize(wanted)
        window.show()
        for _ in range(3):
            app.processEvents()
        tab = window.tab_for(window.sessions.sessions[0])
        info = DeviceInfo(
            ChannelKind.SERIAL,
            (),
            "FT232R USB UART with a long device name",
            "COM17",
            "FTDI serial adapter",
            (
                Prop("identity", "vid", "0403", "pyserial"),
                Prop("identity", "pid", "6001", "pyserial"),
                Prop("identity", "manufacturer", "FTDI with a long manufacturer name", "pyserial"),
                Prop("location", "device", "COM17", "pyserial"),
            ),
        )
        tab.show_details()
        tab.details.show_entry(DeviceEntry(ChannelKind.SERIAL, None, info, None, True))
        for _ in range(3):
            app.processEvents()
        focus = app.focusWidget()
        report = {
            "ratio": window.devicePixelRatioF(),
            "size": [window.width(), window.height()],
            "overlay": tab.details_overlay.isVisible(),
            "focus_in_details": focus is not None and tab.details.isAncestorOf(focus),
            "clipped": clipped_widgets(window),
        }
        sys.stdout.write("REPORT " + json.dumps(report) + "\\n")
        window._closing_confirmed = True
        window.close()
    """
)


@pytest.mark.parametrize("theme", THEME_IDS)
@pytest.mark.parametrize("language", LANGUAGE_IDS)
@pytest.mark.parametrize("size_name", list(SIZES))
def test_frame_open_at_200_percent_scaling(size_name: str, language: str, theme: str) -> None:
    env = {
        **os.environ,
        "QT_SCALE_FACTOR": "2",
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join([str(TESTS_DIR), os.environ.get("PYTHONPATH", "")]),
    }
    result = subprocess.run(
        [sys.executable, "-c", FRAME_OPEN_SCALE_SCRIPT, language, theme, size_name],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    line = next(ln for ln in result.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(line.removeprefix("REPORT "))
    wanted = SIZES[size_name] or MIN_SIZE
    assert report["ratio"] == 2.0
    assert report["size"] == [wanted.width(), wanted.height()]
    assert report["overlay"] is (size_name == "min")
    assert report["focus_in_details"] is (size_name == "min")
    assert report["clipped"] == []


def test_platform_font_folder_is_only_a_default() -> None:
    import conftest as test_setup

    env = {"WINDIR": "D:/Windows"}
    test_setup._set_platform_fontdir("win32", env)
    assert env["QT_QPA_FONTDIR"] == str(Path("D:/Windows") / "Fonts")

    env = {}
    test_setup._set_platform_fontdir("darwin", env)
    assert env["QT_QPA_FONTDIR"] == "/System/Library/Fonts"

    env = {}
    test_setup._set_platform_fontdir("linux", env)
    assert "QT_QPA_FONTDIR" not in env

    for platform in ("win32", "darwin", "linux"):
        env = {"QT_QPA_FONTDIR": "chosen-fonts"}
        test_setup._set_platform_fontdir(platform, env)
        assert env["QT_QPA_FONTDIR"] == "chosen-fonts"
