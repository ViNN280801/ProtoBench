"""A2 plot templates: text from template files must never render as HTML markup.

Full-scale measured on base c3353be8 (real load_template_file JSON loader returning
ok=True with zero issues, real PlotCanvas on ui_ctx, 800x600 widget render):
- ATK-template-1: title_text "<font color='#ff0000'>QZLEG7</font>" reaches
  PlotItem.setTitle (canvas.py:699) -> pyqtgraph LabelItem.setText wraps text in a
  <span> and calls QGraphicsTextItem.setHtml. Title label toPlainText() became 'QZLEG7'
  (tag stripped, not literal) and 117 saturated red pixels were painted.
- ATK-template-2: x.title markup reaches AxisItem.setLabel (canvas.py:689) -> _updateLabel
  calls label.setHtml. Axis label QGraphicsTextItem plain text became 'QZLEG7 ' and 117
  red pixels were painted.
- ATK-template-3: curve legend_text markup reaches legend.addItem (canvas.py:881) ->
  LabelItem(name) setHtml. Visible legend QGraphicsTextItem plain text became 'QZLEG7'
  and 102 red pixels were painted.
Simulation of the escape fix (html.escape(payload, quote=True)) produced reds=0 and
plain text containing the exact literal payload for all three sinks, so assertions
below pass for either html.escape or Qt.PlainText fixes. PS 14.9 / 7.1 and AD 10
("texts from devices and files in widgets: Qt.PlainText everywhere data is shown;
Qt::AutoText renders markup") count markup rendering from a file as harm.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from security.make_a2_template import (
    PAYLOAD,
    TOKEN,
    canvas_red_pixels,
    legend_label_text,
    open_template_canvas,
    write_template_json,
)
from protobench.presentation.context import UiContext


@pytest.mark.xfail(
    strict=True,
    reason="ATK-template-1: plot template title_text HTML rendered as rich text in plot title",
)
def test_template_title_text_renders_literal_not_html(ui_ctx: UiContext, tmp_path: Path) -> None:
    path = write_template_json(tmp_path / "title.json", "title")
    canvas, ok = open_template_canvas(ui_ctx, path)
    try:
        assert ok is True, "hostile title template was unexpectedly refused by parser"
        app = QApplication.instance()
        assert app is not None
        app.processEvents()
        reds = canvas_red_pixels(canvas)
        plain = canvas.plot_item.titleLabel.item.toPlainText()
        assert reds == 0 and PAYLOAD in plain, (
            f"plot title rendered HTML markup from template file: red_pixels={reds}, "
            f"plain_text={plain!r} (expected literal {PAYLOAD!r})"
        )
    finally:
        canvas.widget.close()
        canvas.widget.deleteLater()
        QApplication.processEvents()


@pytest.mark.xfail(
    strict=True,
    reason="ATK-template-2: plot template axis title HTML rendered as rich text in axis label",
)
def test_template_axis_title_renders_literal_not_html(ui_ctx: UiContext, tmp_path: Path) -> None:
    path = write_template_json(tmp_path / "axis.json", "axis")
    canvas, ok = open_template_canvas(ui_ctx, path)
    try:
        assert ok is True, "hostile axis template was unexpectedly refused by parser"
        app = QApplication.instance()
        assert app is not None
        app.processEvents()
        reds = canvas_red_pixels(canvas)
        axis_item = canvas.plot_item.getAxis("bottom").label
        plain = axis_item.toPlainText()
        assert reds == 0 and PAYLOAD in plain, (
            f"plot X axis label rendered HTML markup from template file: red_pixels={reds}, "
            f"plain_text={plain!r}"
        )
    finally:
        canvas.widget.close()
        canvas.widget.deleteLater()
        QApplication.processEvents()


@pytest.mark.xfail(
    strict=True,
    reason="ATK-template-3: plot template curve legend_text HTML rendered in legend label",
)
def test_template_legend_text_renders_literal_not_html(ui_ctx: UiContext, tmp_path: Path) -> None:
    path = write_template_json(tmp_path / "legend.json", "legend")
    canvas, ok = open_template_canvas(ui_ctx, path)
    try:
        assert ok is True, "hostile legend template was unexpectedly refused by parser"
        app = QApplication.instance()
        assert app is not None
        app.processEvents()
        reds = canvas_red_pixels(canvas)
        plain = legend_label_text(canvas, TOKEN)
        assert reds == 0 and PAYLOAD in plain, (
            f"plot legend rendered HTML markup from template file: red_pixels={reds}, "
            f"plain_text={plain!r}"
        )
    finally:
        canvas.widget.close()
        canvas.widget.deleteLater()
        QApplication.processEvents()
