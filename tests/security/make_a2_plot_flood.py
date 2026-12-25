"""Builders for A2 live plot and incremental alignment flood tests."""

from __future__ import annotations

import time
from collections.abc import Hashable, Iterable
from dataclasses import replace

from PySide6.QtWidgets import QApplication

from protobench.application.plot_series import LivePlotAlignment, PlotSeriesController
from protobench.domain.plot_settings import CurveSettings, PlotSettings, parse_plot_settings
from protobench.presentation.context import UiContext
from protobench.presentation.plots.canvas import PlotCanvas


def xy_plot_settings(curves_count: int) -> PlotSettings:
    d = PlotSettings().to_dict()
    d["x_mode"] = "series"
    d["x_series"] = "sx"
    d["x_source"] = "r1"
    d["curves"] = [
        CurveSettings(id=f"c{i}", field=f"vy{i}", source="r1", title=f"T{i}").to_dict()
        for i in range(curves_count)
    ]
    parsed = parse_plot_settings(d)
    assert parsed.ok, f"xy plot settings failed to parse: {parsed.issues}"
    return parsed.settings


def run_single_sample_live_pushes(n: int) -> tuple[float, int]:
    """Drive LivePlotAlignment.push one sample at a time with Y 10 ms behind X."""
    s = xy_plot_settings(1)
    live = LivePlotAlignment(s)
    t0 = time.perf_counter()
    for i in range(n):
        xmap: dict[Hashable, Iterable[object]] = {("r1", "sx"): [(float(i), 1.0)]}
        ymap: dict[Hashable, Iterable[object]] = {("r1", "vy0"): [(float(i - 10), 2.0)]}
        live.push(x=xmap, y=ymap)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    xs, _ys = live.points("c0")
    return elapsed_ms, len(xs)


def run_live_retention_count(npoints: int) -> int:
    """Push monotonic points on one live curve and return publicly visible retained count."""
    s = xy_plot_settings(1)
    live = LivePlotAlignment(s)
    batch = 10_000
    for start in range(0, npoints, batch):
        xs = [((start + k) * 0.1, 1.0) for k in range(min(batch, npoints - start))]
        ymap: dict[Hashable, Iterable[object]] = {("r1", "vy0"): [(t + 0.02, 2.0) for t, _ in xs]}
        xmap: dict[Hashable, Iterable[object]] = {("r1", "sx"): xs}
        live.push(x=xmap, y=ymap)
    kept, _ys = live.points("c0")
    return len(kept)


def run_live_look_apply(ctx: UiContext, curves: int, batches: int, batch_n: int) -> float:
    """Push live samples into real PlotCanvas then apply look-only title change."""
    s = xy_plot_settings(curves)
    canvas = PlotCanvas(ctx, s, PlotSeriesController(max_points=50_000))
    try:
        for b in range(batches):
            tb = b * 20_000.0
            xs = [(tb + k * 10.0, 1.0) for k in range(batch_n)]
            ymap: dict[Hashable, Iterable[object]] = {
                (cv.source, cv.field): [(t + 2.0, float(i)) for t, _ in xs]
                for i, cv in enumerate(s.curves)
            }
            canvas.append_aligned_samples(x={("r1", "sx"): xs}, y=ymap)
        t0 = time.perf_counter()
        canvas.apply_settings(replace(s, title_text="look changed"))
        return (time.perf_counter() - t0) * 1000.0
    finally:
        canvas.widget.close()
        canvas.widget.deleteLater()
        QApplication.processEvents()
