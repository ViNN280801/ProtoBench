"""Small, newest-first view of a session's exchange on its send page."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_observation.exchange import Exchange
from protobench_ui.presentation.areas.records import Records
from protobench_ui.presentation.context import UiContext

_VISIBLE_ROWS = 6


class ExchangeFeed(QFrame):
    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._format = Records(ctx, self)
        self._signature: tuple[object, ...] = ()
        self.setObjectName("exchange_feed")
        self.setProperty("role", "card")
        self.title = QLabel(self)
        self.title.setProperty("role", "heading")
        self.expand = QToolButton(self)
        self.expand.setProperty("role", "icon")
        self.expand.setObjectName("terminal_exchange_open")
        self.view = QTableWidget(0, 4, self)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setShowGrid(False)
        self.view.verticalHeader().hide()
        self.view.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() * 2)
        self.view.setAlternatingRowColors(True)
        head = self.view.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        head.resizeSection(0, self.fontMetrics().averageCharWidth() * 22)
        head.resizeSection(1, self.fontMetrics().averageCharWidth() * 17)
        head.resizeSection(3, self.fontMetrics().averageCharWidth() * 10)
        head.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.view.setMinimumHeight(self.fontMetrics().height() * 5)
        self.empty = QLabel(self)
        self.empty.setProperty("role", "muted")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header = QHBoxLayout()
        header.addWidget(self.title, 1)
        header.addWidget(self.expand)
        box = QVBoxLayout(self)
        box.addLayout(header)
        self.view.hide()
        box.addWidget(self.view, 1)
        box.addWidget(self.empty, 1)
        self.retranslate()

    def retranslate(self) -> None:
        t = self._ctx.t
        self.title.setText(t("workspace.transfer"))
        self.view.setAccessibleName(self.title.text())
        self.view.setHorizontalHeaderLabels(
            [
                t("exchange.column.time"),
                t("exchange.column.direction"),
                t("workspace.content"),
                t("workspace.bytes"),
            ]
        )
        self.empty.setText(t("exchange.empty"))
        self.expand.setToolTip(t("workspace.open_exchange"))
        self.expand.setAccessibleName(self.expand.toolTip())
        self.expand.setIcon(self._ctx.icons.icon("dock-bottom"))
        self._signature = ()

    def refresh(self, log: Exchange) -> None:
        # Read the cursor without materializing the potentially very long history.
        metadata = log.since(sys.maxsize)
        fmt = self._format
        fmt.options()
        signature = (
            id(log),
            metadata.first,
            metadata.last,
            log.revision,
            fmt.view,
            fmt.clock,
            fmt.time_zone,
            fmt.precision,
            self._ctx.themes.theme.id,
        )
        if signature == self._signature:
            return
        self._signature = signature
        rows = log.since(metadata.last - _VISIBLE_ROWS).records[-_VISIBLE_ROWS:]
        self.view.clearSelection()
        self.view.setRowCount(len(rows))
        self.view.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        colors = self._ctx.themes.theme.colors
        for index, record in enumerate(reversed(rows)):
            fields = (
                fmt.cell(record, 0),
                fmt.cell(record, 2),
                fmt.cell(record, 4),
                str(len(record.raw)),
            )
            for col, value in enumerate(fields):
                item = QTableWidgetItem(value)
                if col == 1:
                    item.setForeground(QColor(colors["danger" if record.error else "accent"]))
                self.view.setItem(index, col, item)
