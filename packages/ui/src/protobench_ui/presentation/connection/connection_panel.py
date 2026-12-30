"""The side "Connection" panel (spec 3.0, UX27-UX32, UX97-UX108).

Choose the channel type before selecting a device. The scrollable form shows only
the applicable settings. Connection state and actions remain visible below the form.
"""

from __future__ import annotations

import html
import re
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QResizeEvent, QKeyEvent, QPainter, QPalette, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.devices.aliases import (
    CANONICAL_VIEW,
    WAITING_DEVICES,
    AliasError,
)
from protobench_ui.application.devices.device_list import DeviceEntry, DeviceListModel
from protobench_ui.application.devices.endpoints import (
    DeviceHistory,
    merge_history,
    merge_interface_identities,
    parse_endpoint,
)
from protobench_ui.application.edits import Edit
from protobench_ui.application.connection_profiles import (
    ChannelDraft,
    ChannelSettings,
    ProfileEntry,
    Retry,
)
from protobench_ui.application.transport.channel_state import UsbLocation
from protobench_transports.usb_settings import UsbSettings, HidSettings, match_usb_device
from protobench_ui.presentation.connection.usb_settings_panel import UsbEditor
from protobench_transports.ethernet_settings import EthernetSettings, interface_error
from protobench_ui.presentation.connection.ethernet_editor import EthernetEditor
from protobench_ui.presentation.connection.profile_tools import RetryEditor
from protobench_ui.application.transport.network_settings import (
    TcpSettingsFacade,
    UdpSettingsFacade,
)
from protobench_ui.application.transport.serial_settings import SerialSettingsFacade
from protobench_engine.session import ChannelSession, EventKind, SessionStateError
from protobench_transports.devices import (
    KIND_ORDER,
    ChannelKind,
    DeviceKey,
    DeviceInfo,
    ScanResult,
    clean_text,
    endpoint_key,
)
from protobench_transports.network import (
    TcpSettings,
    UdpSettings,
    tcp_settings_error,
    udp_settings_error,
)
from protobench_transports.network_capabilities import tcp_capability_reason, udp_capability_reason
from protobench_transports.serial_settings import FLOW_CONTROLS, SerialSettings
from protobench_transports.serial_capabilities import capabilities_for, serial_capability_reason
from protobench_engine.transport import (
    ChannelError,
    ChannelState,
    ControlOp,
    LineStatesChanged,
    StateChanged,
    TlsNegotiatedChanged,
)
from protobench_ui.application.protocol_editor import LibraryEntry
from protobench_ui.application.settings.app_keys import CONNECTION_SPLIT
from protobench_ui.presentation.connection.channel_workspace import ChannelBar, ReferenceCard
from protobench_ui.presentation.connection.device_text import (
    entry_lines,
    key_text,
    literal_tooltip,
)
from protobench_ui.presentation.connection.discovery_qt import DiscoveryBridge
from protobench_ui.presentation.connection.network_settings_panel import NetworkAdvancedSettings
from protobench_ui.presentation.connection.serial_settings_panel import SerialAdvancedSettings
from protobench_ui.presentation.connection.session_pump import QtSessionPump
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import PanelSplitter

BAUD_RATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)
_PARITY = ("none", "even", "odd", "mark", "space")
_STOP_BITS = ("1", "1.5", "2")
_FLOW = FLOW_CONTROLS
_USB = (ChannelKind.USB, ChannelKind.HID)
_DEVICES = (*_USB, ChannelKind.ETHERNET)
_NETWORK = (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER, ChannelKind.UDP)
_LOCAL_NETWORK = (ChannelKind.TCP_SERVER, ChannelKind.UDP)
_HISTORY_KINDS = (ChannelKind.SERIAL, ChannelKind.TCP_CLIENT, ChannelKind.UDP)
_WILDCARDS = frozenset({"0.0.0.0", "::"})
SECOND_LINE_ROLE = int(Qt.ItemDataRole.UserRole) + 1
_CUSTOM_PATH = "action:custom_path"
_USB_ALL = "action:usb_all"


class DeviceCombo(QComboBox):
    popup_hidden = Signal()

    def hidePopup(self) -> None:  # noqa: N802 - Qt override
        super().hidePopup()
        self.popup_hidden.emit()


