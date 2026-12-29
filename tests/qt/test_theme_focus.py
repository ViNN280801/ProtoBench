"""The focus indicator follows the control perimeter without obscuring its label."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QMainWindow,
    QPushButton,
    QRadioButton,
    QTabBar,
    QTableWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from pytestqt.qtbot import QtBot

from protobench.application.themes import THEME_ORDER, contrast
from protobench.presentation.context import UiContext
from protobench.presentation.desktop_chrome import Chrome

pytestmark = pytest.mark.qt


def _inside(image: QImage) -> QImage:
    """Keep the full label and icon, leaving the rounded outer edge out of the comparison."""
    dpr = image.devicePixelRatio()
    x, y = round(10 * dpr), round(4 * dpr)
    return image.copy(image.rect().adjusted(x, y, -x, -y))


@pytest.mark.parametrize("choice", ["dark", "nord", "lagoon"])
def test_checked_navigation_keeps_a_single_focus_ring(
    qtbot: QtBot, ui_ctx: UiContext, choice: str
) -> None:
    ui_ctx.themes.apply(choice)
    owner = QMainWindow()
    qtbot.addWidget(owner)
    chrome = Chrome(ui_ctx, owner, lambda _section: None)
    owner.setCentralWidget(chrome)
    chrome.restyle()
    chrome.retranslate()
    owner.resize(1160, 760)
    owner.show()
    owner.activateWindow()
    button = chrome.nav["connection"]
    qtbot.waitUntil(owner.isActiveWindow)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert button.isChecked() and not button.icon().isNull()
    clicked = button.grab().toImage()
    QTest.keyClick(button, Qt.Key.Key_Backtab)
    previous = QApplication.focusWidget()
    assert previous is not None and previous is not button
    idle = button.grab().toImage()
    QTest.keyClick(previous, Qt.Key.Key_Tab)
    qtbot.waitUntil(button.hasFocus)
    focused = button.grab().toImage()
    assert focused != idle
    assert _inside(focused) == _inside(idle) == _inside(clicked)


@pytest.mark.parametrize("editable", [False, True])
def test_combo_focus_leaves_the_editor_and_popup_clear(
    qtbot: QtBot, ui_ctx: UiContext, editable: bool
) -> None:
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    other = QPushButton(host)
    layout.addWidget(other)
    combo = QComboBox(host)
    combo.setEditable(editable)
    combo.addItems(["9600", "115200"])
    layout.addWidget(combo)
    host.resize(240, 120)
    host.show()
    host.activateWindow()
    for choice in THEME_ORDER:
        ui_ctx.themes.apply(choice)
        c = ui_ctx.themes.theme.colors
        other.setFocus()
        qtbot.waitUntil(other.hasFocus)
        idle = combo.grab().toImage()
        x = idle.width() // 2
        arrow = idle.width() - round(12 * idle.devicePixelRatio())
        y = round(5 * idle.devicePixelRatio())
        assert idle.pixelColor(x, y) == idle.pixelColor(arrow, y)
        QTest.keyClick(other, Qt.Key.Key_Tab)
        qtbot.waitUntil(combo.hasFocus)
        image = combo.grab().toImage()
        x = image.width() // 2
        assert image.pixelColor(x, 0) == QColor(c["highlight"])
        inset = round(3 * image.devicePixelRatio())
        for y in range(inset, image.height() - inset):
            assert image.pixelColor(x, y) == QColor(c["base"]), choice
        if editable:
            editor = combo.lineEdit()
            assert editor is not None
            editor.selectAll()
            assert editor.selectedText() == combo.currentText()
        combo.showPopup()
        view = combo.view()
        qtbot.waitUntil(view.isVisible)
        rect = view.visualRect(view.currentIndex())
        row = view.viewport().grab(rect).toImage()
        combo.hidePopup()
        assert all(
            row.pixelColor(row.width() // 2, y) == QColor(c["highlight"])
            for y in range(row.height())
        ), choice


@pytest.mark.parametrize("kind", [QPushButton, QToolButton, QCheckBox, QRadioButton, QTabBar])
def test_tab_focus_does_not_paint_over_labels(
    qtbot: QtBot, ui_ctx: UiContext, kind: type[QWidget]
) -> None:
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    other = QPushButton(host)
    layout.addWidget(other)
    control = kind(host)
    label = ui_ctx.t("monitor.direction")
    if isinstance(control, QTabBar):
        control.addTab(label)
    else:
        assert isinstance(control, (QPushButton, QToolButton, QCheckBox, QRadioButton))
        control.setText(label)
        control.setCheckable(True)
        control.setChecked(True)
    layout.addWidget(control)
    host.show()
    host.activateWindow()
    for choice in ("dark", "lagoon"):
        ui_ctx.themes.apply(choice)
        other.setFocus()
        qtbot.waitUntil(other.hasFocus)
        idle = control.grab().toImage()
        QTest.keyClick(other, Qt.Key.Key_Tab)
        qtbot.waitUntil(control.hasFocus)
        focused = control.grab().toImage()
        assert focused != idle
        assert _inside(focused) == _inside(idle), choice


def test_primary_action_keeps_contrast_across_the_gradient(qtbot: QtBot, ui_ctx: UiContext) -> None:
    button = QPushButton()
    qtbot.addWidget(button)
    button.setProperty("role", "send")
    button.resize(180, 40)
    button.show()
    for choice in THEME_ORDER:
        ui_ctx.themes.apply(choice)
        c = ui_ctx.themes.theme.colors
        image = button.grab().toImage()
        y = image.height() // 2
        for x in range(image.width() // 10, image.width() * 9 // 10):
            assert contrast(c["highlighted_text"], image.pixelColor(x, y).name()) >= 4.5, choice


@pytest.mark.parametrize("select_rows", [False, True])
def test_current_cell_is_distinct_with_multiple_selections(
    qtbot: QtBot, ui_ctx: UiContext, select_rows: bool
) -> None:
    ui_ctx.themes.apply("nord")
    table = QTableWidget(3, 2)
    qtbot.addWidget(table)
    if select_rows:
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    table.setCurrentCell(0, 0)
    table.show()
    table.activateWindow()
    table.setFocus()
    qtbot.waitUntil(table.hasFocus)

    def has_marker(row: int, column: int) -> bool:
        index = table.model().index(row, column)
        rect = table.visualRect(index)
        image = table.viewport().grab(rect).toImage()
        return image.pixelColor(image.width() // 2, image.height() - 1) == QColor(
            ui_ctx.themes.theme.colors["accent"]
        )

    QTest.keyClick(table, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert table.currentRow() == 1 and len(table.selectionModel().selectedIndexes()) >= 2
    assert has_marker(1, 0) and not has_marker(0, 0)
    QTest.keyClick(table, Qt.Key.Key_Down, Qt.KeyboardModifier.ControlModifier)
    assert table.currentRow() == 2
    assert not table.selectionModel().isSelected(table.currentIndex())
    assert has_marker(2, 0) and not has_marker(1, 0)


@pytest.mark.parametrize("kind", [QCheckBox, QRadioButton])
def test_indicator_remains_visible_without_focus_and_when_disabled(
    qtbot: QtBot, ui_ctx: UiContext, kind: type[QCheckBox] | type[QRadioButton]
) -> None:
    indicator = kind()
    indicator.setAutoExclusive(False)
    qtbot.addWidget(indicator)
    indicator.resize(48, 32)
    indicator.show()
    for choice in ("dark", "nord", "lagoon"):
        ui_ctx.themes.apply(choice)
        for enabled in (True, False):
            indicator.setEnabled(enabled)
            indicator.clearFocus()
            indicator.setChecked(False)
            off = indicator.grab().toImage()
            indicator.setChecked(True)
            on = indicator.grab().toImage()
            assert on != off, (choice, enabled)
