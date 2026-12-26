"""Shared Qt pixel and tooltip helpers for A3 markup probes."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QLabel, QToolTip, QWidget

TOKEN = "QZLEG7"


def markup_font_payload() -> str:
    return f"<font color='#ff0000'>{TOKEN}</font>"


def red_pixels(widget: QWidget, width: int = 420, height: int = 80) -> int:
    widget.resize(width, height)
    QApplication.processEvents()
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    widget.render(image)
    buf = bytes(image.constBits())
    stride = image.bytesPerLine()
    reds = 0
    for y in range(height):
        row = y * stride
        for x in range(width):
            offset = row + x * 4
            blue, green, red = buf[offset], buf[offset + 1], buf[offset + 2]
            if red > 180 and green < 90 and blue < 90:
                reds += 1
    return reds


def dark_pixels(widget: QWidget, width: int = 420, height: int = 80) -> int:
    widget.resize(width, height)
    QApplication.processEvents()
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    widget.render(image)
    buf = bytes(image.constBits())
    stride = image.bytesPerLine()
    dark = 0
    for y in range(height):
        row = y * stride
        for x in range(width):
            offset = row + x * 4
            blue, green, red = buf[offset], buf[offset + 1], buf[offset + 2]
            if red < 100 and green < 100 and blue < 100:
                dark += 1
    return dark


def tooltip_red_pixels(text: str, parent: QWidget) -> list[int] | None:
    QToolTip.hideText()
    QApplication.processEvents()
    QToolTip.showText(parent.mapToGlobal(QPoint(10, 10)), text, parent)
    try:
        QApplication.processEvents()
        labels = [
            widget
            for widget in QApplication.allWidgets()
            if isinstance(widget, QLabel) and widget.isVisible() and TOKEN in widget.text()
        ]
        if not labels:
            return None
        return [red_pixels(label) for label in labels]
    finally:
        QToolTip.hideText()
        QApplication.processEvents()
