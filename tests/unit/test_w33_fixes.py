"""W33 review fix unit regressions (R2, R4, R6, R7)."""

from __future__ import annotations

import math
from dataclasses import replace
from collections.abc import Hashable, Iterable

import pytest

from protobench.application.alignment import IncrementalAligner, align
from protobench.application.derived_series import (
    DerivedSeriesConfig,
    compute_derived_series,
    expression_identifiers,
)
from protobench.application.plot_series import (
    LivePlotAlignment,
    compute_plot_alignment,
    plot_settings_from_document,
    role_series_from_document,
)
from protobench.domain.alignment import Sample
from protobench.domain.model.experiment import (
    Alignment as DocAlignment,
    AlignmentMethod as DocMethod,
    ExperimentDocument,
    PlotBinding,
    PlotAxis,
    PlotCurve,
    Role,
    Series,
    SeriesSource,
)
from protobench.domain.plot_settings import (
    CurveSettings,
    DerivedSeriesSpec,
    PlotSettings,
)


def test_r2_derived_ignores_unrelated_gappy_curve() -> None:
    settings = PlotSettings(
        x_mode="series",
        x_series="T",
        alignment_method="linear",
        max_gap_ms=1000.0,
        derived_series=(
            DerivedSeriesSpec(
                id="ratio",
                expression="A / B",
                base="A",
                method="linear",
                max_gap_ms=1000.0,
            ),
        ),
        curves=(
            CurveSettings(id="c_ratio", field="ratio"),
            CurveSettings(id="c_a", field="A"),
            CurveSettings(id="c_b", field="B"),
            CurveSettings(id="c_c", field="C"),
        ),
    )
    data: dict[Hashable, Iterable[object]] = {
        "T": [(0.0, 20.0), (100.0, 30.0), (200.0, 40.0)],
        "A": [(0.0, 10.0), (100.0, 20.0), (200.0, 30.0)],
        "B": [(0.0, 2.0), (100.0, 4.0), (200.0, 5.0)],
        "C": [(0.0, 7.0)],
    }
    view = compute_plot_alignment(settings, data)
    rc = view.curves["c_ratio"]
    assert rc.ys == pytest.approx((5.0, 5.0, 6.0))
    assert len(rc.xs) == 3 and len(rc.ys) == 3
    assert rc.dropped_count == 0
    assert view.curves["c_a"].dropped_count == 0
    assert view.curves["c_b"].dropped_count == 0


def test_r2_derived_ast_inputs_and_explicit_inputs_missing_issue() -> None:
    assert expression_identifiers("od = -log10(a / b) + pi + base") == (
        "a",
        "b",
        "base",
    )
    cfg = DerivedSeriesConfig(id="d", expression="a + b * 0", base="a")
    res = compute_derived_series(
        cfg,
        {
            "a": [(0.0, 1.0), (100.0, 2.0)],
            "b": [(0.0, 10.0), (100.0, 20.0)],
            "c": [(0.0, 100.0)],
        },
    )
    assert [s.value for s in res.samples] == [1.0, 2.0]
    assert res.dropped_count == 0

    explicit_missing = DerivedSeriesConfig(
        id="dm", expression="a / b", base="a", inputs=("a", "b", "typo_series")
    )
    r_missing = compute_derived_series(explicit_missing, {"a": [(0.0, 2.0)], "b": [(0.0, 2.0)]})
    assert r_missing.samples == ()
    assert r_missing.dropped_count == 1
    assert r_missing.issues and r_missing.issues[0].code == "plots.err.derived_input"

    # AST-only inputs ("base" alias does not demand a series named base in data).
    alias_cfg = DerivedSeriesConfig(id="da", expression="base * 2", base="a")
    r_alias = compute_derived_series(alias_cfg, {"a": [(0.0, 3.0)], "unrelated": [(0.0, 1.0)]})
    assert [s.value for s in r_alias.samples] == [6.0]


