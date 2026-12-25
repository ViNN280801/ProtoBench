"""Pure types and defaults for aligning series from different sessions (ES 5.5, E18, D12).

No Qt, numpy or pyqtgraph imports. Times on :class:`Sample` and ``max_gap_ms`` are both in
milliseconds so the ES 5.5 ``Needs`` column compares like units directly.

Deterministic rules for duplicate and boundary timestamps (ES 5.5 lines 531-536, ES 11.2):

- ``rows`` joins strictly by ``row_id`` (first X sample per ``row_id`` wins on duplicate
  ids) and never compares timestamps to compute values. A sample without ``row_id``
  raises a typed configuration issue instead of guessing by time.
- Time-based methods require the base time ``u_j`` to lie inside the closed X time range
  ``[t_min, t_max]`` (ES 11.2 line 1575: no point outside the time range of X). Outside
  that range a base sample is dropped with reason ``outside_range`` and never extrapolated.
- Exact knot ``u_j`` present among X timestamps: the k-th base sample at timestamp ``u``
  (0-based occurrence index ``k`` among equal base timestamps up to that sample) pairs with
  the k-th X sample in the equal-timestamp group ``[t] == u`` when ``k < len(group)`` (so
  self-alignment ``align(X, X)`` returns ``X`` unchanged even with duplicate timestamps).
  When ``k >= len(group)`` it falls back to the latest sample of the group for ``linear``
  and ``hold`` and the earliest sample of the group for ``nearest``. Exact-knot results
  always lie among X values at ``u`` (hence between neighbouring X values).
- ``linear`` strictly between distinct neighbouring X timestamps ``t_i < u_j < t_{i+1}``
  interpolates linearly from the latest X sample at ``t_i`` to the earliest at ``t_{i+1}``
  when ``t_{i+1} - t_i <= max_gap_ms``, so the denominator is never 0.
- ``hold`` for non-knot ``u_j`` picks the latest index with ``t_i <= u_j`` and requires
  ``u_j - t_i <= max_gap_ms``.
- ``nearest`` for non-knot ``u_j`` minimizes ``|t_i - u_j|`` and breaks distance ties by the
  smallest (earliest) X index; it requires the distance to be ``<= max_gap_ms``.
- For incremental streaming, finite base timestamps are expected non-decreasing; a
  finite base sample arriving with ``t < max preceding finite base t`` is rejected
  deterministically with reason ``non_monotonic`` (never stalling later samples).
- Non-finite base ``t`` or ``value`` is dropped with ``non_finite`` immediately.
  Non-finite X timestamps are ignored by
  time-based lookups and never extend the X time range.
- ``max_row_skew_ms`` flags ``rows`` outputs whose paired source sample times differ by
  more than the limit (ES 5.5 lines 554-556): skew = ``abs(t_x - u_y)`` between the X value
  sample time and the base Y value sample time, equal to ``max(times) - min(times)`` for a
  two-value row (ES 6.2 lines 581-583). Skewed rows stay in the output and carry a flag.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeAlias

from protobench.domain.validation import Issue, issue

RowId: TypeAlias = int | str


class AlignmentMethod(StrEnum):
    ROWS = "rows"
    LINEAR = "linear"
    HOLD = "hold"
    NEAREST = "nearest"


ALIGNMENT_METHOD_CHOICES: tuple[str, ...] = ("auto", "rows", "linear", "hold", "nearest")


class DropReason(StrEnum):
    OUTSIDE_RANGE = "outside_range"
    GAP_EXCEEDED = "gap_exceeded"
    MISSING_ROW = "missing_row"
    NON_FINITE = "non_finite"
    NON_MONOTONIC = "non_monotonic"


@dataclass(frozen=True, slots=True)
class Sample:
    """One sample: time t (in ms), numeric value and optional row_id."""

    t: float
    value: float
    row_id: RowId | None = None

    @property
    def t_ms(self) -> float:
        return self.t


def _bad_limit_value(val: object, *, allow_zero: bool) -> bool:
    if val is None:
        return False
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return True
    f = float(val)
    return not math.isfinite(f) or (f < 0.0 if allow_zero else f <= 0.0)


@dataclass(frozen=True, slots=True)
class AlignmentConfig:
    """Alignment settings of a plot or derived series (ES 5.5 lines 546-549)."""

    method: str = "auto"
    max_gap_ms: float | None = None
    max_row_skew_ms: float | None = None
    nominal_period_x_ms: float | None = None
    nominal_period_y_ms: float | None = None
    same_record_step: bool = False

    def validate(self) -> tuple[Issue, ...]:
        out: list[Issue] = []
        if self.method not in ALIGNMENT_METHOD_CHOICES:
            out.append(issue("plots.err.bad_alignment", method=str(self.method)))
        for name, val in (
            ("max_gap_ms", self.max_gap_ms),
            ("max_row_skew_ms", self.max_row_skew_ms),
        ):
            if _bad_limit_value(val, allow_zero=True):
                out.append(issue("plots.err.bad_value", path=name))
        for name, val in (
            ("nominal_period_x_ms", self.nominal_period_x_ms),
            ("nominal_period_y_ms", self.nominal_period_y_ms),
        ):
            if _bad_limit_value(val, allow_zero=False):
                out.append(issue("plots.err.bad_value", path=name))
        return tuple(out)

    def resolve_method(self) -> AlignmentMethod:
        problems = self.validate()
        if problems:
            raise AlignmentConfigError(problems)
        if self.method == "auto":
            return AlignmentMethod.ROWS if self.same_record_step else AlignmentMethod.LINEAR
        return AlignmentMethod(self.method)

    def resolve_max_gap_ms(self) -> float:
        problems = self.validate()
        if problems:
            raise AlignmentConfigError(problems)
        if self.max_gap_ms is not None:
            return float(self.max_gap_ms)
        return default_max_gap_ms(self.nominal_period_x_ms, self.nominal_period_y_ms)


class AlignmentConfigError(ValueError):
    """Typed configuration/preflight failure with ``issues`` (never guesses by time)."""

    def __init__(self, issues: tuple[Issue, ...]) -> None:
        super().__init__(issues[0].code if issues else "plots.err.bad_alignment")
        self.issues: tuple[Issue, ...] = tuple(issues)


@dataclass(frozen=True, slots=True)
class AlignedPoint:
    """One aligned output for base sample ``base_index`` at base time ``u`` (ms).

    ``x`` is the aligned value of the other series X brought to the base time, ``y`` is
    the base sample value. For an X-Y plot the drawn point is ``(x, y)`` per ES 5.5 line 529.
    """

    u: float
    x: float
    y: float
    base_index: int
    row_id: RowId | None = None
    row_skew_ms: float | None = None
    skewed: bool = False

    @property
    def xy(self) -> tuple[float, float]:
        return (self.x, self.y)

    @property
    def time_value(self) -> tuple[float, float]:
        return (self.u, self.y)


@dataclass(frozen=True, slots=True)
class AlignmentResult:
    method: AlignmentMethod
    points: tuple[AlignedPoint, ...]
    dropped_count: int
    drop_reasons: tuple[DropReason, ...]
    skew_flags: tuple[bool, ...]
    base_skew_flags: tuple[bool, ...]
    base_count: int

    def __post_init__(self) -> None:
        if len(self.drop_reasons) != self.dropped_count:
            raise ValueError("drop_reasons length must equal dropped_count")
        if len(self.skew_flags) != len(self.points):
            raise ValueError("skew_flags length must equal output count")
        if len(self.base_skew_flags) != self.base_count:
            raise ValueError("base_skew_flags length must equal base_count")
        if len(self.points) + self.dropped_count != self.base_count:
            raise ValueError("output + dropped must equal base_count")

    @property
    def output(self) -> tuple[AlignedPoint, ...]:
        return self.points

    @property
    def dropped(self) -> int:
        return self.dropped_count

    @property
    def skew_count(self) -> int:
        return sum(1 for flag in self.skew_flags if flag)

    @property
    def xy(self) -> tuple[tuple[float, float], ...]:
        return tuple(p.xy for p in self.points)

    @property
    def time_values(self) -> tuple[tuple[float, float], ...]:
        return tuple(p.time_value for p in self.points)

    @property
    def xs(self) -> tuple[float, ...]:
        return tuple(p.x for p in self.points)

    @property
    def ys(self) -> tuple[float, ...]:
        return tuple(p.y for p in self.points)

    @property
    def us(self) -> tuple[float, ...]:
        return tuple(p.u for p in self.points)

    @property
    def dropped_by_reason(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for reason in self.drop_reasons:
            key = str(reason.value)
            out[key] = out.get(key, 0) + 1
        return out


@dataclass(frozen=True, slots=True)
class RowSkewSummary:
    max_skew_ms: float | None
    skewed_row_ids: tuple[RowId, ...] = field(default_factory=tuple)


def default_max_gap_ms(period_x_ms: float | None, period_y_ms: float | None) -> float:
    """ES 5.5 line 547: 3 x max(period X, period Y), fallback period 1000 ms."""
    periods = [
        float(p)
        for p in (period_x_ms, period_y_ms)
        if isinstance(p, (int, float))
        and not isinstance(p, bool)
        and math.isfinite(float(p))
        and float(p) > 0.0
    ]
    base = max(periods) if periods else 1000.0
    return 3.0 * base


def row_time_spread_ms(times: Iterable[object] | None) -> float | None:
    """Spread (newest - oldest sample time) of a row's values in ms, or None if unknown."""
    vals: list[float] = []
    if times is None:
        return None
    for t in times:
        if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(float(t)):
            vals.append(float(t))
    if not vals:
        return None
    return max(vals) - min(vals)


def missing_row_id_issue() -> Issue:
    return issue("plots.err.missing_row_id")


def bad_alignment_issue() -> Issue:
    return issue("plots.err.bad_alignment")
