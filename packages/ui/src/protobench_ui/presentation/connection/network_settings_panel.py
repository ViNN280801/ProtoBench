"""Advanced TCP, UDP and TLS settings with collapsed groups, changed counts and reasons."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, replace
from functools import partial

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_transports.devices import ChannelKind
from protobench_transports.network import (
    MAX_BACKLOG,
    MAX_BUFFER,
    MAX_CLIENTS,
    MAX_DATAGRAM,
    MAX_KEEPALIVE_COUNT,
    MAX_KEEPALIVE_S,
    MAX_LINGER_S,
    MAX_MULTICAST_GROUPS,
    MAX_MULTICAST_TTL,
    MAX_PORT,
    MAX_TIMEOUT_MS,
    TCP_SEND_TARGETS,
    TLS_CA_SOURCES,
    TLS_CLIENT_AUTH,
    TLS_VERIFY_MODES,
    TcpSettings,
    TlsNegotiated,
    TlsSettings,
    UdpSettings,
    tls_settings_error,
)
from protobench_transports.network_capabilities import network_capabilities_for
from protobench_ui.presentation import messages
from protobench_ui.presentation.connection.tls_validation import TlsValidation
from protobench_ui.presentation.context import UiContext

_TCP_KINDS = frozenset({ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER})
_UDP_KINDS = frozenset({ChannelKind.UDP})
_ROLE_CLIENT = "client"
_ROLE_SERVER = "server"


def parse_multicast_groups(text: str) -> tuple[str, ...]:
    """Parse comma, semicolon or whitespace separated multicast addresses, deduplicated."""
    tokens = [token for token in text.replace(",", " ").replace(";", " ").split() if token]
    groups: list[str] = []
    for token in tokens:
        try:
            address = ipaddress.ip_address(token)
        except ValueError as exc:
            raise ValueError("invalid multicast group") from exc
        if not address.is_multicast:
            raise ValueError("invalid multicast group")
        normalized = str(address)
        if normalized not in groups:
            groups.append(normalized)
    if len(groups) > MAX_MULTICAST_GROUPS:
        raise ValueError("too many multicast groups")
    return tuple(groups)


def format_multicast_groups(groups: tuple[str, ...]) -> str:
    """The text form of multicast groups for the line edit."""
    return ", ".join(groups)


@dataclass(slots=True)
class _Row:
    label_key: str
    label: QLabel
    widget: QWidget
    reason: QLabel | None
    field: str | None = None
    role: str = ""


@dataclass(slots=True)
class _Group:
    key: str
    button: QToolButton
    summary: QLabel
    content: QWidget
    rows: list[_Row]
    kinds: frozenset[ChannelKind]


def _field_value(value: object, field: str) -> object:
    current: object = value
    for part in field.split("."):
        current = getattr(current, part)
    return current


class NetworkAdvancedSettings(QWidget):
    """Every TCP, UDP and TLS setting beyond the basic connection fields."""

    changed = Signal()
    validation_changed = Signal()

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._validation = TlsValidation(ctx.check_tls_files, self)
        self._validation.finished.connect(self._validation_finished)
        self._platform = "win32"
        self._kind: ChannelKind | None = None
        self._role = _ROLE_CLIENT
        self._connected = False
        self._loading = False
        self._groups: list[_Group] = []
        self._tls_group: _Group | None = None
        self._browse_buttons: list[QToolButton] = []
        self._encrypt_warning_key = ""
        self._tls_error_key = ""
        self._negotiated: TlsNegotiated | None = None
        self.setObjectName("network_advanced")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit(self)
        self.search.setObjectName("network_setting_search")
        self.only_changed = QCheckBox(self)
        self.only_changed.setObjectName("network_only_changed")
        outer.addWidget(self.search)
        outer.addWidget(self.only_changed)
        self._build_local(outer)
        self._build_server(outer)
        self._build_socket(outer)
        self._build_tls(outer)
        self._build_multicast(outer)
        self._build_udp(outer)
        self.search.textChanged.connect(self._refresh_filter)
        self.only_changed.toggled.connect(self._refresh_filter)
        self.retranslate()
        self.set_platform(self._platform)
        self.set_kind(None)
        self.set_tcp(TcpSettings())
        self.set_udp(UdpSettings())

    # ----- construction -------------------------------------------------------------------
    def _group(self, outer: QVBoxLayout, key: str, kinds: frozenset[ChannelKind]) -> _Group:
        button = QToolButton(self)
        button.setObjectName(f"network_group_{key}")
        button.setCheckable(True)
        button.setArrowType(Qt.ArrowType.RightArrow)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        summary = QLabel(self)
        summary.setProperty("role", "muted")
        summary.setWordWrap(True)
        content = QWidget(self)
        content.hide()
        outer.addWidget(button)
        outer.addWidget(summary)
        outer.addWidget(content)
        group = _Group(key, button, summary, content, [], kinds)
        button.toggled.connect(partial(self._toggle_group, group))
        self._groups.append(group)
        return group

    @staticmethod
    def _toggle_group(group: _Group, checked: bool) -> None:
        group.button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        group.content.setVisible(checked)

    def _form(self, group: _Group) -> QFormLayout:
        form = QFormLayout(group.content)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        return form

    def _row(
        self,
        group: _Group,
        form: QFormLayout,
        label_key: str,
        widget: QWidget,
        *,
        field: str | None = None,
        role: str = "",
    ) -> QLabel:
        label = QLabel(group.content)
        reason = QLabel(group.content)
        reason.setWordWrap(True)
        reason.setProperty("role", "muted")
        reason.hide()
        form.addRow(label, widget)
        form.addRow(reason)
        group.rows.append(_Row(label_key, label, widget, reason, field, role))
        return reason

    @staticmethod
    def _spin(parent: QWidget, minimum: int, maximum: int) -> QSpinBox:
        spin = QSpinBox(parent)
        spin.setRange(minimum, maximum)
        spin.setKeyboardTracking(False)
        return spin

    def _numeric(self, parent: QWidget, minimum: int, maximum: int) -> QSpinBox:
        spin = self._spin(parent, minimum, maximum)
        spin.valueChanged.connect(self._on_changed)
        return spin

    def _check(self, parent: QWidget) -> QCheckBox:
        check = QCheckBox(parent)
        check.toggled.connect(self._on_changed)
        return check

    def _line(self, parent: QWidget) -> QLineEdit:
        edit = QLineEdit(parent)
        edit.textChanged.connect(self._on_changed)
        return edit

    def _combo(self, parent: QWidget, values: tuple[str, ...], *, notify: bool = True) -> QComboBox:
        combo = QComboBox(parent)
        for value in values:
            combo.addItem("", value)
        if notify:
            combo.currentIndexChanged.connect(self._on_changed)
        return combo

    def _path_row(
        self,
        group: _Group,
        form: QFormLayout,
        label_key: str,
        field: str,
        role: str = "",
    ) -> tuple[QLineEdit, QLabel]:
        host = QWidget(group.content)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        edit = self._line(host)
        edit.setObjectName(f"network_{field.replace('.', '_')}")
        browse = QToolButton(host)
        browse.setObjectName(f"network_browse_{field.replace('.', '_')}")
        browse.setText("...")
        browse.clicked.connect(partial(self._browse, edit, label_key))
        self._browse_buttons.append(browse)
        row.addWidget(edit, 1)
        row.addWidget(browse)
        reason = self._row(group, form, label_key, host, field=field, role=role)
        return edit, reason

    def _browse(self, edit: QLineEdit, title_key: str) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self, self._ctx.t(title_key), edit.text(), self._ctx.t("connection.network.pem_filter")
        )
        if not path:
            return
        if path == edit.text():
            # Replacing a file on disk does not trigger QLineEdit.textChanged.
            self._on_changed()
        else:
            edit.setText(path)

    def _build_local(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "network_local", frozenset({ChannelKind.TCP_CLIENT}))
        form = self._form(group)
        self.local_host = self._line(group.content)
        self.local_port = self._numeric(group.content, 0, MAX_PORT)
        # Shared policy editor beside Connect drives this TCP settings binding.
        self.auto_reconnect = self._check(group.content)
        self.auto_reconnect.hide()
        self._row(group, form, "connection.network.local_host", self.local_host, field="local_host")
        self._row(group, form, "connection.network.local_port", self.local_port, field="local_port")

    def _build_server(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "network_server", frozenset({ChannelKind.TCP_SERVER}))
        form = self._form(group)
        self.backlog = self._numeric(group.content, 1, MAX_BACKLOG)
        self.max_clients = self._numeric(group.content, 1, MAX_CLIENTS)
        self.client_buffer = self._numeric(group.content, 1024, MAX_BUFFER)
        self.send_target = self._combo(group.content, TCP_SEND_TARGETS)
        self._row(group, form, "connection.network.backlog", self.backlog, field="backlog")
        self._row(
            group, form, "connection.network.max_clients", self.max_clients, field="max_clients"
        )
        self._row(
            group,
            form,
            "connection.network.client_buffer",
            self.client_buffer,
            field="client_buffer_bytes",
        )
        self._row(
            group,
            form,
            "connection.network.send_target",
            self.send_target,
            field="send_target",
        )

    def _build_socket(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "network_socket", _TCP_KINDS)
        form = self._form(group)
        self.connect_timeout = self._numeric(group.content, 100, MAX_TIMEOUT_MS)
        self.nodelay = self._check(group.content)
        self.keepalive = self._check(group.content)
        self.keepalive_idle = self._numeric(group.content, 1, MAX_KEEPALIVE_S)
        self.keepalive_interval = self._numeric(group.content, 1, MAX_KEEPALIVE_S)
        self.keepalive_count = self._numeric(group.content, 1, MAX_KEEPALIVE_COUNT)
        self.recv_buffer = self._numeric(group.content, 0, MAX_BUFFER)
        self.send_buffer = self._numeric(group.content, 0, MAX_BUFFER)
        self.reuse_address = self._check(group.content)
        self.linger = self._check(group.content)
        self.linger_s = self._numeric(group.content, 0, MAX_LINGER_S)
        self._row(
            group,
            form,
            "connection.network.connect_timeout",
            self.connect_timeout,
            field="connect_timeout_ms",
        )
        self._row(group, form, "connection.network.nodelay", self.nodelay, field="nodelay")
        self._row(group, form, "connection.network.keepalive", self.keepalive, field="keepalive")
        self._row(
            group,
            form,
            "connection.network.keepalive_idle",
            self.keepalive_idle,
            field="keepalive_idle_s",
        )
        self._row(
            group,
            form,
            "connection.network.keepalive_interval",
            self.keepalive_interval,
            field="keepalive_interval_s",
        )
        self.keepalive_count_reason = self._row(
            group,
            form,
            "connection.network.keepalive_count",
            self.keepalive_count,
            field="keepalive_count",
        )
        self._row(
            group, form, "connection.network.recv_buffer", self.recv_buffer, field="recv_buffer"
        )
        self._row(
            group, form, "connection.network.send_buffer", self.send_buffer, field="send_buffer"
        )
        self._row(
            group,
            form,
            "connection.network.reuse_address",
            self.reuse_address,
            field="reuse_address",
        )
        self._row(group, form, "connection.network.linger", self.linger, field="linger")
        self._row(group, form, "connection.network.linger_s", self.linger_s, field="linger_s")

    def _build_tls(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "network_tls", _TCP_KINDS)
        self._tls_group = group
        form = self._form(group)
        self.tls_enabled = self._check(group.content)
        self._row(
            group, form, "connection.network.tls_enabled", self.tls_enabled, field="tls.enabled"
        )
        self._confirmed_verify = "verify"
        self.verify = self._combo(group.content, TLS_VERIFY_MODES, notify=False)
        self.verify.activated.connect(self._on_verify_chosen)
        self._row(
            group,
            form,
            "connection.network.tls_verify",
            self.verify,
            field="tls.verify",
            role=_ROLE_CLIENT,
        )
        self.tls_encrypt_warning = QLabel(group.content)
        self.tls_encrypt_warning.setObjectName("network_tls_encrypt_warning")
        self.tls_encrypt_warning.setProperty("role", "danger")
        self.tls_encrypt_warning.setWordWrap(True)
        self.tls_encrypt_warning.hide()
        form.addRow(self.tls_encrypt_warning)
        self.ca_source = self._combo(group.content, TLS_CA_SOURCES)
        self._row(
            group, form, "connection.network.tls_ca_source", self.ca_source, field="tls.ca_source"
        )
        self.tls_ca_path, self.tls_ca_reason = self._path_row(
            group, form, "connection.network.tls_ca_path", "tls.ca_path"
        )
        self.server_name = self._line(group.content)
        self._row(
            group,
            form,
            "connection.network.tls_server_name",
            self.server_name,
            field="tls.server_name",
            role=_ROLE_CLIENT,
        )
        self.tls_cert_path, self.tls_cert_reason = self._path_row(
            group, form, "connection.network.tls_cert_path", "tls.cert_path"
        )
        self.tls_key_path, self.tls_key_reason = self._path_row(
            group, form, "connection.network.tls_key_path", "tls.key_path"
        )
        self.present_client_cert = self._check(group.content)
        self._row(
            group,
            form,
            "connection.network.tls_present_client_cert",
            self.present_client_cert,
            field="tls.present_client_cert",
            role=_ROLE_CLIENT,
        )
        self.client_auth = self._combo(group.content, TLS_CLIENT_AUTH)
        self._row(
            group,
            form,
            "connection.network.tls_client_auth",
            self.client_auth,
            field="tls.client_auth",
            role=_ROLE_SERVER,
        )
        self.tls_password = self._line(group.content)
        self.tls_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.tls_password.setObjectName("network_tls_password")
        self.tls_password_reason = self._row(
            group, form, "connection.network.tls_password", self.tls_password
        )
        self.tls_error = QLabel(group.content)
        self.tls_error.setObjectName("network_tls_error")
        self.tls_error.setProperty("role", "danger")
        self.tls_error.setWordWrap(True)
        self.tls_error.hide()
        form.addRow(self.tls_error)
        self.tls_negotiated = QLabel(group.content)
        self.tls_negotiated.setObjectName("network_tls_negotiated")
        self.tls_negotiated.setProperty("role", "muted")
        self.tls_negotiated.setWordWrap(True)
        self.tls_negotiated.hide()
        form.addRow(self.tls_negotiated)

    def _build_multicast(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "network_multicast", _UDP_KINDS)
        form = self._form(group)
        self.multicast_groups = self._line(group.content)
        self.multicast_groups.setObjectName("network_multicast_groups")
        self.multicast_interface = self._line(group.content)
        self.multicast_ttl = self._numeric(group.content, 0, MAX_MULTICAST_TTL)
        self.multicast_loopback = self._check(group.content)
        self._row(
            group,
            form,
            "connection.network.multicast_groups",
            self.multicast_groups,
            field="multicast_groups",
        )
        self._row(
            group,
            form,
            "connection.network.multicast_interface",
            self.multicast_interface,
            field="multicast_interface",
        )
        self._row(
            group,
            form,
            "connection.network.multicast_ttl",
            self.multicast_ttl,
            field="multicast_ttl",
        )
        self._row(
            group,
            form,
            "connection.network.multicast_loopback",
            self.multicast_loopback,
            field="multicast_loopback",
        )

    def _build_udp(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "network_udp", _UDP_KINDS)
        form = self._form(group)
        self.broadcast = self._check(group.content)
        self.udp_reuse_address = self._check(group.content)
        self.reuse_port = self._check(group.content)
        self.udp_recv_buffer = self._numeric(group.content, 0, MAX_BUFFER)
        self.udp_send_buffer = self._numeric(group.content, 0, MAX_BUFFER)
        self.max_datagram = self._numeric(group.content, 1, MAX_DATAGRAM)
        self._row(group, form, "connection.network.broadcast", self.broadcast, field="broadcast")
        self._row(
            group,
            form,
            "connection.network.udp_reuse_address",
            self.udp_reuse_address,
            field="reuse_address",
        )
        self.reuse_port_reason = self._row(
            group,
            form,
            "connection.network.reuse_port",
            self.reuse_port,
            field="reuse_port",
        )
        self._row(
            group,
            form,
            "connection.network.udp_recv_buffer",
            self.udp_recv_buffer,
            field="recv_buffer",
        )
        self._row(
            group,
            form,
            "connection.network.udp_send_buffer",
            self.udp_send_buffer,
            field="send_buffer",
        )
        self._row(
            group,
            form,
            "connection.network.max_datagram",
            self.max_datagram,
            field="max_datagram",
        )

    # ----- values -------------------------------------------------------------------------
    @staticmethod
    def _select(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(max(0, index))

    def set_tcp(self, value: TcpSettings) -> None:
        self._loading = True
        try:
            self._role = value.role
            self.local_host.setText(value.local_host)
            self.local_port.setValue(value.local_port)
            self.auto_reconnect.setChecked(value.auto_reconnect)
            self.backlog.setValue(value.backlog)
            self.max_clients.setValue(value.max_clients)
            self.client_buffer.setValue(value.client_buffer_bytes)
            self._select(self.send_target, value.send_target)
            self.connect_timeout.setValue(value.connect_timeout_ms)
            self.nodelay.setChecked(value.nodelay)
            self.keepalive.setChecked(value.keepalive)
            self.keepalive_idle.setValue(value.keepalive_idle_s)
            self.keepalive_interval.setValue(value.keepalive_interval_s)
            self.keepalive_count.setValue(value.keepalive_count)
            self.recv_buffer.setValue(value.recv_buffer)
            self.send_buffer.setValue(value.send_buffer)
            self.reuse_address.setChecked(value.reuse_address)
            self.linger.setChecked(value.linger)
            self.linger_s.setValue(value.linger_s)
            tls = value.tls
            self.tls_enabled.setChecked(tls.enabled)
            self._confirmed_verify = tls.verify
            self._select(self.verify, tls.verify)
            self._select(self.ca_source, tls.ca_source)
            self.tls_ca_path.setText(tls.ca_path)
            self.server_name.setText(tls.server_name)
            self.tls_cert_path.setText(tls.cert_path)
            self.tls_key_path.setText(tls.key_path)
            self.present_client_cert.setChecked(tls.present_client_cert)
            self._select(self.client_auth, tls.client_auth)
        finally:
            self._loading = False
        self._refresh_tls_notes()
        self._refresh_filter()

    def _tls_settings(self) -> TlsSettings:
        return TlsSettings(
            enabled=self.tls_enabled.isChecked(),
            verify=self._confirmed_verify,
            ca_source=str(self.ca_source.currentData()),
            ca_path=self.tls_ca_path.text().strip(),
            server_name=self.server_name.text().strip(),
            cert_path=self.tls_cert_path.text().strip(),
            key_path=self.tls_key_path.text().strip(),
            present_client_cert=self.present_client_cert.isChecked(),
            client_auth=str(self.client_auth.currentData()),
        )

    def apply_tcp(self, base: TcpSettings) -> TcpSettings:
        """Read the form over ``base``; ``base`` carries the chosen role."""
        return replace(
            base,
            local_host=self.local_host.text().strip(),
            local_port=self.local_port.value(),
            auto_reconnect=self.auto_reconnect.isChecked(),
            backlog=self.backlog.value(),
            max_clients=self.max_clients.value(),
            client_buffer_bytes=self.client_buffer.value(),
            send_target=str(self.send_target.currentData()),
            connect_timeout_ms=self.connect_timeout.value(),
            nodelay=self.nodelay.isChecked(),
            keepalive=self.keepalive.isChecked(),
            keepalive_idle_s=self.keepalive_idle.value(),
            keepalive_interval_s=self.keepalive_interval.value(),
            keepalive_count=self.keepalive_count.value(),
            recv_buffer=self.recv_buffer.value(),
            send_buffer=self.send_buffer.value(),
            reuse_address=self.reuse_address.isChecked(),
            linger=self.linger.isChecked(),
            linger_s=self.linger_s.value(),
            tls=self._tls_settings(),
        )

    def set_udp(self, value: UdpSettings) -> None:
        self._loading = True
        try:
            self.multicast_groups.setText(format_multicast_groups(value.multicast_groups))
            self.multicast_interface.setText(value.multicast_interface)
            self.multicast_ttl.setValue(value.multicast_ttl)
            self.multicast_loopback.setChecked(value.multicast_loopback)
            self.broadcast.setChecked(value.broadcast)
            self.udp_reuse_address.setChecked(value.reuse_address)
            self.reuse_port.setChecked(value.reuse_port)
            self.udp_recv_buffer.setValue(value.recv_buffer)
            self.udp_send_buffer.setValue(value.send_buffer)
            self.max_datagram.setValue(value.max_datagram)
        finally:
            self._loading = False
        self._refresh_filter()

    def apply_udp(self, base: UdpSettings) -> UdpSettings:
        """Read the form over ``base``; invalid multicast text raises ``ValueError``."""
        return replace(
            base,
            broadcast=self.broadcast.isChecked(),
            multicast_groups=parse_multicast_groups(self.multicast_groups.text()),
            multicast_interface=self.multicast_interface.text().strip(),
            multicast_ttl=self.multicast_ttl.value(),
            multicast_loopback=self.multicast_loopback.isChecked(),
            reuse_address=self.udp_reuse_address.isChecked(),
            reuse_port=self.reuse_port.isChecked(),
            recv_buffer=self.udp_recv_buffer.value(),
            send_buffer=self.udp_send_buffer.value(),
            max_datagram=self.max_datagram.value(),
        )

    def password_text(self) -> str:
        """The in-memory TLS key password typed by the user; never persisted."""
        return self.tls_password.text()

    def clear_password(self) -> None:
        self._loading = True
        try:
            self.tls_password.clear()
        finally:
            self._loading = False

    def set_negotiated(self, info: TlsNegotiated | None) -> None:
        """Show what the last finished TLS handshake negotiated (W6-05)."""
        self._negotiated = info
        self._refresh_negotiated()
        self._refresh_filter()

    def _refresh_negotiated(self) -> None:
        if self._negotiated is None:
            self.tls_negotiated.setText("")
            return
        self.tls_negotiated.setText(
            self._ctx.t(
                "connection.network.tls_negotiated",
                version=self._negotiated.version,
                cipher=self._negotiated.cipher,
            )
        )

    # ----- state --------------------------------------------------------------------------
    def set_kind(self, kind: ChannelKind | None) -> None:
        self._kind = kind
        self._role = _ROLE_SERVER if kind is ChannelKind.TCP_SERVER else _ROLE_CLIENT
        self._refresh_tls_notes()
        self._refresh_filter()

    def set_platform(self, platform: str) -> None:
        self._platform = platform
        self._sync_enabled()

    def set_connected(self, connected: bool) -> None:
        if self._connected and not connected:
            self._refresh_tls_notes()
        self._connected = connected
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        caps = network_capabilities_for(self._platform)
        editable = not self._connected
        for group in self._groups:
            for row in group.rows:
                row.widget.setEnabled(editable)
        self.keepalive_count.setEnabled(editable and caps.keepalive_count.supported)
        self._reason(self.keepalive_count_reason, caps.keepalive_count.reason_key)
        self.reuse_port.setEnabled(editable and caps.reuse_port.supported)
        self._reason(self.reuse_port_reason, caps.reuse_port.reason_key)
        self._refresh_filter()

    def _reason(self, label: QLabel, key: str) -> None:
        label.setProperty("reason_key", key)
        label.setText(self._ctx.t(key) if key else "")

    def expand_all(self) -> None:
        for group in self._groups:
            group.button.setChecked(True)

    def group_title(self, key: str) -> str:
        return next(group.button.text() for group in self._groups if group.key == key)

    def retranslate(self) -> None:
        t = self._ctx.t
        self.search.setPlaceholderText(t("connection.advanced.search"))
        self.search.setAccessibleName(t("connection.advanced.search"))
        self.only_changed.setText(t("connection.advanced.only_changed"))
        for group in self._groups:
            group.button.setText(t(f"connection.group.{group.key}"))
            for row in group.rows:
                row.label.setText(t(row.label_key))
                if row.reason is not None:
                    key = row.reason.property("reason_key")
                    row.reason.setText(t(key) if isinstance(key, str) and key else "")
        for index, value in enumerate(TLS_VERIFY_MODES):
            self.verify.setItemText(index, t(f"connection.network.verify.{value}"))
        for index, value in enumerate(TLS_CA_SOURCES):
            self.ca_source.setItemText(index, t(f"connection.network.ca.{value}"))
        for index, value in enumerate(TLS_CLIENT_AUTH):
            self.client_auth.setItemText(index, t(f"connection.network.client_auth.{value}"))
        for index, value in enumerate(TCP_SEND_TARGETS):
            self.send_target.setItemText(index, t(f"connection.network.target.{value}"))
        for button in self._browse_buttons:
            button.setText(t("connection.browse"))
            button.setToolTip(t("connection.browse"))
            button.setAccessibleName(t("connection.browse"))
        self.tls_password.setPlaceholderText(t("connection.network.tls_password_placeholder"))
        self.tls_password.setAccessibleName(t("connection.network.tls_password"))
        self._refresh_tls_notes(validate=False)
        self._refresh_negotiated()
        self._refresh_filter()

    def _on_changed(self, _value: object = None) -> None:
        if self._loading:
            return
        self._refresh_tls_notes()
        self._refresh_filter()
        self.changed.emit()

    def _on_verify_chosen(self, _index: int) -> None:
        choice = str(self.verify.currentData())
        if self._loading or choice == self._confirmed_verify:
            return
        if choice == "encrypt_only" and not self._confirm_encryption_only():
            self._select(self.verify, self._confirmed_verify)
            return
        self._confirmed_verify = choice
        self._on_changed()

    def confirm_profile(self, settings: object) -> bool:
        if (
            isinstance(settings, TcpSettings)
            and settings.role == "client"
            and settings.tls.verify == "encrypt_only"
        ):
            return self._confirm_encryption_only()
        return True

    def _confirm_encryption_only(self) -> bool:
        answer = messages.ask(
            self,
            self._ctx.t("connection.network.tls_encrypt_title"),
            self._ctx.t("connection.network.tls_encrypt_question"),
            [
                (self._ctx.t("connection.network.tls_encrypt_enable"), "destructive"),
                (self._ctx.t("common.cancel"), "reject"),
            ],
            default=1,
        )
        return answer == 0

    @property
    def tls_file_error(self) -> str:
        issue = self._validation.issue
        return issue[1] if issue else ""

    def _validation_finished(self) -> None:
        self._refresh_tls_notes(validate=False)
        self._refresh_filter()
        self.validation_changed.emit()

    def _refresh_tls_notes(self, *, validate: bool = True) -> None:
        if self._tls_group is None:
            return
        verify = self._confirmed_verify
        self._encrypt_warning_key = (
            "connection.network.tls_encrypt_warning" if verify == "encrypt_only" else ""
        )
        try:
            tls = self._tls_settings()
            self._tls_error_key = tls_settings_error(tls, self._role)
        except ValueError:
            tls = None
            self._tls_error_key = "connection.network.error.invalid"
        if validate:
            candidate = tls if self._kind in _TCP_KINDS and not self._tls_error_key else None
            self._validation.update(candidate, self._role, self.password_text())
        field, key = self._validation.issue or ("", "")
        for name, label in (
            ("ca", self.tls_ca_reason),
            ("cert", self.tls_cert_reason),
            ("key", self.tls_key_reason),
            ("password", self.tls_password_reason),
        ):
            pair_error = (
                name == "key"
                and key == "network.error.tls_cert_rejected"
                and bool(self.tls_key_path.text().strip())
            )
            self._reason(label, key if field == name or pair_error else "")
        self.tls_error.setText(self._ctx.t(self._tls_error_key) if self._tls_error_key else "")

    def _tcp_candidate(self) -> TcpSettings | None:
        try:
            return self.apply_tcp(TcpSettings())
        except ValueError:
            return None

    def _refresh_filter(self, _value: object = None) -> None:
        if self._loading:
            return
        kind = self._kind
        needle = self.search.text().strip().casefold()
        only_changed = self.only_changed.isChecked()
        tcp_defaults = TcpSettings()
        tcp_candidate = self._tcp_candidate()
        text_edits = {
            "local_host": self.local_host,
            "tls.server_name": self.server_name,
            "tls.ca_path": self.tls_ca_path,
            "tls.cert_path": self.tls_cert_path,
            "tls.key_path": self.tls_key_path,
        }
        try:
            udp_candidate: UdpSettings | None = self.apply_udp(UdpSettings())
        except ValueError:
            udp_candidate = None
        udp_defaults = UdpSettings()
        shown: dict[str, bool] = {}
        for group in self._groups:
            kind_ok = kind is not None and kind in group.kinds
            visible_rows = 0
            changed_count = 0
            for row in group.rows:
                role_ok = not row.role or row.role == self._role
                changed = False
                if kind_ok and row.field is not None:
                    if kind is ChannelKind.UDP:
                        if row.field == "multicast_groups":
                            changed = bool(self.multicast_groups.text().strip())
                        elif udp_candidate is not None:
                            changed = _field_value(udp_candidate, row.field) != _field_value(
                                udp_defaults, row.field
                            )
                    elif tcp_candidate is None:
                        # Keep invalid text reachable with the changed-only filter enabled.
                        edit = text_edits.get(row.field)
                        changed = edit is not None and bool(edit.text().strip())
                    else:
                        changed = _field_value(tcp_candidate, row.field) != _field_value(
                            tcp_defaults, row.field
                        )
                changed_count += int(changed)
                matches = not needle or needle in row.label.text().casefold()
                visible = kind_ok and role_ok and matches and (not only_changed or changed)
                row.label.setVisible(visible)
                row.widget.setVisible(visible)
                if row.reason is not None:
                    key = row.reason.property("reason_key")
                    row.reason.setVisible(visible and isinstance(key, str) and bool(key))
                visible_rows += int(visible)
            group.button.setVisible(visible_rows > 0)
            group.summary.setVisible(visible_rows > 0)
            summary_text = self._ctx.t("connection.advanced.changed_count", count=changed_count)
            if (
                group.key == "network_tls"
                and self._encrypt_warning_key
                and self._role == _ROLE_CLIENT
            ):
                summary_text = f"{summary_text}; {self._ctx.t(self._encrypt_warning_key)}"
            group.summary.setText(summary_text)
            shown[group.key] = visible_rows > 0
            group.content.setVisible(group.button.isChecked() and visible_rows > 0)
        tls_shown = shown.get("network_tls", False)
        encrypt_shown = tls_shown and self._role == _ROLE_CLIENT and bool(self._encrypt_warning_key)
        self.tls_encrypt_warning.setVisible(encrypt_shown)
        self.tls_encrypt_warning.setText(
            self._ctx.t(self._encrypt_warning_key) if self._encrypt_warning_key else ""
        )
        self.tls_error.setVisible(tls_shown and bool(self._tls_error_key))
        self.tls_negotiated.setVisible(tls_shown and self._negotiated is not None)
