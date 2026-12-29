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
from protobench.application.export_image import Resources, DPI_PRESETS
from protobench.application.settings import app_keys
from protobench.presentation.context import UiContext
from protobench.presentation.plots.export_dialog import ExportDialog
from protobench.presentation.plots import export_render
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


def test_scaled_axis_ink_and_original_cache(plot: Any, tmp_path: Path) -> None:
    axis = plot.getAxis("bottom")
    axis.setPen(lazy.pyqtgraph().mkPen("b", width=3))
    axis.setTicks([[(0, "0"), (2, "2")]])
    QApplication.processEvents()
    cached = axis.picture
    target = tmp_path / "axis.png"
    render_plot_image(plot, target, dpi=300)
    image = QImage(str(target))
    column = [image.pixelColor(image.width() // 2, y) for y in range(image.height())]
    blue = sum(c.blue() > 230 and c.red() < 128 for c in column)
    assert blue == pytest.approx(3 * 300 / 96, abs=1.1)
    assert axis.picture is cached
    assert axis.pen().widthF() == 3.0


def test_failed_capture_preserves_axis_and_curve(
    plot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    axis = plot.getAxis("bottom")
    axis.setPen(lazy.pyqtgraph().mkPen("b", width=3))
    axis.setTickPen(lazy.pyqtgraph().mkPen("g", width=2))
    axis.setLabel("Time", color="#ff00ff")
    QApplication.processEvents()
    pen, ticks, cached = axis.pen(), axis.tickPen(), axis.picture
    label = axis.label.toHtml()
    curve = plot.listDataItems()[0].curve
    original = curve.opts["pen"]
    target = tmp_path / "failed.png"

    def fail(*args: Any) -> None:
        assert axis.pen() == pen and axis.tickPen() == ticks
        assert axis.label.toHtml() == label
        assert axis.picture is not cached
        assert curve.opts["pen"].widthF() > original.widthF()
        raise RuntimeError("capture interrupted")

    monkeypatch.setattr(plot.scene(), "render", fail)
    with pytest.raises(RuntimeError, match="capture interrupted"):
        render_plot_image(plot, target, dpi=600)
    assert axis.pen() == pen and axis.tickPen() == ticks
    assert axis.label.toHtml() == label
    assert axis.picture is cached
    assert curve.opts["pen"] is original
    assert not target.exists()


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


def test_image_settings_follow_format_and_language(
    qtbot: QtBot, ui_ctx: UiContext, plot: Any, tmp_path: Path
) -> None:
    dlg = ExportDialog(ui_ctx, plot_item=plot)
    dlg.show()
    dpi = dlg.dpi_combo
    assert tuple(dpi.itemData(i) for i in range(dpi.count())) == DPI_PRESETS
    assert dpi.currentData() == 96
    assert dlg.width_mm_spin.value() == 105.83
    dlg.width_mm_spin.setValue(50.8)
    dpi.setCurrentIndex(dpi.findData(300))
    assert "600" in dlg.image_hint.text()
    dlg.image_format_combo.setCurrentIndex(1)
    assert dpi.isHidden() and dlg._labels["img_dpi"].isHidden()
    assert dlg.width_mm_spin.isHidden() and "DPI" not in dlg.image_hint.text()
    dlg.image_format_combo.setCurrentIndex(2)
    assert not dpi.isHidden() and dlg.width_mm_spin.isHidden()
    assert dpi.currentData() == 150 and "A4" in dlg.image_hint.text()
    dpi.setCurrentIndex(dpi.findData(200))
    old_hint = dlg.image_hint.text()
    ui_ctx.translator.set_language("ru")
    assert dlg.image_hint.text() != old_hint
    assert dpi.currentData() == 200
    dlg.image_format_combo.setCurrentIndex(0)
    assert dpi.currentData() == 300
    target = tmp_path / "sized.png"
    dlg.target_path_override = target
    dlg.export_button.click()
    qtbot.waitUntil(lambda: dlg.last_summary is not None)
    image = QImage(str(target))
    assert (image.width(), image.height()) == (600, 450)
    assert image.dotsPerMeterX() == round(300 / 0.0254)
    dlg.close()
    restored = ExportDialog(ui_ctx, plot_item=plot)
    restored.show()
    assert restored.dpi_combo.currentData() == 300 and restored.width_mm_spin.value() == 50.8
    restored.image_format_combo.setCurrentIndex(2)
    assert restored.dpi_combo.currentData() == 200
    restored.image_reset_btn.click()
    assert restored.dpi_combo.currentData() == 96 and restored.width_mm_spin.value() == 105.83
    restored.reject()
    assert ui_ctx.settings.get(app_keys.EXPORT_PNG_DPI) == 300


def test_heavy_confirmation_cancel_and_save(
    qtbot: QtBot, ui_ctx: UiContext, plot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        export_render, "sample_resources", lambda path: Resources(1 << 30, 1 << 30, 87.5)
    )
    dlg = ExportDialog(ui_ctx, plot_item=plot)
    dlg.show()
    target = tmp_path / "original.png"
    target.write_bytes(b"KEEP")
    dlg.target_path_override = target
    dlg.dpi_combo.setCurrentIndex(dlg.dpi_combo.findData(600))
    dlg.width_mm_spin.setValue(50.8)
    dlg.export_button.click()
    qtbot.waitUntil(lambda: dlg.warning_box is not None)
    box = dlg.warning_box
    assert box is not None
    assert "87.5" in box.informativeText()
    lines = box.informativeText().splitlines()
    for prefix in ("File ", "RAM ", "Time "):
        assert any(line.startswith(prefix) for line in lines)
    assert "600" in box.informativeText() and "MiB" in box.informativeText()
    assert target.read_bytes() == b"KEEP"
    assert box.defaultButton() == box.escapeButton()
    box.defaultButton().click()
    qtbot.waitUntil(lambda: dlg.worker is None)
    assert target.read_bytes() == b"KEEP" and dlg.was_cancelled
    dlg.image_format_combo.setCurrentIndex(2)
    assert not dlg.status_label.text()
    dlg.image_format_combo.setCurrentIndex(0)
    assert ui_ctx.settings.get(app_keys.EXPORT_PNG_DPI) == 96
    dlg.export_button.click()
    qtbot.waitUntil(lambda: dlg.warning_box is not None)
    again = dlg.warning_box
    assert again is not None
    next(b for b in again.buttons() if b != again.escapeButton()).click()
    qtbot.waitUntil(lambda: dlg.last_summary is not None)
    assert QImage(str(target)).width() == 1200
    assert ui_ctx.settings.get(app_keys.EXPORT_PNG_DPI) == 600
    dlg.close()


def test_preview_always_shows_warning_after_switching_dpi(
    qtbot: QtBot, ui_ctx: UiContext, plot: Any
) -> None:
    dlg = ExportDialog(ui_ctx, plot_item=plot)
    dlg.show()
    try:
        for language in ("ru", "en"):
            ui_ctx.translator.set_language(language)
            for index in (0, 2):
                dlg.image_format_combo.setCurrentIndex(index)
                dlg.dpi_combo.setCurrentIndex(dlg.dpi_combo.findData(1200))
                QApplication.processEvents()
                hint = dlg.image_hint
                assert ui_ctx.t("plots.export_heavy_hint") in hint.text()
                assert hint.height() >= hint.heightForWidth(hint.width())
    finally:
        dlg.close()


def test_shortage_never_replaces_existing_file(
    qtbot: QtBot, ui_ctx: UiContext, plot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "exists.png"
    target.write_bytes(b"KEEP")
    dlg = ExportDialog(ui_ctx, plot_item=plot)
    dlg.show()
    dlg.target_path_override = target
    dlg.dpi_combo.setCurrentIndex(dlg.dpi_combo.findData(900))
    for resources, reason in ((Resources(disk=1), "temporary"), (Resources(memory=1), "RAM")):
        monkeypatch.setattr(export_render, "sample_resources", lambda path, r=resources: r)
        dlg.export_button.click()
        qtbot.waitUntil(lambda: dlg.worker is None)
        assert dlg.warning_box is None
        assert reason in dlg.last_error
        assert target.read_bytes() == b"KEEP"
    dlg.width_mm_spin.setValue(10000)
    dlg.export_button.click()
    assert "128 MP" in dlg.last_error and dlg.worker is None
    assert ui_ctx.settings.get(app_keys.EXPORT_PNG_DPI) == 96
    dlg.close()


def test_interrupted_pdf_when_resources_drop_after_consent(
    qtbot: QtBot, ui_ctx: UiContext, plot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "plane.pdf"
    dlg = ExportDialog(ui_ctx, plot_item=plot)
    dlg.show()
    dlg.target_path_override = target
    dlg.image_format_combo.setCurrentIndex(2)
    dlg.dpi_combo.setCurrentIndex(dlg.dpi_combo.findData(1200))
    samples = iter((Resources(), Resources(disk=1)))
    monkeypatch.setattr(export_render, "sample_resources", lambda path: next(samples))
    dlg.export_button.click()
    qtbot.waitUntil(lambda: dlg.warning_box is not None)
    box = dlg.warning_box
    assert box is not None
    assert box.informativeText().count(ui_ctx.t("plots.export_unknown")) == 3
    assert "A4" in box.informativeText()
    old = box.text()
    ui_ctx.translator.set_language("ru")
    assert old != box.text()
    next(b for b in box.buttons() if b != box.escapeButton()).click()
    qtbot.waitUntil(lambda: dlg.worker is None)
    assert not target.exists() and ui_ctx.t("plots.export_resources_changed") in dlg.last_error
    dlg.close()


def test_live_growth_cannot_bypass_resource_warning(
    qtbot: QtBot, ui_ctx: UiContext, plot: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation.plots import export_dialog

    count = 60_000

    def sample(_path: Path) -> Resources:
        nonlocal count
        count = 110_000
        return Resources(1 << 30, 1 << 30, 40.0)

    monkeypatch.setattr(export_dialog, "plotted_points", lambda item: count)
    monkeypatch.setattr(export_render, "sample_resources", sample)
    target = tmp_path / "live.pdf"
    dlg = ExportDialog(ui_ctx, plot_item=plot)
    dlg.show()
    dlg.image_format_combo.setCurrentIndex(2)
    dlg.target_path_override = target
    dlg.export_button.click()
    qtbot.waitUntil(lambda: dlg.worker is None)
    assert not target.exists() and ui_ctx.t("plots.export_resources_changed") in dlg.last_error
    dlg.close()
