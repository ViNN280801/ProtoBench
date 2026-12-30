"""Choose a verified protocol, edit its channel preset and preview matching programs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import lru_cache, partial
from html import escape
from typing import Any

from PySide6.QtCore import (
    QBuffer,
    QIODevice,
    QModelIndex,
    QPersistentModelIndex,
    QRect,
    QSize,
    Signal,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QImageReader,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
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
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.connection_profiles import ChannelDraft
from protobench_ui.application.device_catalog import CatalogChoice, CatalogDevice
from protobench_ui.application.protocol_editor import LibraryEntry, hint_devices
from protobench_ui.application.settings.app_keys import CATALOG_SPLIT
from protobench_transports.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
from protobench_transports.network import TcpSettings
from protobench_transports.serial_settings import FLOW_CONTROLS, PARITIES, STOP_BITS, SerialSettings
from protobench_transports.usb_settings import HID_LIMITS, REPORT_TYPES, HidSettings
from protobench_ui.presentation.connection.catalog_page import (
    DEVICE_CLASSES as _CLASSES,
    CatalogFilters,
    DeviceBanner,
    ExampleButton,
    channel_labels,
    device_order,
)
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import WorkspaceColumns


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
        if isinstance(self.parentWidget(), DeviceBanner):
            return QSize(line * 12, line * 8)
        return QSize(line * 14, line * 9)

    def heightForWidth(self, width: int) -> int:
        line = self.fontMetrics().lineSpacing()
        if isinstance(self.parentWidget(), DeviceBanner):
            return min(9 * line, max(6 * line, width * 2 // 3))
        return min(11 * line, max(6 * line, width * 2 // 3))

    def paintEvent(self, event: QPaintEvent) -> None:
        colors = self._ctx.themes.theme.colors
        if isinstance(self.parentWidget(), DeviceBanner):
            painter = QPainter(self)
            _draw_preview(painter, self._image, self.rect())
            painter.end()
            return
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
        *,
        embedded: bool,
    ) -> None:
        super().__init__(view)
        self._ctx = ctx
        self._view = view
        self._visible = visible
        self._image = image
        # The dialog gives more room to its preview and needs a denser grid.
        self._min_width_lines = 12 if embedded else 11

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        line = self._view.fontMetrics().lineSpacing()
        # IconMode may measure with the scrollbar hidden and wrap with it visible.
        # Use the same width in both passes so the last row cannot toggle the bar.
        gutter = self._view.verticalScrollBar().sizeHint().width()
        width = max(1, self._view.maximumViewportSize().width() - gutter - 1)
        columns = max(1, width // (self._min_width_lines * line))
        rows = max(1, (len(self._visible) + columns - 1) // columns)
        available = (self._view.viewport().height() - 1) // rows
        tile_height = min(10 * line, max(9 * line, available))
        return QSize(width // columns, tile_height)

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
        tint = QColor(c["highlight_soft" if selected else "alt_base"])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tint)
        painter.drawRoundedRect(panel, 9, 9)
        image = self._image(self._visible[row].entry.preview_png)
        icon: QIcon = index.data(Qt.ItemDataRole.DecorationRole)
        if image.isNull():
            icon.paint(painter, panel.adjusted(4, 4, -4, -4))
        else:
            _draw_preview(painter, image, panel.adjusted(line, 3, -line, -3))
        self._channel_badge(painter, panel, self._visible[row])
        if selected:
            side = line * 3 // 2
            badge = QRect(panel.right() - side - 3, panel.top() + 3, side, side)
            painter.setBrush(QColor(c["highlight"]))
            painter.drawEllipse(badge)
            pen = QPen(QColor(c["highlighted_text"]), 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            x, y = badge.center().x(), badge.center().y()
            step = max(1, side // 8)
            painter.drawLine(x - step * 2, y, x - step, y + step)
            painter.drawLine(x - step, y + step, x + step * 2, y - step * 2)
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

    def _channel_badge(self, painter: QPainter, panel: QRect, device: CatalogDevice) -> None:
        labels = channel_labels(device, self._ctx)
        if not labels:
            return
        painter.save()
        colors = self._ctx.themes.theme.colors
        font = self._view.font()
        font.setPointSizeF(font.pointSizeF() * 0.8)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(labels) + 10
        if width < panel.width() // 2:
            badge = QRect(panel.left() + 2, panel.top() + 2, width, metrics.height() + 6)
            painter.setBrush(QColor(colors["base"]))
            painter.drawRoundedRect(badge, 5, 5)
            painter.setPen(QColor(colors["muted_text"]))
            painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), labels)
        painter.restore()


class DeviceCatalog(QDialog):
    """A local form. Only explicit acceptance publishes a selection to the owning session."""

    availability_changed = Signal(bool)

    def __init__(
        self,
        ctx: UiContext,
        catalog: tuple[CatalogDevice, ...],
        parent: QWidget,
        current: LibraryEntry | None = None,
        draft: ChannelDraft | None = None,
        last_scan: Callable[[ChannelKind], ScanResult | None] = lambda _: None,
        *,
        embedded: bool = False,
    ) -> None:
        super().__init__(parent)
        self._embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
            catalog = tuple(sorted(catalog, key=device_order))
        self.setObjectName("inline_catalog" if embedded else "device_catalog")
        self.ctx, self._catalog = ctx, catalog
        self._current, self._draft = current, draft
        self._last_scan = last_scan
        self._options: dict[DeviceKey, DeviceInfo] = {}
        self.selection: CatalogChoice | None = None
        self._visible: list[CatalogDevice] = []
        self._labels: dict[str, QLabel] = {}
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
        if illustrated or embedded:
            self.devices.setViewMode(QListView.ViewMode.IconMode)
            self.devices.setMovement(QListView.Movement.Static)
            self.devices.setResizeMode(QListView.ResizeMode.Adjust)
            self.devices.setSpacing(0)
            self.devices.setMouseTracking(True)
            self.devices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.devices.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            self.devices.setItemDelegate(
                _Cards(ctx, self.devices, self._visible, self._image, embedded=embedded)
            )
        self.category.setIconSize(QSize(side, side) * 0.75)
        self.none_found = _label(self)
        search_box = QVBoxLayout()
        self.filters = None
        if embedded:
            self.devices.setObjectName("catalog_devices")
            self.filters = CatalogFilters(ctx, self, self.search, self.category, catalog)
            self.filters.groups.currentChanged.connect(self._filter)
            search_box.addWidget(self.filters)
        else:
            search_box.addWidget(self.search)
            search_box.addWidget(self.category)
        search_box.addWidget(self.none_found)
        search_box.addWidget(self.devices, 1)
        self.card = QFrame(self)
        self.card.setObjectName("catalog_contents")
        if not embedded:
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
            picker.setMinimumWidth((10 if embedded else 14) * picker.fontMetrics().lineSpacing())
        self.channel.setObjectName("catalog_channel")
        self.program.setObjectName("catalog_program")
        self._quick = QGridLayout()
        self._quick.setColumnStretch(0, 1)
        self._quick.setColumnStretch(1, 1)
        self._quick_fields: dict[QWidget, QLabel] = {}
        self._form = QFormLayout()
        self._form.setRowWrapPolicy(
            QFormLayout.RowWrapPolicy.WrapAllRows
            if embedded
            else QFormLayout.RowWrapPolicy.WrapLongRows
        )
        self._form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._add("connection.type", self.channel)
        self._build_settings()
        if not embedded:
            self._add("catalog.program", self.program)
        self.example = _label(self.card)
        self.hint = _label(self.card)
        self.hint.setProperty("role", "muted")
        self.problem = _label(self.card)
        self.problem.setProperty("role", "danger")
        self.problem.hide()
        self.preview = _Preview(ctx, self.card)
        self._example_rows: list[ExampleButton] = []
        self.cancel_button = QPushButton(self)
        self.apply_button = QPushButton(self)
        self.apply_button.setProperty("role", "send")
        self.apply_button.setDefault(not embedded)
        self.reset_button = QPushButton(self)
        self.reset_button.setAutoDefault(False)
        self.reset_button.setObjectName("catalog_channel_defaults")
        self.reset_button.clicked.connect(self._reset_channel)
        self.detail_scroll = QScrollArea(self)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        layout = QVBoxLayout(self)
        if embedded:
            layout.setContentsMargins(0, 0, 0, 0)
            grid = QWidget(self)
            search_box.setContentsMargins(0, 0, 0, 0)
            grid.setLayout(search_box)
            self.catalog_splitter = WorkspaceColumns(self, ctx, CATALOG_SPLIT, (22, 21))
            self.catalog_splitter.setObjectName("catalog_splitter")
            self.catalog_splitter.addWidget(grid)
            self.catalog_splitter.addWidget(self.detail_scroll)
            layout.addWidget(self.catalog_splitter, 1)
            self.detail_scroll.setObjectName("catalog_scroll")
            self._inline_card()
        else:
            row = QHBoxLayout()
            row.addLayout(search_box, 11 if illustrated else 2)
            row.addWidget(self.detail_scroll, 10 if illustrated else 3)
            layout.addLayout(row, 1)
            self._dialog_card(layout)
        self.detail_scroll.setWidget(self.card)
        if embedded:
            self.card.setAutoFillBackground(False)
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
        self.destroyed.connect(self._unsubscribe)
        if embedded:
            ctx.themes.changed.connect(self._refresh_icons)
            return
        line = self.fontMetrics().lineSpacing()
        available = self.screen().availableGeometry()
        units = (80, 44) if illustrated else (55, 33)
        self.resize(
            min(available.width(), line * units[0]), min(available.height(), line * units[1])
        )
        self.search.setFocus()

    def _dialog_card(self, layout: QVBoxLayout) -> None:
        content = QVBoxLayout(self.card)
        heading = QHBoxLayout()
        title = QVBoxLayout()
        title.addStretch()
        title.addWidget(self.device_type)
        title.addWidget(self.name)
        title.addWidget(self.details)
        title.addStretch()
        heading.addLayout(title, 1)
        heading.addWidget(self.preview, 1)
        content.addLayout(heading)
        content.addWidget(self.description)
        content.addLayout(self._form)
        content.addWidget(self.example)
        content.addWidget(self.hint)
        content.addWidget(self.problem)
        content.addStretch()
        footer = QHBoxLayout()
        footer.addWidget(self.reset_button)
        footer.addStretch()
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.apply_button)
        layout.addLayout(footer)

    def _inline_card(self) -> None:
        self.apply_button.hide()
        self.cancel_button.hide()
        self.program.hide()
        self.hint.hide()
        self.details.hide()
        self.detail_scroll.viewport().setAutoFillBackground(False)
        content = QVBoxLayout(self.card)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(9)
        banner = DeviceBanner(self.ctx, self.card)
        summary = QVBoxLayout(banner)
        summary.setContentsMargins(0, 0, 0, 0)
        summary.setSpacing(0)
        heading = QHBoxLayout()
        line = self.fontMetrics().height()
        heading.setContentsMargins(line, line // 2, line, line // 2)
        title = QVBoxLayout()
        self.eyebrow = _label(banner)
        self.eyebrow.setProperty("role", "eyebrow")
        self.class_icon = QLabel(banner)
        self.class_icon.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.command_count = _label(banner.footer)
        self.command_count.setProperty("role", "muted")
        self.command_count.setWordWrap(False)
        self.protocol = _label(banner.footer)
        self.protocol.setProperty("role", "eyebrow")
        font = self.eyebrow.font()
        font.setPointSizeF(font.pointSizeF() * 0.9)
        self.eyebrow.setFont(font)
        title.addStretch()
        title.addWidget(self.eyebrow)
        title.addWidget(self.name)
        title.addWidget(self.description)
        category = QHBoxLayout()
        category.addWidget(self.class_icon)
        category.addWidget(self.device_type, 1)
        title.addLayout(category)
        title.addStretch()
        heading.addLayout(title, 11)
        heading.addWidget(self.preview, 10)
        summary.addLayout(heading)
        facts = QHBoxLayout(banner.footer)
        facts.setContentsMargins(line, line // 2, line, line // 2)
        facts.addWidget(self.protocol, 1)
        facts.addWidget(self.command_count)
        summary.addWidget(banner.footer)
        content.addWidget(banner)
        content.addWidget(self._inline_settings())
        self.examples_card = QFrame(self.card)
        self.examples_card.setProperty("role", "card")
        self.examples_layout = QVBoxLayout(self.examples_card)
        self.examples_layout.setContentsMargins(line, line, line, line // 2)
        self.examples_layout.setSpacing(2)
        self.examples_label = _label(self.examples_card)
        self.examples_label.setProperty("role", "heading")
        self.examples_layout.addWidget(self.examples_label)
        self.examples_layout.addWidget(self.example)
        content.addWidget(self.examples_card)
        content.addStretch()
        for heading_label in (self.examples_label, self.connection):
            font = heading_label.font()
            font.setPointSizeF(font.pointSizeF() * 1.13)
            heading_label.setFont(font)

    def _inline_settings(self) -> QFrame:
        block = QFrame(self.card)
        block.setProperty("role", "card")
        fields = QVBoxLayout(block)
        line = self.fontMetrics().height()
        fields.setContentsMargins(line, line // 2, line, line)
        self._quick.setHorizontalSpacing(line)
        top = QHBoxLayout()
        self.connection = _label(block)
        self.connection.setProperty("role", "heading")
        top.addWidget(self.connection, 1)
        self.parameters = QToolButton(block)
        self.parameters.setObjectName("catalog_parameters")
        self.parameters.setCheckable(True)
        self.parameters.setAutoRaise(True)
        self.parameters.toggled.connect(self._toggle_parameters)
        self.parameters.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._parameter_icons()
        top.addWidget(self.parameters)
        top.addWidget(self.reset_button)
        fields.addLayout(top)
        fields.addLayout(self._quick)
        self.advanced = QWidget(block)
        self._form.setContentsMargins(0, 0, 0, 0)
        self.advanced.setLayout(self._form)
        self.advanced.hide()
        fields.addWidget(self.advanced)
        fields.addWidget(self.problem)
        return block

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._embedded:
            style = Qt.ToolButtonStyle
            wide = self.width() >= 49 * self.fontMetrics().height()
            self.parameters.setToolButtonStyle(
                style.ToolButtonTextBesideIcon if wide else style.ToolButtonIconOnly
            )

    def _toggle_parameters(self, visible: bool) -> None:
        self.advanced.setVisible(visible)

    def _add(self, key: str, widget: QWidget) -> None:
        label = _label(self.card)
        label.setBuddy(widget)
        self._labels[key] = label
        quick = {
            "connection.port": 0,
            "connection.serial.baud": 1,
            "connection.network.remote_host": 0,
            "connection.network.remote_port": 1,
            "connection.device": 0,
            "usb.field.report": 1,
        }
        if self._embedded and key in quick:
            label.setProperty("role", "muted")
            widget.setMinimumHeight(2 * self.fontMetrics().height())
            self._quick_fields[widget] = label
            self._quick.addWidget(label, 0, quick[key])
            self._quick.addWidget(widget, 1, quick[key])
        else:
            self._form.addRow(label, widget)

    def _build_settings(self) -> None:
        self.serial_port = QLineEdit(self.card)
        self.serial_port.setMaxLength(512)
        self.ports: QComboBox | None = None
        if self._embedded:
            self.ports = _combo(self.card)
            self.ports.setObjectName("catalog_ports")
            self.ports.setEditable(True)
            self.ports.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            self.ports.setLineEdit(self.serial_port)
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
            "connection.port": self.ports or self.serial_port,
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
        if slug in _CLASSES:
            return self.ctx.icons.device_icon(slug)
        return self.ctx.icons.icon("conn-profile")

    def _parameter_icons(self) -> None:
        self.parameters.setIcon(self.ctx.icons.icon("settings"))
        self.reset_button.setIcon(self.ctx.icons.icon("profile-reset"))

    def _class_badge(self, slug: str) -> None:
        side = self.fontMetrics().height() * 5 // 4
        self.class_icon.setPixmap(self._icon(slug).pixmap(side, side))

    def _refresh_icons(self) -> None:
        assert self.filters is not None
        self.filters.refresh_icons()
        self._parameter_icons()
        # Only the generic fallback uses the theme. Keep the selected item and its draft.
        for index, device in enumerate(self._visible):
            slug = device.entry.device_class
            if slug not in _CLASSES:
                self.devices.item(index).setIcon(self._icon(slug))
        if self._device and self._device.entry.device_class not in _CLASSES:
            self._class_badge(self._device.entry.device_class)

    def retranslate(self) -> None:
        t = self.ctx.t
        self.setWindowTitle(t("catalog.title"))
        self.devices.setAccessibleName(t("catalog.title"))
        self.category.setAccessibleName(t("catalog.category"))
        self.search.setPlaceholderText(t("catalog.search"))
        self.search.setAccessibleName(t("catalog.search"))
        self.none_found.setText(t("catalog.empty"))
        self.reset_button.setAccessibleName(t("common.reset_defaults"))
        if not self._embedded:
            self.reset_button.setText(t("common.reset_defaults"))
        self.reset_button.setToolTip(t("catalog.reset_defaults_tip"))
        self.cancel_button.setText(t("common.cancel"))
        self.apply_button.setText(t("catalog.apply"))
        self.hint.setText(t("catalog.hint"))
        self.serial_port.setPlaceholderText(
            t("connection.port") if self._embedded else t("connection.path_placeholder")
        )
        self.serial_port.setToolTip(t("connection.path_placeholder"))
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
        if self.filters:
            self.filters.retranslate()
            self.examples_label.setText(t("catalog_page.examples"))
            self.parameters.setText(t("catalog_page.parameters"))
            self.parameters.setToolTip(t("catalog_page.parameters"))
            self.connection.setText(t("connection.title"))
            self._example_tips()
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
            if self.filters and not self.filters.matches(slug):
                continue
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
        self.detail_scroll.setVisible(bool(self._visible))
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
        if self.filters:
            slug = d.entry.device_class
            group = self.filters.group_title(slug).upper()
            protocol = self.ctx.t("catalog_page.protocol")
            name, sep, model = d.name.rpartition(" (")
            if name and sep and model.endswith(")"):
                self.name.setText(name)
                protocol = f"{protocol}   {model[:-1]}"
            self.protocol.setText(protocol)
            self.protocol.setToolTip(_tip(d.entry.key, d.entry.version))
            channels = channel_labels(d, self.ctx)
            self.eyebrow.setText(f"{group} / {channels}" if channels else group)
            self.name.setToolTip(_tip(self.details.text()))
            self.name.setAccessibleDescription(self.details.text())
            self.device_type.show()
            self.command_count.setText(self.ctx.t("catalog_page.commands", count=d.command_count))
            self._class_badge(slug)

    def _show_examples(self, device: CatalogDevice) -> None:
        for row in self._example_rows:
            self.examples_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._example_rows.clear()
        self.examples_card.setVisible(bool(device.programs))
        # Keep an unusually large library bounded by using the existing picker.
        if len(device.programs) > 6:
            self.examples_layout.addWidget(self.program)
            self.program.show()
            return
        self.program.hide()
        for index, item in enumerate(device.programs, 1):
            row = ExampleButton(self.ctx, self.examples_card, item.model.name, device.name, index)
            row.clicked.connect(partial(self._choose_example, index))
            self.examples_layout.addWidget(row)
            self._example_rows.append(row)
        self._example_tips()

    def _choose_example(self, index: int) -> None:
        self.program.setCurrentIndex(index if self._example_rows[index - 1].isChecked() else 0)

    def _example_tips(self) -> None:
        for row in self._example_rows:
            row.setToolTip(_tip(row.name, self.ctx.t("catalog_page.choose")))
            row.setAccessibleDescription(self.ctx.t("catalog_page.choose"))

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
        self.availability_changed.emit(self.apply_button.isEnabled())
        self.reset_button.setEnabled(bool(d and d.channels))
        if d is self._device:
            return
        self._device = d
        if d is None:
            self.preview.set_image(QImage())
            return
        self._describe(d)
        if self._embedded:
            self._show_examples(d)
            self.detail_scroll.verticalScrollBar().setValue(0)
        self.channel.blockSignals(True)
        self.channel.clear()
        selected = self._restore_channel(d)
        for _ in self._variants:
            self.channel.addItem("")
        self._name_channels()
        self.channel.setCurrentIndex(selected)
        self.channel.blockSignals(False)
        if self._embedded:
            self.parameters.setChecked(len(self._variants) > 1)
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
        for i, button in enumerate(self._example_rows, 1):
            button.setChecked(i == index)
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
        self._row(self.interface, isinstance(value, HidSettings))
        for fields, kind in (
            (self._serial, SerialSettings),
            (self._tcp, TcpSettings),
            (self._hid, HidSettings),
        ):
            for widget in fields.values():
                self._row(widget, isinstance(value, kind))

    def _row(self, widget: QWidget, visible: bool) -> None:
        if widget in self._quick_fields:
            widget.setVisible(visible)
            self._quick_fields[widget].setVisible(visible)
        else:
            self._form.setRowVisible(widget, visible)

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

    def _suggest_ports(self, draft: ChannelDraft) -> None:
        """Offer paths already discovered in this session, without selecting or scanning."""
        if self.ports is None:
            return
        self.ports.clear()
        options = hint_devices(draft, self._last_scan(ChannelKind.SERIAL))
        seen: set[str] = set()
        for info in options.values():
            path = info.open_target
            if path and path not in seen and len(path) <= self.serial_port.maxLength():
                seen.add(path)
                self.ports.addItem(path)
        self.ports.setCurrentIndex(-1)

    def _fill(self, draft: ChannelDraft) -> None:
        self._editing = draft
        value = draft.settings
        self._rows(value)
        if isinstance(value, SerialSettings):
            self._suggest_ports(draft)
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

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._embedded:
            # Leave Escape and Return to the main window rather than closing a session page.
            QWidget.keyPressEvent(self, event)
        else:
            super().keyPressEvent(event)

    def apply_embedded(self) -> None:
        self.selection = None
        self.accept()
        if self.selection is None and self.problem.isVisible():
            self.detail_scroll.ensureWidgetVisible(self.problem)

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
        if self._embedded:
            self.accepted.emit()
        else:
            super().accept()

    def dispose(self) -> None:
        if self._unsubscribe is not None:
            if self._embedded:
                self.ctx.themes.changed.disconnect(self._refresh_icons)
            self._unsubscribe()
            self._unsubscribe = None

    def done(self, result: int) -> None:
        self.dispose()
        super().done(result)
