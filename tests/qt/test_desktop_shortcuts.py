"""Window shortcuts must keep a single owner even when the OS adds alternatives."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.settings_window import SettingsWindow
from qt.test_actions_qt import bound

pytestmark = pytest.mark.qt


@pytest.mark.parametrize("platform", ("host", "next_child", "both"))
def test_settings_and_session_shortcuts_in_an_active_window(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    native = QKeySequence.keyBindings

    def alternatives(key: QKeySequence.StandardKey) -> list[QKeySequence]:
        if key == QKeySequence.StandardKey.NextChild:
            return [*native(key), QKeySequence("Ctrl+,"), QKeySequence("Ctrl+F6")]
        if key == QKeySequence.StandardKey.Preferences:
            return [QKeySequence("Ctrl+,")] if platform == "both" else []
        return native(key)

    if platform != "host":
        monkeypatch.setattr(QKeySequence, "keyBindings", staticmethod(alternatives))
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.use_desktop()
    desktop = window.desktop
    assert desktop is not None
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    window.new_session()
    assert window.tabs.currentIndex() == 1
    actions = window.actions_
    assert "Ctrl+," in bound(actions["settings_open"])
    next_keys = bound(actions["session_next"])
    assert "Ctrl+," not in next_keys
    assert {"Ctrl+Tab", "Ctrl+PgDown"} <= set(next_keys)
    if platform != "host":
        assert "Ctrl+F6" in next_keys

    ctrl = Qt.KeyboardModifier.ControlModifier
    QTest.keyClick(window, Qt.Key.Key_Comma, ctrl)
    dialog = desktop.stack.currentWidget()
    assert isinstance(dialog, SettingsWindow) and window.tabs.currentIndex() == 1
    editor = dialog.keys_page
    assert editor.shortcuts.owner("Ctrl+,") == "settings_open"
    assert editor.shortcuts.default("session_next") == tuple(next_keys)
    # Reassignment still writes the user's choice. Reset restores the conflict-free defaults.
    editor.select_action("session_next")
    editor.record("Ctrl+,")
    assert not editor.banner.isHidden()
    editor.reassign_pending()
    assert "Ctrl+," in bound(actions["session_next"])
    assert "Ctrl+," not in bound(actions["settings_open"])
    editor.reset_all()
    assert bound(actions["session_next"]) == next_keys
    assert "Ctrl+," in bound(actions["settings_open"])
    desktop.primary.click()

    QTest.keyClick(window, Qt.Key.Key_PageDown, ctrl)
    assert window.tabs.currentIndex() == 0
    QTest.keyClick(window, Qt.Key.Key_PageUp, ctrl)
    assert window.tabs.currentIndex() == 1
    QTest.keyClick(window, Qt.Key.Key_Tab, ctrl)
    assert window.tabs.currentIndex() == 0
