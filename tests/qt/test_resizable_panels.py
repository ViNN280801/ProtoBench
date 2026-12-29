"""Resize the navigation rail and the selected instrument in the catalog."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys
from protobench.application.settings.facade import Settings
from protobench.presentation.connection.device_catalog import DeviceCatalog
from protobench.presentation.desktop import Desktop
from protobench.presentation.main_window import MainWindow
from qt.layout_probe import clipped_widgets
from qt.panel_gestures import drag, reset
from qt.test_desktop import desktop as desktop
from qt.test_embedded_catalog import embedded as embedded
from support import MemoryStore

pytestmark = pytest.mark.qt


def test_navigation_can_shrink_to_icons_and_reopen_at_the_chosen_width(
    desktop: Desktop, qtbot: QtBot
) -> None:
    window = desktop.owner
    window.resize(1440, 900)
    QApplication.processEvents()
    split = desktop.nav_splitter
    step = split.fontMetrics().height()
    default = split.sizes()[0]
    drag(split.handle(1), QPoint(-window.width(), 0))
    narrow = split.sizes()[0]
    assert step * 3 < narrow < default
    assert all(not button.text() and button.toolTip() for button in desktop.nav.values())
    desktop.nav["terminal"].click()
    assert desktop.section == "terminal"
    desktop.ctx.translator.set_language("ru")
    assert desktop.nav["catalog"].accessibleName() == desktop.ctx.t("desktop.catalog")
    drag(split.handle(1), QPoint(window.width(), 0))
    assert default < split.sizes()[0] <= window.width() // 4
    assert all(button.text() for button in desktop.nav.values())
    drag(split.handle(1), QPoint(-2 * step, 0))
    chosen = split.sizes()[0]
    assert desktop.ctx.settings.has(keys.NAV_WIDTH)
    window.save_window_state()
    other = MainWindow(desktop.ctx)
    qtbot.addWidget(other)
    other.use_desktop()
    other.resize(window.size())
    other.show()
    QApplication.processEvents()
    assert other.desktop is not None
    restored = other.desktop.nav_splitter
    assert abs(restored.sizes()[0] - chosen) <= 1
    reset(restored)
    assert not desktop.ctx.settings.has(keys.NAV_WIDTH)
    assert restored.sizes()[0] < chosen
    other.shutdown()


@pytest.mark.parametrize("language", ("ru", "en"))
def test_catalog_drag_keeps_filters_selection_and_a_stable_grid(
    embedded: DeviceCatalog, language: str
) -> None:
    page = embedded
    page.ctx.translator.set_language(language)
    page.search.setText("pump")
    page.serial_port.setText("COM6")
    QApplication.processEvents()
    split = page.catalog_splitter
    original = split.sizes()
    assert original[0] > original[1] and not split.opaqueResize()
    drag(split.handle(1), QPoint(-page.width(), 0))
    grid, detail = split.sizes()
    assert 0 < grid < original[0] and detail > original[1]
    assert page.search.isVisible()
    assert page.search.width() >= page.search.minimumSizeHint().width()
    assert page.devices.currentRow() == 0 and page.serial_port.text() == "COM6"
    assert page.ctx.settings.has(keys.CATALOG_SPLIT)
    page.hide()
    page.show()
    QApplication.processEvents()
    assert abs(split.sizes()[0] - grid) <= split.width() // 200 + 1
    drag(split.handle(1), QPoint(page.width(), 0))
    assert 0 < split.sizes()[1] < original[1]
    assert page.search.text() == "pump"
    assert not clipped_widgets(page)
    page.search.clear()
    page.resize(710, 440)
    QApplication.processEvents()
    settled = []
    for _ in range(8):
        QApplication.processEvents()
        settled.append((page.devices.viewport().width(), page.devices.viewport().height()))
    assert len(set(settled)) == 1
    assert min(split.sizes()) > 0 and not clipped_widgets(page)
    page.resize(1140, 570)
    reset(split)
    assert not page.ctx.settings.has(keys.CATALOG_SPLIT)
    assert split.sizes() == original


def test_damaged_panel_sizes_fall_back_to_the_original_layout(desktop: Desktop) -> None:
    panels = (
        keys.NAV_WIDTH,
        keys.CATALOG_SPLIT,
        keys.OBSERVATION_SPLIT,
        keys.CONNECTION_SPLIT,
        keys.PLOT_SPLIT,
        keys.HISTORY_SPLIT,
    )
    store = MemoryStore({key.name: "99999" for key in panels})
    settings = Settings(store, desktop.ctx.settings.registry)
    for key in panels:
        assert settings.registry.get(key.name) is key
        assert not settings.has(key) and settings.get(key) == key.default
