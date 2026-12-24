"""Unit tests for live field/expression series, bounded buffers and SeriesStore cursors."""

from __future__ import annotations

import math
from typing import Any, cast

from hypothesis import given
from hypothesis import strategies as st

from protobench.application.plot_series import PlotSeriesController
from protobench.application.series_store import SeriesStore
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.domain.plot_sources import parse_series_expression


def curve_tree(**overrides: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "a",
        "title": "A",
        "role_title": "",
        "legend_text": "",
        "source_kind": "expression",
        "field": "",
        "expression": "-log10(I / I0)",
        "scale": 1.0,
        "offset": 0.0,
        "axis": "left",
        "unit": "AU",
        "color": "",
        "color_slot": 0,
        "width": 1.6,
        "style": "solid",
        "marker": "none",
        "marker_size": 6.0,
        "visible": True,
        "smoothing": False,
        "end_label": True,
    }
    base.update(overrides)
    return base


def curve(cid: str = "a", **kw: object) -> CurveSettings:
    fields: dict[str, object] = {
        "id": cid,
        "title": "A",
        "source_kind": "expression",
        "field": "",
        "expression": "-log10(I / I0)",
        "unit": "AU",
    }
    fields.update(kw)
    from dataclasses import replace as dc_replace

    return cast("CurveSettings", dc_replace(cast("Any", CurveSettings()), **fields))


def test_parse_expression_assignment() -> None:
    rhs, issues = parse_series_expression("A = -log10(I / I0)")
    assert rhs == "-log10(I / I0)" and issues == ()
    assert parse_series_expression(" -log10(I / I0) ")[0] == "-log10(I / I0)"
    assert parse_series_expression("I") == ("I", ())
    assert parse_series_expression("1 + 1")[1] == ()
    assert parse_series_expression("A = ")[1] != ()
    assert parse_series_expression("A = log10(")[1] != ()
    assert parse_series_expression("log10(")[1] != ()
    assert parse_series_expression("A = x = 1")[1] != ()  # chained assignment not allowed
    assert parse_series_expression("")[1] != ()


def test_field_and_expression_series_live() -> None:
    c = PlotSeriesController(max_points=100)
    assert (
        c.add_series(curve("abs", source_kind="expression", expression="A = -log10(I / I0)")) == ()
    )
    assert (
        c.add_series(
            curve("field", source_kind="field", field="I", expression="", scale=2.0, offset=1.0)
        )
        == ()
    )
    added = c.ingest_fields(0.0, {"I": 0.1, "I0": 1.0})
    assert added == 2
    expected_a = -math.log10(0.1 / 1.0)
    assert abs(c.points("abs")[-1][1] - expected_a) < 1e-12
    assert c.points("field") == ((0.0, 1.2),)
    assert c.dropped_samples == 0


def test_log10_domain_and_nonfinite_never_crash() -> None:
    c = PlotSeriesController(max_points=10)
    c.add_series(curve("abs"))
    bad_inputs: list[tuple[float, dict[str, Any]]] = [
        (0.1, {"I": 0.0, "I0": 1.0}),
        (0.2, {"I": -0.5, "I0": 1.0}),
        (0.3, {"I": float("nan"), "I0": 1.0}),
        (0.4, {"I": 0.2, "I0": 0.0}),
        (0.5, {"I": "text", "I0": 1.0}),
        (0.6, {"I": True, "I0": 1.0}),
        (0.7, {"I0": 1.0}),
        (float("nan"), {"I": 0.2, "I0": 1.0}),
        (float("inf"), {"I": 0.2, "I0": 1.0}),
    ]
    for t, fields in bad_inputs:
        assert c.ingest_fields(t, fields) == 0
    assert c.points("abs") == () and c.dropped_samples == len(bad_inputs)
    assert c.ingest_fields(1.0, {"I": 0.1, "I0": 1.0}) == 1
    assert c.ingest_values("abs", [(1.0, 2.0), (0.5, 3.0), (1.5, 4.0)]) == 2
    assert c.per_series_stats("abs").out_of_order_dropped == 1
    assert c.per_series_stats("abs").count == 3
    assert c.ingest_values("abs", [(2.0, float("inf")), (2.0, float("nan"))]) == 0


