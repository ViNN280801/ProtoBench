"""Layout probe shared by ``test_layout.py`` and its 200 % subprocess: finds clipped widgets.

Imports only PySide6, so a bare interpreter can load it. A widget is reported when

* a visible label or push button, check box or radio button does not have the room for its
  text (width for one line, height for wrapped text),
* a visible widget lies (partly) outside its parent or outside the window,
* a list shows a horizontal scroll bar (an entry is wider than the list),
* the menu bar or the status message needs more width than the window gives.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QLabel,
    QListWidget,
    QMainWindow,
    QPushButton,
    QRadioButton,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

_ELIDE_SLACK = 1


def _name(widget: QWidget) -> str:
    return f"{type(widget).__name__}#{widget.objectName() or '-'}"


def _label_problem(label: QLabel) -> str | None:
    text = label.text()
    if not text or label.textFormat() == Qt.TextFormat.RichText:
        return None
    if label.inherits("PathLabel") or type(label).__name__ == "PathLabel":
        return None  # elides itself in the middle; the full text is its tooltip
    rect = label.contentsRect().adjusted(
        label.margin(), label.margin(), -label.margin(), -label.margin()
    )
    if label.wordWrap():
        needed_height = label.heightForWidth(label.width())
        if needed_height > label.height() + _ELIDE_SLACK:
            return f"{_name(label)} wrapped text needs height {needed_height}, has {label.height()}"
        return None
    box = label.fontMetrics().boundingRect(QRect(0, 0, 100_000, 100_000), 0, text)
    if box.width() > rect.width() + _ELIDE_SLACK:
        return f"{_name(label)} {text!r} needs width {box.width()}, has {rect.width()}"
    if box.height() > rect.height() + _ELIDE_SLACK:
        return f"{_name(label)} {text!r} needs height {box.height()}, has {rect.height()}"
    return None


def _button_problem(button: QAbstractButton) -> str | None:
    text = button.text().replace("&", "")
    if not text:
        return None
    element = {
        QPushButton: QStyle.SubElement.SE_PushButtonContents,
        QCheckBox: QStyle.SubElement.SE_CheckBoxContents,
        QRadioButton: QStyle.SubElement.SE_RadioButtonContents,
    }
    kind = next((k for k in element if isinstance(button, k)), None)
    if kind is None:
        return None
    option: Any = QStyleOptionButton()  # the stubs miss ``text`` and ``rect``
    option.initFrom(button)
    option.text = button.text()
    option.rect = button.rect()
    room = button.style().subElementRect(element[kind], option, button)
    metrics = button.fontMetrics()
    if room.width() + _ELIDE_SLACK < metrics.horizontalAdvance(text):
        return (
            f"{_name(button)} {text!r} needs width {metrics.horizontalAdvance(text)}, "
            f"has {room.width()}"
        )
    if room.height() + _ELIDE_SLACK < metrics.height():
        return f"{_name(button)} {text!r} needs height {metrics.height()}, has {room.height()}"
    return None


def _in_scroll_area(widget: QWidget, window: QWidget) -> bool:
    """True when ``widget`` is content of a scroll area inside ``window`` (it may scroll out)."""
    parent = widget.parentWidget()
    while parent is not None and parent is not window:
        if parent.objectName() == "qt_scrollarea_viewport":
            return True
        parent = parent.parentWidget()
    return False


def _outside_problem(widget: QWidget, window: QWidget) -> str | None:
    rect = QRect(widget.mapTo(window, QPoint(0, 0)), widget.size())
    if not _in_scroll_area(widget, window) and not window.rect().adjusted(-1, -1, 1, 1).contains(
        rect
    ):
        return f"{_name(widget)} {rect.getRect()} lies outside the window {window.rect().getRect()}"
    parent = widget.parentWidget()
    if (
        parent is not None
        and not parent.isWindow()
        and parent.objectName() != "qt_scrollarea_viewport"
    ):
        inner = QRect(widget.pos(), widget.size())
        if not parent.rect().adjusted(-1, -1, 1, 1).contains(inner):
            return f"{_name(widget)} {inner.getRect()} lies outside its parent {_name(parent)}"
    return None


def clipped_widgets(window: QWidget, ignore: Sequence[QWidget] = ()) -> list[str]:
    """Descriptions of everything clipped or outside in the shown ``window`` (empty is good).

    Widgets in ``ignore`` and everything inside them are skipped (they have a test of their own).
    """
    found: list[str] = []
    for widget in window.findChildren(QWidget):
        if not widget.isVisible() or widget.isWindow():
            continue
        if any(widget is i or i.isAncestorOf(widget) for i in ignore):
            continue
        problems = [_outside_problem(widget, window)]
        if isinstance(widget, QLabel):
            problems.append(_label_problem(widget))
        elif isinstance(widget, QAbstractButton):
            problems.append(_button_problem(widget))
        elif isinstance(widget, QListWidget) and widget.horizontalScrollBar().isVisible():
            problems.append(f"{_name(widget)} shows a horizontal scroll bar")
        found.extend(p for p in problems if p)
    if isinstance(window, QMainWindow):
        bar = window.menuBar()
        for action in bar.actions():
            if bar.actionGeometry(action).right() > bar.width():
                found.append(f"menu {action.text()!r} does not fit into the menu bar")
        message = window.statusBar().currentMessage()
        metrics = window.statusBar().fontMetrics()
        if message and metrics.horizontalAdvance(message) > window.statusBar().width():
            found.append(f"status message {message!r} is wider than the status bar")
    return found
