"""Live series controller for plots: fields, W21 expressions, bounded windows and slices.

Pure Python, Qt-free and numpy-free. Expressions compile once per series and evaluate with
a fixed clock in PREVIEW mode (A26); domain errors such as ``log10`` for ``x <= 0`` and any
non-finite or non-numeric result increment ``dropped_samples`` and never raise into the UI.
"""

from __future__ import annotations

import html
import math
from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol, cast

from protobench_engine.series_store import SeriesSlice
from protobench_frames.expr import Environment, Expression, FixedClock, Limits, Mode, evaluate
from protobench_frames.expr import parse as parse_expr
from protobench_ui.domain.plot_settings import (
    CurveSettings,
    DerivedSeriesSpec,
    PlotSettings,
)
from protobench_ui.domain.plot_sources import parse_series_expression
from protobench_storage.journal import DEFAULT_MAX_POINTS_PER_SERIES
from protobench_core.validation import Issue, issue


def escape_plot_markup(text: str) -> str:
    """Escape file/user text so pyqtgraph HTML label sinks render it literally."""
    return html.escape(text, quote=True)


SeriesKeyT = tuple[str, str]
SourceKeyT = tuple[str, str, str, float, float]


class SeriesSliceStore(Protocol):
    """Read-only slice port satisfied by W29 ``SeriesStore``."""

    def slice(
        self, key: SeriesKeyT, cursor: int = 0, *, limit: int | None = None
    ) -> SeriesSlice: ...


@dataclass(frozen=True, slots=True)
class SeriesStats:
    count: int
    dropped_samples: int
    out_of_order_dropped: int
    evicted_samples: int


@dataclass(frozen=True, slots=True)
class PullResult:
    appended: int
    next_cursor: int
    evicted_before: bool


class _Runtime:
    def __init__(
        self,
        curve: CurveSettings,
        max_points: int,
        expression: Expression | None,
        source_key: SourceKeyT,
        revision: int,
    ) -> None:
        self.curve = curve
        self.source_key = source_key
        self.env = Environment(mode=Mode.PREVIEW, clock=FixedClock(0))
        self.expression = expression
        self.xs: deque[float] = deque(maxlen=max_points)
        self.ys: deque[float] = deque(maxlen=max_points)
        self.last_t: float | None = None
        self.dropped_samples = 0
        self.out_of_order_dropped = 0
        self.evicted_samples = 0
        self.revision = revision

    def resize(self, max_points: int) -> bool:
        """Resize deque window; return True when samples were evicted."""
        if self.xs.maxlen == max_points:
            return False
        evicted = len(self.xs) > max_points
        self.xs = deque(self.xs, maxlen=max_points)
        self.ys = deque(self.ys, maxlen=max_points)
        if evicted and self.xs:
            self.last_t = self.xs[-1]
        return evicted

    def push(self, t: float, y: float) -> bool:
        if self.last_t is not None and t < self.last_t:
            self.out_of_order_dropped += 1
            self.dropped_samples += 1
            return False
        if self.xs.maxlen is not None and len(self.xs) >= self.xs.maxlen:
            self.evicted_samples += 1
        self.xs.append(t)
        self.ys.append(y)
        self.last_t = t
        return True


def _source_key(curve: CurveSettings, rhs: str) -> SourceKeyT:
    expr_part = rhs if curve.source_kind == "expression" else ""
    return (curve.source_kind, curve.field, expr_part, curve.scale, curve.offset)


