"""Unit tests for W33 derived series, settings backward compatibility and role series."""

from __future__ import annotations

import json

import pytest

from protobench.application.derived_series import DerivedSeriesConfig, compute_derived_series
from protobench.application.plot_series import role_series_from_document
from protobench.domain.alignment import Sample
from protobench.domain.model.experiment import ExperimentDocument, Role, Series, SeriesSource
from protobench.domain.plot_settings import (
    CurveSettings,
    DerivedSeriesSpec,
    PlotSettings,
    PlotSettingsError,
    merge_overrides,
    parse_plot_settings,
)

NEW_ROOT_KEYS = {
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
}


def test_derived_series_expr_domain_and_metadata() -> None:
    cfg = DerivedSeriesConfig(
        id="abs",
        expression="od = -log10(a / b)",
        title="Absorbance",
        unit="AU",
        role="photometer",
        role_title="Photometer",
        source="run42",
        base="a",
        method="linear",
        max_gap_ms=1000.0,
    )
    inputs = {
        "a": [(0.0, 0.1), (100.0, 0.5), (200.0, -0.2), (300.0, 0.2)],
        "b": [(0.0, 1.0), (100.0, 1.0), (200.0, 1.0), (300.0, -1.0)],
    }
    res = compute_derived_series(cfg, inputs)
    # idx 2 negative ratio -> log10 domain error; idx 3 negative ratio -> domain error.
    assert len(res.samples) == 2
    assert res.dropped_count == 2 and res.eval_dropped_count == 2
    assert res.alignment_dropped_count == 0
    assert len(res.samples) + res.dropped_count == res.base_count
    assert res.samples[0].value == pytest.approx(1.0)
    assert res.samples[1].value == pytest.approx(0.301029995664, rel=1e-6)
    assert all(s.value == s.value and abs(s.value) < 1e300 for s in res.samples)
    assert res.title == "Absorbance" and res.unit == "AU" and res.role == "photometer"
    assert res.source == "run42" and res.series_id == "abs"


def test_derived_series_budget_bad_expr_alignment_drops_and_never_eval() -> None:
    base = [(0.0, 2.0), (100.0, 3.0), (200.0, 4.0)]
    other = [(0.0, 10.0), (5000.0, 20.0)]
    tight = DerivedSeriesConfig(
        id="d1", expression="a / b", base="a", method="hold", max_gap_ms=50.0
    )
    res = compute_derived_series(tight, {"a": base, "b": other})
    # Only u=0 has b within 50 ms under hold; u=100 and u=200 drop on input alignment.
    assert len(res.samples) == 1 and res.samples[0].value == pytest.approx(0.2)
    assert res.alignment_dropped_count == 2 and res.dropped_count == 2

    tiny_budget = DerivedSeriesConfig(
        id="d2", expression="sqrt(a) * sqrt(b) + a * b + log10(a)", base="a", max_steps=3
    )
    res_b = compute_derived_series(tiny_budget, {"a": [(0.0, 4.0)], "b": [(0.0, 9.0)]})
    assert res_b.samples == () and res_b.eval_dropped_count == 1

    bad_expr = DerivedSeriesConfig(id="d3", expression="a +", base="a")
    res_e = compute_derived_series(bad_expr, {"a": [(0.0, 1.0)]})
    assert res_e.issues and res_e.samples == () and res_e.dropped_count == 1

    nonfinite = DerivedSeriesConfig(id="d4", expression="a * b", base="a")
    res_nf = compute_derived_series(nonfinite, {"a": [(0.0, 1e308)], "b": [(0.0, 1e308)]})
    assert res_nf.samples == () and res_nf.dropped_count == 1

    missing_base = DerivedSeriesConfig(id="d5", expression="a + 1", base="absent")
    res_mb = compute_derived_series(missing_base, {"a": [(0.0, 1.0)]})
    assert res_mb.issues and res_mb.samples == ()


def test_derived_alignment_uses_rows_when_configured() -> None:
    cfg = DerivedSeriesConfig(id="r", expression="t + a", base="a", method="rows")
    xs = [Sample(5000.0, 30.0, 2), Sample(100.0, 10.0, 1)]
    ys = [Sample(10.0, 1.0, 1), Sample(20.0, 2.0, 2)]
    res = compute_derived_series(cfg, {"t": xs, "a": ys})
    assert [s.value for s in res.samples] == [11.0, 32.0]


def test_old_w32_settings_dict_loads_and_roundtrips_stably() -> None:
    modern = PlotSettings(
        name="w33",
        alignment_method="linear",
        max_gap_ms=300.0,
        max_row_skew_ms=25.0,
        nominal_period_x_ms=100.0,
        nominal_period_y_ms=120.0,
        show_skew_markers=True,
        show_dropped_count=True,
        same_record_step=False,
        role="thermostat",
        overlay_run_ids=("r1", "r2"),
        derived_series=(
            DerivedSeriesSpec(
                id="ratio",
                expression="a / b",
                title="Ratio",
                unit="1",
                role="r",
                base="a",
                method="hold",
                max_gap_ms=50.0,
            ),
        ),
        curves=(CurveSettings(id="c1", field="A", source="run1", title="A"),),
    )
    full = modern.to_dict()
    assert json.loads(json.dumps(full)) == full
    assert PlotSettings.from_dict(full) == modern
    assert PlotSettings.from_dict(PlotSettings.from_dict(full).to_dict()).to_dict() == full

    old = json.loads(json.dumps(full))
    for k in NEW_ROOT_KEYS:
        del old[k]
    for c in old["curves"]:
        del c["source"]
    loaded = PlotSettings.from_dict(old)
    assert loaded.alignment_method == "auto" and loaded.max_gap_ms is None
    assert loaded.max_row_skew_ms is None and loaded.derived_series == ()
    assert loaded.curves[0].source == ""
    assert PlotSettings.from_dict(loaded.to_dict()) == loaded

    merged = merge_overrides(
        loaded,
        {
            "alignment_method": "nearest",
            "max_gap_ms": 42.0,
            "curves": [{"id": "c1", "source": "run2"}],
        },
    )
    assert merged.ok, merged.issues
    assert merged.settings.alignment_method == "nearest" and merged.settings.max_gap_ms == 42.0
    assert merged.settings.curves[0].source == "run2"

    bad = loaded.to_dict()
    bad["alignment_method"] = "spline"
    parsed = parse_plot_settings(bad)
    assert not parsed.ok and any(i.code == "plots.err.bad_choice" for i in parsed.issues)
    with pytest.raises(PlotSettingsError):
        PlotSettings.from_dict(bad)


def test_role_series_from_document() -> None:
    doc = ExperimentDocument(
        id="d",
        name="D",
        app_version="0.1.0.0",
        roles=(Role(id="th", title="Thermostat"), Role(id="ph", title="Photometer")),
        series=(
            Series(id="t", title="Temp", source=SeriesSource("th", "read_t", "t")),
            Series(id="a", title="Abs", source=SeriesSource("ph", "measure", "a")),
        ),
    )
    roles, series_map = role_series_from_document(doc)
    assert roles == (("th", "Thermostat"), ("ph", "Photometer"))
    assert series_map == {"th": (("t", "Temp"),), "ph": (("a", "Abs"),)}
