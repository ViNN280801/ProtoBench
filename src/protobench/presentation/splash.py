"""Start splash: icon, name, version and a running hex row (UX74, product spec 14.3).

Shown until the main window paints for the first time. The hex row moves on a timer of
the splash itself; it never delays the start (no work runs in its timer).
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPaintEvent
from PySide6.QtWidgets import QApplication, QWidget

from protobench.application.themes import Theme
from protobench.presentation.icons import IconProvider

_HEX = "5B 03 A1 16 AA 55 01 03 00 10 C4 0B 7E 7D 5E 0D 0A".split()


class Splash(QWidget):
    """Frameless splash window painted from theme tokens."""

    def __init__(self, name: str, version_text: str, theme: Theme, icons: IconProvider) -> None:
        super().__init__(None, Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("splash")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._name = name
        self._version = version_text
        self._colors = theme.colors
        self._icon = icons.icon("app")
        self.offset = 0
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self._tick)
        self.setAccessibleName(name)
        self.setFixedSize(self.sizeHint())

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance("M") * 34, metrics.height() * 14)

    def start(self) -> None:
        """Show, paint at once (the main window is built next, without an event loop) and
        animate."""
        self.show()
        self.timer.start()
        QApplication.processEvents()
        self.repaint()

    def finish(self) -> None:
        """Stop and close (first paint of the main window)."""
        self.timer.stop()
        self.close()

    def _tick(self) -> None:
        self.offset = (self.offset + 1) % len(_HEX)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        c = self._colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.fillRect(rect, QColor(c["window"]))
        painter.setPen(QColor(c["border"]))
        painter.drawRect(rect.adjusted(0, 0, -1, -1))
        unit = self.fontMetrics().height()
        icon_size = unit * 4
        icon_rect = QRect((rect.width() - icon_size) // 2, unit, icon_size, icon_size)
        self._icon.paint(painter, icon_rect)
        title = QFont(self.font())
        title.setPointSizeF(title.pointSizeF() * 1.8)
        title.setBold(True)
        painter.setFont(title)
        painter.setPen(QColor(c["window_text"]))
        painter.drawText(
            QRect(0, unit * 5 + unit // 2, rect.width(), unit * 3),
            Qt.AlignmentFlag.AlignHCenter,
            self._name,
        )
        painter.setFont(self.font())
        painter.setPen(QColor(c["muted_text"]))
        painter.drawText(
            QRect(0, unit * 8 + unit // 2, rect.width(), unit * 2),
            Qt.AlignmentFlag.AlignHCenter,
            self._version,
        )
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        painter.setFont(mono)
        painter.setPen(QColor(c["accent"]))
        row = " ".join(_HEX[(i + self.offset) % len(_HEX)] for i in range(len(_HEX)))
        painter.drawText(
            QRect(0, rect.height() - unit * 2, rect.width(), unit * 2),
            Qt.AlignmentFlag.AlignHCenter,
            row,
        )
        painter.end()
