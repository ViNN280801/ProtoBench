"""Interactive block strip: wrapping list model, token delegate and keyboard canvas."""

from __future__ import annotations

import html
from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import (
    QAbstractItemModel,
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFontDatabase,
    QFontMetrics,
    QKeyEvent,
    QPainter,
    QPen,
    QPolygon,
)
from PySide6.QtWidgets import (
    QStyle,
    QAbstractItemView,
    QFrame,
    QLineEdit,
    QMenu,
    QListView,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)
from PySide6.QtCore import QMimeData

from protobench_ui.application.frame_blocks import format_hex
from protobench_frames.model.layout import MAX_FRAME
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.viewmodels.frame_blocks import BlockCell, CanvasView

MIME_TYPE = "application/x-protobench-block"
HEX_EDITABLE = ("const", "raw", "field", "address")
RULE_FOR_STAGE = ("logical", "framed", "wire", "wire")
KIND_TOKENS = {
    "const": "prefix",
    "raw": "payload",
    "field": "code",
    "address": "address",
    "code": "code",
    "payload": "payload",
    "length": "length",
    "checksum": "checksum",
    "bits": "accent",
}
EMPTY_INDEX = QModelIndex()
type Index = QModelIndex | QPersistentModelIndex


class BlockListModel(QAbstractListModel):
    """List model over Qt-free block cells. MIME carries plain UTF-8 block ids only."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.cells: tuple[BlockCell, ...] = ()
        self.read_only = False
        self.tip_for: Callable[[BlockCell], str] = lambda cell: cell.id

    def set_view(self, view: CanvasView) -> None:
        self.beginResetModel()
        self.cells = view.cells
        self.read_only = view.read_only
        self.endResetModel()

    def rowCount(self, parent: Index = EMPTY_INDEX) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.cells)

    def flags(self, index: Index) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        base = (
            Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDropEnabled
        )
        if self.read_only:
            return base
        flags = base | Qt.ItemFlag.ItemIsDragEnabled
        if self.cells[index.row()].kind in HEX_EDITABLE:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.cells):
            return None
        cell = self.cells[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return cell.id
        if role == Qt.ItemDataRole.ToolTipRole:
            return self.tip_for(cell)
        return None

    def mimeTypes(self) -> list[str]:  # noqa: N802
        return [MIME_TYPE]

    def mimeData(self, indexes: Sequence[QModelIndex]) -> QMimeData:  # noqa: N802
        mime = QMimeData()
        block_id = ""
        for index in indexes:
            if index.isValid() and 0 <= index.row() < len(self.cells):
                block_id = self.cells[index.row()].id
                break
        mime.setData(MIME_TYPE, block_id.encode("utf-8"))
        mime.setText(block_id)
        return mime

    def supportedDropActions(self) -> Qt.DropAction:  # noqa: N802
        return Qt.DropAction.MoveAction

    def supportedDragActions(self) -> Qt.DropAction:  # noqa: N802
        return Qt.DropAction.MoveAction

    def cell(self, row: int) -> BlockCell | None:
        return self.cells[row] if 0 <= row < len(self.cells) else None

    def row_of(self, block_id: str) -> int:
        return next((i for i, c in enumerate(self.cells) if c.id == block_id), -1)


class _HexLineEdit(QLineEdit):
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        super().keyPressEvent(event)
        event.accept()


class BlockDelegate(QStyledItemDelegate):
    """Paints tinted cards, dashed/solid state, source badge, hex tokens and rule hatch."""

    byteClicked = Signal(str, int)
    hexCommitted = Signal(str, str)

    def __init__(self, ctx: UiContext, canvas: BlockCanvas) -> None:
        super().__init__(canvas)
        self.ctx = ctx
        self.canvas = canvas

    def _mono_metrics(self) -> QFontMetrics:
        return QFontMetrics(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))

    def _token_items(self, cell: BlockCell) -> list[int | None]:
        data = cell.data
        if len(data) > 16 and cell.id not in self.canvas.expanded_blocks:
            indices = sorted(
                {0, 1, 2, 3, len(data) - 4, len(data) - 3, len(data) - 2, len(data) - 1}
            )
            return [*indices[:4], -1, *indices[4:]]
        return list(range(len(data)))

    def _metrics(self) -> tuple[int, int, int, int, int, int]:
        fm = self._mono_metrics()
        pad = max(2, fm.height() // 5)
        line_h = fm.height() + 2
        tok_w = fm.horizontalAdvance("00") + 2 * fm.height() // 5
        gap = max(2, fm.height() // 8)
        summary_h = fm.height() if fm.height() else 16
        return pad, line_h, tok_w, gap, summary_h, fm.horizontalAdvance("00")

    def _item_widths(self, items: list[int | None]) -> list[int]:
        _, _, tok_w, _, _, _ = self._metrics()
        return [tok_w * 2 if item is None else tok_w for item in items]

    def _pack_rows(
        self, items: list[int | None], avail_w: int
    ) -> list[list[tuple[int | None, int]]]:
        _, _, _, gap, _, _ = self._metrics()
        rows: list[list[tuple[int | None, int]]] = []
        current: list[tuple[int | None, int]] = []
        used = 0
        count_in_row = 0
        for item, width in zip(items, self._item_widths(items), strict=True):
            need = width if not current else width + gap
            if current and (used + need > avail_w or count_in_row >= 16):
                rows.append(current)
                current = []
                used = 0
                count_in_row = 0
            current.append((item, width))
            used += need
            count_in_row += 1 if item is not None else 0
        if current or not rows:
            rows.append(current)
        return rows

    def _token_rects(self, cell: BlockCell, rect: QRect) -> list[tuple[int | None, QRect]]:
        pad, line_h, tok_w, gap, _, _ = self._metrics()
        items = self._token_items(cell)
        avail_w = max(tok_w, rect.width() - 2 * pad)
        rows = self._pack_rows(items, avail_w)
        out: list[tuple[int | None, QRect]] = []
        y = rect.top() + pad + line_h + gap
        for row_items in rows:
            x = rect.left() + pad
            for item, width in row_items:
                out.append((item, QRect(x, y, width, line_h - 2)))
                x += width + gap
            y += line_h
        return out

    def _height(self, cell: BlockCell, width: int) -> int:
        pad, line_h, _, _, summary_h, _ = self._metrics()
        items = self._token_items(cell)
        n_rows = len(self._pack_rows(items, max(40, width - 2 * pad)))
        body_h = n_rows * line_h if items else line_h
        extra = summary_h + 2 if cell.kind in ("field", "address") and cell.summary else 0
        return pad * 2 + line_h * 2 + 6 + body_h + extra

    def sizeHint(self, option: QStyleOptionViewItem, index: Index) -> QSize:
        cell = self.canvas.list_model.cell(index.row())
        if cell is None:
            return QSize(120, self._metrics()[1] * 3)
        avail = max(140, self.canvas.viewport().width() - 16)
        _, _, tok_w, gap, _, _ = self._metrics()
        items = self._token_items(cell)
        natural = sum(self._item_widths(items)) + gap * max(0, len(items) - 1) + 8
        header_need = self._header_width(cell)
        width = min(avail, max(min(natural, avail), min(header_need, avail), tok_w * 4))
        return QSize(int(width), self._height(cell, int(width)))

    def _header_width(self, cell: BlockCell) -> int:
        t = self.ctx.t
        text = f"{t('blocks.kind.' + cell.kind)} · {cell.id}"
        fm = self._mono_metrics()
        return fm.horizontalAdvance(text) + fm.horizontalAdvance(cell.id) * 2 + 24

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: Index) -> None:
        cell = self.canvas.list_model.cell(index.row())
        if cell is None:
            return
        colors = self.ctx.themes.theme.colors
        base = self.ctx.themes.base
        styled: Any = option
        rect = styled.rect.adjusted(1, 1, -2, -2)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(rect, QColor(colors["base"]))

        width = (
            base.focus_px
            if (cell.overridden or styled.state & QStyle.StateFlag.State_Selected)
            else 1
        )
        style = (
            Qt.PenStyle.SolidLine
            if (cell.overridden or styled.state & QStyle.StateFlag.State_Selected)
            else Qt.PenStyle.DashLine
        )
        border_color = (
            colors["highlight"]
            if styled.state & QStyle.StateFlag.State_Selected
            else colors["accent" if cell.overridden else "ctl"]
        )
        painter.setPen(QPen(QColor(border_color), width, style))
        painter.drawRect(rect)

        pad, line_h, _, gap, _, _ = self._metrics()
        if cell.covered:
            painter.fillRect(
                QRect(rect.left() + 2, rect.top() + 2, rect.width() - 4, max(3, pad)),
                QColor(colors["accent"]),
            )
            painter.setPen(QPen(QColor(border_color), width, style))
            painter.drawRect(rect)

        fm = self._mono_metrics()
        t = self.ctx.t
        kind_label = t("blocks.kind." + cell.kind)
        title = f"{kind_label} · {cell.id}"
        if not cell.enabled:
            title = f"{title} ({t('blocks.disabled')})"
        letter = t(
            "blocks.letter."
            + (
                cell.scope
                if cell.scope in ("protocol", "variant", "group", "command", "send")
                else "protocol"
            )
        )
        pill_w = fm.horizontalAdvance(letter) * 2 + pad * 2
        pill = QRect(rect.right() - pad - pill_w, rect.top() + pad, pill_w, line_h - 2)
        left_rect = QRect(
            rect.left() + pad + 2,
            rect.top() + pad,
            max(10, pill.left() - rect.left() - 3 * pad),
            line_h - 2,
        )

        painter.setFont(painter.font())
        title_color = (
            colors[KIND_TOKENS.get(cell.kind, "accent")] if cell.enabled else colors["muted_text"]
        )
        painter.setPen(QColor(title_color))
        title = fm.elidedText(title, Qt.TextElideMode.ElideRight, left_rect.width())
        painter.drawText(
            left_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), title
        )

        if cell.overridden:
            cx = pill.left() - gap - fm.height() // 3
            cy = pill.center().y()
            r = max(3, fm.height() // 5)
            diamond = QPolygon(
                [QPoint(cx, cy - r), QPoint(cx + r, cy), QPoint(cx, cy + r), QPoint(cx - r, cy)]
            )
            painter.setBrush(QColor(colors["accent"]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(diamond)
            painter.setBrush(Qt.BrushStyle.NoBrush)

        painter.setPen(QPen(QColor(colors["ctl"]), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(pill)
        painter.setPen(QColor(colors["text"]))
        painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), letter)

        token_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        painter.setFont(token_font)
        rects = self._token_rects(cell, rect)
        for local_idx, box in rects:
            if local_idx is None or local_idx < 0:
                painter.setPen(QColor(colors["muted_text"]))
                hidden = max(0, len(cell.data) - 8)
                painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), f"+{hidden}")
                continue
            if 0 <= local_idx < len(cell.data):
                byte_text = f"{cell.data[local_idx]:02X}"
                if local_idx < len(cell.rules) and cell.rules[local_idx]:
                    painter.save()
                    painter.setClipRect(box)
                    painter.fillRect(box, QColor(colors["highlight_soft"]))
                    hatch = QPen(QColor(colors["warn"]), 1)
                    painter.setPen(hatch)
                    step = max(4, fm.height() // 3)
                    for offset in range(-box.height(), box.width() + box.height(), step):
                        painter.drawLine(
                            box.left() + offset,
                            box.bottom(),
                            box.left() + offset + box.height(),
                            box.top(),
                        )
                    painter.restore()
                    painter.setPen(QColor(colors["text"]))
                else:
                    painter.setPen(QColor(colors["text"]))
                if cell.enabled and cell.start + local_idx == self.canvas.byte_cursor:
                    painter.setPen(QPen(QColor(colors["highlight"]), base.focus_px))
                    painter.drawRect(box.adjusted(-1, -1, 0, 0))
                    painter.setPen(QColor(colors["text"]))
                painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), byte_text)

        if cell.kind in ("field", "address") and cell.summary:
            last_bottom = max((box.bottom() for _, box in rects), default=rect.top() + line_h)
            sum_rect = QRect(
                rect.left() + pad + 2, last_bottom + 3, rect.width() - 2 * pad - 4, fm.height()
            )
            painter.setPen(QColor(colors["muted_text"]))
            summary = fm.elidedText(cell.summary, Qt.TextElideMode.ElideRight, sum_rect.width())
            painter.drawText(
                sum_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), summary
            )
        painter.restore()

    def createEditor(self, parent: QWidget, option: QStyleOptionViewItem, index: Index) -> QWidget:  # noqa: N802
        editor = _HexLineEdit(parent)
        editor.setObjectName("block_hex_editor")
        editor.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        editor.setMaxLength(MAX_FRAME * 4 + 16)
        return editor

    def setEditorData(self, editor: QWidget, index: Index) -> None:  # noqa: N802
        cell = self.canvas.list_model.cell(index.row())
        if isinstance(editor, QLineEdit) and cell is not None:
            initial = format_hex(cell.logical)
            editor.setToolTip(self.ctx.t("blocks.field.hex_tip"))
            editor.setProperty("initial_hex", initial)
            editor.setText(initial)
            editor.selectAll()

    def setModelData(self, editor: QWidget, model: QAbstractItemModel, index: Index) -> None:  # noqa: N802
        cell = self.canvas.list_model.cell(index.row())
        if (
            isinstance(editor, QLineEdit)
            and cell is not None
            and editor.text() != editor.property("initial_hex")
        ):
            editor.setProperty("initial_hex", editor.text())
            self.hexCommitted.emit(cell.id, editor.text())

    def updateEditorGeometry(
        self, editor: QWidget, option: QStyleOptionViewItem, index: Index
    ) -> None:  # noqa: N802
        pad = self._metrics()[0]
        styled: Any = option
        editor.setGeometry(styled.rect.adjusted(pad, pad, -pad, -pad))

    def editorEvent(
        self, event: Any, model: Any, option: QStyleOptionViewItem, index: Index
    ) -> bool:
        if (
            event.type() == event.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            cell = self.canvas.list_model.cell(index.row())
            if cell is not None:
                styled: Any = option
                pos = (
                    event.position().toPoint()
                    if hasattr(event, "position")
                    else styled.rect.center()
                )
                for local_idx, box in self._token_rects(cell, styled.rect):
                    if local_idx is not None and local_idx >= 0 and box.contains(pos):
                        self.byteClicked.emit(cell.id, cell.start + local_idx)
                        break
        return False


class BlockCanvas(QListView):
    """Interactive block strip with wrapping cards, full keyboard map and safe DnD."""

    blockSelected = Signal(str)
    moveRequested = Signal(str, object)
    hexCommitted = Signal(str, str)
    byteRuleTyped = Signal(int, int, str)
    byteRuleRefused = Signal(str)
    actionRequested = Signal(str)
    bytePending = Signal(str)

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("block_canvas")
        self.list_model = BlockListModel(self)
        self.list_model.tip_for = self._cell_tooltip
        self.setModel(self.list_model)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))

        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setUniformItemSizes(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSpacing(max(2, self.fontMetrics().height() // 5))
        self.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)

        self.delegate = BlockDelegate(ctx, self)
        self.setItemDelegate(self.delegate)
        self.delegate.byteClicked.connect(self._byte_clicked)
        self.delegate.hexCommitted.connect(self.hexCommitted)

        self.byte_cursor = 0
        self.selected_id = ""
        self.stage_index = 3
        self.expanded_blocks: set[str] = set()
        self._byte_buffer = ""
        self._stage_len = 0
        self._click_row: int | None = None
        self._click_byte: int | None = None
        self.selectionModel().currentRowChanged.connect(self._current_row_changed)
        self.ctx.themes.changed.connect(self.viewport().update)
        self.setMinimumHeight(self.fontMetrics().height() * 4)
        self.context_menu = QMenu(self)
        self.context_edit = QAction(self.context_menu)
        self.context_expand = QAction(self.context_menu)
        self.context_split = QAction(self.context_menu)
        self.context_merge = QAction(self.context_menu)
        self.context_remove = QAction(self.context_menu)
        for action in (
            self.context_edit,
            self.context_expand,
            self.context_split,
            self.context_merge,
            self.context_remove,
        ):
            self.context_menu.addAction(action)
        self.context_edit.triggered.connect(self.open_hex_editor)
        self.context_expand.triggered.connect(self._toggle_expand_selected)
        self.context_split.triggered.connect(lambda: self.actionRequested.emit("split"))
        self.context_merge.triggered.connect(lambda: self.actionRequested.emit("merge"))
        self.context_remove.triggered.connect(lambda: self.actionRequested.emit("remove"))
        self.retranslate()

    def _toggle_expand_selected(self) -> None:
        cell = self.selected_cell()
        if cell is None:
            return
        if cell.id in self.expanded_blocks:
            self.expanded_blocks.discard(cell.id)
        else:
            self.expanded_blocks.add(cell.id)
        self.doItemsLayout()
        self.viewport().update()
        self._update_context_actions()

    def _update_context_actions(self) -> None:
        cell = self.selected_cell()
        long_block = cell is not None and len(cell.data) > 16
        expanded = cell is not None and cell.id in self.expanded_blocks
        self.context_expand.setEnabled(bool(long_block and not self.list_model.read_only))
        self.context_expand.setText(
            self.ctx.t("blocks.action.collapse" if expanded else "blocks.action.expand")
        )

    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        index = self.indexAt(event.pos())
        if index.isValid():
            self.select_block(self.list_model.cells[index.row()].id)
        self._update_context_actions()
        self.context_menu.exec(event.globalPos())

    @property
    def byte_buffer(self) -> str:
        return self._byte_buffer

    def retranslate(self) -> None:
        t = self.ctx.t
        self.setToolTip(t("blocks.shortcuts"))
        self.setAccessibleName(t("blocks.title"))
        self.setAccessibleDescription(t("blocks.shortcuts"))
        self.list_model.tip_for = self._cell_tooltip
        if hasattr(self, "context_menu"):
            self.context_edit.setText(t("blocks.field.hex"))
            self.context_edit.setToolTip(t("blocks.field.hex"))
            self.context_split.setText(t("blocks.action.split"))
            self.context_merge.setText(t("blocks.action.merge"))
            self.context_remove.setText(t("blocks.action.remove"))
            self._update_context_actions()
        self.viewport().update()

    def _cell_tooltip(self, cell: BlockCell) -> str:
        t = self.ctx.t
        state_key = "blocks.state.inherited" if not cell.overridden else "blocks.state.overridden"
        scope_key = "editor.scope." + (
            cell.scope
            if cell.scope in ("protocol", "variant", "group", "command", "send")
            else "protocol"
        )
        props = ", ".join(cell.overridden_props) if cell.overridden_props else cell.summary
        tip = t(
            "blocks.card_tip",
            kind=html.escape(t("blocks.kind." + cell.kind), quote=True),
            id=html.escape(cell.id, quote=True),
            state=html.escape(t(state_key), quote=True),
            source=html.escape(t(scope_key), quote=True),
            detail=html.escape(props, quote=True),
        )
        extra: list[str] = []
        if cell.origin_counts:
            sources = ", ".join(
                t("blocks.scope_count", scope=t("editor.scope." + sc), count=n)
                for sc, n in cell.origin_counts
            )
            extra.append(t("blocks.byte_sources", sources=sources))
        if cell.provenance:
            items = [
                t(
                    "blocks.byte_rule_tip",
                    index=idx,
                    rule=rule or t("blocks.rule.escape_name"),
                    scope=t("editor.scope." + sc),
                )
                for idx, sc, rule in cell.provenance[:16]
            ]
            extra.append(", ".join(items))
        if extra:
            tip += "<br>" + html.escape(" | ".join(extra))
        return tip

    def set_view(self, view: CanvasView, stage_index: int | None = None) -> None:
        if stage_index is not None:
            self.stage_index = stage_index
        self.list_model.set_view(view)
        self._stage_len = len(view.stage_data)
        self.byte_cursor = max(0, min(self.byte_cursor, max(0, self._stage_len - 1)))
        if self.selected_id and self.list_model.row_of(self.selected_id) < 0:
            self.selected_id = ""
        if self.selected_id:
            row = self.list_model.row_of(self.selected_id)
            self.setCurrentIndex(self.list_model.index(row, 0))
        self.viewport().update()

    def cell_at_row(self, row: int) -> BlockCell | None:
        return self.list_model.cell(row)

    def selected_cell(self) -> BlockCell | None:
        return next((c for c in self.list_model.cells if c.id == self.selected_id), None)

    def select_block(self, block_id: str) -> bool:
        row = self.list_model.row_of(block_id)
        if row < 0:
            return False
        index = self.list_model.index(row, 0)
        self.setCurrentIndex(index)
        self.selected_id = block_id
        cell = self.list_model.cells[row]
        if not (
            0 <= self.byte_cursor < self._stage_len
            and cell.start <= self.byte_cursor < cell.start + len(cell.data)
        ):
            if self._click_byte is None:
                self.byte_cursor = cell.start if cell.data else self.byte_cursor
        self.blockSelected.emit(block_id)
        self.viewport().update()
        return True

    def update_byte_cursor(self, pos: int) -> None:
        limit = max(0, self._stage_len - 1)
        self.byte_cursor = max(0, min(limit, int(pos)))
        for cell in self.list_model.cells:
            if cell.data and cell.start <= self.byte_cursor < cell.start + len(cell.data):
                if cell.id != self.selected_id:
                    self.select_block(cell.id)
                break
        self.viewport().update()

    def _byte_clicked(self, block_id: str, stage_pos: int) -> None:
        row = self.list_model.row_of(block_id)
        self._click_row = row
        self._click_byte = stage_pos
        self.byte_cursor = stage_pos
        self.select_block(block_id)
        self._click_byte = None
        self._click_row = None

    def _current_row_changed(self, current: QModelIndex, previous: QModelIndex) -> None:
        if not current.isValid():
            return
        cell = self.list_model.cell(current.row())
        if cell is None:
            return
        changed = cell.id != self.selected_id
        self.selected_id = cell.id
        if self._click_byte is None and (changed or self._click_row == current.row()):
            self.byte_cursor = cell.start
        if changed:
            self.blockSelected.emit(cell.id)
        self.viewport().update()

    def open_hex_editor(self) -> bool:
        cell = self.selected_cell()
        if cell is None or self.list_model.read_only:
            return False
        if cell.kind not in HEX_EDITABLE:
            self.actionRequested.emit("focus_props")
            return False
        key_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
        return bool(
            self.edit(self.currentIndex(), QAbstractItemView.EditTrigger.EditKeyPressed, key_event)
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self.state() == QAbstractItemView.State.EditingState:
            event.ignore()
            return
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape:
            if self._byte_buffer:
                self._byte_buffer = ""
                self.bytePending.emit("")
            return
        if self._shortcut_key(key, mods) or self._action_key(key, mods):
            return
        if key == Qt.Key.Key_F2:
            self.open_hex_editor()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not self.list_model.read_only:
            self.open_hex_editor()
            return
        if (
            key in (Qt.Key.Key_Left, Qt.Key.Key_Right)
            and mods == Qt.KeyboardModifier.NoModifier
            and self._stage_len
        ):
            self.update_byte_cursor(self.byte_cursor + (-1 if key == Qt.Key.Key_Left else 1))
            return
        super().keyPressEvent(event)

    def _shortcut_key(self, key: int, mods: Qt.KeyboardModifier) -> bool:
        ctrl_shift = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        if (mods & ctrl_shift) == ctrl_shift and not self.list_model.read_only:
            if key == Qt.Key.Key_D:
                self.actionRequested.emit("split")
                return True
            if key == Qt.Key.Key_M:
                self.actionRequested.emit("merge")
                return True
        if (
            mods & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ControlModifier)
            and key in (Qt.Key.Key_Left, Qt.Key.Key_Right)
            and not self.list_model.read_only
        ):
            self._move_selected(-1 if key == Qt.Key.Key_Left else 1)
            return True
        if (
            mods & Qt.KeyboardModifier.ShiftModifier
            and key in (Qt.Key.Key_Left, Qt.Key.Key_Right)
            and not self.list_model.read_only
        ):
            self.actionRequested.emit(
                "resize_smaller" if key == Qt.Key.Key_Left else "resize_bigger"
            )
            return True
        return False

    def _action_key(self, key: int, mods: Qt.KeyboardModifier) -> bool:
        if (
            mods & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ControlModifier)
            or self.list_model.read_only
        ):
            return False
        digit = self._hex_key_char(key)
        if digit is not None:
            self._type_digit(digit)
            return True
        actions = {int(Qt.Key.Key_Insert): "insert", int(Qt.Key.Key_Delete): "remove"}
        action = actions.get(key)
        if action is not None:
            self.actionRequested.emit(action)
            return True
        return False

    @staticmethod
    def _hex_key_char(key: int) -> str | None:
        if int(Qt.Key.Key_0) <= key <= int(Qt.Key.Key_9):
            return chr(key)
        if int(Qt.Key.Key_A) <= key <= int(Qt.Key.Key_F):
            return chr(key)
        return None

    def _refuse_rule(self, reason_key: str) -> None:
        self._byte_buffer = ""
        self.bytePending.emit("")
        self.byteRuleRefused.emit(reason_key)

    def _cursor_cell(self) -> BlockCell | None:
        return next(
            (
                c
                for c in self.list_model.cells
                if c.data and c.start <= self.byte_cursor < c.start + len(c.data)
            ),
            None,
        )

    def _type_digit(self, digit: str) -> None:
        if self.stage_index == 2:
            self._refuse_rule("blocks.reason.escape_rule")
            return
        cursor_cell = self._cursor_cell()
        if (
            self.stage_index == 0
            and cursor_cell is not None
            and cursor_cell.kind in ("length", "checksum")
        ):
            self._refuse_rule("blocks.reason.hex_length")
            return
        if self.selected_cell() is None:
            row = self.currentIndex().row()
            cell = self.list_model.cell(row)
            if cell is None and self.list_model.cells:
                cell = self.list_model.cells[0]
            if cell is not None:
                self.select_block(cell.id)
        self._byte_buffer += digit
        if len(self._byte_buffer) < 2:
            self.bytePending.emit(self._byte_buffer)
            return
        value = int(self._byte_buffer, 16)
        self._byte_buffer = ""
        self.bytePending.emit("")
        stage = RULE_FOR_STAGE[max(0, min(3, self.stage_index))]
        self.byteRuleTyped.emit(self.byte_cursor, value, stage)
        self.update_byte_cursor(self.byte_cursor + 1)

    def _move_selected(self, delta: int) -> None:
        row = self.list_model.row_of(self.selected_id)
        cells = self.list_model.cells
        if row < 0:
            return
        new_row = max(0, min(len(cells) - 1, row + delta))
        if new_row == row:
            return
        others = [c.id for i, c in enumerate(cells) if i != row]
        before = others[new_row] if new_row < len(others) else None
        self.moveRequested.emit(self.selected_id, before)

    def _insert_index_at(self, pos: QPoint) -> int:
        index = self.indexAt(pos)
        if not index.isValid():
            return len(self.list_model.cells)
        rect = self.visualRect(index)
        return index.row() if pos.x() < rect.center().x() else index.row() + 1

    def _accepts_mime(self, mime: Any) -> bool:
        return not self.list_model.read_only and MIME_TYPE in mime.formats()

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802
        if self._accepts_mime(event.mimeData()):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._accepts_mime(event.mimeData()):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        if not self._accepts_mime(event.mimeData()):
            event.ignore()
            return
        try:
            block_id = bytes(event.mimeData().data(MIME_TYPE)).decode("utf-8")
        except UnicodeDecodeError:
            event.ignore()
            return
        if self.list_model.row_of(block_id) < 0:
            event.ignore()
            return
        target_row = self._insert_index_at(event.position().toPoint())
        cells = self.list_model.cells
        before = cells[target_row].id if target_row < len(cells) else None
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()
        self.moveRequested.emit(block_id, before)
