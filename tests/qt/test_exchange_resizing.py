"""Resize both the dock and its decoding pane."""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow
from pytestqt.qtbot import QtBot

from protobench.application.settings import monitor
from protobench.presentation.desktop import Desktop
from protobench.presentation.main_window import MainWindow
from qt.layout_probe import clipped_widgets
from qt.panel_gestures import drag, reset
from qt.test_desktop import desktop as desktop

pytestmark = pytest.mark.qt


def _separator(window: QMainWindow) -> QPoint:
    center = window.centralWidget()
    edge = center.geometry().bottom() + 1
    point = QPoint(window.width() // 2, edge + 1)
    assert window.isSeparator(point)
    return point


def test_exchange_opens_by_drag_and_keeps_the_native_separator(desktop: Desktop) -> None:
    window = desktop.owner
    dock = window.exchange
    window.resize(1366, 900)
    QApplication.processEvents()
    assert dock.strip.isVisible()
    drag(dock.grip, QPoint(0, -360))
    assert dock.isVisible() and dock.strip.isHidden()
    assert not desktop.ctx.settings.get(monitor.COLLAPSED)
    chosen = dock.height()
    assert chosen >= 340
    host = window.dock_host
    drag(host, QPoint(0, 80), _separator(host))
    assert dock.minimumSizeHint().height() <= dock.height() < chosen
    drag(host, QPoint(0, -window.height()), _separator(host))
    assert dock.height() > chosen and desktop.stack.height() >= 10 * window.fontMetrics().height()
    QTest.mouseDClick(host, Qt.MouseButton.LeftButton, pos=_separator(host))
    QApplication.processEvents()
    assert dock.height() < chosen and dock.isVisible()
    dock.collapse.click()
    dock.quick_find.click()
    QApplication.processEvents()
    assert dock.search.hasFocus() and dock.strip.isHidden()
    window.resize(960, 600)
    QApplication.processEvents()
    assert not clipped_widgets(window)


def test_exchange_detail_remains_resizable_after_hiding_decoding(desktop: Desktop) -> None:
    desktop.owner.resize(1600, 900)
    dock = desktop.owner.exchange
    dock.show_tab(0)
    QApplication.processEvents()
    split = dock.exchange_list.splitter
    drag(split.handle(1), QPoint(-split.width(), 0))
    grid, pane = split.sizes()
    assert grid > 0 and pane > grid
    dock.decode.click()
    assert not dock.detail.isVisible()
    dock.decode.click()
    assert dock.detail.isVisible()
    reset(split)
    assert split.sizes()[0] > split.sizes()[1] > 0


@pytest.mark.parametrize("hide_detail", (False, True))
def test_exchange_restores_dragged_height_and_decoding_width(
    desktop: Desktop, qtbot: QtBot, hide_detail: bool
) -> None:
    window = desktop.owner
    window.resize(1440, 920)
    QApplication.processEvents()
    dock = window.exchange
    drag(dock.grip, QPoint(0, -350))
    split = dock.exchange_list.splitter
    drag(split.handle(1), QPoint(-split.width() // 5, 0))
    height = dock.height()
    width = split.sizes()[1]
    assert height >= 340 and width > split.width() // 3
    if hide_detail:
        dock.decode.click()
        QApplication.processEvents()
    window.save_window_state()

    other = MainWindow(desktop.ctx)
    qtbot.addWidget(other)
    other.use_desktop()
    other.resize(window.size())
    other.show()
    QApplication.processEvents()
    restored = other.exchange
    assert restored.isVisible() and restored.strip.isHidden()
    assert abs(restored.height() - height) <= 1
    if hide_detail:
        assert not restored.detail.isVisible()
        restored.decode.click()
        QApplication.processEvents()
    detail = restored.exchange_list.splitter
    assert abs(detail.sizes()[1] - width) <= detail.width() // 200 + 1
    other.shutdown()
