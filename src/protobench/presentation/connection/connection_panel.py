"""The side "Connection" panel (spec 3.0, UX27-UX32, UX97-UX108).

Type first (empty in a new session, UX107), then the device drop-down of that type with a
refresh button and the "canonical view" check box, the short "about the device" frame under
it with rename and "all details", then the basic channel fields and "Connect". Device data
is real (discovery, A76-A85); connecting is not implemented in this skeleton.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench.application.devices.aliases import CANONICAL_VIEW, AliasError
from protobench.application.devices.device_list import DeviceEntry, DeviceListModel
from protobench.application.edits import Edit
from protobench.domain.devices import KIND_ORDER, ChannelKind, ScanResult
from protobench.presentation.connection.device_text import entry_lines, key_text
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.context import UiContext

BAUD_RATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)
_PARITY = ("none", "even", "odd", "mark", "space")
_STOP_BITS = ("1", "1.5", "2")
_FLOW = ("none", "rts_cts", "xon_xoff")
_NETWORK = (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER, ChannelKind.UDP)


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


class ConnectionPanel(QWidget):
    """One session's connection panel."""

    details_requested = Signal()
    selection_changed = Signal()

    def __init__(
        self,
        ctx: UiContext,
        bridge: DiscoveryBridge,
        on_not_implemented: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.time,
        parent: QWidget | None = None,
        push: Callable[[Edit], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._bridge = bridge
        self._push = push
        self._not_implemented = on_not_implemented
        self._clock = clock
        self._kind: ChannelKind | None = None
        self._models: dict[ChannelKind, DeviceListModel] = {}
        self._selected = ""
        self._renaming = False
        self.setObjectName("connection_panel")
        self._build()
        self._connect()
        self.retranslate()

    # ----- construction -------------------------------------------------------------------
    def _build(self) -> None:
        self._heading = QLabel(self)
        font = self._heading.font()
        font.setBold(True)
        self._heading.setFont(font)
        self.type_combo = TypeCombo(self)
        self.type_combo.setObjectName("connection_type")
        self._type_label = QLabel(self)
        self._device_label = QLabel(self)
        self.device_combo = QComboBox(self)
        self.device_combo.setObjectName("connection_device")
        self.device_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.device_combo.setMinimumContentsLength(12)
        self.refresh_button = QToolButton(self)
        self.refresh_button.setObjectName("connection_refresh")
        self.canonical = QCheckBox(self)
        self.canonical.setObjectName("connection_canonical")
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
        self._basic_label = QLabel(self)
        self._basic_label.setFont(font)
        self.basic = self._build_basic()
        self.more_button = QToolButton(self)
        self.more_button.setObjectName("connection_more")
        self.more_button.setCheckable(True)
        self.more_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_button.setArrowType(Qt.ArrowType.RightArrow)
        self.more_hint = QLabel(self)
        self.more_hint.setWordWrap(True)
        self.more_hint.setProperty("role", "muted")
        self.more_hint.hide()
        self.connect_button = QPushButton(self)
        self.connect_button.setObjectName("connection_connect")
        self.connect_reason = QLabel(self)
        self.connect_reason.setWordWrap(True)
        self.connect_reason.setProperty("role", "muted")
        inner = QWidget(self)
        layout = QVBoxLayout(inner)
        layout.addWidget(self._heading)
        layout.addWidget(self._type_label)
        layout.addWidget(self.type_combo)
        layout.addWidget(self._device_label)
        layout.addLayout(device_row)
        layout.addWidget(self.endpoint)
        layout.addWidget(self.canonical)
        layout.addWidget(self.scan_state)
        layout.addWidget(self._about)
        layout.addWidget(self._basic_label)
        layout.addWidget(self.basic)
        layout.addWidget(self.more_button)
        layout.addWidget(self.more_hint)
        layout.addStretch(1)
        layout.addWidget(self.connect_button)
        layout.addWidget(self.connect_reason)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self.type_combo.addItem("", None)
        for kind in KIND_ORDER:
            self.type_combo.addItem("", kind.value)

    def _build_about(self) -> QFrame:
        frame = QFrame(self)
        frame.setObjectName("connection_about")
        frame.setProperty("role", "card")
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        self._about_title = QLabel(frame)
        self.about_name = QLabel(frame)
        self.about_name.setObjectName("about_name")
        self.about_second = QLabel(frame)
        self.about_second.setProperty("role", "muted")
        self.about_key = QLabel(frame)
        self.about_key.setObjectName("about_key")
        self.about_warning = QLabel(frame)
        self.about_warning.setProperty("role", "danger")
        for label in (self.about_name, self.about_second, self.about_key, self.about_warning):
            label.setWordWrap(True)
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
        self.forget_button = QPushButton(frame)
        self.forget_button.setObjectName("about_forget")
        self.details_button = QPushButton(frame)
        self.details_button.setObjectName("about_details")
        buttons = QHBoxLayout()
        buttons.addWidget(self.rename_button)
        buttons.addWidget(self.forget_button)
        buttons.addStretch(1)
        buttons.addWidget(self.details_button)
        layout = QVBoxLayout(frame)
        for widget in (
            self._about_title,
            self.about_name,
            self.about_second,
            self.about_key,
            self.about_warning,
            self.alias_edit,
            self.alias_error,
        ):
            layout.addWidget(widget)
        layout.addLayout(buttons)
        return frame

    def _build_basic(self) -> QStackedWidget:
        stack = QStackedWidget(self)
        stack.setObjectName("connection_basic")
        self._none_page = QLabel(stack)
        self._none_page.setWordWrap(True)
        self._none_page.setProperty("role", "muted")
        stack.addWidget(self._none_page)
        serial = QWidget(stack)
        self.serial_form = QFormLayout(serial)
        self.serial_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)  # UX29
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
        for widget in (self.baud, self.data_bits, self.parity, self.stop_bits, self.flow):
            self.serial_form.addRow(QLabel(serial), widget)
        stack.addWidget(serial)
        network = QWidget(stack)
        self.network_form = QFormLayout(network)
        self.network_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self.port = QSpinBox(network)
        self.port.setRange(1, 65535)
        self.port.setValue(5000)
        self.network_form.addRow(QLabel(network), self.port)
        stack.addWidget(network)
        return stack

    def _connect(self) -> None:
        self.type_combo.activated.connect(self._on_type)
        self.type_combo.popup_visible.connect(self._bridge.want_all)
        self.device_combo.activated.connect(self._on_device)
        self.refresh_button.clicked.connect(self._bridge.refresh)
        self.canonical.toggled.connect(self._on_canonical)
        self.rename_button.clicked.connect(self.start_rename)
        self.forget_button.clicked.connect(self.forget)
        self.details_button.clicked.connect(self.details_requested.emit)
        self.alias_edit.returnPressed.connect(self.finish_rename)
        self.alias_edit.cancelled.connect(self.cancel_rename)
        self.more_button.toggled.connect(self._on_more)
        self.connect_button.clicked.connect(self._on_connect)
        self._bridge.result.connect(self._on_result)
        self._rename_shortcut = QShortcut(QKeySequence(Qt.Key.Key_F2), self.device_combo)
        self._rename_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._rename_shortcut.activated.connect(self.start_rename)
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
        self._kind = kind
        self.type_combo.setCurrentIndex(0 if kind is None else KIND_ORDER.index(kind) + 1)
        self._selected = ""
        if kind is not None and kind not in self._models:
            self._models[kind] = DeviceListModel(kind)
            last = self._bridge.last(kind)
            if last is not None:
                self._apply_scan(last)
        self._bridge.want(id(self), kind if self.isVisible() else None)
        self._sync()

    def select(self, identity: str) -> None:
        """Select the device entry with ``identity``."""
        self._selected = identity
        self._sync()

    # ----- slots ---------------------------------------------------------------------------
    def _on_type(self, index: int) -> None:
        data = self.type_combo.itemData(index)
        self.set_kind(ChannelKind(data) if isinstance(data, str) else None)

    def _on_device(self, index: int) -> None:
        data = self.device_combo.itemData(index)
        self._selected = data if isinstance(data, str) else ""
        self.cancel_rename()
        self._sync()
        self.selection_changed.emit()

    def _on_canonical(self, on: bool) -> None:
        self._ctx.settings.set(CANONICAL_VIEW, on)
        self._fill_devices()

    def _on_more(self, on: bool) -> None:
        self.more_hint.setVisible(on)
        self.more_button.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)

    def _on_connect(self) -> None:
        if self._not_implemented is not None:
            self._not_implemented()

    def _on_result(self, scan: object) -> None:
        if isinstance(scan, ScanResult):
            if scan.kind in self._models:
                self._apply_scan(scan)
            if scan.kind == self._kind:
                self._sync()
            self._fill_types()

    def _apply_scan(self, scan: ScanResult) -> None:
        book = self._bridge.aliases
        if book is None:
            from protobench.application.devices.aliases import AliasRegistry

            registry = AliasRegistry()
        else:
            registry = book.registry
        self._models[scan.kind].update(scan, registry, int(self._clock()))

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
        self.alias_edit.setText(entry.alias)
        self.alias_edit.show()
        self.alias_edit.selectAll()
        self.alias_edit.setFocus()
        self.alias_error.hide()

    def finish_rename(self) -> None:
        """Apply the typed alias; empty text removes it."""
        entry = self.current_entry()
        book = self._bridge.aliases
        if entry is None or entry.key is None or book is None or entry.fingerprint is None:
            self.cancel_rename()
            return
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
                    self._push(command)
        except AliasError as exc:
            self.alias_error.setText(self._ctx.t(exc.message_id))
            self.alias_error.show()
            return
        self.cancel_rename()

    def cancel_rename(self) -> None:
        """Close the in-place editor."""
        self._renaming = False
        self.alias_edit.hide()
        self.alias_error.hide()

    def forget(self) -> None:
        """Forget the alias of an absent device (UX103)."""
        entry = self.current_entry()
        book = self._bridge.aliases
        if entry is not None and entry.key is not None and book is not None and entry.alias:
            if self._push is None:
                book.forget(entry.kind, entry.key)
            else:
                command = book.forget_command(entry.kind, entry.key)
                if command is not None:
                    self._push(command)

    # ----- presentation -----------------------------------------------------------------------
    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self._heading.setText(t("connection.title"))
        self._type_label.setText(t("connection.type"))
        self._device_label.setText(t("connection.device"))
        self.type_combo.setAccessibleName(t("connection.type"))
        self.device_combo.setAccessibleName(t("connection.device"))
        self.refresh_button.setIcon(self._ctx.icons.icon("discover"))
        self.refresh_button.setToolTip(t("connection.refresh"))
        self.refresh_button.setAccessibleName(t("connection.refresh"))
        self.canonical.setText(t("connection.canonical"))
        self.canonical.setToolTip(t("connection.canonical_hint"))
        self.endpoint.setPlaceholderText(t("connection.endpoint_placeholder"))
        self.endpoint.setAccessibleName(t("connection.endpoint"))
        self._about_title.setText(t("connection.about"))
        self.alias_edit.setPlaceholderText(t("connection.alias_placeholder"))
        self.rename_button.setText(t("connection.rename"))
        self.forget_button.setText(t("connection.forget"))
        self.details_button.setText(t("connection.details"))
        self._basic_label.setText(t("connection.basic"))
        self._none_page.setText(t("connection.basic_none"))
        labels = (
            "serial.baud",
            "serial.data_bits",
            "serial.parity",
            "serial.stop_bits",
            "serial.flow",
        )
        for row, key in enumerate(labels):
            self._label_at(self.serial_form, row).setText(t(f"connection.{key}"))
        for i, item in enumerate(_PARITY):
            self.parity.setItemText(i, t(f"connection.parity.{item}"))
        for i, item in enumerate(_FLOW):
            self.flow.setItemText(i, t(f"connection.flow.{item}"))
        self._label_at(self.network_form, 0).setText(t("connection.port"))
        self.more_button.setText(t("connection.more"))
        self.more_hint.setText(t("connection.more_hint"))
        self.connect_button.setText(t("connection.connect"))
        self.connect_reason.setText(t("connection.connect_reason"))
        self.canonical.blockSignals(True)
        self.canonical.setChecked(self._ctx.settings.get(CANONICAL_VIEW))
        self.canonical.blockSignals(False)
        self._fill_types()
        self._sync()

    @staticmethod
    def _label_at(form: QFormLayout, row: int) -> QLabel:
        widget = form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget()
        assert isinstance(widget, QLabel)
        return widget

    def _fill_types(self) -> None:
        t = self._ctx.t
        self.type_combo.setItemText(0, t("connection.type_none"))
        for i, kind in enumerate(KIND_ORDER, start=1):
            name = t(f"connection.kind.{kind.value}")
            last = self._bridge.last(kind)
            if last is not None and kind not in (ChannelKind.TCP_CLIENT,):
                name = t("connection.kind_count", name=name, count=len(last.devices))
            self.type_combo.setItemText(i, name)

    def _fill_devices(self) -> None:
        t = self._ctx.t
        canonical = self.canonical.isChecked()
        combo = self.device_combo
        combo.blockSignals(True)
        combo.clear()
        entries = self.entries()
        for entry in entries:
            main, second = entry_lines(self._ctx, entry, canonical)
            combo.addItem(main, entry.identity)
            index = combo.count() - 1
            combo.setItemData(index, second, Qt.ItemDataRole.ToolTipRole)
            if not entry.present:
                color = self.palette().color(
                    self.palette().ColorGroup.Disabled, self.palette().ColorRole.Text
                )
                combo.setItemData(index, color, Qt.ItemDataRole.ForegroundRole)
        if not entries:
            combo.addItem(t("connection.no_devices"), "")
        found = combo.findData(self._selected) if self._selected else -1
        if found < 0 and entries:
            found = 0
            self._selected = entries[0].identity
        combo.setCurrentIndex(max(0, found))
        combo.setEnabled(bool(entries))
        combo.blockSignals(False)

    def _sync(self) -> None:
        t = self._ctx.t
        kind = self._kind
        for widget in (
            self._device_label,
            self.device_combo,
            self.refresh_button,
            self.canonical,
            self._about,
        ):
            widget.setVisible(kind is not None)
        self.endpoint.setVisible(kind in (ChannelKind.TCP_CLIENT, ChannelKind.UDP))
        page = 1 if kind == ChannelKind.SERIAL else 2 if kind in _NETWORK else 0
        self.basic.setCurrentIndex(page)
        self.connect_button.setEnabled(False)
        self.connect_button.setToolTip(t("connection.connect_reason"))
        if kind is None:
            self.scan_state.setText(t("connection.choose_type"))
            return
        self._fill_devices()
        model = self._models.get(kind)
        if model is not None and model.errors:
            self.scan_state.setText("\n".join(t(e) for e in model.errors))
        elif not self._bridge.available:
            self.scan_state.setText(t("connection.no_discovery"))
        elif self._bridge.last(kind) is None:
            self.scan_state.setText(t("connection.scanning"))
        else:
            self.scan_state.setText(t("connection.auto_refresh"))
        self._sync_about()

    def _sync_about(self) -> None:
        t = self._ctx.t
        entry = self.current_entry()
        self._about.setVisible(entry is not None)
        if entry is None:
            return
        main, second = entry_lines(self._ctx, entry, self.canonical.isChecked())
        self.about_name.setText(main)
        self.about_second.setText(second)
        self.about_key.setText(t("connection.identified_by", key=key_text(self._ctx, entry)))
        warnings = list(entry.info.warnings) if entry.info is not None else []
        if not entry.present:
            warnings.append("connection.absent_reason")
        self.about_warning.setText("\n".join(t(w) for w in warnings))
        self.about_warning.setVisible(bool(warnings))
        can = entry.can_rename and self._bridge.aliases is not None
        self.rename_button.setEnabled(can)
        self.rename_button.setToolTip("" if can else key_text(self._ctx, entry))
        self.forget_button.setVisible(bool(entry.alias) and not entry.present)

    def showEvent(self, event: object) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)  # type: ignore[arg-type]
        self._bridge.want(id(self), self._kind)

    def hideEvent(self, event: object) -> None:  # noqa: N802 - Qt override
        super().hideEvent(event)  # type: ignore[arg-type]
        self._bridge.want(id(self), None)
