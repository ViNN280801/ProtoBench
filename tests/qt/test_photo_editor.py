"""Exercise the crop through the same dialog used by the profile manager."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.connection_profiles import MAX_IMAGE_SIDE
from protobench.presentation.connection.photo_editor import PhotoEditor
from protobench.presentation.context import UiContext
from qt.test_shift_wheel import wheel

pytestmark = pytest.mark.qt


def _stripes() -> QImage:
    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    for x in range(40, 80):
        for y in range(40):
            image.setPixelColor(x, y, QColor(Qt.GlobalColor.blue))
    image.setDevicePixelRatio(2)
    image.setText("note", "example")
    return image


@pytest.fixture
def editor(qtbot: QtBot, ui_ctx: UiContext) -> Iterator[PhotoEditor]:
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = PhotoEditor(ui_ctx, _stripes(), parent)
    dialog.show()
    QApplication.processEvents()
    yield dialog


def test_export_pixels_and_quarter_turns(editor: PhotoEditor) -> None:
    original = editor.result_image()
    assert original.size() == QSize(80, 40)
    assert original.format() == QImage.Format.Format_RGBA8888
    assert original.devicePixelRatio() == 1
    assert not original.textKeys()
    editor.right.click()
    rotated = editor.result_image()
    assert rotated.size() == QSize(40, 80)
    assert rotated.pixelColor(20, 5) == QColor(Qt.GlobalColor.red)
    assert rotated.pixelColor(20, 75) == QColor(Qt.GlobalColor.blue)
    editor.left.click()
    assert editor.result_image() == original
    editor.left.click()
    assert editor.angle.value() == 270
    editor.angle.setValue(360)
    assert editor.result_image() == original
    editor.apply_button.click()
    assert editor.result() == QDialog.DialogCode.Accepted


def test_precision_rotation_preview_and_reset(editor: PhotoEditor, ui_ctx: UiContext) -> None:
    original = editor.result_image()
    editor.angle.setValue(37.5)
    assert editor.angle_slider.value() == 375
    result = editor.result_image()
    assert result.pixelColor(0, 0).alpha() == 0
    assert result.pixelColor(result.rect().center()).alpha() == 255
    editor.preview.click()
    assert editor.canvas.grab().width() > 0
    editor.resize(540, 410)
    QApplication.processEvents()
    assert editor.result_image() == result
    editor.angle_slider.setValue(1200)
    assert editor.angle.value() == 120
    editor.zoom.setValue(250)
    assert editor.zoom_slider.value() == 250
    editor.ratio.setCurrentIndex(1)
    ui_ctx.translator.set_language("ru")
    assert editor.windowTitle() == ui_ctx.t("photo_editor.title")
    assert editor.angle.value() == 120
    editor.reset_button.click()
    assert editor.result_image() == original
    assert editor.zoom.value() == 100
    assert editor.ratio.currentIndex() == 0
    editor.cancel_button.click()
    assert editor.result() == QDialog.DialogCode.Rejected


def test_drag_and_keyboard_position_the_crop(editor: PhotoEditor) -> None:
    editor.ratio.setCurrentIndex(2)
    editor.zoom_slider.setValue(200)
    crop = editor.result_image()
    assert crop.width() == crop.height()
    canvas = editor.canvas
    center = canvas.rect().center()
    end = center + QPoint(45, 0)
    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=center)
    QTest.mouseMove(canvas, end)
    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
    moved = editor.result_image()
    assert moved != crop
    assert moved.pixelColor(moved.rect().center()) == QColor(Qt.GlobalColor.red)
    QTest.keyClick(canvas, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    assert editor.result_image() != moved
    editor.reset_button.click()
    assert editor.result_image().size() == QSize(80, 40)


def test_output_size_wheel_and_escape(qtbot: QtBot, ui_ctx: UiContext) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    large = QImage(1800, 900, QImage.Format.Format_RGB32)
    large.fill(Qt.GlobalColor.green)
    dialog = PhotoEditor(ui_ctx, large, parent)
    dialog.show()
    assert dialog.result_image().size() == QSize(MAX_IMAGE_SIDE, MAX_IMAGE_SIDE // 2)
    for index, ratio in ((1, 4 / 3), (2, 1.0), (3, 3 / 4)):
        dialog.ratio.setCurrentIndex(index)
        result = dialog.result_image()
        assert max(result.width(), result.height()) <= MAX_IMAGE_SIDE
        assert result.width() / result.height() == pytest.approx(ratio)
    for control in (dialog.zoom_slider, dialog.angle_slider):
        wheel(control, 120, modifiers=Qt.KeyboardModifier.NoModifier)
    assert dialog.angle.value() == 0 and dialog.zoom.value() == 100
    QTest.keyClick(dialog.canvas, Qt.Key.Key_Escape)
    assert not dialog.isVisible()
