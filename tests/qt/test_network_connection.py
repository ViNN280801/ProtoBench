"""Network connection UI: TCP/UDP settings, TLS group, persistence and real opens."""

from __future__ import annotations

import socket
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QToolButton
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.network_settings import TcpSettingsFacade, UdpSettingsFacade
from protobench.application.transport.session import ChannelSession, EventKind, SessionStateError
from protobench.domain.devices import ChannelKind
from protobench.domain.network import TcpSettings, TlsNegotiated, TlsSettings, UdpSettings
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Frame,
    PeersChanged,
    TxStatus,
    ControlOp,
    SendRequest,
    StateChanged,
    TlsNegotiatedChanged,
)
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.presentation import messages
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.connection.network_settings_panel import (
    NetworkAdvancedSettings,
    format_multicast_groups,
    parse_multicast_groups,
)
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt
TCP = ChannelKind.TCP_CLIENT
SERVER = ChannelKind.TCP_SERVER
UDP = ChannelKind.UDP
PEM = Path(__file__).resolve().parents[1] / "data" / "tls"


class PanelWorker:
    def __init__(self) -> None:
        self.delivery: SessionDelivery | None = None
        self.alive = False

    def start(self) -> None:
        assert self.delivery is not None
        self.alive = True
        self.delivery.put(StateChanged(ChannelState.OPEN))

    def submit(self, request: SendRequest) -> None:
        del request

    def cancel(self, tx_id: int) -> None:
        del tx_id

    def control(self, op: ControlOp) -> None:
        del op

    def reconnect(self) -> None:
        return

    def set_reconnect_enabled(self, enabled: bool) -> None:
        del enabled

    def close(self) -> None:
        assert self.delivery is not None
        self.alive = False
        self.delivery.put(StateChanged(ChannelState.CLOSED))

    def is_alive(self) -> bool:
        return self.alive


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    del qtbot
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    context = build(app, tmp_path / "network-ui.ini")
    assert context.discovery is not None
    context.discovery.stop(1.0)
    return context


def make_panel(
    qtbot: QtBot, ctx: UiContext, *, platform: str = "win32"
) -> tuple[ConnectionPanel, PanelWorker, ChannelSession]:
    worker = PanelWorker()
    clock = PerfCounterClock()

    def factory(delivery: SessionDelivery) -> PanelWorker:
        worker.delivery = delivery
        return worker

    session = ChannelSession("network-panel", factory, clock)
    panel = ConnectionPanel(
        ctx, DiscoveryBridge(None, None), channel_session=session, platform=platform
    )
    qtbot.addWidget(panel)
    panel.show()
    return panel, worker, session


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def group_button(adv: NetworkAdvancedSettings, key: str) -> QToolButton:
    button = adv.findChild(QToolButton, f"network_group_{key}")
    assert button is not None
    return button


def wait_session_state(qtbot: QtBot, session: ChannelSession, state: ChannelState) -> None:
    """Sessions without a panel have no Qt pump; drain their control lane manually."""

    def reached() -> bool:
        session.drain_control()
        return session.state is state

    qtbot.waitUntil(reached, timeout=3000)


