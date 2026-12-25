"""Hypothesis oracles for A2 guard non-finite freshness and frame flood bounds (7.3).

Pure Python runner/service with fake clock and timer: zero Qt, zero sockets, zero
wall clock, safe for ``-n 0`` and ``-n 2`` in processes separate from Qt/TCP tests.
"""

from __future__ import annotations

from collections.abc import Callable

from unittest.mock import patch

from hypothesis import example, given
from hypothesis import strategies as st
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer

from protobench.application.programs import _FRAME_DRAIN_MAX_PER_TURN, ProgramService
from protobench.domain.expr import Value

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
    WaitStep,
)
from protobench.domain.program.runner import (
    FRAME_JOURNAL_COMPACT_SLACK,
    MAX_FRAME_JOURNAL_ENTRIES,
    FrameEvent,
    RunEvent,
    ProgramRunner,
    ProtocolPin,
    RunState,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
)

T0 = 1_000_000_000
MS = 1_000_000


class _FuzzHandle(FakeHandle):
    def subscribe_frames(self, cb: Callable[[object], None]) -> Callable[[], None]:
        return lambda: None

    def subscribe_state(self, cb: Callable[[str], None]) -> Callable[[], None]:
        return lambda: None


def _monitor_doc(max_misses: int, action: FaultAction) -> ExperimentDocument:
    return ExperimentDocument(
        id="fuzz_a7",
        name="fuzz_a7",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        series=(Series(id="s1", source=SeriesSource("r1", "cmdA", "f1")),),
        guards=(Guard(id="g1", when="s1 > 10", action=GuardAction.STOP),),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="r1", command="cmdA"),
                period_ms=100,
                max_misses=max_misses,
            ),
        ),
        fault_policy=FaultPolicy(on_step_error=action, hold_timeout_ms=5000),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )


def _value_for(label: str) -> float:
    if label == "nan":
        return float("nan")
    if label == "inf":
        return float("inf")
    if label == "ninf":
        return float("-inf")
    if label == "low":
        return 1.0
    return 20.0


@example(max_misses=3, policy_action=FaultAction.STOP, labels=["nan"] * 12)
@example(max_misses=2, policy_action=FaultAction.HOLD, labels=["inf", "ninf", "low", "timeout"])
@given(
    max_misses=st.integers(1, 4),
    policy_action=st.sampled_from([FaultAction.STOP, FaultAction.HOLD]),
    labels=st.lists(
        st.sampled_from(["nan", "inf", "ninf", "low", "high", "timeout"]),
        min_size=1,
        max_size=20,
    ),
)
def test_monitor_nonfinite_freshness_and_guard_budget_oracle(
    max_misses: int, policy_action: FaultAction, labels: list[str]
) -> None:
    r = ProgramRunner.start(
        _monitor_doc(max_misses, policy_action),
        {"sess": ProtocolPin(default_timeout_ms=200)},
        T0,
        bindings={"r1": "sess"},
    )
    ms = r._monitors[0]
    for label in labels:
        now = r._now_ns + 100 * MS
        r.on_event(TimerEvent(now))
        state_before = r.state
        last_sample_before = ms.last_sample_ns
        before_seq = r._journal_seq
        req_id = ms.req_id
        if req_id is not None:
            if label == "timeout":
                r.on_event(TxDoneEvent(req_id, TxOutcome.TIMEOUT, at_ns=now))
            else:
                r.on_event(
                    TxDoneEvent(
                        req_id,
                        TxOutcome.ANSWERED,
                        at_ns=now,
                        values={"f1": _value_for(label)},
                        received_at_ns=now,
                    )
                )
            new_kinds = [e.kind for e in r.journal if e.seq >= before_seq]
            if label in ("nan", "inf", "ninf"):
                assert "monitor_ok" not in new_kinds
                assert "monitor_miss" in new_kinds
                assert ms.last_sample_ns == last_sample_before
                if state_before is RunState.RUNNING:
                    assert r.state is not RunState.RUNNING
                    assert "guard_fault" in new_kinds
            elif label == "low" and state_before is RunState.RUNNING:
                assert "monitor_ok" in new_kinds
                assert ms.misses == 0
                assert ms.last_sample_ns >= now - 100 * MS
                assert r.state is RunState.RUNNING
            elif label == "high" and state_before is RunState.RUNNING:
                assert r.state is not RunState.RUNNING
        seqs = [e.seq for e in r.journal]
        assert seqs == list(range(len(seqs)))
        assert ms.last_sample_ns <= r._now_ns
        if r.state is RunState.FINISHED:
            break


