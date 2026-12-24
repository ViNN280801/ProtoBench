"""Integration checks for W29 review fixes: shared t0 anchor and late completion."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from dataclasses import replace

from protobench.application.ports import TimerHandle
from protobench.application.programs import PerfCounterClock
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import RecoveryScanner, export_run, read_journal
from protobench.application.series_store import SeriesStore
from protobench.domain.model.experiment import LoopStep, SendSpec, SendStep, WaitStep
from protobench.domain.program.journal import JournalHeader
from protobench.domain.program.runner import PauseCommand, ResumeCommand, RunOutcome, RunState
from protobench.domain.transport import TxStatus
from protobench.infrastructure.run_recording import RunRecording
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer, bindings_for, make_doc


def test_shared_t0_and_series_store_sink_into_run_recording(tmp_path: Path) -> None:
    clock = PerfCounterClock()
    t0 = clock.monotonic_ns()
    wall = time.time_ns()
    hdr = JournalHeader("run-int-t0", t0, wall, {"id": "e"}, "a" * 64, {})
    w = RunJournalWriter.create(tmp_path, header=hdr, clock=clock, flush_interval_s=0.05)
    rec = RunRecording(
        w.run_dir, clock=clock, t0_mono_ns=w.header.t0_mono_ns, flush_interval_s=0.05
    )
    assert rec.t0_mono_ns == w.header.t0_mono_ns
    store = SeriesStore(sink=rec)
    for i in range(5):
        ts = t0 + (i + 1) * 1_000_000_000
        assert store.append(("run-int-t0", "s"), ts, float(i) + 0.5)
    assert rec.flush_now(timeout_s=2.0)
    assert w.finish("completed", timeout_s=3.0)
    assert rec.close(timeout_s=3.0)
    s = RecoveryScanner(tmp_path).scan().runs[0]
    assert s.status.value == "clean"
    b = export_run(w.run_dir)
    rows = b.long_csv.read_text("utf-8-sig").splitlines()
    assert rows[1].startswith("1.0,") and rows[-1].startswith("5.0,")


def test_late_tx_after_journal_close_and_adapter_close_clean(tmp_path: Path) -> None:
    clock = PerfCounterClock()
    hdr = JournalHeader(
        "run-late-tx", clock.monotonic_ns(), time.time_ns(), {"id": "e"}, "a" * 64, {}
    )
    w = RunJournalWriter.create(tmp_path, header=hdr, clock=clock, flush_interval_s=0.05)
    jps = JournaledProgramService(clock, _ManualTimer(), w, close_journal_on_done=False)
    # Direct worker-callback style late completion after close never appends after close.
    assert w.close(timeout_s=2.0)
    before = w.layout.journal.read_bytes()
    late_seq = w.record_tx(session_id="s1", tx_id=7, status="answered", values={"a": 1.0})
    assert late_seq == -1
    assert w.record_sample(("run-late-tx", "a"), clock.monotonic_ns(), 1.0) == -1
    assert w.layout.journal.read_bytes() == before
    assert jps.journal.stats.error is None
    res = read_journal(w.layout.journal)
    assert res.final_record is None


class _ManualHandle:
    def cancel(self) -> None:
        pass


class _ManualTimer:
    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        return _ManualHandle()


def test_journaled_service_paused_param_delegate_on_w26_document(tmp_path: Path) -> None:
    doc0 = make_doc(
        (
            LoopStep(
                id="lp",
                count=4,
                period_ms=50,
                steps=(
                    SendStep(
                        id="sw",
                        send=SendSpec(role="meter", command="set_wl", params=(("wl", 500),)),
                    ),
                    WaitStep(id="wt", duration_ms=20),
                ),
            ),
        ),
        role_ids=("meter",),
    )
    lp0 = doc0.program[0]
    assert isinstance(lp0, LoopStep)
    sw0 = lp0.steps[0]
    assert isinstance(sw0, SendStep)
    lp777 = replace(
        lp0,
        steps=(replace(sw0, send=replace(sw0.send, params=(("wl", 777),))), *lp0.steps[1:]),
    )
    doc777 = replace(doc0, program=(lp777, *doc0.program[1:]))
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    handle = FakeHandle("sess1", auto_status=None, finish_on_cancel=True)
    hdr = build_header("run-x-jpa", doc0, bindings_for("meter"), {"sess1": handle}, clock=clock)
    w = RunJournalWriter.create(tmp_path, header=hdr, clock=clock, flush_interval_s=0.05)
    jps = JournaledProgramService(clock, timer, w)
    jps.start(doc0, {"meter": "sess1"}, {"sess1": handle})
    s_running: RunState = jps.state
    assert s_running is RunState.RUNNING and len(handle.sent) == 1
    jps.on_event(PauseCommand(clock.monotonic_ns()))
    s_paused: RunState = jps.state
    assert s_paused is RunState.PAUSED
    assert jps.update_pending_params(doc777)
    s_paused2: RunState = jps.service.state
    assert s_paused2 is RunState.PAUSED
    jps.on_event(ResumeCommand(clock.monotonic_ns()))
    for _ in range(20):
        timer.advance_to(clock.now_ns)
        for tx in list(handle.txs):
            if not tx._done:
                tx.finish(TxStatus.ANSWERED)
        timer.advance_to(clock.now_ns + 50_000_000)
        st_iter: RunState = jps.state
        if st_iter is RunState.FINISHED:
            break
    wls = [c.params["wl"] for c in handle.sent]
    assert wls[0] == 500 and 777 in wls[1:], wls
    s_end: RunState = jps.state
    assert s_end is RunState.FINISHED and jps.done is not None
    assert jps.done.outcome is RunOutcome.COMPLETED
    assert not jps.journal_failed
    assert read_journal(w.layout.journal).final_record is not None
    assert RecoveryScanner(tmp_path).recoverable_runs() == ()
