"""Main window: sessions, menus, language and theme switching, settings, closing."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QByteArray, QCoreApplication, QEvent, QTimer
from PySide6.QtGui import QAction, QKeySequence, QUndoStack
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QWidget
from pytestqt.qtbot import QtBot
from support import needs_write_denial

from protobench.application.settings import app_keys as keys
from protobench.domain.validation import issue
from protobench.presentation import messages, settings_window
from protobench.presentation.context import UiContext
from protobench.presentation.licences_window import LicencesWindow
from protobench.presentation.main_window import MIN_SIZE, MainWindow
from protobench.presentation.settings_window import SettingsWindow

pytestmark = pytest.mark.qt


class Asked:
    """Records the calls of the patched ``messages.ask`` and ``messages.inform``."""

    def __init__(self, answer: int = 0) -> None:
        self.answer = answer
        self.asks: list[tuple[str, str, list[tuple[str, str]], int]] = []
        self.informs: list[tuple[str, str, str]] = []

    def ask(
        self,
        _parent: QWidget | None,
        title: str,
        text: str,
        buttons: list[tuple[str, str]],
        default: int = 0,
        details: str = "",
    ) -> int:
        del details
        self.asks.append((title, text, list(buttons), default))
        return self.answer

    def inform(
        self,
        _parent: QWidget | None,
        title: str,
        text: str,
        ok: str,
        details: str = "",
        error: bool = False,
    ) -> None:
        del ok, error
        self.informs.append((title, text, details))


def on_modal(act: Callable[[QWidget], None]) -> None:
    """Run ``act`` on the active modal widget as soon as there is one."""
    left = {"n": 400}

    def poll() -> None:
        widget = QApplication.activeModalWidget()
        if widget is not None:
            act(widget)
        elif left["n"] > 0:
            left["n"] -= 1
            QTimer.singleShot(5, poll)

    QTimer.singleShot(0, poll)


def close_dialog(widget: QWidget) -> None:
    """Cancel a modal dialog."""
    assert isinstance(widget, QDialog)
    widget.reject()


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Asked:
    recorder = Asked()
    monkeypatch.setattr(messages, "ask", recorder.ask)
    monkeypatch.setattr(messages, "inform", recorder.inform)
    return recorder


@pytest.fixture
def window(qtbot: QtBot, ui_ctx: UiContext, asked: Asked) -> MainWindow:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    return win


def names(win: MainWindow) -> list[str]:
    """Tab titles in order."""
    return [win.tabs.tabText(i) for i in range(win.tabs.count())]


def group_action(win: MainWindow, group: str, data: str) -> QAction:
    """The theme or language menu action carrying ``data``."""
    actions = win._theme_group.actions() if group == "theme" else win._language_group.actions()
    return next(a for a in actions if a.data() == data)


def test_starts_with_one_session_and_ready_status(window: MainWindow, ui_ctx: UiContext) -> None:
    assert window.minimumSize() == MIN_SIZE
    assert window.windowTitle() == ui_ctx.t("app.name")
    assert names(window) == [ui_ctx.t("session.default_name", number=1)]
    assert window.statusBar().currentMessage() == ui_ctx.t("status.ready")
    assert window.tabs.tabsClosable()


def test_menu_titles_and_actions_are_translated(window: MainWindow, ui_ctx: UiContext) -> None:
    for name, menu in window._menus.items():
        assert menu.title() == ui_ctx.t(f"menu.{name}")
        assert menu.actions()
    assert window._theme_menu.title() == ui_ctx.t("menu.theme")
    assert window._language_menu.title() == ui_ctx.t("menu.language")
    assert window._go_menu.title() == ui_ctx.t("menu.session_go")
    assert len(window._go_menu.actions()) == 9
    assert window.new_tab_button.defaultAction() is window.actions_["file_new_session"]


def test_new_session_adds_selects_and_persists(window: MainWindow, ui_ctx: UiContext) -> None:
    session = window.new_session()
    assert session is not None
    assert window.tabs.count() == 2
    assert window.tabs.currentIndex() == 1
    assert names(window)[1] == ui_ctx.t("session.default_name", number=2)
    assert ui_ctx.settings.get(keys.SESSION_NAMES) == window.sessions.names()
    assert ui_ctx.settings.get(keys.SESSION_CURRENT) == 1
    assert window.tab_for(session).session is session


def test_new_session_action_and_shortcut_key(window: MainWindow) -> None:
    window.actions_["file_new_session"].trigger()
    assert window.tabs.count() == 2
    assert window.actions_["file_new_session"].shortcuts()


def test_close_session_keeps_one_tab(window: MainWindow, ui_ctx: UiContext) -> None:
    window.new_session()
    window.close_current_session()
    assert window.tabs.count() == 1
    first = names(window)
    window.close_current_session()
    assert window.tabs.count() == 1
    assert names(window) != first or window.sessions.sessions[0].id != "s1"
    window.close_session(99)
    window.close_session(-1)
    assert window.tabs.count() == 1


def test_close_button_on_tab_closes_it(window: MainWindow) -> None:
    window.new_session()
    window.new_session()
    window.tabs.tabCloseRequested.emit(0)
    assert window.tabs.count() == 2
    assert len(window._tab_of) == 2


def test_go_to_session_by_number(window: MainWindow) -> None:
    for _ in range(3):
        window.new_session()
    window.go_to_session(1)
    assert window.tabs.currentIndex() == 0
    window.go_to_session(3)
    assert window.tabs.currentIndex() == 2
    window.go_to_session(9)
    assert window.tabs.currentIndex() == 3
    window.go_to_session(8)
    assert window.tabs.currentIndex() == 3
    window.actions_["session_go_2"].trigger()
    assert window.tabs.currentIndex() == 1


def test_next_and_previous_wrap(window: MainWindow) -> None:
    window.new_session()
    window.actions_["session_next"].trigger()
    assert window.tabs.currentIndex() == 0
    window.actions_["session_previous"].trigger()
    assert window.tabs.currentIndex() == 1


def test_selecting_a_tab_selects_the_session(window: MainWindow) -> None:
    window.new_session()
    window.tabs.setCurrentIndex(0)
    assert window.sessions.current_index == 0
    assert (
        window.undo_group.activeStack() is window.tab_for(window.sessions.sessions[0]).history.stack
    )


def test_dragging_a_tab_reorders_sessions(window: MainWindow) -> None:
    first = window.sessions.sessions[0]
    window.new_session()
    window.tabs.tabBar().moveTab(0, 1)
    assert window.sessions.sessions[1] is first
    assert names(window)[1] == first.name


def test_rename_is_undoable(window: MainWindow, ui_ctx: UiContext) -> None:
    session = window.sessions.sessions[0]
    window.rename_session(session, "  Pump   bench ")
    assert window.tabs.tabText(0) == "Pump bench"
    assert window.tabs.tabToolTip(0) == "Pump bench"
    assert ui_ctx.settings.get(keys.SESSION_NAMES) == ("Pump bench",)
    assert window.actions_["edit_undo"].isEnabled()
    assert "Pump bench" in window.actions_["edit_undo"].text()
    assert not window.actions_["edit_redo"].isEnabled()
    window.actions_["edit_undo"].trigger()
    assert window.tabs.tabText(0) == ui_ctx.t("session.default_name", number=1)
    assert window.actions_["edit_undo"].text() == ui_ctx.t("action.edit_undo")
    assert window.actions_["edit_redo"].isEnabled()
    window.actions_["edit_redo"].trigger()
    assert window.tabs.tabText(0) == "Pump bench"


def test_rename_to_same_text_makes_an_auto_name_custom(window: MainWindow) -> None:
    session = window.sessions.sessions[0]
    window.rename_session(session, "   ")
    assert not window.undo_group.canUndo()

    window.rename_session(session, session.name)

    assert session.auto_number is None
    assert window.undo_group.canUndo()
    window.actions_["edit_undo"].trigger()
    assert session.auto_number == 1


def test_rename_dialog_applies_text(window: MainWindow, ui_ctx: UiContext) -> None:
    seen: list[tuple[str, str, str]] = []

    def act(widget: QWidget) -> None:
        assert isinstance(widget, QInputDialog)
        seen.append((widget.windowTitle(), widget.labelText(), widget.textValue()))
        widget.setTextValue("From dialog")
        widget.accept()

    on_modal(act)
    window.rename_current_session()
    assert window.tabs.tabText(0) == "From dialog"
    assert seen == [
        (
            ui_ctx.t("session.rename_title"),
            ui_ctx.t("session.rename_label"),
            ui_ctx.t("session.default_name", number=1),
        )
    ]


def test_rename_dialog_cancel_keeps_name(window: MainWindow) -> None:
    before = names(window)
    on_modal(close_dialog)
    window.rename_current_session()
    assert names(window) == before


def test_theme_action_changes_setting_and_theme(window: MainWindow, ui_ctx: UiContext) -> None:
    assert group_action(window, "theme", "light").isChecked()
    group_action(window, "theme", "dark").trigger()
    assert ui_ctx.settings.get(keys.THEME) == "dark"
    assert ui_ctx.themes.choice == "dark"
    assert group_action(window, "theme", "dark").isChecked()
    assert not group_action(window, "theme", "light").isChecked()
    assert ui_ctx.icons._theme is ui_ctx.themes.theme


def test_start_card_follows_theme_changed_outside(window: MainWindow, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.THEME, "nord")
    assert window.tab_for(window.sessions.sessions[0]).theme.currentData() == "nord"


def test_theme_setting_from_outside_updates_menu(window: MainWindow, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.THEME, "nord")
    assert group_action(window, "theme", "nord").isChecked()
    assert ui_ctx.themes.choice == "nord"


def test_language_action_retranslates_everything(window: MainWindow, ui_ctx: UiContext) -> None:
    group_action(window, "language", "ru").trigger()
    assert ui_ctx.translator.language == "ru"
    assert group_action(window, "language", "ru").isChecked()
    assert window.windowTitle() == ui_ctx.t("app.name")
    for name, menu in window._menus.items():
        assert menu.title() == ui_ctx.t(f"menu.{name}")
    assert window.statusBar().currentMessage() == ui_ctx.t("status.ready")
    assert window.actions_["file_exit"].text() == ui_ctx.t("action.file_exit")
    assert window.tabs.accessibleName() == ui_ctx.t("session.tabs")
    tab = window.tab_for(window.sessions.sessions[0])
    assert tab._title.text() == ui_ctx.t("start.title")
    assert group_action(window, "theme", "dark").text() == ui_ctx.t("theme.dark")
    assert group_action(window, "language", "en").text() == ui_ctx.t("languages.en")
    group_action(window, "language", "en").trigger()
    assert window.actions_["file_exit"].text() == ui_ctx.t("action.file_exit")


def test_language_setting_changed_outside_switches_translator(
    window: MainWindow, ui_ctx: UiContext
) -> None:
    ui_ctx.settings.set(keys.language_key("en"), "ru")
    assert ui_ctx.translator.language == "ru"
    assert window.menuBar().actions()[0].text() == ui_ctx.t("menu.file")


def test_shortcut_setting_rebinds_action(window: MainWindow, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.shortcut_key("session_rename"), ("Ctrl+Alt+R",))
    bound = [
        k.toString(QKeySequence.SequenceFormat.PortableText)
        for k in window.actions_["session_rename"].shortcuts()
    ]
    assert bound == ["Ctrl+Alt+R"]
    assert window.shortcuts.effective("session_rename") == ("Ctrl+Alt+R",)


def test_full_screen_action_follows_window_state(window: MainWindow) -> None:
    action = window.actions_["view_full_screen"]
    assert action.isCheckable()
    action.setChecked(True)
    assert window.isFullScreen()
    action.setChecked(False)
    assert not window.isFullScreen()
    window.showFullScreen()
    assert action.isChecked()
    window.showNormal()
    assert not action.isChecked()


def test_about_shows_version(window: MainWindow, ui_ctx: UiContext, asked: Asked) -> None:
    window.actions_["help_about"].trigger()
    assert asked.informs == [
        (ui_ctx.t("about.title"), ui_ctx.t("about.text", version=ui_ctx.version), "")
    ]


def test_licences_window_opens_modal(window: MainWindow, ui_ctx: UiContext) -> None:
    seen: list[str] = []

    def act(widget: QWidget) -> None:
        assert isinstance(widget, LicencesWindow)
        seen.append(widget.windowTitle())
        widget.accept()

    on_modal(act)
    window.actions_["help_licences"].trigger()
    assert seen == [ui_ctx.t("licences.title")]


@pytest.mark.parametrize(
    ("action_id", "page"), [("settings_open", "view"), ("settings_keys", "keys")]
)
def test_settings_actions_open_the_right_page(
    window: MainWindow, ui_ctx: UiContext, action_id: str, page: str
) -> None:
    seen: list[tuple[str, int]] = []

    def act(widget: QWidget) -> None:
        assert isinstance(widget, SettingsWindow)
        seen.append((widget.windowTitle(), widget.stack.currentIndex()))
        widget.accept()

    on_modal(act)
    window.actions_[action_id].trigger()
    assert seen == [(ui_ctx.t("settings.title"), keys.SETTINGS_PAGES.index(page))]
    assert ui_ctx.settings.get(keys.SETTINGS_PAGE) == page


def test_profile_actions_use_the_file_dialogs(
    window: MainWindow, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "out.ini"
    monkeypatch.setattr(settings_window, "choose_save_path", lambda *_a: str(target))
    window.actions_["settings_export_profile"].trigger()
    assert target.is_file()
    monkeypatch.setattr(settings_window, "choose_open_path", lambda *_a: str(target))
    window.actions_["settings_import_profile"].trigger()
    window.actions_["settings_reset_profile"].trigger()


def test_close_asks_and_stays_open_on_cancel(qtbot: QtBot, ui_ctx: UiContext, asked: Asked) -> None:
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    asked.answer = 1
    win.close()
    assert win.isVisible()
    title, text, buttons, default = asked.asks[-1]
    assert (title, text) == (ui_ctx.t("exit.title"), ui_ctx.t("exit.text"))
    assert [b[0] for b in buttons] == [ui_ctx.t("exit.quit"), ui_ctx.t("common.cancel")]
    assert default == 1
    asked.answer = 0
    win.close()
    assert not win.isVisible()
    assert len(asked.asks) == 2


def test_exit_action_closes_without_question_when_not_wanted(
    window: MainWindow, asked: Asked
) -> None:
    window.actions_["file_exit"].trigger()
    assert not window.isVisible()
    assert asked.asks == []


def test_geometry_and_sessions_are_saved_on_close(
    qtbot: QtBot, ui_ctx: UiContext, asked: Asked, monkeypatch: pytest.MonkeyPatch
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    first = MainWindow(ui_ctx)
    qtbot.addWidget(first)
    first.show()
    first.new_session()
    first.rename_session(first.sessions.sessions[0], "Alpha")
    first.close()
    stored = ui_ctx.settings.get(keys.MAIN_GEOMETRY)
    assert stored
    assert ui_ctx.settings.get(keys.MAIN_STATE)
    assert ui_ctx.settings.get(keys.SESSION_NAMES) == ("Alpha", first.sessions.names()[1])
    restored: list[bytes] = []
    original = MainWindow.restoreGeometry

    def spy(self: MainWindow, geometry: QByteArray | bytes) -> bool:
        restored.append(geometry if isinstance(geometry, bytes) else bytes(geometry.data()))
        return original(self, geometry)

    monkeypatch.setattr(MainWindow, "restoreGeometry", spy)
    second = MainWindow(ui_ctx)
    qtbot.addWidget(second)
    assert restored == [stored]
    assert second.sessions.names() == first.sessions.names()
    assert second.sessions.current_index == 1


def test_closed_window_stops_following_settings(
    qtbot: QtBot, ui_ctx: UiContext, asked: Asked
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    win.close()
    ui_ctx.settings.set(keys.language_key("en"), "ru")
    assert ui_ctx.translator.language == "en"


def test_startup_issue_is_shown_in_status_bar(
    qtbot: QtBot, ui_ctx: UiContext, asked: Asked
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    ctx = dataclasses.replace(ui_ctx, startup_issues=(issue("settings.startup.reset"),))
    win = MainWindow(ctx)
    qtbot.addWidget(win)
    assert win.statusBar().currentMessage() == ctx.t("settings.startup.reset")


def test_first_paint_signal_fires_once(qtbot: QtBot, ui_ctx: UiContext, asked: Asked) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    with qtbot.waitSignal(win.first_painted, timeout=3000):
        win.show()
    win.update()
    with qtbot.assertNotEmitted(win.first_painted, wait=30):
        win.repaint()


def test_restore_sessions_off_starts_with_one_tab(
    qtbot: QtBot, ui_ctx: UiContext, asked: Asked
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    ui_ctx.settings.set(keys.SESSION_NAMES, ("A", "B", "C"))
    ui_ctx.settings.set(keys.RESTORE_SESSIONS, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    assert win.tabs.count() == 1
    ui_ctx.settings.set(keys.RESTORE_SESSIONS, True)
    ui_ctx.settings.set(keys.SESSION_NAMES, ("A", "B", "C"))
    ui_ctx.settings.set(keys.SESSION_CURRENT, 2)
    other = MainWindow(ui_ctx)
    qtbot.addWidget(other)
    assert names(other) == ["A", "B", "C"]
    assert other.tabs.currentIndex() == 2


def run_deferred_deletes() -> None:
    """Process what ``deleteLater`` queued (the test is not inside an event loop)."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