@example(bursts=[_FRAME_DRAIN_MAX_PER_TURN + 777], stop_at=-1)
@example(bursts=[12_288, 12_288], stop_at=1)
@given(
    bursts=st.lists(st.integers(0, 500), min_size=1, max_size=5),
    stop_at=st.integers(-1, 4),
)
def test_frame_flood_budget_fifo_journal_cap_and_stop_oracle(
    bursts: list[int], stop_at: int
) -> None:
    clock = FakeClock(T0)
    timer = FakeTimer(clock)
    svc = ProgramService(clock, timer)
    doc = ExperimentDocument(
        id="fuzz_a10",
        name="fuzz_a10",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )
    svc.start(doc, {"r1": "sess"}, {"sess": _FuzzHandle("sess")})
    runner = svc.runner
    assert runner is not None
    delivered: list[int] = []
    orig_on_event = runner.on_event

    def recording_on_event(ev: RunEvent) -> None:
        if isinstance(ev, FrameEvent):
            delivered.append(int(ev.values["tag"]))
        orig_on_event(ev)

    next_tag = 0
    stopped = False
    with patch.object(runner, "on_event", side_effect=recording_on_event):
        for b, count in enumerate(bursts):
            for _ in range(count):
                svc._frame_inbox.put(
                    FrameEvent("sess", "cmdA", {"tag": next_tag}, at_ns=clock.now_ns, role="r1")
                )
                next_tag += 1
            clock.now_ns += MS
            svc.on_event(TimerEvent(clock.now_ns))
            if b == stop_at and not stopped:
                svc.on_event(StopCommand(at_ns=clock.now_ns))
                stopped = True
            before_pump = len(delivered)
            frame_j_before = sum(1 for e in runner.journal if e.kind == "frame")
            svc.pump()
            per_pump = len(delivered) - before_pump
            assert per_pump <= _FRAME_DRAIN_MAX_PER_TURN
            if stopped:
                assert sum(1 for e in runner.journal if e.kind == "frame") == frame_j_before
            else:
                assert delivered == list(range(len(delivered)))
            entries = runner.journal
            seqs = [e.seq for e in entries]
            assert all(y > x for x, y in zip(seqs, seqs[1:], strict=False))
            runs = [e.run_ns for e in entries]
            assert all(y >= x for x, y in zip(runs, runs[1:], strict=False))
            assert (
                sum(1 for e in entries if e.kind == "frame")
                <= MAX_FRAME_JOURNAL_ENTRIES + FRAME_JOURNAL_COMPACT_SLACK
            )
    assert len(delivered) <= next_tag


def _mixed_doc(derived: bool) -> ExperimentDocument:
    series = [Series(id="s1", source=SeriesSource("r1", "cmdA", "f1"))]
    when = "s1 > 10"
    if derived:
        series.append(Series(id="s_der", expression="s1 * 2"))
        when = "s_der > 10"
    return ExperimentDocument(
        id="fuzz_r1r4",
        name="fuzz_r1r4",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        series=tuple(series),
        guards=(Guard(id="g1", when=when, action=GuardAction.STOP),),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="r1", command="cmdA"),
                period_ms=100,
                max_misses=3,
            ),
        ),
        fault_policy=FaultPolicy(on_step_error=FaultAction.HOLD, hold_timeout_ms=5000),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )


