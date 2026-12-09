"""Default tab names: a new session takes the lowest number no open default-named tab has."""

from __future__ import annotations

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow

pytestmark = pytest.mark.qt


def make_window(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    return win


def titles(win: MainWindow) -> list[str]:
    return [win.tabs.tabText(i) for i in range(win.tabs.count())]


def test_closing_the_only_tab_opens_session_1(qtbot: QtBot, ui_ctx: UiContext) -> None:
    win = make_window(qtbot, ui_ctx)
    for _ in range(4):
        win.new_session()
    for _ in range(4):
        win.close_session(0)
    assert titles(win) == [ui_ctx.t("session.default_name", number=5)]
    win.tabs.tabCloseRequested.emit(0)
    assert titles(win) == [ui_ctx.t("session.default_name", number=1)]
    assert win.tabs.count() == 1


def test_a_new_tab_takes_the_gap_in_the_numbers(qtbot: QtBot, ui_ctx: UiContext) -> None:
    win = make_window(qtbot, ui_ctx)
    win.new_session()
    win.new_session()
    win.close_session(1)
    assert titles(win) == [ui_ctx.t("session.default_name", number=n) for n in (1, 3)]
    win.new_session()
    assert titles(win)[-1] == ui_ctx.t("session.default_name", number=2)


def test_a_renamed_tab_gives_its_number_back(qtbot: QtBot, ui_ctx: UiContext) -> None:
    win = make_window(qtbot, ui_ctx)
    first = win.sessions.current()
    assert first is not None
    win.rename_session(first, "Boiler")
    win.new_session()
    assert titles(win) == ["Boiler", ui_ctx.t("session.default_name", number=1)]


def test_the_number_is_formatted_in_the_current_language(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.translator.set_language("ru")
    win = make_window(qtbot, ui_ctx)
    win.new_session()
    win.close_session(0)
    assert titles(win) == [ui_ctx.t("session.default_name", number=2)]
    win.close_session(0)
    assert titles(win) == [ui_ctx.t("session.default_name", number=1)]
    assert titles(win)[0].endswith(" 1") and not titles(win)[0].startswith("Session")
