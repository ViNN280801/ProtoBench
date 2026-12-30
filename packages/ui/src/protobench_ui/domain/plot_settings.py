"""Plot look and binding settings (PS 7, ES 6.5, UX65-UX69) in one pure schema.

No Qt, pyqtgraph or numpy here. One :class:`PlotSettings` object describes both a saved plot
template and the inline overrides of an experiment binding (ES 6.5): ``merge_overrides``
merges a partial tree of the same schema onto a template and validates the result.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, TypeGuard

from protobench_ui.domain.alignment import ALIGNMENT_METHOD_CHOICES
from protobench_ui.domain.plot_sources import parse_series_expression
from protobench_core.validation import Issue, issue

SCHEMA_TAG = "protobench.plot-template"
SCHEMA_VERSION = 1

PALETTE_LIGHT: tuple[str, ...] = (
    "#257de0",
    "#f47230",
    "#00b894",
    "#f2a600",
    "#ee7fac",
    "#008a17",
    "#6a4ce2",
    "#ec4647",
)
PALETTE_DARK: tuple[str, ...] = (
    "#338ced",
    "#e76624",
    "#00a888",
    "#d28e05",
    "#e24d8b",
    "#0aac23",
    "#9887ef",
    "#eb6263",
)

PEN_STYLES = ("solid", "dash", "dot", "dash_dot")
MARKER_SHAPES = ("none", "o", "s", "d", "t", "x")
LEGEND_POSITIONS = ("top_left", "top_right", "bottom_left", "bottom_right", "outside_top")
SCALES = ("linear", "log")
RANGE_MODES = ("auto", "fixed", "follow")
GRID_SPACING_MODES = ("auto", "fixed")
TICK_FORMATS = ("auto", "decimal", "scientific")
X_MODES = ("time", "absolute", "series")
SOURCE_KINDS = ("field", "expression")
DERIVED_METHODS = ALIGNMENT_METHOD_CHOICES
AXIS_SIDES = ("left", "right")
EXPORT_BACKGROUNDS = ("print", "screen")
FONT_WEIGHTS = ("normal", "medium", "bold")

_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
MAX_CURVES = 64
MAX_TEXT = 512


class PlotSettingsError(ValueError):
    """Raised by ``from_dict`` with the typed validation issues."""

    def __init__(self, issues: tuple[Issue, ...]) -> None:
        super().__init__(issues[0].code if issues else "plots.err.bad_type")
        self.issues = issues


@dataclass(frozen=True, slots=True)
class ParseResult:
    settings: PlotSettings
    issues: tuple[Issue, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.issues


@dataclass(frozen=True, slots=True)
class FontStyle:
    family: str = ""
    size: float = 11.0
    weight: str = "normal"
    italic: bool = False
    color: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "size": self.size,
            "weight": self.weight,
            "italic": self.italic,
            "color": self.color,
        }


@dataclass(frozen=True, slots=True)
class GridLineStyle:
    visible: bool = True
    color: str = ""
    width: float = 1.0
    style: str = "solid"
    spacing: str = "auto"
    spacing_value: float = 10.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "visible": self.visible,
            "color": self.color,
            "width": self.width,
            "style": self.style,
            "spacing": self.spacing,
            "spacing_value": self.spacing_value,
        }


@dataclass(frozen=True, slots=True)
class GridSettings:
    major: GridLineStyle = field(default_factory=GridLineStyle)
    minor: GridLineStyle = field(
        default_factory=lambda: GridLineStyle(visible=False, width=0.8, spacing_value=2.0)
    )

    def to_dict(self) -> dict[str, Any]:
        return {"major": self.major.to_dict(), "minor": self.minor.to_dict()}


@dataclass(frozen=True, slots=True)
class AxisSettings:
    title: str = ""
    unit: str = ""
    scale: str = "linear"
    range_mode: str = "auto"
    min_value: float = 0.0
    max_value: float = 100.0
    follow_seconds: float = 60.0
    tick_format: str = "auto"

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "unit": self.unit,
            "scale": self.scale,
            "range_mode": self.range_mode,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "follow_seconds": self.follow_seconds,
            "tick_format": self.tick_format,
        }


@dataclass(frozen=True, slots=True)
class LegendSettings:
    visible: bool = True
    position: str = "top_right"
    frame: bool = True
    background: bool = True
    background_color: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "visible": self.visible,
            "position": self.position,
            "frame": self.frame,
            "background": self.background,
            "background_color": self.background_color,
        }


@dataclass(frozen=True, slots=True)
class CurveSettings:
    id: str = ""
    title: str = ""
    role_title: str = ""
    legend_text: str = ""
    source_kind: str = "field"
    field: str = ""
    expression: str = ""
    scale: float = 1.0
    offset: float = 0.0
    axis: str = "left"
    unit: str = ""
    color: str = ""
    color_slot: int = 0
    width: float = 1.6
    style: str = "solid"
    marker: str = "none"
    marker_size: float = 6.0
    visible: bool = True
    smoothing: bool = False
    end_label: bool = True
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "role_title": self.role_title,
            "legend_text": self.legend_text,
            "source_kind": self.source_kind,
            "field": self.field,
            "expression": self.expression,
            "scale": self.scale,
            "offset": self.offset,
            "axis": self.axis,
            "unit": self.unit,
            "color": self.color,
            "color_slot": self.color_slot,
            "width": self.width,
            "style": self.style,
            "marker": self.marker,
            "marker_size": self.marker_size,
            "visible": self.visible,
            "smoothing": self.smoothing,
            "end_label": self.end_label,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class PlotSettings:
    schema: str = SCHEMA_TAG
    version: int = SCHEMA_VERSION
    name: str = ""
    title_text: str = ""
    title_visible: bool = True
    x: AxisSettings = field(default_factory=AxisSettings)
    left_y: AxisSettings = field(default_factory=AxisSettings)
    right_y: AxisSettings = field(default_factory=AxisSettings)
    second_y_enabled: bool = False
    second_y_confirmed: bool = False
    grid: GridSettings = field(default_factory=GridSettings)
    fonts: FontSettings = field(default_factory=lambda: FontSettings())
    legend: LegendSettings = field(default_factory=LegendSettings)
    auto_scroll: bool = True
    auto_scroll_window_s: float = 30.0
    cursor_readout: bool = False
    pan_enabled: bool = True
    zoom_enabled: bool = True
    export_background: str = "print"
    max_points: int = 50_000
    x_mode: str = "time"
    x_series: str = ""
    template_ref: str = ""
    curves: tuple[CurveSettings, ...] = ()
    alignment_method: str = "auto"
    max_gap_ms: float | None = None
    max_row_skew_ms: float | None = None
    nominal_period_x_ms: float | None = None
    nominal_period_y_ms: float | None = None
    show_skew_markers: bool = True
    show_dropped_count: bool = True
    derived_series: tuple[DerivedSeriesSpec, ...] = ()
    overlay_run_ids: tuple[str, ...] = ()
    role: str = ""
    same_record_step: bool = False
    x_source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "version": self.version,
            "name": self.name,
            "title_text": self.title_text,
            "title_visible": self.title_visible,
            "x": self.x.to_dict(),
            "left_y": self.left_y.to_dict(),
            "right_y": self.right_y.to_dict(),
            "second_y_enabled": self.second_y_enabled,
            "second_y_confirmed": self.second_y_confirmed,
            "grid": self.grid.to_dict(),
            "fonts": self.fonts.to_dict(),
            "legend": self.legend.to_dict(),
            "auto_scroll": self.auto_scroll,
            "auto_scroll_window_s": self.auto_scroll_window_s,
            "cursor_readout": self.cursor_readout,
            "pan_enabled": self.pan_enabled,
            "zoom_enabled": self.zoom_enabled,
            "export_background": self.export_background,
            "max_points": self.max_points,
            "x_mode": self.x_mode,
            "x_series": self.x_series,
            "template_ref": self.template_ref,
            "curves": [c.to_dict() for c in self.curves],
            "alignment_method": self.alignment_method,
            "max_gap_ms": self.max_gap_ms,
            "max_row_skew_ms": self.max_row_skew_ms,
            "nominal_period_x_ms": self.nominal_period_x_ms,
            "nominal_period_y_ms": self.nominal_period_y_ms,
            "show_skew_markers": self.show_skew_markers,
            "show_dropped_count": self.show_dropped_count,
            "derived_series": [d.to_dict() for d in self.derived_series],
            "overlay_run_ids": list(self.overlay_run_ids),
            "role": self.role,
            "same_record_step": self.same_record_step,
            "x_source": self.x_source,
        }

    @classmethod
    def from_dict(cls, data: object) -> PlotSettings:
        result = parse_plot_settings(data)
        if not result.ok:
            raise PlotSettingsError(result.issues)
        return result.settings

    @classmethod
    def from_tree(cls, data: object) -> PlotSettings:
        return cls.from_dict(data)


@dataclass(frozen=True, slots=True)
class DerivedSeriesSpec:
    """Serializable config of a derived series computed on read (ES 5.5, ES 6.1)."""

    id: str
    expression: str
    title: str = ""
    unit: str = ""
    role: str = ""
    role_title: str = ""
    base: str = ""
    method: str = "auto"
    max_gap_ms: float | None = None
    axis: str = "left"
    inputs: tuple[str, ...] = ()
    same_record_step: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "expression": self.expression,
            "title": self.title,
            "unit": self.unit,
            "role": self.role,
            "role_title": self.role_title,
            "base": self.base,
            "method": self.method,
            "max_gap_ms": self.max_gap_ms,
            "axis": self.axis,
            "inputs": list(self.inputs),
            "same_record_step": self.same_record_step,
        }


_NEW_ROOT_OPTIONAL_KEYS = (
    "alignment_method",
    "max_gap_ms",
    "max_row_skew_ms",
    "nominal_period_x_ms",
    "nominal_period_y_ms",
    "show_skew_markers",
    "show_dropped_count",
    "derived_series",
    "overlay_run_ids",
    "role",
    "same_record_step",
    "x_source",
)


def _default_root_optional() -> dict[str, Any]:
    full = PlotSettings().to_dict()
    return {k: deepcopy(full[k]) for k in _NEW_ROOT_OPTIONAL_KEYS}


@dataclass(frozen=True, slots=True)
class FontSettings:
    title: FontStyle = field(default_factory=lambda: FontStyle(size=14.0, weight="bold"))
    axis_title: FontStyle = field(default_factory=FontStyle)
    ticks: FontStyle = field(default_factory=lambda: FontStyle(size=10.0))
    legend: FontStyle = field(default_factory=lambda: FontStyle(size=10.0))

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title.to_dict(),
            "axis_title": self.axis_title.to_dict(),
            "ticks": self.ticks.to_dict(),
            "legend": self.legend.to_dict(),
        }


def is_dict_any(value: object) -> TypeGuard[dict[Any, Any]]:
    return isinstance(value, dict)


def is_map_any(value: object) -> TypeGuard[Mapping[Any, Any]]:
    return isinstance(value, Mapping)


def is_list_any(value: object) -> TypeGuard[list[Any]]:
    return isinstance(value, list)


def is_seq_any(value: object) -> TypeGuard[list[Any] | tuple[Any, ...]]:
    return isinstance(value, (list, tuple))


def is_str(value: object) -> TypeGuard[str]:
    return isinstance(value, str)


def palette_for(dark: bool) -> tuple[str, ...]:
    """The validated 8-colour UX68 set for a light or dark theme."""
    return PALETTE_DARK if dark else PALETTE_LIGHT


def validate_palette(colors: object) -> tuple[Issue, ...]:
    """Validate an 8-colour set of distinct ``#RRGGBB`` strings."""
    if not is_seq_any(colors):
        return (issue("plots.err.bad_palette"),)
    items = colors
    if len(items) != 8:
        return (issue("plots.err.bad_palette"),)
    if not all(isinstance(c, str) and _COLOR_RE.match(c) for c in items):
        return (issue("plots.err.bad_palette"),)
    if len({str(c).lower() for c in items if isinstance(c, str)}) != 8:
        return (issue("plots.err.bad_palette"),)
    return ()