def test_r2_derived_spec_inputs_serialization_backward_compatible() -> None:
    sp = DerivedSeriesSpec(
        id="r",
        expression="A / B",
        base="A",
        inputs=("A", "B"),
        same_record_step=True,
    )
    d = sp.to_dict()
    loaded = PlotSettings.from_dict(PlotSettings(derived_series=(sp,)).to_dict()).derived_series[0]
    assert loaded == sp
    old_d = dict(d)
    del old_d["inputs"]
    del old_d["same_record_step"]
    s_old = PlotSettings(derived_series=(sp,)).to_dict()
    s_old["derived_series"] = [old_d]
    loaded_old = PlotSettings.from_dict(s_old).derived_series[0]
    assert loaded_old.inputs == ()
    assert loaded_old.same_record_step is False


@pytest.mark.parametrize("method", ["linear", "hold", "nearest"])
def test_r4_self_alignment_identity_with_duplicate_values(method: str) -> None:
    xs = [
        Sample(0.0, 10.0),
        Sample(10.0, 20.0),
        Sample(10.0, 21.0),
        Sample(20.0, 30.0),
    ]
    res = align(xs, xs, method, max_gap_ms=1000.0)
    assert res.dropped_count == 0
    assert res.xs == (10.0, 20.0, 21.0, 30.0)
    assert res.ys == (10.0, 20.0, 21.0, 30.0)
    inc = IncrementalAligner(method, max_gap_ms=1000.0)
    inc.push(x=[xs[0], xs[1]], y=[xs[0]])
    inc.push(x=[xs[2], xs[3]], y=[xs[1], xs[2], xs[3]])
    inc.finalize()
    assert inc.result == res


def test_r4_non_knot_and_non_duplicate_linear_unchanged() -> None:
    xs = [(0.0, 0.0), (10.0, 10.0), (20.0, 40.0)]
    res = align(xs, [(5.0, 0.0), (0.0, 0.0), (20.0, 0.0)], "linear", max_gap_ms=100.0)
    assert res.xs == (5.0, 0.0, 40.0)


def test_r6_nan_and_nonmonotonic_base_do_not_stall_live_output() -> None:
    inc = IncrementalAligner("linear", max_gap_ms=100.0)
    nan = float("nan")
    inc.push(x=[(0.0, 0.0), (10.0, 10.0), (20.0, 20.0)], y=[(nan, 5.0), (5.0, 1.0)])
    assert inc.dropped_count == 1
    assert inc.output_count == 1
    assert inc.held_back_count == 0
    assert [p.y for p in inc.points] == [1.0]
    assert [p.x for p in inc.points] == [5.0]
    inc.push(y=[(5.0, 99.0), (12.0, 2.0)])  # 5.0 after max base 5.0? equal is ok
    inc.push(y=[(3.0, 77.0), (15.0, 3.0)])  # 3.0 < 12.0 non-monotonic -> rejected immediately
    assert inc.dropped_count == 2
    assert inc.held_back_count == 0
    inc.finalize()
    # Incremental ingest rejects (3.0, 77.0) as non-monotonic; compare batch on accepted stream.
    accepted_base = [(nan, 5.0), (5.0, 1.0), (5.0, 99.0), (12.0, 2.0), (15.0, 3.0)]
    batch = align(
        [(0.0, 0.0), (10.0, 10.0), (20.0, 20.0)],
        accepted_base,
        "linear",
        max_gap_ms=100.0,
    )
    assert [(p.u, p.x, p.y) for p in inc.result.points] == [(p.u, p.x, p.y) for p in batch.points]
    assert inc.drop_reasons[0] == batch.drop_reasons[0]
    assert inc.dropped_count == batch.dropped_count + 1
    assert inc.result.base_count == 6
    assert inc.output_count + inc.dropped_count == 6

    # Non-finite X timestamps never advance max_x_t nor block emission.
    inc2 = IncrementalAligner("linear", max_gap_ms=100.0)
    inc2.push(x=[(nan, 1.0), (math.inf, 2.0), (0.0, 0.0), (10.0, 10.0)], y=[(5.0, 1.0)])
    assert len(inc2.points) == 1 and inc2.points[0].x == 5.0


