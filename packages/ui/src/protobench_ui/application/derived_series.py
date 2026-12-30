"""Derived series computed on read from aligned series values (ES 5.5, ES 6.1 lines 567-569).

Uses only the W21 safe expression engine (``parse`` / ``evaluate`` with explicit
``Budget`` and ``Limits``); never Python ``eval``. Inputs other than the base series
are aligned to the base series by ES 5.5 with the derived series' own method and
``max_gap_ms`` settings. Domain errors (such as ``log10`` of a non-positive value),
budget exhaustion, non-numeric and non-finite results are skipped and counted in
``eval_dropped_count``; base samples missing an aligned input are counted in
``alignment_dropped_count``. A plot never crashes on a derived series.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
from typing import Any

from protobench_ui.application.alignment import AlignmentConfigError
from protobench_ui.application.alignment import align as align_series
from protobench_ui.application.alignment import as_sample
from protobench_ui.domain.alignment import AlignmentConfig, Sample
from protobench_frames.expr import (
    CONSTANTS,
    Budget,
    Environment,
    ExprError,
    Expression,
    FixedClock,
    Limits,
    Mode,
    evaluate,
)
from protobench_frames.expr.nodes import Name, Node, children
from protobench_frames.expr import parse as parse_expr
from protobench_ui.domain.plot_sources import parse_series_expression
from protobench_core.validation import Issue, issue

DEFAULT_DERIVED_MAX_STEPS = 2_000
DEFAULT_DERIVED_MAX_CHARS = 1_000


@dataclass(frozen=True, slots=True)
class DerivedSeriesConfig:
    id: str
    expression: str
    title: str = ""
    unit: str = ""
    role: str = ""
    role_title: str = ""
    source: str = ""
    base: str = ""
    inputs: tuple[str, ...] = ()
    method: str = "auto"
    max_gap_ms: float | None = None
    same_record_step: bool = False
    scale: float = 1.0
    offset: float = 0.0
    max_steps: int = DEFAULT_DERIVED_MAX_STEPS


@dataclass(frozen=True, slots=True)
class DerivedSeriesResult:
    series_id: str
    title: str
    unit: str
    role: str
    role_title: str
    source: str
    samples: tuple[Sample, ...]
    dropped_count: int
    alignment_dropped_count: int
    eval_dropped_count: int
    base_count: int
    issues: tuple[Issue, ...] = ()

    @property
    def points(self) -> tuple[tuple[float, float], ...]:
        """Output ``(t_ms, value)`` points (base timestamps in milliseconds)."""
        return tuple((s.t, s.value) for s in self.samples)

    @property
    def points_s(self) -> tuple[tuple[float, float], ...]:
        """Output ``(t_seconds, value)`` points."""
        return tuple((s.t / 1000.0, s.value) for s in self.samples)

    @property
    def values(self) -> tuple[float, ...]:
        return tuple(s.value for s in self.samples)


def _safe_limits(max_steps: int) -> Limits | None:
    try:
        steps = max(1, min(int(max_steps), 1_000_000))
        return Limits(max_steps=steps)
    except (TypeError, ValueError, OverflowError):
        return None


def _input_map(inputs: Mapping[str, Iterable[object]]) -> dict[str, tuple[Sample, ...]]:
    out: dict[str, tuple[Sample, ...]] = {}
    for key, vals in inputs.items():
        out[str(key)] = tuple(as_sample(v) for v in vals)
    return out


def expression_identifiers(expression: str) -> tuple[str, ...]:
    """Ordered unique AST ``Name`` identifiers of a series expression (excl. constants)."""
    body, errs = parse_series_expression(expression)
    if errs:
        return ()
    try:
        compiled = parse_expr(body)
    except ExprError:
        return ()
    names: list[str] = []
    stack: list[Node] = [compiled.root]
    while stack:
        node = stack.pop()
        if isinstance(node, Name) and node.name not in CONSTANTS and node.name not in names:
            names.append(node.name)
        stack.extend(reversed(children(node)))
    return tuple(names)


def derived_input_names(config: DerivedSeriesConfig, base_key: str) -> tuple[str, ...]:
    """Referenced non-base input names: explicit ``config.inputs`` or AST identifiers."""
    names = config.inputs if config.inputs else expression_identifiers(config.expression)
    out: list[str] = []
    for n in names:
        if n == base_key or n in out or n == "base":
            continue
        out.append(n)
    return tuple(out)


def compile_derived_expr(config: DerivedSeriesConfig) -> tuple[Expression, Limits] | None:
    """Compile a derived expression with budget limits, or None if invalid/too large."""
    body, expr_issues = parse_series_expression(config.expression)
    limits = _safe_limits(config.max_steps)
    if expr_issues or limits is None or len(body) > DEFAULT_DERIVED_MAX_CHARS:
        return None
    try:
        return parse_expr(body), limits
    except ExprError:
        return None


def eval_derived_one(
    config: DerivedSeriesConfig,
    compiled: Expression,
    limits: Limits,
    scope: dict[str, int | float],
    t_ms: float,
) -> float | None:
    """Evaluate one scope sample with budget and finite/scale checks (never raises)."""
    return _eval_one(compiled, scope, limits, t_ms, config)


def _aligned_other_inputs(
    config: DerivedSeriesConfig,
    data: Mapping[str, tuple[Sample, ...]],
    base_key: str,
    base_samples: tuple[Sample, ...],
) -> tuple[dict[str, dict[int, float]], int, tuple[Issue, ...]]:
    other_names = derived_input_names(config, base_key)
    for name in other_names:
        if name not in data:
            return {}, len(base_samples), (issue("plots.err.derived_input", series=name),)
    out: dict[str, dict[int, float]] = {}
    missing_dropped: set[int] = set()
    for name in other_names:
        try:
            res = align_series(
                data[name],
                base_samples,
                AlignmentConfig(
                    method=config.method,
                    max_gap_ms=config.max_gap_ms,
                    same_record_step=config.same_record_step,
                ),
            )
        except AlignmentConfigError as exc:
            all_idx = set(range(len(base_samples)))
            return {}, len(all_idx), exc.issues
        by_base = {p.base_index: p.x for p in res.points}
        out[name] = by_base
        missing_dropped.update(idx for idx in range(len(base_samples)) if idx not in by_base)
    return out, len(missing_dropped), ()


def compute_derived_series(
    config: DerivedSeriesConfig,
    inputs: Mapping[str, Iterable[object]],
    *,
    base_name: str | None = None,
) -> DerivedSeriesResult:
    """Evaluate ``config.expression`` over base and aligned inputs with budgets."""
    data = _input_map(inputs)
    base_key = (base_name if base_name is not None else config.base) or next(iter(data), "")
    base_samples = data.get(base_key, ())
    title = config.title or config.id
    common: dict[str, Any] = {
        "series_id": config.id,
        "title": title,
        "unit": config.unit,
        "role": config.role,
        "role_title": config.role_title,
        "source": config.source,
        "base_count": len(base_samples),
    }
    if base_key not in data:
        return DerivedSeriesResult(
            **common,
            samples=(),
            dropped_count=0,
            alignment_dropped_count=0,
            eval_dropped_count=0,
            issues=(issue("plots.err.derived_base", series=base_key),),
        )
    compiled_pair = compile_derived_expr(config)
    if compiled_pair is None:
        expr_issues = parse_series_expression(config.expression)[1]
        dropped = len(base_samples)
        return DerivedSeriesResult(
            **common,
            samples=(),
            dropped_count=dropped,
            alignment_dropped_count=0,
            eval_dropped_count=dropped,
            issues=tuple(expr_issues) or (issue("plots.err.derived_expr"),),
        )
    compiled, limits = compiled_pair
    aligned_map, align_dropped_count, align_issues = _aligned_other_inputs(
        config, data, base_key, base_samples
    )
    other_names = tuple(aligned_map.keys())
    if align_issues:
        return DerivedSeriesResult(
            **common,
            samples=(),
            dropped_count=len(base_samples),
            alignment_dropped_count=len(base_samples),
            eval_dropped_count=0,
            issues=align_issues,
        )
    produced: list[Sample] = []
    eval_dropped = 0
    for idx, base_s in enumerate(base_samples):
        if any(idx not in aligned_map[n] for n in other_names):
            continue
        scope: dict[str, int | float] = {n: aligned_map[n][idx] for n in other_names}
        scope[base_key] = base_s.value
        scope.setdefault("base", base_s.value)
        val = _eval_one(compiled, scope, limits, base_s.t, config)
        if val is None:
            eval_dropped += 1
        else:
            produced.append(Sample(t=base_s.t, value=val, row_id=base_s.row_id))
    total_dropped = len(base_samples) - len(produced)
    return DerivedSeriesResult(
        **common,
        samples=tuple(produced),
        dropped_count=total_dropped,
        alignment_dropped_count=align_dropped_count,
        eval_dropped_count=eval_dropped,
        issues=(),
    )


def _eval_one(
    compiled: Any,
    scope: dict[str, int | float],
    limits: Limits,
    t_ms: float,
    config: DerivedSeriesConfig,
) -> float | None:
    try:
        clock_ms = int(round(t_ms)) if math.isfinite(t_ms) else 0
        env = Environment(
            mode=Mode.PREVIEW,
            clock=FixedClock(ms=clock_ms),
            limits=limits,
        )
        result = evaluate(compiled, scope, env, budget=Budget(limits.max_steps))
        if isinstance(result, bool) or not isinstance(result, (int, float)):
            return None
        value = float(result) * config.scale + config.offset
        return value if math.isfinite(value) else None
    except (ExprError, ArithmeticError, ValueError, OverflowError, RecursionError):
        return None
