"""Derived series domain/budget safety and W33 settings round-trip fuzz (ES 5.5, 6.1)."""

from __future__ import annotations

import json
import math

from hypothesis import given, strategies as st

from protobench.application.derived_series import DerivedSeriesConfig, compute_derived_series
from protobench.domain.plot_settings import CurveSettings, DerivedSeriesSpec, PlotSettings

finite_float = st.floats(
    min_value=-1e5, max_value=1e5, allow_nan=False, allow_infinity=False, allow_subnormal=False
)

# --- Derived series domain/budget safety and settings round-trip fuzz ---

DERIVED_EXPRS = ("-log10(a / b)", "sqrt(a)", "log10(a)", "a / b", "a * b + b", "1 / (a - b)")


@given(
    st.lists(finite_float, min_size=1, max_size=25),
    st.lists(finite_float, min_size=1, max_size=25),
    st.sampled_from(DERIVED_EXPRS),
    st.sampled_from(("linear", "hold", "nearest")),
    st.integers(min_value=1, max_value=2000),
)
def test_w33_derived_series_domain_budget_safety_never_nonfinite(
    a_vals: list[float], b_vals: list[float], expr: str, method: str, max_steps: int
) -> None:
    inputs = {
        "a": [(i * 10.0, v) for i, v in enumerate(a_vals)],
        "b": [(i * 10.0, v) for i, v in enumerate(b_vals)],
    }
    cfg = DerivedSeriesConfig(
        id="d", expression=expr, base="a", method=method, max_gap_ms=25.0, max_steps=max_steps
    )
    res = compute_derived_series(cfg, inputs)
    assert len(res.samples) + res.dropped_count == len(a_vals)
    assert res.base_count == len(a_vals)
    assert res.dropped_count == res.alignment_dropped_count + res.eval_dropped_count
    for s in res.samples:
        assert math.isfinite(s.value)


@given(
    method=st.sampled_from(("auto", "rows", "linear", "hold", "nearest")),
    gap=st.one_of(
        st.none(), st.floats(min_value=0.0, max_value=1e6, allow_nan=False, allow_infinity=False)
    ),
    skew=st.one_of(
        st.none(), st.floats(min_value=0.0, max_value=1e5, allow_nan=False, allow_infinity=False)
    ),
    x_mode=st.sampled_from(("time", "absolute", "series")),
    same_rec=st.booleans(),
    src=st.text(alphabet=st.characters(min_codepoint=65, max_codepoint=90), max_size=12),
)
def test_w33_plot_settings_roundtrip_fuzz(
    method: str, gap: float | None, skew: float | None, x_mode: str, same_rec: bool, src: str
) -> None:
    s = PlotSettings(
        alignment_method=method,
        max_gap_ms=gap,
        max_row_skew_ms=skew,
        x_mode=x_mode,
        x_series="T" if x_mode == "series" else "",
        same_record_step=same_rec,
        derived_series=(
            DerivedSeriesSpec(id="d1", expression="a + 1", method=method, max_gap_ms=gap),
        ),
        curves=(CurveSettings(id="c1", field="A", source=src),),
    )
    as_json = json.loads(json.dumps(s.to_dict()))
    loaded = PlotSettings.from_dict(as_json)
    assert loaded == s
    assert loaded.to_dict() == s.to_dict()
    # Simulate an old W32 dict missing all new W33 keys.
    old = dict(as_json)
    for k in (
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
    ):
        old.pop(k, None)
    for c in old["curves"]:
        c.pop("source", None)
    old_loaded = PlotSettings.from_dict(old)
    assert old_loaded.alignment_method == "auto"
    assert PlotSettings.from_dict(old_loaded.to_dict()) == old_loaded
