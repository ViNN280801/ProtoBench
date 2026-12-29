"""Image exports in a real plot scene."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench import lazy
from protobench.presentation.plots.export_render import render_plot_image

pytestmark = pytest.mark.qt


@pytest.fixture
def plot(qtbot: QtBot) -> Any:
    pg = lazy.pyqtgraph()
    widget = pg.PlotWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 300)
    item = widget.getPlotItem()
    item.plot([0, 1, 2], [1, 1, 1], pen=pg.mkPen("r", width=3))
    item.setRange(xRange=(0, 2), yRange=(0, 2), padding=0)
    widget.show()
    QApplication.processEvents()
    yield item


def test_svg_intrinsic_size(plot: Any, tmp_path: Path) -> None:
    path = tmp_path / "plot.svg"
    render_plot_image(plot, path, image_format="svg")
    root = ElementTree.parse(path).getroot()
    assert root.attrib["viewBox"].split() == ["0", "0", "400", "300"]
    assert root.attrib["width"] == "400"
    assert root.attrib["height"] == "300"
    assert not any("dpi" in key.lower() for key in root.attrib)


def test_png_dpi_metadata_and_ink(plot: Any, tmp_path: Path) -> None:
    before = plot.viewRange()
    widths: list[int] = []
    for dpi in (96, 300):
        path = tmp_path / f"graph-{dpi}.png"
        render_plot_image(plot, path, dpi=dpi)
        image = QImage(str(path))
        assert (image.width(), image.height()) == (round(400 * dpi / 96), round(300 * dpi / 96))
        assert image.dotsPerMeterX() == image.dotsPerMeterY() == round(dpi / 0.0254)
        reds = [
            y
            for y in range(image.height())
            if image.pixelColor(image.width() // 2, y).green() < 128
            and image.pixelColor(image.width() // 2, y).red() > 230
        ]
        assert reds
        widths.append(len(reds))
        assert plot.viewRange() == before
    assert widths[1] == pytest.approx(3 * 300 / 96, abs=1.1)
    assert plot.listDataItems()[0].curve.opts["pen"].widthF() == 3.0


def test_pdf_writer_resolution_and_landscape_paper(plot: Any, tmp_path: Path) -> None:
    import re
    import zlib

    for dpi in (150, 1200):
        target = tmp_path / f"plane-{dpi}.pdf"
        render_plot_image(plot, target, image_format="pdf", dpi=dpi)
        raw = target.read_bytes()
        assert b"/Subtype /Image" not in raw
        page = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([.0-9]+)\s+([.0-9]+)", raw)
        assert page
        assert (float(page[1]), float(page[2])) == pytest.approx((842, 595), abs=1)
        streams = [
            zlib.decompress(m[1])
            for m in re.finditer(rb"\bstream\r?\n(x.*?)\r?\nendstream", raw, re.S)
        ]
        scale = f"{72 / dpi:.2f}".encode()
        assert any(scale in stream and b" cm" in stream for stream in streams)