class PlotSeriesController:
    """Bounded series windows driven by field mappings, value pairs or store slices."""

    def __init__(self, max_points: int = 50_000) -> None:
        if not 1 <= max_points <= 2_000_000:
            max_points = 50_000
        self._default_max_points = max_points
        self._runtimes: dict[str, _Runtime] = {}
        self._cursors: dict[tuple[str, SeriesKeyT], int] = {}
        self._seq = 0

    def _next_revision(self) -> int:
        self._seq += 1
        return self._seq

    @property
    def dropped_samples(self) -> int:
        return sum(rt.dropped_samples for rt in self._runtimes.values())

    def series_ids(self) -> tuple[str, ...]:
        return tuple(self._runtimes.keys())

    def series_revision(self, series_id: str) -> int:
        rt = self._runtimes.get(series_id)
        return rt.revision if rt is not None else 0

    def last_x(self, series_id: str) -> float | None:
        rt = self._runtimes.get(series_id)
        if rt is None or not rt.xs:
            return None
        return rt.xs[-1]

    @staticmethod
    def _prepare_curve(
        curve: CurveSettings,
    ) -> tuple[tuple[CurveSettings, Expression | None, SourceKeyT] | None, tuple[Issue, ...]]:
        problems = PlotSeriesController._validate_curve(curve)
        if problems:
            return None, problems
        rhs = curve.expression
        if curve.source_kind == "expression":
            rhs, expr_issues = parse_series_expression(curve.expression)
            if expr_issues:
                return None, tuple(expr_issues)
        normalized = replace(curve, expression=rhs)
        compiled: Expression | None = (
            parse_expr(normalized.expression) if normalized.source_kind == "expression" else None
        )
        return (normalized, compiled, _source_key(normalized, rhs)), ()

    def add_series(self, curve: CurveSettings) -> tuple[Issue, ...]:
        prepared, issues = self._prepare_curve(curve)
        if prepared is None:
            return issues
        normalized, compiled, source_key = prepared
        existing = self._runtimes.get(normalized.id)
        if existing is None or existing.source_key != source_key:
            self._runtimes[normalized.id] = _Runtime(
                normalized,
                self._default_max_points,
                compiled,
                source_key,
                self._next_revision(),
            )
        else:
            existing.curve = normalized
            existing.expression = compiled
            existing.resize(self._default_max_points)
        return ()

    def configure_from_settings(self, settings: PlotSettings) -> tuple[Issue, ...]:
        """Reconcile series with ``settings.curves`` (keeps buffers when source unchanged)."""
        wanted_ids = {c.id for c in settings.curves}
        issues: list[Issue] = []
        candidates: dict[str, tuple[CurveSettings, Expression | None, SourceKeyT]] = {}
        for curve in settings.curves:
            prepared, errs = self._prepare_curve(curve)
            if prepared is None:
                issues.extend(errs)
                continue
            candidates[prepared[0].id] = prepared
        if issues:
            return tuple(issues)
        for sid in list(self._runtimes):
            if sid not in wanted_ids:
                del self._runtimes[sid]
        for key in list(self._cursors):
            if key[0] not in wanted_ids:
                del self._cursors[key]
        for sid, (curve, compiled, source_key) in candidates.items():
            rt = self._runtimes.get(sid)
            if rt is None or rt.source_key != source_key:
                self._runtimes[sid] = _Runtime(
                    curve, settings.max_points, compiled, source_key, self._next_revision()
                )
                continue
            rt.curve = curve
            rt.expression = compiled
            rt.env = Environment(mode=Mode.PREVIEW, clock=FixedClock(0))
            if rt.resize(settings.max_points):
                rt.revision = self._next_revision()
        return ()

    def remove_series(self, series_id: str) -> bool:
        return self._runtimes.pop(series_id, None) is not None

    def points(self, series_id: str) -> tuple[tuple[float, float], ...]:
        rt = self._runtimes.get(series_id)
        if rt is None:
            return ()
        return tuple(zip(rt.xs, rt.ys, strict=True))

    def xs_ys(self, series_id: str) -> tuple[tuple[float, ...], tuple[float, ...]]:
        rt = self._runtimes.get(series_id)
        if rt is None:
            return (), ()
        return tuple(rt.xs), tuple(rt.ys)

    def per_series_stats(self, series_id: str) -> SeriesStats:
        rt = self._runtimes.get(series_id)
        if rt is None:
            return SeriesStats(0, 0, 0, 0)
        return SeriesStats(
            len(rt.xs), rt.dropped_samples, rt.out_of_order_dropped, rt.evicted_samples
        )

    def ingest_fields(
        self, t: float, fields: Mapping[str, object], series_id: str | None = None
    ) -> int:
        """Evaluate all (or one ``series_id``) series at timestamp ``t`` from fields."""
        targets = self._selected(series_id)
        if not _finite_number(t):
            for rt in targets:
                rt.dropped_samples += 1
            return 0
        time_value = float(t)
        appended = 0
        revision = self._next_revision()
        for rt in targets:
            try:
                if rt.curve.source_kind == "field":
                    raw = fields.get(rt.curve.field)
                    if not _finite_number(raw):
                        rt.dropped_samples += 1
                        continue
                    value = float(cast("int | float", raw)) * rt.curve.scale + rt.curve.offset
                else:
                    scope: dict[str, int | float] = {}
                    for key, val in fields.items():
                        if _finite_number(val):
                            scope[key] = cast("int | float", val)
                    assert rt.expression is not None
                    result = evaluate(rt.expression, scope, rt.env)
                    if isinstance(result, bool) or not isinstance(result, (int, float)):
                        rt.dropped_samples += 1
                        continue
                    value = float(result) * rt.curve.scale + rt.curve.offset
                if not math.isfinite(value):
                    rt.dropped_samples += 1
                    continue
            except Exception:
                rt.dropped_samples += 1
                continue
            if rt.push(time_value, value):
                rt.revision = revision
                appended += 1
        return appended

    def ingest_values(self, series_id: str, values: Iterable[tuple[float, float]]) -> int:
        rt = self._runtimes.get(series_id)
        if rt is None:
            return 0
        appended = 0
        revision = self._next_revision()
        try:
            iterator = iter(values)
        except TypeError:
            return 0
        while True:
            try:
                item = next(iterator)
            except StopIteration:
                break
            except Exception:
                rt.dropped_samples += 1
                break
            try:
                t, value = item
            except Exception:
                rt.dropped_samples += 1
                continue
            if not _finite_number(t) or not _finite_number(value):
                rt.dropped_samples += 1
                continue
            if rt.push(float(t), float(value)):
                rt.revision = revision
                appended += 1
        return appended

    def pull_from_store(
        self,
        store: SeriesSliceStore,
        key: SeriesKeyT,
        series_id: str,
        *,
        limit: int = 1000,
        t_scale: float = 1e-9,
        field_name: str | None = None,
    ) -> PullResult:
        """Pull a cursor slice; advance cursor even when samples drop so none repeat."""
        cursor = self._cursors.get((series_id, key), 0)
        try:
            sl = store.slice(key, cursor, limit=limit)
        except Exception:
            return PullResult(0, cursor, False)
        next_cursor = sl.next_cursor
        self._cursors[(series_id, key)] = next_cursor
        rt = self._runtimes.get(series_id)
        if rt is None:
            return PullResult(0, next_cursor, sl.evicted_before)
        appended = 0
        for t_ns, value in sl.points:
            t_value = float(t_ns) * t_scale
            if rt.curve.source_kind == "field":
                mapping = {rt.curve.field: value}
            else:
                mapping = {field_name or rt.curve.field or "value": value}
            appended += self.ingest_fields(t_value, mapping, series_id=series_id)
        return PullResult(appended, next_cursor, sl.evicted_before)

    def reset_cursor(self, series_id: str, key: SeriesKeyT, cursor: int = 0) -> None:
        self._cursors[(series_id, key)] = max(0, int(cursor))

    def _selected(self, series_id: str | None) -> list[_Runtime]:
        if series_id is not None:
            rt = self._runtimes.get(series_id)
            return [rt] if rt is not None else []
        return list(self._runtimes.values())

    @staticmethod
    def _validate_curve(curve: CurveSettings) -> tuple[Issue, ...]:
        if not curve.id or len(curve.id) > 128 or any(ord(c) < 32 for c in curve.id):
            return (issue("plots.err.bad_value"),)
        if curve.source_kind not in ("field", "expression"):
            return (issue("plots.err.bad_choice"),)
        if curve.source_kind == "field" and (
            not curve.field or any(ord(c) < 32 for c in curve.field)
        ):
            return (issue("plots.err.bad_value"),)
        if not _finite_number(curve.scale) or not _finite_number(curve.offset):
            return (issue("plots.err.bad_number"),)
        return ()