def test_closed_tabs_leave_no_undo_stacks(window: MainWindow) -> None:
    before = len(window.findChildren(QUndoStack))
    for _ in range(5):
        window.new_session()
    for _ in range(5):
        window.close_session(1)
    run_deferred_deletes()
    assert window.tabs.count() == 1
    assert len(window.findChildren(QUndoStack)) == before
    assert len(window.undo_group.stacks()) == 1


def test_dialogs_of_the_window_are_deleted_after_exec(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SettingsWindow, "exec", lambda self: self.done(0))
    monkeypatch.setattr(LicencesWindow, "exec", lambda self: self.done(0))
    monkeypatch.setattr(QInputDialog, "exec", lambda self: self.done(0))
    for _ in range(3):
        window.open_settings()
        window.open_licences()
        window.rename_current_session()
    run_deferred_deletes()
    assert not window.findChildren(SettingsWindow)
    assert not window.findChildren(LicencesWindow)
    assert not window.findChildren(QInputDialog)


@needs_write_denial
@pytest.mark.parametrize("group", ["theme", "language"])
def test_unwritable_settings_file_is_shown_in_the_status_bar(
    window: MainWindow, ui_ctx: UiContext, group: str
) -> None:
    folder = ui_ctx.settings_path.parent
    ui_ctx.settings_path.chmod(0o444)
    folder.chmod(0o555)
    try:
        action = group_action(window, group, "dark" if group == "theme" else "ru")
        action.trigger()
        assert window.statusBar().currentMessage() == ui_ctx.t("settings.save_failed")
    finally:
        folder.chmod(0o755)
        ui_ctx.settings_path.chmod(0o644)


