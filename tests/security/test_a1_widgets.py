"""A1 device/file text in widgets: tooltips must not render device/file text as HTML."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QLabel, QToolTip, QTreeWidget, QWidget

from security.make_a1_widgets import (
    DEVICE_TOKEN,
    PROFILE_TOKEN,
    device_entry,
    profile_with_markup_name,
)
from protobench.presentation.connection.device_details import DeviceDetailsFrame
from protobench.presentation.areas.profiles_window import ProfilesWindow
from protobench.presentation.context import UiContext


def _tooltip_red_pixels(text: str, token: str, parent: QWidget) -> int:
    QToolTip.hideText()
    QApplication.processEvents()
    QToolTip.showText(parent.mapToGlobal(QPoint(10, 10)), text, parent)
    try:
        QApplication.processEvents()
        labels = [
            widget
            for widget in QApplication.allWidgets()
            if isinstance(widget, QLabel) and widget.isVisible() and token in widget.text()
        ]
        assert labels, f"no visible tooltip label carrying {token!r} found"
        reds = 0
        for label in labels:
            label.resize(420, 80)
            image = QImage(420, 80, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.white)
            label.render(image)
            buf = bytes(image.constBits())
            for offset in range(0, len(buf), 4):
                blue, green, red = buf[offset], buf[offset + 1], buf[offset + 2]
                if red > 200 and green < 80 and blue < 80:
                    reds += 1
        return reds
    finally:
        QToolTip.hideText()
        QApplication.processEvents()


@pytest.mark.xfail(strict=True, reason="ATK-a1-widgets-1")
def test_device_property_tooltip_does_not_render_html_markup(ui_ctx: UiContext) -> None:
    frame = DeviceDetailsFrame(ui_ctx, lambda: None)
    frame.show_entry(device_entry())
    frame.show()
    try:
        tips = _tree_tooltips(frame.tree)
        assert tips, "expected a tooltip set from the device property value"
        reds = _tooltip_red_pixels(tips[0], DEVICE_TOKEN, frame.tree)
        assert reds == 0, (
            f"device property tooltip rendered as HTML markup ({reds} red pixels painted "
            f"from <font color> tag); tooltip={tips[0]!r}"
        )
    finally:
        frame.close()
        frame.deleteLater()
        QApplication.processEvents()


@pytest.mark.xfail(strict=True, reason="ATK-a1-widgets-2")
def test_profile_name_tooltip_does_not_render_html_markup(ui_ctx: UiContext) -> None:

    files = ui_ctx.connection_files
    managed = files.new_path()
    files.change(managed, None, profile_with_markup_name())
    win = ProfilesWindow(ui_ctx)
    try:
        win.reload()
        assert win.profiles.count() == 1, f"expected 1 profile, got {win.profiles.count()}"
        win.profiles.setCurrentRow(0)
        win._selection()
        tip = win.details["name"].toolTip()
        assert tip, "expected profile name detail tooltip"
        reds = _tooltip_red_pixels(tip, PROFILE_TOKEN, win.details["name"])
        assert reds == 0, (
            f"profile file name tooltip rendered as HTML markup ({reds} red pixels painted "
            f"from <font color> tag); tooltip={tip!r}"
        )
    finally:
        win.close()
        win.deleteLater()
        QApplication.processEvents()


def _tree_tooltips(tree: QTreeWidget) -> list[str]:
    out: list[str] = []
    for row in range(tree.topLevelItemCount()):
        group = tree.topLevelItem(row)
        assert group is not None
        for child_row in range(group.childCount()):
            tip = group.child(child_row).toolTip(1)
            if tip:
                out.append(tip)
    return out