def curve_color(curve: CurveSettings, dark: bool) -> str:
    """Explicit curve colour or its stable palette slot colour."""
    if curve.color:
        return curve.color
    return palette_for(dark)[curve.color_slot % 8]


def display_legend_label(curve: CurveSettings) -> str:
    """ES 6.5 legend identity: custom label, else title with role title by default."""
    if curve.legend_text:
        return curve.legend_text
    if curve.title and curve.role_title:
        return f"{curve.role_title}: {curve.title}"
    return curve.title or curve.role_title or curve.id


def nice_step(span: float, target_count: int = 10) -> float:
    """A human-friendly grid step (1, 2, 5 times a power of ten) for a positive span."""
    if not math.isfinite(span) or span <= 0:
        return 1.0
    target = max(1, int(target_count))
    raw = span / target
    if not math.isfinite(raw) or raw <= 0:
        return 1.0
    exp = math.floor(math.log10(raw))
    scale = float(10.0**exp)
    frac = raw / scale
    return next(mult * scale for mult in (1.0, 2.0, 5.0, 10.0) if frac <= mult * 1.0000001)


def parse_plot_settings(data: object) -> ParseResult:
    """Strictly parse a full plot settings tree; never raises, default on invalid."""
    try:
        v = _Reader()
        parsed = v.root(data)
        issues = tuple(v.issues)
        if issues or parsed is None:
            return ParseResult(PlotSettings(), issues or (issue("plots.err.bad_type"),))
        return ParseResult(parsed)
    except Exception:
        return ParseResult(PlotSettings(), (issue("plots.err.bad_type"),))