def test_saving_the_window_state_reports_a_failed_flush(
    window: MainWindow, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ui_ctx.settings, "sync", lambda: issue("settings.save_failed"))
    window.save_window_state()
    assert window.statusBar().currentMessage() == ui_ctx.t("settings.save_failed")
    assert window._status.code == "settings.save_failed"


def test_a_good_flush_leaves_the_status_alone(window: MainWindow, ui_ctx: UiContext) -> None:
    window.save_window_state()
    assert window.statusBar().currentMessage() == ui_ctx.t("status.ready")


def test_menus_contain_only_working_items_in_their_approved_places(
    window: MainWindow,
) -> None:
    assert "program" not in window._menus
    file_actions = window._menus["file"].actions()
    assert window.actions_["session_profiles"] in file_actions
    assert window.actions_["session_profiles"] not in window._menus["session"].actions()
    assert window.actions_["session_clear_exchange"] in window._menus["session"].actions()
    assert window.actions_["view_events"] in window._menus["view"].actions()
    assert window.actions_["view_problems"] in window._menus["view"].actions()
    for action_id in (
        "file_open_protocol",
        "file_save",
        "file_save_as",
        "file_import_protocol",
        "file_export_protocol",
    ):
        assert window.actions_[action_id] in file_actions
    for action_id in (
        "view_layout_terminal",
        "view_reset_layout",
        "session_connect",
        "session_disconnect",
        "program_run",
        "program_pause",
        "program_stop",
        "program_step",
    ):
        assert all(
            window.actions_[action_id] not in menu.actions() for menu in window._menus.values()
        )


