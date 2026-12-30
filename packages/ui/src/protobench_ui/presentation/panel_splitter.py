"""Shared splitters for adjacent workspace panels."""

from __future__ import annotations

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPaintEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import QSizePolicy, QSplitter, QSplitterHandle, QWidget

from protobench_ui.application.settings.keys import SettingKey
from protobench_ui.presentation.context import UiContext


def paint_grip(widget: QWidget, *, vertical: bool) -> None:
    """A short mark in the gutter, highlighted across the drag area on hover."""
    painter = QPainter(widget)
    ink = widget.palette().highlight().color()
    line = widget.fontMetrics().height()
    thickness = max(2, line // 7)
    length = widget.height() if vertical else widget.width()
    if not widget.underMouse():
        ink.setAlpha(100)
        length = min(length, 3 * line)
    mark = QRect(0, 0, thickness, length) if vertical else QRect(0, 0, length, thickness)
    mark.moveCenter(widget.rect().center())
    painter.fillRect(mark, ink)
    painter.end()


class _Handle(QSplitterHandle):
    reset = Signal()

    def paintEvent(self, event: QPaintEvent) -> None:
        paint_grip(self, vertical=self.orientation() == Qt.Orientation.Horizontal)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.reset.emit()
            return
        super().mouseDoubleClickEvent(event)


class PanelSplitter(QSplitter):
    """Keep the contents visible. Reflow large views once when the user releases the grip."""

    reset_requested = Signal()

    def __init__(self, direction: Qt.Orientation, parent: QWidget) -> None:
        super().__init__(direction, parent)
        self.setHandleWidth(max(6, self.fontMetrics().height() // 2))
        self.setChildrenCollapsible(False)
        self.setOpaqueResize(False)

    def createHandle(self) -> QSplitterHandle:
        handle = _Handle(self.orientation(), self)
        handle.setAttribute(Qt.WidgetAttribute.WA_Hover)
        handle.reset.connect(self.reset_requested.emit)
        return handle

    def set_percent(self, first: int) -> None:
        # Large weights keep minimum size hints from skewing the ratio before first show.
        self.setSizes([first * 100, (100 - first) * 100])


class WorkspaceColumns(PanelSplitter):
    """Two columns with a remembered ratio and font-relative space for each side."""

    def __init__(
        self,
        parent: QWidget,
        ctx: UiContext,
        key: SettingKey[int],
        minimum_lines: tuple[int, int],
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._settings = ctx.settings
        self._key = key
        self._minimum_lines = minimum_lines
        self._percent = ctx.settings.get(key)
        # A minimum computed for a large window must not prevent shrinking the window.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.splitterMoved.connect(self._remember)
        self.reset_requested.connect(self._reset)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._percent = self._settings.get(self._key)
        self._fit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit()

    def _fit(self) -> None:
        available = self.contentsRect().width() - self.handleWidth()
        if self.count() != 2 or available < 2:
            return
        line = self.fontMetrics().height()
        for index, lines in enumerate(self._minimum_lines):
            minimum = min(available * 2 // 5, max(available // 5, line * lines))
            self.widget(index).setMinimumWidth(minimum)
        self.set_percent(self._percent)

    def _remember(self) -> None:
        sizes = self.sizes()
        if min(sizes) > 0:
            self._percent = max(20, min(80, round(100 * sizes[0] / sum(sizes))))
            self._settings.set(self._key, self._percent)

    def _reset(self) -> None:
        self._settings.reset(self._key)
        self._percent = self._key.default
        self._fit()
