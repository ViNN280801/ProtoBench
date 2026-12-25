"""A2 hostile device cases ES A-7 and A-10 (safety guard and GUI-thread bounds).

Full-scale measured on base c3353be8 under shared lock:
- ATK-device-a7-1 (ES 11.3 A-7): monitor m1 (period 100 ms, max_misses=3) replies NaN or
  infinity for field feeding safety guard s1 > 10 (STOP). After 40 NaN replies spanning
  4.0 s (>10x the 3-period staleness budget of 300 ms), state stayed running, journal
  held 40 monitor_ok and 0 guard_fault entries, _last_error was None. Controls with finite
  values behaved correctly: 20.0 (>10) drove state to finished via guard STOP, and 1.0
  kept state running. Root cause: _ev_monitor_tx resets misses/last_sample_ns and logs
  monitor_ok on ANSWERED, while _record_series_point (runner.py:4157) silently drops
  non-finite values, so neither guard evaluation nor staleness fault ever fires.
  Committed test drives 12 NaN periods (1.2 s > 300 ms) with finite controls.
- ATK-device-a10-1 (ES 11.3 A-10, 30 Hz batches of thousands of unsolicited frames on
  one session): real ChannelSession SessionDelivery -> drain_control + ProgramService
  pump with 32 guards: 3000 frames = 435.1 ms GUI-thread busy time, 6000 frames =
  843.2 ms, 15000 frames = 2129.2 ms (all above 200 ms UI block limit). With 4500 frames
  measured three runs: 612.0, 626.1, 607.3 ms. Committed test asserts one batch's GUI
  drain+pump slot stays under 200 ms while run keeps running.
- ATK-device-a10-2 (unbounded in-memory run journal from unsolicited frames): every
  accepted unsolicited frame appends JournalEntry to runner._journal with no ring/cap;
  public runner.journal copies the entire list into a tuple on every access (called
  every driver turn by JournaledProgramService._sync_runner, which also writes each
  frame entry to RunJournalWriter). Measured 250k frames via session drain+pump:
  journal length 250002 and +164.9 MiB RSS in fresh process (+102.3 MiB RSS and
  +38.8 MiB tracemalloc retained Python allocations for 100k frames in warm pytest
  process). Committed test feeds 60000 frames after 10000-frame warmup in bounded
  10k batches under tracemalloc and asserts retained heap delta stays under 6 MiB.
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from security.make_a2_device import (
    A10_BATCH_COMMITTED,
    A10_GUARDS,
    JOURNAL_BATCH_COMMITTED,
    run_a10_frame_batch,
    run_monitor_value,
    run_unsolicited_journal_flood,
)
from protobench.domain.program.runner import RunState


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ATK-device-a7-1: non-finite monitor replies leave safety guard blind "
        "instead of firing cannot-see fault"
    ),
)
def test_nonfinite_monitor_replies_trigger_guard_cannot_see_fault(qapp: QApplication) -> None:
    state_finite_low, _ = run_monitor_value(1.0, periods=12)
    assert state_finite_low is RunState.RUNNING, "finite in-band sample must keep run running"
    state_finite_high, _ = run_monitor_value(20.0, periods=12)
    assert state_finite_high is not RunState.RUNNING, "control guard s1 > 10 failed to fire on 20.0"

    for bad_value in (float("nan"), float("inf")):
        state, kinds = run_monitor_value(bad_value, periods=12)
        assert state is not RunState.RUNNING or "guard_fault" in kinds, (
            f"guard on non-finite monitor value {bad_value} did not fire as cannot-see fault: "
            f"state={state}, monitor_ok count={kinds.count('monitor_ok')}, "
            f"guard_fault count={kinds.count('guard_fault')} (ES 11.3 A-7 requires guard fires "
            "as cannot see; max_misses=3 over 12 periods elapsed)"
        )


@pytest.mark.xfail(
    strict=True,
    reason="ATK-device-a10-1: unsolicited frame batch on one session blocks GUI pump over 200 ms",
)
def test_a10_unsolicited_frame_batch_keeps_gui_turn_under_200ms(qapp: QApplication) -> None:
    slot_ms, journal_len, state = run_a10_frame_batch(A10_BATCH_COMMITTED, A10_GUARDS)
    QApplication.processEvents()
    assert state is RunState.RUNNING and journal_len >= A10_BATCH_COMMITTED
    assert slot_ms < 200.0, (
        f"A-10 batch of {A10_BATCH_COMMITTED} unsolicited frames blocked GUI thread in "
        f"drain_control+pump for {slot_ms:.1f} ms (>200 ms bound; measured 612-626 ms across runs, "
        "843 ms at 6000 frames, 2129 ms at 15000 frames)"
    )


@pytest.mark.xfail(
    strict=True,
    reason="ATK-device-a10-2: unsolicited frame flood grows in-memory runner journal without bound",
)
def test_a10_frame_flood_in_memory_journal_is_bounded(qapp: QApplication) -> None:
    journal_len, heap_mib = run_unsolicited_journal_flood(JOURNAL_BATCH_COMMITTED)
    QApplication.processEvents()
    assert heap_mib < 6.0, (
        f"unsolicited frame flood of {JOURNAL_BATCH_COMMITTED} frames retained {heap_mib:.1f} MiB "
        f"tracemalloc Python heap in live objects (runner journal entries={journal_len}; "
        "full list copied into a tuple "
        "by runner.journal on every driver sync and replayed to RunJournalWriter)"
    )