def test_basic_fields_restore_save_and_switch_between_kinds(qtbot: QtBot, ctx: UiContext) -> None:
    TcpSettingsFacade(ctx.settings).save(
        TcpSettings(host="192.0.2.10", port=6000, local_host="", local_port=0)
    )
    UdpSettingsFacade(ctx.settings).save(
        UdpSettings(
            bind_host="127.0.0.1",
            bind_port=7000,
            remote_host="192.0.2.11",
            remote_port=7001,
            reply_to_last_sender=False,
        )
    )
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    assert panel.net_host.text() == "192.0.2.10" and panel.net_port.value() == 6000
    assert panel._tcp_page.isVisible() and not panel._udp_page.isVisible()
    assert panel._net_host_label.text() == ctx.t("connection.network.remote_host")

    panel.net_host.setText("device.example")
    panel.net_port.setValue(6100)
    stored = TcpSettingsFacade(ctx.settings).load()
    assert stored.host == "device.example" and stored.port == 6100
    assert stored.role == "client"

    panel.set_kind(SERVER)
    assert panel._net_host_label.text() == ctx.t("connection.network.bind_host")
    assert TcpSettingsFacade(ctx.settings).load().role == "server"
    assert TcpSettingsFacade(ctx.settings).load().host == "device.example"

    panel.set_kind(UDP)
    assert panel._udp_page.isVisible() and not panel._tcp_page.isVisible()
    assert panel.udp_bind_host.text() == "127.0.0.1"
    assert panel.udp_bind_port.value() == 7000
    assert panel.udp_remote_host.text() == "192.0.2.11"
    assert panel.udp_remote_port.value() == 7001
    panel.udp_remote_host.setText("239.255.0.1")
    panel.udp_remote_port.setValue(7100)
    panel.udp_reply.setChecked(True)
    udp = UdpSettingsFacade(ctx.settings).load()
    assert udp.remote_host == "239.255.0.1" and udp.remote_port == 7100
    assert udp.reply_to_last_sender is True

    panel.set_kind(TCP)
    assert panel.net_host.text() == "device.example"
    assert panel.net_port.value() == 6100


