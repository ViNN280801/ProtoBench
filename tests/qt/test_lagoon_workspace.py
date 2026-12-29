"""The compact catalog and exchange preview share the desktop workspace."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTabBar, QToolButton
from pytestqt.qtbot import QtBot

from protobench.application.settings import monitor
from protobench.domain.transport import Rx, Tx
from protobench.presentation.connection.device_catalog import DeviceCatalog
from protobench.presentation.desktop import Desktop
from qt.layout_probe import clipped_widgets
from qt.test_desktop import desktop as desktop
from qt.test_embedded_catalog import embedded as embedded

pytestmark = pytest.mark.qt


def test_inline_summary_leaves_room_for_examples(embedded: DeviceCatalog) -> None:
    page = embedded
    page.resize(1140, 480)
    QApplication.processEvents()
    assert page.devices.width() >= page.detail_scroll.width() * 1.8
    assert not page.detail_scroll.horizontalScrollBar().isVisible()
    assert not page.detail_scroll.verticalScrollBar().isVisible()
    assert page.preview.isVisible()
    assert page.protocol.mapTo(page.card, page.protocol.rect().topLeft()).y() > (
        page.preview.mapTo(page.card, page.preview.rect().bottomLeft()).y()
    )
    second = page.findChild(QToolButton, "catalog_example_2")
    assert second is not None and second.isVisible()
    second.click()
    page.parameters.click()
    QApplication.processEvents()
    assert page.bits.isVisible() and page.program.currentIndex() == 2
    assert not page.detail_scroll.horizontalScrollBar().isVisible()
    assert not clipped_widgets(page)


def test_desktop_exchange_preview_and_search(desktop: Desktop, qtbot: QtBot) -> None:
    owner = desktop.owner
    owner.activateWindow()
    qtbot.waitUntil(owner.isActiveWindow)
    dock = owner.exchange
    assert dock.strip.isVisible() and dock.isHidden()
    assert dock.strip.height() <= 4 * dock.fontMetrics().height()
    assert dock.last.text() == owner.ctx.t("exchange.empty")
    assert not clipped_widgets(owner)
    dock.strip_tabs[1].click()
    assert dock.tabs.currentIndex() == 1 and dock.isVisible()
    assert dock.strip.isHidden()
    dock.collapse_panel()
    find = dock.strip.findChild(QToolButton, "exchange_find")
    assert find is not None and find.isVisible() and find.accessibleName()
    find.click()
    QApplication.processEvents()
    assert dock.isVisible() and dock.tabs.currentIndex() == 0
    assert dock.search.hasFocus() and not owner.ctx.settings.get(monitor.COLLAPSED)
    dock.search.setText("12 34")
    dock.collapse.click()
    QApplication.processEvents()
    assert dock.strip.isVisible() and owner.ctx.settings.get(monitor.COLLAPSED)
    assert dock.last.text() == owner.ctx.t("monitor.no_matches")
    assert dock.counts.isVisible() and desktop.status.isVisible()
    dock.quick_pause.click()
    assert dock.pause.isChecked() and not owner.ctx.settings.get(monitor.FOLLOW)
    dock.pause.click()
    assert not dock.quick_pause.isChecked() and owner.ctx.settings.get(monitor.FOLLOW)
    assert not clipped_widgets(owner)


def test_single_exchange_header_keeps_actions_and_rows(desktop: Desktop) -> None:
    owner = desktop.owner
    owner.resize(1366, 768)
    dock = owner.exchange
    desktop.tab.log.post(Tx(1, b"XYZ", 1))
    desktop.tab.log.post(Rx(2, b"ABC"))
    dock.refresh()
    assert "41 42 43" in dock.last.text()
    dock.strip_tabs[0].click()
    QApplication.processEvents()
    header = dock.titleBarWidget()
    assert header is not None and header.isVisible()
    tabs = header.findChild(QTabBar)
    assert tabs is not None and tabs.count() == 3 and not dock.tabs.tabBar().isVisible()
    assert not clipped_widgets(owner)
    tabs.setFocus()
    QTest.keyClick(tabs, Qt.Key.Key_Right)
    assert dock.tabs.currentIndex() == 1
    assert dock.collapse.isVisible() and dock.float.isVisible()
    dock.float.click()
    assert dock.isFloating()
    dock.float.click()
    assert not dock.isFloating()
    dock.show_tab(0)
    assert tabs.currentIndex() == 0 and dock.table.rowCount() == 2
    dock.view.setCurrentIndex(dock.table.index(1, 4))
    assert dock.detail_hint.text() == dock.table.detail(dock.table.rows[1])
    dock.collapse.click()
    assert dock.strip.isVisible()