def test_r7_auto_resolves_rows_from_row_ids_and_doc_helpers() -> None:
    x_rows = [Sample(100.0, 20.0, 1), Sample(200.0, 30.0, 2), Sample(300.0, 40.0, 3)]
    y_rows = [Sample(150.0, 0.5, 1), Sample(250.0, 0.6, 2), Sample(350.0, 0.7, 3)]
    s_auto = PlotSettings(
        x_mode="series",
        x_series="T",
        alignment_method="auto",
        curves=(CurveSettings(id="c", field="A"),),
    )
    v = compute_plot_alignment(s_auto, {"T": x_rows, "A": y_rows})
    # Auto with shared row ids -> rows join by row_id (not linear interpolation at 150 ms).
    assert v.curves["c"].xs == (20.0, 30.0, 40.0)
    assert v.curves["c"].ys == (0.5, 0.6, 0.7)
    assert v.curves["c"].dropped_count == 0

    doc = ExperimentDocument(
        id="d",
        name="Doc",
        roles=(Role(id="th", title="Thermostat"), Role(id="ph", title="Photometer")),
        series=(
            Series(id="T", title="Temp", source=SeriesSource("th", "read_t", "T")),
            Series(id="A", title="Abs", source=SeriesSource("ph", "measure", "A")),
            Series(id="twice", title="Double T", expression="T * 2"),
        ),
        alignment=DocAlignment(method=DocMethod.HOLD, max_gap_ms=250, max_row_skew_ms=15),
        plots=(
            PlotBinding(
                id="pb",
                x=PlotAxis(series="T"),
                y=(
                    PlotCurve(id="pa", series="A", axis="right"),
                    PlotCurve(id="pc", series="twice"),
                ),
            ),
        ),
    )
    roles, smap = role_series_from_document(doc)
    assert [r[0] for r in roles] == ["th", "ph"]
    all_sids = [sid for vals in smap.values() for sid, _t in vals]
    assert "twice" in all_sids

    ps = plot_settings_from_document(doc, doc.plots[0])
    assert ps.alignment_method == "hold"
    assert ps.max_gap_ms == pytest.approx(250.0)
    assert ps.max_row_skew_ms == pytest.approx(15.0)
    assert ps.x_mode == "series" and ps.x_series == "T"
    axes = {c.id: c.axis for c in ps.curves}
    assert axes.get("pa") == "right"
    assert any(spec.expression == "T * 2" for spec in ps.derived_series)


def test_r9_live_derived_rows_missing_row_id_no_raise_and_recovers() -> None:
    spec = DerivedSeriesSpec(
        id="ratio",
        expression="a / b",
        base="a",
        inputs=("a", "b"),
        method="rows",
    )
    settings = PlotSettings(
        curves=(CurveSettings(id="c1", field="ratio"),),
        derived_series=(spec,),
    )
    live = LivePlotAlignment(settings)
    live.push(
        x={},
        y={
            "a": [Sample(10.0, 2.0, row_id=None), Sample(20.0, 4.0, row_id=None)],
            "b": [Sample(10.0, 4.0, row_id=None), Sample(20.0, 8.0, row_id=None)],
        },
    )
    live.finalize()
    xs, ys = live.points("c1")
    assert xs == () and ys == ()
    assert live.dropped_count("c1") == 2
    assert "ratio" in live.derived_issues()
    assert live.derived_issues()["ratio"][0].code == "plots.err.missing_row_id"

    fixed = PlotSettings(
        curves=(CurveSettings(id="c1", field="ratio"),),
        derived_series=(replace(spec, method="hold"),),
    )
    live.update_settings(fixed)
    live.push(
        x={},
        y={
            "a": [Sample(10.0, 2.0, row_id=None), Sample(20.0, 4.0, row_id=None)],
            "b": [Sample(10.0, 4.0, row_id=None), Sample(20.0, 8.0, row_id=None)],
        },
    )
    live.finalize()
    assert live.derived_issues() == {}
    xs2, ys2 = live.points("c1")
    assert len(xs2) == 2 and ys2 == (0.5, 0.5)