def merge_overrides(template: PlotSettings, overrides: object) -> ParseResult:
    """Deep-merge partial overrides of the same schema onto ``template`` and validate.

    Nested mappings merge key by key; ``curves`` merge by ``id`` (preserving untouched
    curve fields and curves not mentioned, appending new curve ids over curve defaults);
    scalar and other list values are replaced by the override. Unknown keys are refused.
    """
    if not is_map_any(overrides):
        return ParseResult(template, (issue("plots.err.bad_type"),))
    issues: list[Issue] = []
    merged = _merge_dict(template.to_dict(), overrides, "", issues)
    if issues:
        return ParseResult(template, tuple(issues))
    parsed = parse_plot_settings(merged)
    if not parsed.ok:
        return ParseResult(template, parsed.issues)
    return parsed


def _merge_dict(
    base: dict[str, Any], over: Mapping[Any, Any], path: str, issues: list[Issue]
) -> dict[str, Any]:
    out = deepcopy(base)
    for key, value in over.items():
        if not isinstance(key, str) or key not in base:
            issues.append(
                issue("plots.err.unknown_key", path=f"{path}.{key}" if path else str(key))
            )
            continue
        child_path = f"{path}.{key}" if path else key
        current = out[key]
        if is_dict_any(current):
            if not is_map_any(value):
                issues.append(issue("plots.err.bad_type", path=child_path))
            else:
                out[key] = _merge_dict(current, value, child_path, issues)
        elif key == "curves":
            out[key] = _merge_curves(current, value, child_path, issues)
        else:
            out[key] = deepcopy(value)
    return out


