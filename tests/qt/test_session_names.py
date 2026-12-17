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


def test_undo_of_an_auto_rename_reallocates_a_taken_number(qtbot: QtBot, ui_ctx: UiContext) -> None:
    win = make_window(qtbot, ui_ctx)
    first = win.sessions.sessions[0]
    win.new_session()
    win.rename_session(first, "Boiler")
    win.new_session()
    win.sessions.select(0)

    win.actions_["edit_undo"].trigger()

    assert titles(win) == [
        ui_ctx.t("session.default_name", number=3),
        ui_ctx.t("session.default_name", number=2),
        ui_ctx.t("session.default_name", number=1),
    ]
    win.actions_["edit_redo"].trigger()
    assert titles(win)[0] == "Boiler"


def test_language_switch_retranslates_only_auto_names(qtbot: QtBot, ui_ctx: UiContext) -> None:
    win = make_window(qtbot, ui_ctx)
    automatic = win.sessions.sessions[0]
    custom = win.new_session()
    assert custom is not None
    win.rename_session(custom, "Session 1")

    ui_ctx.translator.set_language("ru")

    assert titles(win) == [ui_ctx.t("session.default_name", number=1), "Session 1"]
    assert automatic.name != custom.name
    assert win.sessions.auto_numbers() == (1, None)


def test_close_and_reopen_preserve_auto_and_custom_states(qtbot: QtBot, ui_ctx: UiContext) -> None:
    first = make_window(qtbot, ui_ctx)
    custom = first.new_session()
    assert custom is not None
    first.rename_session(custom, "Session 1")
    first.close()
    assert ui_ctx.settings.get(keys.SESSION_AUTO_NUMBERS) == ("1", "")

    second = MainWindow(ui_ctx)
    qtbot.addWidget(second)
    assert titles(second) == ["Session 1", "Session 1"]
    assert second.sessions.auto_numbers() == (1, None)

    ui_ctx.translator.set_language("ru")
    assert titles(second) == [ui_ctx.t("session.default_name", number=1), "Session 1"]


def test_default_looking_rename_is_custom_through_undo_redo_and_language_switch(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    win = make_window(qtbot, ui_ctx)
    first = win.sessions.sessions[0]
    second = win.new_session()
    assert second is not None
    win.rename_session(second, "Session 1")
    assert win.sessions.auto_numbers() == (1, None)

    win.actions_["edit_undo"].trigger()
    assert win.sessions.auto_numbers() == (1, 2)
    win.actions_["edit_redo"].trigger()
    assert win.sessions.auto_numbers() == (1, None)
    ui_ctx.translator.set_language("ru")

    assert first.name == ui_ctx.t("session.default_name", number=1)
    assert second.name == "Session 1"


def test_invalid_auto_metadata_keeps_saved_names_custom(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    ui_ctx.settings.set(keys.SESSION_NAMES, ("Session 1", "custom"))
    ui_ctx.settings.set(keys.SESSION_AUTO_NUMBERS, ("not-a-number", ""))

    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)

    assert win.sessions.auto_numbers() == (None, None)
    ui_ctx.translator.set_language("ru")
    assert titles(win) == ["Session 1", "custom"]
    win.new_session()
    assert win.sessions.auto_numbers() == (None, None, 1)


def test_duplicate_custom_names_are_allowed(qtbot: QtBot, ui_ctx: UiContext) -> None:
    win = make_window(qtbot, ui_ctx)
    first, second = win.sessions.sessions[0], win.new_session()
    assert second is not None

    win.rename_session(first, "same")
    win.rename_session(second, "same")

    assert titles(win) == ["same", "same"]
    assert win.sessions.auto_numbers() == (None, None)
