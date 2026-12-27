"""Regression tests for A2 device fixes A-7 (guard freshness) and A-10 (flood bounds)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from pathlib import Path
from unittest.mock import patch

from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer

from protobench.domain.expr import Value

from protobench.application.programs import _FRAME_DRAIN_MAX_PER_TURN, ProgramService
from protobench.application.run_journal import JournaledProgramService, RunJournalWriter
from protobench.application.run_journal_recovery import read_journal
from protobench.domain.model.experiment import (
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    Guard,
    GuardAction,
    Monitor,
    Role,
    SendSpec,
    Series,
    SeriesSource,
    SettleMode,
    WaitStep,
)
from protobench.domain.program.journal import JournalHeader
from protobench.domain.program.monitor import settle_window_satisfied
from protobench.domain.program.runner import (
    FRAME_JOURNAL_COMPACT_SLACK,
    MAX_FRAME_JOURNAL_ENTRIES,
    FrameEvent,
    ProgramRunner,
    ProtocolPin,
    RunState,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    RunEvent,
    ValueEvent,
)

T0 = 1_000_000_000
MS = 1_000_000


def _doc(
    *,
    max_misses: int = 3,
    period_ms: int = 100,
    guards: tuple[Guard, ...] | None = None,
    series: tuple[Series, ...] | None = None,
    policy_action: FaultAction = FaultAction.HOLD,
) -> ExperimentDocument:
    return ExperimentDocument(
        id="exp_devfix",
        name="devfix",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        series=series
        if series is not None
        else (Series(id="s1", source=SeriesSource("r1", "cmdA", "f1")),),
        guards=(
            guards
            if guards is not None
            else (Guard(id="g1", when="s1 > 10", action=GuardAction.STOP),)
        ),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="r1", command="cmdA"),
                period_ms=period_ms,
                max_misses=max_misses,
            ),
        ),
        fault_policy=FaultPolicy(on_step_error=policy_action),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )


def _boot(doc: ExperimentDocument, now: int = T0) -> ProgramRunner:
    return ProgramRunner.start(
        doc,
        {"sess": ProtocolPin(default_timeout_ms=200)},
        now,
        bindings={"r1": "sess"},
    )


def _poll_once(
    r: ProgramRunner, values: Mapping[str, Value] | None, *, advance_ms: int = 100
) -> None:
    now = r._now_ns + advance_ms * MS
    r.on_event(TimerEvent(now))
    ms = r._monitors[0]
    assert ms.req_id is not None
    rid = ms.req_id
    if values is None:
        r.on_event(TxDoneEvent(rid, TxOutcome.TIMEOUT, at_ns=now))
    else:
        r.on_event(
            TxDoneEvent(
                rid,
                TxOutcome.ANSWERED,
                at_ns=now,
                values=dict(values),
                received_at_ns=now,
            )
        )


def test_nonfinite_monitor_reply_fires_guard_cannot_see_and_skips_monitor_ok() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        for action, expected_state in (
            (FaultAction.HOLD, RunState.HOLD),
            (FaultAction.STOP, RunState.STOPPING),
        ):
            r = _boot(_doc(policy_action=action))
            assert r.state is RunState.RUNNING
            ms = r._monitors[0]
            assert ms.last_sample_ns == T0
            before_seq = r._journal_seq
            _poll_once(r, {"f1": bad})
            new_kinds = [e.kind for e in r.journal if e.seq >= before_seq]
            assert "monitor_ok" not in new_kinds
            assert "monitor_miss" in new_kinds
            assert "guard_fault" in new_kinds
            assert ms.misses == 1
            assert ms.last_sample_ns == T0
            st_after: RunState = r.state
            assert st_after in (expected_state, RunState.FINISHED)
            assert r.last_error is not None
            assert dict(r.last_error.args).get("status") == "guard_nonfinite"


def test_nonfinite_unrelated_monitor_field_counts_miss_and_recovers_without_blinding_guard() -> (
    None
):
    r = _boot(_doc(max_misses=3))
    ms = r._monitors[0]
    for _ in range(2):
        _poll_once(r, {"f1": 1.0})
    assert r.state is RunState.RUNNING and ms.misses == 0
    ok_count = sum(1 for e in r.journal if e.kind == "monitor_ok")
    assert ok_count == 2

    for _ in range(2):
        _poll_once(r, {"f1": 1.0, "extra": float("nan")})
    assert r.state is RunState.RUNNING
    assert ms.misses == 2
    assert ms.last_sample_ns == T0 + 200 * MS
    assert sum(1 for e in r.journal if e.kind == "monitor_ok") == 2
    assert sum(1 for e in r.journal if e.kind == "guard_fault") == 0

    _poll_once(r, {"f1": 2.0})
    assert ms.misses == 0
    assert ms.last_sample_ns == T0 + 500 * MS
    assert r.state is RunState.RUNNING


def test_finite_guard_controls_and_settle_nonfinite_semantics() -> None:
    r_low = _boot(_doc())
    for _ in range(12):
        _poll_once(r_low, {"f1": 1.0})
    assert r_low.state is RunState.RUNNING
    assert sum(1 for e in r_low.journal if e.kind == "monitor_ok") == 12

    r_high = _boot(_doc())
    _poll_once(r_high, {"f1": 20.0})
    assert r_high.state is not RunState.RUNNING
    assert any(e.kind == "guard" and e.step_id == "g1" for e in r_high.journal)

    samples = [(100, 1.0), (200, float("nan")), (300, 1.0)]
    assert not settle_window_satisfied(
        samples,
        now_ns=300,
        hold_ns=200,
        tolerance=0.5,
        target=1.0,
        mode=SettleMode.WITHIN,
        min_samples=2,
        max_gap_ns=200,
        floor_ns=0,
    )
    assert not math.isfinite(float("inf"))


def test_frame_skips_guard_eval_for_unrelated_frames_but_evaluates_matching_inputs() -> None:
    r = _boot(_doc(guards=(Guard(id="g1", when="s1 > 10", action=GuardAction.STOP),)))
    eval_calls: list[str] = []
    orig_eval = r._eval

    def spy_eval(source: str, step: object, scope: Mapping[str, Value] | None = None) -> Value:
        if source == "s1 > 10":
            eval_calls.append(source)
        return orig_eval(source, step, scope)

    with patch.object(r, "_eval", side_effect=spy_eval):
        base = r._now_ns
        for i in range(30):
            r.on_event(FrameEvent("sess", "otherCmd", {"x": i}, at_ns=base + i + 1, role="r1"))
        assert eval_calls == []
        assert r.state is RunState.RUNNING

        r.on_event(FrameEvent("sess", "cmdA", {"f1": 20.0}, at_ns=base + 100, role="r1"))
        assert eval_calls
        st_guard: RunState = r.state
        assert st_guard is not RunState.RUNNING
        assert any(e.kind == "guard" and e.step_id == "g1" for e in r.journal)

    r_direct = _boot(
        _doc(guards=(Guard(id="gd", when="r1.cmdA.f1 > 10", action=GuardAction.STOP),))
    )
    r_direct.on_event(FrameEvent("sess", "cmdA", {"f1": 5.0}, at_ns=T0 + 1, role="r1"))
    st_d1: RunState = r_direct.state
    assert st_d1 is RunState.RUNNING
    r_direct.on_event(FrameEvent("sess", "cmdA", {"f1": 15.0}, at_ns=T0 + 2, role="r1"))
    st_d2: RunState = r_direct.state
    assert st_d2 is not RunState.RUNNING

    r_nf = _boot(_doc())
    r_nf.on_event(FrameEvent("sess", "cmdA", {"f1": float("nan")}, at_ns=T0 + 5, role="r1"))
    assert r_nf.state is RunState.RUNNING
    assert "s1" not in r_nf._ext


def test_frame_guard_transitive_expression_series_dependency_updates() -> None:
    doc = _doc(
        series=(
            Series(id="s1", source=SeriesSource("r1", "cmdA", "f1")),
            Series(id="e1", expression="s1 * 2"),
        ),
        guards=(Guard(id="ge", when="e1 > 10", action=GuardAction.STOP),),
    )
    r = _boot(doc)
    r.on_event(FrameEvent("sess", "cmdA", {"f1": 3.0}, at_ns=T0 + 1, role="r1"))
    st1: RunState = r.state
    assert st1 is RunState.RUNNING
    r.on_event(FrameEvent("sess", "cmdA", {"f1": 7.0}, at_ns=T0 + 2, role="r1"))
    st2: RunState = r.state
    assert st2 is not RunState.RUNNING
    assert any(e.kind == "guard" and e.step_id == "ge" for e in r.journal)


class _ProtoHandle(FakeHandle):
    def __init__(self, session_id: str) -> None:
        super().__init__(session_id)

    def subscribe_frames(self, cb: Callable[[object], None]) -> Callable[[], None]:
        return lambda: None

    def subscribe_state(self, cb: Callable[[str], None]) -> Callable[[], None]:
        return lambda: None


class _ClockAdapter:
    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock

    def monotonic_ns(self) -> int:
        return self._clock.monotonic_ns()


def test_service_pump_frame_budget_fifo_carryover_and_stop_bypass() -> None:
    clock = FakeClock(T0)
    timer = FakeTimer(clock)
    svc = ProgramService(clock, timer)
    doc = ExperimentDocument(
        id="flood_unit",
        name="flood_unit",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )
    svc.start(doc, {"r1": "sess"}, {"sess": _ProtoHandle("sess")})
    runner = svc.runner
    assert runner is not None
    seen: list[int] = []
    orig_on_event = runner.on_event

    def recording_on_event(ev: RunEvent) -> None:
        if isinstance(ev, FrameEvent):
            seen.append(int(ev.values["tag"]))
        orig_on_event(ev)

    with patch.object(runner, "on_event", side_effect=recording_on_event):
        total = _FRAME_DRAIN_MAX_PER_TURN * 2 + 777
        for i in range(total):
            svc._frame_inbox.put(FrameEvent("sess", "cmdA", {"tag": i}, at_ns=T0, role="r1"))

        svc.pump()
        assert len(seen) == _FRAME_DRAIN_MAX_PER_TURN
        assert seen == list(range(_FRAME_DRAIN_MAX_PER_TURN))
        assert svc._frame_inbox.qsize() == total - _FRAME_DRAIN_MAX_PER_TURN
        assert svc._drain_timer_handle is not None

        svc.pump()
        svc.pump()
        assert seen == list(range(total))
        assert svc._frame_inbox.empty()

        for i in range(20_000):
            svc._frame_inbox.put(FrameEvent("sess", "cmdA", {"tag": i}, at_ns=T0, role="r1"))
        frame_entries_before_stop = sum(1 for e in runner.journal if e.kind == "frame")
        svc.on_event(StopCommand(at_ns=clock.monotonic_ns()))
        assert runner.state in (RunState.STOPPING, RunState.FINISHED)
        svc.pump()
        assert sum(1 for e in runner.journal if e.kind == "frame") == frame_entries_before_stop
    svc.close()


def test_backlogged_journal_compacts_only_when_a_frame_can_be_removed() -> None:
    runner = _boot(_doc(guards=(), series=()))
    first = runner._journal_seq
    runner.acknowledge_journal(first - 1)
    with (
        patch("protobench.domain.program.runner.MAX_FRAME_JOURNAL_ENTRIES", 2),
        patch("protobench.domain.program.runner.FRAME_JOURNAL_COMPACT_SLACK", 1),
        patch.object(runner, "_compact_frame_journal", wraps=runner._compact_frame_journal) as scan,
    ):
        for i in range(10):
            runner.on_event(FrameEvent("sess", "cmdA", {"f1": i}, at_ns=T0 + i, role="r1"))
            runner.on_event(ValueEvent({"k": i}, at_ns=T0 + i))
        frames = [e.seq for e in runner.journal if e.kind == "frame"]
        assert len(frames) == 10
        assert not scan.called
        runner.acknowledge_journal(frames[2])
        runner.acknowledge_journal(frames[3] - 1)
        assert [e.seq for e in runner.journal if e.kind == "frame"] == frames[3:]
        assert scan.call_count == 1
        runner.acknowledge_journal(frames[-1])
        assert [e.seq for e in runner.journal if e.kind == "frame"] == frames[-2:]
        assert sum(e.kind == "values" for e in runner.journal) == 10


def test_runner_frame_journal_bounded_and_seq_monotonic() -> None:
    r = _boot(_doc(guards=(), series=()))
    for i in range(30_000):
        r.on_event(FrameEvent("sess", "cmdA", {"f1": i}, at_ns=T0 + i, role="r1"))
        if i % 1000 == 0:
            r.on_event(ValueEvent({"k": i}, at_ns=T0 + i))
    entries = r.journal
    seqs = [e.seq for e in entries]
    assert all(b > a for a, b in zip(seqs, seqs[1:], strict=False))
    assert seqs[0] == 0
    assert seqs[-1] == r._journal_seq - 1
    frame_count = sum(1 for e in entries if e.kind == "frame")
    assert frame_count <= MAX_FRAME_JOURNAL_ENTRIES + FRAME_JOURNAL_COMPACT_SLACK
    assert sum(1 for e in entries if e.kind == "values") == 30
    assert any(e.kind == "state" and e.detail == "running" for e in entries)


def test_journaled_service_streams_every_frame_once_across_journal_eviction(
    tmp_path: Path,
) -> None:
    clock = FakeClock(T0)
    timer = FakeTimer(clock)
    header = JournalHeader(
        run_id="run-devfix-stream",
        t0_mono_ns=clock.monotonic_ns(),
        started_wall_ns=1_700_000_000_000_000_000,
        experiment_snapshot={"id": "flood_unit"},
        experiment_digest="c" * 64,
        bindings={},
    )
    writer = RunJournalWriter.create(
        tmp_path, header=header, clock=_ClockAdapter(clock), flush_interval_s=0.05
    )
    jps = JournaledProgramService(clock, timer, writer)
    doc = ExperimentDocument(
        id="flood_unit",
        name="flood_unit",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )
    jps.start(doc, {"r1": "sess"}, {"sess": _ProtoHandle("sess")})
    runner = jps.runner
    assert runner is not None
    base_seq = runner._journal_seq
    nframes = 60_000
    for batch in range(6):
        for k in range(10_000):
            idx = batch * 10_000 + k
            jps._service._frame_inbox.put(
                FrameEvent("sess", "cmdA", {"tag": idx}, at_ns=T0 + idx, role="r1")
            )
        jps.pump()
        jps.on_event(TimerEvent(clock.monotonic_ns()))
        assert (
            sum(1 for e in runner.journal if e.kind == "frame")
            <= MAX_FRAME_JOURNAL_ENTRIES + FRAME_JOURNAL_COMPACT_SLACK
        )

    assert jps._last_runner_seq == runner._journal_seq - 1
    jps.close()
    assert writer.close(timeout_s=10.0)
    res = read_journal(writer.layout.journal)
    frame_recs = [r for r in res.records if r.data.get("runner_kind") == "frame"]
    seqs = []
    for rec in frame_recs:
        rs = rec.data["runner_seq"]
        assert isinstance(rs, int)
        seqs.append(rs)
    assert len(seqs) == nframes
    assert len(set(seqs)) == nframes
    assert seqs == sorted(seqs)
    assert set(seqs) == set(range(base_seq, base_seq + nframes))


def _poll_values(r: ProgramRunner, values: Mapping[str, Value], advance_ms: int = 100) -> None:
    now = r._now_ns + advance_ms * MS
    r.on_event(TimerEvent(now))
    ms = r._monitors[0]
    assert ms.req_id is not None
    rid = ms.req_id
    r.on_event(
        TxDoneEvent(
            rid,
            TxOutcome.ANSWERED,
            at_ns=now,
            values=dict(values),
            received_at_ns=now,
        )
    )


def test_r1_spaced_mixed_reply_fresh_guard_series_no_false_stale() -> None:
    r = _boot(_doc())
    now1 = T0 + 100 * MS
    r.on_event(TimerEvent(now1))
    rid1 = r._monitors[0].req_id
    assert rid1 is not None
    r.on_event(
        TxDoneEvent(rid1, TxOutcome.ANSWERED, at_ns=now1, values={"f1": 1.0}, received_at_ns=now1)
    )
    assert r.state is RunState.RUNNING

    now2 = now1 + 250 * MS
    r.on_event(ValueEvent({}, at_ns=now2))
    r._now_ns = now2
    ms = r._monitors[0]
    assert ms.req_id is not None
    rid2 = ms.req_id
    before_reply_seq = r._journal_seq
    r.on_event(
        TxDoneEvent(
            rid2,
            TxOutcome.ANSWERED,
            at_ns=now2,
            values={"f1": 1.0, "f2": float("nan")},
            received_at_ns=now2,
        )
    )
    post_reply = [e for e in r.journal if e.seq >= before_reply_seq]
    assert not any(e.kind == "guard_fault" for e in post_reply)
    assert r._series_samples["s1"][-1][0] == now2
    assert r._guard_last_sample_ns["g1"] == now2
    st: RunState = r.state
    assert st is RunState.RUNNING


def test_r1_sustained_mixed_unrelated_nan_over_window_zero_guard_stale_running() -> None:
    r = _boot(_doc(max_misses=3))
    for _ in range(8):
        _poll_values(r, {"f1": 1.0, "f2": float("inf")}, advance_ms=100)
    assert r.state is RunState.RUNNING
    gf_details = [e for e in r.journal if e.kind == "guard_fault"]
    assert gf_details == []
    assert r.last_error is None or dict(r.last_error.args).get("status") != "guard_stale"
    assert sum(1 for e in r.journal if e.kind == "monitor_miss") > 0
    _poll_values(r, {"f1": 20.0, "f2": float("nan")}, advance_ms=100)
    st_after_hi: RunState = r.state
    assert st_after_hi is not RunState.RUNNING
    assert any(e.kind == "guard" and e.step_id == "g1" for e in r.journal)


def test_r1_string_guard_unrelated_nan_fresh_input_no_stale() -> None:
    doc = _doc(guards=(Guard(id="gs", when="r1.cmdA.state != 'OPEN'", action=GuardAction.STOP),))
    r = _boot(doc)
    for _ in range(6):
        _poll_values(r, {"state": "OPEN", "extra": float("nan")}, advance_ms=100)
    assert r.state is RunState.RUNNING
    assert [e for e in r.journal if e.kind == "guard_fault"] == []


def test_r1_guard_own_field_nan_not_masked_by_fresh_other_field() -> None:
    r = _boot(_doc())
    _poll_values(r, {"f1": float("nan"), "f2": 1.0})
    assert r.state is not RunState.RUNNING
    assert any(e.kind == "guard_fault" and e.step_id == "g1" for e in r.journal)


def _derived_doc() -> ExperimentDocument:
    return ExperimentDocument(
        id="exp_der",
        name="der",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        series=(
            Series(id="s1", source=SeriesSource("r1", "cmdA", "f1")),
            Series(id="s_der", expression="s1 * 2"),
        ),
        guards=(Guard(id="gd", when="s_der > 10", action=GuardAction.STOP),),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="r1", command="cmdA"),
                period_ms=100,
                max_misses=3,
            ),
        ),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )


def test_r4_indirect_expression_guard_immediate_guard_nonfinite() -> None:
    r = _boot(_derived_doc())
    _poll_values(r, {"f1": float("nan")})
    assert r.state is not RunState.RUNNING
    gf = [e for e in r.journal if e.kind == "guard_fault" and e.step_id == "gd"]
    assert gf
    assert r.last_error is not None
    assert dict(r.last_error.args).get("status") == "guard_nonfinite"


def _jps_with_writer(
    tmp_path: Path, tag: str
) -> tuple[FakeClock, FakeTimer, RunJournalWriter, JournaledProgramService, ProgramRunner]:
    clock = FakeClock(T0)
    timer = FakeTimer(clock)
    header = JournalHeader(
        run_id=f"run-{tag}",
        t0_mono_ns=clock.monotonic_ns(),
        started_wall_ns=1_700_000_000_000_000_000,
        experiment_snapshot={"id": "flood_unit"},
        experiment_digest="c" * 64,
        bindings={},
    )
    writer = RunJournalWriter.create(
        tmp_path / tag, header=header, clock=_ClockAdapter(clock), flush_interval_s=0.05
    )
    jps = JournaledProgramService(clock, timer, writer)
    doc = ExperimentDocument(
        id="flood_unit",
        name="flood_unit",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )
    jps.start(doc, {"r1": "sess"}, {"sess": _ProtoHandle("sess")})
    runner = jps.runner
    assert runner is not None
    return clock, timer, writer, jps, runner


def _disk_frame_seqs(writer: RunJournalWriter) -> list[int]:
    res = read_journal(writer.layout.journal)
    out: list[int] = []
    for rec in res.records:
        if rec.data.get("runner_kind") == "frame":
            rs = rec.data["runner_seq"]
            assert isinstance(rs, int)
            out.append(rs)
    return out


def test_r2_three_direct_jps_pump_calls_persist_all_36864_frames(tmp_path: Path) -> None:
    _clock, _timer, writer, jps, runner = _jps_with_writer(tmp_path, "d2direct")
    base_seq = runner._journal_seq
    for b in range(3):
        for k in range(12_288):
            idx = b * 12_288 + k
            jps._service._frame_inbox.put(
                FrameEvent("sess", "cmdA", {"tag": idx}, at_ns=T0 + idx, role="r1")
            )
        jps.pump()
        assert jps._last_runner_seq > base_seq
    jps.on_event(TimerEvent(_clock.monotonic_ns()))
    jps.close()
    assert writer.close(timeout_s=10.0)
    seqs = _disk_frame_seqs(writer)
    expected = set(range(base_seq, base_seq + 36_864))
    assert len(seqs) == 36_864
    assert len(set(seqs)) == 36_864
    assert seqs == sorted(seqs)
    assert set(seqs) == expected


def test_r2_bypassed_inner_pump_watermark_protects_unacked_frames(tmp_path: Path) -> None:
    clock, _timer, writer, jps, runner = _jps_with_writer(tmp_path, "bypass")
    base_seq = runner._journal_seq
    value_event_seqs: set[int] = set()
    for b in range(3):
        for k in range(13_500):
            idx = b * 13_500 + k
            jps._service._frame_inbox.put(
                FrameEvent("sess", "cmdA", {"tag": idx}, at_ns=T0 + idx, role="r1")
            )
        jps._service.pump()
        runner.on_event(ValueEvent({"marker": b}, at_ns=T0 + b))
        value_event_seqs.add(runner._journal_seq - 1)
    acked_before = runner._journal_acked_seq
    assert acked_before == base_seq - 1
    mem_frame_seqs = {e.seq for e in runner.journal if e.kind == "frame"}
    appended_frame_seqs = {
        i for i in range(base_seq, runner._journal_seq) if i not in value_event_seqs
    }
    assert len(appended_frame_seqs) == 36_864
    assert appended_frame_seqs.issubset(mem_frame_seqs), (
        f"unacked frames evicted: {len(appended_frame_seqs - mem_frame_seqs)}"
    )
    jps.on_event(TimerEvent(clock.monotonic_ns()))
    jps.close()
    assert writer.close(timeout_s=10.0)
    seqs = _disk_frame_seqs(writer)
    assert len(seqs) == 36_864
    assert set(seqs) == appended_frame_seqs
    assert seqs == sorted(seqs)
    res = read_journal(writer.layout.journal)
    values_recs = [r for r in res.records if r.data.get("runner_kind") == "values"]
    assert len(values_recs) == 3
