"""The exchange panel belongs to the workspace beside the full-height navigation."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget
from pytestqt.qtbot import QtBot

from protobench.presentation.desktop import Desktop
from protobench.presentation.main_window import MainWindow
from qt.layout_probe import clipped_widgets
from qt.panel_gestures import drag
from qt.test_desktop import desktop as desktop

pytestmark = pytest.mark.qt


def _bounds(widget: QWidget, window: QWidget) -> QRect:
    return QRect(widget.mapTo(window, QPoint()), widget.size())


def _check_panel(desktop: Desktop, panel: QWidget) -> None:
    window = desktop.owner
    rail = _bounds(desktop.rail, window)
    log = _bounds(panel, window)
    status = _bounds(window.statusBar(), window)
    assert panel.isVisible() and status.top() > log.bottom()
    assert rail.right() < log.left() == _bounds(desktop.title, window).left()
    assert rail.top() > _bounds(desktop.brand, window).bottom()
    assert rail.bottom() == log.bottom()
    assert status.top() - rail.bottom() <= desktop.fontMetrics().height()
    assert not clipped_widgets(window)


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("size", [(960, 600), (1540, 960)])
def test_opening_exchange_preserves_the_navigation_column(
    desktop: Desktop, language: str, size: tuple[int, int]
) -> None:
    desktop.ctx.translator.set_language(language)
    window = desktop.owner
    window.resize(*size)
    dock = window.exchange
    QApplication.processEvents()
    _check_panel(desktop, dock.strip)
    before = _bounds(desktop.rail, window)

    dock.strip_tabs[0].click()
    QApplication.processEvents()
    _check_panel(desktop, dock)
    assert _bounds(desktop.rail, window) == before
    assert window.size().toTuple() == size

    drag(desktop.nav_splitter.handle(1), QPoint(window.width(), 0))
    _check_panel(desktop, dock)
    dock.collapse.click()
    QApplication.processEvents()
    _check_panel(desktop, dock.strip)


def test_logs_and_settings_stay_at_the_foot_of_the_rail(desktop: Desktop) -> None:
    window = desktop.owner
    window.resize(1440, 900)
    QApplication.processEvents()
    rail = _bounds(desktop.rail, window)
    observation = desktop.nav["observation"]
    logs = desktop.nav["history"]
    settings = desktop.nav["settings"]
    assert _bounds(observation, window).bottom() < _bounds(logs, window).top()
    assert _bounds(logs, window).bottom() < _bounds(settings, window).top()
    assert rail.bottom() - _bounds(settings, window).bottom() <= desktop.fontMetrics().height()

    font = desktop.font()
    font.setPixelSize(24)
    desktop.setFont(font)
    window.resize(960, 600)
    QApplication.processEvents()
    for button in (observation, desktop.nav["catalog"]):
        button.setFocus(Qt.FocusReason.TabFocusReason)
        QApplication.processEvents()
        for visible in (button, logs, settings):
            assert window.childAt(visible.mapTo(window, visible.rect().center())) is visible

    QTest.mouseClick(logs, Qt.MouseButton.LeftButton)
    assert desktop.section == "history"
    QTest.mouseClick(settings, Qt.MouseButton.LeftButton)
    assert desktop.section == "settings"


@pytest.mark.parametrize(
    "edge",
    [
        Qt.DockWidgetArea.TopDockWidgetArea,
        Qt.DockWidgetArea.LeftDockWidgetArea,
        Qt.DockWidgetArea.RightDockWidgetArea,
    ],
)
def test_saved_exchange_edges_remain_inside_the_workspace(
    desktop: Desktop, edge: Qt.DockWidgetArea
) -> None:
    window = desktop.owner
    window.resize(1680, 940)
    host = window.dock_host
    dock = window.exchange
    dock.show_tab(1)
    host.addDockWidget(edge, dock)
    QApplication.processEvents()
    window.layouts.save("Example")
    dock.collapse.click()
    assert not dock.grip.isVisible()
    QApplication.processEvents()
    _check_panel(desktop, dock.strip)

    window.actions_["view_reset_layout"].trigger()
    QApplication.processEvents()
    _check_panel(desktop, dock)
    window.layouts.apply("Example")
    QApplication.processEvents()
    assert host.dockWidgetArea(dock) == edge and dock.isVisible()
    assert dock.tabs.currentIndex() == 1
    assert _bounds(desktop.rail, window).right() < _bounds(dock, window).left()
    assert not clipped_widgets(window)


def test_floating_exchange_restores_with_the_session(desktop: Desktop, qtbot: QtBot) -> None:
    window = desktop.owner
    window.resize(1440, 900)
    window.new_session()
    dock = window.exchange
    dock.show_tab(2)
    dock.float.click()
    QApplication.processEvents()
    assert dock.isFloating() and not dock.strip.isVisible()
    window.save_window_state()

    other = MainWindow(desktop.ctx)
    qtbot.addWidget(other)
    other.use_desktop()
    other.resize(window.size())
    other.show()
    QApplication.processEvents()
    restored = other.exchange
    assert other.tabs.count() == 2 and other.tabs.currentIndex() == 1
    assert restored.isFloating() and restored.isVisible()
    assert restored.tabs.currentIndex() == 2
    restored.float.click()
    QApplication.processEvents()
    assert other.desktop is not None and not restored.isFloating()
    _check_panel(other.desktop, restored)
    other.shutdown()


def test_short_navigation_scrolls_sections_but_keeps_the_footer(desktop: Desktop) -> None:
    window = desktop.owner
    # Use tall targets to force scrolling even on systems with small default fonts.
    for item in desktop.nav.values():
        item.setMinimumHeight(4 * desktop.fontMetrics().height())
    QApplication.processEvents()
    scroll = desktop.rail.section_scroll.verticalScrollBar()
    assert scroll.maximum() > 0
    settings = desktop.nav["settings"]
    logs = desktop.nav["history"]
    before = [_bounds(button, window) for button in (logs, settings)]
    for key in ("observation", "catalog"):
        desktop.navigate(key)
        QApplication.processEvents()
        target = desktop.nav[key]
        assert window.childAt(target.mapTo(window, target.rect().center())) is target
        assert [_bounds(button, window) for button in (logs, settings)] == before
        for button in (logs, settings):
            assert window.childAt(button.mapTo(window, button.rect().center())) is button


@pytest.mark.parametrize(
    "edge", [Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea]
)
def test_side_exchange_fits_the_minimum_window(desktop: Desktop, edge: Qt.DockWidgetArea) -> None:
    window = desktop.owner
    desktop.ctx.translator.set_language("ru")
    window.resize(1540, 960)
    dock = window.exchange
    dock.show_tab(0)
    host = window.dock_host
    host.addDockWidget(edge, dock)
    QApplication.processEvents()
    window.resize(960, 600)
    QApplication.processEvents()
    assert host.dockWidgetArea(dock) == edge
    assert window.width() == 960
    assert host.rect().contains(dock.geometry())
    assert host.rect().contains(host.centralWidget().geometry())
    assert not clipped_widgets(window)

    pages = dock.widget()
    assert isinstance(pages, QScrollArea)
    scroll = pages.horizontalScrollBar()
    assert scroll.maximum() > 0
    scroll.setValue(scroll.maximum())
    QApplication.processEvents()
    assert window.childAt(dock.clear.mapTo(window, dock.clear.rect().center())) is dock.clear


@pytest.mark.parametrize("section", ["terminal", "programs"])
def test_wide_navigation_and_side_dock_leave_a_scrollable_workspace(
    desktop: Desktop, section: str
) -> None:
    window = desktop.owner
    desktop.ctx.translator.set_language("ru")
    window.resize(960, 600)
    dock = window.exchange
    dock.show_tab(0)
    window.dock_host.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    desktop.nav[section].click()
    QApplication.processEvents()
    drag(desktop.nav_splitter.handle(1), QPoint(window.width(), 0))
    assert desktop.section == section
    assert desktop.tab.isVisible() and dock.isVisible()
    assert not clipped_widgets(window)
