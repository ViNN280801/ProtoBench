"""A keyboard-accessible palette picker and a preview drawn with actual theme tokens."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QListView,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from protobench_ui.application.themes import THEME_ORDER, contrast
from protobench_ui.presentation.context import UiContext


class _Swatches(QStyledItemDelegate):
    """Keep native selection, item accessibility and keyboard navigation."""

    def __init__(self, ctx: UiContext, view: QListWidget) -> None:
        super().__init__(view)
        self._ctx = ctx
        self._view = view

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        line = self._view.fontMetrics().height()
        scroll_width = self._view.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent)
        width = max(1, self._view.viewport().width() - scroll_width - 1)
        columns = 2 if width >= 18 * line else 1
        rows = (len(THEME_ORDER) + columns - 1) // columns
        height = (self._view.viewport().height() - 1) // rows
        return QSize(width // columns, min(3 * line + 8, max(2 * line + 8, height)))

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        styled: Any = option
        bounds: QRect = styled.rect.adjusted(4, 4, -4, -4)
        selected = bool(styled.state & QStyle.StateFlag.State_Selected)
        hover = bool(styled.state & QStyle.StateFlag.State_MouseOver)
        focused = bool(styled.state & QStyle.StateFlag.State_HasFocus)
        c = self._ctx.themes.theme.colors
        sample = self._ctx.themes.preview(str(index.data(Qt.ItemDataRole.UserRole))).colors
        title = str(index.data())
        line = self._view.fontMetrics().height()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        edge = c["highlight" if selected else "ctl" if hover else "border"]
        painter.setPen(QPen(QColor(edge), 2 if focused else 1))
        painter.setBrush(QColor(c["alt_base" if hover else "base"]))
        painter.drawRoundedRect(bounds, 10, 10)

        side = min(2 * line, bounds.height() - line // 2)
        tile = QRect(
            bounds.left() + line // 2, bounds.top() + (bounds.height() - side) // 2, side, side
        )
        painter.setBrush(QColor(sample["highlight_soft"]))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(tile, 5, 5)
        font = self._view.font()
        font.setBold(True)
        painter.setFont(font)
        color = sample["accent"]
        if contrast(color, sample["highlight_soft"]) < 4.5:
            color = sample["text"]
        painter.setPen(QColor(color))
        painter.drawText(
            tile, int(Qt.AlignmentFlag.AlignCenter), title[:1].upper() + title[:1].lower()
        )
        painter.setPen(QColor(c["accent" if selected else "text"]))
        label = bounds.adjusted(side + line, 0, -line, 0)
        visible = painter.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, label.width()
        )
        painter.drawText(label, int(Qt.AlignmentFlag.AlignVCenter), visible)
        if selected:
            x, y = bounds.right() - line, bounds.center().y()
            painter.setPen(QPen(QColor(c["accent"]), 1.6))
            painter.drawLine(x - 4, y, x - 1, y + 3)
            painter.drawLine(x - 1, y + 3, x + 5, y - 3)
        painter.restore()


def theme_picker(ctx: UiContext, parent: QWidget) -> QListWidget:
    """The same list model in one or two columns, depending on available width."""
    view = QListWidget(parent)
    view.setObjectName("settings_theme_list")
    view.setViewMode(QListView.ViewMode.IconMode)
    view.setMovement(QListView.Movement.Static)
    view.setFlow(QListView.Flow.LeftToRight)
    view.setWrapping(True)
    view.setResizeMode(QListView.ResizeMode.Adjust)
    view.setMouseTracking(True)
    view.setItemDelegate(_Swatches(ctx, view))
    for theme_id in THEME_ORDER:
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, theme_id)
        view.addItem(item)
    return view


class ThemeSample(QWidget):
    """Display a sample trace in the chosen colors without creating a plotting backend."""

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._choice = ctx.themes.choice
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def choose(self, choice: str) -> None:
        """Refresh the graph, including when the system palette changes."""
        self._choice = choice
        self.update()

    def sizeHint(self) -> QSize:
        line = self.fontMetrics().height()
        return QSize(15 * line, 14 * line)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        colors = self._ctx.themes.preview(self._choice).colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors["highlight_soft"]))
        painter.drawRoundedRect(self.rect(), 16, 16)
        margin = min(self.fontMetrics().height(), self.width() // 6, self.height() // 6)
        chart = QRectF(self.rect()).adjusted(margin, margin, -margin, -margin)
        painter.translate(chart.topLeft())
        painter.scale(chart.width() / 100, chart.height() / 100)
        line = colors["series_1"]
        if contrast(line, colors["highlight_soft"]) < 3:
            line = colors["accent"]
        pen = QPen(QColor(line), 2.5)
        pen.setCosmetic(True)
        grid = pen.color()
        grid.setAlpha(45)
        pen.setColor(grid)
        painter.setPen(pen)
        for y in (25, 50, 75):
            painter.drawLine(0, y, 100, y)
        path = QPainterPath()
        path.moveTo(0, 78)
        path.cubicTo(15, 78, 16, 45, 19, 78)
        path.lineTo(24, 77)
        path.cubicTo(28, 68, 32, -63, 34, 77)
        path.cubicTo(54, 77, 46, 67, 50, 49)
        path.cubicTo(54, 31, 55, 111, 62, 88)
        path.cubicTo(67, 69, 69, -46, 74, 77)
        path.cubicTo(80, 143, 86, -39, 91, 78)
        path.lineTo(100, 76)
        pen.setColor(QColor(line))
        painter.setPen(pen)
        painter.drawPath(path)
        painter.end()
