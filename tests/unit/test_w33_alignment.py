"""Unit tests for W33 pure alignment engine (ES 5.5, ES 11.2, D12)."""

from __future__ import annotations

import pytest

from protobench.application.alignment import (
    AlignmentConfig,
    AlignmentConfigError,
    AlignmentMethod,
    IncrementalAligner,
    Sample,
    align,
    align_row_records,
    preflight_alignment,
    row_skew_from_row_record,
    samples_from_rows,
    samples_from_series_store,
)
from protobench.application.plot_series import alignment_config_from_settings
from protobench.application.series_store import SeriesStore
from protobench.domain.alignment import default_max_gap_ms, row_time_spread_ms
from protobench.domain.plot_settings import PlotSettings
from protobench.domain.program.journal import make_row_record


def test_linear_exact_boundaries_and_no_extrapolation() -> None:
    xs = [(0.0, 0.0), (1000.0, 10.0), (3000.0, 30.0)]
    base = [(u, float(u)) for u in (0.0, 500.0, 1000.0, 2000.0, 3000.0, 3001.0, -1.0)]
    res = align(xs, base, "linear", max_gap_ms=2000.0)
    assert res.method is AlignmentMethod.LINEAR
    assert res.xy == ((0.0, 0.0), (5.0, 500.0), (10.0, 1000.0), (20.0, 2000.0), (30.0, 3000.0))
    assert res.dropped_count == 2
    assert {r.value for r in res.drop_reasons} == {"outside_range"}
    assert len(res.points) + res.dropped_count == len(base)
    assert res.base_count == len(base)

    narrow = align(xs, [(2000.0, 1.0)], "linear", max_gap_ms=1500.0)
    assert narrow.points == ()
    assert narrow.dropped_count == 1
    assert narrow.drop_reasons[0].value == "gap_exceeded"


def test_hold_and_nearest_needs_and_ties() -> None:
    xs = [(0.0, 10.0), (100.0, 20.0), (200.0, 30.0)]
    # Tie at u=150 between t=100 and t=200: earlier index (t=100, x=20).
    near_tie = align(xs, [(150.0, 0.0)], "nearest", max_gap_ms=50.0)
    assert near_tie.xs == (20.0,)
    # Exact tie distance 60 > max_gap 50 drops.
    too_far = align(xs, [(150.0, 0.0)], "nearest", max_gap_ms=49.0)
    assert too_far.dropped_count == 1 and too_far.points == ()
    # Hold picks last t <= u; after last X sample outside time range is not extrapolated.
    held = align(xs, [(150.0, 0.0), (250.0, 0.0), (-5.0, 0.0)], "hold", max_gap_ms=1000.0)
    assert held.xs == (20.0,) and held.dropped_count == 2
    hold_gap = align(xs, [(195.0, 0.0)], "hold", max_gap_ms=50.0)
    assert hold_gap.dropped_count == 1


def test_duplicate_timestamps_no_zero_division_and_deterministic_rules() -> None:
    xs = [(10.0, 1.0), (10.0, 2.0), (10.0, 3.0), (20.0, 4.0)]
    base = [(10.0, 0.0), (15.0, 0.0), (20.0, 0.0)]
    lin = align(xs, base, "linear", max_gap_ms=100.0)
    assert lin.xs == (1.0, 3.5, 4.0)
    hold = align(xs, base, "hold", max_gap_ms=100.0)
    assert hold.xs == (1.0, 3.0, 4.0)
    near = align(xs, base, "nearest", max_gap_ms=100.0)
    assert near.xs == (1.0, 1.0, 4.0)
    # Second base sample at duplicate t=10 (occ=1) pairs with 2nd X sample at t=10.
    dup2 = align(xs, [(10.0, 0.0), (10.0, 0.0), (10.0, 0.0), (10.0, 0.0)], "hold", max_gap_ms=1.0)
    assert dup2.xs == (1.0, 2.0, 3.0, 3.0) and dup2.dropped_count == 0