class PlotSeriesHub:
    """Routes live feeds to isolated per-plot ``PlotSeriesController`` instances.

    Each plot canvas owns one controller keyed by curve id within that plot, with its own
    ``max_points`` and field/expression definitions. ``on_change`` fires only when points
    were actually appended (used by the UI area to set its dirty flag and wake the timer).
    """

    def __init__(self, max_points: int = 50_000) -> None:
        self._max_points = max_points
        self._controllers: list[PlotSeriesController] = []
        self._fallback = PlotSeriesController(max_points)
        self.on_change: Callable[[], None] | None = None

    @property
    def controllers(self) -> tuple[PlotSeriesController, ...]:
        return tuple(self._controllers)

    def create_controller(self) -> PlotSeriesController:
        ctrl = PlotSeriesController(self._max_points)
        self._controllers.append(ctrl)
        return ctrl

    def remove_controller(self, controller: PlotSeriesController) -> bool:
        if controller in self._controllers:
            self._controllers.remove(controller)
            return True
        return False

    def clear(self) -> None:
        self._controllers.clear()

    def _notify(self) -> None:
        cb = self.on_change
        if cb is not None:
            cb()

    def _for_series(self, series_id: str) -> list[PlotSeriesController]:
        found = [c for c in self._controllers if series_id in c.series_ids()]
        return found or [self._fallback]

    def _first_for(self, series_id: str) -> PlotSeriesController:
        for ctrl in self._controllers:
            if series_id in ctrl.series_ids():
                return ctrl
        return self._fallback

    @property
    def dropped_samples(self) -> int:
        return sum(c.dropped_samples for c in self._controllers) + self._fallback.dropped_samples

    def series_ids(self) -> tuple[str, ...]:
        seen: list[str] = []
        for ctrl in [*self._controllers, self._fallback]:
            for sid in ctrl.series_ids():
                if sid not in seen:
                    seen.append(sid)
        return tuple(seen)

    def add_series(self, curve: CurveSettings) -> tuple[Issue, ...]:
        return self._fallback.add_series(curve)

    def remove_series(self, series_id: str) -> bool:
        removed = self._fallback.remove_series(series_id)
        for ctrl in self._controllers:
            removed = ctrl.remove_series(series_id) or removed
        return removed

    def ingest_fields(
        self, t: float, fields: Mapping[str, object], series_id: str | None = None
    ) -> int:
        if series_id is not None:
            targets = self._for_series(series_id)
        else:
            targets = list(self._controllers) or [self._fallback]
        appended = sum(c.ingest_fields(t, fields, series_id=series_id) for c in targets)
        if appended:
            self._notify()
        return appended

    def ingest_values(self, series_id: str, values: Iterable[tuple[float, float]]) -> int:
        try:
            batch = tuple(values)
        except TypeError:
            return 0
        appended = sum(c.ingest_values(series_id, batch) for c in self._for_series(series_id))
        if appended:
            self._notify()
        return appended

    def points(self, series_id: str) -> tuple[tuple[float, float], ...]:
        return self._first_for(series_id).points(series_id)

    def xs_ys(self, series_id: str) -> tuple[tuple[float, ...], tuple[float, ...]]:
        return self._first_for(series_id).xs_ys(series_id)

    def per_series_stats(self, series_id: str) -> SeriesStats:
        return self._first_for(series_id).per_series_stats(series_id)

    def pull_from_store(
        self,
        store: SeriesSliceStore,
        key: SeriesKeyT,
        series_id: str,
        *,
        limit: int = 1000,
        t_scale: float = 1e-9,
        field_name: str | None = None,
    ) -> PullResult:
        results = [
            c.pull_from_store(
                store, key, series_id, limit=limit, t_scale=t_scale, field_name=field_name
            )
            for c in self._for_series(series_id)
        ]
        appended = sum(r.appended for r in results)
        if appended:
            self._notify()
        first = results[0]
        return PullResult(appended, first.next_cursor, any(r.evicted_before for r in results))

    def reset_cursor(self, series_id: str, key: SeriesKeyT, cursor: int = 0) -> None:
        for c in self._for_series(series_id):
            c.reset_cursor(series_id, key, cursor)


def _finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


# --- W33 aligned plot views (ES 5.5, ES 6.5, D12, D17) ---

from collections.abc import Hashable  # noqa: E402

from protobench_ui.application.alignment import (  # noqa: E402
    IncrementalAligner,
    align as align_series,
    as_sample,
)
from protobench_ui.application.derived_series import (  # noqa: E402
    DerivedSeriesConfig,
    compile_derived_expr,
    compute_derived_series,
    derived_input_names,
    eval_derived_one,
    expression_identifiers,
)
from protobench_ui.domain.alignment import (  # noqa: E402
    AlignmentConfig,
    AlignmentConfigError,
    RowId,
    Sample,
)


@dataclass(frozen=True, slots=True)
class CurveAlignmentView:
    curve_id: str
    xs: tuple[float, ...]
    ys: tuple[float, ...]
    dropped_count: int
    skew_points: tuple[tuple[float, float], ...]
    issues: tuple[Issue, ...] = ()


@dataclass(frozen=True, slots=True)
class PlotAlignmentView:
    curves: Mapping[str, CurveAlignmentView]
    dropped_count: int
    skew_point_count: int
    issues: tuple[Issue, ...] = ()


def alignment_config_from_settings(settings: PlotSettings) -> AlignmentConfig:
    return AlignmentConfig(
        method=settings.alignment_method,
        max_gap_ms=settings.max_gap_ms,
        max_row_skew_ms=settings.max_row_skew_ms,
        nominal_period_x_ms=settings.nominal_period_x_ms,
        nominal_period_y_ms=settings.nominal_period_y_ms,
        same_record_step=settings.same_record_step,
    )


def _lookup_samples(
    source: str, name: str, data: Mapping[Hashable, tuple[Sample, ...]]
) -> tuple[Sample, ...]:
    candidates: list[Hashable] = []
    if source and name:
        candidates.append((source, name))
    if name:
        candidates.append(name)
        if source:
            candidates.append(f"{source}:{name}")
    for key in candidates:
        found = data.get(key)
        if found:
            return found
    return ()


def _curve_y_samples(
    curve: CurveSettings, data: Mapping[Hashable, tuple[Sample, ...]]
) -> tuple[Sample, ...]:
    primary = curve.field or curve.id
    found = _lookup_samples(curve.source, primary, data)
    if found:
        return found
    if curve.id != primary:
        return _lookup_samples(curve.source, curve.id, data)
    return ()


def _pair_of(value: object) -> tuple[object, object] | None:
    if isinstance(value, tuple):
        items = cast("tuple[object, ...]", value)
        if len(items) == 2:
            return items[0], items[1]
    return None


def materialize_sample_map(
    raw: Mapping[Hashable, Iterable[object]],
) -> dict[Hashable, tuple[Sample, ...]]:
    return {k: tuple(as_sample(v) for v in vals) for k, vals in raw.items()}


