"""A43 / E17 drift-free period grid tests (pure arithmetic, no wall clock)."""

from __future__ import annotations

import pytest

from protobench.domain.model.experiment import OverrunPolicy
from protobench.domain.program.schedule import (
    GridPlanKind,
    PeriodGrid,
    ceil_div,
)


def test_ceil_div_negative_and_exact() -> None:
    assert ceil_div(35, 10) == 4
    assert ceil_div(30, 10) == 3
    assert ceil_div(-1, 10) == 0
    assert ceil_div(-11, 10) == -1


def test_grid_t0_plus_k_times_period_and_35ms_jitter_no_drift() -> None:
    p = 10_000_000  # T = 10 ms
    grid = PeriodGrid(0, p, OverrunPolicy.SKIP)
    plan = grid.plan(0)
    assert plan.kind is GridPlanKind.LAUNCH and plan.at_ns == 0
    grid.commit(plan)
    # Body finishes at 35 ms: tick 1 (10 ms) launches once now at 35 ms, ticks 20/30 ms skipped;
    # next grid index m is first with tick_ns(m) > now (m=4 -> 40 ms), phase t0 kept.
    plan1 = grid.plan(35_000_000)
    assert plan1.kind is GridPlanKind.LAUNCH and plan1.at_ns == 35_000_000
    assert plan1.index == 1 and plan1.skipped == 2 and plan1.next_index_after == 4
    assert grid.plan(35_000_000) == plan1
    grid.commit(plan1)
    assert grid.next_index == 4 and grid.skipped_total == 2 and grid.t0_ns == 0
    # Next grid tick is 40 ms (on grid); waking 0.5 ms late launches it once without skipping.
    assert grid.tick_ns() == 40_000_000
    nxt = grid.plan(40_500_000)
    assert nxt.kind is GridPlanKind.LAUNCH and nxt.at_ns == 40_500_000 and nxt.skipped == 0
    grid.commit(nxt)
    assert grid.next_index == 5 and grid.t0_ns == 0
    # Sub-period jittery wakes always launch pending tick and keep t0 phase without drift.
    now = grid.tick_ns()
    for _ in range(100):
        p_now = grid.plan(now)
        if p_now.kind is GridPlanKind.WAIT:
            now = p_now.at_ns + 500_000  # 0.5 ms timer lateness
            p_now = grid.plan(now)
        assert p_now.kind is GridPlanKind.LAUNCH and p_now.at_ns >= now
        prev_idx = grid.next_index
        grid.commit(p_now)
        assert grid.next_index > prev_idx
        now = p_now.at_ns + 3_000_000  # sub-period body duration (3 ms < T)
        # keep now aligned to next scheduled wake plus jitter when idle
        now = grid.tick_ns() + 500_000 if grid.tick_ns() >= now else now
    assert grid.t0_ns == 0 and grid.skipped_total >= 0


def test_grid_shift_policy_starts_at_once_and_moves_phase() -> None:
    p = 10_000_000
    grid = PeriodGrid(1_000_000, p, OverrunPolicy.SHIFT)
    plan = grid.plan(1_000_000)
    grid.commit(plan)
    late = grid.plan(28_000_000)
    assert late.kind is GridPlanKind.LAUNCH and late.at_ns == 28_000_000
    assert late.shift_ns == 17_000_000
    grid.commit(late)
    assert grid.t0_ns == 1_000_000 + 17_000_000
    assert grid.next_index == 2 and grid.skipped_total == 0 and grid.overrun_count == 1
    nxt = grid.plan(28_000_000)
    assert nxt.kind is GridPlanKind.WAIT and nxt.at_ns == 38_000_000


def test_grid_stop_policy_reports_overrun_and_commit_rejects_non_launch() -> None:
    grid = PeriodGrid(0, 10_000_000, OverrunPolicy.STOP)
    with pytest.raises(ValueError):
        grid.commit(grid.plan(5_000_000))
    p0 = grid.plan(0)
    grid.commit(p0)
    late = grid.plan(12_000_000)
    assert late.kind is GridPlanKind.STOP_OVERRUN and grid.next_index == 1


def test_grid_reanchor_on_resume_restarts_phase_without_burst() -> None:
    grid = PeriodGrid(0, 10_000_000, OverrunPolicy.SKIP)
    grid.commit(grid.plan(0))
    # Paused from 5 ms to 105 ms: reanchor at resume 105 ms.
    grid.reanchor(105_000_000)
    first = grid.plan(105_000_000)
    assert first.kind is GridPlanKind.LAUNCH and first.index == 1 and first.at_ns == 105_000_000
    grid.commit(first)
    second = grid.plan(105_000_000)
    assert second.kind is GridPlanKind.WAIT and second.at_ns == 115_000_000


def test_period_grid_rejects_non_positive_period() -> None:
    with pytest.raises(ValueError):
        PeriodGrid(0, 0)
