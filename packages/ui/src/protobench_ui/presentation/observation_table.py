"""Virtual rows and a paged byte inspector for the read-only observation window."""

from __future__ import annotations

from datetime import datetime, UTC, timedelta
from html import escape
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QFontDatabase, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from protobench_observation.exchange import Record
from protobench_observation.observation import Source
from protobench_observation.observation_filters import field_value, transfer_size
from protobench_observation.observation_index import Page
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.settings_window import PathLabel

_COLUMNS = (
    "seq",
    "time",
    "delta",
    "direction",
    "length",
    "data",
    "event",
    "channel",
    "name",
    "manufacturer",
    "model",
    "protocol",
    "command",
    "peer",
    "local",
    "address",
    "vid",
    "pid",
    "serial",
    "tx_ref",
)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_PAGE_SIZE = 4096
_ROOT = QModelIndex()
_NO_SOURCE = Source("", "")


def stamp(wall_ns: int) -> str:
    instant = _EPOCH + timedelta(microseconds=wall_ns // 1000)
    return instant.isoformat(sep=" ", timespec="milliseconds")[:-6]


def channel_name(ctx: UiContext, source: Source, row: Record) -> str:
    if source.origin == "pcapng" and source.protocol == "TCP":
        return source.protocol
    return ctx.t(f"connection.kind.{row.channel.value}")


def _hidden(source: Source, row: Record) -> bool:
    return source.coverage == "metadata" and not row.raw and transfer_size(source, row) != 0


def _route(ctx: UiContext, source: Source, row: Record) -> str:
    if row.direction == "event":
        return ""
    if source.origin == "USBPcap":
        if row.direction == "tx":
            return ctx.t("observation.usb_request", endpoint=row.peer)
        status = dict(row.args).get("status") or ctx.t("observation.unknown")
        return ctx.t("observation.usb_completion", endpoint=row.peer, status=status)
    if row.local and row.peer:
        start, end = (row.local, row.peer) if row.direction == "tx" else (row.peer, row.local)
        return ctx.t("observation.route", start=start, end=end)
    return ""


class ObservationTable(QAbstractTableModel):
    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.rows: tuple[Record, ...] = ()
        self.source = _NO_SOURCE
        self._revision = -1
        self.direction_icons = False

    def update_page(self, page: Page | None) -> None:
        old = len(self.rows)
        if page is not None and self._revision == page.revision and self.rows == page.rows:
            return
        if (
            page is not None
            and self._revision == page.revision
            and old
            and len(page.rows) > old
            and self.rows[0] is page.rows[0]
        ):
            self.beginInsertRows(QModelIndex(), old, len(page.rows) - 1)
            self.rows = page.rows
            self.endInsertRows()
            return
        self.beginResetModel()
        self.rows = page.rows if page else ()
        self.source = page.source if page else _NO_SOURCE
        self._revision = page.revision if page else -1
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(_COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if (
            orientation != Qt.Orientation.Horizontal
            or role != Qt.ItemDataRole.DisplayRole
            or not 0 <= section < len(_COLUMNS)
        ):
            return None
        field = _COLUMNS[section]
        if field in ("seq", "time", "delta", "direction", "length", "data", "event"):
            return self.ctx.t(f"observation.column.{field}")
        return self.ctx.t(f"observation.filter.field.{field}")

    def rule_at(self, index: QModelIndex) -> tuple[str, str] | None:
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        field = _COLUMNS[index.column()]
        if field in ("seq", "time"):
            return None
        if field == "data" and (len(row.raw) > _PAGE_SIZE or _hidden(self.source, row)):
            return None
        return field, field_value(field, self.source, row)

    def _bytes(self, row: Record) -> str:
        if row.raw:
            return row.raw[:64].hex(" ").upper() + (" ..." if len(row.raw) > 64 else "")
        if self.source.origin == "USBPcap" and row.direction != "event":
            if _hidden(self.source, row):
                return self.ctx.t("observation.metadata")
            return self.ctx.t("observation.no_payload")
        return ""

    def _decoration(self, row: Record, field: str, role: int) -> Any:
        if self.direction_icons and field == "direction" and role == Qt.ItemDataRole.DecorationRole:
            if row.direction in ("tx", "rx"):
                return self.ctx.icons.mark(row.direction)
        return None

    def data(
        self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        field = _COLUMNS[index.column()]
        if role != Qt.ItemDataRole.DisplayRole:
            return self._decoration(row, field, role)
        if field == "time":
            return stamp(row.wall_ns)
        if field == "seq":
            return str(row.seq)
        if field == "direction":
            return self.ctx.t(f"observation.direction.{row.direction}")
        if field == "data":
            return self._bytes(row)
        if field == "event":
            if row.event in ("observation.ready", "observation.lost", "observation.interrupted"):
                count = dict(row.args).get("count", "")
                return (self.ctx.t(row.event) + " " + count).strip()
            return (
                row.problem or row.event or (self.ctx.t("observation.error") if row.error else "")
            )
        if field == "channel":
            return channel_name(self.ctx, self.source, row)
        return field_value(field, self.source, row) or self.ctx.t("observation.unknown")


class Inspector(QWidget):
    """Render bounded pages of plain text, even when the captured data looks like HTML."""

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._row: Record | None = None
        self._source = _NO_SOURCE
        self._offset = 0
        self._workspace = False
        self._layout = layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.route = PathLabel("", self)
        layout.addWidget(self.route)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.previous = QPushButton(self)
        self.next_page = QPushButton(self)
        self.position = QLabel(self)
        controls.addWidget(self.previous)
        controls.addWidget(self.position, 1)
        controls.addWidget(self.next_page)
        self.fields = QComboBox(self)
        self.fields.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        layout.addWidget(self.fields)
        self.hex_view = QPlainTextEdit(self)
        self.text = QPlainTextEdit(self)
        for view in (self.hex_view, self.text):
            view.setReadOnly(True)
            view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            layout.addWidget(view, 1)
        self.previous.clicked.connect(lambda: self._page(self._offset - _PAGE_SIZE))
        self.next_page.clicked.connect(lambda: self._page(self._offset + _PAGE_SIZE))
        self.fields.activated.connect(self._highlight)
        self.retranslate()

    def prepare_workspace(self) -> None:
        self._workspace = True
        for view in (self.text, self.hex_view):
            view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
            view.setMinimumHeight(2 * view.fontMetrics().lineSpacing())
        self._layout.removeWidget(self.text)
        self._layout.insertWidget(self._layout.indexOf(self.hex_view), self.text, 1)
        self.display(self._row, self._source)

    def retranslate(self) -> None:
        self.previous.setText(self.ctx.t("observation.previous"))
        self.next_page.setText(self.ctx.t("observation.next"))
        self.text.setPlaceholderText(self.ctx.t("observation.text"))
        self.display(self._row, self._source)

    def display(self, row: Record | None, source: Source = _NO_SOURCE) -> None:
        self._row, self._source = row, source
        route = _route(self.ctx, source, row) if row else ""
        self.route.setText(route)
        self.route.setToolTip(escape(route))
        self.route.setVisible(bool(route))
        hint = "observation.hex"
        if row and row.direction != "event" and not row.raw:
            hint = "observation.mouse" if _hidden(source, row) else "observation.no_payload"
        self.hex_view.setPlaceholderText(self.ctx.t(hint))
        self.fields.clear()
        self.fields.addItem(self.ctx.t("observation.fields"))
        if row is not None:
            values = (
                tuple(value for frame in row.frames for value in frame.decoded)
                if row.frames
                else row.decoded
            )
            for item in values:
                self.fields.addItem(
                    f"{item.path or item.id} = {str(item.value)[:256]} {item.unit or ''}",
                    (item.start, item.end) if row.raw[item.start : item.end] == item.raw else None,
                )
        self.fields.setEnabled(self.fields.count() > 1)
        if self._workspace:
            self.fields.setVisible(self.fields.count() > 1)
            paged = bool(row and len(row.raw) > _PAGE_SIZE)
            for control in (self.previous, self.next_page, self.position):
                control.setVisible(paged)
        self._page(0)

    def _page(self, offset: int) -> None:
        self._offset = offset
        raw = self._row.raw if self._row else b""
        data = raw[offset : offset + _PAGE_SIZE]
        self.previous.setEnabled(offset > 0)
        self.next_page.setEnabled(offset + len(data) < len(raw))
        self.position.setText(f"{offset + bool(data)}-{offset + len(data)} / {len(raw)}")
        self.hex_view.setPlainText(data.hex(" ").upper())
        self.text.setPlainText(data.decode("utf-8", errors="replace"))

    def _highlight(self, index: int) -> None:
        if not index or not self._row:
            return
        span = self.fields.itemData(index)
        if span is None:
            return
        start, end = span
        if 0 <= start < end <= len(self._row.raw):
            self._page((start // _PAGE_SIZE) * _PAGE_SIZE)
            cursor = self.hex_view.textCursor()
            cursor.setPosition((start - self._offset) * 3)
            cursor.setPosition(
                min(_PAGE_SIZE, end - self._offset) * 3 - 1, QTextCursor.MoveMode.KeepAnchor
            )
            self.hex_view.setTextCursor(cursor)
            self.hex_view.setFocus()
