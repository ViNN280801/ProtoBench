"""One lazy pyqtgraph canvas for a PS 7 plot settings object.

pyqtgraph is loaded via ``protobench.lazy`` inside ``PlotCanvas.__init__`` (called only when
a real plot widget is created), never at module import time. No direct numpy/pyqtgraph import
exists anywhere in this file (AST layer rule).
"""

from __future__ import annotations

import math
import types
from collections.abc import Callable, Hashable, Iterable, Mapping
from contextlib import ExitStack
from typing import Any

from PySide6.QtCore import Qt, QObject
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLabel

from protobench_ui import lazy
from protobench_ui.application.plot_series import (
    LivePlotAlignment,
    PlotSeriesController,
    compute_plot_alignment,
    escape_plot_markup,
    materialize_sample_map,
)
from protobench_ui.domain.plot_settings import (
    CurveSettings,
    FontStyle,
    GridLineStyle,
    LegendSettings,
    PlotSettings,
    curve_color,
    display_legend_label,
    smoothed_curve_points,
)
from protobench_ui.domain.alignment import Sample
from protobench_ui.presentation.context import UiContext

GRID_MAX_LINES = 200

_LEGEND_ANCHORS: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
    "top_left": ((0.0, 0.0), (0.0, 0.0)),
    "top_right": ((1.0, 0.0), (1.0, 0.0)),
    "bottom_left": ((0.0, 1.0), (0.0, 1.0)),
    "bottom_right": ((1.0, 1.0), (1.0, 1.0)),
}


def grid_segments(
    lo: float,
    hi: float,
    cross_lo: float,
    cross_hi: float,
    step: float,
    *,
    vertical: bool,
    max_lines: int = GRID_MAX_LINES,
) -> tuple[list[float], list[float]]:
    """Coordinate arrays (with ``connect='pairs'``) for parallel grid lines in a range."""
    if not all(math.isfinite(v) for v in (lo, hi, cross_lo, cross_hi, step)):
        return [], []
    if step <= 0 or hi <= lo or cross_hi <= cross_lo:
        return [], []
    factor = (
        max(1, math.ceil((hi - lo) / (step * max_lines))) if step * max_lines < (hi - lo) else 1
    )
    actual_step = step * factor
    start = math.ceil(lo / actual_step) * actual_step
    xs: list[float] = []
    ys: list[float] = []
    value = start
    count = 0
    while value <= hi and count < max_lines:
        if vertical:
            xs.extend((value, value))
            ys.extend((cross_lo, cross_hi))
        else:
            xs.extend((cross_lo, cross_hi))
            ys.extend((value, value))
        value += actual_step
        count += 1
    return xs, ys


def _ignore_wheel_event(_self: Any, ev: Any) -> None:
    ev.ignore()


def _qt_pen_style(style: str) -> Qt.PenStyle:
    mapping = {
        "solid": Qt.PenStyle.SolidLine,
        "dash": Qt.PenStyle.DashLine,
        "dot": Qt.PenStyle.DotLine,
        "dash_dot": Qt.PenStyle.DashDotLine,
    }
    return mapping.get(style, Qt.PenStyle.SolidLine)


def _make_tick_strings(fmt: str, fallback: Callable[..., Any]) -> Callable[..., list[str]]:
    def tick_strings(self: Any, values: list[float], scale: float, spacing: float) -> list[str]:
        if fmt == "decimal":
            return [f"{float(v):.4f}".rstrip("0").rstrip(".") or "0" for v in values]
        if fmt == "scientific":
            return [f"{float(v):.2e}" for v in values]
        result = fallback(values, scale, spacing)
        return [str(x) for x in result]

    return tick_strings


def _padded_y_range(values: list[float]) -> tuple[float, float] | None:
    if not values:
        return None
    lo = min(values)
    hi = max(values)
    span = hi - lo
    pad = span * 0.08 if span > 0 else max(abs(lo) * 0.05, 0.05)
    return lo - pad, hi + pad


