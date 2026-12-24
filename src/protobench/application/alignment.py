"""Batch and incremental alignment engine (ES 5.5 E18, ES 11.2, D12).

Pure Python (stdlib + domain types only). Batch ``align`` and ``IncrementalAligner``
share the exact per-sample lookup function and tie-break rules documented in
``protobench.domain.alignment``, so concatenated incremental outputs plus dropped
reasons equal the batch result after ``finalize()`` for any chunking and cross-arrival
interleaving within monotonic per-series timestamp order.

Streaming accounting:
- ``output_count <= base_received`` and ``output_count + dropped_count <= base_received``
  hold at every point before ``finalize()``; unemitted, undropped base samples are the
  held-back tail (``held_back_count``).
- For ``linear`` (and ``hold``/``nearest``) a base sample is emitted before ``finalize()``
  only once ``u_j < max_x_t_seen`` (a later X timestamp is known, so the ES 5.5 live
  ``linear`` tail is never drawn provisionally and moved). Remaining base samples are
  resolved at ``finalize()`` by the same batch rule, dropping tail points that have no
  neighbour or violate ``max_gap_ms``.
- For ``rows`` a base sample is emitted before ``finalize()`` once its unique ``row_id``
  has arrived in X; unmatched rows are dropped with ``missing_row`` at ``finalize()``.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
import math
from typing import Any, cast

from protobench.domain.alignment import (
    ALIGNMENT_METHOD_CHOICES,
    AlignedPoint,
    AlignmentConfig,
    AlignmentConfigError,
    AlignmentMethod,
    AlignmentResult,
    DropReason,
    RowId,
    Sample,
    missing_row_id_issue,
)
from protobench.domain.program.journal import RowRecord, SeriesKey
from protobench.domain.validation import Issue, issue

__all__ = [
    "ALIGNMENT_METHOD_CHOICES",
    "AlignedPoint",
    "AlignmentConfig",
    "AlignmentConfigError",
    "AlignmentMethod",
    "AlignmentResult",
    "DropReason",
    "IncrementalAligner",
    "RowId",
    "Sample",
    "align",
    "align_row_records",
    "as_sample",
    "preflight_alignment",
    "row_skew_from_row_record",
    "samples_from_rows",
    "samples_from_seconds",
    "samples_from_series_store",
]


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def as_sample(obj: object) -> Sample:
    """Convert ``Sample``, ``(t_ms, value)``, ``(t_ms, value, row_id)`` or mapping to ``Sample``."""
    if isinstance(obj, Sample):
        return obj
    if isinstance(obj, Mapping):
        m = cast("Mapping[str, object]", obj)
        t_raw: object = m.get("t", m.get("t_ms", m.get("time")))
        v_raw: object = m.get("value", m.get("y"))
        t_val = (
            float(t_raw)
            if isinstance(t_raw, (int, float)) and not isinstance(t_raw, bool)
            else math.nan
        )
        v_val = (
            float(v_raw)
            if isinstance(v_raw, (int, float)) and not isinstance(v_raw, bool)
            else math.nan
        )
        row_id: object = m.get("row_id")
        rid: RowId | None = (
            row_id if isinstance(row_id, (int, str)) and not isinstance(row_id, bool) else None
        )
        return Sample(t_val, v_val, rid)
    if isinstance(obj, Sequence) and not isinstance(obj, (str, bytes, bytearray)):
        seq = cast("Sequence[object]", obj)
        if len(seq) in (2, 3):
            t_obj: object = seq[0]
            v_obj: object = seq[1]
            t_val = (
                float(t_obj)
                if isinstance(t_obj, (int, float)) and not isinstance(t_obj, bool)
                else math.nan
            )
            v_val = (
                float(v_obj)
                if isinstance(v_obj, (int, float)) and not isinstance(v_obj, bool)
                else math.nan
            )
            row_id = seq[2] if len(seq) == 3 else None
            rid = (
                row_id if isinstance(row_id, (int, str)) and not isinstance(row_id, bool) else None
            )
            return Sample(t_val, v_val, rid)
    raise ValueError("sample must be Sample, (t, value[, row_id]) or mapping")


def _samples(items: Iterable[object] | None) -> list[Sample]:
    if items is None:
        return []
    return [as_sample(item) for item in items]


def _coerce_config(
    config: AlignmentConfig | AlignmentMethod | str | None,
    overrides: Mapping[str, Any] | None = None,
) -> AlignmentConfig:
    if config is None:
        cfg = AlignmentConfig()
    elif isinstance(config, AlignmentConfig):
        cfg = config
    else:
        cfg = AlignmentConfig(
            method=str(config.value if isinstance(config, AlignmentMethod) else config)
        )
    if overrides:
        clean = {k: v for k, v in overrides.items() if v is not None}
        if clean:
            cfg = replace(cfg, **clean)
    return cfg


def _lookup_time(
    method: AlignmentMethod,
    u: float,
    ts: Sequence[float],
    xv: Sequence[float],
    max_gap_ms: float,
) -> tuple[float, DropReason | None]:
    n = len(ts)
    if n == 0 or not math.isfinite(u) or u < ts[0] or u > ts[-1]:
        return 0.0, DropReason.OUTSIDE_RANGE
    if method is AlignmentMethod.LINEAR:
        pos_right = bisect_right(ts, u)
        if pos_right > 0 and ts[pos_right - 1] == u:
            return xv[pos_right - 1], None
        i = bisect_left(ts, u) - 1
        if i < 0 or i + 1 >= n:
            return 0.0, DropReason.OUTSIDE_RANGE
        t0 = ts[i]
        t1 = ts[i + 1]
        span = t1 - t0
        if span > max_gap_ms or span <= 0.0:
            return 0.0, DropReason.GAP_EXCEEDED
        try:
            frac = (u - t0) / span
            val = xv[i] + (xv[i + 1] - xv[i]) * frac
        except (OverflowError, ZeroDivisionError, ValueError):
            return 0.0, DropReason.NON_FINITE
        lo = min(xv[i], xv[i + 1])
        hi = max(xv[i], xv[i + 1])
        val = min(max(val, lo), hi)
        if not math.isfinite(val):
            return 0.0, DropReason.NON_FINITE
        return val, None
    if method is AlignmentMethod.HOLD:
        i = bisect_right(ts, u) - 1
        if i < 0:
            return 0.0, DropReason.OUTSIDE_RANGE
        if u - ts[i] > max_gap_ms:
            return 0.0, DropReason.GAP_EXCEEDED
        return xv[i], None
    pos = bisect_left(ts, u)
    candidates = [k for k in (pos - 1, pos) if 0 <= k < n]
    best = min(candidates, key=lambda k: (abs(ts[k] - u), k))
    best_idx = bisect_left(ts, ts[best])
    dist = abs(ts[best_idx] - u)
    if dist > max_gap_ms:
        return 0.0, DropReason.GAP_EXCEEDED
    return xv[best_idx], None


def _point_for_row(
    index: int,
    base_s: Sample,
    x_map: Mapping[RowId, Sample],
    max_skew_ms: float | None,
) -> AlignedPoint | DropReason:
    if base_s.row_id is None or base_s.row_id not in x_map:
        return DropReason.MISSING_ROW
    if not math.isfinite(base_s.value):
        return DropReason.NON_FINITE
    match = x_map[base_s.row_id]
    if not math.isfinite(match.value):
        return DropReason.NON_FINITE
    skew: float | None = None
    if math.isfinite(base_s.t) and math.isfinite(match.t):
        skew = abs(match.t - base_s.t)
    skewed = max_skew_ms is not None and skew is not None and skew > max_skew_ms
    return AlignedPoint(
        u=base_s.t,
        x=match.value,
        y=base_s.value,
        base_index=index,
        row_id=base_s.row_id,
        row_skew_ms=skew,
        skewed=skewed,
    )


def _point_for_time(
    index: int,
    method: AlignmentMethod,
    base_s: Sample,
    ts: Sequence[float],
    xv: Sequence[float],
    max_gap_ms: float,
) -> AlignedPoint | DropReason:
    if not math.isfinite(base_s.value) or not math.isfinite(base_s.t):
        return DropReason.NON_FINITE
    val, reason = _lookup_time(method, base_s.t, ts, xv, max_gap_ms)
    if reason is not None:
        return reason
    return AlignedPoint(
        u=base_s.t,
        x=val,
        y=base_s.value,
        base_index=index,
        row_id=base_s.row_id,
    )


def _validate_rows_ids(x_list: Sequence[Sample], base_list: Sequence[Sample]) -> None:
    for s in (*x_list, *base_list):
        if s.row_id is None or isinstance(s.row_id, bool):
            raise AlignmentConfigError((missing_row_id_issue(),))


def preflight_alignment(
    config: AlignmentConfig | AlignmentMethod | str | None,
    x_samples: Iterable[object] = (),
    base_samples: Iterable[object] = (),
) -> tuple[Issue, ...]:
    """Typed preflight issues without raising (UI-safe counterpart of ``align``)."""
    try:
        cfg = _coerce_config(config)
    except Exception:
        return (issue("plots.err.bad_alignment"),)
    problems = list(cfg.validate())
    if problems:
        return tuple(problems)
    method = cfg.resolve_method()
    if method is AlignmentMethod.ROWS:
        for s in [*_samples(x_samples), *_samples(base_samples)]:
            if s.row_id is None or isinstance(s.row_id, bool):
                return (missing_row_id_issue(),)
    return ()


def align(
    other: Iterable[object],
    base: Iterable[object],
    config: AlignmentConfig | AlignmentMethod | str | None = None,
    *,
    method: AlignmentMethod | str | None = None,
    max_gap_ms: float | None = None,
    max_row_skew_ms: float | None = None,
    same_record_step: bool | None = None,
) -> AlignmentResult:
    """Batch alignment of other series ``X`` to base series ``Y`` (ES 5.5).

    ``other`` and ``base`` elements may be ``Sample`` or ``(t_ms, value[, row_id])`` tuples.
    Raises :class:`AlignmentConfigError` with typed ``issues`` for invalid config or
    ``rows`` without ``row_id`` on either input.
    """
    overrides: dict[str, Any] = {
        "method": method.value if isinstance(method, AlignmentMethod) else method,
        "max_gap_ms": max_gap_ms,
        "max_row_skew_ms": max_row_skew_ms,
        "same_record_step": same_record_step,
    }
    cfg = _coerce_config(config, overrides)
    resolved = cfg.resolve_method()
    max_gap = cfg.resolve_max_gap_ms()
    max_skew = cfg.max_row_skew_ms if cfg.max_row_skew_ms is not None else None
    x_list = _samples(other)
    base_list = _samples(base)
    if resolved is AlignmentMethod.ROWS:
        _validate_rows_ids(x_list, base_list)
        x_map: dict[RowId, Sample] = {}
        for s in x_list:
            if s.row_id is not None:
                x_map.setdefault(s.row_id, s)
        raw: list[AlignedPoint | DropReason] = [
            _point_for_row(idx, s, x_map, max_skew) for idx, s in enumerate(base_list)
        ]
    else:
        xs_sorted = sorted(
            (s for s in x_list if math.isfinite(s.t) and math.isfinite(s.value)),
            key=lambda s: s.t,
        )
        ts = [s.t for s in xs_sorted]
        xv = [s.value for s in xs_sorted]
        raw = [
            _point_for_time(idx, resolved, s, ts, xv, max_gap) for idx, s in enumerate(base_list)
        ]
    return _build_result(resolved, len(base_list), raw)


def _build_result(
    method: AlignmentMethod,
    base_count: int,
    raw: Iterable[AlignedPoint | DropReason],
) -> AlignmentResult:
    points: list[AlignedPoint] = []
    drops: list[DropReason] = []
    base_skew: list[bool] = []
    for item in raw:
        if isinstance(item, AlignedPoint):
            points.append(item)
            base_skew.append(item.skewed)
        else:
            drops.append(item)
            base_skew.append(False)
    return AlignmentResult(
        method=method,
        points=tuple(points),
        dropped_count=len(drops),
        drop_reasons=tuple(drops),
        skew_flags=tuple(p.skewed for p in points),
        base_skew_flags=tuple(base_skew),
        base_count=base_count,
    )


class IncrementalAligner:
    """Stateful streaming aligner equal to batch ``align`` after ``finalize()`` (ES 11.2)."""

    def __init__(
        self,
        config: AlignmentConfig | AlignmentMethod | str | None = None,
        *,
        method: AlignmentMethod | str | None = None,
        max_gap_ms: float | None = None,
        max_row_skew_ms: float | None = None,
        same_record_step: bool | None = None,
    ) -> None:
        overrides: dict[str, Any] = {
            "method": method.value if isinstance(method, AlignmentMethod) else method,
            "max_gap_ms": max_gap_ms,
            "max_row_skew_ms": max_row_skew_ms,
            "same_record_step": same_record_step,
        }
        self._config = _coerce_config(config, overrides)
        self._method = self._config.resolve_method()
        self._max_gap = self._config.resolve_max_gap_ms()
        self._max_skew = self._config.max_row_skew_ms
        self._x_all: list[Sample] = []
        self._x_map: dict[RowId, Sample] = {}
        self._max_x_t = -math.inf
        self._pending: deque[tuple[int, Sample]] = deque()
        self._base_received = 0
        self._points: list[AlignedPoint] = []
        self._drops: list[DropReason] = []
        self._finalized = False

    @property
    def method(self) -> AlignmentMethod:
        return self._method

    @property
    def points(self) -> tuple[AlignedPoint, ...]:
        return tuple(self._points)

    @property
    def output(self) -> tuple[AlignedPoint, ...]:
        return tuple(self._points)

    @property
    def output_count(self) -> int:
        return len(self._points)

    @property
    def dropped_count(self) -> int:
        return len(self._drops)

    @property
    def dropped(self) -> int:
        return len(self._drops)

    @property
    def drop_reasons(self) -> tuple[DropReason, ...]:
        return tuple(self._drops)

    @property
    def base_received(self) -> int:
        return self._base_received

    @property
    def held_back_count(self) -> int:
        return self._base_received - len(self._points) - len(self._drops)

    @property
    def finalized(self) -> bool:
        return self._finalized

    @property
    def skew_flags(self) -> tuple[bool, ...]:
        return tuple(p.skewed for p in self._points)

    @property
    def result(self) -> AlignmentResult:
        if not self._finalized:
            raise RuntimeError("IncrementalAligner.result requires finalize() first")
        return _build_result_from_parts(
            self._method, self._base_received, self._points, self._drops
        )

    def push_x(self, chunk: Iterable[object] | None) -> tuple[AlignedPoint, ...]:
        return self.push(x=chunk)

    def push_y(self, chunk: Iterable[object] | None) -> tuple[AlignedPoint, ...]:
        return self.push(y=chunk)

    def add_samples(
        self,
        x_samples: Iterable[object] | None = None,
        y_samples: Iterable[object] | None = None,
    ) -> tuple[AlignedPoint, ...]:
        return self.push(x=x_samples, y=y_samples)

    def push(
        self,
        x: Iterable[object] | None = None,
        y: Iterable[object] | None = None,
        *,
        x_samples: Iterable[object] | None = None,
        y_samples: Iterable[object] | None = None,
    ) -> tuple[AlignedPoint, ...]:
        if self._finalized:
            raise RuntimeError("cannot push after finalize()")
        x_items = _samples(x if x is not None else x_samples)
        y_items = _samples(y if y is not None else y_samples)
        if self._method is AlignmentMethod.ROWS:
            for s in (*x_items, *y_items):
                if s.row_id is None or isinstance(s.row_id, bool):
                    raise AlignmentConfigError((missing_row_id_issue(),))
        for s in x_items:
            self._x_all.append(s)
            if math.isfinite(s.t):
                self._max_x_t = max(self._max_x_t, s.t)
            if s.row_id is not None:
                self._x_map.setdefault(s.row_id, s)
        for s in y_items:
            self._pending.append((self._base_received, s))
            self._base_received += 1
        return self._drain(final=False)

    def finalize(self) -> tuple[AlignedPoint, ...]:
        """Close the stream: resolve held-back base samples and return final new points."""
        if self._finalized:
            return ()
        out = self._drain(final=True)
        self._finalized = True
        return out

    def _drain(self, *, final: bool) -> tuple[AlignedPoint, ...]:
        new_points: list[AlignedPoint] = []
        ts, xv = self._time_arrays()
        while self._pending:
            idx, s = self._pending[0]
            if self._method is AlignmentMethod.ROWS:
                if not final and (s.row_id not in self._x_map):
                    break
                item: AlignedPoint | DropReason = _point_for_row(
                    idx, s, self._x_map, self._max_skew
                )
            else:
                if not final and not (math.isfinite(s.t) and s.t < self._max_x_t):
                    break
                item = _point_for_time(idx, self._method, s, ts, xv, self._max_gap)
            self._pending.popleft()
            if isinstance(item, AlignedPoint):
                self._points.append(item)
                new_points.append(item)
            else:
                self._drops.append(item)
        return tuple(new_points)

    def _time_arrays(self) -> tuple[list[float], list[float]]:
        xs_sorted = sorted(
            (x for x in self._x_all if math.isfinite(x.t) and math.isfinite(x.value)),
            key=lambda x: x.t,
        )
        return [x.t for x in xs_sorted], [x.value for x in xs_sorted]


def _build_result_from_parts(
    method: AlignmentMethod,
    base_count: int,
    points: Sequence[AlignedPoint],
    drops: Sequence[DropReason],
) -> AlignmentResult:
    flags = [False] * base_count
    for p in points:
        flags[p.base_index] = p.skewed
    return AlignmentResult(
        method=method,
        points=tuple(points),
        dropped_count=len(drops),
        drop_reasons=tuple(drops),
        skew_flags=tuple(p.skewed for p in points),
        base_skew_flags=tuple(flags),
        base_count=base_count,
    )


def samples_from_rows(
    rows: Iterable[RowRecord],
    series: str,
    *,
    origin_ns: float | None = None,
) -> tuple[Sample, ...]:
    """Extract a series from W29 ``RowRecord`` rows with ``row_id`` and per-value times (ms).

    The timestamp of each sample is the per-value ``value_times_ns[series]`` (falling back
    to ``row.t_mono_ns``), so row skew reflects actual per-value sample times (ES 6.2).
    """
    row_list = list(rows)
    if not row_list:
        return ()
    base_origin = float(row_list[0].t_mono_ns) if origin_ns is None else float(origin_ns)
    out: list[Sample] = []
    for r in row_list:
        raw_v = r.values.get(series)
        v = _finite_float(raw_v)
        if v is None:
            continue
        ts_ns = r.value_times_ns.get(series)
        t_ns = (
            float(ts_ns)
            if isinstance(ts_ns, int) and not isinstance(ts_ns, bool)
            else float(r.t_mono_ns)
        )
        out.append(Sample(t=(t_ns - base_origin) / 1_000_000.0, value=v, row_id=r.row_id))
    return tuple(out)


def row_skew_from_row_record(row: RowRecord, series_a: str, series_b: str) -> float | None:
    """Time spread in ms between two row values' sample times (ES 5.5 lines 554-556)."""
    ta = row.value_times_ns.get(series_a)
    tb = row.value_times_ns.get(series_b)
    a = float(ta) if isinstance(ta, int) and not isinstance(ta, bool) else None
    b = float(tb) if isinstance(tb, int) and not isinstance(tb, bool) else None
    if a is None:
        a = float(row.t_mono_ns)
    if b is None:
        b = float(row.t_mono_ns)
    return abs(a - b) / 1_000_000.0


