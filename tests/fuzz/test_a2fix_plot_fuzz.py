"""Pure Python fuzz properties for A2 plotfix (no Qt imports allowed in this file)."""

from __future__ import annotations

import html
from html.parser import HTMLParser
import math
import random
from collections import deque
from dataclasses import replace
from typing import Any
from unittest import mock

from hypothesis import example, given, strategies as st

from protobench_ui.application import alignment as align_mod
from protobench.application.alignment import IncrementalAligner, align
from protobench.application.plot_series import LivePlotAlignment, escape_plot_markup
from protobench.domain.plot_settings import CurveSettings, DerivedSeriesSpec, PlotSettings

FRAGMENTS = [
    "<font color='#ff0000'>QZLEG7</font>",
    '<span style="color:red">PAYLOAD</span>',
    "<b>",
    "</b>",
    "<img src=x onerror='alert(1)'>",
    "&lt;",
    "&#60;",
    "&amp;",
    '"',
    "'",
    "<",
    ">",
    "\\",
    "text",
    " ",
    "Δ",
    "\n",
]


def _markup_strategy() -> st.SearchStrategy[str]:
    printable = st.text(alphabet="abcXYZ019 _-", max_size=12)
    return st.lists(st.sampled_from(FRAGMENTS) | printable, max_size=20).map("".join)


class _SpanProbe(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, list[tuple[str, str | None]]]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, attrs))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, attrs))

    def handle_data(self, data: str) -> None:
        self.text.append(data)


@example("<font color='#ff0000'>QZLEG7</font>")
@example('<span style="color:red">PAYLOAD</span>')
@example("&lt;font color='red'&gt;&amp;")
@given(_markup_strategy())
def test_escape_plot_markup_never_injects_tags_and_preserves_text(s: str) -> None:
    escaped = escape_plot_markup(s)
    assert html.unescape(escaped) == s
    probe = _SpanProbe()
    probe.feed(f"<span style='color: #202020'>{escaped}</span>")
    probe.close()
    assert "".join(probe.text) == s
    assert len(probe.tags) == 1 and probe.tags[0][0] == "span"
    assert [name for name, _val in probe.tags[0][1]] == ["style"]


def _live_xy(max_points: int, method: str = "linear") -> PlotSettings:
    return PlotSettings(
        title_text="t",
        x_mode="series",
        x_series="sx",
        x_source="r1",
        alignment_method=method,
        max_gap_ms=40.0,
        max_points=max_points,
        curves=(CurveSettings(id="c0", field="vy0", source="r1"),),
    )


@example(method="linear", max_gap_ms=50.0, x_offsets=[0, 0, 1, 5], y_offsets=[-10, 0, 1], chunk=3)
@example(method="hold", max_gap_ms=10.0, x_offsets=[0, 2, 2, 10], y_offsets=[0, 1, 5], chunk=1)
@example(method="nearest", max_gap_ms=100.0, x_offsets=[0, 5, 10], y_offsets=[-5, 5, 20], chunk=7)
@given(
    method=st.sampled_from(("linear", "hold", "nearest")),
    max_gap_ms=st.sampled_from((5.0, 50.0, 500.0)),
    x_offsets=st.lists(st.integers(min_value=0, max_value=7), min_size=1, max_size=40),
    y_offsets=st.lists(st.integers(min_value=-15, max_value=15), min_size=1, max_size=40),
    chunk=st.integers(min_value=1, max_value=12),
)
def test_incremental_aligner_random_chunking_equals_batch(
    method: str, max_gap_ms: float, x_offsets: list[int], y_offsets: list[int], chunk: int
) -> None:
    x_t = sorted(sum(x_offsets[: i + 1], 0) for i in range(len(x_offsets)))
    y_t = sorted(max(0, sum(y_offsets[: i + 1], 0)) for i in range(len(y_offsets)))
    xs = [(float(t), float(i % 13) - 6.0) for i, t in enumerate(x_t)]
    ys = [(float(t), float(i % 11) * 1.5) for i, t in enumerate(y_t)]
    inc = IncrementalAligner(method, max_gap_ms=max_gap_ms)
    rng = random.Random(len(xs) * 1009 + len(ys) * 97 + int(max_gap_ms))
    qx: deque[list[tuple[float, float]]] = deque(
        xs[i : i + chunk] for i in range(0, len(xs), chunk)
    )
    qy: deque[list[tuple[float, float]]] = deque(
        ys[i : i + chunk] for i in range(0, len(ys), chunk)
    )
    while qx or qy:
        if qx and (not qy or rng.random() < 0.5):
            inc.push(x=qx.popleft())
        else:
            inc.push(y=qy.popleft())
        assert inc.output_count <= inc.base_received
        assert inc.output_count + inc.dropped_count <= inc.base_received
    inc.finalize()
    batch = align(xs, ys, method=method, max_gap_ms=max_gap_ms)
    assert inc.points == batch.points
    assert inc.drop_reasons == batch.drop_reasons
    assert inc.dropped_count == batch.dropped_count
    assert inc.result.points == batch.points


