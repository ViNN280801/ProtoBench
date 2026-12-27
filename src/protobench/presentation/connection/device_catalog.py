"""Choose a verified protocol, edit its channel preset and preview matching programs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import lru_cache
from html import escape
from typing import Any

from PySide6.QtCore import (
    QBuffer,
    QIODevice,
    QModelIndex,
    QPersistentModelIndex,
    QRect,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QImageReader,
    QLinearGradient,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStyledItemDelegate,
    QStyle,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from protobench.application.connection_profiles import ChannelDraft
from protobench.application.device_catalog import CatalogChoice, CatalogDevice
from protobench.application.protocol_editor import LibraryEntry, hint_devices
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
from protobench.domain.network import TcpSettings
from protobench.domain.serial import FLOW_CONTROLS, PARITIES, STOP_BITS, SerialSettings
from protobench.domain.usb import HID_LIMITS, REPORT_TYPES, HidSettings
from protobench.presentation.context import UiContext


_CLASSES = (
    "refractometer",
    "spectrophotometer",
    "fluorimeter",
    "spectrofluorimeter",
    "capillary_electrophoresis",
    "autosampler",
    "pump",
    "column_thermostat",
    "degasser",
)


def _tip(*parts: str) -> str:
    return "<qt>" + "<br>".join(escape(part) for part in parts) + "</qt>"


def _label(parent: QWidget) -> QLabel:
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _combo(parent: QWidget) -> QComboBox:
    combo = QComboBox(parent)
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return combo


def _decode_preview(data: bytes) -> QImage:
    """Decode the verified entry in memory. Never let Qt guess another format."""
    if not data:
        return QImage()
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"png")
    reader.setAutoDetectImageFormat(False)
    return reader.read()


def _draw_preview(painter: QPainter, image: QImage, bounds: QRect) -> None:
    if image.isNull() or bounds.isEmpty():
        return
    target = image.rect()
    target.setSize(image.size().scaled(bounds.size(), Qt.AspectRatioMode.KeepAspectRatio))
    target.moveCenter(bounds.center())
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(target, image, image.rect())


class _Preview(QWidget):
    """A decorative image beside the selected device's accessible text."""

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._image = QImage()
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.hide()

    def set_image(self, image: QImage) -> None:
        self._image = image
        self.setVisible(not image.isNull())
        self.update()

    def sizeHint(self) -> QSize:
        line = self.fontMetrics().lineSpacing()
        return QSize(line * 14, line * 9)

    def heightForWidth(self, width: int) -> int:
        line = self.fontMetrics().lineSpacing()
        return min(11 * line, max(6 * line, width * 2 // 3))

    def paintEvent(self, event: QPaintEvent) -> None:
        colors = self._ctx.themes.theme.colors
        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0, QColor(colors["base"]))
        gradient.setColorAt(1, QColor(colors["highlight_soft"]))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(self.rect(), 12, 12)
        _draw_preview(painter, self._image, self.rect().adjusted(5, 5, -5, -5))
        painter.end()


class _Cards(QStyledItemDelegate):
    """Keep the native list's selection, keyboard navigation and accessible item names."""

    def __init__(
        self,
        ctx: UiContext,
        view: QListWidget,
        visible: list[CatalogDevice],
        image: Callable[[bytes], QImage],
    ) -> None:
        super().__init__(view)
        self._ctx = ctx
        self._view = view
        self._visible = visible
        self._image = image

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        line = self._view.fontMetrics().lineSpacing()
        # IconMode wraps when the last tile reaches the viewport's right edge.
        width = max(1, self._view.viewport().width() - 1)
        columns = max(1, width // (11 * line))
        return QSize(width // columns, 10 * line)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        row = index.row()
        if not 0 <= row < len(self._visible):
            return
        styled: Any = option
        c = self._ctx.themes.theme.colors
        line = self._view.fontMetrics().lineSpacing()
        bounds: QRect = styled.rect.adjusted(4, 4, -4, -4)
        selected = bool(styled.state & QStyle.StateFlag.State_Selected)
        hover = bool(styled.state & QStyle.StateFlag.State_MouseOver)
        edge = c["highlight"] if selected else c["ctl" if hover else "border"]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(edge), 2 if selected else 1))
        painter.setBrush(QColor(c["base"]))
        painter.drawRoundedRect(bounds, 14, 14)
        panel = bounds.adjusted(8, 8, -8, -3 * line)
        tint = QColor(c[("ok", "series_2", "series_3")[row % 3]])
        tint.setAlpha(30)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRoundedRect(panel, 9, 9)
        image = self._image(self._visible[row].entry.preview_png)
        icon: QIcon = index.data(Qt.ItemDataRole.DecorationRole)
        if image.isNull():
            icon.paint(painter, panel.adjusted(4, 4, -4, -4))
        else:
            side = line * 3 // 2
            inset = side + 4
            _draw_preview(painter, image, panel.adjusted(inset, 3, -inset, -3))
            badge = QRect(panel.left() + 3, panel.top() + 3, side, side)
            painter.setBrush(QColor(c["base"]))
            painter.drawRoundedRect(badge, 5, 5)
            icon.paint(painter, badge.adjusted(2, 2, -2, -2))
        title, _, kind = str(index.data()).rpartition("\n")
        text = QRect(panel.left() + 3, panel.bottom() + 4, panel.width() - 6, line + 2)
        font = self._view.font()
        for label, ink, bold in (
            (title, c["accent" if selected else "text"], True),
            (kind, c["muted_text"], False),
        ):
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(QColor(ink))
            visible = painter.fontMetrics().elidedText(
                label, Qt.TextElideMode.ElideRight, text.width()
            )
            painter.drawText(text, int(Qt.AlignmentFlag.AlignVCenter), visible)
            text.translate(0, line + 2)
        painter.restore()


class DeviceCatalog(QDialog):
    """A local form. Only explicit acceptance publishes a selection to the owning session."""

    def __init__(
        self,
        ctx: UiContext,
        catalog: tuple[CatalogDevice, ...],
        parent: QWidget,
        current: LibraryEntry | None = None,
        draft: ChannelDraft | None = None,
        last_scan: Callable[[ChannelKind], ScanResult | None] = lambda _: None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("device_catalog")
        self.ctx, self._catalog = ctx, catalog
        self._current, self._draft = current, draft
        self._last_scan = last_scan
        self._options: dict[DeviceKey, DeviceInfo] = {}
        self.selection: CatalogChoice | None = None
        self._visible: list[CatalogDevice] = []
        self._labels: dict[str, QLabel] = {}
        self._icons: dict[str, QIcon] = {}
        self._editing: ChannelDraft | None = None
        self._variants: tuple[tuple[str, ChannelDraft], ...] = ()
        self._device: CatalogDevice | None = None
        self.search = QLineEdit(self)
        self.search.setClearButtonEnabled(True)
        self.category = _combo(self)
        self.devices = QListWidget(self)
        self.devices.setWordWrap(True)
        self.devices.setSpacing(max(1, self.fontMetrics().height() // 6))
        self.devices.setTextElideMode(Qt.TextElideMode.ElideRight)
        side = self.fontMetrics().height() * 2
        self.devices.setIconSize(QSize(side, side))
        # Keep a bounded, dialog-local cache. Filtering must not decode the same PNG again.
        self._image = lru_cache(maxsize=16)(_decode_preview)
        illustrated = any(d.entry.preview_png for d in catalog)
        if illustrated:
            self.devices.setViewMode(QListView.ViewMode.IconMode)
            self.devices.setMovement(QListView.Movement.Static)
            self.devices.setResizeMode(QListView.ResizeMode.Adjust)
            self.devices.setSpacing(0)
            self.devices.setMouseTracking(True)
            self.devices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.devices.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            self.devices.setItemDelegate(_Cards(ctx, self.devices, self._visible, self._image))
        self.category.setIconSize(QSize(side, side) * 0.75)
        self.none_found = _label(self)
        search_box = QVBoxLayout()
        search_box.addWidget(self.search)
        search_box.addWidget(self.category)
        search_box.addWidget(self.none_found)
        search_box.addWidget(self.devices, 1)
        self.card = QFrame(self)
        self.card.setProperty("role", "card")
        self.device_type = _label(self.card)
        self.device_type.setProperty("role", "muted")
        self.name = _label(self.card)
        font = self.name.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * (1.45 if illustrated else 1.25))
        self.name.setFont(font)
        self.details = _label(self.card)
        self.details.setProperty("role", "muted")
        self.description = _label(self.card)
        self.channel = _combo(self.card)
        self.program = _combo(self.card)
        # Wrap the label above a long preset or program on narrow screens.
        for picker in (self.channel, self.program):
            picker.setMinimumWidth(14 * picker.fontMetrics().lineSpacing())
        self.channel.setObjectName("catalog_channel")
        self.program.setObjectName("catalog_program")
        self._form = QFormLayout()
        self._form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._add("connection.type", self.channel)
        self._build_settings()
        self._add("catalog.program", self.program)
        self.example = _label(self.card)
        self.hint = _label(self.card)
        self.hint.setProperty("role", "muted")
        self.problem = _label(self.card)
        self.problem.setProperty("role", "danger")
        self.problem.hide()
        content = QVBoxLayout(self.card)
        heading = QHBoxLayout()
        title = QVBoxLayout()
        title.addStretch()
        title.addWidget(self.device_type)
        title.addWidget(self.name)
        title.addWidget(self.details)
        title.addStretch()
        self.preview = _Preview(ctx, self.card)
        heading.addLayout(title, 1)
        heading.addWidget(self.preview, 1)
        content.addLayout(heading)
        content.addWidget(self.description)
        content.addLayout(self._form)
        content.addWidget(self.example)
        content.addWidget(self.hint)
        content.addWidget(self.problem)
        content.addStretch()
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.card)
        row = QHBoxLayout()
        row.addLayout(search_box, 11 if illustrated else 2)
        row.addWidget(scroll, 10 if illustrated else 3)
        self.cancel_button = QPushButton(self)
        self.apply_button = QPushButton(self)
        self.apply_button.setProperty("role", "send")
        self.apply_button.setDefault(True)
        self.reset_button = QPushButton(self)
        self.reset_button.setAutoDefault(False)
        self.reset_button.setObjectName("catalog_channel_defaults")
        self.reset_button.clicked.connect(self._reset_channel)
        footer = QHBoxLayout()
        footer.addWidget(self.reset_button)
        footer.addStretch()
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.apply_button)
        layout = QVBoxLayout(self)
        layout.addLayout(row, 1)
        layout.addLayout(footer)
        self.search.textChanged.connect(self._filter)
        self.category.currentIndexChanged.connect(self._filter)
        self.devices.currentRowChanged.connect(self._select)
        self.channel.currentIndexChanged.connect(self._show_channel)
        self.program.currentIndexChanged.connect(self._program_selected)
        self.apply_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        self.retranslate()
        self._unsubscribe: Callable[[], None] | None = ctx.translator.subscribe(
            lambda _: self.retranslate()
        )
        line = self.fontMetrics().lineSpacing()
        available = self.screen().availableGeometry()
        units = (80, 44) if illustrated else (55, 33)
        self.resize(
            min(available.width(), line * units[0]), min(available.height(), line * units[1])
        )
        self.search.setFocus()

    def _add(self, key: str, widget: QWidget) -> None:
        label = _label(self.card)
        label.setBuddy(widget)
        self._labels[key] = label
        self._form.addRow(label, widget)

    def _build_settings(self) -> None:
        self.serial_port = QLineEdit(self.card)
        self.serial_port.setMaxLength(512)
        self.baud = _combo(self.card)
        self.baud.setEditable(True)
        self.baud.addItems([str(n) for n in (4800, 9600, 19200, 38400, 57600, 115200, 230400)])
        self.bits = _combo(self.card)
        self.bits.addItems(["5", "6", "7", "8"])
        self.parity = _combo(self.card)
        for name in PARITIES:
            self.parity.addItem("", name)
        self.flow = _combo(self.card)
        for name in FLOW_CONTROLS:
            self.flow.addItem("", name)
        self.stop = _combo(self.card)
        self.stop.addItems(list(STOP_BITS))
        self._serial: dict[str, QWidget] = {
            "connection.port": self.serial_port,
            "connection.serial.baud": self.baud,
            "connection.serial.data_bits": self.bits,
            "connection.serial.parity": self.parity,
            "connection.serial.stop_bits": self.stop,
            "connection.serial.flow": self.flow,
        }
        self.host = QLineEdit(self.card)
        self.port = QSpinBox(self.card)
        self.port.setRange(0, 65535)
        self._tcp: dict[str, QWidget] = {
            "connection.network.remote_host": self.host,
            "connection.network.remote_port": self.port,
        }
        self.interface = _combo(self.card)
        self._add("connection.device", self.interface)
        self.mode = _combo(self.card)
        for name in REPORT_TYPES:
            self.mode.addItem("", name)
        self.report_id = QSpinBox(self.card)
        self.report_length = QSpinBox(self.card)
        self.report_id.setRange(*HID_LIMITS["report_id"])
        self.report_length.setRange(*HID_LIMITS["report_length"])
        self._hid: dict[str, QWidget] = {
            "usb.field.report": self.mode,
            "usb.field.report_id": self.report_id,
            "usb.field.report_length": self.report_length,
        }
        for fields in (self._serial, self._tcp, self._hid):
            for key, widget in fields.items():
                self._add(key, widget)

    def _class_name(self, slug: str) -> str:
        return (
            self.ctx.t(f"catalog.class.{slug}") if slug in _CLASSES else self.ctx.t("catalog.other")
        )

    def _icon(self, slug: str) -> QIcon:
        if slug not in self._icons:
            self._icons[slug] = (
                self.ctx.icons.device_icon(slug)
                if slug in _CLASSES
                else self.ctx.icons.icon("conn-profile")
            )
        return self._icons[slug]

    def retranslate(self) -> None:
        t = self.ctx.t
        self.setWindowTitle(t("catalog.title"))
        self.devices.setAccessibleName(t("catalog.title"))
        self.category.setAccessibleName(t("catalog.category"))
        self.search.setPlaceholderText(t("catalog.search"))
        self.search.setAccessibleName(t("catalog.search"))
        self.none_found.setText(t("catalog.empty"))
        self.reset_button.setText(t("common.reset_defaults"))
        self.reset_button.setToolTip(t("catalog.reset_defaults_tip"))
        self.cancel_button.setText(t("common.cancel"))
        self.apply_button.setText(t("catalog.apply"))
        self.hint.setText(t("catalog.hint"))
        self.serial_port.setPlaceholderText(t("connection.path_placeholder"))
        for name, label in self._labels.items():
            label.setText(t(name))
        for i, key in enumerate(PARITIES):
            self.parity.setItemText(i, t(f"connection.parity.{key}"))
        for i, key in enumerate(FLOW_CONTROLS):
            self.flow.setItemText(i, t(f"connection.flow.{key}"))
        for i, key in enumerate(REPORT_TYPES):
            self.mode.setItemText(i, t(f"usb.mode.{key}"))
        self.interface.setItemText(0, t("catalog.later"))
        self._tcp_labels()
        selected = self.category.currentData()
        self.category.blockSignals(True)
        self.category.clear()
        self.category.addItem(t("catalog.all"), "")
        classes = {d.entry.device_class for d in self._catalog}
        for key in _CLASSES:
            if key in classes:
                self.category.addItem(self._icon(key), self._class_name(key), key)
        self.category.setCurrentIndex(max(0, self.category.findData(selected)))
        self.category.blockSignals(False)
        self._filter()
        if self._device:
            self._describe(self._device)
            self.program.setItemText(0, t("catalog.no_program"))
            self._name_channels()
            self._program_selected(self.program.currentIndex())

    def _filter(self) -> None:
        query = self.search.text().casefold().split()
        category = self.category.currentData()
        keep = self._device.entry if self._device else self._current
        self.devices.blockSignals(True)
        self.devices.clear()
        self._visible.clear()
        selected = 0
        for d in self._catalog:
            slug = d.entry.device_class
            kind = self._class_name(slug)
            keys = f"{d.name} {d.entry.key} {kind}".casefold()
            if (category and category != slug) or not all(q in keys for q in query):
                continue
            item = QListWidgetItem(self._icon(slug), f"{d.name}\n{kind}")
            item.setToolTip(_tip(d.name, kind, d.entry.key))
            self.devices.addItem(item)
            if keep == d.entry:
                selected = len(self._visible)
            self._visible.append(d)
        self.devices.setCurrentRow(selected if self._visible else -1)
        self.devices.blockSignals(False)
        self.none_found.setVisible(not self._visible)
        self.card.setVisible(bool(self._visible))
        self._select(self.devices.currentRow())

    def _describe(self, d: CatalogDevice) -> None:
        image = self._image(d.entry.preview_png)
        self.preview.set_image(image)
        self.device_type.setText(self._class_name(d.entry.device_class))
        self.device_type.setVisible(not image.isNull())
        self.name.setText(d.name)
        self.details.setText(
            self.ctx.t(
                "catalog.summary",
                identifier=d.entry.key,
                version=d.entry.version,
                count=len(d.programs),
                commands=d.command_count,
            )
        )
        self.description.setText(d.description)
        self.description.setVisible(bool(d.description))

    def _restore_channel(self, device: CatalogDevice) -> int:
        """Only name a preset when the current settings identify it unambiguously."""
        self._variants = device.channels
        draft = self._draft
        if draft is None or self._current != device.entry:
            return 0
        if not any(hint.kind == draft.kind for _, hint in self._variants):
            return 0
        matches = [i for i, (_, hint) in enumerate(self._variants) if draft.equivalent(hint)]
        if len(matches) == 1:
            index = matches[0]
            label, _ = self._variants[index]
            self._variants = (*self._variants[:index], (label, draft), *self._variants[index + 1 :])
            return index
        self._variants += (("", draft),)
        return len(self._variants) - 1

    def _name_channels(self) -> None:
        for i, (label, draft) in enumerate(self._variants):
            kind = self.ctx.t(f"connection.kind.{draft.kind.value}")
            name = label or self.ctx.t("catalog.session_channel")
            self.channel.setItemText(i, f"{kind} · {name}")
        self.channel.setToolTip(_tip(self.channel.currentText()))

    def _select(self, index: int) -> None:
        d = self._visible[index] if index >= 0 else None
        self.apply_button.setEnabled(bool(d and d.channels))
        self.reset_button.setEnabled(bool(d and d.channels))
        if d is self._device:
            return
        self._device = d
        if d is None:
            self.preview.set_image(QImage())
            return
        self._describe(d)
        self.channel.blockSignals(True)
        self.channel.clear()
        selected = self._restore_channel(d)
        for _ in self._variants:
            self.channel.addItem("")
        self._name_channels()
        self.channel.setCurrentIndex(selected)
        self.channel.blockSignals(False)
        self.program.clear()
        self.program.addItem(self.ctx.t("catalog.no_program"))
        for item in d.programs:
            self.program.addItem(item.model.name)
        self.program.setEnabled(bool(d.programs))
        self._show_channel(self.channel.currentIndex())

    def _reset_channel(self) -> None:
        device = self._device
        if device is None or not device.channels:
            return
        index = self.channel.currentIndex()
        if index >= len(device.channels):
            # The extra session choice has no preset of its own.
            kind = self._variants[index][1].kind
            index = next((i for i, (_, hint) in enumerate(device.channels) if hint.kind == kind), 0)
        self.channel.setCurrentIndex(index)
        self._fill(device.channels[index][1])
        self.problem.hide()

    def _program_selected(self, index: int) -> None:
        self.program.setToolTip(_tip(self.program.currentText()))
        description = ""
        if index > 0 and self._device:
            model = self._device.programs[index - 1].model
            description = model.description or self.ctx.t(
                "catalog.steps", count=sum(1 for _ in model.all_steps())
            )
        self.example.setText(description)
        self.example.setVisible(bool(description))

    def _show_channel(self, index: int) -> None:
        self.channel.setToolTip(_tip(self.channel.currentText()))
        self.problem.hide()
        if self._device is not None and index >= 0:
            self._fill(self._variants[index][1])
        else:
            self._editing = None
            self.problem.setText(self.ctx.t("catalog.no_channel"))
            self.problem.show()
            self._rows(None)

    def _rows(self, value: object) -> None:
        self._form.setRowVisible(self.interface, isinstance(value, HidSettings))
        for fields, kind in (
            (self._serial, SerialSettings),
            (self._tcp, TcpSettings),
            (self._hid, HidSettings),
        ):
            for widget in fields.values():
                self._form.setRowVisible(widget, isinstance(value, kind))

    def _tcp_labels(self) -> None:
        server = self._editing and self._editing.kind == ChannelKind.TCP_SERVER
        for part in ("host", "port"):
            label = self._labels[f"connection.network.remote_{part}"]
            field = "bind" if server else "remote"
            label.setText(self.ctx.t(f"connection.network.{field}_{part}"))

    def _interfaces(self, draft: ChannelDraft) -> None:
        self.interface.clear()
        self.interface.addItem(self.ctx.t("catalog.later"))
        self._options = hint_devices(draft, self._last_scan(draft.kind))
        for key, info in self._options.items():
            self.interface.addItem(f"{info.system_name} · {key.value}")
            if key == draft.device:
                self.interface.setCurrentIndex(self.interface.count() - 1)
        self.interface.setEnabled(bool(self._options))

    def _fill(self, draft: ChannelDraft) -> None:
        self._editing = draft
        value = draft.settings
        self._rows(value)
        if isinstance(value, SerialSettings):
            self.serial_port.setText(value.port)
            self.baud.setCurrentText(str(value.baudrate))
            self.bits.setCurrentText(str(value.data_bits))
            self.parity.setCurrentIndex(self.parity.findData(value.parity))
            self.stop.setCurrentText(value.stop_bits)
            self.flow.setCurrentIndex(self.flow.findData(value.flow_control))
        elif isinstance(value, TcpSettings):
            self._tcp_labels()
            self.host.setText(value.host)
            self.port.setValue(value.port)
        elif isinstance(value, HidSettings):
            self._interfaces(draft)
            self.mode.setCurrentIndex(self.mode.findData(value.report))
            self.report_id.setValue(value.report_id)
            self.report_length.setValue(value.report_length)

    def _edited(self, draft: ChannelDraft) -> ChannelDraft:
        value = draft.settings
        if isinstance(value, SerialSettings):
            port = self.serial_port.text().strip()
            serial = replace(
                value,
                port=port,
                baudrate=int(self.baud.currentText()),
                data_bits=int(self.bits.currentText()),
                parity=self.parity.currentData(),
                stop_bits=self.stop.currentText(),
                flow_control=self.flow.currentData(),
            )
            return replace(
                draft, settings=serial, device=draft.device if port == value.port else None
            )
        if isinstance(value, TcpSettings):
            tcp = replace(value, host=self.host.text().strip(), port=self.port.value())
            updated = replace(draft, settings=tcp, device=draft.device if tcp == value else None)
            if updated.error():
                raise ValueError
            return updated
        if isinstance(value, HidSettings):
            index = self.interface.currentIndex()
            key = tuple(self._options)[index - 1] if index > 0 else None
            return replace(
                draft,
                device=key,
                settings=replace(
                    value,
                    report=self.mode.currentData(),
                    report_id=self.report_id.value(),
                    report_length=self.report_length.value(),
                ),
            )
        return draft

    def accept(self) -> None:
        if self._device is None or self._editing is None:
            return
        try:
            edited = self._edited(self._editing)
        except ValueError:
            self.problem.setText(self.ctx.t("catalog.invalid"))
            self.problem.show()
            return
        if edited.kind == ChannelKind.HID and edited.device is not None:
            current = hint_devices(edited, self._last_scan(edited.kind))
            if current.get(edited.device) != self._options[edited.device]:
                self._interfaces(edited)
                self.problem.setText(
                    self.ctx.t(
                        "editor.profile_device_changed", kind=self.ctx.t("connection.kind.hid")
                    )
                )
                self.problem.show()
                return
        index = self.program.currentIndex()
        example = self._device.programs[index - 1] if index > 0 else None
        self.selection = CatalogChoice(self._device.entry, edited, example)
        super().accept()

    def done(self, result: int) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        super().done(result)