class PlotCanvas(QObject):
    """pyqtgraph widget wrapper bound to its own isolated ``PlotSeriesController``."""

    def __init__(
        self,
        ctx: UiContext,
        settings: PlotSettings,
        series: PlotSeriesController,
        *,
        parent: Any = None,
        on_auto_scroll_change: Callable[[], None] | None = None,
        fit_initial_time: bool = False,
    ) -> None:
        super().__init__(parent if isinstance(parent, QObject) else None)
        pg: Any = lazy.pyqtgraph()
        self._pg = pg
        self._ctx = ctx
        self._series = series
        self._on_auto_scroll_change = on_auto_scroll_change
        self._fit_initial_time = fit_initial_time
        self._fit_all_time = False
        self.settings = settings
        self.widget: Any = pg.PlotWidget(parent=parent)
        self.plot_item: Any = self.widget.getPlotItem()
        self.vb: Any = self.plot_item.getViewBox()
        self.right_view_box: Any | None = None
        self._right_axis_linked = False
        self.legend: Any = None
        self.curves: dict[str, Any] = {}
        self.end_labels: dict[str, Any] = {}
        self._curve_render_state: dict[str, tuple[Any, ...]] = {}
        self._external_samples: dict[Hashable, tuple[Sample, ...]] = {}
        self._external_mode = False
        self._live_mode = False
        self._external_revision = 0
        self._live_alignment: LivePlotAlignment | None = None
        self._view_cache_key: tuple[Any, ...] | None = None
        self._view_cache: Any = None
        self._y_range_key: tuple[Any, ...] | None = None
        self._skew_points_rendered: tuple[tuple[float, float], ...] = ()
        self.dropped_count = 0
        self._legend_signature: tuple[Any, ...] | None = None
        self.grid_major_x: Any = self._make_grid_item()
        self.grid_major_y: Any = self._make_grid_item()
        self.grid_minor_x: Any = self._make_grid_item()
        self.grid_minor_y: Any = self._make_grid_item()
        self.cursor_line: Any = pg.InfiniteLine(angle=90, movable=False)
        self.cursor_line.setVisible(False)
        self.plot_item.addItem(self.cursor_line, ignoreBounds=True)
        self.cursor_text: Any = pg.TextItem(text="", anchor=(0.0, 1.0))
        self.cursor_text.setVisible(False)
        self.plot_item.addItem(self.cursor_text, ignoreBounds=True)
        self._auto_scroll_paused = False
        self._syncing_linked_x = False
        self._default_wheel_event = self.vb.wheelEvent
        self._tick_fallbacks: dict[str, Callable[..., Any]] = {}
        self._legend_position = settings.legend.position
        self.legend = self.plot_item.addLegend()
        self.skew_markers: Any = pg.ScatterPlotItem(
            size=9.0,
            symbol="o",
            pen=pg.mkPen("#d28e05"),
            brush=pg.mkBrush("#d28e05"),
        )
        self.skew_markers.setZValue(40)
        self.vb.addItem(self.skew_markers, ignoreBounds=True)
        self.skew_markers.setVisible(False)
        self.dropped_label = QLabel(self.widget)
        self.dropped_label.setObjectName("plots_dropped_count")
        self.dropped_label.setTextFormat(Qt.TextFormat.PlainText)
        self.dropped_label.setVisible(False)
        # The canvas and its widget are siblings. Either may disappear first.
        self._subscriptions = ExitStack()
        self._subscriptions.callback(ctx.translator.subscribe(self._on_translator_changed))
        self.destroyed.connect(self._subscriptions.close)
        self.widget.destroyed.connect(self._subscriptions.close)
        self.mouse_proxy: Any = pg.SignalProxy(
            self.widget.scene().sigMouseMoved, rateLimit=60, slot=self._on_proxy_position
        )
        self.vb.enableAutoRange(x=False, y=False)
        self.vb.sigRangeChanged.connect(self._on_range_changed)
        self.vb.sigRangeChangedManually.connect(self._on_manual_range)
        self.apply_settings(settings)

    @property
    def series(self) -> PlotSeriesController:
        """This canvas's isolated series controller."""
        return self._series

    @property
    def skew_marker_count(self) -> int:
        return len(self._skew_points_rendered)

    @property
    def skew_marker_points(self) -> tuple[tuple[float, float], ...]:
        return self._skew_points_rendered

    def set_series_data(
        self,
        data: Mapping[Hashable, Iterable[object]],
        *,
        replace: bool = True,
    ) -> int:
        """Set full-resolution source samples (t in ms on Sample) and draw aligned view."""
        incoming = materialize_sample_map(data)
        if replace:
            self._external_samples.clear()
        self._external_samples.update(incoming)
        self._live_alignment = None
        self._live_mode = False
        self._external_mode = True
        self._view_cache_key = None
        self._external_revision += 1
        self.refresh_data()
        return sum(len(v) for v in incoming.values())

    def load_from_store(
        self,
        store: Any,
        keys: Iterable[tuple[str, str]],
        *,
        origin_ns: float | None = None,
    ) -> None:
        """Load full stored ``SeriesStore`` buffers (never decimated view) and align."""
        from protobench_ui.application.alignment import samples_from_series_store

        data: dict[Hashable, list[Sample]] = {}
        for key in keys:
            samples = samples_from_series_store(store, key, origin_ns=origin_ns)
            data[key] = list(samples)
            data[key[1]] = list(samples)
        self.set_series_data(data)

    def append_aligned_samples(
        self,
        *,
        x: Mapping[Hashable, Iterable[object]] | None = None,
        y: Mapping[Hashable, Iterable[object]] | None = None,
        finalize: bool = False,
    ) -> int:
        """Push live chunks through the incremental aligner without moving old points."""
        if self._live_alignment is None:
            self._live_alignment = LivePlotAlignment(self.settings)
            self._external_mode = True
            self._live_mode = True
        added = self._live_alignment.push(x=x, y=y)
        if finalize:
            self._live_alignment.finalize()
        self._external_revision += 1
        self._view_cache_key = None
        self.refresh_data()
        return added

    def finalize_live_alignment(self) -> None:
        if self._live_alignment is not None:
            self._live_alignment.finalize()
            self._external_revision += 1
            self._view_cache_key = None
            self.refresh_data()

    def clear_series_data(self) -> None:
        self._external_samples.clear()
        self._external_mode = False
        self._live_mode = False
        self._live_alignment = None
        self._view_cache_key = None
        self._external_revision += 1
        self.refresh_data()

    def _on_translator_changed(self, _lang: str) -> None:
        self._refresh_alignment_overlays(force=True)

    def _alignment_view(self) -> Any:
        key = (self._external_revision, self.settings)
        if self._view_cache_key != key or self._view_cache is None:
            self._view_cache = compute_plot_alignment(self.settings, self._external_samples)
            self._view_cache_key = key
        return self._view_cache

    def _curve_points(self, curve: CurveSettings) -> tuple[tuple[float, ...], tuple[float, ...]]:
        if self._live_mode and self._live_alignment is not None:
            return self._live_alignment.points(curve.id)
        if self._external_mode:
            view = self._alignment_view()
            item = view.curves.get(curve.id)
            if item is not None:
                return item.xs, item.ys
        return self._series.xs_ys(curve.id)

    def _collect_skew_points(self) -> tuple[tuple[float, float], ...]:
        if not self.settings.show_skew_markers:
            return ()
        out: list[tuple[float, float]] = []
        if self._live_mode and self._live_alignment is not None:
            for curve in self.settings.curves:
                if curve.visible:
                    out.extend(self._live_alignment.skew_points(curve.id))
            return tuple(out)
        if self._external_mode:
            view = self._alignment_view()
            for curve in self.settings.curves:
                if curve.visible and curve.id in view.curves:
                    out.extend(view.curves[curve.id].skew_points)
        return tuple(out)

    def _refresh_alignment_overlays(self, *, force: bool = False) -> None:
        skew = self._collect_skew_points()
        if force or skew != self._skew_points_rendered:
            self._skew_points_rendered = skew
            self.skew_markers.setData([x for x, _y in skew], [y for _x, y in skew])
        self.skew_markers.setVisible(bool(skew) and self.settings.show_skew_markers)
        if self._live_mode and self._live_alignment is not None:
            drops = self._live_alignment.dropped_count()
        elif self._external_mode:
            drops = int(self._alignment_view().dropped_count)
        else:
            drops = 0
        self.dropped_count = drops
        text = self._ctx.t("plots.dropped_count", count=drops)
        if force or self.dropped_label.text() != text:
            self.dropped_label.setText(text)
            self.dropped_label.setAccessibleName(text)
        show_label = self.settings.show_dropped_count and drops > 0
        self.dropped_label.setVisible(show_label)
        if show_label:
            self.dropped_label.adjustSize()
            self.dropped_label.move(12, 40)

    @property
    def auto_scroll_paused(self) -> bool:
        return self._auto_scroll_paused

    @property
    def legend_position(self) -> str:
        return self._legend_position

    def _make_grid_item(self) -> Any:
        pg: Any = self._pg
        item = pg.PlotDataItem(pen=pg.mkPen("#808080"), connect="pairs")
        item.setZValue(-50)
        self.vb.addItem(item, ignoreBounds=True)
        return item

    def bind_time_series(
        self, series: PlotSeriesController, settings: PlotSettings, *, fit_all: bool
    ) -> None:
        """Switch isolated time traces without recycling cached pixels from a previous reader."""
        if self._series is not series:
            self._series = series
            self._curve_render_state.clear()
            self._y_range_key = None
            self._auto_scroll_paused = False
        if (
            self._fit_all_time != fit_all
            or settings.auto_scroll_window_s != self.settings.auto_scroll_window_s
        ):
            self._auto_scroll_paused = False
        self._fit_all_time = fit_all
        self.apply_settings(settings)

    def apply_settings(self, settings: PlotSettings) -> None:
        """Apply look, axes, legend and interaction flags immediately to pyqtgraph."""
        self.settings = settings
        if self._live_alignment is not None and self._live_mode:
            self._live_alignment.update_settings(settings)
        self._sync_secondary_box(settings.second_y_enabled)
        self._apply_axes_and_title(settings)
        self._apply_grid(settings)
        self._apply_curves(settings)
        self._apply_legend(settings)
        self._apply_interaction(settings)
        self._refresh_grid()
        self.refresh_data()

    def refresh_data(self) -> None:
        """Push changed series samples once per curve and keep labels/legend cheap."""
        use_right = self.settings.second_y_enabled
        is_live = self._live_mode and self._live_alignment is not None
        live_rev = self._live_alignment.revision if is_live and self._live_alignment else 0
        data_settings = None if is_live else self.settings
        for curve in self.settings.curves:
            item = self.curves.get(curve.id)
            if item is None:
                continue
            state = (
                self._series.series_revision(curve.id),
                self._external_revision,
                live_rev,
                curve,
                use_right,
                data_settings,
            )
            xs, ys = self._curve_points(curve)
            if self._curve_render_state.get(curve.id) != state:
                if curve.smoothing:
                    sx, sy = smoothed_curve_points(xs, ys)
                    item.setData(sx, sy)
                else:
                    item.setData(list(xs), list(ys))
                self._curve_render_state[curve.id] = state
                label_item = self.end_labels.get(curve.id)
                if label_item is not None and xs:
                    label_item.setPos(xs[-1], ys[-1])
            label_item = self.end_labels.get(curve.id)
            if label_item is not None:
                label_text = display_legend_label(curve)
                if label_item.toPlainText() != label_text:
                    label_item.setText(label_text)
                has_pts = bool(xs)
                vis = curve.end_label and curve.visible and has_pts
                if label_item.isVisible() != vis:
                    label_item.setVisible(vis)
        self._apply_legend(self.settings)
        if not self._auto_scroll_paused:
            if self.settings.auto_scroll or self.settings.x.range_mode == "follow":
                self._follow_latest()
            else:
                self._apply_y_ranges()
        self._refresh_alignment_overlays()
        self._update_cursor_overlay_anchor()

    def _follow_latest(self) -> None:
        s = self.settings
        x = s.x
        window = x.follow_seconds if x.range_mode == "follow" else s.auto_scroll_window_s
        first, last = math.inf, -math.inf
        for curve in s.curves:
            xs_c, _ys_c = self._curve_points(curve)
            if xs_c:
                first = min(first, xs_c[0])
                last = max(last, xs_c[-1])
        if math.isfinite(last) and x.range_mode != "fixed":
            lo, hi = last - window, last
            if self._fit_initial_time and x.range_mode == "auto" and s.x_mode == "time":
                # Keep an isolated marker fully visible and spread the first readings out.
                lo = first if self._fit_all_time else max(first, lo)
                pad = (hi - lo) * 0.04 if hi > lo else min(0.5, window / 2)
                lo -= pad
                hi += pad
            cur = self.vb.viewRange()[0]
            if abs(cur[0] - lo) > 1e-9 or abs(cur[1] - hi) > 1e-9:
                self.vb.setXRange(lo, hi, padding=0)
        self._apply_y_ranges()

    def _collect_window_ys(
        self, curve: CurveSettings, x0: float, x1: float, *, right_axis: bool
    ) -> list[float]:
        if (curve.axis == "right") != right_axis or not curve.visible:
            return []
        xs, ys = self._curve_points(curve)
        vals = [y for x, y in zip(xs, ys, strict=True) if x0 <= x <= x1 and math.isfinite(y)]
        if not vals and ys:
            vals = [y for y in ys if math.isfinite(y)]
        return vals

    def _axis_auto_y_range(self, right_axis: bool) -> tuple[float, float] | None:
        (x0, x1) = self.vb.viewRange()[0]
        vals: list[float] = []
        for curve in self.settings.curves:
            vals.extend(self._collect_window_ys(curve, x0, x1, right_axis=right_axis))
        return _padded_y_range(vals)

    def _apply_y_ranges(self) -> None:
        s = self.settings
        ly = s.left_y
        ry = s.right_y
        box = self.right_view_box
        view = self.vb.viewRange()
        live_rev = self._live_alignment.revision if self._live_alignment is not None else 0
        y_key = (
            ly,
            ry,
            tuple((c.id, c.axis, c.visible) for c in s.curves),
            self._external_revision,
            live_rev,
            tuple(self._series.series_revision(c.id) for c in s.curves),
            tuple(view[0]),
            tuple(view[1]),
            tuple(box.viewRange()[1]) if box is not None else None,
        )
        if y_key == self._y_range_key:
            return
        self._y_range_key = y_key
        if ly.range_mode == "fixed":
            if ly.min_value < ly.max_value:
                self.vb.setYRange(ly.min_value, ly.max_value, padding=0)
        else:
            yr = self._axis_auto_y_range(False)
            if yr is not None:
                self.vb.setYRange(yr[0], yr[1], padding=0)
        if box is not None:
            if ry.range_mode == "fixed":
                if ry.min_value < ry.max_value:
                    box.setYRange(ry.min_value, ry.max_value, padding=0)
            else:
                ryr = self._axis_auto_y_range(True)
                if ryr is not None:
                    box.setYRange(ryr[0], ryr[1], padding=0)

    def pause_auto_scroll(self) -> None:
        """Pause following data (user pan/zoom or explicit pause action)."""
        changed = not self._auto_scroll_paused
        self._auto_scroll_paused = True
        if changed and self._on_auto_scroll_change is not None:
            self._on_auto_scroll_change()

    def resume_auto_scroll(self) -> None:
        """Resume auto-scroll and jump to the newest points immediately."""
        self._auto_scroll_paused = False
        self._follow_latest()
        if self._on_auto_scroll_change is not None:
            self._on_auto_scroll_change()

    def set_cursor_enabled(self, enabled: bool) -> None:
        self.cursor_line.setVisible(enabled)
        self.cursor_text.setVisible(enabled)
        if not enabled:
            self.cursor_text.setText("")

    def handle_cursor_position(self, scene_pos: Any) -> str:
        """Cursor read-out handler: crosshair at scene position and formatted values text."""
        if not (self.settings.cursor_readout or self.cursor_line.isVisible()):
            return ""
        point = self.vb.mapSceneToView(scene_pos)
        x_val = float(point.x())
        y_val = self._nearest_series_y(x_val, float(point.y()))
        self.cursor_line.setPos(x_val)
        self.cursor_line.setVisible(True)
        text_value = self._ctx.t("plots.cursor_values", x=f"{x_val:.3f}", y=f"{y_val:.3f}")
        self.cursor_text.setText(text_value)
        self.cursor_text.setVisible(True)
        self.cursor_text.setPos(x_val, y_val)
        return text_value

    def hide_cursor(self) -> None:
        self.cursor_line.setVisible(False)
        self.cursor_text.setVisible(False)

    def set_secondary_y_enabled(self, enabled: bool) -> None:
        """Explicitly enable or disable the right-axis ViewBox and remap curves."""
        from dataclasses import replace as dc_replace

        self.apply_settings(dc_replace(self.settings, second_y_enabled=enabled))

    def _create_right_box(self) -> None:
        pg: Any = self._pg
        box: Any = pg.ViewBox()
        self.right_view_box = box
        self.plot_item.scene().addItem(box)
        box.setXLink(self.vb)
        box.enableAutoRange(x=False, y=False)
        axis = self.plot_item.getAxis("right")
        axis.linkToView(box)
        self.plot_item.showAxis("right")
        self.vb.sigResized.connect(self._sync_right_geometry)
        self._right_axis_linked = True
        self._sync_right_geometry()

    def _destroy_right_box(self) -> None:
        box = self.right_view_box
        if box is None:
            return
        self.right_view_box = None
        self._right_axis_linked = False
        try:
            self.vb.sigResized.disconnect(self._sync_right_geometry)
        except (TypeError, RuntimeError):
            pass
        axis = self.plot_item.getAxis("right")
        axis.unlinkFromView()
        self.plot_item.hideAxis("right")
        for item in (*self.curves.values(), *self.end_labels.values()):
            if item.parentItem() is box.childGroup or item in box.addedItems:
                box.removeItem(item)
        for leftover in list(box.addedItems):
            box.removeItem(leftover)
        try:
            box.setXLink(None)
        except (TypeError, RuntimeError):
            pass
        scene = box.scene()
        box.close()
        if scene is not None:
            scene.removeItem(box)
        box.setVisible(False)
        box.setParentItem(None)
        box.addedItems.clear()

    def axis_item(self, side: str) -> Any:
        return self.plot_item.getAxis(side)

    def curve_view_box(self, series_id: str) -> Any | None:
        item = self.curves.get(series_id)
        return item.getViewBox() if item is not None else None

    def detach_observers(self) -> None:
        """Stop external callbacks without touching a potentially deleted scene."""
        self._subscriptions.close()
        try:
            self.mouse_proxy.disconnect()
        except (TypeError, RuntimeError):
            pass

    def close_plot(self) -> None:
        """Disconnect signals and proxies before the canvas is destroyed."""
        self.detach_observers()
        self.skew_markers.setVisible(False)
        self.dropped_label.setVisible(False)
        self._remove_graphics_item(self.skew_markers)
        for sig in (self.vb.sigRangeChanged, self.vb.sigRangeChangedManually):
            try:
                sig.disconnect()
            except (TypeError, RuntimeError):
                pass
        self.hide_cursor()
        try:
            self.vb.setXLink(None)
            self.vb.setYLink(None)
        except (TypeError, RuntimeError):
            pass
        self._destroy_right_box()
        for item in (*self.curves.values(), *self.end_labels.values()):
            self._remove_graphics_item(item)
        self.curves.clear()
        self.end_labels.clear()
        self._curve_render_state.clear()
        for item in (self.grid_major_x, self.grid_major_y, self.grid_minor_x, self.grid_minor_y):
            try:
                item.clear()
                self.vb.removeItem(item)
            except Exception:
                pass
        for item in (self.cursor_line, self.cursor_text):
            try:
                self.plot_item.removeItem(item)
            except Exception:
                pass

    def _on_proxy_position(self, args: Any) -> None:
        if isinstance(args, (list, tuple)) and args:
            self.handle_cursor_position(args[0])

    def _nearest_series_y(self, x_val: float, fallback: float) -> float:
        best_y = fallback
        best_dist: float | None = None
        for curve in self.settings.curves:
            xs, ys = self._curve_points(curve)
            for x, y in zip(xs, ys, strict=True):
                dist = abs(x - x_val)
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best_y = y
        return best_y

    def _is_dark_theme(self) -> bool:
        color = self.widget.palette().color(self.widget.backgroundRole())
        return bool(color.lightnessF() < 0.5)

    def _sync_right_geometry(self) -> None:
        if self.right_view_box is not None and self._right_axis_linked:
            box: Any = self.right_view_box
            box.setGeometry(self.vb.sceneBoundingRect())
            box.linkedViewChanged(self.vb, box.XAxis)

    def _on_range_changed(self, *_args: Any) -> None:
        self._enforce_linked_x_range()
        self._refresh_grid()
        self._update_cursor_overlay_anchor()

    def _enforce_linked_x_range(self) -> None:
        if self._syncing_linked_x:
            return
        linked = self.vb.linkedView(0)
        if linked is None:
            return
        src = linked.viewRange()[0]
        cur = self.vb.viewRange()[0]
        if abs(cur[0] - src[0]) > 1e-9 or abs(cur[1] - src[1]) > 1e-9:
            self._syncing_linked_x = True
            try:
                self.vb.setXRange(src[0], src[1], padding=0)
            finally:
                self._syncing_linked_x = False

    def _on_manual_range(self, *_args: Any) -> None:
        self.pause_auto_scroll()

    def _update_cursor_overlay_anchor(self) -> None:
        # TextItem is positioned in view coordinates next to the cursor sample point.
        pass

    def _axis_label(self, ax: Any, title: str, unit: str) -> str:
        if title and unit:
            return f"{title} ({unit})"
        return title or unit

    def _qfont(self, f: FontStyle) -> QFont:
        font = QFont(f.family) if f.family else QFont()
        font.setPointSizeF(f.size)
        font.setBold(f.weight == "bold")
        if f.weight == "medium":
            font.setWeight(QFont.Weight.Medium)
        font.setItalic(f.italic)
        return font

    def _sync_secondary_box(self, enabled: bool) -> None:
        if enabled and self.right_view_box is None:
            self._create_right_box()
        elif not enabled and self.right_view_box is not None:
            self._destroy_right_box()

    def _apply_axes_and_title(self, s: PlotSettings) -> None:
        pg: Any = self._pg
        x_log = s.x.scale == "log"
        left_log = s.left_y.scale == "log"
        self.vb.setLogMode(x_log, left_log)
        if self.right_view_box is not None:
            self.right_view_box.setLogMode(False, s.right_y.scale == "log")
        for side, axs in (("bottom", s.x), ("left", s.left_y)):
            ax = self.plot_item.getAxis(side)
            ax.setLabel(escape_plot_markup(self._axis_label(ax, axs.title, axs.unit)))
            ax.label.setFont(self._qfont(s.fonts.axis_title))
            ax.setTickFont(self._qfont(s.fonts.ticks))
            if s.fonts.ticks.color:
                ax.setTextPen(pg.mkPen(s.fonts.ticks.color))
            self._set_tick_format(side, ax, axs.tick_format)
        right_ax = self.plot_item.getAxis("right")
        right_ax.setLabel(
            escape_plot_markup(self._axis_label(right_ax, s.right_y.title, s.right_y.unit))
        )
        right_ax.label.setFont(self._qfont(s.fonts.axis_title))
        right_ax.setTickFont(self._qfont(s.fonts.ticks))
        self.plot_item.setTitle(escape_plot_markup(s.title_text) if s.title_visible else "")
        self.plot_item.titleLabel.setFont(self._qfont(s.fonts.title))
        self.plot_item.titleLabel.setVisible(s.title_visible and bool(s.title_text))
        self._apply_ranges(s)

    def _set_tick_format(self, side: str, ax: Any, fmt: str) -> None:
        original = self._tick_fallbacks.get(side)
        if original is None:
            original = ax.tickStrings
            self._tick_fallbacks[side] = original
        ax.tickStrings = types.MethodType(_make_tick_strings(fmt, original), ax)

    def _apply_ranges(self, s: PlotSettings) -> None:
        self.vb.enableAutoRange(x=False, y=False)
        if self.right_view_box is not None:
            self.right_view_box.enableAutoRange(x=False, y=False)
        if s.x.range_mode == "fixed" and s.x.min_value < s.x.max_value:
            self.vb.setXRange(s.x.min_value, s.x.max_value, padding=0)
        if s.left_y.range_mode == "fixed" and s.left_y.min_value < s.left_y.max_value:
            self.vb.setYRange(s.left_y.min_value, s.left_y.max_value, padding=0)
        if (
            self.right_view_box is not None
            and s.right_y.range_mode == "fixed"
            and s.right_y.min_value < s.right_y.max_value
        ):
            self.right_view_box.setYRange(s.right_y.min_value, s.right_y.max_value, padding=0)

    def _apply_grid(self, s: PlotSettings) -> None:
        self.plot_item.showGrid(x=False, y=False)
        for item, style in (
            (self.grid_major_x, s.grid.major),
            (self.grid_major_y, s.grid.major),
            (self.grid_minor_x, s.grid.minor),
            (self.grid_minor_y, s.grid.minor),
        ):
            item.setVisible(style.visible)
            item.setPen(self._line_pen(style))
        self._refresh_grid()

    def _line_pen(self, style: GridLineStyle) -> Any:
        pg: Any = self._pg
        col = style.color or "#808080"
        return pg.mkPen(col, width=style.width, style=_qt_pen_style(style.style))

    def _grid_step(
        self, span: float, style: GridLineStyle, major_step: float | None = None
    ) -> float:
        from protobench_ui.domain.plot_settings import nice_step

        if style.spacing == "fixed":
            return style.spacing_value
        if major_step is not None:
            return major_step / 5.0
        return nice_step(span, 8)

    def _refresh_grid(self) -> None:
        if not hasattr(self, "grid_major_x"):
            return
        (x0, x1), (y0, y1) = self.vb.viewRange()
        s = self.settings.grid
        xs_step = self._grid_step(x1 - x0, s.major)
        ys_step = self._grid_step(y1 - y0, s.major)
        mnx = grid_segments(
            x0, x1, y0, y1, self._grid_step(x1 - x0, s.minor, xs_step), vertical=True
        )
        mny = grid_segments(
            y0, y1, x0, x1, self._grid_step(y1 - y0, s.minor, ys_step), vertical=False
        )
        mjx = grid_segments(x0, x1, y0, y1, xs_step, vertical=True)
        mjy = grid_segments(y0, y1, x0, x1, ys_step, vertical=False)
        self.grid_major_x.setData(*mjx)
        self.grid_major_y.setData(*mjy)
        self.grid_minor_x.setData(*mnx)
        self.grid_minor_y.setData(*mny)

    def _ensure_right_box(self) -> Any:
        if self.right_view_box is None:
            self._create_right_box()
        assert self.right_view_box is not None
        return self.right_view_box

    def _remove_graphics_item(self, item: Any) -> None:
        if item in self.plot_item.items:
            self.plot_item.removeItem(item)
        for vb in (self.vb, self.right_view_box):
            if vb is not None and (item in vb.addedItems or item.parentItem() is vb.childGroup):
                vb.removeItem(item)
        item.setVisible(False)

    def _place_in_vb(self, item: Any, target_vb: Any, *, ignore_bounds: bool) -> bool:
        attached = item.parentItem() is target_vb.childGroup and (
            ignore_bounds or item in target_vb.addedItems
        )
        if attached:
            return False
        for vb in (self.vb, self.right_view_box):
            if vb is not None and (item in vb.addedItems or item.parentItem() is vb.childGroup):
                vb.removeItem(item)
        target_vb.addItem(item, ignoreBounds=ignore_bounds)
        return True

    def _apply_curves(self, s: PlotSettings) -> None:
        wanted = {c.id for c in s.curves}
        for cid in list(self.curves):
            if cid not in wanted:
                self._remove_graphics_item(self.curves.pop(cid))
                self._curve_render_state.pop(cid, None)
        for cid in list(self.end_labels):
            if cid not in wanted:
                self._remove_graphics_item(self.end_labels.pop(cid))
        use_right = s.second_y_enabled
        for idx, curve in enumerate(s.curves):
            self._apply_one_curve(curve, idx, use_right)

    def _apply_one_curve(self, curve: CurveSettings, index: int, use_right: bool) -> None:
        pg: Any = self._pg
        item = self.curves.get(curve.id)
        if item is None:
            item = pg.PlotDataItem(
                pen=self._curve_pen(curve, index),
                symbol=curve.marker if curve.marker != "none" else None,
                symbolSize=curve.marker_size,
                connect="all",
            )
            self.curves[curve.id] = item
        label = self.end_labels.get(curve.id)
        if label is None:
            label = pg.TextItem(text="", anchor=(1.0, 1.0))
            self.end_labels[curve.id] = label
        target_vb = self._target_vb(curve, use_right)
        moved_item = self._place_in_vb(item, target_vb, ignore_bounds=False)
        moved_label = self._place_in_vb(label, target_vb, ignore_bounds=True)
        if moved_item or moved_label:
            self._curve_render_state.pop(curve.id, None)
        pen = self._curve_pen(curve, index)
        item.setPen(pen)
        item.setVisible(curve.visible)
        symbol = curve.marker if curve.marker != "none" else None
        item.setSymbol(symbol)
        item.setSymbolSize(curve.marker_size)
        if symbol is not None:
            item.setSymbolBrush(pg.mkBrush(pen.color()))
            item.setSymbolPen(pg.mkPen(pen.color()))
        label.setFont(self._qfont(FontStyle(size=self.settings.fonts.legend.size)))
        label.setColor(pen.color())

    def _target_vb(self, curve: CurveSettings, use_right: bool) -> Any:
        if use_right and curve.axis == "right":
            return self._ensure_right_box()
        return self.vb

    def _curve_pen(self, curve: CurveSettings, index: int) -> Any:
        pg: Any = self._pg
        col = curve_color(curve, self._is_dark_theme())
        return pg.mkPen(col, width=curve.width, style=_qt_pen_style(curve.style))

    def _apply_legend(self, s: PlotSettings) -> None:
        leg = self.legend
        if leg is None:
            return
        cfg: LegendSettings = s.legend
        leg.setVisible(cfg.visible)
        sig: tuple[Any, ...] = (
            cfg,
            s.fonts.legend,
            self._is_dark_theme(),
            tuple(
                (c.id, display_legend_label(c), self._curve_pen(c, i).color().name())
                for i, c in enumerate(s.curves)
                if c.visible and c.id in self.curves
            ),
        )
        if sig == self._legend_signature:
            return
        self._legend_signature = sig
        if not cfg.visible:
            return
        pg: Any = self._pg
        leg.clear()
        for curve in s.curves:
            item = self.curves.get(curve.id)
            if item is not None and curve.visible:
                leg.addItem(item, escape_plot_markup(display_legend_label(curve)))
        leg.setFont(self._qfont(s.fonts.legend))
        leg.setLabelTextColor(pg.mkColor("#ffffff" if self._is_dark_theme() else "#202020"))
        if s.fonts.legend.color:
            leg.setLabelTextColor(pg.mkColor(s.fonts.legend.color))
        leg.setPen(pg.mkPen("#808080") if cfg.frame else None)
        bg = cfg.background_color or ("#202020" if self._is_dark_theme() else "#ffffff")
        leg.setBrush(pg.mkBrush(bg) if cfg.background else None)
        self._position_legend(leg, cfg.position)
        self._legend_position = cfg.position

    def _position_legend(self, leg: Any, position: str) -> None:
        if position == "outside_top":
            leg.setParentItem(self.plot_item)
            leg.anchor((0.0, 0.0), (0.0, 0.0), offset=(0.0, -36.0))
            return
        leg.setParentItem(self.vb)
        anchor = _LEGEND_ANCHORS.get(position, _LEGEND_ANCHORS["top_right"])
        dy = 8.0 if position.startswith("top") else -8.0
        leg.anchor(anchor[0], anchor[1], offset=(8.0, dy))

    def _apply_interaction(self, s: PlotSettings) -> None:
        self.vb.setMouseEnabled(x=s.pan_enabled, y=s.pan_enabled)
        if s.zoom_enabled:
            self.vb.wheelEvent = self._default_wheel_event
        else:
            self.vb.wheelEvent = types.MethodType(_ignore_wheel_event, self.vb)
        if s.cursor_readout:
            self.set_cursor_enabled(True)
        else:
            self.hide_cursor()
