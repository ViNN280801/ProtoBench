"""Theme changes should provide feedback even during a synchronous Qt style pass."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.settings_window import SettingsWindow

pytestmark = pytest.mark.qt


@pytest.fixture
def window(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    owner = MainWindow(ui_ctx)
    qtbot.addWidget(owner)
    owner.show()
    qtbot.waitUntil(owner.isVisible)
    return owner


def _overlay(owner: QWidget) -> QWidget | None:
    return next((w for w in owner.findChildren(QWidget, "theme_progress") if w.isVisible()), None)


class _Frames(QObject):
    """Observe actual paints nested inside Qt's global stylesheet switch."""

    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Paint and watched.objectName() == "theme_progress":
            self.count += 1
        return False


def test_theme_menu_paints_multiple_frames_before_returning(window: MainWindow) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    paints = _Frames()
    pending: list[bool] = []
    QTimer.singleShot(0, lambda: pending.append(True))
    app.installEventFilter(paints)
    try:
        action = next(a for a in window._theme_group.actions() if a.data() == "dark")
        action.trigger()
    finally:
        app.removeEventFilter(paints)
    assert not pending
    assert paints.count > 1
    assert window.ctx.themes.choice == "dark"
    assert _overlay(window) is None


def test_lagoon_roundtrip_reuses_fusion_and_restores_native_controls(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QSpinBox

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    spin = QSpinBox()
    qtbot.addWidget(spin)
    spin.show()
    original = spin.sizeHint()
    ui_ctx.themes.apply("lagoon")
    lagoon = spin.sizeHint()
    assert lagoon.width() > original.width()

    def unexpected_replacement(*_args: object) -> None:
        pytest.fail("Replacing Fusion triggers an extra global style pass")

    monkeypatch.setattr(app, "setStyle", unexpected_replacement)
    ui_ctx.themes.apply("light")
    assert spin.sizeHint() == original
    ui_ctx.themes.apply("lagoon")
    assert spin.sizeHint() == lagoon


def test_settings_preview_and_reset_cover_the_active_window(
    window: MainWindow, qtbot: QtBot
) -> None:
    window.use_desktop()
    window.open_settings("view")
    page = window.findChild(SettingsWindow, "inline_settings")
    assert page is not None
    page.theme_list.setFocus()
    qtbot.waitUntil(page.theme_list.hasFocus)
    observed: list[tuple[bool, str]] = []

    def observe() -> None:
        overlay = _overlay(window)
        if overlay is not None:
            observed.append((overlay.geometry() == window.rect(), overlay.accessibleName()))

    window.ctx.themes.changed.connect(observe)
    page.theme_list.setCurrentRow(2)
    assert window.ctx.themes.choice == "dark"
    assert page.theme_list.hasFocus()
    page.reset_page.click()
    assert window.ctx.themes.choice == keys.THEME.default
    assert observed == [(True, window.ctx.t("settings.applying_theme"))] * 2
    assert _overlay(window) is None
    page.reject()
    assert window.ctx.themes.choice == keys.THEME.default


def test_modal_theme_change_and_language_only_use_different_feedback(
    window: MainWindow, qtbot: QtBot
) -> None:
    dialog = SettingsWindow(window.ctx, window, "language")
    qtbot.addWidget(dialog)
    dialog.open()
    qtbot.waitUntil(dialog.isVisible)
    dialog.language_buttons["ru"].click()
    assert window.ctx.translator.language == "ru"
    assert not window.findChildren(QWidget, "theme_progress")
    dialog.nav.setCurrentRow(0)
    dialog.theme_list.setCurrentRow(2)
    progress = dialog.findChild(QWidget, "theme_progress")
    assert progress is not None and progress.isHidden()
    assert progress.accessibleName() == window.ctx.t("settings.applying_theme")
    assert window.ctx.themes.choice == "dark"
    dialog.reject()
    assert _overlay(window) is None


def test_failed_theme_apply_cleans_up_before_close(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_choice: str) -> None:
        assert _overlay(window) is not None
        raise ValueError("style error")

    monkeypatch.setattr(window.ctx.themes, "apply", fail)
    with pytest.raises(ValueError, match="style error"):
        window.ctx.settings.set(keys.THEME, "dark")
    assert _overlay(window) is None
    assert window._undo_filter.theme_progress is None
    assert window.close()
