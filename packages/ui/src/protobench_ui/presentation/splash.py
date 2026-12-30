"""SVG-only start splash with the approved running hex row (icons M5, product spec 14.3)."""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET

from PySide6.QtCore import QByteArray, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPaintEvent, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QWidget

from protobench_ui.application.themes import Theme
from protobench_ui.presentation.icons import IconError, IconProvider

_SPLASH_SIZE = QSize(640, 300)
_ROW_TOP = 250
_ROW_PERIOD = 640
_ROW_SPEED = 2
_NS = "{http://www.w3.org/2000/svg}"


def _is_row_element(element: ET.Element) -> bool:
    if element.tag == _NS + "rect":
        return float(element.get("y", "0")) >= _ROW_TOP
    return (
        element.tag == _NS + "path"
        and element.get("stroke") == "#ffffff"
        and element.get("stroke-opacity") == ".3"
    )


def _svg_layers(source: str) -> tuple[str, str]:
    root = ET.fromstring(source)
    if root.tag != _NS + "svg":
        raise IconError("invalid splash SVG root")
    base = copy.deepcopy(root)
    row = copy.deepcopy(root)
    row_elements = [element for element in list(root) if _is_row_element(element)]
    if len(row_elements) != 2:
        raise IconError("splash SVG does not contain its highlight and hex path")
    for element in list(base):
        if _is_row_element(element):
            base.remove(element)
    for element in list(row):
        if not _is_row_element(element):
            row.remove(element)
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    return (
        ET.tostring(base, encoding="unicode"),
        ET.tostring(row, encoding="unicode"),
    )


def _renderer(source: str) -> QSvgRenderer:
    renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
    if not renderer.isValid():
        raise IconError("invalid splash SVG")
    return renderer


def _render(renderer: QSvgRenderer) -> QPixmap:
    pixmap = QPixmap(_SPLASH_SIZE)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, _SPLASH_SIZE.width(), _SPLASH_SIZE.height()))
    painter.end()
    return pixmap


class Splash(QWidget):
    """Frameless splash rendered from the SVG, with only its byte row animated."""

    def __init__(self, name: str, version_text: str, theme: Theme, icons: IconProvider) -> None:
        super().__init__(None, Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("splash")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._name = name
        self._version = version_text
        self._colors = theme.colors
        base_source, row_source = _svg_layers(icons.splash_svg())
        self._base = _render(_renderer(base_source))
        self._row = _render(_renderer(row_source))
        self.offset = 0
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self._tick)
        self.setAccessibleName(name)
        self.setFixedSize(self.sizeHint())

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        return _SPLASH_SIZE

    def start(self) -> None:
        """Show and paint before the main window is built, then animate without delaying it."""
        self.show()
        self.timer.start()
        QApplication.processEvents()
        self.repaint()

    def finish(self) -> None:
        """Stop and close on the first main-window paint."""
        self.timer.stop()
        self.close()

    def _tick(self) -> None:
        self.offset = (self.offset + _ROW_SPEED) % _ROW_PERIOD
        self.update()

    def _draw_text(
        self,
        painter: QPainter,
        text: str,
        x: float,
        baseline: float,
        size: int,
        opacity: float,
        bold: bool = False,
    ) -> None:
        font = QFont(self.font())
        font.setPixelSize(size)
        font.setBold(bold)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, round(255 * opacity)))
        metrics = QFontMetricsF(font)
        fitting = metrics.elidedText(text, Qt.TextElideMode.ElideRight, 640 - x - 24)
        painter.drawText(QPointF(x, baseline), fitting)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPixmap(0, 0, self._base)
        self._draw_text(painter, self._name, 228, 128, 46, 1.0, bold=True)
        self._draw_text(painter, self._version, 230, 162, 17, 0.8)
        painter.save()
        painter.setClipRect(QRect(0, _ROW_TOP, 640, 300 - _ROW_TOP))
        painter.drawPixmap(-self.offset, 0, self._row)
        painter.drawPixmap(_ROW_PERIOD - self.offset, 0, self._row)
        painter.restore()
        painter.end()