@example(max_points=100, n_points=1300, max_gap_ms=20.0, look_text="<font color='red'>x</font>")
@example(max_points=100, n_points=101, max_gap_ms=5.0, look_text="<span style='color:red'>p</span>")
@given(
    max_points=st.integers(min_value=100, max_value=400),
    n_points=st.integers(min_value=120, max_value=1600),
    max_gap_ms=st.sampled_from((5.0, 20.0, 200.0)),
    look_text=_markup_strategy(),
)
def test_live_alignment_ring_cap_and_settings_oracle(
    max_points: int, n_points: int, max_gap_ms: float, look_text: str
) -> None:
    s = _live_xy(max_points)
    live = LivePlotAlignment(s)
    rng = random.Random(n_points + max_points)
    i = 0
    while i < n_points:
        b = min(n_points - i, rng.randint(1, 60))
        xs = [(float(i + k) * 0.7, 1.0) for k in range(b)]
        ys = [(float(i + k) * 0.7 + 0.1, float(i + k)) for k in range(b)]
        live.push(x={("r1", "sx"): xs}, y={("r1", "vy0"): ys})
        cap_pts = live.points("c0")
        assert len(cap_pts[0]) == len(cap_pts[1]) <= max_points
        i += b

    xs_before, ys_before = live.points("c0")
    aligner_before = live._aligners["c0"]
    look = replace(s, title_text=look_text, show_skew_markers=not s.show_skew_markers)
    live.update_settings(look)
    assert live.points("c0") == (xs_before, ys_before)
    assert live.points("c0")[0] is xs_before
    assert live._aligners["c0"] is aligner_before

    new_gap = max_gap_ms
    new_settings = replace(look, max_gap_ms=new_gap)
    live.update_settings(new_settings)
    ref = LivePlotAlignment(new_settings)
    ref.push(x=live._raw_x, y=live._raw_y)
    assert live.points("c0") == ref.points("c0")
    assert live.dropped_count("c0") == ref.dropped_count("c0")

    live.finalize()
    rx, ry = live.points("c0")
    assert len(rx) == len(ry) <= max_points