class DeviceComboModel(QAbstractListModel):
    """Device rows with explicit enabled flags and no combo-owned item wrappers."""

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo
        self._rows: tuple[tuple[str, str, str, bool, bool], ...] = ()

    def set_rows(self, rows: tuple[tuple[str, str, str, bool, bool], ...]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rowCount(  # noqa: N802
        self, parent: QModelIndex | QPersistentModelIndex | None = None
    ) -> int:
        return 0 if parent is None or parent.isValid() else len(self._rows)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        identity, main, second, _enabled, present = self._rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return main
        if role == Qt.ItemDataRole.UserRole:
            return identity
        if role == Qt.ItemDataRole.ToolTipRole:
            return literal_tooltip(second)
        if role == SECOND_LINE_ROLE:
            return second
        if role == Qt.ItemDataRole.ForegroundRole and not present:
            return self._combo.palette().color(
                self._combo.palette().ColorGroup.Disabled, self._combo.palette().ColorRole.Text
            )
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return Qt.ItemFlag.NoItemFlags
        enabled = self._rows[index.row()][3]
        if not enabled:
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable


class DeviceItemDelegate(QStyledItemDelegate):
    """Two popup lines while the closed combo keeps only the main line."""

    def sizeHint(  # noqa: N802
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        size = super().sizeHint(option, index)
        styled_option: Any = option
        if index.data(SECOND_LINE_ROLE):
            size.setHeight(max(size.height(), styled_option.fontMetrics.height() * 2))
        return size

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        second = index.data(SECOND_LINE_ROLE)
        if not second:
            super().paint(painter, option, index)
            return
        main_option = QStyleOptionViewItem(option)
        self.initStyleOption(main_option, index)
        styled: Any = main_option
        main = styled.text
        styled.text = ""
        widget = styled.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, main_option, painter, widget)
        text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, main_option, widget)
        line = styled.fontMetrics.height()
        role = (
            QPalette.ColorRole.HighlightedText
            if styled.state & QStyle.StateFlag.State_Selected
            else QPalette.ColorRole.Text
        )
        painter.save()
        painter.setPen(styled.palette.color(role))
        painter.setFont(styled.font)
        painter.drawText(
            text_rect.adjusted(0, 0, 0, -line),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            main,
        )
        painter.drawText(
            text_rect.adjusted(0, line, 0, 0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            second,
        )
        painter.restore()


class TypeCombo(QComboBox):
    """Type drop-down that asks for device counts of every type while it is open (UX107)."""

    popup_visible = Signal(bool)

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        self.popup_visible.emit(True)
        super().showPopup()

    def hidePopup(self) -> None:  # noqa: N802 - Qt override
        super().hidePopup()
        self.popup_visible.emit(False)


class AliasEdit(QLineEdit):
    """In-place rename: Enter applies, Esc cancels, empty text removes the alias (UX108)."""

    cancelled = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(event)


def _form(parent: QWidget | None = None) -> QFormLayout:
    form = QFormLayout(parent)
    form.setContentsMargins(0, 0, 0, 0)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    if parent is not None:
        form.setVerticalSpacing(parent.fontMetrics().height() // 5)
    return form


class ConnectionPanel(QWidget):
    """One session's connection panel."""

    profiles_requested = Signal()
    protocol_requested = Signal()
    programs_requested = Signal()
    devices_requested = Signal()
    draft_changed = Signal()
    details_requested = Signal()
    selection_changed = Signal()
    kind_changed = Signal()
    status_requested = Signal(object)

    def __init__(
        self,
        ctx: UiContext,
        bridge: DiscoveryBridge,
        on_not_implemented: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.time,
        parent: QWidget | None = None,
        push: Callable[[Edit], None] | None = None,
        channel_session: ChannelSession | None = None,
        platform: str = sys.platform,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._bridge = bridge
        self._push = push
        self._not_implemented = on_not_implemented
        self._clock = clock
        self.saved: ProfileEntry | None = None
        self._draft_baseline: ChannelDraft | None = None
        self._applying = False
        self._profile_device: DeviceKey | None = None
        self._selection: DeviceInfo | UsbLocation | None = None
        self._profile_names: dict[tuple[ChannelKind, DeviceKey], list[str]] = {}
        self._saved_targets: dict[ChannelKind, tuple[DeviceKey, ...]] = {}
        self._kind: ChannelKind | None = None
        self._device_expanded: bool | None = None
        self._models: dict[ChannelKind, DeviceListModel] = {}
        self._selected = ""
        self._renaming = False
        self._rename_target: DeviceEntry | None = None
        self._pending_fill = False
        self._fill_signature: tuple[tuple[str, str, str, bool, bool], ...] = ()
        self._scan_message = ""
        self._history = DeviceHistory(ctx.settings)
        self._serial_facade = SerialSettingsFacade(ctx.settings)
        self._serial_settings = self._serial_facade.load()
        self._tcp_facade = TcpSettingsFacade(ctx.settings)
        self._udp_facade = UdpSettingsFacade(ctx.settings)
        self._tcp_settings = self._tcp_facade.load()
        self._udp_settings = self._udp_facade.load()
        self._platform = platform
        self._channel_error = ""
        self._channel_issue: ChannelError | None = None
        self._serial_edit_error = False
        self._network_edit_error = False
        self._network_error_key = ""
        self._loading_network = False
        self._password_published = False
        self._filled_network_identity = ""
        if channel_session is None and ctx.channel_sessions is not None:
            channel_session = ctx.channel_sessions(f"connection-{id(self)}")
        self.channel = channel_session
        self._pump: QtSessionPump | None = None
        self.setObjectName("connection_panel")
        self._workspace = False
        self._build()
        self._connect()
        if self.channel is not None:
            self._pump = QtSessionPump(self.channel, self.channel.clock, self)
            self.channel.subscribe(frozenset(EventKind), self._on_channel_event)
            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self.shutdown)
            self.destroyed.connect(self.shutdown)
        self.retranslate()

    # ----- construction -------------------------------------------------------------------
    def _build(self) -> None:
        self.profile_button = QPushButton(self)
        self.profile_button.setObjectName("profile_manager")
        self.profile_button.clicked.connect(self.profiles_requested.emit)
        self.profile_name = QLabel(self)
        self.profile_name.setTextFormat(Qt.TextFormat.PlainText)
        self.profile_name.setWordWrap(True)
        self.retry = RetryEditor(self._ctx, self)
        self.retry.changed.connect(self._on_retry)
        self.reconnect_button = QPushButton(self)
        self.reconnect_button.clicked.connect(self.reconnect)
        self._heading = QLabel(self)
        self._heading.setProperty("role", "heading")
        font = self._heading.font()
        font.setBold(True)
        self._heading.setFont(font)
        self.type_combo = TypeCombo(self)
        self.type_combo.setObjectName("connection_type")
        self.device_combo = DeviceCombo(self)
        self.device_combo.setObjectName("connection_device")
        self._device_model = DeviceComboModel(self.device_combo)
        self.device_combo.setModel(self._device_model)
        self._device_delegate = DeviceItemDelegate(self.device_combo)
        self.device_combo.view().setItemDelegate(self._device_delegate)
        self.device_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.device_combo.setMinimumContentsLength(12)
        self.refresh_button = QToolButton(self)
        self.refresh_button.setObjectName("connection_refresh")
        self.canonical = QCheckBox(self)
        self.canonical.setObjectName("connection_canonical")
        self.found_count = QLabel(self)
        self.found_count.setObjectName("connection_found_count")
        self.found_count.setProperty("role", "muted")
        canonical_row = QHBoxLayout()
        canonical_row.addWidget(self.canonical)
        canonical_row.addStretch(1)
        canonical_row.addWidget(self.found_count)
        self.endpoint = QLineEdit(self)
        self.endpoint.setObjectName("connection_endpoint")
        self.scan_state = QLabel(self)
        self.scan_state.setObjectName("connection_scan_state")
        self.scan_state.setWordWrap(True)
        self.scan_state.setProperty("role", "muted")
        device_row = QHBoxLayout()
        device_row.addWidget(self.device_combo, 1)
        device_row.addWidget(self.refresh_button)
        self._about = self._build_about()
        self.device_settings = QToolButton(self)
        self.device_settings.setObjectName("connection_device_settings")
        self.device_settings.setCheckable(True)
        self.device_settings.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.device_settings.clicked.connect(self._toggle_device_settings)
        self.reset_button = QPushButton(self)
        self.reset_button.setObjectName("connection_reset_defaults")
        self.reset_button.clicked.connect(self._reset_defaults)
        self.basic = self._build_basic()
        self.usb = UsbEditor(self._ctx, self._platform, self, hid=False)
        self.hid = UsbEditor(self._ctx, self._platform, self, hid=True)
        self.usb_request = QPushButton(self)
        self.usb_request.setObjectName("usb_request")
        self.usb_request.clicked.connect(self._request_usb)
        self.usb.changed.connect(self._sync)
        self.hid.changed.connect(self._sync)
        self.ethernet = EthernetEditor(self._ctx, self)
        self.ethernet.changed.connect(self._sync)
        self.more_button = QToolButton(self)
        self.more_button.setObjectName("connection_more")
        self.more_button.setCheckable(True)
        self.more_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_button.setArrowType(Qt.ArrowType.RightArrow)
        self.more_hint = QLabel(self)
        self.more_hint.setWordWrap(True)
        self.more_hint.setProperty("role", "muted")
        self.more_hint.hide()
        self.advanced = SerialAdvancedSettings(self._ctx, self)
        self.advanced.set_settings(self._serial_settings)
        self.advanced.hide()
        self.network_advanced = NetworkAdvancedSettings(self._ctx, self)
        self.network_advanced.set_platform(self._platform)
        self.network_advanced.set_tcp(self._tcp_settings)
        self.network_advanced.set_udp(self._udp_settings)
        self.network_advanced.hide()
        self.connect_button = QPushButton(self)
        self.connect_button.setObjectName("connection_connect")
        self.connect_button.setProperty("role", "send")
        self.connection_state = QLabel(self)
        self.connection_state.setObjectName("connection_state")
        self.connection_state.setWordWrap(True)
        self.connect_reason = QLabel(self)
        self.connect_reason.setWordWrap(True)
        self.connect_reason.setProperty("role", "muted")
        inner = QWidget(self)
        self._columns = QVBoxLayout()
        self._channel_bar = ChannelBar(self._ctx, inner)
        self._channel_bar.hide()
        self._channel_bar.selected.connect(self._shortcut)
        self._fields = QFrame(inner)
        layout = QVBoxLayout(self._fields)
        spacing = self.fontMetrics().height() // 5
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(spacing)
        self._field_layout = layout
        heading = _form()
        heading.addRow(self._heading, self.profile_button)
        layout.addLayout(heading)
        layout.addWidget(self.profile_name)
        layout.addWidget(self.type_combo)
        layout.addLayout(device_row)
        layout.addWidget(self.endpoint)
        layout.addLayout(canonical_row)
        layout.addWidget(self.scan_state)
        layout.addWidget(self.connect_reason)
        layout.addWidget(self.basic)
        settings = QHBoxLayout()
        settings.addWidget(self.device_settings)
        settings.addWidget(self.more_button)
        settings.addWidget(self.reset_button, 1)
        layout.addLayout(settings)
        layout.addWidget(self.usb)
        layout.addWidget(self.hid)
        layout.addWidget(self.usb_request)
        layout.addWidget(self.ethernet)
        layout.addWidget(self.more_hint)
        layout.addWidget(self.advanced)
        layout.addWidget(self.network_advanced)
        layout.addStretch(1)
        self._retry_group = QFrame(inner)
        self._retry_heading = QLabel(self._retry_group)
        self._retry_heading.setProperty("role", "heading")
        self._retry_heading.hide()
        self._retry_layout = QVBoxLayout(self._retry_group)
        self._retry_layout.setContentsMargins(0, 0, 0, 0)
        self._retry_layout.addWidget(self._retry_heading)
        self._retry_layout.addWidget(self.retry)
        self._reference = ReferenceCard(self._ctx, inner)
        self._reference.hide()
        self._reference.protocol.clicked.connect(self.protocol_requested.emit)
        self._reference.programs.clicked.connect(self.programs_requested.emit)
        self._reference.devices.clicked.connect(self.devices_requested.emit)
        self._right_host = QWidget(inner)
        self._right = QVBoxLayout(self._right_host)
        self._right.setContentsMargins(0, 0, 0, 0)
        self._right.setSpacing(spacing)
        self._right.addWidget(self._reference)
        self._right.addWidget(self._about)
        self._right.addWidget(self.alias_error)
        self._right.addWidget(self._retry_group)
        self._right.addStretch(1)
        self._columns.setSpacing(spacing)
        self._columns.addWidget(self._fields, 0, Qt.AlignmentFlag.AlignTop)
        self._columns.addWidget(self._right_host, 1)
        self.columns_splitter = PanelSplitter(Qt.Orientation.Horizontal, inner)
        self.columns_splitter.setObjectName("connection_splitter")
        self.columns_splitter.splitterMoved.connect(self._save_columns)
        self.columns_splitter.reset_requested.connect(self._reset_columns)
        self.columns_splitter.hide()
        self._columns.addWidget(self.columns_splitter, 1)
        body = QVBoxLayout(inner)
        body.setSpacing(spacing)
        body.addWidget(self._channel_bar)
        body.addLayout(self._columns, 1)
        self._body = body
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll, 1)
        footer = QHBoxLayout()
        margin = body.contentsMargins().left()
        footer.setContentsMargins(margin, 0, margin, margin)
        footer.addWidget(self.connection_state, 1)
        footer.addWidget(self.connect_button, 1)
        footer.addWidget(self.reconnect_button)
        outer.addLayout(footer)
        self.type_combo.addItem("", None)
        for kind in KIND_ORDER:
            self.type_combo.addItem("", kind.value)

    def _shortcut(self, kind: ChannelKind) -> None:
        if self.type_combo.isEnabled() and self.kind != kind:
            self.set_kind(kind)
        else:
            self._channel_bar.synchronize(self.kind, self.type_combo.isEnabled())

    def set_workspace(self, enabled: bool) -> None:
        """Use the same settings and device models in full-page and compact views."""
        if self._workspace == enabled:
            return
        self._workspace = enabled
        self.connect_button.setVisible(not enabled)
        self._reference.setVisible(enabled)
        self._retry_heading.setVisible(enabled)
        line = self.fontMetrics().height()
        gap = line * 3 // 4 if enabled else line // 5
        self._columns.setSpacing(gap)
        self._right.setSpacing(gap)
        self._body.setSpacing(gap)
        self._field_layout.setSpacing(line // 2 if enabled else line // 5)
        for frame, layout in (
            (self._fields, self._field_layout),
            (self._retry_group, self._retry_layout),
        ):
            frame.setProperty("role", "card" if enabled else None)
            frame.style().unpolish(frame)
            frame.style().polish(frame)
            padding = line if enabled else 0
            layout.setContentsMargins(padding, padding, padding, padding)
        self._arrange_workspace()
        self._workspace_texts()
        self._layout_serial(enabled)
        self.retry.set_workspace(enabled)
        self.profile_button.setSizePolicy(
            QSizePolicy.Policy.Maximum if enabled else QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        for button in (self.more_button, self.device_settings, self.refresh_button):
            button.setProperty("role", "pill" if enabled else None)
            button.style().unpolish(button)
            button.style().polish(button)

    def _arrange_columns(self, wide: bool) -> None:
        # Only the two-column layout has a divider. Keep the compact view in one scroll area.
        split = self.columns_splitter
        focus = QApplication.focusWidget()
        if wide:
            split.addWidget(self._fields)
            split.addWidget(self._right_host)
            split.set_percent(self._ctx.settings.get(CONNECTION_SPLIT))
            split.show()
        else:
            split.hide()
            self._columns.insertWidget(0, self._fields, 0, Qt.AlignmentFlag.AlignTop)
            self._columns.insertWidget(1, self._right_host, 1)
        self._fields.show()
        self._right_host.show()
        if focus is not None and self.isAncestorOf(focus):
            focus.setFocus(Qt.FocusReason.OtherFocusReason)

    def _save_columns(self) -> None:
        widths = self.columns_splitter.sizes()
        if sum(widths):
            share = round(widths[0] * 100 / sum(widths))
            self._ctx.settings.set(CONNECTION_SPLIT, max(20, min(80, share)))

    def _reset_columns(self) -> None:
        self._ctx.settings.reset(CONNECTION_SPLIT)
        if not self.columns_splitter.isHidden():
            self.columns_splitter.set_percent(CONNECTION_SPLIT.default)

    def _arrange_workspace(self) -> None:
        width = self.width()
        wide = self._workspace and width >= self.fontMetrics().averageCharWidth() * 103
        if wide == self.columns_splitter.isHidden():
            self._arrange_columns(wide)
        show_bar = (
            self._workspace
            and width > self._channel_bar.sizeHint().width() + self.fontMetrics().height() * 3
        )
        self._channel_bar.setVisible(show_bar)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._workspace:
            self._arrange_workspace()

    def set_reference(
        self, entry: LibraryEntry | None, title: str = "", commands: int | None = None
    ) -> None:
        self._reference.set_reference(entry, title, commands)

    def _workspace_texts(self) -> None:
        t = self._ctx.t
        self._heading.setText(t("workspace.channel" if self._workspace else "connection.title"))
        self._retry_heading.setText(t("workspace.reconnect"))
        self._channel_bar.retranslate()
        self._reference.retranslate()

    def _build_about(self) -> QFrame:
        frame = QFrame(self)
        frame.setObjectName("connection_about")
        frame.setProperty("role", "card")
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        self.about_toggle = QToolButton(frame)
        self.about_toggle.setObjectName("connection_about_toggle")
        self.about_toggle.setCheckable(True)
        self.about_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.about_name = QLabel(frame)
        self.about_name.setObjectName("about_name")
        self.about_second = QLabel(frame)
        self.about_second.setProperty("role", "muted")
        self.about_key = QLabel(frame)
        self.about_key.setObjectName("about_key")
        self.about_fields = QLabel(frame)
        self.about_fields.setObjectName("about_fields")
        self.about_warning = QLabel(frame)
        self.about_warning.setProperty("role", "danger")
        for label in (
            self.about_name,
            self.about_second,
            self.about_key,
            self.about_fields,
            self.about_warning,
        ):
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.alias_edit = AliasEdit(frame)
        self.alias_edit.setObjectName("alias_edit")
        self.alias_edit.hide()
        self.alias_error = QLabel(frame)
        self.alias_error.setProperty("role", "danger")
        self.alias_error.setWordWrap(True)
        self.alias_error.hide()
        self.rename_button = QPushButton(frame)
        self.rename_button.setObjectName("about_rename")
        self.wait_button = QPushButton(frame)
        self.wait_button.setObjectName("about_wait")
        self.forget_button = QPushButton(frame)
        self.forget_button.setObjectName("about_forget")
        self.details_button = QPushButton(frame)
        self.details_button.setObjectName("about_details")
        summary = QWidget(frame)
        fields = QVBoxLayout(summary)
        fields.setContentsMargins(0, 0, 0, 0)
        for widget in (self.about_name, self.about_second, self.about_key, self.about_fields):
            fields.addWidget(widget)
        summary.hide()

        def toggle_summary(on: bool) -> None:
            summary.setVisible(on)
            self.about_toggle.setArrowType(
                Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow
            )

        self.about_toggle.toggled.connect(toggle_summary)
        buttons = QHBoxLayout()
        buttons.addWidget(self.about_toggle)
        buttons.addWidget(self.rename_button, 1)
        buttons.addWidget(self.details_button, 1)
        missing = QHBoxLayout()
        missing.addWidget(self.wait_button)
        missing.addWidget(self.forget_button)
        layout = QVBoxLayout(frame)
        margin = self.fontMetrics().height() // 5
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.addLayout(buttons)
        layout.addWidget(summary)
        layout.addWidget(self.about_warning)
        layout.addWidget(self.alias_edit)
        layout.addLayout(missing)
        return frame

    def _build_basic(self) -> QStackedWidget:
        stack = QStackedWidget(self)
        stack.setObjectName("connection_basic")
        self._none_page = QLabel(stack)
        self._none_page.setWordWrap(True)
        self._none_page.setProperty("role", "muted")
        stack.addWidget(self._none_page)
        serial = QWidget(stack)
        self.serial_form = QGridLayout(serial)
        self.serial_form.setContentsMargins(0, 0, 0, 0)
        self.serial_form.setVerticalSpacing(self.fontMetrics().height() // 5)
        self.baud = QComboBox(serial)
        self.baud.setEditable(True)
        for rate in BAUD_RATES:
            self.baud.addItem(str(rate), rate)
        self.baud.setCurrentIndex(BAUD_RATES.index(115200))
        self.data_bits = QComboBox(serial)
        for bits in ("5", "6", "7", "8"):
            self.data_bits.addItem(bits, int(bits))
        self.data_bits.setCurrentIndex(3)
        self.parity = QComboBox(serial)
        self.stop_bits = QComboBox(serial)
        for text in _STOP_BITS:
            self.stop_bits.addItem(text, text)
        self.flow = QComboBox(serial)
        for combo, items in ((self.parity, _PARITY), (self.flow, _FLOW)):
            for item in items:
                combo.addItem("", item)
        self._serial_fields = (self.baud, self.data_bits, self.parity, self.stop_bits, self.flow)
        self._serial_labels = [QLabel(serial) for _ in self._serial_fields]
        self.stop_bits_reason = QLabel(serial)
        self.stop_bits_reason.setObjectName("serial_stop_bits_reason")
        self.stop_bits_reason.setWordWrap(True)
        self.stop_bits_reason.setProperty("role", "muted")
        self._layout_serial(False)
        self._restore_serial_basics()
        # The stack measures hidden pages too. Hide the inactive forms inside their
        # pages so the serial rows never reserve space on the shorter network page.
        self._serial_page = serial
        serial_host = QWidget(stack)
        serial_layout = QVBoxLayout(serial_host)
        serial_layout.setContentsMargins(0, 0, 0, 0)
        serial_layout.addWidget(serial)
        stack.addWidget(serial_host)
        network = QWidget(stack)
        network_layout = QVBoxLayout(network)
        network_layout.setContentsMargins(0, 0, 0, 0)
        self._tcp_page = QWidget(network)
        self.tcp_form = _form(self._tcp_page)
        self._net_host_label = QLabel(self._tcp_page)
        self.net_host = QLineEdit(self._tcp_page)
        self.net_host.setObjectName("connection_net_host")
        self._net_port_label = QLabel(self._tcp_page)
        self.net_port = QSpinBox(self._tcp_page)
        self.net_port.setObjectName("connection_net_port")
        self.net_port.setRange(1, 65535)
        self.tcp_form.addRow(self._net_host_label, self.net_host)
        self.tcp_form.addRow(self._net_port_label, self.net_port)
        network_layout.addWidget(self._tcp_page)
        self._udp_page = QWidget(network)
        self.udp_form = _form(self._udp_page)
        self._udp_bind_host_label = QLabel(self._udp_page)
        self.udp_bind_host = QLineEdit(self._udp_page)
        self.udp_bind_host.setObjectName("connection_udp_bind_host")
        self._udp_bind_port_label = QLabel(self._udp_page)
        self.udp_bind_port = QSpinBox(self._udp_page)
        self.udp_bind_port.setRange(0, 65535)
        self._udp_remote_host_label = QLabel(self._udp_page)
        self.udp_remote_host = QLineEdit(self._udp_page)
        self.udp_remote_host.setObjectName("connection_udp_remote_host")
        self._udp_remote_port_label = QLabel(self._udp_page)
        self.udp_remote_port = QSpinBox(self._udp_page)
        self.udp_remote_port.setRange(1, 65535)
        self.udp_reply = QCheckBox(self._udp_page)
        self.udp_reply.setObjectName("connection_udp_reply")
        self.udp_form.addRow(self._udp_bind_host_label, self.udp_bind_host)
        self.udp_form.addRow(self._udp_bind_port_label, self.udp_bind_port)
        self.udp_form.addRow(self._udp_remote_host_label, self.udp_remote_host)
        self.udp_form.addRow(self._udp_remote_port_label, self.udp_remote_port)
        self.udp_form.addRow(self.udp_reply)
        network_layout.addWidget(self._udp_page)
        self._restore_network_basics()
        stack.addWidget(network)
        return stack

    def _restore_serial_basics(self) -> None:
        value = self._serial_settings
        index = self.baud.findData(value.baudrate)
        if index >= 0:
            self.baud.setCurrentIndex(index)
        else:
            self.baud.setCurrentText(str(value.baudrate))
        self.data_bits.setCurrentIndex(max(0, self.data_bits.findData(value.data_bits)))
        self.parity.setCurrentIndex(max(0, self.parity.findData(value.parity)))
        self.stop_bits.setCurrentIndex(max(0, self.stop_bits.findData(value.stop_bits)))
        self.flow.setCurrentIndex(max(0, self.flow.findData(value.flow_control)))

    def _restore_network_basics(self) -> None:
        tcp = self._tcp_settings
        udp = self._udp_settings
        self._loading_network = True
        try:
            self.net_host.setText(tcp.host)
            self.net_port.setValue(tcp.port)
            self.udp_bind_host.setText(udp.bind_host)
            self.udp_bind_port.setValue(udp.bind_port)
            self.udp_remote_host.setText(udp.remote_host)
            self.udp_remote_port.setValue(udp.remote_port)
            self.udp_reply.setChecked(udp.reply_to_last_sender)
        finally:
            self._loading_network = False

    def _connect(self) -> None:
        self.type_combo.activated.connect(self._on_type)
        self.type_combo.popup_visible.connect(self._bridge.want_all)
        self.device_combo.activated.connect(self._on_device)
        self.refresh_button.clicked.connect(self._refresh)
        self.canonical.toggled.connect(self._on_canonical)
        self.endpoint.returnPressed.connect(self._on_endpoint)
        self.rename_button.clicked.connect(self.start_rename)
        self.wait_button.clicked.connect(self._on_wait)
        self.forget_button.clicked.connect(self.forget)
        self.details_button.clicked.connect(self.details_requested.emit)
        self.alias_edit.returnPressed.connect(self.finish_rename)
        self.alias_edit.cancelled.connect(self.cancel_rename)
        self.more_button.toggled.connect(self._on_more)
        self.connect_button.clicked.connect(self._on_connect)
        self._bridge.result.connect(self._on_result)
        self.device_combo.popup_hidden.connect(self._on_popup_hidden)
        self.device_combo.installEventFilter(self)
        self.device_combo.view().installEventFilter(self)
        self.device_combo.view().viewport().installEventFilter(self)
        self.advanced.changed.connect(self._on_serial_advanced)
        self.advanced.control_requested.connect(self._on_line_control)
        self.network_advanced.changed.connect(self._on_network_advanced)
        self.network_advanced.validation_changed.connect(self._sync)
        for edit in (self.net_host, self.udp_bind_host, self.udp_remote_host):
            edit.textChanged.connect(self._on_network_basic)
        for spin in (self.net_port, self.udp_bind_port, self.udp_remote_port):
            spin.valueChanged.connect(self._on_network_basic)
        self.udp_reply.toggled.connect(self._on_network_basic)
        self.baud.currentTextChanged.connect(self._on_serial_basic)
        self.data_bits.activated.connect(self._on_serial_basic)
        self.parity.activated.connect(self._on_serial_basic)
        self.stop_bits.activated.connect(self._on_serial_basic)
        self.flow.activated.connect(self._on_serial_basic)
        book = self._bridge.aliases
        if book is not None:
            unsubscribe = book.subscribe(self._rebuild_from_registry)

            def drop(_obj: object = None) -> None:
                unsubscribe()

            self.destroyed.connect(drop)

    # ----- state -------------------------------------------------------------------------
    @property
    def kind(self) -> ChannelKind | None:
        """The chosen channel type, or ``None``."""
        return self._kind

    def current_entry(self) -> DeviceEntry | None:
        """The selected device entry."""
        if self._kind is None or self._kind not in self._models:
            return None
        return self._models[self._kind].find(self._selected)

    def entries(self) -> tuple[DeviceEntry, ...]:
        """Entries of the current type's list."""
        model = self._models.get(self._kind) if self._kind is not None else None
        return model.entries if model is not None else ()

    def set_kind(self, kind: ChannelKind | None) -> None:
        """Choose the channel type (as the user does in the drop-down)."""
        if self._applying or kind != self._kind:
            self._device_expanded = True if self._applying else None
        if kind != self._kind:
            self._channel_issue = None
        self._kind = kind
        self._profile_device = None
        self._selection = None
        if not self._applying:
            self.retry.load(
                Retry(
                    self._tcp_settings.auto_reconnect
                    if kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER)
                    else False
                )
            )
        self.type_combo.setCurrentIndex(0 if kind is None else KIND_ORDER.index(kind) + 1)
        self._selected = ""
        self._scan_message = ""
        self._filled_network_identity = ""
        if kind is not None and kind not in self._models:
            self._models[kind] = DeviceListModel(kind)
            last = self._bridge.last(kind)
            if last is not None or self._saved_targets.get(kind):
                self._apply_scan(last or ScanResult(kind))
        self._bridge.want(id(self), kind if self.isVisible() else None)
        self.network_advanced.set_kind(kind)
        if kind in _NETWORK:
            self._save_network_settings()
        self._sync()
        if not self._applying and kind is not None and self._draft_baseline is None:
            self._draft_baseline = self.draft()
        self.kind_changed.emit()

    def select(self, identity: str) -> None:
        """Select the device entry with ``identity``."""
        self._select_row(identity)
        self._sync()

    def _select_row(self, identity: str) -> None:
        self._selected = identity
        if self._kind is not None and self._kind in _DEVICES:
            row = self._models[self._kind].find(identity)
            key = row.key if row else None
            info = row.info if row else None
            if self._profile_device != key or not self._same_device(self._selected_info, info):
                self._channel_issue = None
                self._channel_error = ""
            self._profile_device = key
            self._selection = UsbLocation.for_device(info, key) or info

    @property
    def _selected_info(self) -> DeviceInfo | None:
        if isinstance(self._selection, UsbLocation):
            return self._selection.info
        return self._selection

    def _same_device(self, previous: DeviceInfo | None, current: DeviceInfo | None) -> bool:
        if previous is None or current is None:
            return True
        if self.kind is ChannelKind.ETHERNET:
            return previous.prop("mac") == current.prop("mac")
        key = self._profile_device
        return match_usb_device(previous, current, key) is not None

    # ----- slots ---------------------------------------------------------------------------
    def _on_type(self, index: int) -> None:
        data = self.type_combo.itemData(index)
        self.set_kind(ChannelKind(data) if isinstance(data, str) else None)

    def _on_device(self, index: int) -> None:
        data = self.device_combo.itemData(index)
        if data == _CUSTOM_PATH:
            self._show_manual_path()
            return
        if data == _USB_ALL:
            self._show_all_usb()
            return
        if self.kind not in _DEVICES:
            self._profile_device = None
        self._select_row(data if isinstance(data, str) else "")
        self.cancel_rename()
        self._save_serial_port()
        self._sync()
        self.selection_changed.emit()

    def _on_canonical(self, on: bool) -> None:
        self._ctx.settings.set(CANONICAL_VIEW, on)
        self._fill_devices()

    def _toggle_device_settings(self, checked: bool) -> None:
        self._device_expanded = checked
        self._sync_device_settings()

    def _sync_device_settings(self) -> None:
        # Allow offline edits even before discovery. An explicit choice survives rescans.
        expanded = bool(self.entries()) if self._device_expanded is None else self._device_expanded
        self.device_settings.setVisible(self.kind in _DEVICES)
        self.device_settings.setChecked(expanded)
        self.device_settings.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.usb.setVisible(expanded and self.kind is ChannelKind.USB)
        self.hid.setVisible(expanded and self.kind is ChannelKind.HID)
        self.ethernet.setVisible(expanded and self.kind is ChannelKind.ETHERNET)

    def _on_more(self, on: bool) -> None:
        self.more_hint.setVisible(on)
        self.advanced.setVisible(on and self._kind is ChannelKind.SERIAL)
        self.network_advanced.setVisible(on and self._kind in _NETWORK)
        self.more_button.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)

    def draft(self) -> ChannelDraft | None:
        entry = self.current_entry()
        key = entry.key if entry and self.kind not in _DEVICES else self._profile_device
        settings: ChannelSettings
        if self.kind == ChannelKind.SERIAL:
            if self._serial_edit_error:
                return None
            port = self._serial_port() if entry is None or entry.present else ""
            if entry is None and key is None and not self._selected:
                port = ""
            settings = replace(self._serial_settings, port=port)
        elif self.kind in _USB:
            settings = self._device_editor().value()
            if key and key.tier == "path":
                key = None
        elif self.kind == ChannelKind.ETHERNET:
            try:
                settings = self.ethernet.value()
            except ValueError:
                return None
        elif self.kind in _NETWORK:
            if self._network_edit_error:
                return None
            settings = self._udp_settings if self.kind == ChannelKind.UDP else self._tcp_settings
            key = self._network_key(settings, key)
        else:
            return None
        return ChannelDraft(settings, self.retry.value(), key)

    @staticmethod
    def _network_key(
        settings: TcpSettings | UdpSettings, key: DeviceKey | None
    ) -> DeviceKey | None:
        if (
            isinstance(settings, UdpSettings)
            and settings.reply_to_last_sender
            and key
            and key.tier == "endpoint"
        ):
            key = None
        if isinstance(settings, TcpSettings) and settings.role == "client" and settings.host:
            key = endpoint_key(settings.host, settings.port)
        elif (
            isinstance(settings, UdpSettings)
            and settings.remote_host
            and not settings.reply_to_last_sender
        ):
            key = endpoint_key(settings.remote_host, settings.remote_port)
        return key

    def modified(self) -> bool:
        """Compare edits against the saved profile or the initial session draft."""
        saved = self.saved.profile.channel if self.saved is not None else self._draft_baseline
        if saved is None:
            return self.kind is not None
        current = self.draft()
        return current is None or not saved.equivalent(current)

    def _sync_profile(self) -> None:
        profile = self.saved.profile if self.saved else None
        self._reference.set_profile(
            profile.name if profile else "", profile.image_png if profile else None
        )
        self.profile_name.setVisible(self.saved is not None)
        if self.saved:
            name = self.saved.profile.name
            text = (
                self._ctx.t("connection_profiles.modified", name=name) if self.modified() else name
            )
            hint = self.saved.profile.alias
            if (
                hint
                and self._ctx.aliases
                and not self._ctx.aliases.registry.get(hint.kind, hint.key)
            ):
                text += "\n" + self._ctx.t("connection_profiles.hint", name=hint.alias)
            self.profile_name.setText(text)
        self.draft_changed.emit()

    def matching_profiles(self, entry: DeviceEntry) -> tuple[str, ...]:
        if entry.key is None:
            return ()
        return tuple(self._profile_names.get((entry.kind, entry.key), ()))

    def set_profiles(self, entries: list[ProfileEntry]) -> None:
        """Make stored network targets available without adding them to recent history."""
        if self.saved is not None:
            self._draft_baseline = self.saved.profile.channel
            path = self.saved.path
            self.saved = next((e for e in entries if e.path == path), None)
        self._profile_names.clear()
        for entry in entries:
            channel = entry.profile.channel
            if device := channel.effective_key:
                self._profile_names.setdefault((channel.kind, device), []).append(
                    entry.profile.name
                )
        for kind in (ChannelKind.TCP_CLIENT, ChannelKind.UDP):
            targets = tuple(
                device
                for profile_kind, device in self._profile_names
                if profile_kind == kind and device.tier == "endpoint"
            )
            if targets != self._saved_targets.get(kind, ()):
                self._saved_targets[kind] = targets
                if kind in self._models:
                    self._apply_scan(self._bridge.last(kind) or ScanResult(kind))
                    if kind == self._kind:
                        self._fill_devices()
        self._sync_profile()

    def apply_draft(self, draft: ChannelDraft, saved: ProfileEntry | None) -> None:
        """Restore a session draft or open a saved profile, without opening any device."""
        self._applying = True
        try:
            self.saved = saved
            self.network_advanced.clear_password()
            self._channel_error = ""
            self._channel_issue = None
            self._network_edit_error = self._serial_edit_error = False
            self.retry.load(draft.retry)
            self._load_settings(draft)
            self.set_kind(draft.kind)
            self._profile_device = draft.device
            key = draft.effective_key
            manual_path = isinstance(draft.settings, SerialSettings) and bool(draft.settings.port)
            if key and (key.tier == "endpoint" or (key.tier == "path" and manual_path)):
                self._history.add(draft.kind, key)
            self._selected = f"{key.tier}:{key.value}" if key else ""
            self._filled_network_identity = self._selected
            self._apply_scan(self._bridge.last(draft.kind) or ScanResult(draft.kind))
            self._sync()
        finally:
            self._applying = False
        # Capture the panel's normalized settings, including any resolved device identity.
        self._draft_baseline = self.draft() or draft
        self._sync_profile()
        self.selection_changed.emit()

    def _load_settings(self, draft: ChannelDraft) -> None:
        value = draft.settings
        if isinstance(value, SerialSettings):
            self._serial_settings = value
            self._restore_serial_basics()
            self.advanced.set_settings(value)
        elif isinstance(value, UsbSettings):
            self.usb.restore(value)
        elif isinstance(value, HidSettings):
            self.hid.restore(value)
        elif isinstance(value, EthernetSettings):
            self.ethernet.restore(value)
        elif isinstance(value, TcpSettings):
            self._tcp_settings = value
            self._restore_network_basics()
            self.network_advanced.set_tcp(value)
        else:
            self._udp_settings = value
            self._restore_network_basics()
            self.network_advanced.set_udp(value)

    def _can_reset(self) -> bool:
        return self.kind is not None and (
            self.channel is None
            or (
                self.channel.state in (ChannelState.CLOSED, ChannelState.FAILED)
                and self.channel.manual_allowed
            )
        )

    def _reset_defaults(self) -> None:
        """Reset just this draft, keeping hardware selection and the saved profile intact."""
        defaults: ChannelSettings
        if self._applying or not self._can_reset():
            return
        kind = self.kind
        if kind is ChannelKind.SERIAL:
            defaults = SerialSettings(port=self._serial_port())
        elif kind is ChannelKind.TCP_CLIENT:
            defaults = TcpSettings()
        elif kind is ChannelKind.TCP_SERVER:
            defaults = TcpSettings(role="server")
        elif kind is ChannelKind.UDP:
            defaults = UdpSettings()
        elif kind is ChannelKind.USB:
            defaults = UsbSettings()
        elif kind is ChannelKind.HID:
            defaults = HidSettings()
        elif kind is ChannelKind.ETHERNET:
            defaults = EthernetSettings()
        else:
            return
        self._reset_draft(ChannelDraft(defaults))

    def _reset_draft(self, draft: ChannelDraft) -> None:
        # Suppress endpoint autofill and automatic connection while replacing the form.
        self._applying = True
        try:
            self.cancel_rename()
            self.endpoint.clear()
            self._channel_issue = None
            self._channel_error = ""
            self.retry.load(draft.retry)
            if draft.kind is ChannelKind.SERIAL:
                self._serial_edit_error = False
            if draft.kind in _NETWORK:
                self._network_edit_error = False
                self._network_error_key = ""
                if draft.kind is not ChannelKind.UDP:
                    self.network_advanced.clear_password()
                    self._password_published = False
                    if self.channel and self._ctx.tls_passwords:
                        self._ctx.tls_passwords.clear(self.channel.session_id)
                if key := draft.default_key():
                    self._selected = f"{key.tier}:{key.value}"
                    self._filled_network_identity = self._selected
                    self._profile_device = None
            self._load_settings(draft)
            self._sync()
        finally:
            self._applying = False
        self._sync_profile()
        self.selection_changed.emit()

    def _on_retry(self) -> None:
        if self.kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER):
            self.network_advanced.auto_reconnect.setChecked(self.retry.enabled.isChecked())
        if self.kind in _DEVICES:
            self._sync()
        self._sync_profile()

    def reconnect(self) -> None:
        if self.channel is None:
            return
        try:
            if self.channel.state == ChannelState.OPEN:
                self.channel.reconnect()
            elif (
                self.channel.state in (ChannelState.CLOSED, ChannelState.FAILED)
                and self.connect_button.isEnabled()
            ):
                self._on_connect()
        except SessionStateError as exc:
            self._channel_error = self._ctx.t(exc.message_key)
        self._sync_connection_state()

    def _device_editor(self) -> UsbEditor:
        return self.hid if self.kind == ChannelKind.HID else self.usb

    def _request_usb(self) -> None:
        if self.kind not in _USB or self.channel is None or not self._device_editor().request_key():
            return
        try:
            self.channel.send_manual(b"")
        except SessionStateError as exc:
            self._channel_error = self._ctx.t(exc.message_key)
        self._sync_connection_state()

    def _device_reason(self) -> str:
        if self.kind is ChannelKind.ETHERNET:
            return self._ethernet_reason()
        if self._platform not in ("linux", "win32", "darwin"):
            return "usb.error.platform"
        entry = self.current_entry()
        if not entry or not entry.present or not entry.info:
            return "usb.error.missing" if self._profile_device else "usb.choose"
        if not entry.info.open_target:
            return "usb.error.missing"
        if "usb.error.winusb" in entry.info.warnings:
            return "usb.error.winusb"
        if "devices.warning.no_access" in entry.info.warnings:
            return "usb.error.access"
        if self.retry.value().enabled and (
            not self._profile_device or self._profile_device.tier == "path"
        ):
            return "usb.error.unstable"
        return ""

    def _refresh(self) -> None:
        if self.kind is ChannelKind.ETHERNET:
            self._channel_issue = None
            self._channel_error = ""
            self._sync()
        self._bridge.refresh()

    def _ethernet_reason(self) -> str:
        if self._channel_issue and self._channel_issue.code in (
            "ethernet.error.linux",
            "ethernet.error.win32",
            "ethernet.error.driver",
            "ethernet.error.darwin",
        ):
            return self._channel_issue.code
        entry = self.current_entry()
        if (
            not entry
            or not entry.present
            or not entry.info
            or not entry.key
            or not self._profile_device
        ):
            return "ethernet.error.missing" if self._profile_device else "ethernet.choose"
        if reason := interface_error(entry.info, self._platform):
            return reason
        try:
            return self.ethernet.value().error(entry.info.prop("mac"))
        except ValueError as exc:
            return str(exc)

    def _on_connect(self) -> None:
        if self._kind is None or self._kind not in (ChannelKind.SERIAL, *_NETWORK, *_DEVICES):
            if self._not_implemented is not None:
                self._not_implemented()
            return
        if self.channel is None:
            return
        if self.channel.state in (
            ChannelState.OPENING,
            ChannelState.OPEN,
            ChannelState.RECONNECTING,
        ):
            self.channel.close()
            self._sync_connection_state()
            return
        if self.channel.state in (ChannelState.CLOSING, ChannelState.STUCK):
            return
        if self._kind in _DEVICES:
            if self._device_reason():
                self._sync()
                return
            self._channel_error = ""
            self._channel_issue = None
        elif self._kind in _NETWORK:
            self._save_network_settings()
        else:
            self._save_serial_settings()
        if self._channel_error:
            self._sync_connection_state()
            return
        self._publish_channel_selection()
        try:
            self.channel.open()
        except SessionStateError as exc:
            self._channel_error = self._ctx.t(exc.message_key)
        self._sync_connection_state()

    def _publish_channel_selection(self) -> None:
        """Tell the composition root which backend this session opens; pass a password once."""
        kind = self._kind
        if kind is None or self.channel is None:
            return
        session_id = self.channel.session_id
        if self._ctx.channel_kinds is not None:
            self._ctx.channel_kinds.set(session_id, kind)
            self._ctx.channel_kinds.set_policy(session_id, self.retry.value())
            if kind in _DEVICES:
                draft, entry = self.draft(), self.current_entry()
                if draft and entry and entry.info:
                    self._ctx.channel_kinds.set_device(
                        session_id,
                        draft,
                        entry.info
                        if kind is ChannelKind.ETHERNET
                        else self._selection or entry.info,
                    )
        password = ""
        if kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER):
            password = self.network_advanced.password_text()
        self._password_published = bool(password)
        if self._ctx.tls_passwords is not None:
            self._ctx.tls_passwords.set(session_id, password if self._password_published else None)

    # ----- network settings ---------------------------------------------------------------
    def _network_candidate(self) -> tuple[TcpSettings | UdpSettings | None, str]:
        """The current network form as settings plus the translation key of its first reason."""
        kind = self._kind
        if kind is ChannelKind.UDP:
            try:
                udp_base = replace(
                    self._udp_settings,
                    bind_host=self.udp_bind_host.text().strip(),
                    bind_port=self.udp_bind_port.value(),
                    remote_host=self.udp_remote_host.text().strip(),
                    remote_port=self.udp_remote_port.value(),
                    reply_to_last_sender=self.udp_reply.isChecked(),
                )
            except ValueError:
                return None, "connection.network.error.invalid"
            try:
                udp = self.network_advanced.apply_udp(udp_base)
            except ValueError as exc:
                key = (
                    "connection.network.error.multicast_groups"
                    if "multicast" in str(exc)
                    else "connection.network.error.invalid"
                )
                return None, key
            reason = udp_capability_reason(udp, self._platform) or udp_settings_error(udp)
            return udp, reason
        if kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER):
            role = "server" if kind is ChannelKind.TCP_SERVER else "client"
            try:
                tcp_base = replace(
                    self._tcp_settings,
                    role=role,
                    host=self.net_host.text().strip(),
                    port=self.net_port.value(),
                )
            except ValueError:
                return None, "connection.network.error.invalid"
            try:
                tcp = self.network_advanced.apply_tcp(tcp_base)
            except ValueError:
                return None, "connection.network.error.invalid"
            reason = (
                tcp_capability_reason(tcp, self._platform)
                or tcp_settings_error(tcp)
                or self.network_advanced.tls_file_error
            )
            return tcp, reason
        return None, ""

    def _save_network_settings(self) -> None:
        if self._kind not in _NETWORK:
            return
        self._channel_issue = None
        if self._kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER):
            enabled = self.network_advanced.auto_reconnect.isChecked()
            if enabled != self.retry.enabled.isChecked():
                self.retry.load(replace(self.retry.value(), enabled=enabled))
        candidate, reason_key = self._network_candidate()
        if candidate is None:
            self._network_edit_error = True
            self._network_error_key = reason_key
            self._channel_error = self._ctx.t(reason_key)
            return
        self._network_edit_error = False
        self._network_error_key = reason_key
        self._channel_error = self._ctx.t(reason_key) if reason_key else ""
        if isinstance(candidate, UdpSettings):
            self._udp_settings = candidate
            self._udp_facade.save(candidate)
        else:
            self._tcp_settings = candidate
            self._tcp_facade.save(candidate)

    def _on_network_basic(self, _value: object = None) -> None:
        if self._loading_network or self._kind not in _NETWORK:
            return
        self._save_network_settings()
        self._sync()

    def _on_network_advanced(self) -> None:
        if self._loading_network or self._kind not in _NETWORK:
            return
        self._save_network_settings()
        self._sync()

    def _sync_network_fields(self, kind: ChannelKind | None) -> None:
        """Fill the host fields from a selected saved endpoint of a network list."""
        if self._applying or kind not in (ChannelKind.TCP_CLIENT, ChannelKind.UDP):
            return
        entry = self.current_entry()
        if entry is None or entry.info is None or not entry.present:
            return
        if entry.identity == self._filled_network_identity:
            return
        parsed = parse_endpoint(entry.info.open_target)
        if parsed is None:
            return
        host, port = parsed
        self._filled_network_identity = entry.identity
        self._loading_network = True
        try:
            if kind is ChannelKind.TCP_CLIENT:
                self.net_host.setText(host)
                self.net_port.setValue(max(1, port))
            elif not self.udp_reply.isChecked():
                self.udp_remote_host.setText(host)
                self.udp_remote_port.setValue(max(1, port))
        finally:
            self._loading_network = False
        self._save_network_settings()

    def _on_serial_basic(self, _value: object = None) -> None:
        if self._applying:
            return
        self._save_serial_settings()
        self._sync()

    def _on_serial_advanced(self) -> None:
        self._save_serial_settings()
        self._sync()

    def _save_serial_port(self) -> None:
        if self._kind is not ChannelKind.SERIAL:
            return
        self._serial_settings = replace(self._serial_settings, port=self._serial_port())
        self._serial_facade.save(self._serial_settings)

    def _serial_port(self) -> str:
        entry = self.current_entry()
        if entry is not None and entry.info is not None:
            return entry.info.open_target
        return self._serial_settings.port

    def _save_serial_settings(self) -> None:
        text = self.baud.currentText().strip()
        if not text.isascii() or not text.isdigit():
            self._serial_edit_error = True
            self._channel_error = self._ctx.t("serial.error.custom_baud")
            return
        try:
            candidate = replace(
                self._serial_settings,
                port=self._serial_port(),
                baudrate=int(text),
                data_bits=int(self.data_bits.currentData()),
                parity=str(self.parity.currentData()),
                stop_bits=str(self.stop_bits.currentData()),
                flow_control=str(self.flow.currentData()),
            )
            candidate = self.advanced.apply(candidate)
        except ValueError:
            self._serial_edit_error = True
            self._channel_error = self._ctx.t("serial.error.custom_baud")
            return
        self._serial_edit_error = False
        self._serial_settings = candidate
        self._serial_facade.save(candidate)
        reason = serial_capability_reason(candidate, self._platform)
        self._channel_error = self._ctx.t(reason) if reason else ""

    def _on_line_control(self, op: object) -> None:
        if self.channel is None or not isinstance(op, ControlOp):
            return
        try:
            self.channel.control(op)
        except SessionStateError as exc:
            self._channel_error = self._ctx.t(exc.message_key)
            self._sync_connection_state()

    def _on_channel_event(self, event: object) -> None:
        if isinstance(event, ChannelError):
            self._channel_issue = event
            self._channel_error = self._ctx.t(event.code, **dict(event.args))
        elif isinstance(event, LineStatesChanged):
            self.advanced.set_line_states(event.states)
        elif isinstance(event, TlsNegotiatedChanged):
            self.network_advanced.set_negotiated(event.negotiated)
        elif isinstance(event, StateChanged) and event.state is ChannelState.OPEN:
            self.advanced.set_manual_levels(
                self._serial_settings.initial_dtr, self._serial_settings.initial_rts
            )
            if self._password_published:
                self.network_advanced.clear_password()
                self._password_published = False
            self._channel_issue = None
            self._channel_error = ""
        elif isinstance(event, StateChanged):
            self.network_advanced.set_negotiated(None)
        if self.kind is ChannelKind.ETHERNET and isinstance(event, (ChannelError, StateChanged)):
            self._sync()
        else:
            self._sync_connection_state()

    def shutdown(self) -> None:
        pump, self._pump = self._pump, None
        if pump is not None:
            pump.shutdown()
        if self.channel is not None:
            session_id = self.channel.session_id
            if self._ctx.channel_kinds:
                self._ctx.channel_kinds.forget(session_id)
            if self._ctx.tls_passwords:
                self._ctx.tls_passwords.clear(session_id)

    def _show_manual_path(self) -> None:
        self.device_combo.setCurrentIndex(self.device_combo.findData(self._selected))
        self.endpoint.setFocus()
        self.endpoint.selectAll()

    def _show_all_usb(self) -> None:
        self.device_combo.setCurrentIndex(self.device_combo.findData(self._selected))
        self._bridge.refresh()
        self._scan_message = self._ctx.t("connection.usb_all_shown")
        self._sync()

    def _on_endpoint(self) -> None:
        kind = self._kind
        try:
            if kind == ChannelKind.SERIAL:
                path = clean_text(self.endpoint.text())
                if not path:
                    return
                key = DeviceKey("path", path)
            elif kind in (ChannelKind.TCP_CLIENT, ChannelKind.UDP):
                parsed = parse_endpoint(self.endpoint.text())
                if parsed is None:
                    raise ValueError("bad endpoint")
                host, port = parsed
                key = endpoint_key(host, port)
            else:
                return
            assert kind is not None
            self._history.add(kind, key)
        except ValueError:
            self.alias_error.setText(self._ctx.t("connection.invalid_endpoint"))
            self.alias_error.show()
            return
        self.alias_error.hide()
        self.endpoint.clear()
        self._apply_scan(self._bridge.last(kind) or ScanResult(kind))
        self._profile_device = None
        self._selected = f"{key.tier}:{key.value}"
        self._save_serial_port()
        self._sync()

    def _on_wait(self) -> None:
        entry = self.current_entry()
        if entry is None or entry.present or not entry.alias:
            return
        identity = self._waiting_identity(entry)
        waiting = self._ctx.settings.get(WAITING_DEVICES)
        if identity not in waiting:
            self._ctx.settings.set(WAITING_DEVICES, (*waiting, identity))
        self._sync_about()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        combo = self.device_combo
        if (
            watched in (combo, combo.view(), combo.view().viewport())
            and isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_F2
            and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
        ):
            event.accept()
            if event.type() == QEvent.Type.KeyPress:
                if combo.view().isVisible():
                    data = combo.itemData(combo.view().currentIndex().row())
                    if isinstance(data, str) and data not in (_CUSTOM_PATH, _USB_ALL, ""):
                        self._select_row(data)
                    combo.hidePopup()
                self.start_rename()
            return True
        return super().eventFilter(watched, event)

    def _on_result(self, scan: object) -> None:
        if isinstance(scan, ScanResult):
            kinds = [scan.kind]
            if scan.kind == ChannelKind.ETHERNET:
                kinds.extend(kind for kind in _LOCAL_NETWORK if kind in self._models)
            for kind in kinds:
                last = self._bridge.last(kind)
                if kind in self._models and last is not None:
                    self._apply_scan(last)
            if scan.kind == self._kind:
                if scan.kind in _DEVICES and not scan.errors:
                    self._check_open_device()
                self._scan_message = ""
                self._sync()
            self._fill_types()

    def _check_open_device(self) -> None:
        if self.channel is None or self.channel.state is not ChannelState.OPEN:
            return
        book = self._ctx.channel_kinds
        snapshot = book.device(self.channel.session_id) if book else None
        if snapshot is None:
            return
        draft, info = snapshot
        if draft.kind != self.kind:
            return
        row = (
            self._models[draft.kind].resolve(draft.device) if draft.device else self.current_entry()
        )
        location = book.usb_location(self.channel.session_id) if book else None
        if (
            not row
            or not row.info
            or not self._same_device(info, row.info)
            or (location and location.observe(row.info) is None)
        ):
            self.channel.device_lost(
                "ethernet.error.missing"
                if draft.kind is ChannelKind.ETHERNET
                else "usb.error.missing"
            )

    def _match_selection(self, row: DeviceEntry | None) -> DeviceInfo | UsbLocation | None:
        selected = self._selection
        if not row or not row.info:
            return selected
        if isinstance(selected, UsbLocation):
            return selected if selected.observe(row.info) else None
        if selected is None:
            return UsbLocation.for_device(row.info, self._profile_device) or row.info
        return match_usb_device(selected, row.info, self._profile_device)

    def _apply_usb_scan(self, model: DeviceListModel) -> None:
        # Keep a stable tier across absence. A transient row must remain continuously present.
        key = self._profile_device
        transient = not key or key.tier == "path"
        row = model.resolve(key) if key else model.find(self._selected)
        confirmed = self._match_selection(row)
        if (
            row
            and (not transient or (row.present and self._selected_info is not None))
            and (row.info is None or confirmed is not None)
        ):
            self._selected = row.identity
            self._selection = confirmed
        else:
            self._selected = ""
            if transient:
                self._profile_device = None
                self._selection = None

    def _apply_scan(self, scan: ScanResult) -> None:
        previous = self.current_entry()
        target = previous.info.open_target if previous is not None and previous.info else ""
        if scan.kind in _LOCAL_NETWORK:
            scan = merge_interface_identities(scan, self._bridge.last(ChannelKind.ETHERNET))
        if scan.kind in _HISTORY_KINDS:
            targets = self._saved_targets.get(scan.kind, ())
            scan = merge_history(scan, (*targets, *self._history.keys(scan.kind)))
        book = self._bridge.aliases
        if book is None:
            from protobench_ui.application.devices.aliases import AliasRegistry

            registry = AliasRegistry()
        else:
            registry = book.registry
        model = self._models[scan.kind]
        if (
            scan.errors
            and scan.kind in _DEVICES
            and self.channel
            and self.channel.state == ChannelState.OPEN
        ):
            model.report_errors(scan.errors)
            return
        model.update(scan, registry, int(self._clock()))
        if scan.kind == self.kind and scan.kind in _USB:
            self._apply_usb_scan(model)
        elif scan.kind == self.kind == ChannelKind.ETHERNET and self._profile_device:
            # The draft retains the requested key, independently of row identity.
            row = model.resolve(self._profile_device)
            if row and self._same_device(self._selected_info, row.info):
                self._selected = row.identity
                if self._selected_info is None:
                    self._selection = row.info
            else:
                self._selected = ""
        if (
            scan.kind == self.kind
            and target
            and scan.kind not in _DEVICES
            and model.find(self._selected) is None
        ):
            for entry in model.entries:
                if entry.info is not None and entry.info.open_target == target:
                    self._selected = entry.identity
                    break

    def _rebuild_from_registry(self) -> None:
        for kind in list(self._models):
            last = self._bridge.last(kind)
            if last is not None:
                self._apply_scan(last)
        self._sync()

    # ----- rename (UX108) -------------------------------------------------------------------
    def start_rename(self) -> None:
        """Edit the alias of the selected device in place."""
        entry = self.current_entry()
        if entry is None or not entry.can_rename or self._bridge.aliases is None:
            return
        self._renaming = True
        self._rename_target = entry
        self.alias_edit.setText(entry.alias)
        self.alias_edit.show()
        self.alias_edit.selectAll()
        self.alias_edit.setFocus()
        self.alias_error.hide()

    def finish_rename(self) -> None:
        """Apply the typed alias; empty text removes it."""
        entry = self._rename_target
        book = self._bridge.aliases
        if entry is None or entry.key is None or book is None or entry.fingerprint is None:
            self.cancel_rename()
            return
        self._selected = entry.identity
        try:
            if self._push is None:
                book.rename(
                    entry.kind,
                    entry.key,
                    self.alias_edit.text(),
                    entry.fingerprint,
                    int(self._clock()),
                )
            else:
                command = book.rename_command(
                    entry.kind,
                    entry.key,
                    self.alias_edit.text(),
                    entry.fingerprint,
                    int(self._clock()),
                )
                if command is not None:
                    command.validate(True)
                    self._push(command)
        except AliasError as exc:
            self.alias_error.setText(self._ctx.t(exc.message_id))
            self.alias_error.show()
            return
        self.cancel_rename()
        self._save_aliases()

    def cancel_rename(self) -> None:
        """Close the in-place editor."""
        self._renaming = False
        self._rename_target = None
        self.alias_edit.hide()
        self.alias_error.hide()

    def forget(self) -> None:
        """Forget the alias of an absent device (UX103)."""
        entry = self.current_entry()
        book = self._bridge.aliases
        if entry is not None and entry.key is not None and book is not None and entry.alias:
            try:
                if self._push is None:
                    book.forget(entry.kind, entry.key)
                else:
                    command = book.forget_command(entry.kind, entry.key)
                    if command is not None:
                        command.validate(True)
                        self._push(command)
            except AliasError as exc:
                self.alias_error.setText(self._ctx.t(exc.message_id))
                self.alias_error.show()
                return
            waiting = self._ctx.settings.get(WAITING_DEVICES)
            identity = self._waiting_identity(entry)
            if identity in waiting:
                self._ctx.settings.set(
                    WAITING_DEVICES, tuple(item for item in waiting if item != identity)
                )
            self._save_aliases()

    def _save_aliases(self) -> None:
        found = self._ctx.settings.sync()
        if found is None:
            if not self._renaming:
                self.alias_error.hide()
            return
        self.alias_error.setText(self._ctx.issue_text(found))
        self.alias_error.show()
        self.status_requested.emit(found)

    @staticmethod
    def _waiting_identity(entry: DeviceEntry) -> str:
        return f"{entry.kind.value}:{entry.identity}"

    # ----- presentation -----------------------------------------------------------------------
    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self.retry.retranslate()
        self.profile_button.setIcon(self._ctx.icons.icon("conn-profile"))
        self.profile_button.setText(t("action.session_profiles"))
        self.reconnect_button.setIcon(self._ctx.icons.icon("reconnect"))
        self.reconnect_button.setText(t("action.session_reconnect"))
        self._workspace_texts()
        self.type_combo.setToolTip(t("connection.type"))
        self.device_combo.setPlaceholderText(t("connection.device"))
        self.type_combo.setAccessibleName(t("connection.type"))
        self.device_combo.setAccessibleName(t("connection.device"))
        self.refresh_button.setIcon(self._ctx.icons.icon("discover"))
        self.refresh_button.setToolTip(t("connection.refresh"))
        self.refresh_button.setAccessibleName(t("connection.refresh"))
        self.canonical.setText(t("connection.canonical"))
        self.canonical.setToolTip(t("connection.canonical_hint"))
        self.endpoint.setPlaceholderText(t("connection.endpoint_placeholder"))
        self.endpoint.setAccessibleName(t("connection.endpoint"))
        self.about_toggle.setAccessibleName(t("connection.about"))
        self.about_toggle.setToolTip(t("connection.about"))
        self.reset_button.setText(t("common.reset_defaults"))
        self.reset_button.setToolTip(t("connection.reset_defaults_tip"))
        self.alias_edit.setPlaceholderText(t("connection.alias_placeholder"))
        self.rename_button.setText(t("connection.rename"))
        self.wait_button.setText(t("connection.wait"))
        self.forget_button.setText(t("connection.forget"))
        self.details_button.setText(t("connection.details"))
        self.device_settings.setText(t("connection.basic"))
        self.basic.setAccessibleName(t("connection.basic"))
        self._none_page.setText(t("connection.basic_none"))
        labels = (
            "serial.baud",
            "serial.data_bits",
            "serial.parity",
            "serial.stop_bits",
            "serial.flow",
        )
        for row, key in enumerate(labels):
            self._serial_labels[row].setText(t(f"connection.{key}"))
        for i, item in enumerate(_PARITY):
            self.parity.setItemText(i, t(f"connection.parity.{item}"))
        for i, item in enumerate(_FLOW):
            self.flow.setItemText(i, t(f"connection.flow.{item}"))
        self._net_host_label.setText(t("connection.network.remote_host"))
        self._net_port_label.setText(t("connection.port"))
        self.net_host.setPlaceholderText(t("connection.network.host_placeholder"))
        self.net_host.setAccessibleName(t("connection.network.remote_host"))
        self.net_port.setAccessibleName(t("connection.port"))
        self._udp_bind_host_label.setText(t("connection.network.bind_host"))
        self._udp_bind_port_label.setText(t("connection.network.bind_port"))
        self._udp_remote_host_label.setText(t("connection.network.remote_host"))
        self._udp_remote_port_label.setText(t("connection.network.remote_port"))
        self.udp_bind_host.setPlaceholderText(t("connection.network.bind_host_placeholder"))
        self.udp_bind_host.setAccessibleName(t("connection.network.bind_host"))
        self.udp_bind_port.setAccessibleName(t("connection.network.bind_port"))
        self.udp_remote_host.setPlaceholderText(t("connection.network.host_placeholder"))
        self.udp_remote_host.setAccessibleName(t("connection.network.remote_host"))
        self.udp_remote_port.setAccessibleName(t("connection.network.remote_port"))
        self.udp_reply.setText(t("connection.network.reply_to_last_sender"))
        if self._channel_issue is not None:
            self._channel_error = t(self._channel_issue.code, **dict(self._channel_issue.args))
        elif self._serial_edit_error:
            self._channel_error = t("serial.error.custom_baud")
        elif self._network_error_key:
            self._channel_error = t(self._network_error_key)
        self.more_button.setText(t("connection.more"))
        self.more_hint.setText(t("connection.more_hint"))
        self.connect_button.setText(t("connection.connect"))
        self.connect_reason.setText(t("connection.connect_reason"))
        self.advanced.retranslate()
        self.network_advanced.retranslate()
        self.usb.retranslate()
        self.hid.retranslate()
        self.ethernet.retranslate()
        self._sync_serial_capabilities()
        self.canonical.blockSignals(True)
        self.canonical.setChecked(self._ctx.settings.get(CANONICAL_VIEW))
        self.canonical.blockSignals(False)
        self._fill_types()
        self._sync()

    def _layout_serial(self, wide: bool) -> None:
        grid = self.serial_form
        for i, (label, editor) in enumerate(
            zip(self._serial_labels, self._serial_fields, strict=True)
        ):
            label.setBuddy(editor)
            if wide:
                row, col = divmod(i, 2)
                grid.addWidget(label, row * 2, col)
                grid.addWidget(editor, row * 2 + 1, col)
            else:
                grid.addWidget(label, i, 0)
                grid.addWidget(editor, i, 1)
        grid.addWidget(self.stop_bits_reason, 6, 0, 1, 2)
        grid.setColumnStretch(0, int(wide))
        grid.setColumnStretch(1, 1)

    def _sync_serial_capabilities(self) -> None:
        capabilities = capabilities_for(self._platform, self._serial_port())
        self.advanced.set_capabilities(capabilities, self._platform)
        model = self.stop_bits.model()
        if isinstance(model, QStandardItemModel):
            model.item(1).setEnabled(capabilities.stop_bits_15.supported)
        self.stop_bits_reason.setText(
            self._ctx.t(capabilities.stop_bits_15.reason_key)
            if not capabilities.stop_bits_15.supported
            else ""
        )
        self.stop_bits_reason.setVisible(
            self._kind is ChannelKind.SERIAL and not capabilities.stop_bits_15.supported
        )

    def _sync_connection_state(self) -> None:
        state = self.channel.state if self.channel is not None else ChannelState.CLOSED
        supported = self._kind in (ChannelKind.SERIAL, *_NETWORK, *_DEVICES)
        self.retry.setVisible(supported)
        self._retry_group.setVisible(supported)
        self.reset_button.setVisible(supported)
        self.reset_button.setEnabled(self._can_reset())
        self.retry.setEnabled(state in (ChannelState.CLOSED, ChannelState.FAILED))
        self.reconnect_button.setVisible(state == ChannelState.OPEN)
        if not self._applying:
            self._sync_profile()
        previous_state = self.connection_state.text()
        self.connection_state.setText(self._ctx.t(f"channel.state.{state.value}"))
        connected = state in (ChannelState.OPENING, ChannelState.OPEN, ChannelState.RECONNECTING)
        self.connect_button.setText(
            self._ctx.t("connection.disconnect" if connected else "connection.connect")
        )
        self.advanced.set_connected(state is ChannelState.OPEN)
        self.network_advanced.set_connected(state is ChannelState.OPEN)
        self.type_combo.setEnabled(not connected)
        self._channel_bar.synchronize(self.kind, not connected)
        self.usb.setEnabled(not connected)
        self.hid.setEnabled(not connected)
        request = self._device_editor().request_key() if self.kind in _USB else ""
        self.usb_request.setVisible(bool(request))
        if request:
            self.usb_request.setText(self._ctx.t(request))
            self.usb_request.setEnabled(
                state is ChannelState.OPEN and bool(self.channel and self.channel.manual_allowed)
            )
        self.ethernet.setEnabled(not connected)
        self.basic.setEnabled(not connected and self._kind is not None)
        self.endpoint.setEnabled(not connected)
        if connected:
            self.device_combo.setEnabled(False)
        else:
            self._sync_combo_selection()
        if self._channel_error:
            self.connect_reason.setText(self._channel_error)
            self.connect_reason.setToolTip(self._channel_error)
        elif connected or self.connect_reason.text() == previous_state:
            self.connect_reason.setText(self.connection_state.text())
        self.connect_reason.setVisible(self._show_connect_reason())
        self.connect_button.setToolTip(self.connect_reason.text() or self.connection_state.text())

    def _show_connect_reason(self) -> bool:
        message = self.connect_reason.text()
        if self.kind is None or message == self.connection_state.text():
            return False
        # The selector already explains an empty list. Preserve actual errors.
        if self.kind in _DEVICES and not self.entries():
            return message not in (self._ctx.t("usb.choose"), self._ctx.t("ethernet.choose"))
        return True

    def _fill_types(self) -> None:
        t = self._ctx.t
        self.type_combo.setItemText(0, t("connection.type_none"))
        for i, kind in enumerate(KIND_ORDER, start=1):
            name = t(f"connection.kind.{kind.value}")
            last = self._bridge.last(kind)
            if last is not None:
                count = self._type_device_count(kind, last)
                name = t("connection.kind_count", name=name, count=count)
            self.type_combo.setItemText(i, name)

    @staticmethod
    def _type_device_count(kind: ChannelKind, scan: ScanResult) -> int:
        if kind not in _LOCAL_NETWORK:
            return len(scan.devices)
        interfaces = {
            info.prop("if_name")
            for info in scan.devices
            if info.open_target not in _WILDCARDS and info.prop("if_name") != "any"
        }
        return len(interfaces)

    def _fill_devices(self) -> None:
        rows = self._device_rows()
        if rows == self._fill_signature:
            if not self.device_combo.view().isVisible():
                self._sync_combo_selection()
            self._sync_found_count()
            return
        if self.device_combo.view().isVisible():
            self._pending_fill = True
            return
        self._pending_fill = False
        self.device_combo.blockSignals(True)
        self._device_model.set_rows(rows)
        self.device_combo.blockSignals(False)
        self._fill_signature = rows
        self._sync_combo_selection()
        self._sync_found_count()

    def _device_rows(self) -> tuple[tuple[str, str, str, bool, bool], ...]:
        t = self._ctx.t
        canonical = self.canonical.isChecked()
        entries = self.entries()
        rows: list[tuple[str, str, str, bool, bool]] = []
        for present in (True, False):
            group = [entry for entry in entries if entry.present is present]
            if not group:
                continue
            if not present:
                rows.append(("", t("connection.absent_group"), "", False, True))
            for entry in group:
                main, second = entry_lines(self._ctx, entry, canonical)
                rows.append((entry.identity, main, second, True, present))
        if not entries:
            rows.append(("", t("connection.no_devices"), "", False, True))
        if self._kind == ChannelKind.SERIAL:
            rows.append((_CUSTOM_PATH, t("connection.custom_path"), "", True, True))
        elif self._kind == ChannelKind.USB:
            rows.append((_USB_ALL, t("connection.usb_all"), "", True, True))
        return tuple(rows)

    def _sync_combo_selection(self) -> None:
        combo = self.device_combo
        entries = self.entries()
        found = combo.findData(self._selected) if self._selected else -1
        if found < 0 and not self._selected and entries and self._kind not in _DEVICES:
            # Listing saved addresses must not replace a manually edited draft.
            if self._kind is None or entries[0].key not in self._saved_targets.get(self._kind, ()):
                self._selected = entries[0].identity
                found = combo.findData(self._selected)
        if found < 0 and (self._selected or entries):
            combo.setCurrentIndex(-1)
        else:
            combo.setCurrentIndex(max(0, found))
        has_footer = self._kind in (ChannelKind.SERIAL, ChannelKind.USB)
        active = self.channel is not None and self.channel.state in (
            ChannelState.OPENING,
            ChannelState.OPEN,
            ChannelState.RECONNECTING,
        )
        combo.setEnabled(not active and self._kind is not None and bool(entries or has_footer))

    def _sync_found_count(self) -> None:
        if self._kind is None:
            self.found_count.clear()
            return
        count = sum(
            entry.present and entry.info is not None and entry.info.open_target not in _WILDCARDS
            for entry in self.entries()
        )
        self.found_count.setText(self._ctx.translator.tn("connection.found_count", count))
        last = self._bridge.last(self._kind)
        # The type selector already contains the discovery count.
        self.found_count.setVisible(
            last is None or count != self._type_device_count(self._kind, last)
        )

    def _on_popup_hidden(self) -> None:
        if self._pending_fill:
            self._fill_devices()

    def _sync(self) -> None:
        t = self._ctx.t
        kind = self._kind
        no_type = kind is None
        reason = t("connection.choose_type")
        self.canonical.setVisible(bool(self.entries()))
        self.endpoint.setVisible(kind in _HISTORY_KINDS)
        self.endpoint.setPlaceholderText(
            t(
                "connection.path_placeholder"
                if kind == ChannelKind.SERIAL
                else "connection.endpoint_placeholder"
            )
        )
        page = 1 if kind == ChannelKind.SERIAL else 2 if kind in _NETWORK else 0
        self.basic.setCurrentIndex(page)
        self.basic.setVisible(page != 0)
        self._serial_page.setVisible(kind is ChannelKind.SERIAL)
        self._sync_device_settings()
        self.more_button.setVisible(page != 0)
        self.more_hint.setVisible(self.more_button.isChecked() and page != 0)
        self._tcp_page.setVisible(kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER))
        self._udp_page.setVisible(kind is ChannelKind.UDP)
        self._net_host_label.setText(
            t(
                "connection.network.remote_host"
                if kind is ChannelKind.TCP_CLIENT
                else "connection.network.bind_host"
            )
        )
        network = kind in _NETWORK
        active = self.channel is not None and self.channel.state in (
            ChannelState.OPENING,
            ChannelState.OPEN,
            ChannelState.RECONNECTING,
        )
        self.basic.setEnabled(not no_type and not active)
        self.more_button.setEnabled(not no_type)
        expanded = self.more_button.isChecked()
        self.advanced.setVisible(expanded and kind is ChannelKind.SERIAL)
        self.network_advanced.setVisible(expanded and network)
        self.refresh_button.setEnabled(not no_type)
        self.canonical.setEnabled(not no_type)
        self._about.setEnabled(not no_type)
        self.device_combo.setToolTip(reason if no_type else "")
        self.refresh_button.setToolTip(reason if no_type else t("connection.refresh"))
        self.canonical.setToolTip(reason if no_type else t("connection.canonical_hint"))
        self.basic.setToolTip(reason if no_type else "")
        self.more_button.setToolTip(reason if no_type else "")
        self._about.setToolTip(reason if no_type else "")
        if not no_type:
            self._fill_devices()
        entry = self.current_entry()
        if network:
            self._sync_network_fields(kind)
            entry = self.current_entry()
        state = self.channel.state if self.channel is not None else ChannelState.CLOSED
        active = state in (ChannelState.OPENING, ChannelState.OPEN, ChannelState.RECONNECTING)
        serial = kind is ChannelKind.SERIAL
        can_open, capability_reason, network_reason = self._availability(kind, entry, state)
        self.connect_button.setEnabled(active or can_open)
        connect_reason = self._connect_reason_text(
            no_type=no_type,
            kind=kind,
            entry=entry,
            serial=serial,
            network=network,
            state=state,
            capability_reason=capability_reason,
            network_reason=network_reason,
        )
        self.connect_button.setToolTip(connect_reason)
        self.connect_reason.setText(connect_reason)
        self.connect_reason.setToolTip(connect_reason)
        self._sync_serial_capabilities()
        self._sync_connection_state()
        if no_type:
            self.device_combo.setEnabled(False)
            self.device_combo.setCurrentIndex(-1)
            self.found_count.clear()
            self.found_count.hide()
            self.scan_state.setText(reason)
            self.scan_state.show()
            self._sync_about()
            return
        assert kind is not None
        model = self._models.get(kind)
        if self._scan_message:
            self.scan_state.setText(self._scan_message)
        elif model is not None and model.errors:
            self.scan_state.setText("\n".join(t(e) for e in model.errors))
        elif not self._bridge.available:
            self.scan_state.setText(t("connection.no_discovery"))
        elif self._bridge.last(kind) is None:
            self.scan_state.setText(t("connection.scanning"))
        else:
            self.scan_state.setText(t("connection.auto_refresh"))
        routine = self.scan_state.text() == t("connection.auto_refresh")
        self.scan_state.setVisible(not routine)
        if routine:
            self.refresh_button.setToolTip(t("connection.refresh") + "\n" + self.scan_state.text())
        self._sync_about()
        self._connect_returning_device()

    def _availability(
        self, kind: ChannelKind | None, entry: DeviceEntry | None, state: ChannelState
    ) -> tuple[bool, str, str]:
        t = self._ctx.t
        network = kind in _NETWORK
        serial = kind is ChannelKind.SERIAL
        capability_reason = ""
        if serial:
            candidate = replace(self._serial_settings, port=self._serial_port())
            reason_key = serial_capability_reason(candidate, self._platform)
            capability_reason = self._ctx.t(reason_key) if reason_key else ""
            if capability_reason:
                self._channel_error = capability_reason
            elif state is not ChannelState.FAILED and not self._serial_edit_error:
                self._channel_error = ""
        network_reason = self._network_reason(state) if network else ""
        can_open = (
            serial
            and self.channel is not None
            and entry is not None
            and entry.present
            and entry.info is not None
            and not capability_reason
            and not self._serial_edit_error
        ) or (
            network
            and self.channel is not None
            and not network_reason
            and not self._network_edit_error
        )
        if kind in _DEVICES:
            reason_key = self._device_reason()
            capability_reason = t(reason_key) if reason_key else ""
            if self._channel_issue is None:
                self._channel_error = ""
            if kind is ChannelKind.ETHERNET:
                self.ethernet.diagnostic(
                    reason_key or (self._channel_issue.code if self._channel_issue else "")
                )
            can_open = self.channel is not None and not capability_reason
        return can_open, capability_reason, network_reason

    def _network_reason(self, state: ChannelState) -> str:
        """Validate the network form for the current state and update the shown reason."""
        _candidate, reason_key = self._network_candidate()
        reason = self._ctx.t(reason_key) if reason_key else ""
        if reason:
            self._network_error_key = reason_key
            self._channel_error = reason
        elif self._channel_issue is not None:
            self._channel_error = self._ctx.t(
                self._channel_issue.code, **dict(self._channel_issue.args)
            )
        elif state is not ChannelState.FAILED and not self._network_edit_error:
            self._network_error_key = ""
            self._channel_error = ""
        return reason

    def _connect_reason_text(
        self,
        *,
        no_type: bool,
        kind: ChannelKind | None,
        entry: DeviceEntry | None,
        serial: bool,
        network: bool,
        state: ChannelState,
        capability_reason: str,
        network_reason: str,
    ) -> str:
        t = self._ctx.t
        if no_type:
            return t("connection.choose_type")
        if kind not in _NETWORK and entry is not None and not entry.present:
            return t("connection.absent_reason")
        if capability_reason:
            return capability_reason
        if network_reason:
            return network_reason
        if self._channel_error:
            return self._channel_error
        if serial or network or kind in _DEVICES:
            return t(f"channel.state.{state.value}")
        return t("connection.connect_reason")

    def _about_text(self, label: QLabel, text: str) -> None:
        # Word wrapping cannot break a continuous path or descriptor. Keep
        # the original available in the tooltip and the full details view.
        compact = text
        if self.kind in _DEVICES:
            compact = re.sub(r"(\S{8})\S{6,}(\S{8})", r"\1...\2", text)
        label.setText(compact)
        label.setToolTip(f"<qt>{html.escape(text)}</qt>" if compact != text else "")

    def _sync_about(self) -> None:
        t = self._ctx.t
        entry = self.current_entry()
        self._about.setVisible(entry is not None)
        if entry is None:
            reason = "connection.choose_type" if self._kind is None else "connection.no_devices"
            if self._kind is ChannelKind.ETHERNET and self.entries():
                reason = "ethernet.error.missing" if self._profile_device else "ethernet.choose"
            elif self.kind in _USB and self.entries():
                reason = "usb.error.missing" if self._profile_device else "usb.choose"
            self._about_text(self.about_name, t(reason))
            for label in (self.about_second, self.about_key, self.about_fields, self.about_warning):
                self._about_text(label, "")
            self.rename_button.setEnabled(False)
            self.details_button.setEnabled(False)
            self.wait_button.hide()
            self.forget_button.hide()
            return
        main, second = entry_lines(self._ctx, entry, self.canonical.isChecked())
        self._about_text(self.about_name, main)
        self._about_text(self.about_second, second)
        self.about_second.setVisible(bool(second))
        self._about_text(
            self.about_key, t("connection.identified_by", key=key_text(self._ctx, entry))
        )
        self._about_text(self.about_fields, "\n".join(self._compact_fields(entry)))
        self.about_fields.setVisible(bool(self.about_fields.text()))
        warnings = list(entry.info.warnings) if entry.info is not None else []
        waiting = self._waiting_identity(entry) in self._ctx.settings.get(WAITING_DEVICES)
        if not entry.present:
            warnings.append("connection.absent_reason")
        if waiting:
            warnings.append("connection.waiting")
        self.about_warning.setText("\n".join(t(w) for w in warnings))
        self.about_warning.setVisible(bool(warnings))
        can = entry.can_rename and self._bridge.aliases is not None
        self.rename_button.setEnabled(can)
        self.rename_button.setToolTip("" if can else key_text(self._ctx, entry))
        self.details_button.setEnabled(True)
        self.forget_button.setVisible(bool(entry.alias) and not entry.present)
        self.wait_button.setVisible(
            bool(entry.alias) and not entry.present and self.kind not in _DEVICES
        )
        self.wait_button.setEnabled(not waiting)
        self.wait_button.setToolTip(t("connection.waiting") if waiting else "")

    def _compact_fields(self, entry: DeviceEntry) -> tuple[str, ...]:
        if entry.info is None:
            return ()
        t = self._ctx.t
        info = entry.info
        vid, pid = info.prop("vid"), info.prop("pid")
        rows = (
            ("device.prop.device", info.open_target),
            ("device.prop.vid_pid", f"{vid}:{pid}" if vid or pid else ""),
            ("device.prop.serial_number", info.prop("serial_number")),
            ("device.prop.manufacturer", info.prop("manufacturer")),
        )
        return tuple(f"{t(key)}: {value}" for key, value in rows if value)

    def _connect_returning_device(self) -> None:
        if self._applying or self.kind in _DEVICES:
            return
        entry = self.current_entry()
        if entry is None or not entry.present:
            return
        identity = self._waiting_identity(entry)
        waiting = self._ctx.settings.get(WAITING_DEVICES)
        if identity not in waiting:
            return
        self._ctx.settings.set(WAITING_DEVICES, tuple(item for item in waiting if item != identity))
        self._sync_about()
        self._on_connect()

    def showEvent(self, event: object) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)  # type: ignore[arg-type]
        self._bridge.want(id(self), self._kind)

    def hideEvent(self, event: object) -> None:  # noqa: N802 - Qt override
        super().hideEvent(event)  # type: ignore[arg-type]
        self._bridge.want(id(self), None)
