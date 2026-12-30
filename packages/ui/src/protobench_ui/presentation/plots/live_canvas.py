"""Single-signal time plot. Keep every reading, simplify only the painted line."""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtWidgets import QWidget

from protobench_ui import lazy
from protobench_ui.application.plot_series import PlotSeriesController
from protobench_ui.domain.plot_settings import PlotSettings
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.plots.canvas import PlotCanvas
from protobench_ui.presentation.plots.live_buffer import LiveSeries


def _line_indices(x: Any, y: Any, columns: int, left: float, right: float) -> Any:
    """First, low, high and last in each occupied column, in acquisition order.

    Time and scratch space are O(n) for the bounded, visible trace. Use real
    timestamps because bursts and repeated timestamps make sample spacing uneven.
    """
    np: Any = lazy.numpy()
    # Keep a predecessor just off screen for continuity. A long preceding gap
    # must not compress the visible data into the last pixel.
    bins = np.floor((x - left) * (columns / (right - left))).clip(-1, columns)
    changes = bins[1:] != bins[:-1]
    starts = np.r_[0, np.flatnonzero(changes) + 1]
    groups = np.r_[0, changes.cumsum()]
    positions = np.arange(len(x))
    keep = np.zeros(len(x), dtype=bool)
    keep[starts] = True
    keep[starts - 1] = True
    for reduce in (np.minimum, np.maximum):
        extremes = reduce.reduceat(y, starts)
        matches = np.where(y == extremes[groups], positions, len(x))
        keep[np.minimum.reduceat(matches, starts)] = True
    return keep


class LiveCanvas(PlotCanvas):
    """The live dialog owns one finite, monotone time series with linear axes."""

    def __init__(self, ctx: UiContext, series: PlotSeriesController, parent: QWidget) -> None:
        super().__init__(ctx, PlotSettings(), series, parent=parent, fit_initial_time=True)
        self.vb.sigResized.connect(self._paint_line)

    def refresh_data(self) -> None:
        if not self.settings.curves:
            return
        curve = self.settings.curves[0]
        item = self.curves[curve.id]
        revision = (self.series.series_revision(curve.id),)
        painted = self._curve_render_state.get(curve.id)
        if painted != revision:
            # One snapshot feeds the plot, both ranges and the readout.
            if isinstance(self.series, LiveSeries):
                x, y = self.series.snapshot(curve.id, painted, item.getOriginalDataset())
            else:
                xs, ys = self.series.xs_ys(curve.id)
                np: Any = lazy.numpy()
                x, y = np.asarray(xs), np.asarray(ys)
            item.setData(x, y, skipFiniteCheck=True)
            self._curve_render_state[curve.id] = revision
        if not self.auto_scroll_paused:
            self._follow_latest()
        elif curve.marker == "none":
            self._paint_line()

    def _on_translator_changed(self, _lang: str) -> None:
        if not self.dropped_label.isHidden():
            self._show_range_warning()

    def _show_range_warning(self) -> None:
        label = self.dropped_label
        text = self._ctx.t("live_plot.range_unavailable")
        label.setText(text)
        label.setAccessibleName(text)
        label.setWordWrap(True)
        label.setMaximumWidth(self.widget.width())
        label.adjustSize()
        label.show()
        label.raise_()

    def _follow_latest(self) -> None:
        if not self.settings.curves:
            return
        item = self.curves[self.settings.curves[0].id]
        x, y = item.getOriginalDataset()
        if x is None or not len(x):
            self.dropped_label.hide()
            return
        window = self.settings.auto_scroll_window_s
        last = float(x[-1])
        first = float(x[0]) if self._fit_all_time else max(float(x[0]), last - window)
        pad = (last - first) * 0.04 if last > first else min(0.5, window / 2)
        low = first - pad
        visible = y[x.searchsorted(low) :]
        bottom, top = float(visible.min()), float(visible.max())
        margin = (top - bottom) * 0.08 if top > bottom else max(abs(bottom) * 0.05, 0.05)
        lower, upper = bottom - margin, top + margin
        # ViewBox needs both the span and the sum for its quantization limit.
        # Hide only the line when finite readings cannot form a screen transform.
        span = upper - lower
        if not (
            math.isfinite(lower + upper)
            and math.isfinite(span)
            and span > 0
            and math.isfinite(max(1.0, self.vb.height()) / span)
        ):
            item.hide()
            self._show_range_warning()
            return
        self.dropped_label.hide()
        item.show()
        # One range change also means a single grid update for both axes.
        self.vb.setRange(xRange=(low, last + pad), yRange=(lower, upper), padding=0)
        self._paint_line()

    def pause_auto_scroll(self) -> None:
        if not self.auto_scroll_paused and self.settings.curves:
            # Manual pan/zoom needs full detail, even outside the previous time window.
            item = self.curves[self.settings.curves[0].id]
            x, y = item.getData()
            if x is not None and len(x) > 1:
                item.curve.setData(x, y)
        super().pause_auto_scroll()

    def _paint_line(self) -> None:
        if not self.settings.curves:
            return
        curve = self.settings.curves[0]
        item = self.curves.get(curve.id)
        if item is None or not item.isVisible() or curve.marker != "none":
            return
        x, y = item.getData()
        if x is None or not len(x):
            return
        if len(x) == 1:
            # A line has no visible segment until the second reading.
            color = item.opts["pen"].color()
            item.scatter.setData(x=x, y=y, pen=color, brush=color, symbol="o", size=6)
            item.scatter.show()
            return
        if self.auto_scroll_paused:
            return
        columns = max(1, int(self.vb.width() * self.widget.devicePixelRatioF()))
        left, right = self.vb.viewRange()[0]
        start = max(0, int(x.searchsorted(left)) - 1)
        if right > left and len(x) - start > 4 * columns:
            x, y = x[start:], y[start:]
            keep = _line_indices(x, y, columns, left, right)
            item.curve.setData(x[keep], y[keep])
        elif len(item.curve.getData()[0]) != len(x):
            item.curve.setData(x, y)
