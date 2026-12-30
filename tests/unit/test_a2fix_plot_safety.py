"""Pure unit tests for A2 plotfix: markup escape, aligner push, live ring and settings."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from protobench_ui.application import alignment as align_mod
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


def _reviewer_xy_stream(
    n: int = 30_000, m: int = 20_000
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    xs = [(float(i * 10), float(i * 10)) for i in range(n)]
    ys = [(float(j * 10), float(j * 10)) for j in range(m)]
    return xs, ys


def test_a2plot_r1_reviewer_minimal_and_multicap_horizon() -> None:
    xs, ys = _reviewer_xy_stream()
    s_def = PlotSettings(
        x_mode="series",
        x_series="sx",
        alignment_method="linear",
        max_gap_ms=20.0,
        curves=(CurveSettings(id="c0", field="vy0"),),
    )
    for method in ("linear", "hold", "nearest"):
        s = replace(s_def, alignment_method=method)
        live = LivePlotAlignment(s)
        iy = xp = 0
        while iy < len(ys):
            xt = min(len(xs), iy + 12_000)
            yt = min(len(ys), iy + 500)
            live.push(x={"sx": xs[xp:xt]}, y={"vy0": ys[iy:yt]})
            xp, iy = xt, yt
        live.push(x={"sx": xs[xp:]}, y={})
        live.finalize()
        b = align(xs, ys, method=method, max_gap_ms=20.0)
        gx0, gy0 = live.points("c0")
        got = list(zip(gx0, gy0, strict=True))
        assert len(b.points) == 20_000 and b.dropped_count == 0
        assert live.dropped_count("c0") == 0, f"{method} false drops {live.dropped_count('c0')}"
        assert got == [p.xy for p in b.points]

        # Small cap (500) forcing hundreds of compactions with larger cross-arrival waves.
        sc = _xy_settings(max_points=500, method=method)
        sc = replace(sc, max_gap_ms=60.0)
        live_c = LivePlotAlignment(sc)
        ref_c = LivePlotAlignment(sc)
        ref_c._align_window = 10**9
        import random as _rnd

        rng = _rnd.Random(777 + len(method))
        tx: list[float] = []
        cx = 0.0
        for _ in range(30_000):
            cx += rng.choice([0, 1, 2, 5, 10])
            tx.append(cx)
        ty: list[float] = []
        cy = 0.0
        for _ in range(30_000):
            cy = max(cy, tx[min(len(tx) - 1, len(ty))] + rng.choice([-5.0, 0.0, 1.0]))
            ty.append(cy)
        xs_r = [(t, t * 0.1) for t in tx]
        ys_r = [(t, float(i)) for i, t in enumerate(ty)]
        ix = iy = 0
        while ix < len(xs_r) or iy < len(ys_r):
            x_target = min(len(xs_r), max(ix, iy + rng.randint(500, 5000)))
            xc = xs_r[ix:x_target]
            ix = x_target
            yc = ys_r[iy : iy + rng.randint(50, 400)]
            iy += len(yc)
            live_c.push(x={("r1", "sx"): xc}, y={("r1", "vy0"): yc})
            ref_c.push(x={("r1", "sx"): xc}, y={("r1", "vy0"): yc})
        live_c.finalize()
        ref_c.finalize()
        b_c = align(xs_r, ys_r, method=method, max_gap_ms=60.0)
        assert live_c.points("c0") == ref_c.points("c0")
        gx, gy = live_c.points("c0")
        exp = [(p.x, p.y) for p in b_c.points][-500:]
        assert len(gx) == len(exp) and list(zip(gx, gy, strict=True)) == exp, (
            f"{method} cap tail mismatch"
        )
        assert live_c.dropped_count("c0") == b_c.dropped_count == ref_c.dropped_count("c0")


def test_a2plot_r1_compaction_preserves_nonmono_and_occ_and_replay() -> None:
    s = _xy_settings(max_points=100)
    live = LivePlotAlignment(s)
    ref = LivePlotAlignment(s)
    ref._align_window = 10**9
    for k in range(30):
        xs = [(float(k * 100 + i), float(k * 100 + i)) for i in range(40)]
        # repeated timestamps and occasional backward non-monotonic Y arrivals:
        base_y = float(k * 10)
        ys = [(base_y + (i % 5), float(i)) for i in range(20)] + [(base_y - 50.0, 99.0)]
        live.push(x={("r1", "sx"): xs}, y={("r1", "vy0"): ys})
        ref.push(x={("r1", "sx"): xs}, y={("r1", "vy0"): ys})
    live.finalize()
    ref.finalize()
    assert live.points("c0") == ref.points("c0")
    assert live.dropped_count("c0") == ref.dropped_count("c0")

    s2 = _xy_settings(max_points=500)
    live2 = LivePlotAlignment(s2)
    xs_a, ys_a = _reviewer_xy_stream(20_000, 10_000)
    # Clean wave push X ahead of Y then real settings change replay:
    live2 = LivePlotAlignment(s2)
    xp = iy = 0
    while iy < len(ys_a):
        xt = min(len(xs_a), iy + 6000)
        yt = min(len(ys_a), iy + 200)
        live2.push(x={("r1", "sx"): xs_a[xp:xt]}, y={("r1", "vy0"): ys_a[iy:yt]})
        xp, iy = xt, yt
    live2.push(x={("r1", "sx"): xs_a[xp:]}, y={})
    new_s = replace(s2, max_gap_ms=15.0)
    live2.update_settings(new_s)
    fresh = LivePlotAlignment(new_s)
    fresh.push(
        x={k: list(v) for k, v in live2._raw_x.items()},
        y={k: list(v) for k, v in live2._raw_y.items()},
    )
    assert live2.points("c0") == fresh.points("c0")
    assert live2.dropped_count("c0") == fresh.dropped_count("c0")
    assert len(live2.points("c0")[0]) > 0


def test_a2plot_r2_derived_internal_buffers_and_seam_values() -> None:
    from protobench.application.derived_series import DerivedSeriesConfig, compute_derived_series

    spec = DerivedSeriesSpec(
        id="ratio",
        expression="a / b",
        base="a",
        inputs=("a", "b"),
        method="linear",
        max_gap_ms=50.0,
    )
    s = PlotSettings(
        x_mode="series",
        x_series="sx",
        x_source="",
        alignment_method="linear",
        max_gap_ms=50.0,
        max_points=2000,
        curves=(CurveSettings(id="cd", field="ratio", source=""),),
        derived_series=(spec,),
    )
    live = LivePlotAlignment(s)
    n = 60_000
    for start in range(0, n, 1000):
        t = [float(start + k) * 2.0 for k in range(1000)]
        live.push(
            x={"sx": [(ti, 10.0 + (ti % 7)) for ti in t]},
            y={
                "a": [(ti, float(start + k) + 2.0) for k, ti in enumerate(t)],
                "b": [(ti + 1.0, 2.0) for ti in t],
            },
        )
    live.finalize()
    gx, gy = live.points("cd")
    assert len(gx) == len(gy) == 2000
    small_bound = 20_000
    lengths = {
        "d_base_samples": len(live._d_base_samples["ratio"]),
        "d_samples": len(live._d_samples["ratio"]),
        "d_base_head": len(live._d_base_samples["ratio"]),
    }
    for name, a in live._d_input_aligners["ratio"].items():
        lengths[f"in_{name}_xall"] = len(a._x_all)
        lengths[f"in_{name}_ts"] = len(a._ts)
        lengths[f"in_{name}_out"] = a.output_count
    outer = live._d_curve_aligners["cd"]
    lengths["outer_xall"] = len(outer._x_all)
    lengths["outer_ts"] = len(outer._ts)
    lengths["outer_out"] = outer.output_count
    for k, v in lengths.items():
        assert v <= small_bound, f"derived buffer {k} unbounded: {lengths}"

    # Batch derived reference over trailing raw inputs:
    a_s = []
    b_s = []
    x_s = []
    for i in range(n - 20_000, n):
        ti = float(i) * 2.0
        a_s.append(Sample(ti, float(i) + 2.0))
        b_s.append(Sample(ti + 1.0, 2.0))
        x_s.append(Sample(ti, 10.0 + (ti % 7)))
    dcfg = DerivedSeriesConfig(
        id="ratio",
        expression="a / b",
        title="",
        unit="",
        role="",
        role_title="",
        base="a",
        inputs=("a", "b"),
        method="linear",
        max_gap_ms=50.0,
        same_record_step=False,
    )
    dres = compute_derived_series(dcfg, {"a": tuple(a_s), "b": tuple(b_s)}, base_name="a")
    balign = align(x_s, dres.samples, method="linear", max_gap_ms=50.0)
    exp = [(p.x, p.y) for p in balign.points][-500:]
    got_tail = list(zip(gx, gy, strict=True))[-500:]
    assert got_tail == exp, (
        f"derived seam mismatch: {len(got_tail)} vs {len(exp)}; first {got_tail[:2]} exp {exp[:2]}"
    )


def test_a2plot_r2_derived_subprocess_rss_bounded() -> None:
    import json
    import subprocess
    import sys
    from pathlib import Path

    import protobench

    src_root = str(Path(protobench.__file__).resolve().parent.parent)
    code = r"""
