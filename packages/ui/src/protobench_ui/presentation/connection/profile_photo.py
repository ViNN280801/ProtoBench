"""Read a local raster, edit a disposable copy and embed only the visible pixels."""

from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QSize, Qt
from PySide6.QtGui import QImage, QImageReader, QImageWriter, QPainter, QPixmap
from PySide6.QtWidgets import QDialog, QFileDialog, QWidget

from protobench_ui.application.connection_profiles import MAX_IMAGE_BYTES, MAX_IMAGE_SIDE
from protobench_ui.presentation import messages
from protobench_ui.presentation.connection.photo_editor import PhotoEditor
from protobench_ui.presentation.connection.profile_tools import file_task
from protobench_ui.presentation.context import UiContext

_FORMATS = ((b"\x89PNG\r\n\x1a\n", b"png"), (b"\xff\xd8\xff", b"jpeg"))
_MAX_SIDE = 16384
_MAX_PIXELS = 32_000_000
_EDIT_SIZE = 2048


def _decode(data: bytes, *, stored: bool) -> QImage:
    fmt = next((kind for magic, kind in _FORMATS if data.startswith(magic)), b"")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        fmt = b"webp"
    if not fmt or (stored and (fmt != b"png" or len(data) > MAX_IMAGE_BYTES)):
        raise ValueError
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, fmt)
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(True)
    size = reader.size()
    side = max(size.width(), size.height())
    if (
        size.isEmpty()
        or side > (MAX_IMAGE_SIDE if stored else _MAX_SIDE)
        or size.width() * size.height() > _MAX_PIXELS
        or reader.supportsAnimation()
    ):
        raise ValueError
    if side > _EDIT_SIZE:
        reader.setScaledSize(
            size.scaled(QSize(_EDIT_SIZE, _EDIT_SIZE), Qt.AspectRatioMode.KeepAspectRatio)
        )
    photo = reader.read()
    if photo.isNull():
        raise ValueError
    return photo


def photo_pixmap(data: bytes | None, width: int, height: int) -> QPixmap:
    """Decode only the bounded PNG carried by a saved profile."""
    if not data:
        return QPixmap()
    try:
        image = _decode(data, stored=True)
    except ValueError:
        return QPixmap()
    return QPixmap.fromImage(image).scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def encode_photo(image: QImage) -> bytes:
    """Do not copy source annotations, camera metadata or pixels outside the crop."""
    if image.isNull() or max(image.width(), image.height()) > MAX_IMAGE_SIDE:
        raise ValueError
    clean = QImage(image.size(), QImage.Format.Format_RGBA8888)
    clean.fill(Qt.GlobalColor.transparent)
    with QPainter(clean) as painter:
        painter.drawImage(clean.rect(), image)
    out = QBuffer()
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    if not QImageWriter(out, b"png").write(clean) or out.size() > MAX_IMAGE_BYTES:
        raise ValueError
    return bytes(out.data().data())


def _edit(ctx: UiContext, parent: QWidget, image: QImage) -> bytes | None:
    editor = PhotoEditor(ctx, image, parent)
    try:
        if editor.exec() != QDialog.DialogCode.Accepted:
            return None
        return encode_photo(editor.result_image())
    finally:
        editor.deleteLater()


def _report(ctx: UiContext, parent: QWidget) -> None:
    messages.inform(
        parent, ctx.t("photo.open"), ctx.t("photo.failed"), ctx.t("common.close"), error=True
    )


def edit_photo(ctx: UiContext, parent: QWidget, data: bytes) -> bytes | None:
    try:
        return _edit(ctx, parent, _decode(data, stored=True))
    except (OSError, ValueError):
        _report(ctx, parent)
        return None


def choose_photo(ctx: UiContext, parent: QWidget) -> bytes | None:
    chosen, _ = QFileDialog.getOpenFileName(parent, ctx.t("photo.open"), "", ctx.t("photo.filter"))
    if not chosen:
        return None
    try:
        image = file_task(
            lambda: _decode(ctx.connection_files.read_photo(Path(chosen)), stored=False)
        )
        return _edit(ctx, parent, image)
    except (OSError, ValueError):
        _report(ctx, parent)
        return None
