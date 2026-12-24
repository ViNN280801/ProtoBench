"""Pure window and priority math for W27 settle steps and guards (ES 4.4, 4.6).

Qt-free, clock-free pure functions: sample timestamps and clock readings are integer
nanoseconds on the run clock. Window coverage rules follow ES 4.4 verbatim:
- ``within``: every sample in ``[t - hold_ms, t]`` satisfies ``abs(value - target) <= tolerance``;
- ``stable``: ``max - min`` of window samples is ``<= tolerance``;
- window coverage: oldest sample is not younger than ``t - hold_ms + max_gap_ms``, no two
  neighbouring samples are further apart than ``max_gap_ms``, and ``min_samples`` count.
Samples must satisfy the caller's restart floor ``t >= floor_ns`` (post-restart samples).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from protobench.domain.model.experiment import GuardAction, SettleMode

GUARD_SEVERITY: dict[GuardAction, int] = {
    GuardAction.PAUSE: 1,
    GuardAction.STOP: 2,
    GuardAction.EMERGENCY_STOP: 3,
}


def guard_severity(action: GuardAction) -> int:
    """Severity rank of a guard action (pause < stop < emergency_stop)."""
    return GUARD_SEVERITY[action]


def sample_outside_band(
    value: float,
    *,
    target: float | None,
    tolerance: float,
    mode: SettleMode,
) -> bool:
    """True when a new sample breaks the ``within`` band and restarts the window."""
    if mode is not SettleMode.WITHIN or target is None:
        return False
    return abs(value - target) > tolerance


def settle_window_satisfied(
    samples: Sequence[tuple[int, float]],
    *,
    now_ns: int,
    hold_ns: int,
    tolerance: float,
    target: float | None,
    mode: SettleMode,
    min_samples: int,
    max_gap_ns: int | None,
    floor_ns: int,
    hold_since_ns: int | None = None,
) -> bool:
    """Evaluate the ES 4.4 window condition at ``now_ns`` (pure, deterministic).

    ``floor_ns`` is the inclusive sample timestamp floor (post-restart samples);
    ``hold_since_ns`` optionally enforces that ``hold_ns`` elapsed since restart.
    """
    if hold_ns <= 0 or tolerance < 0 or min_samples < 1:
        return False
    if not math.isfinite(tolerance):
        return False
    if hold_since_ns is not None and now_ns - hold_since_ns < hold_ns:
        return False
    win_lo = now_ns - hold_ns
    if floor_ns > win_lo:
        win_lo = floor_ns
    win = sorted((int(t), float(v)) for t, v in samples if win_lo <= int(t) <= now_ns)
    if len(win) < min_samples:
        return False
    if max_gap_ns is not None:
        oldest_offset = win[0][0] - win_lo
        if oldest_offset > max_gap_ns:
            return False
        for i in range(1, len(win)):
            if win[i][0] - win[i - 1][0] > max_gap_ns:
                return False
    values = [v for _t, v in win]
    if mode is SettleMode.WITHIN:
        if target is None or not math.isfinite(target):
            return False
        return all(abs(v - target) <= tolerance for v in values)
    return (max(values) - min(values)) <= tolerance