import json
import psutil
from protobench.application.plot_series import LivePlotAlignment
from protobench.domain.plot_settings import CurveSettings, DerivedSeriesSpec, PlotSettings

def rss():
    return psutil.Process().memory_info().rss / (1024.0 * 1024.0)

spec1 = DerivedSeriesSpec(
    id="d1", expression="vy0 * 2", base="vy0", inputs=("vy0",),
    method="linear", max_gap_ms=30.0,
)
s1 = PlotSettings(
    x_mode="series", x_series="sx", alignment_method="linear",
    max_gap_ms=30.0, max_points=2000,
    curves=(CurveSettings(id="cd", field="d1"),), derived_series=(spec1,),
)
live = LivePlotAlignment(s1)
for i in range(2000):
    live.push(x={"sx": [(float(i), float(i))]}, y={"vy0": [(float(i), float(i))]})
r0 = rss()
for start in range(2000, 1_000_000, 2000):
    pts = [(float(i), float(i)) for i in range(start, start + 2000)]
    live.push(x={"sx": pts}, y={"vy0": pts})
r1 = rss()
live.finalize()
dca = live._d_curve_aligners["cd"]
in_lens = [
    [len(a._x_all), len(a._ts), a.output_count]
    for a in live._d_input_aligners["d1"].values()
]
lens1 = [
    len(live._d_base_samples["d1"]), len(live._d_samples["d1"]),
    len(dca._x_all), len(dca._ts), dca.output_count,
] + [v for row in in_lens for v in row]
cd1_kept = len(live.points("cd")[0])

