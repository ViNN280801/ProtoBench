"""Embedded workspaces keep their original per-session controls and channel state."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QPushButton, QToolButton
from pytestqt.qtbot import QtBot
from qt.layout_probe import clipped_widgets
from qt.test_connection_panel import FakeService, fake_channel_session

from protobench.application.exchange import Exchange
from protobench.application.protocol_editor import LibraryEntry
from protobench.domain.devices import ChannelKind
from protobench.domain.transport import Rx, Tx
from protobench.presentation.areas.terminal import TerminalArea
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


@pytest.mark.parametrize("language", ["ru", "en"])
def test_channel_shortcuts_keep_drafts_and_actual_device(
    qtbot: QtBot, ui_ctx: UiContext, language: str
) -> None:
    ui_ctx.themes.apply("lagoon")
    ui_ctx.translator.set_language(language)
    ui_ctx.channel_sessions = fake_channel_session
    bridge = DiscoveryBridge(FakeService(), ui_ctx.aliases)
    panel = ConnectionPanel(ui_ctx, bridge)
    qtbot.addWidget(panel)
    try:
        panel.resize(1140, 580)
        panel.set_workspace(True)
        panel.show()
        for kind in (ChannelKind.SERIAL, ChannelKind.TCP_CLIENT, ChannelKind.UDP):
            button = panel.findChild(QPushButton, "channel_" + kind.value)
            assert button is not None
            button.click()
            assert panel.kind is kind
            assert button.isChecked()
            assert panel.type_combo.currentData() == kind.value
            QApplication.processEvents()
            assert not clipped_widgets(panel)
        panel.set_kind(ChannelKind.SERIAL)
        panel.baud.setCurrentText("9600")
        before = panel.draft()
        entry = LibraryEntry("meter", "1", "", "")
        panel.set_reference(entry, "Meter A", 4)
        for name, signal in (
            ("connection_protocol", panel.protocol_requested),
            ("connection_programs", panel.programs_requested),
            ("channel_devices", panel.devices_requested),
        ):
            action = panel.findChild(QPushButton, name)
            assert action is not None
            with qtbot.waitSignal(signal, timeout=300):
                action.click()
        panel.set_reference(None)
        panel.set_workspace(False)
        panel.resize(340, 535)
        QApplication.processEvents()
        assert panel.draft() == before
        assert panel.connect_button.isVisible()
        assert not clipped_widgets(panel)
    finally:
        panel.shutdown()
        bridge.stop()


def test_terminal_segments_and_bounded_exchange(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.themes.apply("lagoon")
    tab = TerminalArea(ui_ctx)
    qtbot.addWidget(tab)
    tab.set_workspace(True)
    tab.resize(1130, 555)
    tab.show()
    tab.line.setText("33")
    text = tab.findChild(QPushButton, "send_mode_text")
    assert text is not None
    text.click()
    assert tab.mode.currentData() == "text" and tab.ending.isVisible()
    assert tab.line.text() == "33"
    tab.defaults.click()
    assert not text.isChecked() and tab.mode.currentData() == "hex"
    for i in range(20):
        tab.log.post(Rx(i, b"test"))
    tab.log.post(Tx(21, b"new", 1))
    tab.refresh()
    feed = tab.feed
    assert feed is not None
    assert feed.view.rowCount() == 6
    count = feed.view.item(0, 3)
    assert count is not None and count.text() == "3"
    expand = tab.findChild(QToolButton, "terminal_exchange_open")
    assert expand is not None
    with qtbot.waitSignal(tab.exchange_requested, timeout=300):
        expand.click()
    tab.log.clear()
    tab.refresh()
    assert not feed.view.rowCount()
    tab.bind(None, Exchange("another"))
    tab.log.post(Rx(1, b"a"))
    tab.refresh()
    assert feed.view.rowCount() == 1
    tab.set_workspace(False)
    assert tab.mode.isVisible() and not feed.isVisible()
    assert tab.line.text() == "33"


def test_workspace_editors_show_their_active_documents(qtbot: QtBot, ui_ctx: UiContext) -> None:
    from protobench.presentation.areas.programs import ProgramsArea
    from protobench.presentation.areas.protocol_editor import ProtocolArea

    ui_ctx.themes.apply("lagoon")
    protocol = ProtocolArea(ui_ctx)
    qtbot.addWidget(protocol)
    program = ProgramsArea(ui_ctx)
    qtbot.addWidget(program)
    try:
        for area in (protocol, program):
            area.show_workspace()
            area.resize(760, 422)
            area.show()
            QApplication.processEvents()
            assert not clipped_widgets(area)
        assert protocol._commands_heading.accessibleName() == protocol.draft.name
        protocol._review.click()
        assert protocol.props.currentIndex() == 2
        assert program._steps_heading.accessibleName() == program.editor.model.name
    finally:
        protocol.shutdown()
        program.shutdown()


def test_plot_workspace_shows_only_active_curve_readings(qtbot: QtBot, ui_ctx: UiContext) -> None:
    from protobench.presentation.areas.plots import PlotsArea

    ui_ctx.themes.apply("lagoon")
    plots = PlotsArea(ui_ctx)
    qtbot.addWidget(plots)
    plots.show_workspace()
    try:
        plots.resize(960, 520)
        plots.show()
        assert not plots._metrics_host.isVisible()
        canvas = plots.add_plot_widget()
        series_id = canvas.settings.curves[0].id
        assert plots.ingest_values(series_id, [(0.2, 10.5), (0.3, 3.4)]) == 2
        plots.flush()
        assert [label.accessibleName() for _, label in plots._metrics] == ["3.4", "10.5", "0.3"]
        assert plots._metrics_host.isVisible()
        plots.add_plot_widget()
        assert not plots._metrics_host.isVisible()
        plots.set_active_plot(canvas)
        assert plots._metrics_host.isVisible()
        plots.remove_plot(canvas)
        assert not plots._metrics_host.isVisible()
    finally:
        plots.shutdown()
