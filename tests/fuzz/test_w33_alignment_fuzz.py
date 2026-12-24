"""ES 11.2 Alignment properties (8 explicit bullets), duplicates, chunking and derived fuzz."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right

from hypothesis import given, strategies as st

from protobench.application.alignment import (
    AlignmentConfig,
    IncrementalAligner,
    Sample,
    align,
)

TIME_METHODS = ("linear", "hold", "nearest")
ALL_METHODS = ("rows", "linear", "hold", "nearest")

finite_float = st.floats(
    min_value=-1e5, max_value=1e5, allow_nan=False, allow_infinity=False, allow_subnormal=False
)


def _series_strategy(
    max_len: int = 24, duplicates: bool = True
) -> st.SearchStrategy[tuple[Sample, ...]]:
    @st.composite
    def draw_samples(draw: st.DrawFn) -> tuple[Sample, ...]:
        size = draw(st.integers(min_value=0, max_value=max_len))
        if duplicates:
            ts = draw(
                st.lists(
                    st.integers(min_value=-50, max_value=80).map(float),
                    min_size=size,
                    max_size=size,
                )
            )
        else:
            ts = draw(
                st.lists(
                    st.integers(min_value=-50, max_value=150).map(float),
                    unique=True,
                    min_size=size,
                    max_size=size,
                )
            )
        vs = draw(st.lists(finite_float, min_size=size, max_size=size))
        t_sorted = sorted(ts)
        return tuple(Sample(t_sorted[i], vs[i]) for i in range(size))

    return draw_samples()


def _unique_series(max_len: int = 24) -> st.SearchStrategy[tuple[Sample, ...]]:
    @st.composite
    def draw_u(draw: st.DrawFn) -> tuple[Sample, ...]:
        size = draw(st.integers(min_value=1, max_value=max_len))
        ts = sorted(
            draw(
                st.lists(
                    st.integers(min_value=-1000, max_value=1000),
                    unique=True,
                    min_size=size,
                    max_size=size,
                )
            )
        )
        vals = draw(
            st.lists(st.integers(min_value=-10000, max_value=10000), min_size=size, max_size=size)
        )
        return tuple(Sample(float(t), float(v)) for t, v in zip(ts, vals, strict=True))

    return draw_u()


def _row_series(max_len: int = 20) -> st.SearchStrategy[tuple[Sample, ...]]:
    @st.composite
    def draw_r(draw: st.DrawFn) -> tuple[Sample, ...]:
        ids = draw(
            st.lists(st.integers(min_value=1, max_value=10_000), unique=True, max_size=max_len)
        )
        out: list[Sample] = []
        for rid in ids:
            t = float(draw(st.integers(min_value=-5000, max_value=5000)))
            v = draw(st.integers(min_value=-1000, max_value=1000)) / 4.0
            out.append(Sample(t, v, rid))
        return tuple(out)

    return draw_r()


# --- ES 11.2 Alignment bullet 1 ---


@given(
    _series_strategy(),
    _series_strategy(),
    st.sampled_from(TIME_METHODS),
    st.floats(min_value=0.0, max_value=200.0, allow_nan=False),
)
def test_es_11_2_b1_linear_between_and_hold_nearest_existing(
    xs: tuple[Sample, ...], base: tuple[Sample, ...], method: str, max_gap: float
) -> None:
    res = align(xs, base, method, max_gap_ms=max_gap)
    ts = sorted(s.t for s in xs)
    vals_by_t: dict[float, list[float]] = {}
    for s in xs:
        vals_by_t.setdefault(s.t, []).append(s.value)
    x_values = {s.value for s in xs}
    for p in res.points:
        assert math.isfinite(p.x) and math.isfinite(p.y)
        if method == "linear":
            pos_r = bisect_right(ts, p.u)
            if pos_r > 0 and ts[pos_r - 1] == p.u:
                assert p.x in vals_by_t[p.u]
            else:
                i = bisect_left(ts, p.u) - 1
                assert 0 <= i and i + 1 < len(ts)
                group_vals = vals_by_t[ts[i]] + vals_by_t[ts[i + 1]]
                lo = min(group_vals)
                hi = max(group_vals)
                assert lo - 1e-9 <= p.x <= hi + 1e-9
        else:
            assert p.x in x_values


# --- ES 11.2 Alignment bullet 2 ---


@given(_unique_series(), st.sampled_from(ALL_METHODS))
def test_es_11_2_b2_self_alignment_returns_input_unchanged(
    series: tuple[Sample, ...], method: str
) -> None:
    with_rows = tuple(Sample(s.t, s.value, idx + 1) for idx, s in enumerate(series))
    res = align(with_rows, with_rows, method, max_gap_ms=1e9)
    assert res.dropped_count == 0
    assert res.xs == tuple(s.value for s in with_rows)
    assert res.ys == tuple(s.value for s in with_rows)
    assert len(res.points) == len(with_rows)


# --- ES 11.2 Alignment bullet 3 ---


@given(
    _series_strategy(),
    _series_strategy(),
    st.sampled_from(ALL_METHODS),
    st.floats(min_value=0.0, max_value=300.0, allow_nan=False),
    st.integers(min_value=-1_000_000, max_value=1_000_000),
)
def test_es_11_2_b3_shifting_all_times_by_constant_changes_no_output_value(
    xs: tuple[Sample, ...], base: tuple[Sample, ...], method: str, max_gap: float, shift: int
) -> None:
    if method == "rows":
        x2 = tuple(Sample(s.t, s.value, i + 1) for i, s in enumerate(xs))
        b2 = tuple(Sample(s.t, s.value, i + 1) for i, s in enumerate(base))
        res0 = align(x2, b2, method, max_gap_ms=max_gap)
        sh = float(shift)
        res1 = align(
            [Sample(s.t + sh, s.value, s.row_id) for s in x2],
            [Sample(s.t + sh, s.value, s.row_id) for s in b2],
            method,
            max_gap_ms=max_gap,
        )
    else:
        sh = float(shift)
        res0 = align(xs, base, method, max_gap_ms=max_gap)
        res1 = align(
            [Sample(s.t + sh, s.value) for s in xs],
            [Sample(s.t + sh, s.value) for s in base],
            method,
            max_gap_ms=max_gap,
        )
    assert res1.xs == res0.xs
    assert res1.ys == res0.ys
    assert res1.dropped_count == res0.dropped_count


# --- ES 11.2 Alignment bullet 4 ---


@given(
    _series_strategy(),
    _series_strategy(),
    st.sampled_from(ALL_METHODS),
    st.floats(min_value=0.0, max_value=200.0, allow_nan=False),
    st.data(),
)
def test_es_11_2_b4_incremental_any_chunking_and_interleaving_equals_batch(
    xs: tuple[Sample, ...],
    base: tuple[Sample, ...],
    method: str,
    max_gap: float,
    data: st.DataObject,
) -> None:
    if method == "rows":
        xs = tuple(Sample(s.t, s.value, (i % 7) + 1) for i, s in enumerate(xs))
        base = tuple(Sample(s.t, s.value, (i % 7) + 1) for i, s in enumerate(base))
    cfg = AlignmentConfig(
        method=method, max_gap_ms=max_gap, max_row_skew_ms=15.0, same_record_step=method == "rows"
    )
    batch = align(xs, base, cfg)
    inc = IncrementalAligner(cfg)
    # Streaming via deterministic random draws from data.
    xi = yi = 0
    while xi < len(xs) or yi < len(base):
        choice = data.draw(st.sampled_from(("x", "y", "both")))
        xc: list[Sample] = []
        yc: list[Sample] = []
        if choice in ("x", "both") and xi < len(xs):
            w = data.draw(st.integers(min_value=1, max_value=5))
            xc = list(xs[xi : xi + w])
            xi += w
        if choice in ("y", "both") and yi < len(base):
            w = data.draw(st.integers(min_value=1, max_value=5))
            yc = list(base[yi : yi + w])
            yi += w
        inc.push(x=xc, y=yc)
        assert inc.output_count <= inc.base_received
        assert inc.output_count + inc.dropped_count <= inc.base_received
    inc.finalize()
    assert inc.points == batch.points
    assert inc.drop_reasons == batch.drop_reasons
    assert inc.result == batch


# --- ES 11.2 Alignment bullet 5 ---


@given(
    _series_strategy(),
    _series_strategy(),
    st.sampled_from(ALL_METHODS + ("auto",)),
    st.floats(min_value=0.0, max_value=100.0, allow_nan=False),
)
def test_es_11_2_b5_output_never_exceeds_base_and_output_plus_dropped_equals_base(
    xs: tuple[Sample, ...], base: tuple[Sample, ...], method: str, max_gap: float
) -> None:
    if method == "rows":
        xs = tuple(Sample(s.t, s.value, idx) for idx, s in enumerate(xs))
        base = tuple(Sample(s.t, s.value, idx) for idx, s in enumerate(base))
    cfg = AlignmentConfig(method=method, max_gap_ms=max_gap)
    res = align(xs, base, cfg)
    assert len(res.points) <= len(base)
    assert len(res.points) + res.dropped_count == len(base)
    assert res.dropped_count == len(res.drop_reasons)
    assert res.dropped == res.dropped_count
    assert len(res.output) == len(res.points)


# --- ES 11.2 Alignment bullet 6 ---


@given(
    _series_strategy(),
    _series_strategy(),
    st.sampled_from(TIME_METHODS),
    st.floats(min_value=0.0, max_value=150.0, allow_nan=False),
)
def test_es_11_2_b6_no_point_across_gap_above_max_and_none_outside_x_range(
    xs: tuple[Sample, ...], base: tuple[Sample, ...], method: str, max_gap: float
) -> None:
    res = align(xs, base, method, max_gap_ms=max_gap)
    finite_ts = sorted({s.t for s in xs})
    for p in res.points:
        assert finite_ts[0] <= p.u <= finite_ts[-1]
        if method == "linear":
            pos_r = bisect_right(finite_ts, p.u)
            exact = pos_r > 0 and finite_ts[pos_r - 1] == p.u
            if not exact:
                i = bisect_left(finite_ts, p.u) - 1
                assert 0 <= i and i + 1 < len(finite_ts)
                assert finite_ts[i] <= p.u <= finite_ts[i + 1]
                assert finite_ts[i + 1] - finite_ts[i] <= max_gap + 1e-9
        elif method == "hold":
            i = bisect_right(finite_ts, p.u) - 1
            assert i >= 0 and p.u - finite_ts[i] <= max_gap + 1e-9
        else:
            nearest_d = min(abs(t - p.u) for t in finite_ts)
            assert nearest_d <= max_gap + 1e-9


# --- ES 11.2 Alignment bullet 7 ---


@given(
    st.lists(st.integers(min_value=-1000, max_value=1000), unique=True, min_size=2, max_size=20),
    st.integers(min_value=-50, max_value=50),
    st.floats(min_value=-20.0, max_value=20.0, allow_nan=False, allow_infinity=False),
    st.data(),
)
def test_es_11_2_b7_constant_x_all_methods_agree_and_linear_in_time_exact(
    t_ints: list[int], c_int: int, slope: float, data: st.DataObject
) -> None:
    ts = sorted(float(t) for t in t_ints)
    c = float(c_int)
    x_const = tuple(Sample(t, c, i + 1) for i, t in enumerate(ts))
    base_ts = [ts[0], ts[-1]] + [
        ts[0]
        + (ts[-1] - ts[0]) * data.draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False))
        for _ in range(5)
    ]
    base_const = tuple(
        Sample(u, float(data.draw(st.integers(min_value=-100, max_value=100))), i + 1)
        for i, u in enumerate(base_ts)
    )
    time_outputs = [align(x_const, base_const, m, max_gap_ms=1e12) for m in TIME_METHODS]
    for out in time_outputs:
        assert out.dropped_count == 0
        assert out.xs == time_outputs[0].xs
        assert all(abs(x - c) <= 1e-9 for x in out.xs)
    base_for_rows = tuple(
        Sample(s.t, s.value, s.row_id)
        for s in base_const[:2]
        if s.row_id in {r.row_id for r in x_const}
    )
    row_out = align(x_const, base_for_rows, "rows", max_gap_ms=1e12)
    assert row_out.dropped_count == 0 and all(abs(x - c) <= 1e-9 for x in row_out.xs)
    x_lin = tuple(Sample(t, slope * t + 3.0) for t in ts)
    base_lin = tuple(Sample(u, 0.0) for u in base_ts[:-1])
    lin = align(x_lin, base_lin, "linear", max_gap_ms=1e12)
    for p in lin.points:
        assert math.isclose(p.x, slope * p.u + 3.0, rel_tol=1e-9, abs_tol=1e-7)


# --- ES 11.2 Alignment bullet 8 ---


@given(_row_series(), _row_series(), st.data())
def test_es_11_2_b8_rows_uses_no_timestamp_permuting_times_changes_no_values(
    xs: tuple[Sample, ...], base: tuple[Sample, ...], data: st.DataObject
) -> None:
    # Only compare rows that exist on both sides when base row ids may not be in xs:
    # align handles missing rows by dropping; permuting timestamps never changes that.
    x_times = [s.t for s in xs]
    b_times = [s.t for s in base]
    perm_x_t = list(data.draw(st.permutations(x_times))) if x_times else []
    perm_b_t = list(data.draw(st.permutations(b_times))) if b_times else []
    xs_perm = tuple(Sample(perm_x_t[i], s.value, s.row_id) for i, s in enumerate(xs))
    base_perm = tuple(Sample(perm_b_t[i], s.value, s.row_id) for i, s in enumerate(base))
    r0 = align(xs, base, "rows", max_row_skew_ms=5.0)
    r1 = align(xs_perm, base_perm, "rows", max_row_skew_ms=5.0)
    assert r0.xy == r1.xy
    assert tuple(p.row_id for p in r0.points) == tuple(p.row_id for p in r1.points)
    assert r0.dropped_count == r1.dropped_count


def test_w33_duplicate_timestamps_constant_x_agree() -> None:
    ts = [0.0, 0.0, 0.0]
    base_u = [0.0, 0.0]
    xs = tuple(Sample(t, 7.5) for t in ts)
    base = tuple(Sample(u, 1.0) for u in base_u)
    results = [align(xs, base, m, max_gap_ms=10.0) for m in TIME_METHODS]
    for r in results:
        assert all(math.isfinite(p.x) for p in r.points)
        assert len(r.points) + r.dropped_count == len(base)
    assert results[0].xs == results[1].xs == results[2].xs
