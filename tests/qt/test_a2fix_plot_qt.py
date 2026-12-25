"""Qt tests for A2 plot markup escaping and look-only live canvas apply safety."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtWidgets import QApplication

from protobench.application.plot_series import PlotSeriesController
from protobench.application.plot_templates import load_template_file
from protobench.domain.plot_settings import AxisSettings, CurveSettings, PlotSettings
from protobench.presentation.context import UiContext
from protobench.presentation.plots.canvas import PlotCanvas
from security.make_a2_template import (
    PAYLOAD,
    TOKEN,
    canvas_red_pixels,
    legend_label_text,
    write_template_json,
)


def test_a2fix_template_sinks_literal_plain_text(ui_ctx: UiContext, tmp_path: Path) -> None:
    for sink in ("title", "axis", "legend"):
        path = write_template_json(tmp_path / f"{sink}.json", sink)
        loaded = load_template_file(path)
        assert loaded.ok
        series = PlotSeriesController()
        series.configure_from_settings(loaded.settings)
        canvas = PlotCanvas(ui_ctx, loaded.settings, series)
        try:
            canvas.widget.resize(800, 600)
            canvas.widget.show()
            QApplication.processEvents()
            assert canvas_red_pixels(canvas) == 0
            if sink == "title":
                plain = canvas.plot_item.titleLabel.item.toPlainText()
                assert PAYLOAD in plain
            elif sink == "axis":
                plain = canvas.plot_item.getAxis("bottom").label.toPlainText()
                assert PAYLOAD in plain
            else:
                plain = legend_label_text(canvas, TOKEN)
                assert PAYLOAD in plain
        finally:
            canvas.widget.close()
            canvas.widget.deleteLater()
            QApplication.processEvents()


def test_a2fix_all_axes_and_legend_and_plain_title_unchanged(ui_ctx: UiContext) -> None:
    settings = PlotSettings(
        title_text=PAYLOAD,
        title_visible=True,
        second_y_enabled=True,
        x=AxisSettings(title=PAYLOAD, unit="u<x>"),
        left_y=AxisSettings(title=PAYLOAD, unit=""),
        right_y=AxisSettings(title=PAYLOAD, unit="m/s"),
        curves=(
            CurveSettings(id="c1", title="role", role_title="role", legend_text=PAYLOAD, field="v"),
        ),
    )
    canvas = PlotCanvas(ui_ctx, settings, PlotSeriesController())
    try:
        canvas.widget.resize(800, 600)
        canvas.widget.show()
        QApplication.processEvents()
        assert canvas.plot_item.getAxis("bottom").label.toPlainText().startswith(PAYLOAD)
        assert canvas.plot_item.getAxis("left").label.toPlainText().startswith(PAYLOAD)
        assert canvas.plot_item.getAxis("right").label.toPlainText().startswith(PAYLOAD)
        assert PAYLOAD in canvas.plot_item.titleLabel.item.toPlainText()
        legend_plains = [label.item.toPlainText() for _sample, label in canvas.legend.items]
        assert any(PAYLOAD in p for p in legend_plains)
        assert canvas_red_pixels(canvas) == 0

        plain_title = "Plain & simple title"
        normal = replace(
            settings,
            title_text=plain_title,
            x=replace(settings.x, title="Time", unit="s"),
            left_y=replace(settings.left_y, title="Pressure", unit="Pa"),
        )
        canvas.apply_settings(normal)
        QApplication.processEvents()
        assert canvas.plot_item.titleLabel.item.toPlainText() == plain_title
        assert canvas.plot_item.getAxis("left").label.toPlainText().startswith("Pressure (Pa)")
    finally:
        canvas.widget.close()
        canvas.widget.deleteLater()
        QApplication.processEvents()


def _live_xy_settings(n_curves: int = 2) -> PlotSettings:
    return PlotSettings(
        title_text="live",
        x_mode="series",
        x_series="sx",
        x_source="r1",
        alignment_method="linear",
        max_gap_ms=100.0,
        curves=tuple(
            CurveSettings(id=f"c{i}", field=f"vy{i}", source="r1") for i in range(n_curves)
        ),
    )


def test_a2fix_live_look_apply_skips_setdata_and_aligner_rebuild(
    ui_ctx: UiContext, monkeypatch: Any
) -> None:
    s = _live_xy_settings(2)
    canvas = PlotCanvas(ui_ctx, s, PlotSeriesController(max_points=50_000))
    try:
        canvas.append_aligned_samples(
            x={("r1", "sx"): [(0.0, 10.0), (50.0, 20.0), (100.0, 30.0), (200.0, 40.0)]},
            y={
                ("r1", "vy0"): [(25.0, 1.0), (100.0, 3.0)],
                ("r1", "vy1"): [(25.0, 2.0), (100.0, 6.0)],
            },
        )
        live = canvas._live_alignment
        assert live is not None
        aligners_before = dict(live._aligners)
        pts_before = {cid: live.points(cid) for cid in ("c0", "c1")}
        counts = {"c0": 0, "c1": 0}
        for cid, item in canvas.curves.items():
            orig_set_data = item.setData

            def wrapped(
                *args: Any, _cid: str = cid, _orig: Any = orig_set_data, **kwargs: Any
            ) -> Any:
                counts[_cid] += 1
                return _orig(*args, **kwargs)

            monkeypatch.setattr(item, "setData", wrapped)

        look = replace(s, title_text=PAYLOAD, x=replace(s.x, title="X<axis>"))
        canvas.apply_settings(look)
        QApplication.processEvents()
        assert counts == {"c0": 0, "c1": 0}, f"look-only apply re-uploaded data: {counts}"
        assert all(live._aligners[cid] is aligners_before[cid] for cid in ("c0", "c1"))
        assert {cid: live.points(cid) for cid in ("c0", "c1")} == pts_before
        assert PAYLOAD in canvas.plot_item.titleLabel.item.toPlainText()

        canvas.refresh_data()
        canvas._apply_y_ranges()
        assert counts == {"c0": 0, "c1": 0}

        canvas.apply_settings(replace(look, max_gap_ms=10.0))
        assert live._aligners["c0"] is not aligners_before["c0"]
        assert counts["c0"] >= 1
    finally:
        canvas.widget.close()
        canvas.widget.deleteLater()
        QApplication.processEvents()
