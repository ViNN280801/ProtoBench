"""Responsive channel shortcuts and per-session reference card."""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import QBuffer, QIODevice, Qt, Signal
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from protobench.application.protocol_editor import LibraryEntry
from protobench.domain.devices import KIND_ORDER, ChannelKind
from protobench.presentation.context import UiContext


def _picture(entry: LibraryEntry | None, height: int) -> QPixmap:
    if entry is None or not entry.preview_png:
        return QPixmap()
    buffer = QBuffer()
    buffer.setData(entry.preview_png)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"png")
    reader.setAutoDetectImageFormat(False)
    image = reader.read()
    if image.isNull():
        return QPixmap()
    return QPixmap.fromImage(image).scaled(
        2 * height,
        height,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


class ChannelBar(QFrame):
    selected = Signal(object)

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("channel_bar")
        self.setProperty("role", "segmented")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        self.buttons: dict[ChannelKind, QPushButton] = {}
        for kind in KIND_ORDER:
            choice = QPushButton(self)
            choice.setObjectName("channel_" + kind.value)
            choice.setProperty("role", "segment")
            choice.setCheckable(True)
            choice.clicked.connect(partial(self._choose, kind))
            self.buttons[kind] = choice
            row.addWidget(choice)
        self.retranslate()

    def _choose(self, kind: ChannelKind) -> None:
        self.selected.emit(kind)

    def synchronize(self, selected: ChannelKind | None, enabled: bool) -> None:
        for kind, button in self.buttons.items():
            button.setChecked(selected == kind)
            button.setEnabled(enabled)

    def retranslate(self) -> None:
        for kind, button in self.buttons.items():
            button.setText(self.ctx.t(f"workspace.{kind.value}"))
            button.setToolTip(self.ctx.t(f"connection.kind.{kind.value}"))


class ReferenceCard(QFrame):
    """Only verified library entries can supply a device picture."""

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setProperty("role", "card")
        self.setObjectName("reference_card")
        self._entry: LibraryEntry | None = None
        self._title = ""
        self._count: int | None = None
        self.heading = QLabel(self)
        self.heading.setProperty("role", "heading")
        self.picture = QLabel(self)
        self.picture.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.picture.hide()
        self.name = QLabel(self)
        self.name.setProperty("role", "heading")
        self.name.setWordWrap(True)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary = QLabel(self)
        self.summary.setProperty("role", "chip")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.protocol = QPushButton(self)
        self.protocol.setObjectName("connection_protocol")
        self.protocol.setIcon(ctx.icons.icon("frame-preview"))
        self.programs = QPushButton(self)
        self.programs.setObjectName("connection_programs")
        self.programs.setIcon(ctx.icons.icon("run"))
        self.devices = QPushButton(self)
        self.devices.setObjectName("channel_devices")
        self.devices.setIcon(ctx.icons.icon("discover"))
        header = QHBoxLayout()
        header.addWidget(self.heading, 1)
        header.addWidget(self.devices)
        detail = QHBoxLayout()
        detail.addWidget(self.picture)
        text = QVBoxLayout()
        text.addStretch()
        text.addWidget(self.name)
        text.addWidget(self.summary)
        text.addStretch()
        detail.addLayout(text, 1)
        actions = QHBoxLayout()
        actions.addWidget(self.protocol)
        actions.addWidget(self.programs)
        actions.addStretch()
        body = QVBoxLayout(self)
        unit = self.fontMetrics().height()
        body.setContentsMargins(unit, unit, unit, unit)
        body.addLayout(header)
        body.addLayout(detail)
        body.addLayout(actions)
        self.retranslate()

    def set_reference(self, entry: LibraryEntry | None, title: str, commands: int | None) -> None:
        if self._entry is not entry:
            pixmap = _picture(entry, self.fontMetrics().height() * 5)
            self.picture.setPixmap(pixmap)
            self.picture.setVisible(not pixmap.isNull())
        self._entry = entry
        self._title = title
        self._count = commands
        self.retranslate()

    def retranslate(self) -> None:
        t = self.ctx.t
        self.heading.setText(t("workspace.selected"))
        self.protocol.setText(t("work.protocol"))
        self.programs.setText(t("work.programs"))
        self.devices.setText(t("action.session_devices"))
        self.name.setText(
            self._title or (self._entry.key if self._entry else t("workspace.no_device"))
        )
        self.summary.setVisible(self._count is not None)
        if self._count is not None:
            self.summary.setText(t("workspace.commands", count=self._count))
