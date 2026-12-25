"""A2 live plots / incremental alignment under floods (ES 5.5, ES 11.2, PS 14.9).

Full-scale measured on base c3353be8 under shared lock:
- ATK-plot-flood-1: LivePlotAlignment (W33 live X-Y incremental wrapper over
  IncrementalAligner) pushed 1 sample at a time with constant small phase offset:
  N=2000 -> 150 ms, N=4000 -> 607-608 ms, N=6000 -> 1431-1435 ms (pure O(N^2): 4x time
  for 2x N; same for Y 5 ms ahead or 10 ms behind). IncrementalAligner sorts the entire
  ever-growing _x_all history in _time_arrays() on EVERY push and scans _pending even
  when nothing settles. At 1 kHz stream of 6000 samples this consumes 1.43 s of CPU
  (>200 ms bursts and >24% core even spread out); 10000 pushes took 5.85 s. Committed
  test uses 4000 pushes (~607 ms on base, <20 MiB RSS) and asserts under 200 ms.
- ATK-plot-flood-2: LivePlotAlignment never evicts raw or aligned points (_points,
  _raw_x, _raw_y, IncrementalAligner._x_all grow for entire live session). Measured:
  1 curve x 2,000,000 points grew RSS by 951.7 MiB (took 29.78 s to push) and retained
  1,999,997 points; one PlotCanvas with 64 curves x ~50,000 points (within the 50000
  per-series ring default of PlotSeriesController) grew RSS by 1405.6 MiB (>1 GiB PS 14.9
  harm), warm unchanged refresh_data took 573.4 ms per GUI tick, and look apply took
  9322.1 ms. Committed test pushes 240,000 monotonic points on one curve (1.44 s push on base,
  239,999 retained) and asserts retained public count stays within the exported A47
  per-series ring constant DEFAULT_MAX_POINTS_PER_SERIES (200,000).
- ATK-plot-flood-3: PlotCanvas.apply_settings on live series alignment calls
  LivePlotAlignment.update_settings which resets aligners and replays ALL retained raw
  samples synchronously on GUI thread even for look-only changes (e.g. title_text or
  legend visibility). Measured: 32 curves x 9990 aligned points -> fresh RSS delta
  144.4 MiB and apply_settings(title_text change) = 912.1 ms (32x19999: 1828.7 ms).
  Committed test uses 32 curves x 1000 x 10 batches (~144 MiB RSS) and asserts the
  look-only apply_settings slot stays under 200 ms.
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from security.make_a2_plot_flood import (
    run_live_look_apply,
    run_live_retention_count,
    run_single_sample_live_pushes,
)
from protobench.domain.program.journal import DEFAULT_MAX_POINTS_PER_SERIES
from protobench.presentation.context import UiContext


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ATK-plot-flood-1: live incremental alignment per-sample push cost is quadratic in history"
    ),
)
def test_incremental_live_alignment_single_sample_stream_bounded_time(qapp: QApplication) -> None:
    elapsed_ms, emitted = run_single_sample_live_pushes(4_000)
    assert emitted > 0
    assert elapsed_ms < 200.0, (
        f"4000 single-sample pushes to LivePlotAlignment took {elapsed_ms:.1f} ms "
        "(O(N^2) full-history sort per push; 2000/4000/6000 measured 150/607/1431 ms; "
        "10000 IncrementalAligner pushes took 5.85 s)"
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ATK-plot-flood-2: live alignment buffers retain all points and grow past series ring cap"
    ),
)
def test_live_alignment_point_buffers_bounded_like_series_ring(qapp: QApplication) -> None:
    n_input = DEFAULT_MAX_POINTS_PER_SERIES + 40_000
    kept = run_live_retention_count(n_input)
    assert kept <= DEFAULT_MAX_POINTS_PER_SERIES, (
        f"LivePlotAlignment retained {kept} aligned points on one curve from {n_input} pushed, "
        f"above per-series ring cap {DEFAULT_MAX_POINTS_PER_SERIES} (full scale: 1 curve x 2M "
        "points -> +951.7 MiB RSS and 1,999,997 retained; 64 curves x 50k on one PlotCanvas -> "
        "+1405.6 MiB RSS and 573.4 ms per unchanged refresh_data tick)"
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ATK-plot-flood-3: look-only PlotCanvas apply_settings "
        "replays entire live history on GUI thread"
    ),
)
def test_live_plot_look_only_apply_settings_bounded_time(
    ui_ctx: UiContext, qapp: QApplication
) -> None:
    apply_ms = run_live_look_apply(ui_ctx, 32, 10, 1_000)
    assert apply_ms < 200.0, (
        f"look-only apply_settings on 32-curve live plot blocked GUI thread for {apply_ms:.1f} ms "
        "(full-history replay; 912 ms at 32x10k, 1829 ms at 32x20k, 9.32 s at 64x50k)"
    )
