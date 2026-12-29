"""Settings stay usable as a desktop page, including during live theme changes."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys
from protobench.application.themes import THEME_ORDER, contrast
from protobench.presentation.context import UiContext
from protobench.presentation.settings_window import SettingsWindow
from qt.layout_probe import clipped_widgets

pytestmark = pytest.mark.qt


def test_section_labels_follow_the_active_theme(qtbot: QtBot, ui_ctx: UiContext) -> None:
    widget = QWidget()
    qtbot.addWidget(widget)
    title = QLabel(widget)
    title.setProperty("role", "heading")
    badge = QLabel(widget)
    badge.setProperty("role", "chip")
    widget.show()
    for choice in THEME_ORDER:
        ui_ctx.themes.apply(choice)
        QApplication.processEvents()
        assert title.font().bold()
        c = ui_ctx.themes.theme.colors
        ink = badge.palette().windowText().color()
        assert badge.palette().window().color() == QColor(c["highlight_soft"])
        assert contrast(ink.name(), c["highlight_soft"]) >= 4.5
        if choice == "lagoon":
            assert ink == QColor(c["accent"])


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_settings_desktop_page(qtbot: QtBot, ui_ctx: UiContext, lang: str) -> None:
    ui_ctx.translator.set_language(lang)
    ui_ctx.themes.apply("lagoon")
    host = QWidget()
    qtbot.addWidget(host)
    ui_ctx.settings.set(keys.SETTINGS_GEOMETRY, b"original")
    page = SettingsWindow(ui_ctx, host, embedded=True)
    QVBoxLayout(host).addWidget(page)
    host.resize(1160, 555)
    host.show()
    QApplication.processEvents()
    assert not page.isWindow()
    assert page.nav.y() < page.stack.y()
    assert not page.close_button.isVisible()
    choices = page.theme_list
    assert (
        choices.visualItemRect(choices.item(0)).top()
        == choices.visualItemRect(choices.item(1)).top()
    )
    preview = page.preview.grab().toImage()
    rect = choices.visualItemRect(choices.item(2))
    QTest.mouseClick(choices.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    assert ui_ctx.settings.get(keys.THEME) == "dark"
    assert ui_ctx.t("theme.dark") in page.preview_caption.text()
    assert page.preview.grab().toImage() != preview
    page.reset_page.click()
    assert ui_ctx.settings.get(keys.THEME) == keys.THEME.default
    for width in (760, 1160):
        host.resize(width, 480)
        for row in range(page.nav.count()):
            page.nav.setCurrentRow(row)
            QApplication.processEvents()
            assert page.stack.currentIndex() == row
            assert clipped_widgets(host) == []
    page.accept()
    assert ui_ctx.settings.get(keys.SETTINGS_GEOMETRY) == b"original"


def test_embedded_panel_actions_use_the_window_layouts(qtbot: QtBot, ui_ctx: UiContext) -> None:
    from protobench.presentation.main_window import MainWindow

    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.show()
    before = ui_ctx.settings.get(keys.SETTINGS_PAGE)
    page = SettingsWindow(ui_ctx, window, page="panels", embedded=True, layouts=window.layouts)
    page.resize(760, 430)
    page.show()
    QApplication.processEvents()
    assert page.stack.currentIndex() == len(keys.SETTINGS_PAGES)
    assert page.nav.currentItem().text() == ui_ctx.t("settings.page.panels")
    assert ui_ctx.settings.get(keys.SETTINGS_PAGE) == before
    assert not page.apply_layout.isEnabled()
    page.layout_buttons["view_layout_protocol"].click()
    assert window.tabs.currentWidget() is window.tab_for(window.sessions.sessions[0])
    tab = window.tab_for(window.sessions.sessions[0])
    assert tab.work.currentIndex() == 1
    page.layout_name.setText("Desk")
    page.save_layout.click()
    assert page.layout_choices.currentText() == "Desk"
    assert window.layouts.saved["Desk"].work == 1
    page.layout_name.setText("Desk")
    page.save_layout.click()
    assert page.layout_error.isVisible()
    page.layout_buttons["view_layout_measure"].click()
    assert tab.work.currentIndex() == 3
    page.apply_layout.click()
    assert tab.work.currentIndex() == 1
    page.layout_buttons["view_reset_layout"].click()
    assert tab.work.currentIndex() == 0
    window.layouts.remove("Desk")
    assert not page.apply_layout.isEnabled()
    ui_ctx.translator.set_language("ru")
    assert page.nav.currentItem().text() == ui_ctx.t("settings.page.panels")
    page.accept()
    window.close()
