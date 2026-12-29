"""ProgramService GUI-thread driving, marshaling, A44 pin, at_ns handoff and F7 adapter tests."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import pytest

from protobench.domain.program.runner import HoldChoice


from protobench.application.ports import SessionHandle, TransactionHandle
from protobench.application.programs import (
    ChannelSessionHandle,
    PerfCounterClock,
    ProgramService,
    overrides_from_tree,
)
from protobench.domain.model.experiment import (
    LoopStep,
    OnError,
    SendSpec,
    SendStep,
    WaitStep,
)
from protobench.domain.model.protocol import Overrides
from protobench.domain.transport import TxStatus
from protobench.domain.program.runner import (
    Action,
    HoldDecisionEvent,
    RunOutcome,
    RunState,
    RunnerPreflightError,
    TimerEvent,
)
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer, make_doc


def service_state(s: ProgramService) -> RunState:
    return s.state


def _handles_for(bindings: dict[str, str]) -> dict[str, FakeHandle]:
    return {sid: FakeHandle(sid) for sid in bindings.values()}


def test_service_gui_thread_driving_and_worker_callback_marshaled() -> None:
    doc = make_doc(
        (
            SendStep(id="s1", send=SendSpec(role="r1", command="a")),
            SendStep(id="s2", send=SendSpec(role="r1", command="b")),
        )
    )
    clock = FakeClock(1_000)
    timer = FakeTimer(clock)
    h = FakeHandle("s-r1")
    threads: list[int] = []
    kinds: list[str] = []
    main_tid = threading.get_ident()

    def listener(a: Action) -> None:
        threads.append(threading.get_ident())
        kinds.append(type(a).__name__)

    svc = ProgramService(clock, timer, listener=listener)
    b = {"r1": "s-r1"}
    svc.start(doc, b, {"s-r1": h})
    assert len(h.sent) == 1 and h.sent[0].command_id == "a"
    count_before = len(kinds)

    # Worker thread finishes the transaction; service must not advance runner there.
    def worker() -> None:
        h.txs[0].finish(TxStatus.ANSWERED, {"ok": 1})

    wt = threading.Thread(target=worker)
    wt.start()
    wt.join(timeout=2.0)
    assert len(kinds) == count_before, "worker callback executed runner actions off thread"
    assert h.sent and len(h.sent) == 1

    # Drain on GUI driving thread via fake timer.
    timer.advance_to(clock.now_ns)
    assert len(h.sent) == 2 and h.sent[1].command_id == "b"
    assert all(tid == main_tid for tid in threads)
    # Finish second tx on GUI thread via timer drain path too.
    h.txs[1].finish(TxStatus.ANSWERED, {"ok": 2})
    timer.advance_to(clock.now_ns)
    assert service_state(svc) is RunState.FINISHED and svc.done is not None
    assert svc.done.outcome is RunOutcome.COMPLETED
    assert "Done" in kinds


def test_service_reentrant_immediate_on_done_and_rejected_double_start() -> None:
    doc = make_doc((SendStep(send=SendSpec(role="r1", command="c")),))
    clock = FakeClock(0)
    timer = FakeTimer(clock)
    h = FakeHandle("s-r1", auto_status=TxStatus.ANSWERED, auto_values={"x": 5})
    svc = ProgramService(clock, timer)
    b = {"r1": "s-r1"}
    svc.start(doc, b, {"s-r1": h})
    assert service_state(svc) is RunState.RUNNING  # not re-entered during handle.send
    timer.advance_to(0)
    assert service_state(svc) is RunState.FINISHED

    with pytest.raises(RuntimeError, match="not been started"):
        svc2 = ProgramService(clock, timer)
        svc2.on_event(TimerEvent(0))

    svc3 = ProgramService(clock, timer)
    long_doc = make_doc((WaitStep(duration_ms=1000),))
    svc3.start(long_doc, b, {"s-r1": h})
    with pytest.raises(RuntimeError, match="already active"):
        svc3.start(long_doc, b, {"s-r1": h})
    svc3.close()
    svc3.close()  # bounded idempotent close

    bad_doc = make_doc((WaitStep(id="bad"),))
    with pytest.raises(RunnerPreflightError):
        svc3.start(bad_doc, b, {"s-r1": h})
    assert svc3.preflight_issues


def test_service_at_ns_handoff_two_roles_and_snapshot_pin_a44() -> None:
    doc = make_doc(
        (
            SendStep(send=SendSpec(role="r1", command="first")),
            SendStep(send=SendSpec(role="r1", command="second")),
        ),
        role_ids=("r1", "r2"),
    )
    clock = FakeClock(100_000_000)
    timer = FakeTimer(clock)
    handles = _handles_for({"r1": "s-r1", "r2": "s-r2"})
    svc = ProgramService(clock, timer)
    b = {"r1": "s-r1", "r2": "s-r2"}
    svc.start(doc, b, handles)
    h1 = handles["s-r1"]
    original_snap = h1.snap
    assert h1.sent[0].snapshot is original_snap
    # Mid-run protocol edit on session handle: must NOT affect pinned snapshot of run.
    h1.current_snap = SimpleNamespace(version=999, digest="mutated")
    h1.txs[0].finish(TxStatus.ANSWERED, {})
    timer.advance_to(clock.now_ns)
    assert len(h1.sent) == 2
    assert h1.sent[1].snapshot is original_snap and h1.sent[1].snapshot != h1.current_snap
    assert h1.sent[1].at_ns is not None


def test_service_timed_send_at_ns_on_late_timer_wake() -> None:
    # Two period ticks where timer fires late on tick boundary without body overrun.
    doc = make_doc(
        (
            LoopStep(
                count=3,
                period_ms=50,
                steps=(SendStep(send=SendSpec(role="r1", command="tick")),),
            ),
        )
    )
    clock = FakeClock(0)
    timer = FakeTimer(clock)
    h = FakeHandle("s-r1", auto_status=TxStatus.ANSWERED, auto_values={"ok": 1})
    svc = ProgramService(clock, timer)
    svc.start(doc, {"r1": "s-r1"}, {"s-r1": h})
    timer.advance_to(0)  # drain immediate auto answer -> schedules next tick at 50 ms
    # Advance to exactly 50 ms: timer callback runs at 50 ms on grid.
    timer.advance_to(50_000_000)
    timer.advance_to(100_000_000)
    at_list = [s.at_ns for s in h.sent]
    assert at_list == [0, 50_000_000, 100_000_000]


def test_service_error_paths_missing_handle_fail_send_cancel_and_hold_decision() -> None:
    # Missing handle -> send error -> on_error STOP -> failed run with Done.
    doc = make_doc((SendStep(on_error=OnError.STOP, send=SendSpec(role="r1", command="c")),))
    clock = FakeClock(0)
    timer = FakeTimer(clock)
    svc = ProgramService(clock, timer)
    svc.start(doc, {"r1": "s1"}, {})
    assert (
        service_state(svc) is RunState.FINISHED
        and svc.done is not None
        and svc.done.outcome is RunOutcome.FAILED
    )

    # Handle.send raises -> error path.
    h_fail = FakeHandle("s1", fail_send=True)
    svc2 = ProgramService(clock, timer)
    svc2.start(doc, {"r1": "s1"}, {"s1": h_fail})
    assert (
        service_state(svc2) is RunState.FINISHED
        and svc2.done is not None
        and svc2.done.outcome is RunOutcome.FAILED
    )

    # Timeout triggers Cancel on tracked FakeTx (with finish_on_cancel synchronous callback).
    doc_to = make_doc(
        (
            SendStep(
                on_error=OnError.HOLD,
                send=SendSpec(role="r1", command="c", timeout_ms=20),
            ),
        )
    )
    h_c = FakeHandle("s1", finish_on_cancel=True)
    svc3 = ProgramService(clock, timer)
    svc3.start(doc_to, {"r1": "s1"}, {"s1": h_c})
    timer.advance_to(21_000_000)
    assert h_c.txs[0].cancel_calls >= 1 and service_state(svc3) is RunState.HOLD
    # Operator retry via hold decision; then close() stops cleanly.
    svc3.on_event(HoldDecisionEvent(HoldChoice.SKIP))
    assert service_state(svc3) is RunState.FINISHED
    svc3.close()


def test_overrides_from_tree_and_channel_session_handle_adapter() -> None:
    assert overrides_from_tree({}) is None
    ov = overrides_from_tree(
        {
            "disable_rules": ["r1"],
            "rules": [
                {"id": "b", "index": 0, "op": "set", "value": "0A"},
                {"id": "ins", "index": 1, "op": "insert", "bytes": "FF00"},
                {"id": "rem", "index": 2, "op": "remove", "count": 1},
            ],
        }
    )
    assert isinstance(ov, Overrides) and len(ov.rules) == 3 and ov.disable_rules == ("r1",)

    class _FakeTxBackend:
        tx_id = 7
        status = TxStatus.ANSWERED
        decoded = (
            SimpleNamespace(id="val", field=True, value=42),
            SimpleNamespace(id="blk", field=False, value=99),
        )

        def on_done(self, cb: Any) -> None:
            cb(self)

        def cancel(self) -> None:
            self.cancelled = True

    class _FakeLease:
        released = False

        def set_manual_gate(self, open_: bool) -> None:
            self.gate = open_

        def release(self) -> None:
            self.released = True

    class _FakeSession:
        session_id = "cs1"

        def __init__(self) -> None:
            self.lease = _FakeLease()
            self.leases: list[_FakeLease] = [self.lease]
            self.exp_running: list[bool] = []
            self.calls: list[tuple[Any, ...]] = []

        def acquire(self, owner: str) -> Any:
            if self.lease.released:
                self.lease = _FakeLease()
                self.leases.append(self.lease)
            self.owner = owner
            return self.lease

        def set_experiment_running(self, running: bool) -> None:
            self.exp_running.append(running)

        def send_command(self, *args: Any, **kwargs: Any) -> _FakeTxBackend:
            self.calls.append((args, kwargs))
            return _FakeTxBackend()

    fs = _FakeSession()
    proto = SimpleNamespace(id="proto-a")
    adapter = ChannelSessionHandle(fs, "owner-x", proto)  # type: ignore[arg-type]
    assert adapter.session_id == "cs1" and adapter.protocol() is proto
    tx = adapter.send("cmd", {"a": 1}, at_ns=123, snapshot=None)
    assert tx.status is TxStatus.ANSWERED and tx.values == {"val": 42}
    done_seen: list[int] = []
    tx.on_done(lambda t: done_seen.append(t.tx_id))
    assert done_seen == [7]
    tx.cancel()
    tx.cancel()
    adapter.release()
    adapter.release()  # second release no-op
    assert fs.calls[0][1]["at_ns"] == 123

    # Full service run over adapter: pinned snapshot passed into send_command as protocol arg.
    adapter2 = ChannelSessionHandle(fs, "owner-x", proto)  # type: ignore[arg-type]
    clock = FakeClock(10)
    timer = FakeTimer(clock)
    svc = ProgramService(clock, timer)
    doc = make_doc((SendStep(send=SendSpec(role="r1", command="go")),))
    svc.start(doc, {"r1": "cs1"}, {"cs1": adapter2})
    timer.advance_to(10)
    assert service_state(svc) is RunState.FINISHED
    assert fs.calls[-1][0][1] is proto

    # PerfCounterClock monotonic increasing.
    c = PerfCounterClock()
    assert c.monotonic_ns() > 0


def test_ports_protocol_runtime_conformance_fakes() -> None:
    from protobench.application.ports import Clock, Timer

    fc = FakeClock()
    c: Clock = fc
    t: Timer = FakeTimer(fc)
    h: SessionHandle = FakeHandle("x")
    assert c.monotonic_ns() == 0 and h.session_id == "x" and h.protocol() is not None
    assert isinstance(FakeHandle("x"), SessionHandle) is True

    class _Incomplete:
        session_id = "inc"

    assert isinstance(_Incomplete(), SessionHandle) is False
    th = t.call_at(1, lambda: None)
    th.cancel()
    tx: TransactionHandle = h.send("c", {})
    assert tx.tx_id == 1


@pytest.mark.parametrize("queued", [True, False])
def test_late_answer_cannot_complete_the_next_run(queued: bool) -> None:
    from protobench.domain.program.runner import StopCommand

    clock = FakeClock()
    timer = FakeTimer(clock)
    service = ProgramService(clock, timer)
    doc = make_doc((SendStep(send=SendSpec(role="r1", command="read")),))
    first = FakeHandle("s1")
    second = FakeHandle("s1")
    service.start(doc, {"r1": "s1"}, {"s1": first})
    service.on_event(StopCommand(clock.now_ns, emergency=True))
    assert service.done is not None and service.done.outcome is RunOutcome.STOPPED
    assert first.txs[0].cancel_calls == 1 and first.release_calls == 1
    if queued:
        first.txs[0].finish(TxStatus.ANSWERED)
    service.start(doc, {"r1": "s1"}, {"s1": second})
    if not queued:
        first.txs[0].finish(TxStatus.ANSWERED)
    timer.advance_to(clock.now_ns)
    assert service_state(service) is RunState.RUNNING and second.release_calls == 0
    second.txs[0].finish(TxStatus.ANSWERED)
    timer.advance_to(clock.now_ns)
    assert service_state(service) is RunState.FINISHED and second.release_calls == 1
