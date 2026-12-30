"""Advanced Serial settings with the approved collapsed groups and disabled reasons."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_transports.serial_settings import MAX_BUFFER_SIZE, MAX_TIMEOUT_MS, SerialSettings
from protobench_transports.serial_capabilities import SerialCapabilities
from protobench_engine.transport import ControlKind, ControlOp, LineStates
from protobench_ui.presentation.context import UiContext


@dataclass(slots=True)
class _Row:
    label_key: str
    label: QLabel
    widget: QWidget
    reason: QLabel | None
    field: str | None = None


@dataclass(slots=True)
class _Group:
    key: str
    button: QToolButton
    summary: QLabel
    content: QWidget
    rows: list[_Row]


class SerialAdvancedSettings(QWidget):
    """All product 3.1 settings beyond the basic baud/format/flow controls."""

    changed = Signal()
    control_requested = Signal(object)

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._platform = "win32"
        self._capabilities: SerialCapabilities | None = None
        self._connected = False
        self._loading = False
        self._groups: list[_Group] = []
        self.setObjectName("serial_advanced")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit(self)
        self.search.setObjectName("serial_setting_search")
        self.only_changed = QCheckBox(self)
        self.only_changed.setObjectName("serial_only_changed")
        outer.addWidget(self.search)
        outer.addWidget(self.only_changed)
        self._build_lines(outer)
        self._build_timeouts(outer)
        self._build_buffers(outer)
        self._build_rs485(outer)
        self._build_access(outer)
        self.search.textChanged.connect(self._refresh_filter)
        self.only_changed.toggled.connect(self._refresh_filter)
        self.retranslate()
        self.set_settings(SerialSettings())

    def _group(self, outer: QVBoxLayout, key: str) -> _Group:
        button = QToolButton(self)
        button.setCheckable(True)
        button.setArrowType(Qt.ArrowType.RightArrow)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        summary = QLabel(self)
        summary.setProperty("role", "muted")
        content = QWidget(self)
        content.hide()
        outer.addWidget(button)
        outer.addWidget(summary)
        outer.addWidget(content)
        group = _Group(key, button, summary, content, [])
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
    ) -> QLabel:
        label = QLabel(group.content)
        reason = QLabel(group.content)
        reason.setWordWrap(True)
        reason.setProperty("role", "muted")
        reason.hide()
        form.addRow(label, widget)
        form.addRow(reason)
        group.rows.append(_Row(label_key, label, widget, reason, field))
        return reason

    @staticmethod
    def _spin(parent: QWidget, minimum: int, maximum: int) -> QSpinBox:
        spin = QSpinBox(parent)
        spin.setRange(minimum, maximum)
        spin.setKeyboardTracking(False)
        return spin

    def _check(self, parent: QWidget) -> QCheckBox:
        check = QCheckBox(parent)
        check.toggled.connect(self._on_changed)
        return check

    def _numeric(self, parent: QWidget, minimum: int, maximum: int) -> QSpinBox:
        spin = self._spin(parent, minimum, maximum)
        spin.valueChanged.connect(self._on_changed)
        return spin

    def _build_lines(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "lines")
        form = self._form(group)
        self.initial_dtr = self._check(group.content)
        self.initial_rts = self._check(group.content)
        self._row(
            group, form, "connection.serial.initial_dtr", self.initial_dtr, field="initial_dtr"
        )
        self._row(
            group, form, "connection.serial.initial_rts", self.initial_rts, field="initial_rts"
        )
        self.dtr_button = QPushButton(group.content)
        self.rts_button = QPushButton(group.content)
        for button, kind in (
            (self.dtr_button, ControlKind.DTR),
            (self.rts_button, ControlKind.RTS),
        ):
            button.setCheckable(True)
            button.setChecked(True)
            button.toggled.connect(partial(self._emit_line, kind))
        manual = QHBoxLayout()
        manual.addWidget(self.dtr_button)
        manual.addWidget(self.rts_button)
        manual_host = QWidget(group.content)
        manual_host.setLayout(manual)
        self._row(group, form, "connection.serial.manual_lines", manual_host)
        self.cts_state = QLabel(group.content)
        self.dsr_state = QLabel(group.content)
        self.ri_state = QLabel(group.content)
        self.cd_state = QLabel(group.content)
        indicators = QHBoxLayout()
        for label in (self.cts_state, self.dsr_state, self.ri_state, self.cd_state):
            indicators.addWidget(label)
        indicator_host = QWidget(group.content)
        indicator_host.setLayout(indicators)
        self._row(group, form, "connection.serial.indicators", indicator_host)
        self.break_duration = self._numeric(group.content, 1, MAX_TIMEOUT_MS)
        self.break_duration.setObjectName("serial_break_duration")
        self.break_button = QPushButton(group.content)
        self.break_button.clicked.connect(self._request_break)
        break_row = QHBoxLayout()
        break_row.addWidget(self.break_duration)
        break_row.addWidget(self.break_button)
        break_host = QWidget(group.content)
        break_host.setLayout(break_row)
        self._row(
            group, form, "connection.serial.break_duration", break_host, field="break_duration_ms"
        )

    def _build_timeouts(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "timeouts")
        form = self._form(group)
        self.read_timeout = self._numeric(group.content, 0, MAX_TIMEOUT_MS)
        self.write_timeout = self._numeric(group.content, 1, MAX_TIMEOUT_MS)
        self.inter_byte_timeout = self._numeric(group.content, 0, MAX_TIMEOUT_MS)
        self._row(
            group,
            form,
            "connection.serial.read_timeout",
            self.read_timeout,
            field="read_timeout_ms",
        )
        self._row(
            group,
            form,
            "connection.serial.write_timeout",
            self.write_timeout,
            field="write_timeout_ms",
        )
        self.inter_byte_reason = self._row(
            group,
            form,
            "connection.serial.inter_byte_timeout",
            self.inter_byte_timeout,
            field="inter_byte_timeout_ms",
        )

    def _build_buffers(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "buffers")
        form = self._form(group)
        self.rx_buffer = self._numeric(group.content, 1, MAX_BUFFER_SIZE)
        self.tx_buffer = self._numeric(group.content, 1, MAX_BUFFER_SIZE)
        self.flush_on_open = self._check(group.content)
        self._row(
            group, form, "connection.serial.rx_buffer", self.rx_buffer, field="rx_buffer_size"
        )
        self._row(
            group, form, "connection.serial.tx_buffer", self.tx_buffer, field="tx_buffer_size"
        )
        self.buffer_reason = self._row(
            group,
            form,
            "connection.serial.flush_on_open",
            self.flush_on_open,
            field="flush_on_open",
        )

    def _build_rs485(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "rs485")
        form = self._form(group)
        self.rs485_enabled = self._check(group.content)
        self.rs485_rts_tx = self._check(group.content)
        self.rs485_rts_rx = self._check(group.content)
        self.rs485_delay_before_tx = self._numeric(group.content, 0, MAX_TIMEOUT_MS)
        self.rs485_delay_after_tx = self._numeric(group.content, 0, MAX_TIMEOUT_MS)
        self.rs485_loopback = self._check(group.content)
        self.rs485_reason = self._row(
            group,
            form,
            "connection.serial.rs485_enabled",
            self.rs485_enabled,
            field="rs485_enabled",
        )
        self._row(
            group,
            form,
            "connection.serial.rs485_rts_tx",
            self.rs485_rts_tx,
            field="rs485_rts_level_for_tx",
        )
        self._row(
            group,
            form,
            "connection.serial.rs485_rts_rx",
            self.rs485_rts_rx,
            field="rs485_rts_level_for_rx",
        )
        self.rs485_delay_reason = self._row(
            group,
            form,
            "connection.serial.rs485_delay_before_tx",
            self.rs485_delay_before_tx,
            field="rs485_delay_before_tx_ms",
        )
        self._row(
            group,
            form,
            "connection.serial.rs485_delay_after_tx",
            self.rs485_delay_after_tx,
            field="rs485_delay_after_tx_ms",
        )
        self.rs485_loopback_reason = self._row(
            group,
            form,
            "connection.serial.rs485_loopback",
            self.rs485_loopback,
            field="rs485_loopback",
        )

    def _build_access(self, outer: QVBoxLayout) -> None:
        group = self._group(outer, "access")
        form = self._form(group)
        self.exclusive = self._check(group.content)
        self.min_frame_gap = self._numeric(group.content, 0, MAX_TIMEOUT_MS)
        self.byte_delay = self._numeric(group.content, 0, MAX_TIMEOUT_MS)
        self.xon_byte = self._numeric(group.content, 0, 255)
        self.xoff_byte = self._numeric(group.content, 0, 255)
        self.exclusive_reason = self._row(
            group, form, "connection.serial.exclusive", self.exclusive, field="exclusive"
        )
        self._row(
            group,
            form,
            "connection.serial.min_frame_gap",
            self.min_frame_gap,
            field="min_frame_gap_ms",
        )
        self._row(
            group, form, "connection.serial.byte_delay", self.byte_delay, field="byte_delay_ms"
        )
        self.xon_reason = self._row(
            group, form, "connection.serial.xon_byte", self.xon_byte, field="xon_byte"
        )
        self._row(group, form, "connection.serial.xoff_byte", self.xoff_byte, field="xoff_byte")

    def set_settings(self, value: SerialSettings) -> None:
        self._loading = True
        try:
            self.initial_dtr.setChecked(value.initial_dtr)
            self.initial_rts.setChecked(value.initial_rts)
            self.dtr_button.setChecked(value.initial_dtr)
            self.rts_button.setChecked(value.initial_rts)
            self.read_timeout.setValue(value.read_timeout_ms)
            self.write_timeout.setValue(value.write_timeout_ms)
            self.inter_byte_timeout.setValue(value.inter_byte_timeout_ms or 0)
            self.rx_buffer.setValue(value.rx_buffer_size)
            self.tx_buffer.setValue(value.tx_buffer_size)
            self.flush_on_open.setChecked(value.flush_on_open)
            self.rs485_enabled.setChecked(value.rs485_enabled)
            self.rs485_rts_tx.setChecked(value.rs485_rts_level_for_tx)
            self.rs485_rts_rx.setChecked(value.rs485_rts_level_for_rx)
            self.rs485_delay_before_tx.setValue(value.rs485_delay_before_tx_ms)
            self.rs485_delay_after_tx.setValue(value.rs485_delay_after_tx_ms)
            self.rs485_loopback.setChecked(value.rs485_loopback)
            self.exclusive.setChecked(value.exclusive)
            self.min_frame_gap.setValue(value.min_frame_gap_ms)
            self.byte_delay.setValue(value.byte_delay_ms)
            self.xon_byte.setValue(value.xon_byte)
            self.xoff_byte.setValue(value.xoff_byte)
            self.break_duration.setValue(value.break_duration_ms)
        finally:
            self._loading = False
        self._refresh_filter()

    def set_manual_levels(self, dtr: bool, rts: bool) -> None:
        previous = self._loading
        self._loading = True
        try:
            self.dtr_button.setChecked(dtr)
            self.rts_button.setChecked(rts)
        finally:
            self._loading = previous

    def apply(self, value: SerialSettings) -> SerialSettings:
        return replace(
            value,
            initial_dtr=self.initial_dtr.isChecked(),
            initial_rts=self.initial_rts.isChecked(),
            read_timeout_ms=self.read_timeout.value(),
            write_timeout_ms=self.write_timeout.value(),
            inter_byte_timeout_ms=self.inter_byte_timeout.value() or None,
            rx_buffer_size=self.rx_buffer.value(),
            tx_buffer_size=self.tx_buffer.value(),
            flush_on_open=self.flush_on_open.isChecked(),
            rs485_enabled=self.rs485_enabled.isChecked(),
            rs485_rts_level_for_tx=self.rs485_rts_tx.isChecked(),
            rs485_rts_level_for_rx=self.rs485_rts_rx.isChecked(),
            rs485_delay_before_tx_ms=self.rs485_delay_before_tx.value(),
            rs485_delay_after_tx_ms=self.rs485_delay_after_tx.value(),
            rs485_loopback=self.rs485_loopback.isChecked(),
            exclusive=self.exclusive.isChecked(),
            min_frame_gap_ms=self.min_frame_gap.value(),
            byte_delay_ms=self.byte_delay.value(),
            xon_byte=self.xon_byte.value(),
            xoff_byte=self.xoff_byte.value(),
            break_duration_ms=self.break_duration.value(),
        )

    def set_capabilities(self, capabilities: SerialCapabilities, platform: str) -> None:
        self._capabilities = capabilities
        self._platform = platform
        for group in self._groups:
            for row in group.rows:
                if row.field is not None and row.field != "break_duration_ms":
                    row.widget.setEnabled(not self._connected)
        self.break_duration.setEnabled(not self._connected)
        editable = not self._connected
        self.inter_byte_timeout.setEnabled(editable and capabilities.inter_byte_timeout.supported)
        self._reason(self.inter_byte_reason, capabilities.inter_byte_timeout.reason_key)
        for buffer in (self.rx_buffer, self.tx_buffer):
            buffer.setEnabled(editable and capabilities.buffers.supported)
        self._reason(self.buffer_reason, capabilities.buffers.reason_key)
        self.exclusive.setEnabled(editable and capabilities.exclusive_false.supported)
        self._reason(self.exclusive_reason, capabilities.exclusive_false.reason_key)
        self.rs485_enabled.setEnabled(editable and capabilities.rs485.supported)
        self._reason(self.rs485_reason, capabilities.rs485.reason_key)
        for level in (self.rs485_rts_tx, self.rs485_rts_rx):
            level.setEnabled(editable and capabilities.rs485_rts_levels.supported)
        for delay in (self.rs485_delay_before_tx, self.rs485_delay_after_tx):
            delay.setEnabled(editable and capabilities.rs485_delays.supported)
        self.rs485_loopback.setEnabled(editable and capabilities.rs485_loopback.supported)
        reason = "serial.capability.rs485_windows" if platform == "win32" else ""
        self._reason(self.rs485_delay_reason, reason or capabilities.rs485_delays.reason_key)
        self._reason(self.rs485_loopback_reason, reason or capabilities.rs485_loopback.reason_key)
        for custom_byte in (self.xon_byte, self.xoff_byte):
            custom_byte.setEnabled(False)
        self._reason(self.xon_reason, capabilities.custom_xon_xoff.reason_key)
        self._refresh_filter()

    def _reason(self, label: QLabel, key: str) -> None:
        label.setProperty("reason_key", key)
        label.setText(self._ctx.t(key) if key else "")

    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        for widget in (self.dtr_button, self.rts_button, self.break_button):
            widget.setEnabled(connected)
        if self._capabilities is not None:
            self.set_capabilities(self._capabilities, self._platform)

    def set_line_states(self, states: LineStates) -> None:
        for label, value, name in (
            (self.cts_state, states.cts, "CTS"),
            (self.dsr_state, states.dsr, "DSR"),
            (self.ri_state, states.ri, "RI"),
            (self.cd_state, states.cd, "CD"),
        ):
            state = self._ctx.t(
                "connection.line_unknown"
                if value is None
                else "connection.line_on"
                if value
                else "connection.line_off"
            )
            label.setText(self._ctx.t("connection.line_state", name=name, state=state))

    def expand_all(self) -> None:
        for group in self._groups:
            group.button.setChecked(True)

    def rs485_group_title(self) -> str:
        return next(group.button.text() for group in self._groups if group.key == "rs485")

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
        self.dtr_button.setText(t("connection.serial.dtr"))
        self.rts_button.setText(t("connection.serial.rts"))
        self.break_button.setText(t("connection.serial.send_break"))
        self.inter_byte_timeout.setSpecialValueText(t("connection.disabled_value"))
        self.set_line_states(LineStates())
        self._refresh_filter()

    def _on_changed(self, _value: object = None) -> None:
        if not self._loading:
            self._refresh_filter()
            self.changed.emit()

    def _emit_line(self, kind: ControlKind, value: bool) -> None:
        if not self._loading:
            self.control_requested.emit(ControlOp(kind, value))

    def _request_break(self) -> None:
        self.control_requested.emit(
            ControlOp(ControlKind.BREAK, duration_ms=self.break_duration.value())
        )

    def _refresh_filter(self) -> None:
        if self._loading:
            return
        needle = self.search.text().strip().casefold()
        candidate = self.apply(SerialSettings())
        defaults = SerialSettings()
        only_changed = self.only_changed.isChecked()
        for group in self._groups:
            visible_rows = 0
            changed_count = 0
            for row in group.rows:
                changed = row.field is not None and getattr(candidate, row.field) != getattr(
                    defaults, row.field
                )
                changed_count += changed
                matches = not needle or needle in row.label.text().casefold()
                visible = matches and (not only_changed or changed)
                row.label.setVisible(visible)
                row.widget.setVisible(visible)
                if row.reason is not None:
                    key = row.reason.property("reason_key")
                    row.reason.setVisible(visible and isinstance(key, str) and bool(key))
                visible_rows += visible
            group.button.setVisible(visible_rows > 0)
            group.summary.setVisible(visible_rows > 0)
            group.summary.setText(
                self._ctx.t("connection.advanced.changed_count", count=changed_count)
            )
            group.content.setVisible(group.button.isChecked() and visible_rows > 0)