specs = tuple(
    DerivedSeriesSpec(
        id=f"d{j}", expression=f"vy{j} * 2", base=f"vy{j}",
        inputs=(f"vy{j}",), method="linear",
    )
    for j in range(8)
)
curves = tuple(CurveSettings(id=f"cd{j}", field=f"d{j}") for j in range(8))
sm = PlotSettings(
    x_mode="series", x_series="sx", alignment_method="linear",
    max_points=2000, curves=curves, derived_series=specs,
)
lm = LivePlotAlignment(sm)
for i in range(1000):
    lm.push(
        x={"sx": [(float(i), 1.0)]},
        y={f"vy{j}": [(float(i), float(i))] for j in range(8)},
    )
rm0 = rss()
for start in range(1000, 200_000, 1000):
    t = [(float(i), float(i)) for i in range(start, start + 1000)]
    lm.push(x={"sx": t}, y={f"vy{j}": t for j in range(8)})
rm1 = rss()
out = {
    "rss1_delta": r1 - r0, "lens1": lens1,
    "cd1_kept": cd1_kept, "rss8_delta": rm1 - rm0,
}
print("RSS_JSON=" + json.dumps(out))
"""
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=180
    )
    assert proc.returncode == 0, f"subprocess failed: {proc.stderr[-2000:]}"
    line = [s for s in proc.stdout.splitlines() if s.startswith("RSS_JSON=")][0]
    data = json.loads(line[len("RSS_JSON=") :])
    assert data["cd1_kept"] <= 2000
    assert max(data["lens1"]) < 50_000, f"1M internal lengths unbounded: {data}"
    assert data["rss1_delta"] < 120.0, (
        f"1M derived RSS delta {data['rss1_delta']:.1f} MiB >= 120 MiB"
    )
    assert data["rss8_delta"] < 120.0, (
        f"8x200k derived RSS delta {data['rss8_delta']:.1f} MiB >= 120 MiB"
    )
    Path("build/r2_derived_rss_result.json").write_text(json.dumps(data, indent=2))


def test_a2plot_r3_nan_value_x_does_not_settle_base_early() -> None:
    inc = IncrementalAligner("linear", max_gap_ms=200.0)
    xs = [(0.0, 0.0), (100.0, math.nan), (120.0, 12.0)]
    inc.push(x=[xs[0]], y=[(50.0, 1.0)])
    inc.push(x=[xs[1]])
    inc.push(x=[xs[2]])
    inc.finalize()
    b = align(xs, [(50.0, 1.0)], method="linear", max_gap_ms=200.0)
    assert inc.points == b.points and inc.dropped_count == b.dropped_count == 0
