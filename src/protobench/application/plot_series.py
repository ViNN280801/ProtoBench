"""Live series controller for plots: fields, W21 expressions, bounded windows and slices.

Pure Python, Qt-free and numpy-free. Expressions compile once per series and evaluate with
a fixed clock in PREVIEW mode (A26); domain errors such as ``log10`` for ``x <= 0`` and any
non-finite or non-numeric result increment ``dropped_samples`` and never raise into the UI.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Protocol, cast

from protobench.application.series_store import SeriesSlice
from protobench.domain.expr import Environment, Expression, FixedClock, Mode, evaluate
from protobench.domain.expr import parse as parse_expr
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.domain.plot_sources import parse_series_expression
from protobench.domain.validation import Issue, issue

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
