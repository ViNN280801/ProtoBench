"""Command rows are views of the current draft. Sorting the header never changes IDs."""

from __future__ import annotations

from functools import partial
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QPoint,
    QAbstractItemModel,
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QDropEvent, QFont, QKeyEvent, QKeySequence, QStandardItem
from PySide6.QtWidgets import (
    QAbstractItemView,
    QMenu,
    QTableView,
    QWidget,
    QStyledItemDelegate,
    QLineEdit,
    QStyleOptionViewItem,
)

from protobench_ui.application.protocol_editor import Draft, Row, read
from protobench_ui.application.settings.app_keys import PROTOCOL_COLUMNS
from protobench_storage.formats.descriptors import Tree
from protobench_ui.presentation.context import UiContext

COLUMNS = (
    "problem",
    "name",
    "group",
    "request",
    "params",
    "response",
    "timeout",
    "retries",
    "after",
    "overrides",
    "description",
)
WIDTHS = (4, 20, 14, 21, 16, 20, 13, 11, 15, 13, 32)
TIMES = {
    "timeout": "response_timeout_ms",
    "retries": "retries",
    "after": "after_ms",
    "interval": "min_interval_ms",
    "inter_byte": "inter_byte_ms",
}
EMPTY = QModelIndex()
type Index = QModelIndex | QPersistentModelIndex
Role = Qt.ItemDataRole
Flag = Qt.ItemFlag


def path(row: Row, column: str) -> str:
    if column in TIMES:
        return ("overrides.settings." if row.section else "defaults.") + "timing." + TIMES[column]
    return ("" if row.section else "protocol.") + ("code" if column == "request" else column)


def parse(column: str, text: str) -> str | int | None:
    if column in TIMES:
        text = text.strip()
        if text.isascii() and text.isdigit() and len(text) < 16:
            return int(text)
    if column == "request":
        try:
            return bytes.fromhex(text).hex(" ").upper()
        except ValueError:
            return text
    return text if text or column == "name" else None


def summary(command: Tree) -> str:
    parts = [command.get("code", "")]
    for block in command.get("payload", ())[:16]:
        if block["kind"] in ("raw", "const"):
            parts.append(str(block.get("bytes", "")))
        elif block["kind"] == "field" and isinstance(block.get("param"), str):
            parts.append("{" + block["param"] + ":" + block["type"] + "}")
        else:
            parts.append("{" + block["id"] + "}")
    return " ".join(parts).strip()


class Commands(QAbstractTableModel):
    def __init__(
        self, ctx: UiContext, draft: Draft, change: Callable[[Row, str, Any], None], parent: QWidget
    ):
        super().__init__(parent)
        self.ctx = ctx
        self.rows: list[Row] = []
        self.records: dict[Row, Tree] = {}
        self.marks: dict[Row, str] = {}
        self.change = change
        self.variant: str | None = None
        self.reset(draft, "")

    def reset(self, draft: Draft, query: str) -> None:
        self.beginResetModel()
        self.draft = draft
        self.records = {Row(): draft.record(Row())["protocol"]}
        self.rows = [Row()]
        for section in ("groups", "commands"):
            for item in draft.items(section):
                row = Row(section, item["id"])
                self.records[row] = item
                if not query or query.casefold() in self._search(row, item):
                    self.rows.append(row)
        self.endResetModel()

    def _search(self, row: Row, item: Tree) -> str:
        if row.section == "groups":
            return " ".join((item["id"], item["name"], item.get("description", ""))).casefold()
        group = self.records.get(Row("groups", item.get("group", "")), {})
        return " ".join(
            (
                item["id"],
                item["name"],
                item.get("description", ""),
                group.get("name", ""),
                summary(item),
            )
        ).casefold()

    def rowCount(self, parent: Index = EMPTY) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: Index = EMPTY) -> int:
        return len(COLUMNS)

    def horizontalHeaderItem(self, index: int) -> QStandardItem:  # noqa: N802
        label = self.ctx.t("protocol.column." + COLUMNS[index])
        item = QStandardItem(label if index else "")
        item.setToolTip(label)
        return item

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Role.DisplayRole
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(COLUMNS):
            return self.horizontalHeaderItem(section).data(role)
        return None

    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def flags(self, index: Index) -> Flag:
        base = super().flags(index)
        if not index.isValid():
            return base | Flag.ItemIsDropEnabled
        row = self.rows[index.row()]
        if row.section:
            base |= Flag.ItemIsDragEnabled | Flag.ItemIsDropEnabled
        column = COLUMNS[index.column()]
        if (
            column in (*TIMES, "name", "description")
            or column == "request"
            and row.section == "commands"
        ):
            base |= Flag.ItemIsEditable
        return base

    def setData(self, index: Index, value: Any, role: int = Role.EditRole) -> bool:
        if (
            role != Role.EditRole
            or not isinstance(value, str)
            or not self.flags(index) & Flag.ItemIsEditable
        ):
            return False
        column = COLUMNS[index.column()]
        row = self.rows[index.row()]
        if value != self.data(index, Role.EditRole):
            self.change(row, path(row, column), parse(column, value))
        return True

    def _has_overrides(self, item: Tree) -> bool:
        if item.get("overrides"):
            return True
        gid = item.get("group")
        if not gid:
            return False
        group = next((g for g in self.draft.items("groups") if g["id"] == gid), None)
        return bool(group and group.get("overrides"))

    def _value(self, row: Row, column: str, item: Tree) -> str:
        t = self.ctx.t
        if column == "problem":
            return self.marks.get(row, "")
        if column == "name" and row.section != "commands":
            return t("editor.group_row" if row.section else "editor.protocol", name=item["name"])
        if row.section != "commands" and column in ("group", "request", "params", "response"):
            return ""
        if column == "group":
            group = item.get("group", "")
            return str(self.records.get(Row("groups", group), {}).get("name", group))
        if column == "request":
            return summary(item)
        if column == "params":
            return ", ".join(p["id"] for p in item.get("params", ())[:16])
        if column == "response":
            return str(read(item, "response.match.mode") or item.get("await", ""))
        if column == "overrides":
            if not row.section:
                return ""
            return "◆" if self._has_overrides(item) else ""
        if column in TIMES:
            value = read(item if row.section else self.draft.record(row), path(row, column))
            if value is None and row.section:
                value, _ = self.draft.inherited(row, "timing." + TIMES[column], self.variant)
            return "" if value is None else str(value)
        return str(item.get(column, ""))

    def data(self, index: Index, role: int = Role.DisplayRole) -> Any:
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        row = self.rows[index.row()]
        item = self.records[row]
        column = COLUMNS[index.column()]
        if role == Role.EditRole:
            v = read(item if row.section else self.draft.record(row), path(row, column))
            return "" if v is None else str(v)
        if role in (Role.DisplayRole, Role.ToolTipRole):
            value = self._value(row, column, item)
            if role == Role.ToolTipRole:
                return value[:512].replace("<", "&lt;")
            return value[:1024]
        if role == Role.FontRole and row.section != "commands":
            font = QFont()
            font.setBold(True)
            return font
        if role == Role.ForegroundRole and column == "problem" and row in self.marks:
            return QColor(
                self.ctx.themes.theme.colors["danger" if self.marks[row] == "!" else "warn"]
            )
        return None

    def refresh(self, *, marks_only: bool = False) -> None:
        if marks_only:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0))
            return
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(COLUMNS) - 1)
        self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(COLUMNS) - 1))


