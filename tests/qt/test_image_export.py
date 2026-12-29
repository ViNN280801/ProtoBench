"""Image exports in a real plot scene."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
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
