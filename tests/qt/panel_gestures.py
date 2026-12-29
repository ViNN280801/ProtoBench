"""Mouse gestures shared by workspace panel tests."""

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSplitter, QWidget

_LEFT = Qt.MouseButton.LeftButton


def drag(target: QWidget, delta: QPoint, origin: QPoint | None = None) -> None:
    start = target.rect().center() if origin is None else origin
    QTest.mousePress(target, _LEFT, pos=start)
    end = start + delta
    # Keep the pressed button and mouse grab even outside an offscreen virtual display.
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        end,
        target.mapToGlobal(end),
        Qt.MouseButton.NoButton,
        _LEFT,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(target, move)
    QApplication.processEvents()
    QTest.mouseRelease(target, _LEFT, pos=end)
    # Qt disposes of a non-opaque splitter's preview at the end of the event loop.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def reset(split: QSplitter) -> None:
    QTest.mouseDClick(split.handle(1), _LEFT)
    QApplication.processEvents()