def test_rows_join_skew_flags_and_typed_missing_row_issue() -> None:
    x = [Sample(999.0, 11.0, 2), Sample(-50.0, 10.0, 1), Sample(40.0, 12.0, 3)]
    base = [
        Sample(0.0, 100.0, 1),
        Sample(5.0, 101.0, 2),
        Sample(10.0, 102.0, 4),
        Sample(12.0, 103.0, 3),
    ]
    res = align(x, base, AlignmentConfig(method="rows", max_row_skew_ms=100.0, max_gap_ms=1.0))
    assert res.xs == (10.0, 11.0, 12.0)
    assert res.ys == (100.0, 101.0, 103.0)
    assert res.dropped_count == 1
    assert res.drop_reasons[0].value == "missing_row"
    # Row 2 X timestamp is 999 and base u=5, so skew is 994 ms and flagged.
    assert [p.row_skew_ms for p in res.points] == [50.0, 994.0, 28.0]
    assert res.skew_flags == (False, True, False)
    assert res.skew_count == 1
    assert sum(1 for f in res.base_skew_flags if f) == 1

    # Permuting timestamps inside rows changes skew flags only, never (x, y) output values.
    perm_x = [Sample(1.0, 11.0, 2), Sample(2.0, 10.0, 1), Sample(3.0, 12.0, 3)]
    perm_base = [
        Sample(9.0, 100.0, 1),
        Sample(8.0, 101.0, 2),
        Sample(7.0, 102.0, 4),
        Sample(6.0, 103.0, 3),
    ]
    res2 = align(perm_x, perm_base, "rows")
    assert res2.xy == ((10.0, 100.0), (11.0, 101.0), (12.0, 103.0))

    bad_base = [Sample(0.0, 1.0, None)]
    with pytest.raises(AlignmentConfigError) as ei:
        align([Sample(0.0, 2.0, 1)], bad_base, "rows")
    assert any(i.code == "plots.err.missing_row_id" for i in ei.value.issues)
    issues = preflight_alignment("rows", [Sample(0.0, 2.0, 1)], bad_base)
    assert issues and issues[0].code == "plots.err.missing_row_id"
    assert preflight_alignment("rows", x, [Sample(0.0, 1.0, 1)]) == ()


def test_auto_defaults_and_settings_config() -> None:
    assert (
        AlignmentConfig(method="auto", same_record_step=True).resolve_method()
        is AlignmentMethod.ROWS
    )
    assert (
        AlignmentConfig(method="auto", same_record_step=False).resolve_method()
        is AlignmentMethod.LINEAR
    )
    assert default_max_gap_ms(100.0, 200.0) == 600.0
    assert default_max_gap_ms(None, 50.0) == 150.0
    assert row_time_spread_ms([10.0, 25.0, 15.0]) == 15.0
    s = PlotSettings(alignment_method="auto", same_record_step=True, max_gap_ms=250.0)
    cfg = alignment_config_from_settings(s)
    assert cfg.resolve_method() is AlignmentMethod.ROWS
    assert cfg.resolve_max_gap_ms() == 250.0


def test_incremental_linear_holds_newest_base_until_right_neighbour() -> None:
    inc = IncrementalAligner("linear", max_gap_ms=1000.0)
    inc.push(x=[(0.0, 0.0), (10.0, 10.0)])
    inc.push(y=[(0.0, 0.0), (5.0, 5.0), (10.0, 10.0)])
    # u=5 < max_x_t=10 finalized; u=10 equals max_x_t and has no later right neighbour yet.
    assert inc.output_count == 2
    assert inc.held_back_count == 1
    assert inc.output_count <= inc.base_received
    assert inc.output_count + inc.dropped_count <= inc.base_received
    assert [p.x for p in inc.points] == [0.0, 5.0]
    inc.push(x=[(20.0, 20.0)])
    assert inc.output_count == 3 and inc.held_back_count == 0
    inc.push(y=[(25.0, 25.0)])
    assert inc.output_count == 3 and inc.held_back_count == 1
    final_pts = inc.finalize()
    assert inc.finalized
    assert final_pts == ()
    batch = align(
        [(0.0, 0.0), (10.0, 10.0), (20.0, 20.0)],
        [(0.0, 0.0), (5.0, 5.0), (10.0, 10.0), (25.0, 25.0)],
        "linear",
        max_gap_ms=1000.0,
    )
    assert inc.points == batch.points
    assert inc.dropped_count == batch.dropped_count == 1
    assert inc.result == batch
    assert inc.finalize() == ()


def test_row_records_and_series_store_full_buffer() -> None:
    rows = tuple(
        make_row_record(
            i + 1,
            1_000_000_000 + i * 1_000_000_000,
            "rec",
            {"T": 20.0 + i, "A": 0.5 + i * 0.1},
            {"T": 1_000_000_000 + i * 1_000_000_000, "A": 1_020_000_000 + i * 1_000_000_000},
            1_000_000_000,
        )
        for i in range(4)
    )
    x_samples = samples_from_rows(rows, "T")
    assert x_samples[0].row_id == 1 and x_samples[0].t == 0.0
    assert row_skew_from_row_record(rows[0], "T", "A") == pytest.approx(20.0)
    res = align_row_records(rows, "T", "A")
    assert res.method is AlignmentMethod.ROWS and res.dropped_count == 0 and len(res.points) == 4
    assert res.xs == (20.0, 21.0, 22.0, 23.0)

    store = SeriesStore(max_points_per_series=5000, chunk_size=64)
    for k in range(2500):
        assert store.append(("run1", "A"), k * 1_000_000, float(k))
    s = samples_from_series_store(store, ("run1", "A"))
    assert len(s) == 2500 and s[-1].value == 2499.0