def align_row_records(
    rows: Iterable[RowRecord],
    x_series: str,
    y_series: str,
    config: AlignmentConfig | None = None,
) -> AlignmentResult:
    """Align two series recorded in W29 rows; defaults to ``rows`` when ``method == auto``."""
    row_list = list(rows)
    origin = float(row_list[0].t_mono_ns) if row_list else 0.0
    xs = samples_from_rows(row_list, x_series, origin_ns=origin)
    ys = samples_from_rows(row_list, y_series, origin_ns=origin)
    cfg = config or AlignmentConfig(same_record_step=True)
    if config is not None and config.method == "auto" and config.same_record_step is False:
        cfg = replace(config, same_record_step=True)
    return align(xs, ys, cfg)


def samples_from_seconds(
    points: Iterable[tuple[float, float]],
    *,
    row_ids: Iterable[RowId | None] | None = None,
) -> tuple[Sample, ...]:
    """Build ms-based ``Sample`` tuples from ``(t_seconds, value)`` pairs."""
    rids = list(row_ids) if row_ids is not None else None
    out: list[Sample] = []
    for idx, (t_s, val) in enumerate(points):
        rid = rids[idx] if rids is not None and idx < len(rids) else None
        out.append(Sample(t=float(t_s) * 1000.0, value=float(val), row_id=rid))
    return tuple(out)


def _slice_all(store: Any, key: SeriesKey) -> tuple[tuple[int, float], ...]:
    out: list[tuple[int, float]] = []
    cursor = 0
    while True:
        sl = store.slice(key, cursor, limit=10_000)
        out.extend(sl.points)
        if sl.next_cursor <= cursor or (sl.end_cursor <= sl.next_cursor and not sl.points):
            break
        cursor = sl.next_cursor
        if sl.next_cursor >= sl.end_cursor:
            break
    return tuple(out)


def samples_from_series_store(
    store: Any,
    key: SeriesKey,
    *,
    origin_ns: float | None = None,
) -> tuple[Sample, ...]:
    """Read the full stored ``SeriesStore`` buffer (never a decimated screen view)."""
    raw = _slice_all(store, key)
    if not raw:
        return ()
    base_origin = float(raw[0][0]) if origin_ns is None else float(origin_ns)
    return tuple(
        Sample(t=(float(t_ns) - base_origin) / 1_000_000.0, value=float(v)) for t_ns, v in raw
    )