@example(labels=["mixed", "mixed", "mixed", "mixed", "clean"], derived=False)
@example(labels=["guard_nan", "mixed"], derived=True)
@given(
    labels=st.lists(
        st.sampled_from(["clean", "mixed", "guard_nan", "timeout"]),
        min_size=1,
        max_size=20,
    ),
    derived=st.booleans(),
)
def test_r1_r4_mixed_freshness_and_derived_nonfinite_oracle(
    labels: list[str], derived: bool
) -> None:
    r = ProgramRunner.start(
        _mixed_doc(derived),
        {"sess": ProtocolPin(default_timeout_ms=200)},
        T0,
        bindings={"r1": "sess"},
    )
    ms = r._monitors[0]
    for label in labels:
        now = r._now_ns + 100 * MS
        r.on_event(TimerEvent(now))
        state_before = r.state
        req_id = ms.req_id
        before_seq = r._journal_seq
        if req_id is not None:
            if label == "timeout":
                r.on_event(TxDoneEvent(req_id, TxOutcome.TIMEOUT, at_ns=now))
            else:
                if label == "clean":
                    vals: dict[str, Value] = {"f1": 1.0, "f2": 2.0}
                elif label == "mixed":
                    vals = {"f1": 1.0, "f2": float("nan")}
                else:
                    vals = {"f1": float("nan"), "f2": 1.0}
                r.on_event(
                    TxDoneEvent(
                        req_id,
                        TxOutcome.ANSWERED,
                        at_ns=now,
                        values=vals,
                        received_at_ns=now,
                    )
                )
            new_entries = [e for e in r.journal if e.seq >= before_seq]
            new_kinds = [e.kind for e in new_entries]
            if state_before is RunState.RUNNING:
                if label in ("clean", "mixed"):
                    assert r.state is RunState.RUNNING
                    assert "guard_fault" not in new_kinds
                elif label == "guard_nan":
                    assert r.state is not RunState.RUNNING
                    assert "guard_fault" in new_kinds
        seqs = [e.seq for e in r.journal]
        assert seqs == list(range(len(seqs)))
        if r.state is RunState.FINISHED:
            break


@example(bursts=[40_000, 14_000], do_sync_flags=False, sync_mode=2)
@example(bursts=[13_000, 13_000, 13_000], do_sync_flags=True, sync_mode=3)
@given(
    bursts=st.lists(st.integers(0, 1200), min_size=1, max_size=4),
    do_sync_flags=st.booleans(),
    sync_mode=st.integers(0, 3),
)
def test_watermark_unacked_frames_never_evicted_and_fifo_oracle(
    bursts: list[int], do_sync_flags: bool, sync_mode: int
) -> None:
    clock = FakeClock(T0)
    timer = FakeTimer(clock)
    svc = ProgramService(clock, timer)
    doc = ExperimentDocument(
        id="fuzz_wm",
        name="fuzz_wm",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=200),),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )
    svc.start(doc, {"r1": "sess"}, {"sess": _FuzzHandle("sess")})
    runner = svc.runner
    assert runner is not None
    runner.acknowledge_journal(runner._journal_seq - 1)
    unacked: set[int] = set()
    prev_max_seq = runner._journal_seq - 1
    total_tags = [0]
    delivered: list[int] = []
    orig_on_event = runner.on_event

    def recording_on_event(ev: RunEvent) -> None:
        if isinstance(ev, FrameEvent):
            delivered.append(int(ev.values["tag"]))
        orig_on_event(ev)

    try:
        with patch.object(runner, "on_event", side_effect=recording_on_event):
            for b, count in enumerate(bursts):
                next_tag = total_tags[0]
                for k in range(count):
                    svc._frame_inbox.put(
                        FrameEvent(
                            "sess", "cmdA", {"tag": next_tag + k}, at_ns=clock.now_ns, role="r1"
                        )
                    )
                total_tags[0] += count
                svc.pump()
                for e in runner.journal:
                    if e.seq > prev_max_seq and e.kind == "frame":
                        unacked.add(e.seq)
                if runner._journal_seq:
                    prev_max_seq = max(prev_max_seq, runner._journal_seq - 1)
                do_ack = (
                    sync_mode == 1
                    or (sync_mode == 0 and b % 2 == 1)
                    or (sync_mode == 2 and do_sync_flags)
                    or (sync_mode == 3 and (b % 2 == 0 or do_sync_flags))
                )
                if do_ack:
                    ack_to = runner._journal_seq - 1
                    runner.acknowledge_journal(ack_to)
                    unacked = {s for s in unacked if s > ack_to}
                ret_seqs = [e.seq for e in runner.journal]
                assert all(y > x for x, y in zip(ret_seqs, ret_seqs[1:], strict=False))
                ret_set = set(ret_seqs)
                assert unacked.issubset(ret_set)
                if not unacked:
                    frame_ret = sum(1 for e in runner.journal if e.kind == "frame")
                    assert frame_ret <= MAX_FRAME_JOURNAL_ENTRIES + FRAME_JOURNAL_COMPACT_SLACK
        assert delivered == list(range(len(delivered))) and len(delivered) <= total_tags[0]
    finally:
        svc.close()
