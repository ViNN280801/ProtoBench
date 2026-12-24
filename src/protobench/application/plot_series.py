"""Live series controller for plots: fields, W21 expressions, bounded windows and slices.

Pure Python, Qt-free and numpy-free. Expressions compile once per series and evaluate with
a fixed clock in PREVIEW mode (A26); domain errors such as ``log10`` for ``x <= 0`` and any
non-finite or non-numeric result increment ``dropped_samples`` and never raise into the UI.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Protocol, cast

from protobench.application.series_store import SeriesSlice
from protobench.domain.expr import Environment, Expression, FixedClock, Mode, evaluate
from protobench.domain.expr import parse as parse_expr
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.domain.plot_sources import parse_series_expression
from protobench.domain.validation import Issue, issue

SeriesKeyT = tuple[str, str]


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
        self, curve: CurveSettings, max_points: int, expression: Expression | None
    ) -> None:
        self.curve = curve
        self.env = Environment(mode=Mode.PREVIEW, clock=FixedClock(0))
        self.expression = expression
        self.xs: deque[float] = deque(maxlen=max_points)
        self.ys: deque[float] = deque(maxlen=max_points)
        self.last_t: float | None = None
        self.dropped_samples = 0
        self.out_of_order_dropped = 0
        self.evicted_samples = 0

    def resize(self, max_points: int) -> None:
        if self.xs.maxlen != max_points:
            self.xs = deque(self.xs, maxlen=max_points)
            self.ys = deque(self.ys, maxlen=max_points)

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


class PlotSeriesController:
    """Bounded series windows driven by field mappings, value pairs or store slices."""

    def __init__(self, max_points: int = 50_000) -> None:
        if not 1 <= max_points <= 2_000_000:
            max_points = 50_000
        self._default_max_points = max_points
        self._runtimes: dict[str, _Runtime] = {}
        self._cursors: dict[tuple[str, SeriesKeyT], int] = {}

    @property
    def dropped_samples(self) -> int:
        return sum(rt.dropped_samples for rt in self._runtimes.values())

    def series_ids(self) -> tuple[str, ...]:
        return tuple(self._runtimes.keys())

    def add_series(self, curve: CurveSettings) -> tuple[Issue, ...]:
        problems = self._validate_curve(curve)
        if problems:
            return problems
        rhs = curve.expression
        if curve.source_kind == "expression":
            rhs, expr_issues = parse_series_expression(curve.expression)
            if expr_issues:
                return tuple(expr_issues)
        normalized = replace(curve, expression=rhs)
        compiled: Expression | None = None
        if normalized.source_kind == "expression":
            compiled = parse_expr(normalized.expression)
        existing = self._runtimes.get(normalized.id)
        if existing is None:
            self._runtimes[normalized.id] = _Runtime(normalized, self._default_max_points, compiled)
        else:
            rt = _Runtime(normalized, self._default_max_points, compiled)
            rt.xs = existing.xs
            rt.ys = existing.ys
            rt.last_t = existing.last_t
            rt.dropped_samples = existing.dropped_samples
            rt.out_of_order_dropped = existing.out_of_order_dropped
            rt.evicted_samples = existing.evicted_samples
            self._runtimes[normalized.id] = rt
        return ()

    def configure_from_settings(self, settings: PlotSettings) -> tuple[Issue, ...]:
        """Reconcile series with ``settings.curves`` (keeps buffers of surviving ids)."""
        wanted_ids = {c.id for c in settings.curves}
        issues: list[Issue] = []
        # Validate all first so a bad batch never partially mutates configuration.
        candidates: dict[str, tuple[CurveSettings, Expression | None]] = {}
        for curve in settings.curves:
            probs = self._validate_curve(curve)
            if probs:
                issues.extend(probs)
                continue
            rhs = curve.expression
            if curve.source_kind == "expression":
                rhs, expr_issues = parse_series_expression(curve.expression)
                if expr_issues:
                    issues.extend(expr_issues)
                    continue
                cand_expr: Expression | None = parse_expr(rhs)
            else:
                cand_expr = None
            candidates[curve.id] = (replace(curve, expression=rhs), cand_expr)
        if issues:
            return tuple(issues)
        for sid in list(self._runtimes):
            if sid not in wanted_ids:
                del self._runtimes[sid]
        for sid, (curve, compiled) in candidates.items():
            rt = self._runtimes.get(sid)
            if rt is None:
                self._runtimes[sid] = _Runtime(curve, settings.max_points, compiled)
            else:
                rt.curve = curve
                rt.expression = compiled
                rt.env = Environment(mode=Mode.PREVIEW, clock=FixedClock(0))
                rt.resize(settings.max_points)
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
                appended += 1
        return appended

    def ingest_values(self, series_id: str, values: Iterable[tuple[float, float]]) -> int:
        rt = self._runtimes.get(series_id)
        if rt is None:
            return 0
        appended = 0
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


def _finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )
