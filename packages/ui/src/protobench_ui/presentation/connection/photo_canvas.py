"""Frame an instrument photo in source pixels, independent of the display scale."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QTransform,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from protobench_ui.application.connection_profiles import MAX_IMAGE_SIDE

_STEPS = {
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
    Qt.Key.Key_Up: (0, -1),
    Qt.Key.Key_Down: (0, 1),
}


class PhotoCanvas(QWidget):
    """The source point at the center of the crop stays put while zooming or rotating."""

    def __init__(self, source: QImage, parent: QWidget) -> None:
        super().__init__(parent)
        if source.isNull():
            raise ValueError("empty photo")
        self._source = QImage(source)
        self._source.setDevicePixelRatio(1)
        self._bounds = QRectF(self._source.rect())
        self._focus = self._bounds.center()
        self._drag: QPointF | None = None
        self._zoom = 1.0
        self._angle = 0.0
        self._ratio = 0.0
        self._preview = False
        self.setObjectName("photo_canvas")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(6 * self.fontMetrics().height())

    def sizeHint(self) -> QSize:
        line = self.fontMetrics().height()
        return QSize(36 * line, 19 * line)

    def center_photo(self) -> None:
        self._focus = self._bounds.center()
        self.update()

    def configure(self, zoom: int, angle: float, ratio: float, preview: bool) -> None:
        self._zoom = zoom / 100
        self._angle = angle % 360
        self._ratio = ratio
        self._preview = preview
        self.update()

    def _rotated(self) -> QRectF:
        return QTransform().rotate(self._angle).mapRect(self._bounds)

    def _output_size(self) -> QSize:
        bounds = self._rotated()
        ratio = self._ratio or bounds.width() / bounds.height()
        side = min(MAX_IMAGE_SIDE, round(max(bounds.width(), bounds.height())))
        return QSize(max(1, round(side * min(1, ratio))), max(1, round(side / max(1, ratio))))

    def _frame(self) -> QRectF:
        size = self._output_size()
        area = QRectF(self.rect())
        margin = min(self.fontMetrics().height(), area.width() / 4, area.height() / 4)
        scale = min(
            (area.width() - 2 * margin) / size.width(),
            (area.height() - 2 * margin) / size.height(),
        )
        frame = QRectF(0, 0, size.width() * scale, size.height() * scale)
        frame.moveCenter(area.center())
        return frame

    def _scale(self, frame: QRectF) -> float:
        bounds = self._rotated()
        fit = max if self._ratio else min
        return self._zoom * fit(frame.width() / bounds.width(), frame.height() / bounds.height())

    def _draw(self, painter: QPainter, frame: QRectF) -> None:
        scale = self._scale(frame)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(frame.center())
        painter.rotate(self._angle)
        painter.scale(scale, scale)
        painter.translate(-self._focus.x(), -self._focus.y())
        painter.drawImage(self._bounds, self._source)
        painter.restore()

    def result_image(self) -> QImage:
        """Export just the visible crop on a fresh transparent image without source metadata."""
        image = QImage(self._output_size(), QImage.Format.Format_RGBA8888)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        self._draw(painter, QRectF(image.rect()))
        painter.end()
        return image

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        palette = self.palette()
        frame = self._frame()
        painter.fillRect(self.rect(), palette.alternateBase())
        painter.fillRect(frame, palette.base())
        painter.save()
        if self._preview:
            painter.setClipRect(frame)
        self._draw(painter, frame)
        painter.restore()
        if not self._preview:
            mask = QPainterPath()
            mask.addRect(QRectF(self.rect()))
            mask.addRect(frame)
            shade = palette.window().color()
            shade.setAlpha(180)
            painter.fillPath(mask, shade)
            painter.setOpacity(0.48)
            for width, color in ((2, palette.base()), (1, palette.text())):
                painter.setPen(QPen(color, width))
                for part in (1 / 3, 2 / 3):
                    x = frame.left() + frame.width() * part
                    y = frame.top() + frame.height() * part
                    painter.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
                    painter.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))
            painter.setOpacity(1.0)
        painter.setPen(QPen(palette.base(), 5))
        painter.drawRect(frame)
        painter.setPen(QPen(palette.highlight(), 3 if self.hasFocus() else 2))
        painter.drawRect(frame)
        painter.end()

    def _pan(self, delta: QPointF) -> None:
        scale = self._scale(self._frame())
        shift = QTransform().rotate(-self._angle).map(delta)
        # Keep the crop center on the image even after a drag outside the window.
        self._focus = QPointF(
            min(self._bounds.width() - 0.5, max(0.5, self._focus.x() - shift.x() / scale)),
            min(self._bounds.height() - 0.5, max(0.5, self._focus.y() - shift.y() / scale)),
        )
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._drag is not None:
            self._pan(event.position() - self._drag)
            self._drag = event.position()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            self._pan(event.position() - self._drag)
            self._drag = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        step = _STEPS.get(Qt.Key(event.key()))
        if step is None:
            super().keyPressEvent(event)
            return
        distance = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        self._pan(QPointF(step[0] * distance, step[1] * distance))
