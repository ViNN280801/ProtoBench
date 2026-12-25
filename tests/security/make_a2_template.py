"""Builders for A2 hostile plot template markup tests (ATK-template-1..3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QGraphicsTextItem

from protobench.application.plot_series import PlotSeriesController
from protobench.application.plot_templates import load_template_file
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.context import UiContext
from protobench.presentation.plots.canvas import PlotCanvas

TOKEN = "QZLEG7"
PAYLOAD = f"<font color='#ff0000'>{TOKEN}</font>"


def build_template_tree(sink: str) -> dict[str, Any]:
    """Plot template JSON dict with valid schema carrying markup at one sink."""
    d = PlotSettings().to_dict()
    d["title_text"] = ""
    d["title_visible"] = True
    d["x"]["title"] = "X"
    d["x"]["unit"] = ""
    if sink == "title":
        d["title_text"] = PAYLOAD
        curve = CurveSettings(
            id="c1", title="plain curve", field="v", source="r1:s1", end_label=False
        ).to_dict()
    elif sink == "axis":
        d["x"]["title"] = PAYLOAD
        curve = CurveSettings(
            id="c1", title="plain curve", field="v", source="r1:s1", end_label=False
        ).to_dict()
    elif sink == "legend":
        curve = CurveSettings(
            id="c1",
            title="",
            role_title="",
            legend_text=PAYLOAD,
            field="v",
            source="r1:s1",
            end_label=False,
        ).to_dict()
    else:
        raise ValueError(f"unknown sink {sink}")
    d["curves"] = [curve]
    return d


def write_template_json(path: Path, sink: str) -> Path:
    path.write_text(json.dumps(build_template_tree(sink)), encoding="utf-8")
    return path


def open_template_canvas(ctx: UiContext, path: Path) -> tuple[PlotCanvas, bool]:
    """Load template through production file loader and attach real PlotCanvas."""
    loaded = load_template_file(path)
    series = PlotSeriesController()
    series.configure_from_settings(loaded.settings)
    canvas = PlotCanvas(ctx, loaded.settings, series)
    canvas.widget.resize(800, 600)
    canvas.widget.show()
    return canvas, loaded.ok


def canvas_red_pixels(canvas: PlotCanvas) -> int:
    """Render actual PlotWidget offscreen and count saturated red pixels."""
    w, h = canvas.widget.width(), canvas.widget.height()
    image = QImage(w, h, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    canvas.widget.render(painter)
    painter.end()
    buf = bytes(image.constBits())
    stride = image.bytesPerLine()
    reds = 0
    for y in range(h):
        row = y * stride
        for x in range(w):
            off = row + x * 4
            if buf[off + 2] > 200 and buf[off + 1] < 80 and buf[off] < 80:
                reds += 1
    return reds


def legend_label_text(canvas: PlotCanvas, token: str) -> str:
    """Plain text of visible QGraphicsTextItem legend label containing token."""
    matches = [
        gi.toPlainText()
        for gi in canvas.widget.scene().items()
        if isinstance(gi, QGraphicsTextItem) and gi.isVisible() and token in gi.toPlainText()
    ]
    assert matches, f"no visible legend label item containing {token!r} found"
    return matches[0]