@given(st.integers(min_value=200, max_value=1500))
def test_live_single_sample_push_does_not_rescan_history(n: int) -> None:
    s = _live_xy(max_points=50_000)
    live = LivePlotAlignment(s)
    calls = 0
    orig = align_mod._point_for_time

    def counting(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return orig(*args, **kwargs)

    aligner = live._aligners["c0"]
    ts0, xv0 = aligner._time_arrays()
    with mock.patch.object(align_mod, "_point_for_time", counting):
        for i in range(n):
            live.push(
                x={("r1", "sx"): [(float(i), 1.0)]}, y={("r1", "vy0"): [(float(i - 10), 2.0)]}
            )
    ts1, xv1 = aligner._time_arrays()
    assert ts0 is ts1 and xv0 is xv1
    assert calls <= n + 2


@example(method="linear", cap=50, lag=150, n=800)
@example(method="hold", cap=30, lag=200, n=600)
@example(method="nearest", cap=100, lag=0, n=400)
@given(
    method=st.sampled_from(("linear", "hold", "nearest")),
    cap=st.integers(min_value=20, max_value=200),
    lag=st.integers(min_value=0, max_value=400),
    n=st.integers(min_value=150, max_value=2000),
)
def test_live_alignment_cross_arrival_horizon_matches_batch(
    method: str, cap: int, lag: int, n: int
) -> None:
    s = PlotSettings(
        x_mode="series",
        x_series="sx",
        alignment_method=method,
        max_gap_ms=25.0,
        max_points=cap,
        curves=(CurveSettings(id="c0", field="vy0"),),
    )
    live = LivePlotAlignment(s)
    rng = random.Random(n * 31 + cap * 7 + int(lag) + len(method))
    xs: list[tuple[float, float]] = []
    ys: list[tuple[float, float]] = []
    t = 0.0
    for i in range(n):
        t += rng.choice([0.0, 0.5, 2.0, 10.0, 40.0])
        xs.append((t, math.sin(i * 0.03) * 20.0))
    u = 0.0
    for i in range(n):
        u = max(u, xs[i][0] + rng.choice([-30.0, -5.0, 0.0, 1.0, 4.0]))
        ys.append((u, float(i)))
    ix = iy = 0
    while ix < n or iy < n:
        xt = min(n, max(ix, min(n, iy + lag) + rng.randint(0, 20)))
        xc = xs[ix:xt]
        ix = xt
        yc = ys[iy : min(n, iy + rng.randint(1, 40))]
        iy += len(yc)
        live.push(x={"sx": xc}, y={"vy0": yc})
    live.push(x={"sx": xs[ix:]}, y={})
    live.finalize()
    b = align(xs, ys, method=method, max_gap_ms=25.0)
    exp = [(p.x, p.y) for p in b.points][-cap:]
    gx, gy = live.points("c0")
    assert list(zip(gx, gy, strict=True)) == exp
    assert live.dropped_count("c0") == b.dropped_count


@example(max_points=50, n=700, lag=120)
@example(max_points=100, n=500, lag=0)
@given(
    max_points=st.integers(min_value=40, max_value=200),
    n=st.integers(min_value=200, max_value=1800),
    lag=st.integers(min_value=0, max_value=300),
)
def test_live_derived_ratio_compaction_matches_nocomp_ref(
    max_points: int, n: int, lag: int
) -> None:
    spec = DerivedSeriesSpec(
        id="ratio",
        expression="a / b",
        base="a",
        inputs=("a", "b"),
        method="linear",
        max_gap_ms=30.0,
    )
    s = PlotSettings(
        x_mode="series",
        x_series="sx",
        alignment_method="linear",
        max_gap_ms=30.0,
        max_points=max_points,
        curves=(CurveSettings(id="cd", field="ratio"),),
        derived_series=(spec,),
    )
    live = LivePlotAlignment(s)
    ref = LivePlotAlignment(s)
    ref._align_window = 10**9
    a_pts = [(float(i * 2), float(i + 3)) for i in range(n)]
    b_pts = [(float(i * 2) + 0.5, 2.0) for i in range(n)]
    x_pts = [(float(i * 2), 1.0 + i * 0.01) for i in range(n)]
    ix = ia = 0
    rng = random.Random(n + lag + max_points)
    while ix < n or ia < n:
        xt = min(n, max(ix, ia + lag))
        xc = x_pts[ix:xt]
        ix = xt
        k = rng.randint(1, 25)
        ac = a_pts[ia : ia + k]
        bc = b_pts[ia : ia + k]
        ia += len(ac)
        live.push(x={"sx": xc}, y={"a": ac, "b": bc})
        ref.push(x={"sx": xc}, y={"a": ac, "b": bc})
    live.finalize()
    ref.finalize()
    assert live.points("cd") == ref.points("cd")
    assert live.dropped_count("cd") == ref.dropped_count("cd")
