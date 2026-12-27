"""Application-wide input routing for the lifetime of the main window."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QApplication, QWidget

from protobench.presentation.undo_qt import UndoShortcutFilter


def _horizontal_area(target: QObject) -> QAbstractScrollArea | None:
    """Prefer the innermost scrollable area and stay inside the active popup or dialog."""
    widget: QWidget | None = target if isinstance(target, QWidget) else None
    while widget is not None:
        if isinstance(widget, QAbstractScrollArea):
            bar = widget.horizontalScrollBar()
            if (
                widget.horizontalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff
                and bar.isEnabled()
                and bar.isVisible()
                and bar.minimum() < bar.maximum()
            ):
                return widget
        if widget.isWindow():
            break
        widget = widget.parentWidget()
    return None


def _shift_wheel(target: QObject, event: QWheelEvent) -> bool:
    if event.modifiers() != Qt.KeyboardModifier.ShiftModifier:
        return False
    area = _horizontal_area(target)
    if area is None:
        return False
    bar = area.horizontalScrollBar()

    if not event.angleDelta().isNull():
        # Qt interprets Shift as a page jump. Let the bar apply its usual wheel
        # speed and accumulate high-resolution deltas without that modifier.
        step = event.clone()
        step.setModifiers(Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(bar, step)
    elif not event.pixelDelta().isNull():
        delta = event.pixelDelta().y() or event.pixelDelta().x()
        if (
            isinstance(area, QAbstractItemView)
            and area.horizontalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerItem
        ):
            # Here the scrollbar counts items, so a pixel distance is only a direction.
            delta = bar.singleStep() if delta > 0 else -bar.singleStep()
        bar.setValue(bar.value() - delta)
    else:
        return False
    # At either end, do not scroll vertically or change the editor under the pointer.
    event.accept()
    return True


class WindowInputFilter(UndoShortcutFilter):
    """Share a single Qt application filter between keyboard and wheel navigation."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if isinstance(event, QWheelEvent):
            return _shift_wheel(watched, event)
        return isinstance(event, QKeyEvent) and super().eventFilter(watched, event)