def test_work_area_events_problems_and_clear_exchange_actions(window: MainWindow) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    window.actions_["view_protocol"].trigger()
    assert tab.work.currentIndex() == 1
    window.actions_["view_plots"].trigger()
    assert tab.work.currentIndex() == 3
    window.actions_["view_events"].trigger()
    assert window.exchange.tabs.currentIndex() == 1
    window.actions_["view_problems"].trigger()
    assert window.exchange.tabs.currentIndex() == 2
    from protobench.domain.transport import Rx

    tab.log.post(Rx(1, b"abc"))
    window.exchange.refresh()
    assert window.exchange.table.rowCount() == 1
    window.actions_["session_clear_exchange"].trigger()
    assert window.exchange.table.rowCount() == 0


def test_alias_undo_conflict_is_a_translated_status(window: MainWindow, ui_ctx: UiContext) -> None:
    from protobench.application.devices.aliases import Fingerprint
    from protobench.domain.devices import ChannelKind, DeviceKey

    book = ui_ctx.aliases
    assert book is not None
    first = DeviceKey("path", "/dev/first")
    second = DeviceKey("path", "/dev/second")
    book.rename(ChannelKind.SERIAL, first, "First", Fingerprint(), 1)
    command = book.rename_command(ChannelKind.SERIAL, first, "Second", Fingerprint(), 2)
    assert command is not None
    tab = window.tab_for(window.sessions.sessions[0])
    tab.history.push(command)
    book.rename(ChannelKind.SERIAL, second, "First", Fingerprint(), 3)

    window.actions_["edit_undo"].trigger()

    assert window.statusBar().currentMessage() == ui_ctx.t("devices.error.alias_taken")
    assert book.registry.get(ChannelKind.SERIAL, first).alias == "Second"  # type: ignore[union-attr]
    assert book.registry.get(ChannelKind.SERIAL, second).alias == "First"  # type: ignore[union-attr]


def test_connection_action_controls_the_narrow_rail(window: MainWindow) -> None:
    window.resize(MIN_SIZE)
    QApplication.processEvents()
    QApplication.processEvents()
    tab = window.tab_for(window.sessions.sessions[0])
    assert tab.rail.isVisible()
    window.actions_["view_connection_panel"].setChecked(False)
    assert not tab.rail.isVisible()
    window.actions_["view_connection_panel"].setChecked(True)
    assert tab.rail.isVisible()