class CellEditor(QStyledItemDelegate):
    """Qt's default line limit truncates valid descriptions and HEX codes."""

    def createEditor(
        self, parent: QWidget, option: QStyleOptionViewItem, index: Index
    ) -> QLineEdit:
        line = QLineEdit(parent)
        line.setMaxLength(1048576)
        return line

    def setModelData(self, editor: QWidget, model: QAbstractItemModel, index: Index) -> None:
        if isinstance(editor, QLineEdit) and editor.isModified():
            model.setData(index, editor.text(), Role.EditRole)


class Table(QTableView):
    moved = Signal(int, int)
    copy_requested = Signal()
    paste_requested = Signal()

    def __init__(self, ctx: UiContext, model: Commands, parent: QWidget):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("protocol_table")
        self.setModel(model)
        self.setItemDelegate(CellEditor(self))
        self.verticalHeader().hide()
        self.setDragDropOverwriteMode(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.horizontalHeader()
        header.setSectionsMovable(True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_menu)
        self.widths: dict[int, int] = {}
        self.restore()
        header.sectionMoved.connect(self.persist)
        header.sectionResized.connect(self.persist)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        if event.source() is self:
            point = event.position().toPoint()
            target = self.indexAt(point)
            before = target.row()
            if target.isValid() and point.y() > self.visualRect(target).center().y():
                before += 1
            self.moved.emit(self.currentIndex().row(), before)
        # The owner has already pushed one snapshot. Never let Qt delete the source rows.
        event.ignore()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_requested.emit()
        elif event.matches(QKeySequence.StandardKey.Paste):
            self.paste_requested.emit()
        else:
            super().keyPressEvent(event)

    def _show_menu(self, pos: QPoint) -> None:
        self.column_menu().exec(self.horizontalHeader().mapToGlobal(pos))

    def column_menu(self) -> QMenu:
        menu = QMenu(self)
        for i, key in enumerate(COLUMNS):
            action = menu.addAction(self.ctx.t("protocol.column." + key))
            action.setCheckable(True)
            action.setChecked(not self.isColumnHidden(i))
            action.setEnabled(i != 1)
            action.toggled.connect(partial(self.toggle, i))
        menu.aboutToHide.connect(menu.deleteLater)
        return menu

    def toggle(self, i: int, visible: bool) -> None:
        if not self.isColumnHidden(i):
            self.widths[i] = self.columnWidth(i)
        self.setColumnHidden(i, not visible)
        self.persist()

    def persist(self) -> None:
        h = self.horizontalHeader()
        values = tuple(
            f"{i}:{-self.widths.get(i, 0) if self.isColumnHidden(i) else self.columnWidth(i)}"
            for i in (h.logicalIndex(n) for n in range(len(COLUMNS)))
        )
        self.ctx.settings.set(PROTOCOL_COLUMNS, values)

    def restore(self) -> None:
        h = self.horizontalHeader()
        for i, size in enumerate(WIDTHS):
            label = self.ctx.t("protocol.column." + COLUMNS[i]) if i else ""
            self.setColumnWidth(
                i,
                max(
                    self.fontMetrics().averageCharWidth() * size,
                    h.fontMetrics().horizontalAdvance(label) + h.fontMetrics().height() * 2,
                ),
            )
        try:
            saved = [tuple(map(int, v.split(":"))) for v in self.ctx.settings.get(PROTOCOL_COLUMNS)]
            if sorted(i for i, w in saved if abs(w) <= 10000 and (w > 0 or i != 1)) != list(
                range(len(COLUMNS))
            ) or len(saved) != len(COLUMNS):
                return
        except ValueError:
            return
        for n, (i, width) in enumerate(saved):
            h.moveSection(h.visualIndex(i), n)
            if width:
                self.setColumnWidth(i, abs(width))
            if width <= 0:
                self.widths[i] = self.columnWidth(i)
                self.hideColumn(i)