def test_bounded_window_and_configure_preserves_buffer() -> None:
    c = PlotSeriesController(max_points=5)
    c.add_series(curve("v", source_kind="field", field="I", expression=""))
    c.ingest_values("v", [(float(i), float(i)) for i in range(12)])
    pts = c.points("v")
    assert len(pts) == 5 and pts[0] == (7.0, 7.0) and pts[-1] == (11.0, 11.0)
    assert c.per_series_stats("v").evicted_samples == 7
    model = PlotSettings.from_dict(
        {
            **PlotSettings(max_points=100).to_dict(),
            "curves": [curve_tree(id="v", source_kind="field", field="I", expression="")],
        }
    )
    assert c.configure_from_settings(model) == ()
    assert c.points("v") == pts
    model2 = PlotSettings(max_points=100)
    assert c.configure_from_settings(model2) == ()
    assert c.series_ids() == () and c.points("v") == ()


def test_invalid_series_specs_refused() -> None:
    c = PlotSeriesController()
    assert c.add_series(curve("e1", expression="log10(")) != ()
    assert c.add_series(curve("", field="x")) != ()
    assert c.add_series(curve("a" * 200, field="x")) != ()
    c.add_series(curve("ok", source_kind="field", field="I", expression=""))
    assert c.points("missing") == ()
    c.remove_series("ok")
    c.remove_series("ok")
    assert c.series_ids() == ()


def test_store_pull_cursor_never_duplicates() -> None:
    store = SeriesStore()
    for i in range(25):
        store.append(("run1", "I"), i * 1_000_000, float(i + 1))
    c = PlotSeriesController(max_points=100)
    c.add_series(curve("Iseries", source_kind="field", field="I", expression=""))
    total = 0
    for _ in range(3):
        total += c.pull_from_store(store, ("run1", "I"), "Iseries", limit=10).appended
    r4 = c.pull_from_store(store, ("run1", "I"), "Iseries", limit=10)
    assert total == 25 and r4.appended == 0
    assert [p[1] for p in c.points("Iseries")] == [float(i + 1) for i in range(25)]
    # Another series can pull the same store key with its own cursor.
    c.add_series(curve("second", source_kind="field", field="I", expression=""))
    second = c.pull_from_store(store, ("run1", "I"), "second", limit=100)
    assert second.appended == 25 and second.next_cursor == 25


def test_store_pull_expression_from_field() -> None:
    store = SeriesStore()
    for i in range(5):
        store.append(("run1", "I"), i * 1_000_000_000, 0.1)
    c = PlotSeriesController(max_points=100)
    c.add_series(curve("expr", expression="-log10(I)"))
    res = c.pull_from_store(store, ("run1", "I"), "expr", limit=100, field_name="I")
    assert res.appended == 5
    assert abs(c.points("expr")[0][1] - 1.0) < 1e-12


@given(
    st.lists(
        st.tuples(
            st.floats(min_value=-100, max_value=100, allow_nan=False, allow_infinity=False),
            st.floats(min_value=0.001, max_value=10, allow_nan=False, allow_infinity=False),
        ),
        min_size=0,
        max_size=100,
    )
)
def test_hypothesis_buffer_bounded_and_monotonic(samples: list[tuple[float, float]]) -> None:
    c = PlotSeriesController(max_points=32)
    c.add_series(curve("s", source_kind="field", field="I", expression=""))
    ordered = sorted(samples, key=lambda p: p[0])
    c.ingest_values("s", ordered)
    pts = c.points("s")
    assert len(pts) <= 32
    assert list(pts) == ordered[-32:]
    assert all(pts[i][0] <= pts[i + 1][0] for i in range(len(pts) - 1))


@given(st.floats(allow_nan=True, allow_infinity=True), st.text(max_size=40))
def test_hypothesis_hostile_inputs_never_raise(x: float, field: str) -> None:
    c = PlotSeriesController(max_points=16)
    expr = f"log10({field})" if field.isidentifier() else "-log10(I / I0)"
    c.add_series(curve("s", expression=expr))
    for _ in range(5):
        c.ingest_fields(x, {field: x, "I": x, "I0": abs(x) if math.isfinite(x) else 1.0})
        assert len(c.points("s")) <= 16
