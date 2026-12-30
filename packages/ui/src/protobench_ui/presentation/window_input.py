"""Application-wide input routing for the lifetime of the main window."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QShowEvent, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QScrollBar,
    QStyle,
    QWidget,
)

from protobench_ui.presentation.undo_qt import UndoShortcutFilter

_SHIFT = Qt.KeyboardModifier.ShiftModifier
_VALUE_EDITORS = (QComboBox, QAbstractSpinBox)


def _ancestors(widget: QWidget) -> Iterator[QWidget]:
    """Include the target and stop at the current dialog or popup."""
    while True:
        yield widget
        if widget.isWindow():
            return
        parent = widget.parentWidget()
        if parent is None:
            return
        widget = parent


def _scroll(area: QAbstractScrollArea, bar: QScrollBar, event: QWheelEvent, delta: int) -> None:
    if event.pixelDelta().isNull():
        # Let Qt accumulate high-resolution wheel steps. Shift alone would page-jump.
        step = event.clone()
        step.setModifiers(Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(bar, step)
        return

    if isinstance(area, QAbstractItemView):
        mode = (
            area.horizontalScrollMode()
            if bar.orientation() == Qt.Orientation.Horizontal
            else area.verticalScrollMode()
        )
        if mode == QAbstractItemView.ScrollMode.ScrollPerItem:
            # The scrollbar counts items, so a pixel distance is only a direction.
            delta = bar.singleStep() if delta > 0 else -bar.singleStep()
    bar.setValue(bar.value() - delta)


def _scroll_ancestor(target: QWidget, event: QWheelEvent, horizontal: bool, delta: int) -> bool:
    """Try enclosing scrollbars in order, carrying any edge gesture to the next one."""
    found = False
    for area in _ancestors(target):
        if not isinstance(area, QAbstractScrollArea):
            continue
        if horizontal:
            bar = area.horizontalScrollBar()
            policy = area.horizontalScrollBarPolicy()
        else:
            bar = area.verticalScrollBar()
            policy = area.verticalScrollBarPolicy()
        if (
            policy == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            or not bar.isEnabled()
            or not bar.isVisible()
            or bar.minimum() == bar.maximum()
        ):
            continue
        found = True
        direction = delta if bar.invertedControls() else -delta
        limit = bar.minimum() if direction > 0 else bar.maximum()
        if bar.value() != limit:
            _scroll(area, bar, event, direction)
            break
    return found


def _wheel(target: QWidget, event: QWheelEvent) -> bool:
    popup = QApplication.activePopupWidget()
    if popup is not None:
        if target.window() is popup.window():
            return False
        event.accept()
        return True

    protected = any(isinstance(widget, _VALUE_EDITORS) for widget in _ancestors(target))
    shift = event.modifiers() == _SHIFT
    if not protected and not shift:
        return False
    delta = event.pixelDelta()
    if delta.isNull():
        delta = event.angleDelta()
    if shift:
        horizontal, distance = True, delta.y() or delta.x()
    elif abs(delta.x()) > abs(delta.y()):
        horizontal, distance = True, delta.x()
    else:
        horizontal, distance = False, delta.y()
    handled = distance != 0 and _scroll_ancestor(target, event, horizontal, distance)
    if protected or handled:
        event.accept()
        return True
    return False


class WindowInputFilter(UndoShortcutFilter):
    """Share a single Qt application filter between keyboard and wheel navigation."""

    theme_progress: Callable[[QEvent], None] | None = None
    local_style: QStyle | None = None

    def _belongs_to_workspace(self, widget: QWidget | None) -> bool:
        # Parent links also cover child dialogs and floating docks.
        root = self.parent()
        while widget is not None:
            if widget is root:
                return True
            widget = widget.parentWidget()
        return False

    def _local_event(self, watched: QObject, event: QEvent, style: QStyle) -> bool:
        if not isinstance(watched, QWidget):
            return False
        polish = event.type() == QEvent.Type.Polish
        if not polish and not isinstance(event, (QShowEvent, QKeyEvent, QWheelEvent)):
            return self.theme_progress is not None and self._belongs_to_workspace(watched)
        if not self._belongs_to_workspace(watched):
            return False
        if polish and not watched.testAttribute(Qt.WidgetAttribute.WA_SetStyle):
            # QWidget.setStyle does not propagate a control proxy to its children.
            watched.setStyle(style)
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if self.local_style is not None and not self._local_event(watched, event, self.local_style):
            return False
        if self.theme_progress is not None:
            self.theme_progress(event)
        if isinstance(event, QWheelEvent) and isinstance(watched, QWidget):
            return _wheel(watched, event)
        if (
            isinstance(event, QShowEvent)
            and isinstance(watched, _VALUE_EDITORS)
            and watched.focusPolicy() == Qt.FocusPolicy.WheelFocus
        ):
            # QApplication focuses a WheelFocus target before delivering a native wheel.
            watched.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        return isinstance(event, QKeyEvent) and super().eventFilter(watched, event)
