"""Wheel navigation and input safety in the main window and secondary windows."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QStyle,
    QStyleOptionSpinBox,
    QTableWidget,
    QWidget,
)
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow

pytestmark = pytest.mark.qt
_SHIFT = Qt.KeyboardModifier.ShiftModifier


def wheel(
    target: QWidget,
    dy: int = -120,
    *,
    dx: int = 0,
    pixels: int = 0,
    pixel_x: int = 0,
    modifiers: Qt.KeyboardModifier = _SHIFT,
) -> None:
    event = QWheelEvent(
        QPointF(),
        QPointF(),
        QPoint(pixel_x, pixels),
        QPoint(dx, dy),
        Qt.MouseButton.NoButton,
        modifiers,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(target, event)


@pytest.fixture
def window(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    return win


@pytest.fixture
def area(window: MainWindow, qtbot: QtBot) -> QScrollArea:
    scroll = QScrollArea(window)
    scroll.resize(380, 250)
    body = QWidget()
    body.resize(1200, 850)
    scroll.setWidget(body)
    scroll.show()
    qtbot.waitUntil(lambda: scroll.horizontalScrollBar().maximum() > 0)
    return scroll


def test_shift_wheel_moves_only_horizontally_and_stops_at_edges(area: QScrollArea) -> None:
    bar = area.horizontalScrollBar()
    wheel(area.viewport())
    assert 0 < bar.value() < bar.pageStep()
    wheel(area.viewport(), 120)
    assert bar.value() == 0
    wheel(area.viewport(), 120)
    bar.setValue(bar.maximum())
    wheel(area.viewport())
    assert bar.value() == bar.maximum()
    assert area.verticalScrollBar().value() == 0


def test_shift_over_editor_keeps_its_value_and_honors_pixel_delta(area: QScrollArea) -> None:
    spin = QSpinBox(area.widget())
    spin.setValue(50)
    spin.show()
    wheel(spin, 0, pixels=-17)
    assert area.horizontalScrollBar().value() == 17
    wheel(spin)
    assert area.horizontalScrollBar().value() > 17
    assert spin.value() == 50


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (QAbstractItemView.ScrollMode.ScrollPerItem, 1),
        (QAbstractItemView.ScrollMode.ScrollPerPixel, 17),
    ],
)
def test_pixel_only_wheel_respects_table_scroll_mode(
    area: QScrollArea, mode: QAbstractItemView.ScrollMode, expected: int
) -> None:
    table = QTableWidget(30, 60, area.widget())
    table.setHorizontalScrollMode(mode)
    table.show()
    bar = table.horizontalScrollBar()
    bar.setValue(20)
    wheel(table.viewport(), 0, pixels=-17)
    assert bar.value() == 20 + expected
    wheel(table.viewport(), 0, pixels=17)
    assert bar.value() == 20
    assert table.verticalScrollBar().value() == 0
    assert area.horizontalScrollBar().value() == 0


def test_nested_table_scrolls_first_and_hidden_bar_is_skipped(area: QScrollArea) -> None:
    table = QTableWidget(30, 30, area.widget())
    table.show()
    wheel(table.viewport())
    assert table.horizontalScrollBar().value() > 0
    assert table.verticalScrollBar().value() == 0
    assert area.horizontalScrollBar().value() == 0
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    wheel(table.viewport())
    assert area.horizontalScrollBar().value() > 0


def test_leave_other_gestures_and_vertical_only_content_to_qt(area: QScrollArea) -> None:
    for modifiers in (Qt.KeyboardModifier.NoModifier, _SHIFT | Qt.KeyboardModifier.ControlModifier):
        area.verticalScrollBar().setValue(0)
        wheel(area.viewport(), modifiers=modifiers)
        assert area.verticalScrollBar().value() > 0
        assert area.horizontalScrollBar().value() == 0
    wheel(area.viewport(), 0, dx=-120, modifiers=Qt.KeyboardModifier.NoModifier)
    assert area.horizontalScrollBar().value() > 0
    area.widget().resize(100, 800)
    area.verticalScrollBar().setValue(0)
    wheel(area.viewport())
    assert area.verticalScrollBar().value() > 0


def test_shutdown_detaches_filter(window: MainWindow, qtbot: QtBot) -> None:
    table = QTableWidget(30, 30)
    qtbot.addWidget(table)
    table.show()
    wheel(table.viewport())
    assert table.horizontalScrollBar().value() > 0
    window.shutdown()
    table.horizontalScrollBar().setValue(0)
    wheel(table.viewport())
    assert table.horizontalScrollBar().value() == 0
    assert table.verticalScrollBar().value() > 0


_PLAIN = Qt.KeyboardModifier.NoModifier


def test_closed_pickers_never_take_wheel_focus_or_change_value(
    window: MainWindow, area: QScrollArea
) -> None:
    # Spontaneous events from the window exercise Qt's focus transfer before delivery.
    source = QLineEdit(area.widget())
    source.move(0, 130)
    source.show()
    combo = QComboBox(area.widget())
    combo.addItems(["a", "b", "c"])
    combo.setCurrentIndex(1)
    spin = QSpinBox(area.widget())
    spin.setValue(50)
    area.raise_()
    window.activateWindow()
    QApplication.processEvents()
    handle = window.windowHandle()
    assert handle is not None
    editable = QComboBox(area.widget())
    editable.setEditable(True)
    editable.addItems(["a", "b", "c"])
    editable.setCurrentIndex(1)
    for picker in (combo, editable, spin):
        picker.setGeometry(20, 20, 140, 32)
        picker.show()
        picker.raise_()
        for focused in (False, True):
            area.verticalScrollBar().setValue(0)
            (picker if focused else source).setFocus()
            QApplication.processEvents()
            before = QApplication.focusWidget()
            assert before is (picker if focused else source)
            pos = picker.mapTo(window, picker.rect().center())
            QTest.wheelEvent(handle, pos, QPoint(0, -120))
            assert QApplication.focusWidget() is before
            assert combo.currentIndex() == editable.currentIndex() == 1 and spin.value() == 50
            assert area.verticalScrollBar().value() > 0
            area.verticalScrollBar().setValue(0)
            QTest.wheelEvent(handle, pos, QPoint(0, -120), QPoint(0, -11))
            assert area.verticalScrollBar().value() == 11
            assert QApplication.focusWidget() is before
            assert combo.currentIndex() == editable.currentIndex() == 1 and spin.value() == 50


def test_editor_children_scroll_precisely_and_chain_at_nested_edges(area: QScrollArea) -> None:
    inner = QScrollArea(area.widget())
    inner.resize(240, 160)
    body = QWidget()
    body.resize(1200, 850)
    inner.setWidget(body)
    inner.show()
    combo = QComboBox(body)
    combo.setEditable(True)
    combo.addItems(["a", "b", "c"])
    combo.setCurrentIndex(1)
    spin = QDoubleSpinBox(body)
    spin.setValue(50.5)
    combo.show()
    spin.show()
    QApplication.processEvents()
    wheel(combo, 0, pixel_x=-23, modifiers=_PLAIN)
    assert inner.horizontalScrollBar().value() == 23
    for picker in (combo, spin):
        editor = picker.findChild(QLineEdit)
        assert editor is not None
        picker.setFocus()
        for modifiers, local, outer in (
            (_PLAIN, inner.verticalScrollBar(), area.verticalScrollBar()),
            (_SHIFT, inner.horizontalScrollBar(), area.horizontalScrollBar()),
        ):
            local.setValue(0)
            outer.setValue(0)
            wheel(editor, 0, pixels=-17, modifiers=modifiers)
            assert local.value() == 17 and outer.value() == 0
            local.setValue(local.maximum())
            wheel(picker, modifiers=modifiers)
            assert outer.value() > 0 and local.value() == local.maximum()
            local.setValue(local.minimum())
            outer.setValue(32)
            wheel(editor, 0, pixels=13, modifiers=modifiers)
            assert outer.value() == 19 and local.value() == 0
        assert combo.currentIndex() == 1 and spin.value() == 50.5


def test_pickers_outside_scrollers_keep_keyboard_and_button_input(
    window: MainWindow, qtbot: QtBot
) -> None:
    host = QWidget()
    qtbot.addWidget(host)
    combo = QComboBox(host)
    combo.addItems(["a", "b", "c"])
    combo.setCurrentIndex(1)
    spin = QSpinBox(host)
    spin.setValue(50)
    spin.move(0, 45)
    host.show()
    for picker in (combo, spin):
        picker.setFocus()
        for modifiers in (_PLAIN, _SHIFT, Qt.KeyboardModifier.ControlModifier):
            wheel(picker, modifiers=modifiers)
            wheel(picker, 0, pixels=-17, modifiers=modifiers)
    assert combo.currentIndex() == 1 and spin.value() == 50
    QTest.keyClick(combo, Qt.Key.Key_Down)
    QTest.keyClick(spin, Qt.Key.Key_Down)
    assert combo.currentIndex() == 2 and spin.value() == 49
    option = QStyleOptionSpinBox()
    spin.initStyleOption(option)
    up = spin.style().subControlRect(
        QStyle.ComplexControl.CC_SpinBox, option, QStyle.SubControl.SC_SpinBoxUp, spin
    )
    QTest.mouseClick(spin, Qt.MouseButton.LeftButton, pos=up.center())
    assert spin.value() == 50


def test_open_combo_scrolls_its_list_and_never_moves_the_background(area: QScrollArea) -> None:
    combo = QComboBox(area.widget())
    combo.addItems([str(i) for i in range(120)])
    combo.setMaxVisibleItems(6)
    combo.show()
    combo.showPopup()
    QApplication.processEvents()
    try:
        popup = combo.view()
        assert popup.isVisible()
        wheel(popup.viewport(), modifiers=_PLAIN)
        assert popup.verticalScrollBar().value() > 0
        popup.verticalScrollBar().setValue(popup.verticalScrollBar().maximum())
        wheel(popup.viewport(), modifiers=_PLAIN)
        wheel(combo, modifiers=_PLAIN)
        wheel(area.viewport())
        assert area.verticalScrollBar().value() == area.horizontalScrollBar().value() == 0
    finally:
        combo.hidePopup()


def test_nested_plain_text_editor_keeps_its_scroll_and_input(area: QScrollArea) -> None:
    text = QPlainTextEdit(area.widget())
    text.resize(160, 90)
    text.setPlainText("line\n" * 100)
    text.show()
    QApplication.processEvents()
    wheel(text.viewport(), modifiers=_PLAIN)
    assert text.verticalScrollBar().value() > 0
    assert area.verticalScrollBar().value() == 0
    text.setFocus()
    QTest.keyClick(text, Qt.Key.Key_X)
    assert text.toPlainText().startswith("x")
