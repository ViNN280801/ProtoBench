"""One lazy pyqtgraph canvas for a PS 7 plot settings object.

pyqtgraph is loaded via ``protobench.lazy`` inside ``PlotCanvas.__init__`` (called only when
a real plot widget is created), never at module import time. No direct numpy/pyqtgraph import
exists anywhere in this file (AST layer rule).
"""

from __future__ import annotations

import math
import types
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QObject
from PySide6.QtGui import QFont

from protobench import lazy
from protobench.application.plot_series import PlotSeriesController
from protobench.domain.plot_settings import (
    CurveSettings,
    FontStyle,
    GridLineStyle,
    LegendSettings,
    PlotSettings,
    curve_color,
    display_legend_label,
)
from protobench.presentation.context import UiContext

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


class PlotCanvas(QObject):
    """pyqtgraph widget wrapper bound to a shared ``PlotSeriesController``."""

    def __init__(
        self,
        ctx: UiContext,
        settings: PlotSettings,
        series: PlotSeriesController,
        *,
        parent: Any = None,
        on_auto_scroll_change: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent if isinstance(parent, QObject) else None)
        pg: Any = lazy.pyqtgraph()
        self._pg = pg
        self._ctx = ctx
        self._series = series
        self._on_auto_scroll_change = on_auto_scroll_change
        self.settings = settings
        self.widget: Any = pg.PlotWidget(parent=parent)
        self.plot_item: Any = self.widget.getPlotItem()
        self.vb: Any = self.plot_item.getViewBox()
        self.right_view_box: Any | None = None
        self._right_axis_linked = False
        self.legend: Any = None
        self.curves: dict[str, Any] = {}
        self.end_labels: dict[str, Any] = {}
        self.grid_major_x: Any = self._make_grid_item()
        self.grid_major_y: Any = self._make_grid_item()
        self.grid_minor_x: Any = self._make_grid_item()
        self.grid_minor_y: Any = self._make_grid_item()
        self.cursor_line: Any = pg.InfiniteLine(angle=90, movable=False)
        self.cursor_line.setVisible(False)
        self.plot_item.addItem(self.cursor_line)
        self.cursor_text: Any = pg.TextItem(text="", anchor=(0.0, 1.0))
        self.cursor_text.setVisible(False)
        self.plot_item.addItem(self.cursor_text)
        self._auto_scroll_paused = False
        self._default_wheel_event = self.vb.wheelEvent
        self._tick_fallbacks: dict[str, Callable[..., Any]] = {}
        self._legend_position = settings.legend.position
        self.legend = self.plot_item.addLegend()
        self.mouse_proxy: Any = pg.SignalProxy(
            self.widget.scene().sigMouseMoved, rateLimit=60, slot=self._on_proxy_position
        )
        self.vb.sigRangeChanged.connect(self._on_range_changed)
        self.vb.sigRangeChangedManually.connect(self._on_manual_range)
        self.apply_settings(settings)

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
        self.plot_item.addItem(item)
        return item

    def apply_settings(self, settings: PlotSettings) -> None:
        """Apply look, axes, legend and interaction flags immediately to pyqtgraph."""
        self.settings = settings
        self._sync_secondary_box(settings.second_y_enabled)
        self._apply_axes_and_title(settings)
        self._apply_grid(settings)
        self._apply_curves(settings)
        self._apply_legend(settings)
        self._apply_interaction(settings)
        self._refresh_grid()
        self.refresh_data()

    def refresh_data(self) -> None:
        """Push retained series samples to pyqtgraph curve items and end labels."""
        for curve in self.settings.curves:
            item = self.curves.get(curve.id)
            if item is None:
                continue
            xs, ys = self._series.xs_ys(curve.id)
            item.setData(list(xs), list(ys))
            label_item = self.end_labels.get(curve.id)
            if label_item is not None:
                label_text = display_legend_label(curve)
                label_item.setText(label_text)
                label_item.setVisible(curve.end_label and curve.visible and bool(xs))
                if xs:
                    label_item.setPos(xs[-1], ys[-1])
        self._apply_legend(self.settings)
        if not self._auto_scroll_paused and self.settings.auto_scroll:
            self._follow_latest()
        self._update_cursor_overlay_anchor()

    def _follow_latest(self) -> None:
        window = self.settings.auto_scroll_window_s
        max_t: float | None = None
        for curve in self.settings.curves:
            xs, _ = self._series.xs_ys(curve.id)
            if xs:
                candidate = xs[-1]
                max_t = candidate if max_t is None else max(max_t, candidate)
        if max_t is not None and self.settings.x.range_mode != "fixed":
            self.vb.setXRange(max_t - window, max_t, padding=0)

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
        """Cursor read-out handler: crosshair at scene position and formatted values text.

        Public so tests can drive exact positions and the SignalProxy drives live mouse moves.
        """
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
        if enabled and self.right_view_box is None:
            self._create_right_box()
        elif not enabled and self.right_view_box is not None:
            self._destroy_right_box()
        from dataclasses import replace as dc_replace

        self.apply_settings(dc_replace(self.settings, second_y_enabled=enabled))

    def _create_right_box(self) -> None:
        pg: Any = self._pg
        box: Any = pg.ViewBox()
        self.right_view_box = box
        self.plot_item.scene().addItem(box)
        axis = self.plot_item.getAxis("right")
        axis.linkToView(box)
        box.setXLink(self.vb)
        self.plot_item.showAxis("right")
        self.vb.sigResized.connect(self._sync_right_geometry)
        self._right_axis_linked = True
        self._sync_right_geometry()

    def _destroy_right_box(self) -> None:
        if self.right_view_box is not None:
            for cid in list(self.curves):
                item = self.curves[cid]
                if item.getViewBox() is self.right_view_box:
                    self.right_view_box.removeItem(item)
                    self.vb.addItem(item)
            self.right_view_box.setVisible(False)
            axis = self.plot_item.getAxis("right")
            axis.unlinkFromView()
            self.right_view_box = None
            self._right_axis_linked = False
            self.plot_item.hideAxis("right")

    def axis_item(self, side: str) -> Any:
        return self.plot_item.getAxis(side)

    def curve_view_box(self, series_id: str) -> Any | None:
        item = self.curves.get(series_id)
        return item.getViewBox() if item is not None else None

    def close_plot(self) -> None:
        """Disconnect signals and proxies before the canvas is destroyed."""
        try:
            self.mouse_proxy.disconnect()
        except Exception:
            pass
        self.hide_cursor()
        grid_items = (self.grid_major_x, self.grid_major_y, self.grid_minor_x, self.grid_minor_y)
        for item in (*self.curves.values(), *grid_items):
            try:
                item.clear()
            except Exception:
                pass

    def _on_proxy_position(self, args: Any) -> None:
        if isinstance(args, (list, tuple)) and args:
            self.handle_cursor_position(args[0])

    def _nearest_series_y(self, x_val: float, fallback: float) -> float:
        best_y = fallback
        best_dist: float | None = None
        for curve in self.settings.curves:
            xs, ys = self._series.xs_ys(curve.id)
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
        self._refresh_grid()
        self._update_cursor_overlay_anchor()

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
            ax.setLabel(self._axis_label(ax, axs.title, axs.unit))
            ax.label.setFont(self._qfont(s.fonts.axis_title))
            ax.setTickFont(self._qfont(s.fonts.ticks))
            if s.fonts.ticks.color:
                ax.setTextPen(pg.mkPen(s.fonts.ticks.color))
            self._set_tick_format(side, ax, axs.tick_format)
        right_ax = self.plot_item.getAxis("right")
        right_ax.setLabel(self._axis_label(right_ax, s.right_y.title, s.right_y.unit))
        right_ax.label.setFont(self._qfont(s.fonts.axis_title))
        right_ax.setTickFont(self._qfont(s.fonts.ticks))
        self.plot_item.setTitle(s.title_text if s.title_visible else "")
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
        if s.x.range_mode == "fixed":
            self.vb.setXRange(s.x.min_value, s.x.max_value, padding=0)
        if s.left_y.range_mode == "fixed":
            self.vb.setYRange(s.left_y.min_value, s.left_y.max_value, padding=0)
        if self.right_view_box is not None and s.right_y.range_mode == "fixed":
            self.right_view_box.setYRange(s.right_y.min_value, s.right_y.max_value, padding=0)

    def _apply_grid(self, s: PlotSettings) -> None:
        # Our four grid layers draw major/minor with independent pens; disable pyqtgraph's grid.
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
        from protobench.domain.plot_settings import nice_step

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

    def _apply_curves(self, s: PlotSettings) -> None:
        wanted = {c.id for c in s.curves}
        for cid in list(self.curves):
            if cid not in wanted:
                self.plot_item.removeItem(self.curves[cid])
                del self.curves[cid]
        for cid in list(self.end_labels):
            if cid not in wanted:
                self.plot_item.removeItem(self.end_labels[cid])
                del self.end_labels[cid]
        use_right = s.second_y_enabled
        for idx, curve in enumerate(s.curves):
            self._apply_one_curve(curve, idx, use_right)

    def _apply_one_curve(self, curve: CurveSettings, index: int, use_right: bool) -> None:
        pg: Any = self._pg
        item = self.curves.get(curve.id)
        target_vb = self._target_vb(curve, use_right)
        if item is None:
            pen = self._curve_pen(curve, index)
            symbol = curve.marker if curve.marker != "none" else None
            item = pg.PlotDataItem(
                pen=pen,
                symbol=symbol,
                symbolSize=curve.marker_size,
                connect="all",
            )
            target_vb.addItem(item)
            self.curves[curve.id] = item
            label = pg.TextItem(text="", anchor=(0.0, 0.5))
            self.plot_item.addItem(label)
            self.end_labels[curve.id] = label
        elif item.getViewBox() is not target_vb:
            target_vb.addItem(item)
        pen = self._curve_pen(curve, index)
        item.setPen(pen)
        item.setVisible(curve.visible)
        symbol = curve.marker if curve.marker != "none" else None
        item.setSymbol(symbol)
        item.setSymbolSize(curve.marker_size)
        if symbol is not None:
            item.setSymbolBrush(pg.mkBrush(pen.color()))
            item.setSymbolPen(pg.mkPen(pen.color()))
        lbl = self.end_labels[curve.id]
        lbl.setFont(self._qfont(FontStyle(size=self.settings.fonts.legend.size)))
        lbl.setColor(pen.color())

    def _target_vb(self, curve: CurveSettings, use_right: bool) -> Any:
        if use_right and curve.axis == "right":
            return self._ensure_right_box()
        return self.vb

    def _curve_pen(self, curve: CurveSettings, index: int) -> Any:
        pg: Any = self._pg
        col = (
            curve_color(curve, self._is_dark_theme()) if curve.color or index >= 0 else curve.color
        )
        return pg.mkPen(col, width=curve.width, style=_qt_pen_style(curve.style))

    def _apply_legend(self, s: PlotSettings) -> None:
        leg = self.legend
        if leg is None:
            return
        cfg: LegendSettings = s.legend
        leg.setVisible(cfg.visible)
        if not cfg.visible:
            return
        pg: Any = self._pg
        leg.clear()
        for curve in s.curves:
            item = self.curves.get(curve.id)
            if item is not None and curve.visible:
                label_text = display_legend_label(curve)
                leg.addItem(item, label_text)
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
