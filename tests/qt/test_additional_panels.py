"""Adjacent panels keep their controls when the workspace narrows."""

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from protobench.application.settings import app_keys as keys
from protobench.domain.devices import ChannelKind
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.context import UiContext
from protobench.presentation.desktop import Desktop
from protobench.presentation.panel_splitter import PanelSplitter
from qt.layout_probe import clipped_widgets
from qt.panel_gestures import drag, reset
from qt.test_connection_panel import book as book, ctx as ctx, panel as panel, service as service
from qt.test_desktop import desktop as desktop

pytestmark = pytest.mark.qt


@pytest.mark.parametrize("section", ("plots", "history"))
def test_sidebar_moves_and_resets_without_losing_the_current_page(
    desktop: Desktop, section: str
) -> None:
    desktop.owner.resize(1560, 920)
    desktop.nav[section].click()
    plots = desktop.tab.plots
    if section == "plots":
        plots.settings_toggle.setChecked(True)
    QApplication.processEvents()
    split = desktop.stack.findChild(PanelSplitter, section + "_splitter")
    assert split is not None and split.isVisible()
    key = keys.PLOT_SPLIT if section == "plots" else keys.HISTORY_SPLIT
    initial = split.sizes()
    drag(split.handle(1), QPoint(-split.width(), 0))
    left, right = split.sizes()
    assert 0 < left < initial[0] and right > initial[1]
    assert desktop.ctx.settings.get(key) < key.default
    if section == "plots":
        plots.settings_toggle.click()
        assert not plots.settings_panel.isVisible()
        plots.settings_toggle.click()
        QApplication.processEvents()
        assert plots.settings_panel.isVisible()
        assert abs(split.sizes()[0] - left) <= split.width() // 100
    reset(split)
    assert not desktop.ctx.settings.has(key)
    assert split.sizes() == initial
    desktop.owner.resize(960, 600)
    QApplication.processEvents()
    assert desktop.section == section
    assert not clipped_widgets(desktop.owner)


def test_connection_columns_stack_and_return_without_changing_the_draft(
    panel: ConnectionPanel, ctx: UiContext
) -> None:
    ctx.themes.apply("lagoon")
    panel.set_workspace(True)
    panel.resize(1320, 740)
    panel.set_kind(ChannelKind.SERIAL)
    panel.baud.setCurrentText("19200")
    QApplication.processEvents()
    before = panel.draft()
    split = panel.columns_splitter
    initial = split.sizes()[0]
    drag(split.handle(1), QPoint(-split.width(), 0))
    left = split.sizes()[0]
    assert 0 < left < initial
    assert ctx.settings.has(keys.CONNECTION_SPLIT)
    assert not clipped_widgets(panel)
    panel.resize(80 * panel.fontMetrics().averageCharWidth(), 740)
    QApplication.processEvents()
    assert not split.isVisible() and panel.baud.isVisible()
    panel.resize(1320, 740)
    QApplication.processEvents()
    assert split.isVisible() and abs(split.sizes()[0] - left) <= split.width() // 100
    reset(split)
    assert not ctx.settings.has(keys.CONNECTION_SPLIT)
    assert panel.draft() == before


def test_connection_resizes_with_the_main_window(desktop: Desktop) -> None:
    window = desktop.owner
    # A newly discovered host port would change the draft while the window is resizing.
    window.bridge.stop()
    window.resize(1680, 920)
    desktop.nav["connection"].click()
    panel = desktop.tab.panel
    QApplication.processEvents()
    gap = panel.type_combo.y() - panel.profile_button.geometry().bottom()
    assert 0 < gap <= 2 * panel.fontMetrics().height()
    panel.set_kind(ChannelKind.SERIAL)
    panel.baud.setCurrentText("19200")
    QApplication.processEvents()
    split = panel.columns_splitter
    assert split.isVisible()
    drag(split.handle(1), QPoint(-split.width() // 10, 0))
    widths = split.sizes()
    draft = panel.draft()

    window.resize(960, 600)
    QApplication.processEvents()
    assert window.width() == 960
    assert panel.baud.isVisible() and not clipped_widgets(window)

    window.resize(1680, 920)
    QApplication.processEvents()
    assert split.isVisible() and abs(split.sizes()[0] - widths[0]) <= split.width() // 100
    assert panel.draft() == draft and not clipped_widgets(window)