def _derived_inputs(
    settings: PlotSettings, data: Mapping[Hashable, tuple[Sample, ...]]
) -> dict[str, tuple[Sample, ...]]:
    out: dict[str, tuple[Sample, ...]] = {}
    if settings.derived_series:
        for key, vals in data.items():
            if isinstance(key, str) and key not in out:
                out[key] = vals
        for curve in settings.curves:
            name = curve.field or curve.id
            if name not in out:
                ys = _curve_y_samples(curve, data)
                if ys:
                    out[name] = ys
    return out


def _derived_cfg_for_spec(spec: Any, settings: PlotSettings) -> DerivedSeriesConfig:
    return DerivedSeriesConfig(
        id=spec.id,
        expression=spec.expression,
        title=spec.title,
        unit=spec.unit,
        role=spec.role,
        role_title=spec.role_title,
        base=spec.base,
        inputs=tuple(spec.inputs),
        method=spec.method,
        max_gap_ms=spec.max_gap_ms,
        same_record_step=bool(spec.same_record_step or settings.same_record_step),
    )


def _derived_spec_map(
    spec: Any, inputs: dict[str, tuple[Sample, ...]], settings: PlotSettings
) -> tuple[tuple[Sample, ...], int, tuple[Issue, ...]]:
    res = compute_derived_series(
        _derived_cfg_for_spec(spec, settings),
        inputs,
        base_name=spec.base or None,
    )
    return res.samples, res.dropped_count, res.issues


def _unique_row_id_set(samples: tuple[Sample, ...]) -> set[RowId] | None:
    ids: list[RowId] = []
    for s in samples:
        if s.row_id is None or isinstance(s.row_id, bool):
            return None
        ids.append(s.row_id)
    if len(set(ids)) != len(ids):
        return None
    return set(ids)


def _effective_alignment_cfg(
    cfg: AlignmentConfig, x_samples: tuple[Sample, ...], base_samples: tuple[Sample, ...]
) -> AlignmentConfig:
    """ES 5.5 auto default: rows when X and base share one row-id record group."""
    if cfg.method != "auto" or cfg.same_record_step or not x_samples or not base_samples:
        return cfg
    x_ids = _unique_row_id_set(x_samples)
    b_ids = _unique_row_id_set(base_samples)
    if x_ids and b_ids and (x_ids & b_ids):
        return replace(cfg, same_record_step=True)
    return cfg


def compute_plot_alignment(
    settings: PlotSettings,
    raw_samples: Mapping[Hashable, Iterable[object]],
) -> PlotAlignmentView:
    """Compute displayed curve points, dropped counts and skew marker positions.

    Time plots produce ``(u_s, y)`` points from base samples (``u`` converted from ms to s).
    X-Y plots (``x_mode == 'series'``) bring the X series to each base Y series' times and
    produce ``(x_out[j], y_j)`` pairs per ES 5.5 lines 527-529. Overlay curves with distinct
    ``curve.source`` (``run_id``) read only ``(run_id, field)`` buffers before shared keys.
    Cross-role bindings use ``settings.x_source`` (X series role/source) and
    ``curve.source`` (Y series role/source) to pick exact ``(source, field)`` buffers.
    """
    data = materialize_sample_map(raw_samples)
    inputs = _derived_inputs(settings, data)
    derived_samples: dict[str, tuple[Sample, ...]] = {}
    derived_drops: dict[str, int] = {}
    derived_issues: dict[str, tuple[Issue, ...]] = {}
    for spec in settings.derived_series:
        samples, drops, issues = _derived_spec_map(spec, inputs, settings)
        derived_samples[spec.id] = samples
        derived_drops[spec.id] = drops
        derived_issues[spec.id] = issues
        data[spec.id] = samples

    cfg = alignment_config_from_settings(settings)
    views: dict[str, CurveAlignmentView] = {}
    total_dropped = 0
    all_skew: list[tuple[float, float]] = []
    issues_all: list[Issue] = []
    for curve in settings.curves:
        if curve.field in derived_samples:
            ys_samples = derived_samples.get(curve.field, ())
            extra_drops = derived_drops.get(curve.field, 0)
            curve_issues = derived_issues.get(curve.field, ())
        else:
            ys_samples = _curve_y_samples(curve, data)
            extra_drops = 0
            curve_issues = ()
        if settings.x_mode == "series" and settings.x_series:
            x_source = settings.x_source or curve.source
            x_samples = _lookup_samples(x_source, settings.x_series, data)
            curve_cfg = _effective_alignment_cfg(cfg, x_samples, ys_samples)
            try:
                res = align_series(x_samples, ys_samples, curve_cfg)
            except AlignmentConfigError as exc:
                views[curve.id] = CurveAlignmentView(
                    curve.id, (), (), len(ys_samples), (), exc.issues
                )
                total_dropped += len(ys_samples)
                issues_all.extend(exc.issues)
                continue
            xs = tuple(p.x for p in res.points)
            ys = tuple(p.y for p in res.points)
            drops = res.dropped_count + extra_drops
            skew_pts = (
                tuple((p.x, p.y) for p in res.points if p.skewed)
                if settings.show_skew_markers
                else ()
            )
        else:
            xs = tuple(s.t / 1000.0 for s in ys_samples if math.isfinite(s.t))
            ys = tuple(s.value for s in ys_samples if math.isfinite(s.t))
            drops = extra_drops
            skew_pts = ()
        views[curve.id] = CurveAlignmentView(curve.id, xs, ys, drops, skew_pts, curve_issues)
        total_dropped += drops
        all_skew.extend(skew_pts)
        issues_all.extend(curve_issues)
    return PlotAlignmentView(views, total_dropped, len(all_skew), tuple(issues_all))


