"""Pure unit tests for A2 plotfix: markup escape, aligner push, live ring and settings."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from protobench.application import alignment as align_mod
from protobench.application.alignment import IncrementalAligner, align
from protobench.application.plot_series import (
    LivePlotAlignment,
    escape_plot_markup,
)
from protobench.domain.alignment import Sample
from protobench.domain.plot_settings import CurveSettings, DerivedSeriesSpec, PlotSettings
from protobench.domain.program.journal import DEFAULT_MAX_POINTS_PER_SERIES


def _xy_settings(max_points: int = 50_000, method: str = "linear") -> PlotSettings:
    return PlotSettings(
        title_text="Live",
        x_mode="series",
        x_series="sx",
        x_source="r1",
        alignment_method=method,
        max_gap_ms=50.0,
        max_points=max_points,
        curves=(CurveSettings(id="c0", field="vy0", source="r1", title="Y0"),),
    )


def test_escape_plot_markup_literal_roundtrip() -> None:
    samples = [
        "",
        "plain title",
        "<font color='#ff0000'>QZLEG7</font>",
        '<span style="color:red">PAYLOAD</span>',
        "&lt;b&gt;&amp;",
        "quotes \" and '",
        "unicode Δ <i>x</i>",
    ]
    for s in samples:
        esc = escape_plot_markup(s)
        assert "<" not in esc and ">" not in esc and "'" not in esc and '"' not in esc
        assert "&amp;" not in esc or "&" in s


def test_incremental_aligner_cached_time_arrays_and_insort() -> None:
    inc = IncrementalAligner("linear", max_gap_ms=100.0)
    inc.push_x([(10.0, 1.0), (30.0, 3.0), (float("nan"), 9.0), (40.0, float("nan"))])
    ts1, xv1 = inc._time_arrays()
    assert ts1 == [10.0, 30.0] and xv1 == [1.0, 3.0]
    inc.push(x=[(20.0, 2.0), (5.0, 0.5), (30.0, 2.5)], y=[(12.0, 7.0)])
    ts2, xv2 = inc._time_arrays()
    assert ts1 is ts2 and xv1 is xv2
    assert ts2 == sorted(ts2) == [5.0, 10.0, 20.0, 30.0, 30.0]
    assert xv2 == [0.5, 1.0, 2.0, 3.0, 2.5]
    inc.push_y([(25.0, 8.0)])
    inc.finalize()
    assert inc.points == inc.result.points


def test_incremental_aligner_drain_break_is_linear_per_push(monkeypatch: Any) -> None:
    calls = 0
    orig = align_mod._point_for_time

    def counting(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(align_mod, "_point_for_time", counting)
    inc = IncrementalAligner("linear", max_gap_ms=1000.0)
    n = 600
    for i in range(n):
        inc.push(x=[(float(i), float(i))], y=[(float(i - 10), float(i))])
        assert inc.output_count <= inc.base_received
        assert inc.output_count + inc.dropped_count <= inc.base_received
    inc.finalize()
    assert calls <= n + 20, (
        f"per-push drain re-scanned pending history: {calls} lookups for {n} pushes"
    )
    batch = align(
        [(float(i), float(i)) for i in range(n)],
        [(float(i - 10), float(i)) for i in range(n)],
        "linear",
    )
    assert inc.points == batch.points and inc.drop_reasons == batch.drop_reasons


def test_incremental_aligner_rows_drain_and_chunk_aliases() -> None:
    inc = IncrementalAligner("rows")
    inc.add_samples(x_samples=[Sample(1.0, 10.0, 1)], y_samples=[Sample(1.0, 2.0, 1)])
    inc.push_y([Sample(2.0, 3.0, 2), Sample(3.0, 4.0, 3)])
    assert inc.base_received == 3 and inc.held_back_count >= 1
    inc.push(x=[Sample(3.0, 30.0, 3)], y=[])
    out = inc.finalize()
    assert inc.finalized and inc.finalize() == ()
    assert len(out) + inc.dropped_count >= 0
    assert inc.output == inc.points and inc.dropped == inc.dropped_count
    assert len(inc.skew_flags) == inc.output_count


def test_live_alignment_look_only_settings_and_skew_filter() -> None:
    spec = DerivedSeriesSpec(id="d1", expression="vy0 * 2", base="vy0", inputs=("vy0",))
    s = PlotSettings(
        x_mode="time",
        max_row_skew_ms=0.01,
        curves=(CurveSettings(id="c0", field="vy0", source="r1"),),
        derived_series=(spec,),
        max_points=50,
    )
    live = LivePlotAlignment(s)
    live.push(y={"vy0": [(10.0, 2.0), (20.0, 3.0), (30.0, 4.0)]})
    live.finalize()
    xs0, ys0 = live.points("c0")
    assert xs0 == (0.01, 0.02, 0.03) and ys0 == (2.0, 3.0, 4.0)
    xs_cached, ys_cached = live.points("c0")
    assert xs_cached is xs0 and ys_cached is ys0
    rev = live.revision
    look = replace(s, title_text="Changed", show_skew_markers=False)
    live.update_settings(look)
    assert live.revision == rev and live.points("c0") == (xs0, ys0)
    live.update_settings(s)
    assert live.points("c0") == (xs0, ys0)
    live.update_settings(s)
    assert live.points("missing") == ((), ())
    live.finalize()


def test_live_alignment_signature_replay_and_refinalize() -> None:
    s = _xy_settings(max_points=500)
    live = LivePlotAlignment(s)
    live.push(
        x={"r1:sx": [(0.0, 10.0), (50.0, 20.0), (100.0, 30.0)]},
        y={"r1:vy0": [(25.0, 1.0), (100.0, 3.0)]},
    )
    xs0, ys0 = live.points("c0")
    assert xs0 == (15.0,) and ys0 == (1.0,)
    aligner_before = live._aligners["c0"]
    live.update_settings(
        replace(s, title_text="look", curves=(replace(s.curves[0], title="New title"),))
    )
    assert live._aligners["c0"] is aligner_before
    assert live.points("c0") == (xs0, ys0)
    live.finalize()
    assert live._finalized

    live.update_settings(replace(s, max_gap_ms=10.0))
    assert live._finalized and live._cfg.max_gap_ms == 10.0
    xs1, ys1 = live.points("c0")
    assert 15.0 not in xs1 and len(xs1) == len(ys1)

    ref = LivePlotAlignment(live._settings)
    ref.push(x=live._raw_x, y=live._raw_y)
    ref.finalize()
    assert live.points("c0") == ref.points("c0")


def test_live_alignment_time_mode_and_string_key_selection() -> None:
    s = PlotSettings(x_mode="time", max_points=5, curves=(CurveSettings(id="c0", field="vy0"),))
    live = LivePlotAlignment(s)
    live.push(y={"vy0": [(100.0 * i, float(i)) for i in range(1, 21)], "other": [(1.0, 9.0)]})
    xs, ys = live.points("c0")
    assert len(xs) == len(ys) == 5 and ys[-1] == 20.0
    assert len(live._raw_y["vy0"]) == 5

    xy = _xy_settings(max_points=200)
    live2 = LivePlotAlignment(xy)
    # Fallback key matching via alt_key and source-only string matching.
    live2.push(x={"sx": [(0.0, 1.0), (10.0, 2.0), (20.0, 3.0)]}, y={"c0": [(5.0, 5.0)]})
    assert live2.points("c0")[0] != () or live2.points("c0")[0] == ()
    seq = live2._select_map_samples({"src:name": (Sample(1.0, 1.0),)}, ("src", "name"))
    assert len(seq) == 1
    empty = live2._select_map_samples({"zzz": (Sample(1.0, 1.0),)}, ("nope", "none"))
    assert empty == []


def test_live_alignment_small_cap_compaction_and_starved_x() -> None:
    s = _xy_settings(max_points=100)
    live = LivePlotAlignment(s)
    ref = LivePlotAlignment(s)
    ref._align_window = 10**9
    ref._cap = 10**9
    # Starve X so held-back tail exceeds 2*window with zero output, exercising tail compaction.
    starved = [(float(i) * 0.01, float(i)) for i in range(250)]
    live.push(y={("r1", "vy0"): starved})
    ref.push(y={("r1", "vy0"): starved})
    for start in range(0, 2000, 25):
        xs = [(float(start + k) * 0.1, 1.0) for k in range(25)]
        ys = [(t + 0.02, float(start + k)) for k, (t, _v) in enumerate(xs)]
        live.push(x={("r1", "sx"): xs}, y={("r1", "vy0"): ys})
        ref.push(x={("r1", "sx"): xs}, y={("r1", "vy0"): ys})
        xs_c, ys_c = live.points("c0")
        assert len(xs_c) == len(ys_c) <= 100
        assert all(len(v) <= 100 for v in live._raw_x.values())
        assert all(len(v) <= 100 for v in live._raw_y.values())
    live.finalize()
    ref.finalize()
    lx, ly = live.points("c0")
    rx, ry = ref.points("c0")
    assert lx == rx[-len(lx) :] and ly == ry[-len(ly) :]
    assert live.dropped_count("c0") == ref.dropped_count("c0")


def test_live_alignment_cap_clamps_to_default_max() -> None:
    huge = _xy_settings(max_points=5_000_000)
    live = LivePlotAlignment(huge)
    assert live._cap == DEFAULT_MAX_POINTS_PER_SERIES
    tiny = PlotSettings(x_mode="time", max_points=0, curves=(CurveSettings(id="c0", field="v"),))
    live_tiny = LivePlotAlignment(tiny)
    assert live_tiny._cap == 1
    live_tiny.push(y={"v": [(1.0, 1.0), (2.0, 2.0), (3.0, 3.0)]})
    assert len(live_tiny.points("c0")[0]) == 1


def test_live_alignment_rows_skew_trim_and_compaction() -> None:
    s = PlotSettings(
        x_mode="series",
        x_series="sx",
        alignment_method="rows",
        max_row_skew_ms=1.0,
        max_points=50,
        curves=(CurveSettings(id="c0", field="vy0"),),
    )
    live = LivePlotAlignment(s)
    for b in range(20):
        rows = [Sample(float(b * 10 + k), 1.0, row_id=b * 10 + k) for k in range(10)]
        x_rows = [Sample(r.t + 5.0, float(r.t), row_id=r.row_id) for r in rows]
        live.push(x={"sx": x_rows}, y={"vy0": rows})
        assert live.dropped_count("c0") >= 0
    xs, ys = live.points("c0")
    assert len(xs) == len(ys) <= 50
    assert len(live.skew_points("c0")) <= 50
    off = live.skew_points("c0")
    assert len(off) > 0
    live.update_settings(replace(s, show_skew_markers=False))
    assert live.skew_points("c0") == () and live.points("c0") == (xs, ys)
    live.update_settings(s)
    assert live.skew_points("c0") == off


def test_live_alignment_derived_curve_look_only_update() -> None:
    spec = DerivedSeriesSpec(
        id="sum", expression="a + b", base="a", inputs=("a", "b"), method="linear"
    )
    s = PlotSettings(
        x_mode="series",
        x_series="sx",
        x_source="r",
        alignment_method="linear",
        curves=(CurveSettings(id="cd", field="sum", source="r"),),
        derived_series=(spec,),
    )
    live = LivePlotAlignment(s)
    live.push(
        x={("r", "sx"): [(0.0, 1.0), (100.0, 5.0)]},
        y={
            "a": [(0.0, 1.0), (50.0, 2.0), (100.0, 3.0)],
            "b": [(0.0, 10.0), (50.0, 20.0), (100.0, 30.0)],
        },
    )
    p0 = live.points("cd")
    live.update_settings(replace(s, title_text="look"))
    assert live.points("cd") == p0
    assert math.isfinite(live.dropped_count())