def test_advanced_groups_follow_kind_and_role(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    assert not panel.advanced.isVisible() and adv.isVisible()
    assert group_button(adv, "network_local").isVisible()
    assert not group_button(adv, "network_server").isVisible()
    assert group_button(adv, "network_socket").isVisible()
    assert group_button(adv, "network_tls").isVisible()
    assert not group_button(adv, "network_multicast").isVisible()
    assert not group_button(adv, "network_udp").isVisible()
    assert adv.server_name.isVisible() and not adv.client_auth.isVisible()
    assert adv.present_client_cert.isVisible()

    panel.set_kind(SERVER)
    assert not group_button(adv, "network_local").isVisible()
    assert group_button(adv, "network_server").isVisible()
    assert adv.client_auth.isVisible() and not adv.server_name.isVisible()
    assert not adv.present_client_cert.isVisible()

    panel.set_kind(UDP)
    for key in ("network_local", "network_server", "network_socket", "network_tls"):
        assert not group_button(adv, key).isVisible()
    assert group_button(adv, "network_multicast").isVisible()
    assert group_button(adv, "network_udp").isVisible()


def test_advanced_values_persist_and_restore(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.local_host.setText("127.0.0.2")
    adv.local_port.setValue(5001)
    adv.auto_reconnect.setChecked(True)
    adv.connect_timeout.setValue(2500)
    adv.nodelay.setChecked(False)
    adv.keepalive.setChecked(True)
    adv.keepalive_idle.setValue(30)
    adv.keepalive_interval.setValue(5)
    adv.recv_buffer.setValue(4096)
    adv.send_buffer.setValue(8192)
    adv.reuse_address.setChecked(True)
    adv.linger.setChecked(True)
    adv.linger_s.setValue(3)
    adv.tls_enabled.setChecked(True)
    adv.ca_source.setCurrentIndex(adv.ca_source.findData("custom"))
    adv.tls_ca_path.setText("C:/tls/ca.pem")
    adv.server_name.setText("device.example")
    stored = TcpSettingsFacade(ctx.settings).load()
    assert stored.local_host == "127.0.0.2" and stored.local_port == 5001
    assert stored.auto_reconnect and stored.connect_timeout_ms == 2500
    assert not stored.nodelay and stored.keepalive
    assert stored.keepalive_idle_s == 30 and stored.keepalive_interval_s == 5
    assert stored.recv_buffer == 4096 and stored.send_buffer == 8192
    assert stored.reuse_address and stored.linger and stored.linger_s == 3
    assert stored.tls.enabled and stored.tls.ca_source == "custom"
    assert stored.tls.ca_path == "C:/tls/ca.pem"
    assert stored.tls.server_name == "device.example"

    second, _worker2, _session2 = make_panel(qtbot, ctx)
    second.set_kind(TCP)
    second.more_button.setChecked(True)
    adv2 = second.network_advanced
    assert adv2.local_host.text() == "127.0.0.2"
    assert adv2.connect_timeout.value() == 2500
    assert adv2.keepalive_idle.value() == 30
    assert str(adv2.ca_source.currentData()) == "custom"
    assert adv2.tls_ca_path.text() == "C:/tls/ca.pem"
    assert adv2.tls_enabled.isChecked()


def test_tls_configuration_errors_block_connect(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.tls_enabled.setChecked(True)
    adv.ca_source.setCurrentIndex(adv.ca_source.findData("custom"))
    expected = ctx.t("network.error.tls_ca_path_required")
    assert adv.tls_error.text() == expected and adv.tls_error.isVisible()
    assert not panel.connect_button.isEnabled()
    assert panel.connect_reason.text() == expected
    adv.tls_ca_path.setText(str(PEM / "ca.pem"))
    qtbot.waitUntil(panel.connect_button.isEnabled)
    assert not adv.tls_error.isVisible()
    assert panel.connect_button.isEnabled()

    panel.set_kind(SERVER)
    adv.tls_ca_path.setText("")
    assert adv.tls_error.text() == ctx.t("network.error.tls_cert_required")
    assert not panel.connect_button.isEnabled()
    adv.tls_cert_path.setText(str(PEM / "server-combined.pem"))
    qtbot.waitUntil(panel.connect_button.isEnabled)


def test_encrypt_only_requires_confirmation_and_warns(
    qtbot: QtBot, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    answers: list[int] = []
    changes: list[str] = []
    ctx.settings.subscribe(changes.append)

    def answer(value: int) -> object:
        def ask(*_args: object, **_kwargs: object) -> int:
            assert TcpSettingsFacade(ctx.settings).load().tls.verify == "verify"
            answers.append(value)
            return value

        return ask

    monkeypatch.setattr(messages, "ask", answer(1))
    index = adv.verify.findData("encrypt_only")
    adv.verify.setCurrentIndex(index)
    adv.verify.activated.emit(index)
    assert str(adv.verify.currentData()) == "verify"
    assert answers == [1]
    assert "tcp/tls/verify" not in changes
    assert not adv.tls_encrypt_warning.isVisible()

    monkeypatch.setattr(messages, "ask", answer(0))
    adv.verify.setCurrentIndex(index)
    adv.verify.activated.emit(index)
    assert str(adv.verify.currentData()) == "encrypt_only"
    assert answers == [1, 0]
    assert changes.count("tcp/tls/verify") == 1
    assert TcpSettingsFacade(ctx.settings).load().tls.verify == "encrypt_only"
    assert adv.tls_encrypt_warning.isVisible()
    assert adv.tls_encrypt_warning.text() == ctx.t("connection.network.tls_encrypt_warning")


def test_platform_capabilities_disable_fields_with_reasons(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx, platform="win32")
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    assert not adv.keepalive_count.isEnabled()
    assert adv.keepalive_count_reason.text() == ctx.t("network.capability.keepalive_count_windows")
    panel.set_kind(UDP)
    assert not adv.reuse_port.isEnabled()
    assert adv.reuse_port_reason.text() == ctx.t("network.capability.reuse_port_windows")

    linux_panel, _worker2, _session2 = make_panel(qtbot, ctx, platform="linux")
    linux_panel.set_kind(TCP)
    linux_panel.more_button.setChecked(True)
    adv2 = linux_panel.network_advanced
    adv2.expand_all()
    assert adv2.keepalive_count.isEnabled()
    linux_panel.set_kind(UDP)
    assert adv2.reuse_port.isEnabled()


def test_parse_and_format_multicast_groups() -> None:
    groups = parse_multicast_groups("239.255.0.1, 239.255.0.2;239.255.0.1")
    assert groups == ("239.255.0.1", "239.255.0.2")
    assert format_multicast_groups(groups) == "239.255.0.1, 239.255.0.2"
    assert parse_multicast_groups("   ") == ()
    for bad in ("192.0.2.1", "not-an-ip", "239.255.0.1, x"):
        with pytest.raises(ValueError):
            parse_multicast_groups(bad)


def test_udp_invalid_multicast_blocks_connect_and_is_not_saved(
    qtbot: QtBot, ctx: UiContext
) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(UDP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.multicast_groups.setText("192.0.2.1")
    assert not panel.connect_button.isEnabled()
    assert panel.connect_reason.text() == ctx.t("connection.network.error.multicast_groups")
    assert UdpSettingsFacade(ctx.settings).load().multicast_groups == ()
    adv.multicast_groups.setText("239.255.0.1, 239.255.0.2")
    assert panel.connect_button.isEnabled()
    adv.broadcast.setChecked(True)
    adv.multicast_ttl.setValue(4)
    adv.max_datagram.setValue(1400)
    stored = UdpSettingsFacade(ctx.settings).load()
    assert stored.multicast_groups == ("239.255.0.1", "239.255.0.2")
    assert stored.broadcast and stored.multicast_ttl == 4 and stored.max_datagram == 1400


def test_search_and_only_changed_filter_network_fields(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.search.setText(ctx.t("connection.network.connect_timeout"))
    assert adv.connect_timeout.isVisible()
    assert not adv.local_host.isVisible()
    adv.search.setText("")
    adv.only_changed.setChecked(True)
    assert not adv.connect_timeout.isVisible()
    adv.connect_timeout.setValue(9000)
    assert adv.connect_timeout.isVisible()


def test_retranslate_updates_network_texts_and_keeps_values(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    ctx.translator.set_language("en")
    panel.retranslate()
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    panel.net_host.setText("device.example")
    english = panel._net_host_label.text()
    assert english == ctx.t("connection.network.remote_host")
    ctx.translator.set_language("ru")
    panel.retranslate()
    assert panel._net_host_label.text() == ctx.t("connection.network.remote_host")
    assert panel._net_host_label.text() != english
    assert adv.verify.itemText(0) == ctx.t("connection.network.verify.verify")
    assert adv.group_title("network_tls") == ctx.t("connection.group.network_tls")
    assert panel.net_host.text() == "device.example"


def test_tls_password_is_published_once_and_cleared_on_open(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.tls_enabled.setChecked(True)
    adv.ca_source.setCurrentIndex(adv.ca_source.findData("custom"))
    adv.tls_ca_path.setText(str(PEM / "ca.pem"))
    adv.tls_password.setText("secret-pass")
    qtbot.waitUntil(panel.connect_button.isEnabled)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.OPEN)
    assert ctx.channel_kinds is not None and ctx.channel_kinds.get(session.session_id) is TCP
    assert ctx.tls_passwords is not None
    assert ctx.tls_passwords.take(session.session_id) == "secret-pass"
    assert adv.tls_password.text() == ""
    assert "secret-pass" not in str(ctx.settings.profile_texts())


def test_saved_endpoint_selection_fills_host_and_port(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.endpoint.setText("Example.ORG:502")
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)
    assert panel.net_host.text().lower() == "example.org"
    assert panel.net_port.value() == 502
    stored = TcpSettingsFacade(ctx.settings).load()
    assert stored.host.lower() == "example.org" and stored.port == 502


def test_negotiated_tls_values_are_shown_retranslated_and_cleared(
    qtbot: QtBot, ctx: UiContext
) -> None:
    panel, worker, session = make_panel(qtbot, ctx)
    ctx.translator.set_language("en")
    panel.retranslate()
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.OPEN)
    info = TlsNegotiated(version="TLSv1.3", cipher="TLS_AES_256_GCM_SHA384")
    assert worker.delivery is not None
    worker.delivery.put(TlsNegotiatedChanged(info))
    expected = ctx.t("connection.network.tls_negotiated", version=info.version, cipher=info.cipher)
    qtbot.waitUntil(lambda: adv.tls_negotiated.text() == expected)
    assert adv.tls_negotiated.isVisible()
    ctx.translator.set_language("ru")
    panel.retranslate()
    assert adv.tls_negotiated.text() == ctx.t(
        "connection.network.tls_negotiated", version=info.version, cipher=info.cipher
    )
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.CLOSED)
    qtbot.waitUntil(lambda: not adv.tls_negotiated.isVisible())


def test_real_app_factory_opens_tcp_client_from_panel(qtbot: QtBot, ctx: UiContext) -> None:
    assert ctx.channel_sessions is not None
    port = free_port()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", port))
    listener.listen(1)
    listener.settimeout(2.0)
    session = ctx.channel_sessions("real-tcp-panel")
    panel = ConnectionPanel(
        ctx, DiscoveryBridge(None, None), channel_session=session, platform="win32"
    )
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(TCP)
    panel.net_host.setText("127.0.0.1")
    panel.net_port.setValue(port)
    try:
        panel.connect_button.click()
        qtbot.waitUntil(lambda: session.state is ChannelState.OPEN, timeout=3000)
        conn, _address = listener.accept()
        conn.close()
        panel.connect_button.click()
        qtbot.waitUntil(lambda: session.state is ChannelState.CLOSED, timeout=3000)
    finally:
        listener.close()


def test_real_app_factory_opens_tcp_server_and_udp(qtbot: QtBot, ctx: UiContext) -> None:
    assert ctx.channel_sessions is not None and ctx.channel_kinds is not None
    tcp_port = free_port()
    TcpSettingsFacade(ctx.settings).save(
        TcpSettings(role="server", host="127.0.0.1", port=tcp_port, connect_timeout_ms=1000)
    )
    ctx.channel_kinds.set("real-server", SERVER)
    server_session = ctx.channel_sessions("real-server")
    server_session.open()
    try:
        wait_session_state(qtbot, server_session, ChannelState.OPEN)
        raw = socket.create_connection(("127.0.0.1", tcp_port), timeout=2.0)
        raw.close()
    finally:
        server_session.close()
    wait_session_state(qtbot, server_session, ChannelState.CLOSED)

    udp_port = free_udp_port()
    UdpSettingsFacade(ctx.settings).save(
        UdpSettings(
            bind_host="127.0.0.1",
            bind_port=udp_port,
            remote_host="127.0.0.1",
            remote_port=free_udp_port(),
        )
    )
    ctx.channel_kinds.set("real-udp", UDP)
    udp_session = ctx.channel_sessions("real-udp")
    udp_session.open()
    try:
        wait_session_state(qtbot, udp_session, ChannelState.OPEN)
    finally:
        udp_session.close()
    wait_session_state(qtbot, udp_session, ChannelState.CLOSED)


@pytest.mark.parametrize("selected", [True, False])
def test_server_session_addresses_one_or_all(
    qtbot: QtBot, ctx: UiContext, *, selected: bool
) -> None:
    assert ctx.channel_sessions is not None and ctx.channel_kinds is not None
    addr = ("127.0.0.1", free_port())
    TcpSettingsFacade(ctx.settings).save(
        TcpSettings(
            role="server", host=addr[0], port=addr[1], send_target="selected" if selected else "all"
        )
    )
    ctx.channel_kinds.set("target", SERVER)
    session = ctx.channel_sessions("target")
    peers: list[tuple[str, ...]] = []
    session.subscribe(
        frozenset({EventKind.PEERS}),
        lambda e: peers.append(e.peers) if isinstance(e, PeersChanged) else None,
    )

    def has_peers(count: int) -> bool:
        session.drain_control()
        return bool(peers) and len(peers[-1]) == count

    session.open()
    try:
        wait_session_state(qtbot, session, ChannelState.OPEN)
        lease = session.acquire("test")
        if not selected:
            early = session.send_raw(lease, b"early")
            qtbot.waitUntil(lambda: (session.drain_control(), early.status is TxStatus.ERROR)[1])
            assert session.state is ChannelState.OPEN
        with socket.create_connection(addr, timeout=1) as b:
            with socket.create_connection(addr, timeout=1) as a:
                peer = f"127.0.0.1:{a.getsockname()[1]}"
                qtbot.waitUntil(lambda: has_peers(2))
                if selected:
                    with pytest.raises(SessionStateError, match="peer_required"):
                        session.send_raw(lease, b"unsafe")
                    session.send_raw(lease, b"X", target=peer)
                    assert a.recv(16) == b"X"
                    b.settimeout(0.15)
                    with pytest.raises(TimeoutError):
                        b.recv(16)
                else:
                    session.send_raw(lease, b"B")
                    assert a.recv(16) == b.recv(16) == b"B"
            qtbot.waitUntil(lambda: has_peers(1))
            stale = session.send_raw(lease, b"old", target=peer)
            qtbot.waitUntil(lambda: (session.drain_control(), stale.status is TxStatus.ERROR)[1])
            assert session.state is ChannelState.OPEN
            session.send_raw(lease, b"Y", target=f"127.0.0.1:{b.getsockname()[1]}")
            b.settimeout(1)
            assert b.recv(16) == b"Y"
    finally:
        session.close()
        wait_session_state(qtbot, session, ChannelState.CLOSED)


@pytest.mark.parametrize("reply", [True, False])
def test_udp_session_datagrams(qtbot: QtBot, ctx: UiContext, *, reply: bool) -> None:
    assert ctx.channel_sessions is not None and ctx.channel_kinds is not None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(1)
        addr = ("127.0.0.1", free_udp_port())
        UdpSettingsFacade(ctx.settings).save(
            UdpSettings(
                bind_host=addr[0],
                bind_port=addr[1],
                remote_host=addr[0],
                remote_port=receiver.getsockname()[1],
                reply_to_last_sender=reply,
            )
        )
        ctx.channel_kinds.set("udp", UDP)
        session = ctx.channel_sessions("udp")
        events: list[object] = []
        session.subscribe(frozenset({EventKind.ERROR, EventKind.FRAME}), events.append)
        session.open()
        try:
            wait_session_state(qtbot, session, ChannelState.OPEN)
            lease = session.acquire("test")
            if reply:
                tx = session.send_raw(lease, b"early")
                qtbot.waitUntil(
                    lambda: (
                        session.drain_control(),
                        ChannelError("network.error.no_sender") in events,
                    )[1]
                )
                assert tx.status is TxStatus.ERROR and session.state is ChannelState.OPEN
                receiver.sendto(b"request", addr)
                qtbot.waitUntil(
                    lambda: (session.drain_control(), any(isinstance(e, Frame) for e in events))[1]
                )
            session.send_raw(lease, b"")
            assert receiver.recvfrom(32) == (b"", addr)
            receiver.settimeout(0.1)
            with pytest.raises(TimeoutError):
                receiver.recvfrom(32)
        finally:
            session.close()
            wait_session_state(qtbot, session, ChannelState.CLOSED)


@pytest.mark.parametrize(
    ("enabled", "experiment"), [(True, False), (False, False), (False, True), (True, True)]
)
def test_tcp_session_reconnect_policy(
    qtbot: QtBot, ctx: UiContext, *, enabled: bool, experiment: bool
) -> None:
    assert ctx.channel_sessions is not None and ctx.channel_kinds is not None
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        TcpSettingsFacade(ctx.settings).save(
            TcpSettings(host="127.0.0.1", port=listener.getsockname()[1], auto_reconnect=enabled)
        )
        ctx.channel_kinds.set("policy", TCP)
        session = ctx.channel_sessions("policy")
        session.set_experiment_running(experiment)
        session.open()
        try:
            wait_session_state(qtbot, session, ChannelState.OPEN)
            listener.accept()[0].close()
            if enabled or experiment:
                wait_session_state(qtbot, session, ChannelState.RECONNECTING)
                wait_session_state(qtbot, session, ChannelState.OPEN)
                session.set_experiment_running(False)
                listener.accept()[0].close()
            wait_session_state(
                qtbot, session, ChannelState.RECONNECTING if enabled else ChannelState.CLOSED
            )
        finally:
            session.close()
            wait_session_state(qtbot, session, ChannelState.CLOSED)


@pytest.mark.parametrize("field", ["server_name", "local_host"])
def test_invalid_advanced_host_edits_recover(qtbot: QtBot, ctx: UiContext, field: str) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.tls_enabled.setChecked(True)
    edit = adv.server_name if field == "server_name" else adv.local_host
    QTest.keyClicks(edit, "test device")
    for language in ("ru", "en"):
        ctx.translator.set_language(language)
        panel.retranslate()
        assert not panel.connect_button.isEnabled()
        assert panel.connect_reason.text() == ctx.t("connection.network.error.invalid")
    edit.selectAll()
    QTest.keyClicks(edit, "127.0.0.1")
    assert panel.connect_button.isEnabled()


@pytest.mark.parametrize("groups", ['["127.0.0.1"]', '["239.1.1.1","239.1.1.1"]', '["bad"]'])
def test_panel_recovers_only_bad_multicast_groups(
    qtbot: QtBot, ctx: UiContext, groups: str
) -> None:
    from support import MemoryStore
    from protobench.application.settings.facade import Settings

    ctx.settings = Settings(
        MemoryStore({"udp/multicast_groups": groups, "udp/bind_port": "6201"}),
        ctx.settings.registry,
    )
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(UDP)
    assert panel.network_advanced.multicast_groups.text() == ""
    assert panel.udp_bind_port.value() == 6201


def test_tls_file_errors_are_local_and_checked_off_gui(
    qtbot: QtBot, ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.infrastructure.transports.tcp import tls
    from protobench.infrastructure.transports.tcp.tls_files import read_pem_bytes

    reads: list[int] = []

    def recording_read(path: str) -> bytes:
        reads.append(threading.get_ident())
        return read_pem_bytes(path)

    monkeypatch.setattr(tls, "read_pem_bytes", recording_read)
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.tls_enabled.setChecked(True)
    adv.ca_source.setCurrentIndex(adv.ca_source.findData("custom"))
    adv.tls_ca_path.setText(str(tmp_path / "missing.pem"))
    assert not panel.connect_button.isEnabled()
    qtbot.waitUntil(
        lambda: panel.connect_reason.text() == ctx.t("network.error.tls_file_unreadable")
    )
    assert adv.tls_ca_reason.text() == panel.connect_reason.text() and adv.tls_ca_reason.isVisible()
    adv.tls_ca_path.setText(str(PEM / "ca.pem"))
    qtbot.waitUntil(panel.connect_button.isEnabled)
    panel.set_kind(SERVER)
    bad = tmp_path / "broken.pem"
    bad.write_bytes(b"invalid certificate")
    adv.tls_cert_path.setText(str(bad))
    qtbot.waitUntil(lambda: adv.tls_cert_reason.text() == ctx.t("network.error.tls_cert_rejected"))
    assert not panel.connect_button.isEnabled() and adv.tls_cert_reason.isVisible()
    for language in ("en", "ru"):
        ctx.translator.set_language(language)
        panel.retranslate()
        assert adv.tls_cert_reason.text() == ctx.t("network.error.tls_cert_rejected")
    adv.tls_cert_path.setText(str(PEM / "server-chain.pem"))
    adv.tls_key_path.setText(str(tmp_path / "missing.key"))
    qtbot.waitUntil(lambda: adv.tls_key_reason.text() == ctx.t("network.error.tls_file_unreadable"))
    assert not panel.connect_button.isEnabled() and adv.tls_key_reason.isVisible()
    adv.tls_key_path.setText(str(PEM / "client.key"))
    qtbot.waitUntil(lambda: adv.tls_cert_reason.text() == ctx.t("network.error.tls_cert_rejected"))
    assert adv.tls_key_reason.text() == adv.tls_cert_reason.text()
    assert not panel.connect_button.isEnabled()
    adv.tls_key_path.setText(str(PEM / "server.key"))
    qtbot.waitUntil(panel.connect_button.isEnabled)
    assert reads and threading.get_ident() not in reads


def test_tls_validation_discards_old_results_and_does_not_block_qt(
    qtbot: QtBot, ctx: UiContext
) -> None:
    started = threading.Event()
    finish = threading.Event()
    calls: list[str] = []

    def validate(tls: TlsSettings, role: str, password: str | None) -> tuple[str, str] | None:
        del role, password
        calls.append(tls.ca_path)
        if tls.ca_path == "old.pem":
            started.set()
            finish.wait(3)
            return None
        return ("ca", "network.error.tls_ca_rejected")

    ctx.check_tls_files = validate
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    adv = panel.network_advanced
    adv.tls_enabled.setChecked(True)
    adv.ca_source.setCurrentIndex(adv.ca_source.findData("custom"))
    adv.tls_ca_path.setText("old.pem")
    try:
        qtbot.waitUntil(started.is_set)
        assert not panel.connect_button.isEnabled()
        adv.tls_ca_path.setText("skipped.pem")
        adv.tls_ca_path.setText("current.pem")
        assert not panel.connect_button.isEnabled()
    finally:
        finish.set()
    qtbot.waitUntil(lambda: panel.connect_reason.text() == ctx.t("network.error.tls_ca_rejected"))
    assert calls == ["old.pem", "current.pem"]
    assert not panel.connect_button.isEnabled()
    adv.tls_enabled.setChecked(False)
    assert panel.connect_button.isEnabled()


@pytest.mark.parametrize(
    "reason",
    [
        "network.error.peer_closed",
        "network.error.tls_handshake_failed",
        "network.error.tcp_setup_failed",
    ],
)
def test_network_events_stay_localized_across_language_switch(
    qtbot: QtBot, ctx: UiContext, reason: str
) -> None:
    panel, worker, session = make_panel(qtbot, ctx)
    panel.set_kind(TCP if "peer_closed" in reason else SERVER)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.OPEN)
    assert worker.delivery is not None
    worker.delivery.put(ChannelError(reason))
    if "peer_closed" in reason:
        worker.delivery.put(StateChanged(ChannelState.FAILED))
        worker.delivery.put(StateChanged(ChannelState.CLOSED))
    qtbot.waitUntil(lambda: panel.connect_reason.text() == ctx.t(reason))
    for language in ("ru", "en"):
        ctx.translator.set_language(language)
        panel.retranslate()
        assert panel.connect_reason.text() == ctx.t(reason)


def test_reselecting_same_ca_path_rechecks_restored_file(
    qtbot: QtBot, ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.set_kind(TCP)
    panel.more_button.setChecked(True)
    adv = panel.network_advanced
    adv.expand_all()
    adv.tls_enabled.setChecked(True)
    adv.ca_source.setCurrentIndex(adv.ca_source.findData("custom"))
    path = tmp_path / "restored.pem"
    adv.tls_ca_path.setText(str(path))
    qtbot.waitUntil(lambda: adv.tls_ca_reason.text() == ctx.t("network.error.tls_file_unreadable"))
    assert not panel.connect_button.isEnabled()

    path.write_bytes((PEM / "ca.pem").read_bytes())
    browse = adv.findChild(QToolButton, "network_browse_tls_ca_path")
    assert browse is not None
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(path), ""))
    browse.click()
    assert adv.tls_ca_path.text() == str(path)
    assert panel.connect_reason.text() == ctx.t("network.error.tls_checking")
    assert not panel.connect_button.isEnabled()
    qtbot.waitUntil(panel.connect_button.isEnabled)
    assert not adv.tls_ca_reason.isVisible()