def role_series_from_document(
    doc: Any,
) -> tuple[tuple[tuple[str, str], ...], dict[str, tuple[tuple[str, str], ...]]]:
    """Extract ``(role_id, role_title)`` choices and per-role ``(series_id, title)`` choices.

    Expression-only series (``source is None``) are included under the role of their first
    referenced series, or a group ``""`` when no referenced series role exists.
    """
    roles: list[tuple[str, str]] = []
    series_map: dict[str, list[tuple[str, str]]] = {}
    for role in doc.roles:
        roles.append((role.id, role.title or role.id))
        series_map.setdefault(role.id, [])
    series_role: dict[str, str] = {s.id: s.source.role for s in doc.series if s.source is not None}
    for s in doc.series:
        if s.source is not None:
            role_id = s.source.role
            if role_id in series_map:
                series_map[role_id].append((s.id, s.title or s.id))
            continue
        if not s.expression:
            continue
        ref_roles = [
            series_role[ref]
            for ref in expression_identifiers(s.expression)
            if ref in series_role and series_role[ref] in series_map
        ]
        target = ref_roles[0] if ref_roles else ""
        if target not in series_map:
            roles.append(("", ""))
            series_map[""] = []
        entry = (s.id, s.title or s.id)
        if entry not in series_map[target]:
            series_map[target].append(entry)
    return tuple(roles), {k: tuple(v) for k, v in series_map.items()}


def document_series_expressions(doc: Any) -> dict[str, str]:
    """Expressions of role-less (``source=None``) expression series by series id."""
    return {
        s.id: s.expression for s in getattr(doc, "series", ()) if s.source is None and s.expression
    }


def document_alignment_defaults(doc: Any) -> dict[str, Any]:
    """Alignment defaults from ``doc.alignment`` for plot settings application."""
    out: dict[str, Any] = {}
    al = getattr(doc, "alignment", None)
    if al is None:
        return out
    if getattr(al, "method", None) is not None:
        out["alignment_method"] = al.method.value
    if getattr(al, "max_gap_ms", None) is not None:
        out["max_gap_ms"] = float(al.max_gap_ms)
    if getattr(al, "max_row_skew_ms", None) is not None:
        out["max_row_skew_ms"] = float(al.max_row_skew_ms)
    return out


def plot_settings_from_document(doc: Any, binding: Any = None) -> PlotSettings:
    """Build ``PlotSettings`` from document defaults, optional ``PlotBinding`` and series.

    Applies ``doc.alignment`` defaults (or ``binding.alignment`` override), includes
    expression (``source=None``) series via derived-series specs on canvas, and preserves
    ``PlotCurve.axis`` (``left``/``right``).
    """
    defaults = document_alignment_defaults(doc)
    al = binding.alignment if (binding is not None and binding.alignment is not None) else None
    if al is not None:
        if al.method is not None:
            defaults["alignment_method"] = al.method.value
        if al.max_gap_ms is not None:
            defaults["max_gap_ms"] = float(al.max_gap_ms)
        if al.max_row_skew_ms is not None:
            defaults["max_row_skew_ms"] = float(al.max_row_skew_ms)
    method = defaults.get("alignment_method", "auto")
    max_gap = defaults.get("max_gap_ms")
    max_skew = defaults.get("max_row_skew_ms")
    roles_titles = {r.id: (r.title or r.id) for r in doc.roles}
    series_by_id = {s.id: s for s in doc.series}
    x_mode = "time"
    x_series = ""
    x_source = ""
    if binding is not None and binding.x is not None:
        if binding.x.series:
            x_mode = "series"
            x_series = binding.x.series
    curves: list[CurveSettings] = []
    specs: list[DerivedSeriesSpec] = []
    seen_spec: set[str] = set()
    if binding is not None:
        for yc in binding.y:
            s = series_by_id.get(yc.series)
            if s is None:
                continue
            role_id = s.source.role if s.source is not None else ""
            role_title = roles_titles.get(role_id, role_id)
            cid = yc.id or s.id
            axis = yc.axis if yc.axis in ("left", "right") else "left"
            if s.source is None and s.expression:
                if s.id not in seen_spec:
                    refs = [r for r in expression_identifiers(s.expression) if r != "base"]
                    specs.append(
                        DerivedSeriesSpec(
                            id=s.id,
                            expression=s.expression,
                            title=s.title or s.id,
                            unit=s.unit,
                            role=role_id,
                            role_title=role_title,
                            base=s.base or (refs[0] if refs else ""),
                            method=method,
                            max_gap_ms=max_gap,
                            axis=axis,
                        )
                    )
                    seen_spec.add(s.id)
                curves.append(
                    CurveSettings(
                        id=cid,
                        title=s.title or s.id,
                        role_title=role_title,
                        field=s.id,
                        unit=s.unit,
                        axis=axis,
                    )
                )
            else:
                curves.append(
                    CurveSettings(
                        id=cid,
                        title=s.title or s.id,
                        role_title=role_title,
                        field=s.id,
                        unit=s.unit,
                        axis=axis,
                        source=role_id,
                    )
                )
    return PlotSettings(
        title_text=(binding.title if binding is not None else "") or "",
        x_mode=x_mode,
        x_series=x_series,
        x_source=x_source,
        alignment_method=method,
        max_gap_ms=max_gap,
        max_row_skew_ms=max_skew,
        second_y_enabled=any(c.axis == "right" for c in curves),
        derived_series=tuple(specs),
        curves=tuple(curves),
    )


_SELF_GATE_KEY = "__base_self__"


def _retention_cap(settings: PlotSettings) -> int:
    return max(1, min(DEFAULT_MAX_POINTS_PER_SERIES, int(settings.max_points)))


def _live_alignment_signature(settings: PlotSettings) -> tuple[Any, ...]:
    """Fields that affect aligned/derived point values or retained window size."""
    return (
        settings.alignment_method,
        settings.max_gap_ms,
        settings.max_row_skew_ms,
        settings.nominal_period_x_ms,
        settings.nominal_period_y_ms,
        settings.same_record_step,
        settings.x_mode,
        settings.x_series,
        settings.x_source,
        _retention_cap(settings),
        tuple((c.id, c.field, c.source) for c in settings.curves),
        tuple(settings.derived_series),
    )


