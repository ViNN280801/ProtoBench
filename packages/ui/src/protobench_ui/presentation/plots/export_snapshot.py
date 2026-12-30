"""Snapshot a plot on the GUI thread, replay its drawing commands off screen."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFile, QIODevice, QMarginsF, QRectF
from PySide6.QtGui import (
    QColor,
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPen,
    QPicture,
)

from protobench_ui import lazy
from protobench_ui.application.export_image import ImagePlan, MM_PER_INCH


def plot_size(item: Any) -> tuple[int, int]:
    if item is not None:
        rect = item.mapRectToDevice(item.boundingRect())
        if rect is not None and not rect.isEmpty():
            return max(1, int(rect.width())), max(1, int(rect.height()))
    return 640, 480


def plotted_points(item: Any) -> int:
    """Count visible samples without copying data, including the secondary axis."""
    if item is None:
        return 0
    pg = lazy.pyqtgraph()
    return sum(
        len(curve.xData)
        for curve in item.scene().items(item.sceneBoundingRect())
        if isinstance(curve, pg.PlotCurveItem) and curve.xData is not None
    )


def _paper() -> QPageLayout:
    return QPageLayout(
        QPageSize(QPageSize.PageSizeId.A4),
        QPageLayout.Orientation.Landscape,
        QMarginsF(10, 10, 10, 10),
        QPageLayout.Unit.Point,
    )


def _scaled_pen(pen: QPen, scale: float) -> QPen:
    copy = QPen(pen)
    if copy.isCosmetic():
        copy.setWidthF((copy.widthF() or 1.0) * scale)
        copy.setCosmetic(True)
    return copy


def _axis_picture(axis: Any, scale: float) -> QPicture:
    """Render scaled copies of the axis and tick strokes without restyling the axis."""
    picture = QPicture()
    painter = QPainter(picture)
    try:
        specs = axis.generateDrawSpecs(painter)
        if specs is not None:
            (pen, start, end), ticks, labels = specs
            line = (_scaled_pen(pen, scale), start, end)
            marks = [(_scaled_pen(p, scale), a, b) for p, a, b in ticks]
            axis.drawPicture(painter, line, marks, labels)
    finally:
        painter.end()
    return picture


def _scale_strokes(stack: ExitStack, item: Any, scale: float) -> None:
    """Qt ignores painter transforms for cosmetic strokes. Scale once at capture.

    Use replacement pens, leaving the shared originals, data bounds, labels and
    on-screen axis cache intact. Calling setPen here would change the layout.
    """
    pg = lazy.pyqtgraph()
    for obj in item.scene().items(item.sceneBoundingRect()):
        if isinstance(obj, pg.PlotCurveItem):
            pen = obj.opts["pen"]
            if isinstance(pen, QPen) and pen.isCosmetic():
                stack.callback(obj.opts.__setitem__, "pen", pen)
                obj.opts["pen"] = _scaled_pen(pen, scale)
        elif isinstance(obj, pg.AxisItem):
            # AxisItem.paint replays this cache. Restore it even if drawing fails.
            stack.callback(setattr, obj, "picture", obj.picture)
            obj.picture = _axis_picture(obj, scale)


@dataclass(frozen=True, slots=True)
class PlotSnapshot:
    """Self-contained drawing commands. No scene or widget crosses threads."""

    drawing: QPicture
    background: QColor
    width: float
    height: float
    plan: ImagePlan

    @classmethod
    def capture(cls, exporter: Any, plan: ImagePlan, bg: Any) -> PlotSnapshot:
        if not plan.fits:
            raise ValueError("invalid raster dimensions")
        source = QRectF(exporter.getSourceRect())
        width, height = source.width(), source.height()
        if source.isEmpty():
            raise ValueError("empty plot")
        if plan.pixels is None:
            page = _paper().paintRectPixels(plan.dpi)
            size = page.width(), page.height()
        else:
            size = plan.pixels
        scale = min(size[0] / width, size[1] / height)
        drawing = QPicture()
        painter = QPainter(drawing)
        with ExitStack() as restore:
            restore.callback(painter.end)
            restore.callback(exporter.setExportMode, False)
            exporter.setExportMode(True, {"antialias": True, "background": bg, "painter": painter})
            if scale != 1.0:
                _scale_strokes(restore, exporter.item, scale)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            exporter.getScene().render(painter, QRectF(0, 0, width, height), source)
        return cls(drawing, QColor(bg), width, height, plan)

    def _paint(self, device: QImage | QPdfWriter) -> None:
        painter = QPainter()
        if not painter.begin(device):
            raise RuntimeError("image painter init failed")
        try:
            page = painter.viewport()
            if isinstance(device, QPdfWriter):
                painter.fillRect(page, self.background)
            scale = min(page.width() / self.width, page.height() / self.height)
            painter.translate(
                (page.width() - self.width * scale) / 2, (page.height() - self.height * scale) / 2
            )
            # QPicture.play already scales from its logical DPI to the target DPI.
            painter.scale(
                scale * self.drawing.logicalDpiX() / device.logicalDpiX(),
                scale * self.drawing.logicalDpiY() / device.logicalDpiY(),
            )
            if not self.drawing.play(painter):
                raise RuntimeError("plot replay failed")
        finally:
            painter.end()

    def save(self, path: Path) -> None:
        if self.plan.pixels is not None:
            image = QImage(*self.plan.pixels, QImage.Format.Format_ARGB32)
            if image.isNull():
                raise MemoryError("PNG allocation failed")
            image.fill(self.background)
            self._paint(image)
            # Apply physical density only after painting to avoid scaling fonts twice.
            dpm = round(self.plan.dpi * 1000 / MM_PER_INCH)
            image.setDotsPerMeterX(dpm)
            image.setDotsPerMeterY(dpm)
            # Both atomic writers keep the .png suffix on the staging file.
            if not image.save(str(path)):
                raise OSError("PNG write failed")
            return
        file = QFile(str(path))
        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(file.errorString())
        try:
            writer = QPdfWriter(file)
            writer.setResolution(self.plan.dpi)
            if not writer.setPageLayout(_paper()):
                raise RuntimeError("unsupported page size")
            self._paint(writer)
            del writer
            if not file.flush() or file.error() != QFile.FileError.NoError:
                raise OSError(file.errorString())
        finally:
            file.close()
