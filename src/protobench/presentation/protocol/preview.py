"""Read-only, virtualized bytes and trace of a single offline build."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from protobench.application.protocol_editor import Checked
from protobench.application.settings.app_keys import PROTOCOL_STAGE
from protobench.presentation.context import UiContext

STAGES = ("fields", "length_crc", "escaping", "wire")
DIRECTIONS = ("request", "response")
EMPTY = QModelIndex()
type Index = QModelIndex | QPersistentModelIndex


class Bytes(QAbstractTableModel):
    def __init__(self, ctx: UiContext, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self.result = Checked("", ())
        self.payload = b""
        self.traced = False

    def rowCount(self, parent: Index = EMPTY) -> int:
        return 0 if parent.isValid() else (len(self.payload) + 15) // 16

    def columnCount(self, parent: Index = EMPTY) -> int:
        return 0 if parent.isValid() else min(16, len(self.payload))

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        pos = index.row() * 16 + index.column()
        if not index.isValid() or not 0 <= pos < len(self.payload):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{self.payload[pos]:02X}"
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignCenter
        if self.traced:
            origin = self.result.frame.origins[pos]
            if role == Qt.ItemDataRole.ToolTipRole:
                return self.ctx.t(
                    "editor.origin",
                    index=pos,
                    block=origin.block,
                    scope=self.ctx.t("editor.scope." + origin.scope),
                    stage=self.ctx.t("editor.trace." + origin.stage),
                    rule=origin.rule or "",
                )
            if role == Qt.ItemDataRole.ForegroundRole:
                key = (
                    origin.kind
                    if origin.kind in ("length", "checksum", "code", "address")
                    else "payload"
                )
                if origin.kind == "const" and origin.scope != "command":
                    if origin.block == self.result.frame.origins[0].block:
                        key = "prefix"
                    elif origin.block == self.result.frame.origins[-1].block:
                        key = "suffix"
                return QColor(self.ctx.themes.theme.colors["danger" if origin.rule else key])
        return None

    def show(self, result: Checked, stage: int) -> None:
        self.beginResetModel()
        self.result = result
        self.traced = stage == 3
        snapshots = {s.stage: s.data for s in result.frame.stages}
        self.payload = snapshots.get(
            ("computed", "framed", "escape", "wire")[stage], result.frame.wire
        )
        self.endResetModel()


class Preview(QFrame):
    def __init__(self, ctx: UiContext, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("blocks_strip")
        self.setProperty("role", "card")
        self.title = QLabel(self)
        self.stage = QComboBox(self)
        self.direction = QComboBox(self)
        self.variant = QComboBox(self)
        self.variant.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.variant.hide()
        self.hint = QLabel(self)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setProperty("role", "muted")
        self.hint.setWordWrap(True)
        self.view = QTableView(self)
        self.model = Bytes(ctx, self)
        self.view.setModel(self.model)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setShowGrid(False)
        self.view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.view.horizontalHeader().hide()
        self.view.verticalHeader().hide()
        self.view.horizontalHeader().setDefaultSectionSize(
            self.view.fontMetrics().horizontalAdvance("00  ")
        )
        self.view.verticalHeader().setDefaultSectionSize(self.view.fontMetrics().height() * 3 // 2)
        self.view.setMinimumHeight(self.view.fontMetrics().height() * 3)
        head = QHBoxLayout()
        head.addWidget(self.title)
        head.addWidget(self.direction)
        head.addWidget(self.stage)
        head.addWidget(self.variant)
        head.addStretch()
        layout = QVBoxLayout(self)
        layout.addLayout(head)
        layout.addWidget(self.view)
        layout.addWidget(self.hint)
        self.result = Checked("", ())
        saved = ctx.settings.get(PROTOCOL_STAGE)
        self.retranslate()
        self.stage.setCurrentIndex(saved)
        self.refresh()
        self.stage.currentIndexChanged.connect(self.refresh)
        self.stage.currentIndexChanged.connect(
            lambda: self.ctx.settings.set(PROTOCOL_STAGE, self.stage.currentIndex())
        )
        self.direction.currentIndexChanged.connect(self.refresh)

    def retranslate(self) -> None:
        t = self.ctx.t
        for combo, namespace, choices in (
            (self.direction, "direction", DIRECTIONS),
            (self.stage, "stage", STAGES),
        ):
            for i, key in enumerate(choices):
                if combo.count() <= i:
                    combo.addItem("")
                combo.setItemText(i, t("blocks." + namespace + "." + key))
            combo.setAccessibleName(t("blocks.title"))
            combo.setMinimumContentsLength(
                max(len(combo.itemText(i)) for i in range(combo.count()))
            )
        self.view.setAccessibleName(t("blocks.title"))
        self.variant.setAccessibleName(t("editor.variants"))
        self.variant.setMinimumContentsLength(len(t("editor.choose_variant")))
        if self.variant.count():
            self.variant.setItemText(0, t("editor.choose_variant"))
        self.refresh()

    def update_frame(self, result: Checked | None) -> None:
        self.result = result or Checked("", ())
        self.refresh()

    def refresh(self) -> None:
        t = self.ctx.t
        self.variant.setToolTip(self.variant.currentText())
        stage = self.stage.currentIndex()
        self.model.show(self.result, stage)
        reply = self.direction.currentIndex() == 1
        self.stage.setEnabled(not reply)
        active = not reply and bool(self.model.payload)
        self.title.setText(
            t("editor.bytes", n=len(self.model.payload)) if active else t("blocks.title")
        )
        self.view.setMaximumHeight(
            self.view.fontMetrics().height() * (3 if self.model.rowCount() < 2 else 5)
        )
        self.view.setVisible(active)
        self.hint.setVisible(not active)
        if self.variant.count() and self.variant.currentData() is None:
            text = t("editor.variant_pending")
        elif reply:
            text = " · ".join(self.result.reply[:10]) or t("editor.no_reply")
        elif self.result.issues and not self.result.digest:
            text = self.ctx.issue_text(self.result.issues[0])
        elif self.result.frame.issues:
            text = self.ctx.issue_text(self.result.frame.issues[0])
        else:
            text = t("blocks.empty")
        self.hint.setText(text[:300])