class LivePlotAlignment:
    """Incremental live alignment buffers per curve over an ``IncrementalAligner`` set.

    Only finalized aligned points are appended on data arrival; earlier retained output
    points never move on data arrival. Raw buffers and displayed points are bounded to
    the per-series ring cap (``min(settings.max_points, DEFAULT_MAX_POINTS_PER_SERIES)``).
    Per-curve and derived input aligners compact settled history independently past a
    window via compact_window, carrying pending state and time-horizon X knots so future
    values and drops match an un-compacted stream with no repeats or false drops.
    ``dropped_count`` is cumulative alignment drops (ring evictions are not alignment
    drops). Explicit ``update_settings`` replays
    only when alignment-relevant fields change; look-only updates keep runtime buffers.
    Derived-series curves compute live from settled aligned inputs and extend monotonically.
    """

    def __init__(self, settings: PlotSettings) -> None:
        self._settings = settings
        self._cap = _retention_cap(settings)
        self._align_window = min(self._cap, 8192)
        self._cfg = alignment_config_from_settings(settings)
        self._raw_x: dict[Hashable, list[Sample]] = {}
        self._raw_y: dict[Hashable, list[Sample]] = {}
        self._finalized = False
        self.revision = 0
        self._reset_runtime()

    def _reset_runtime(self) -> None:
        self._x_keys: dict[str, Hashable] = {}
        self._y_keys: dict[str, Hashable] = {}
        self._aligners: dict[str, IncrementalAligner] = {}
        self._y_fed: dict[str, list[Sample]] = {}
        self._drop_base: dict[str, int] = {}
        self._points: dict[str, list[tuple[float, float]]] = {}
        self._skews: dict[str, list[tuple[float, float]]] = {}
        self._pts_mut: dict[str, int] = {}
        self._pts_cache: dict[str, tuple[int, tuple[float, ...], tuple[float, ...]]] = {}
        self._drops: dict[str, int] = {}
        self._d_cfg: dict[str, DerivedSeriesConfig] = {}
        self._d_base_name: dict[str, str] = {}
        self._d_other_names: dict[str, tuple[str, ...]] = {}
        self._d_input_aligners: dict[str, dict[str, IncrementalAligner]] = {}
        self._d_base_samples: dict[str, list[Sample]] = {}
        self._d_cursor: dict[str, int] = {}
        self._d_samples: dict[str, list[Sample]] = {}
        self._d_extra_drops: dict[str, int] = {}
        self._d_failed: set[str] = set()
        self._d_issues: dict[str, tuple[Issue, ...]] = {}
        self._d_compiled: dict[str, tuple[Expression, Limits] | None] = {}
        self._d_curve_spec: dict[str, str] = {}
        self._d_curve_fed: dict[str, int] = {}
        self._d_curve_aligners: dict[str, IncrementalAligner] = {}
        self._d_base_head: dict[str, int] = {}
        self._d_base_total: dict[str, int] = {}
        self._d_input_x: dict[str, dict[str, dict[int, float]]] = {}
        self._d_prod_head: dict[str, int] = {}
        self._d_prod_total: dict[str, int] = {}
        self._d_outer_drop_base: dict[str, int] = {}
        self._rebuild()

    def _rebuild(self) -> None:
        s = self._settings
        self._cfg = alignment_config_from_settings(s)
        specs_by_id = {sp.id: sp for sp in s.derived_series}
        for spec in s.derived_series:
            self._setup_derived_spec(spec)
        for curve in s.curves:
            cid = curve.id
            self._points[cid] = []
            self._skews[cid] = []
            self._pts_mut[cid] = 0
            self._drops[cid] = 0
            curve_spec = specs_by_id.get(curve.field)
            if curve_spec is not None:
                self._d_curve_spec[cid] = curve_spec.id
                self._d_curve_fed[cid] = 0
                if s.x_mode == "series" and s.x_series:
                    self._x_keys[cid] = self._x_key_for(curve)
                    self._d_curve_aligners[cid] = IncrementalAligner(self._cfg)
                    self._d_outer_drop_base[cid] = 0
                continue
            y_key: Hashable = (
                (curve.source, curve.field or curve.id)
                if curve.source
                else (curve.field or curve.id)
            )
            self._y_keys[cid] = y_key
            if s.x_mode == "series" and s.x_series:
                self._x_keys[cid] = self._x_key_for(curve)
                self._aligners[cid] = IncrementalAligner(self._cfg)
                self._y_fed[cid] = []
                self._drop_base[cid] = 0

    def _x_key_for(self, curve: CurveSettings) -> Hashable:
        x_source = self._settings.x_source or curve.source
        return (x_source, self._settings.x_series) if x_source else self._settings.x_series

    def _setup_derived_spec(self, spec: Any) -> None:
        sid = spec.id
        idents = [n for n in expression_identifiers(spec.expression) if n != "base"]
        base_name = spec.base or (idents[0] if idents else "base")
        cfg_d = DerivedSeriesConfig(
            id=sid,
            expression=spec.expression,
            title=spec.title,
            unit=spec.unit,
            role=spec.role,
            role_title=spec.role_title,
            base=base_name,
            inputs=tuple(spec.inputs),
            method=spec.method,
            max_gap_ms=spec.max_gap_ms,
            same_record_step=bool(spec.same_record_step or self._settings.same_record_step),
        )
        others = derived_input_names(cfg_d, base_name)
        dcfg = AlignmentConfig(
            method=cfg_d.method,
            max_gap_ms=cfg_d.max_gap_ms,
            same_record_step=cfg_d.same_record_step,
        )
        in_aligners = {n: IncrementalAligner(dcfg) for n in others}
        if not others:
            in_aligners[_SELF_GATE_KEY] = IncrementalAligner("linear", max_gap_ms=1e15)
        self._d_cfg[sid] = cfg_d
        self._d_base_name[sid] = base_name
        self._d_other_names[sid] = others
        self._d_input_aligners[sid] = in_aligners
        self._d_base_samples[sid] = []
        self._d_cursor[sid] = 0
        self._d_samples[sid] = []
        self._d_extra_drops[sid] = 0
        self._d_base_head[sid] = 0
        self._d_base_total[sid] = 0
        self._d_input_x[sid] = {n: {} for n in others}
        self._d_prod_head[sid] = 0
        self._d_prod_total[sid] = 0
        self._d_compiled[sid] = compile_derived_expr(cfg_d)

    def update_settings(self, settings: PlotSettings) -> None:
        """Replay retained raw samples only when alignment settings change."""
        if settings == self._settings:
            return
        if _live_alignment_signature(settings) == _live_alignment_signature(self._settings):
            self._settings = settings
            return
        was_finalized = self._finalized
        self._settings = settings
        self._cap = _retention_cap(settings)
        self._align_window = min(self._cap, 8192)
        self._finalized = False
        self._reset_runtime()
        self._push_internal(self._raw_x, self._raw_y)
        self._trim_points_to_cap()
        if was_finalized:
            self.finalize()
        self.revision += 1

    def _matches(self, source: Hashable, key: Hashable) -> bool:
        if source == key:
            return True
        ps = _pair_of(source)
        pk = _pair_of(key)
        if isinstance(source, str) and pk is not None:
            return bool(source == pk[1])
        if ps is not None and isinstance(key, str):
            return bool(ps[1] == key)
        return False

    def _select_map_samples(
        self,
        m: Mapping[Hashable, Sequence[Sample]],
        key: Hashable,
        cid: str = "",
        alt_key: str = "",
    ) -> Sequence[Sample]:
        ps = _pair_of(key)
        if ps is not None:
            tkey: Hashable = (ps[0], ps[1])
            if tkey in m:
                return m[tkey]
            sk = f"{ps[0]}:{ps[1]}"
            if sk in m:
                return m[sk]
        out: list[Sample] = []
        for src, chunk in m.items():
            if self._matches(src, key) or (cid and src == cid) or (alt_key and src == alt_key):
                out.extend(chunk)
        return out

    def _named_samples(
        self,
        name: str,
        source: str,
        primary: Mapping[Hashable, Sequence[Sample]],
        other: Mapping[Hashable, Sequence[Sample]],
    ) -> list[Sample]:
        keys: list[Hashable] = []
        if source:
            keys.extend([(source, name), f"{source}:{name}"])
        keys.append(name)
        for m in (primary, other):
            for k in keys:
                if k in m:
                    return list(m[k])
            for src, chunk in m.items():
                if _pair_of(src) is None and src == name:
                    return list(chunk)
        return []

    def push(
        self,
        *,
        x: Mapping[Hashable, Iterable[object]] | None = None,
        y: Mapping[Hashable, Iterable[object]] | None = None,
    ) -> int:
        if self._finalized:
            return 0
        x_map = materialize_sample_map(x or {})
        y_map = materialize_sample_map(y or {})
        for k, vals in x_map.items():
            self._raw_x.setdefault(k, []).extend(vals)
        for k, vals in y_map.items():
            self._raw_y.setdefault(k, []).extend(vals)
        self._push_internal(x_map, y_map)
        self._trim_raw_to_cap()
        self._trim_points_to_cap()
        self.revision += 1
        return sum(len(v) for v in y_map.values())

    def _trim_raw_to_cap(self) -> None:
        cap = self._cap
        for lst in self._raw_y.values():
            if len(lst) > cap:
                del lst[:-cap]
        floors = [lst[0].t for lst in self._raw_y.values() if lst and math.isfinite(lst[0].t)]
        y_floor = min(floors) if floors else None
        for lst in self._raw_x.values():
            cut = max(0, len(lst) - cap)
            if y_floor is not None and lst:
                b = bisect_left(lst, y_floor, key=lambda s: s.t)
                h = bisect_left(lst, lst[b - 1].t, key=lambda s: s.t) if b > 0 else 0
                cut = min(cut, h)
            if cut > 0:
                del lst[:cut]

    def _maybe_compact_aligner(self, cid: str) -> None:
        aligner = self._aligners[cid]
        if aligner.output_count < self._align_window:
            return
        self._drop_base[cid] = self._drops.get(cid, 0)
        aligner.compact_window()

    def _trim_points_to_cap(self) -> None:
        cap = self._cap
        for cid, pts in self._points.items():
            if len(pts) > cap:
                del pts[:-cap]
                self._pts_mut[cid] = self._pts_mut.get(cid, 0) + 1
            sk = self._skews.get(cid)
            if sk is not None and len(sk) > cap:
                del sk[:-cap]

    def _push_internal(
        self,
        x_map: Mapping[Hashable, Sequence[Sample]],
        y_map: Mapping[Hashable, Sequence[Sample]],
    ) -> None:
        curve_x_new: dict[str, Sequence[Sample]] = {}
        for curve in self._settings.curves:
            cid = curve.id
            if cid in self._d_curve_spec:
                curve_x_new[cid] = self._select_map_samples(x_map, self._x_keys.get(cid, ""), cid)
                continue
            y_items = self._select_map_samples(y_map, self._y_keys.get(cid, ""), cid, alt_key=cid)
            aligner = self._aligners.get(cid)
            if aligner is not None:
                x_items = self._select_map_samples(x_map, self._x_keys.get(cid, ""), cid)
                emitted = aligner.push(x=x_items, y=y_items)
                drops = self._drop_base.get(cid, 0) + aligner.dropped_count
                self._append_emitted(cid, emitted, drops)
                self._maybe_compact_aligner(cid)
            else:
                added = False
                for s in y_items:
                    if math.isfinite(s.t):
                        self._points[cid].append((s.t / 1000.0, s.value))
                        added = True
                if added:
                    self._pts_mut[cid] = self._pts_mut.get(cid, 0) + 1
        for spec in self._settings.derived_series:
            self._feed_derived_spec(spec.id, "", x_map, y_map)
        self._advance_derived(curve_x_new)

    def _feed_derived_spec(
        self,
        sid: str,
        role_source: str,
        x_map: Mapping[Hashable, Sequence[Sample]],
        y_map: Mapping[Hashable, Sequence[Sample]],
    ) -> None:
        base_name = self._d_base_name[sid]
        base_chunk = self._named_samples(base_name, role_source, y_map, x_map)
        self._d_base_samples[sid].extend(base_chunk)
        self._d_base_total[sid] += len(base_chunk)
        if sid in self._d_failed:
            return
        aligners = self._d_input_aligners[sid]
        others = self._d_other_names[sid]
        try:
            if not others:
                gate = aligners[_SELF_GATE_KEY]
                gate.push(x=base_chunk, y=base_chunk)
                if gate.output_count >= self._align_window:
                    gate.compact_window()
                return
            maps = self._d_input_x[sid]
            for name in others:
                in_chunk = self._named_samples(name, role_source, y_map, x_map)
                a = aligners[name]
                emitted = a.push(x=in_chunk, y=base_chunk)
                maps[name].update((p.base_index, p.x) for p in emitted)
                if a.output_count >= self._align_window:
                    a.compact_window()
        except AlignmentConfigError as exc:
            self._fail_derived_spec(sid, exc.issues)

    def _fail_derived_spec(self, sid: str, issues: tuple[Issue, ...]) -> None:
        self._d_failed.add(sid)
        self._d_issues[sid] = tuple(issues)
        self._d_samples[sid].clear()
        for cid, csid in self._d_curve_spec.items():
            if csid == sid:
                self._points[cid].clear()
                self._skews[cid].clear()
                self._pts_mut[cid] = self._pts_mut.get(cid, 0) + 1
                self._d_curve_fed[cid] = self._d_prod_total[sid]
                self._drops[cid] = self._d_base_total[sid]

    def _advance_derived(self, curve_x_new: Mapping[str, Sequence[Sample]]) -> None:
        for spec in self._settings.derived_series:
            self._advance_one_derived(spec.id)
        for cid, sid in self._d_curve_spec.items():
            if sid in self._d_failed:
                self._drops[cid] = self._d_base_total[sid]
                continue
            produced = self._d_samples[sid]
            prod_head = self._d_prod_head[sid]
            fed = self._d_curve_fed[cid]
            new_d = produced[max(0, fed - prod_head) :]
            self._d_curve_fed[cid] = prod_head + len(produced)
            self._feed_derived_curve(cid, sid, curve_x_new.get(cid, ()), new_d)
        for spec in self._settings.derived_series:
            self._trim_derived_produced(spec.id)

    def _feed_derived_curve(
        self,
        cid: str,
        sid: str,
        x_new: Sequence[Sample],
        new_d: list[Sample],
    ) -> None:
        aligner = self._d_curve_aligners.get(cid)
        if aligner is not None:
            emitted = aligner.push(x=x_new, y=new_d)
            drops = (
                self._d_outer_drop_base.get(cid, 0)
                + aligner.dropped_count
                + self._d_extra_drops[sid]
            )
            self._append_emitted(cid, emitted, drops)
            if aligner.output_count >= self._align_window:
                self._d_outer_drop_base[cid] = (
                    self._d_outer_drop_base.get(cid, 0) + aligner.dropped_count
                )
                aligner.compact_window()
        else:
            for s in new_d:
                self._points[cid].append((s.t / 1000.0, s.value))
            if new_d:
                self._pts_mut[cid] = self._pts_mut.get(cid, 0) + 1
            self._drops[cid] = self._d_extra_drops[sid]

    def _trim_derived_produced(self, sid: str) -> None:
        produced = self._d_samples[sid]
        prod_head = self._d_prod_head[sid]
        min_fed = min(
            (self._d_curve_fed[c] for c, s_id in self._d_curve_spec.items() if s_id == sid),
            default=self._d_prod_total[sid],
        )
        cut = min(len(produced), max(0, min_fed - prod_head))
        if cut > 0:
            del produced[:cut]
            self._d_prod_head[sid] = prod_head + cut

    def _advance_one_derived(self, sid: str) -> None:
        aligners = self._d_input_aligners[sid]
        others = self._d_other_names[sid]
        settled = min((a.settled_base_count for a in aligners.values()), default=0)
        maps = self._d_input_x[sid]
        cfg_d = self._d_cfg[sid]
        compiled_pair = self._d_compiled.get(sid)
        base_list = self._d_base_samples[sid]
        produced = self._d_samples[sid]
        base_name = self._d_base_name[sid]
        cursor = self._d_cursor[sid]
        head = self._d_base_head[sid]
        while cursor < settled:
            local = cursor - head
            val: float | None = None
            if compiled_pair is not None and all(cursor in maps[n] for n in others):
                scope: dict[str, int | float] = {n: maps[n][cursor] for n in others}
                bval = base_list[local].value
                scope[base_name] = bval
                scope["base"] = bval
                val = eval_derived_one(
                    cfg_d, compiled_pair[0], compiled_pair[1], scope, base_list[local].t
                )
            if val is not None:
                bs = base_list[local]
                produced.append(Sample(t=bs.t, value=val, row_id=bs.row_id))
            else:
                self._d_extra_drops[sid] += 1
            for m in maps.values():
                m.pop(cursor, None)
            cursor += 1
        self._d_cursor[sid] = cursor
        if cursor > head:
            del base_list[: cursor - head]
            self._d_base_head[sid] = cursor
        self._d_prod_total[sid] = self._d_prod_head[sid] + len(produced)

    def _append_emitted(self, cid: str, points: tuple[Any, ...], dropped: int) -> None:
        if points:
            self._pts_mut[cid] = self._pts_mut.get(cid, 0) + 1
        for p in points:
            self._points[cid].append(p.xy)
            if p.skewed:
                self._skews[cid].append(p.xy)
        self._drops[cid] = dropped

    def finalize(self) -> None:
        if self._finalized:
            return
        for cid, aligner in self._aligners.items():
            emitted = aligner.finalize()
            drops = self._drop_base.get(cid, 0) + aligner.dropped_count
            self._append_emitted(cid, emitted, drops)
        for sid, aligners in self._d_input_aligners.items():
            if sid in self._d_failed:
                continue
            maps = self._d_input_x[sid]
            for name, a in aligners.items():
                try:
                    emitted = a.finalize()
                    if name in maps:
                        maps[name].update((p.base_index, p.x) for p in emitted)
                except AlignmentConfigError as exc:
                    self._fail_derived_spec(sid, exc.issues)
                    break
        self._advance_derived({})
        for cid, aligner in self._d_curve_aligners.items():
            emitted = aligner.finalize()
            sid = self._d_curve_spec[cid]
            drops = (
                self._d_outer_drop_base.get(cid, 0)
                + aligner.dropped_count
                + self._d_extra_drops[sid]
            )
            self._append_emitted(cid, emitted, drops)
        self._trim_points_to_cap()
        self._finalized = True
        self.revision += 1

    def points(self, curve_id: str) -> tuple[tuple[float, ...], tuple[float, ...]]:
        lst = self._points.get(curve_id)
        if not lst:
            return (), ()
        mut = self._pts_mut.get(curve_id, 0)
        cached = self._pts_cache.get(curve_id)
        if cached is not None and cached[0] == mut:
            return cached[1], cached[2]
        xs = tuple(x for x, _y in lst)
        ys = tuple(y for _x, y in lst)
        self._pts_cache[curve_id] = (mut, xs, ys)
        return xs, ys

    def skew_points(self, curve_id: str) -> tuple[tuple[float, float], ...]:
        if not self._settings.show_skew_markers:
            return ()
        return tuple(self._skews.get(curve_id, ()))

    def derived_issues(self) -> dict[str, tuple[Issue, ...]]:
        return dict(self._d_issues)

    def dropped_count(self, curve_id: str | None = None) -> int:
        if curve_id is not None:
            return self._drops.get(curve_id, 0)
        return sum(self._drops.values())