def _merge_curves(base_list: list[Any], value: object, path: str, issues: list[Issue]) -> list[Any]:
    if not is_list_any(value):
        issues.append(issue("plots.err.bad_type", path=path))
        return deepcopy(base_list)
    result: list[Any] = deepcopy(base_list)
    positions: dict[str, int] = {}
    for idx, entry in enumerate(result):
        if is_dict_any(entry):
            entry_id = entry.get("id")
            if isinstance(entry_id, str):
                positions[entry_id] = idx
    default_curve = CurveSettings().to_dict()
    items = value
    for item_dict in items:
        if not is_dict_any(item_dict):
            issues.append(issue("plots.err.bad_type", path=path))
            continue
        cid = item_dict.get("id")
        if not isinstance(cid, str) or not cid:
            issues.append(issue("plots.err.missing_key", path=f"{path}.id"))
            continue
        if cid in positions:
            idx = positions[cid]
            result[idx] = _merge_dict(result[idx], item_dict, f"{path}[{cid}]", issues)
        else:
            merged = _merge_dict(default_curve, item_dict, f"{path}[{cid}]", issues)
            positions[cid] = len(result)
            result.append(merged)
    return result


class _Reader:
    def __init__(self) -> None:
        self.issues: list[Issue] = []

    def fail(self, code: str, path: str = "") -> None:
        self.issues.append(issue(code, path=path))

    def exact(
        self,
        data: object,
        keys: tuple[str, ...],
        path: str,
        defaults: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not is_map_any(data):
            self.fail("plots.err.bad_type", path)
            return None
        mapping = data
        defaults_map: Mapping[str, Any] = defaults or {}
        ok = True
        for k in mapping:
            if not isinstance(k, str) or k not in keys:
                self.fail("plots.err.unknown_key", f"{path}.{k}" if path else str(k))
                ok = False
        for k in keys:
            if k not in mapping and k not in defaults_map:
                self.fail("plots.err.missing_key", f"{path}.{k}" if path else k)
                ok = False
        if not ok:
            return None
        out: dict[str, Any] = {
            k: mapping[k] if k in mapping else deepcopy(defaults_map[k]) for k in keys
        }
        return out

    def boolean(self, d: dict[str, Any], k: str, path: str) -> bool:
        v = d.get(k)
        if isinstance(v, bool):
            return v
        self.fail("plots.err.bad_type", f"{path}.{k}")
        return False

    def text(
        self, d: dict[str, Any], k: str, path: str, max_len: int = MAX_TEXT, nonempty: bool = False
    ) -> str:
        v = d.get(k)
        if not isinstance(v, str) or len(v) > max_len:
            self.fail("plots.err.bad_value", f"{path}.{k}")
            return ""
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
            self.fail("plots.err.bad_value", f"{path}.{k}")
            return ""
        if nonempty and not v:
            self.fail("plots.err.bad_value", f"{path}.{k}")
            return ""
        return v

    def color(self, d: dict[str, Any], k: str, path: str, allow_empty: bool = True) -> str:
        v = d.get(k)
        if isinstance(v, str) and ((allow_empty and v == "") or _COLOR_RE.match(v)):
            return v
        self.fail("plots.err.bad_color", f"{path}.{k}")
        return ""

    def number(self, d: dict[str, Any], k: str, path: str, lo: float, hi: float) -> float:
        v = d.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            self.fail("plots.err.bad_type", f"{path}.{k}")
            return 0.0
        try:
            f = float(v)
        except (OverflowError, ValueError):
            self.fail("plots.err.bad_number", f"{path}.{k}")
            return 0.0
        if not math.isfinite(f):
            self.fail("plots.err.bad_number", f"{path}.{k}")
            return 0.0
        if not lo <= f <= hi:
            self.fail("plots.err.bad_value", f"{path}.{k}")
            return 0.0
        return f

    def integer(self, d: dict[str, Any], k: str, path: str, lo: int, hi: int) -> int:
        v = d.get(k)
        if isinstance(v, bool) or not isinstance(v, int):
            self.fail("plots.err.bad_type", f"{path}.{k}")
            return 0
        if not lo <= v <= hi:
            self.fail("plots.err.bad_value", f"{path}.{k}")
            return 0
        return v

    def opt_number(
        self, d: dict[str, Any], k: str, path: str, lo: float, hi: float
    ) -> float | None:
        if d.get(k) is None:
            return None
        return self.number(d, k, path, lo, hi)

    def str_tuple(
        self, d: dict[str, Any], k: str, path: str, max_items: int = 64
    ) -> tuple[str, ...]:
        v = d.get(k)
        if not is_list_any(v) or len(v) > max_items:
            self.fail("plots.err.bad_type", f"{path}.{k}" if path else k)
            return ()
        out: list[str] = []
        for item in v:
            if not isinstance(item, str) or len(item) > 128 or any(ord(c) < 32 for c in item):
                self.fail("plots.err.bad_value", f"{path}.{k}" if path else k)
                continue
            out.append(item)
        return tuple(out)

    def choice(self, d: dict[str, Any], k: str, path: str, choices: tuple[str, ...]) -> str:
        v = d.get(k)
        if not isinstance(v, str):
            self.fail("plots.err.bad_type", f"{path}.{k}")
            return choices[0]
        if v not in choices:
            self.fail("plots.err.bad_choice", f"{path}.{k}")
            return choices[0]
        return v

    def root(self, data: object) -> PlotSettings | None:
        keys = tuple(PlotSettings().to_dict().keys())
        d = self.exact(data, keys, "", _default_root_optional())
        if d is None:
            return None
        schema = self.text(d, "schema", "", 128)
        version = self.integer(d, "version", "", 1, 1_000_000)
        if schema != SCHEMA_TAG or version != SCHEMA_VERSION:
            self.fail("plots.err.version", "version")
        name = self.text(d, "name", "", 128)
        title_text = self.text(d, "title_text", "")
        title_visible = self.boolean(d, "title_visible", "")
        x = self.axis(d.get("x"), "x")
        left_y = self.axis(d.get("left_y"), "left_y")
        right_y = self.axis(d.get("right_y"), "right_y")
        second_y_enabled = self.boolean(d, "second_y_enabled", "")
        second_y_confirmed = self.boolean(d, "second_y_confirmed", "")
        grid = self.grid(d.get("grid"))
        fonts = self.fonts(d.get("fonts"))
        legend = self.legend(d.get("legend"))
        auto_scroll = self.boolean(d, "auto_scroll", "")
        auto_scroll_window_s = self.number(d, "auto_scroll_window_s", "", 0.05, 86_400_000.0)
        cursor_readout = self.boolean(d, "cursor_readout", "")
        pan_enabled = self.boolean(d, "pan_enabled", "")
        zoom_enabled = self.boolean(d, "zoom_enabled", "")
        export_background = self.choice(d, "export_background", "", EXPORT_BACKGROUNDS)
        max_points = self.integer(d, "max_points", "", 100, 2_000_000)
        x_mode = self.choice(d, "x_mode", "", X_MODES)
        x_series = self.text(d, "x_series", "", 128)
        template_ref = self.text(d, "template_ref", "", 1024)
        alignment_method = self.choice(d, "alignment_method", "", DERIVED_METHODS)
        max_gap_ms = self.opt_number(d, "max_gap_ms", "", 0.0, 1e300)
        max_row_skew_ms = self.opt_number(d, "max_row_skew_ms", "", 0.0, 1e300)
        nominal_period_x_ms = self.opt_number(d, "nominal_period_x_ms", "", 1e-12, 1e300)
        nominal_period_y_ms = self.opt_number(d, "nominal_period_y_ms", "", 1e-12, 1e300)
        show_skew_markers = self.boolean(d, "show_skew_markers", "")
        show_dropped_count = self.boolean(d, "show_dropped_count", "")
        role = self.text(d, "role", "", 128)
        same_record_step = self.boolean(d, "same_record_step", "")
        x_source = self.text(d, "x_source", "", 128)
        overlay_run_ids = self.str_tuple(d, "overlay_run_ids", "")
        derived_series = self.derived_specs(d.get("derived_series"))
        raw_curves = d.get("curves")
        curves: list[CurveSettings] = []
        if not is_list_any(raw_curves):
            self.fail("plots.err.bad_type", "curves")
        else:
            raw_list = raw_curves
            if len(raw_list) > MAX_CURVES:
                self.fail("plots.err.bad_value", "curves")
            else:
                seen: set[str] = set()
                for idx, raw_c in enumerate(raw_list):
                    c = self.curve(raw_c, f"curves[{idx}]")
                    if c is not None:
                        if c.id in seen:
                            self.fail("plots.err.bad_value", f"curves[{idx}].id")
                        seen.add(c.id)
                        curves.append(c)
        if self.issues:
            return None
        return PlotSettings(
            schema=schema,
            version=version,
            name=name,
            title_text=title_text,
            title_visible=title_visible,
            x=x,
            left_y=left_y,
            right_y=right_y,
            second_y_enabled=second_y_enabled,
            second_y_confirmed=second_y_confirmed,
            grid=grid,
            fonts=fonts,
            legend=legend,
            auto_scroll=auto_scroll,
            auto_scroll_window_s=auto_scroll_window_s,
            cursor_readout=cursor_readout,
            pan_enabled=pan_enabled,
            zoom_enabled=zoom_enabled,
            export_background=export_background,
            max_points=max_points,
            x_mode=x_mode,
            x_series=x_series,
            template_ref=template_ref,
            curves=tuple(curves),
            alignment_method=alignment_method,
            max_gap_ms=max_gap_ms,
            max_row_skew_ms=max_row_skew_ms,
            nominal_period_x_ms=nominal_period_x_ms,
            nominal_period_y_ms=nominal_period_y_ms,
            show_skew_markers=show_skew_markers,
            show_dropped_count=show_dropped_count,
            derived_series=derived_series,
            overlay_run_ids=overlay_run_ids,
            role=role,
            same_record_step=same_record_step,
            x_source=x_source,
        )

    @staticmethod
    def _both_finite(a: object, b: object) -> bool:
        for v in (a, b):
            if (
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(float(v))
            ):
                return False
        return True

    def axis(self, data: object, path: str) -> AxisSettings:
        keys = (
            "title",
            "unit",
            "scale",
            "range_mode",
            "min_value",
            "max_value",
            "follow_seconds",
            "tick_format",
        )
        d = self.exact(data, keys, path)
        if d is None:
            return AxisSettings()
        title = self.text(d, "title", path, 128)
        unit = self.text(d, "unit", path, 32)
        scale = self.choice(d, "scale", path, SCALES)
        range_mode = self.choice(d, "range_mode", path, RANGE_MODES)
        lo = self.number(d, "min_value", path, -1e300, 1e300)
        hi = self.number(d, "max_value", path, -1e300, 1e300)
        if lo >= hi and self._both_finite(d.get("min_value"), d.get("max_value")):
            self.fail("plots.err.bad_value", f"{path}.min_value")
        follow_seconds = self.number(d, "follow_seconds", path, 0.05, 86_400_000.0)
        tick_format = self.choice(d, "tick_format", path, TICK_FORMATS)
        return AxisSettings(title, unit, scale, range_mode, lo, hi, follow_seconds, tick_format)

    def grid_line(self, data: object, path: str, default: GridLineStyle) -> GridLineStyle:
        keys = ("visible", "color", "width", "style", "spacing", "spacing_value")
        d = self.exact(data, keys, path)
        if d is None:
            return default
        return GridLineStyle(
            visible=self.boolean(d, "visible", path),
            color=self.color(d, "color", path),
            width=self.number(d, "width", path, 0.1, 20.0),
            style=self.choice(d, "style", path, PEN_STYLES),
            spacing=self.choice(d, "spacing", path, GRID_SPACING_MODES),
            spacing_value=self.number(d, "spacing_value", path, 1e-12, 1e300),
        )

    def grid(self, data: object) -> GridSettings:
        d = self.exact(data, ("major", "minor"), "grid")
        if d is None:
            return GridSettings()
        default = GridSettings()
        return GridSettings(
            major=self.grid_line(d.get("major"), "grid.major", default.major),
            minor=self.grid_line(d.get("minor"), "grid.minor", default.minor),
        )

    def font(self, data: object, path: str, default: FontStyle) -> FontStyle:
        d = self.exact(data, ("family", "size", "weight", "italic", "color"), path)
        if d is None:
            return default
        return FontStyle(
            family=self.text(d, "family", path, 128),
            size=self.number(d, "size", path, 4.0, 72.0),
            weight=self.choice(d, "weight", path, FONT_WEIGHTS),
            italic=self.boolean(d, "italic", path),
            color=self.color(d, "color", path),
        )

    def fonts(self, data: object) -> FontSettings:
        d = self.exact(data, ("title", "axis_title", "ticks", "legend"), "fonts")
        default = FontSettings()
        if d is None:
            return default
        return FontSettings(
            title=self.font(d.get("title"), "fonts.title", default.title),
            axis_title=self.font(d.get("axis_title"), "fonts.axis_title", default.axis_title),
            ticks=self.font(d.get("ticks"), "fonts.ticks", default.ticks),
            legend=self.font(d.get("legend"), "fonts.legend", default.legend),
        )

    def legend(self, data: object) -> LegendSettings:
        d = self.exact(
            data, ("visible", "position", "frame", "background", "background_color"), "legend"
        )
        if d is None:
            return LegendSettings()
        return LegendSettings(
            visible=self.boolean(d, "visible", "legend"),
            position=self.choice(d, "position", "legend", LEGEND_POSITIONS),
            frame=self.boolean(d, "frame", "legend"),
            background=self.boolean(d, "background", "legend"),
            background_color=self.color(d, "background_color", "legend"),
        )

    def derived_specs(self, raw: object) -> tuple[DerivedSeriesSpec, ...]:
        if not is_list_any(raw):
            self.fail("plots.err.bad_type", "derived_series")
            return ()
        if len(raw) > MAX_CURVES:
            self.fail("plots.err.bad_value", "derived_series")
            return ()
        specs: list[DerivedSeriesSpec] = []
        seen: set[str] = set()
        for idx, item in enumerate(raw):
            sp = self.derived_spec(item, f"derived_series[{idx}]")
            if sp is not None:
                if sp.id in seen:
                    self.fail("plots.err.bad_value", f"derived_series[{idx}].id")
                seen.add(sp.id)
                specs.append(sp)
        return tuple(specs)

    def derived_spec(self, data: object, path: str) -> DerivedSeriesSpec | None:
        keys = tuple(DerivedSeriesSpec("x", "x").to_dict().keys())
        defaults = {
            k: v
            for k, v in DerivedSeriesSpec("x", "x").to_dict().items()
            if k not in ("id", "expression")
        }
        d = self.exact(data, keys, path, defaults)
        if d is None:
            return None
        before = len(self.issues)
        did = self.text(d, "id", path, 128, nonempty=True)
        expr_raw = self.text(d, "expression", path, 4096, nonempty=True)
        body = expr_raw
        if expr_raw:
            body, errs = parse_series_expression(expr_raw)
            if errs:
                self.fail("plots.err.expression", f"{path}.expression")
        title = self.text(d, "title", path, 256)
        unit = self.text(d, "unit", path, 32)
        role = self.text(d, "role", path, 128)
        role_title = self.text(d, "role_title", path, 256)
        base = self.text(d, "base", path, 128)
        method = self.choice(d, "method", path, DERIVED_METHODS)
        max_gap_ms = self.opt_number(d, "max_gap_ms", path, 0.0, 1e300)
        axis = self.choice(d, "axis", path, AXIS_SIDES)
        inputs = self.str_tuple(d, "inputs", path)
        same_record_step = self.boolean(d, "same_record_step", path)
        if len(self.issues) != before:
            return None
        return DerivedSeriesSpec(
            id=did,
            expression=body,
            title=title,
            unit=unit,
            role=role,
            role_title=role_title,
            base=base,
            method=method,
            max_gap_ms=max_gap_ms,
            axis=axis,
            inputs=inputs,
            same_record_step=same_record_step,
        )

    def curve(self, data: object, path: str) -> CurveSettings | None:
        keys = tuple(CurveSettings().to_dict().keys())
        d = self.exact(data, keys, path, {"source": ""})
        if d is None:
            return None
        before = len(self.issues)
        cid = self.text(d, "id", path, 128, nonempty=True)
        title = self.text(d, "title", path, 256)
        role_title = self.text(d, "role_title", path, 256)
        legend_text = self.text(d, "legend_text", path, 256)
        source_kind = self.choice(d, "source_kind", path, SOURCE_KINDS)
        field_name = self.text(d, "field", path, 256)
        raw_expr = self.text(d, "expression", path, 4096)
        scale = self.number(d, "scale", path, -1e300, 1e300)
        offset = self.number(d, "offset", path, -1e300, 1e300)
        axis = self.choice(d, "axis", path, AXIS_SIDES)
        unit = self.text(d, "unit", path, 32)
        color = self.color(d, "color", path)
        color_slot = self.integer(d, "color_slot", path, 0, 7)
        width = self.number(d, "width", path, 0.1, 20.0)
        style = self.choice(d, "style", path, PEN_STYLES)
        marker = self.choice(d, "marker", path, MARKER_SHAPES)
        marker_size = self.number(d, "marker_size", path, 1.0, 48.0)
        visible = self.boolean(d, "visible", path)
        smoothing = self.boolean(d, "smoothing", path)
        end_label = self.boolean(d, "end_label", path)
        source = self.text(d, "source", path, 256)
        expression = raw_expr
        if source_kind == "field" and not field_name:
            self.fail("plots.err.bad_value", f"{path}.field")
        if source_kind == "expression":
            if not raw_expr:
                self.fail("plots.err.expression", f"{path}.expression")
            else:
                expression, expr_issues = parse_series_expression(raw_expr)
                if expr_issues:
                    self.fail("plots.err.expression", f"{path}.expression")
        if len(self.issues) != before:
            return None
        return CurveSettings(
            cid,
            title,
            role_title,
            legend_text,
            source_kind,
            field_name,
            expression,
            scale,
            offset,
            axis,
            unit,
            color,
            color_slot,
            width,
            style,
            marker,
            marker_size,
            visible,
            smoothing,
            end_label,
            source,
        )


def _seg_tangent(xs: list[float], ys: list[float], idx: int) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    if idx == 0:
        i0, i1 = 0, 1
    elif idx == n - 1:
        i0, i1 = n - 2, n - 1
    else:
        i0, i1 = idx - 1, idx + 1
    dx = xs[i1] - xs[i0]
    return (ys[i1] - ys[i0]) / dx if dx != 0 else 0.0


def smoothed_curve_points(
    xs: Iterable[float], ys: Iterable[float], subdivisions: int = 4
) -> tuple[list[float], list[float]]:
    """Hermite-smoothed (x, y) polyline passing through every original knot (PS 7 smoothing)."""
    raw_x = list(xs)
    raw_y = list(ys)
    n = len(raw_x)
    if n != len(raw_y) or n < 3:
        return raw_x, raw_y
    steps = max(2, min(int(subdivisions), 32))
    out_x: list[float] = [raw_x[0]]
    out_y: list[float] = [raw_y[0]]
    for i in range(n - 1):
        x0, x1 = raw_x[i], raw_x[i + 1]
        y0, y1 = raw_y[i], raw_y[i + 1]
        if x1 <= x0:
            continue
        h = x1 - x0
        m0 = _seg_tangent(raw_x, raw_y, i) * h
        m1 = _seg_tangent(raw_x, raw_y, i + 1) * h
        for k in range(1, steps + 1):
            u = k / steps
            u2 = u * u
            u3 = u2 * u
            yv = (
                (2 * u3 - 3 * u2 + 1) * y0
                + (u3 - 2 * u2 + u) * m0
                + (-2 * u3 + 3 * u2) * y1
                + (u3 - u2) * m1
            )
            out_x.append(x0 + u * h)
            out_y.append(yv)
    return out_x, out_y
