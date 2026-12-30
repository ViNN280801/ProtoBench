"""Show progress while Qt synchronously repolishes the widget tree."""

from __future__ import annotations

from time import perf_counter

from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.window_input import WindowInputFilter


class _ThemeProgress(QWidget):
    """Paint only the moving dial over a frozen copy of the current window."""

    def __init__(self, parent: QWidget, ctx: UiContext) -> None:
        super().__init__(parent)
        self.setObjectName("theme_progress")
        self.setAccessibleName(ctx.t("settings.applying_theme"))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setGeometry(parent.rect())
        theme = ctx.themes.theme
        self._colors = theme.colors
        shade = QColor(self._colors["window_text" if theme.scheme == "light" else "base"])
        shade = shade.darker(180)
        shade.setAlphaF(0.44)
        self._background = parent.grab()
        with QPainter(self._background) as painter:
            painter.fillRect(parent.rect(), shade)
        unit = self.fontMetrics().height()
        self._dial = QRectF(0, 0, 4 * unit, 4 * unit)
        self._dial.moveCenter(QRectF(self.rect()).center())
        self._start = self._frame = perf_counter()

    def advance(self, event: QEvent) -> None:
        # A timer cannot run inside setStyleSheet. Use the stream of synchronous
        # style notifications as a clock, never dispatch input or queued work here.
        now = perf_counter()
        if now - self._frame >= 1 / 60 and event.type() in (
            QEvent.Type.StyleChange,
            QEvent.Type.PaletteChange,
        ):
            self._frame = now
            self.repaint(self._dial.toAlignedRect())

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        with QPainter(self) as painter:
            painter.drawPixmap(0, 0, self._background)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(self._colors["base"]))
            painter.drawEllipse(self._dial)
            unit = self._dial.width() / 4
            track = self._dial.adjusted(unit, unit, -unit, -unit)
            pen = QPen(QColor(self._colors["highlight_soft"]), unit / 4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawEllipse(track)
            pen.setColor(QColor(self._colors["accent"]))
            painter.setPen(pen)
            angle = 90 - (self._frame - self._start) * 480
            painter.drawArc(track, round(angle * 16), -112 * 16)

    def dismiss(self) -> None:
        self.hide()
        self._background = QPixmap()
        self.deleteLater()


def apply_theme(window: QWidget, ctx: UiContext, inputs: WindowInputFilter, choice: str) -> None:
    """Cover the active surface for actual palette changes, including settings resets."""
    if not window.isVisible() or ctx.themes.preview(choice) is ctx.themes.theme:
        ctx.themes.apply(choice)
        return
    modal = QApplication.activeModalWidget()
    host = modal if modal is not None and modal.parentWidget() is window else window
    overlay = _ThemeProgress(host, ctx)
    try:
        overlay.show()
        overlay.repaint()
        inputs.theme_progress = overlay.advance
        ctx.themes.apply(choice)
    finally:
        inputs.theme_progress = None
        overlay.dismiss()
