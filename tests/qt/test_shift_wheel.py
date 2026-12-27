"""Horizontal wheel navigation in the main window and secondary windows."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QScrollArea,
    QSpinBox,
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
    modifiers: Qt.KeyboardModifier = _SHIFT,
) -> None:
    event = QWheelEvent(
        QPointF(),
        QPointF(),
        QPoint(0, pixels),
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
