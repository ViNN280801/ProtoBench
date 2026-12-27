"""Connection controls at the height available beside the session workspace."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget
from pytestqt.qtbot import QtBot
from qt.layout_probe import clipped_widgets
from qt.test_connection_panel import FakeService, fake_channel_session, ftdi

from protobench.domain.devices import ChannelKind
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


@pytest.fixture(params=["ru", "en"])
def panel(
    request: pytest.FixtureRequest, qtbot: QtBot, ui_ctx: UiContext
) -> Iterator[ConnectionPanel]:
    ui_ctx.themes.apply("lagoon")
    ui_ctx.translator.set_language(request.param)
    ui_ctx.channel_sessions = fake_channel_session
    service = FakeService()
    service.devices[ChannelKind.SERIAL] = (replace(ftdi(), warnings=()),)
    bridge = DiscoveryBridge(service, ui_ctx.aliases)
    widget = ConnectionPanel(ui_ctx, bridge)
    qtbot.addWidget(widget)
    widget.resize(340, 535)
    widget.show()
    try:
        yield widget
    finally:
        widget.shutdown()
        bridge.stop()


def settle(panel: ConnectionPanel) -> QScrollArea:
    for _ in range(4):
        QApplication.processEvents()
    scroll = panel.findChild(QScrollArea)
    assert scroll is not None
    return scroll


def assert_in_view(widget: QWidget) -> None:
    assert widget.isVisible() and not widget.visibleRegion().isEmpty()


def test_empty_panel_only_prompts_once(panel: ConnectionPanel, ui_ctx: UiContext) -> None:
    for kind in (None, ChannelKind.SERIAL, None):
        panel.set_kind(kind)
        if kind is not None:
            panel.refresh_button.click()
            panel.more_button.setChecked(True)
            continue
        scroll = settle(panel)
        assert scroll.verticalScrollBar().maximum() == scroll.horizontalScrollBar().maximum() == 0
        labels = [label.text() for label in panel.findChildren(QLabel) if label.isVisible()]
        assert labels.count(ui_ctx.t("connection.choose_type")) == 1
        assert not panel.device_combo.currentText()
        assert not panel.basic.isVisible() and not panel.more_button.isVisible()
        assert not panel.more_hint.isVisible()
        assert_in_view(panel.type_combo)
        assert_in_view(panel.profile_button)
        assert not clipped_widgets(panel)


def test_basic_inputs_fit_without_scrolling(panel: ConnectionPanel) -> None:
    kinds = (ChannelKind.SERIAL, ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER, ChannelKind.UDP)
    for kind in kinds:
        panel.set_kind(kind)
        panel.refresh_button.click()
        scroll = settle(panel)
        assert scroll.horizontalScrollBar().maximum() == 0, kind
        assert scroll.verticalScrollBar().maximum() == 0, kind
        assert_in_view(panel.connect_button)
        assert_in_view(panel.connection_state)
        assert_in_view(panel.more_button)
        assert_in_view(panel.retry.enabled)
        assert not clipped_widgets(panel)


def test_connect_stays_visible_with_extended_settings(panel: ConnectionPanel) -> None:
    for kind in (ChannelKind.SERIAL, ChannelKind.UDP, ChannelKind.USB, ChannelKind.ETHERNET):
        panel.set_kind(kind)
        panel.refresh_button.click()
        if panel.more_button.isVisible():
            panel.more_button.setChecked(True)
        else:
            panel.device_settings.click()
        scroll = settle(panel)
        assert_in_view(panel.connect_button)
        assert_in_view(panel.connection_state)
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        assert_in_view(panel.connect_button)
        assert_in_view(panel.connection_state)


def test_device_summary_expands_without_changing_the_selection(panel: ConnectionPanel) -> None:
    panel.set_kind(ChannelKind.SERIAL)
    panel.refresh_button.click()
    settle(panel)
    entry = panel.current_entry()
    assert entry is not None
    assert not panel.about_key.isVisible()
    panel.about_toggle.click()
    assert panel.about_key.isVisible() and panel.about_fields.isVisible()
    panel.about_toggle.click()
    assert not panel.about_key.isVisible()
    assert panel.current_entry() == entry


def test_reset_only_changes_an_idle_channel_draft(panel: ConnectionPanel, qtbot: QtBot) -> None:
    from protobench.domain.serial import SerialSettings
    from protobench.domain.transport import ChannelState

    assert not panel.reset_button.isVisible()
    panel.set_kind(ChannelKind.SERIAL)
    panel.refresh_button.click()
    entry = panel.current_entry()
    assert entry is not None and entry.info is not None
    channel = panel.channel
    assert channel is not None
    panel.baud.setEditText("9600")
    panel.advanced.read_timeout.setValue(357)
    panel.retry.enabled.setChecked(True)
    previous = panel.draft()
    channel.set_experiment_running(True)
    panel.reset_button.click()
    assert panel.draft() == previous
    channel.set_experiment_running(False)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
    settle(panel)
    assert not panel.reset_button.isEnabled()
    assert_in_view(panel.reconnect_button)
    assert not clipped_widgets(panel)
    panel.reset_button.click()
    assert panel.channel is not None and panel.channel.state == ChannelState.OPEN
    assert panel.draft() == previous
    panel.connect_button.click()
    qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
    panel.reset_button.click()
    draft = panel.draft()
    assert channel.state == ChannelState.CLOSED
    assert draft is not None and draft.settings == SerialSettings(port=entry.info.open_target)
    assert panel.current_entry() == entry
    assert panel.baud.currentText() == "115200"
    assert not draft.retry.enabled


def test_defaults_keep_the_transport_and_do_not_connect(panel: ConnectionPanel) -> None:
    from protobench.application.connection_profiles import ChannelDraft, Retry
    from protobench.domain.ethernet import EthernetSettings
    from protobench.domain.network import TcpSettings, UdpSettings
    from protobench.domain.transport import ChannelState
    from protobench.domain.usb import HidSettings, UsbSettings

    for previous, expected in (
        (TcpSettings(port=8101), TcpSettings()),
        (TcpSettings(role="server", port=8102), TcpSettings(role="server")),
        (UdpSettings(remote_port=8103), UdpSettings()),
        (UsbSettings(timeout_ms=234), UsbSettings()),
        (HidSettings(report_id=10), HidSettings()),
        (EthernetSettings(vlan=True), EthernetSettings()),
    ):
        draft = ChannelDraft(previous, Retry(True))
        panel.apply_draft(draft, None)
        assert panel.reset_button.isEnabled()
        panel.reset_button.click()
        assert panel.kind == draft.kind
        assert panel.channel is not None and panel.channel.state == ChannelState.CLOSED
        updated = panel.draft()
        assert updated is not None and updated.settings == expected
        assert updated.retry == Retry()
        assert panel.modified()


def test_reset_keeps_saved_profile_and_drops_previous_network_target(
    panel: ConnectionPanel, ui_ctx: UiContext, tmp_path: Path
) -> None:
    from protobench.application.connection_profiles import (
        ChannelDraft,
        ConnectionProfile,
        ProfileEntry,
    )
    from protobench.domain.network import TcpSettings

    saved = ChannelDraft(TcpSettings(host="device.example", port=8765))
    profile = ConnectionProfile("Sample", saved)
    entry = ProfileEntry(tmp_path / "sample.ini", profile, False, 1.0)
    panel.apply_draft(saved, entry)
    panel.network_advanced.tls_password.setText("temporary")
    assert panel.reset_button.text() == ui_ctx.t("common.reset_defaults")
    assert panel.reset_button.toolTip() == ui_ctx.t("connection.reset_defaults_tip")
    panel.reset_button.click()
    panel.refresh_button.click()
    assert panel.saved is entry and entry.profile.channel == saved
    assert panel.modified()
    assert panel.net_host.text() == TcpSettings().host
    assert panel.net_port.value() == TcpSettings().port
    assert not panel.network_advanced.password_text()
    assert not entry.path.exists()


def test_empty_device_lists_keep_transfer_details_available(panel: ConnectionPanel) -> None:
    for kind, editor in (
        (ChannelKind.USB, panel.usb),
        (ChannelKind.HID, panel.hid),
        (ChannelKind.ETHERNET, panel.ethernet),
    ):
        panel.set_kind(kind)
        panel.refresh_button.click()
        scroll = settle(panel)
        assert not editor.isVisible()
        assert not panel.connect_reason.isVisible()
        assert_in_view(panel.device_settings)
        assert scroll.verticalScrollBar().maximum() == scroll.horizontalScrollBar().maximum() == 0
        assert not clipped_widgets(panel)
        panel.device_settings.click()
        assert editor.isVisible()
        panel.device_settings.click()
        assert not editor.isVisible()


def test_tcp_form_releases_hidden_serial_rows(panel: ConnectionPanel) -> None:
    panel.set_kind(ChannelKind.SERIAL)
    settle(panel)
    panel.set_kind(ChannelKind.TCP_CLIENT)
    settle(panel)
    last = panel.net_port.mapTo(panel.basic, panel.net_port.rect().bottomLeft())
    assert panel.basic.height() - last.y() < panel.net_port.height()
