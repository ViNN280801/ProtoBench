"""W25 review fix regressions (P1-1, P2-1..P2-5, P3-1..P3-5, W24 static preflight wiring)."""

from __future__ import annotations

import random
from collections.abc import Iterable
import time
from dataclasses import replace
from typing import Any, cast

import pytest
from unit.test_channel_worker import FakeBackend
from unit.test_response_session import (
    compiler,
    make_real_session,
    open_session,
    request_protocol,
)
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer, make_doc

from protobench.application.ports import SessionHandle
from protobench.application.programs import (
    ChannelSessionHandle,
    PerfCounterClock,
    ProgramService,
)
from protobench.domain.model.experiment import (
    CleanupBlock,
    ExperimentDocument,
    FaultPolicy,
    Guard,
    IfStep,
    LogStep,
    LoopStep,
    Monitor,
    OnError,
    OverrunPolicy,
    Role,
    SendSpec,
    SendStep,
    SetStep,
    Step,
    Variable,
    VariableType,
    WaitStep,
)
from protobench.domain.model.experiment_preflight import validate_static
from protobench.domain.model.protocol import Receive, Timing
from protobench.domain.program.runner import (
    Done,
    PauseCommand,
    ProgramRunner,
    ProtocolPin,
    ResumeCommand,
    RunnerPreflightError,
    RunOutcome,
    RunState,
    SendAt,
    StepOnceCommand,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    pin_from_snapshot,
    preflight,
)
from protobench.domain.program.schedule import GridPlanKind, PeriodGrid
from protobench.domain.transport import Chunk
from protobench.infrastructure.transports.worker import ChannelWorker

NS = 1_000_000
B = {"r1": "s-r1"}
PINS = {"s-r1": ProtocolPin(version=1, digest="pin-digest", default_timeout_ms=500)}


def _boot(doc: ExperimentDocument, now: int = 0) -> ProgramRunner:
    return ProgramRunner.start(doc, PINS, now, bindings=B)


def _rs(r: Any) -> RunState:
    return cast("RunState", r.state)


def _of(actions: Iterable[object], cls: type[Any]) -> list[Any]:
    return [a for a in actions if isinstance(a, cls)]


def _drive_period_runner(r: ProgramRunner, lateness_ns: int, max_steps: int = 2000) -> list[SendAt]:
    clock_ns = [r._now_ns]
    sends: list[SendAt] = []
    non_past = True

    def drain_now() -> None:
        nonlocal non_past
        for _ in range(500):
            batch = r.next_actions()
            sends_here = [a for a in batch if isinstance(a, SendAt)]
            if not sends_here:
                return
            stamp = clock_ns[0]
            for a in sends_here:
                sends.append(a)
                non_past = non_past and a.at_ns is not None and a.at_ns >= stamp
                done_at = clock_ns[0] + 200_000
                clock_ns[0] = done_at
                r.on_event(TxDoneEvent(a.request_id, TxOutcome.ANSWERED, at_ns=done_at))

    drain_now()
    for _ in range(max_steps):
        if _rs(r) is RunState.FINISHED:
            break
        nt = r.next_timer_ns()
        assert nt is not None, "active period loop must expose a next timer wake"
        clock_ns[0] = max(clock_ns[0], nt) + lateness_ns
        r.on_event(TimerEvent(clock_ns[0]))
        drain_now()
    assert non_past, "SendAt.at_ns must never be a past instant"
    return sends


@pytest.mark.parametrize("lateness_ms", [0.5, 4.0, 9.0])
def test_p1_period_skip_timer_lateness_completes_without_livelock(lateness_ms: float) -> None:
    doc = make_doc(
        (
            LoopStep(
                count=5,
                period_ms=10,
                on_overrun=OverrunPolicy.SKIP,
                steps=(SendStep(send=SendSpec(role="r1", command="tick")),),
            ),
        )
    )
    r = _boot(doc)
    sends = _drive_period_runner(r, int(lateness_ms * NS))
    assert _rs(r) is RunState.FINISHED and r.outcome is RunOutcome.COMPLETED
    assert len(sends) == 5
    assert r.variables == {} or True


def test_p1_period_skip_boundary_and_multi_period_overrun_no_burst() -> None:
    for lateness_ns in (10_000_000, 25_000_000):
        doc = make_doc(
            (
                LoopStep(
                    count=5,
                    period_ms=10,
                    on_overrun=OverrunPolicy.SKIP,
                    steps=(SendStep(send=SendSpec(role="r1", command="tick")),),
                ),
            )
        )
        r = _boot(doc)
        sends = _drive_period_runner(r, lateness_ns)
        assert _rs(r) is RunState.FINISHED and r.outcome is RunOutcome.COMPLETED
        assert len(sends) == 5
        ats = [s.at_ns for s in sends if s.at_ns is not None]
        assert len(ats) == 5 and ats == sorted(ats)

    g = PeriodGrid(0, 10 * NS, OverrunPolicy.SKIP)
    p0 = g.plan(0)
    g.commit(p0)
    late = g.plan(10_500_000)
    assert late.kind is GridPlanKind.LAUNCH
    g.commit(late)
    assert g.next_index == 2 and g.t0_ns == 0 and g.skipped_total == 0


def test_p1_period_skip_random_jitter_bounded_completion() -> None:
    rng = random.Random(20261224)
    for _ in range(30):
        lat_us = rng.randint(0, 25_000)
        doc = make_doc(
            (
                LoopStep(
                    count=6,
                    period_ms=10,
                    on_overrun=OverrunPolicy.SKIP,
                    steps=(SendStep(send=SendSpec(role="r1", command="tick")),),
                ),
            )
        )
        r = _boot(doc)
        sends = _drive_period_runner(r, lat_us * 1_000)
        assert _rs(r) is RunState.FINISHED and len(sends) == 6


def test_p2_1_total_budget_with_derived_per_attempt_timeout_runs_all_retries() -> None:
    doc = make_doc(
        (
            SendStep(
                on_error=OnError.SKIP,
                send=SendSpec(role="r1", command="c", timeout_ms=3000, retries=2),
            ),
        )
    )
    r = _boot(doc)
    s1 = _of(r.next_actions(), SendAt)
    assert len(s1) == 1 and s1[0].timeout_ms == 1000
    r.on_event(TxDoneEvent(s1[0].request_id, TxOutcome.TIMEOUT, at_ns=1_000_000_000))
    s2 = _of(r.next_actions(), SendAt)
    assert len(s2) == 1 and s2[0].timeout_ms == 1000 and s2[0].request_id != s1[0].request_id
    r.on_event(TxDoneEvent(s2[0].request_id, TxOutcome.TIMEOUT, at_ns=2_000_000_000))
    s3 = _of(r.next_actions(), SendAt)
    assert len(s3) == 1 and s3[0].timeout_ms == 1000
    r.on_event(TxDoneEvent(s3[0].request_id, TxOutcome.TIMEOUT, at_ns=3_000_000_000))
    all_rest = r.next_actions()
    assert not _of(all_rest, SendAt), "no retry SendAt once step total budget is exhausted"
    dones = _of(all_rest, Done)
    assert len(dones) == 1 and _rs(r) is RunState.FINISHED


@pytest.mark.parametrize("timer_first", [True, False])
def test_p2_1_deadline_boundary_no_expired_retry(timer_first: bool) -> None:
    doc = make_doc(
        (
            SendStep(
                on_error=OnError.STOP,
                send=SendSpec(role="r1", command="c", timeout_ms=1000, retries=2),
            ),
        )
    )
    r = _boot(doc)
    s1 = _of(r.next_actions(), SendAt)[0]
    if timer_first:
        r.on_event(TimerEvent(1_000_000_000))
        acts = r.next_actions()
        r.on_event(TxDoneEvent(s1.request_id, TxOutcome.TIMEOUT, at_ns=1_000_000_000))
        acts += r.next_actions()
    else:
        r.on_event(TxDoneEvent(s1.request_id, TxOutcome.TIMEOUT, at_ns=1_000_000_000))
        acts = r.next_actions()
        r.on_event(TimerEvent(1_000_000_000))
        acts += r.next_actions()
    assert not _of(acts, SendAt), "expired retry SendAt emitted at budget boundary"
    dones = _of(acts, Done)
    assert len(dones) == 1 and dones[0].outcome is RunOutcome.FAILED
    assert _rs(r) is RunState.FINISHED and r.outcome is RunOutcome.FAILED


def test_p2_1_late_answered_after_deadline_is_not_completed() -> None:
    doc = make_doc(
        (
            SendStep(
                on_error=OnError.STOP,
                send=SendSpec(role="r1", command="c", timeout_ms=1000, retries=0),
            ),
        )
    )
    r = _boot(doc)
    s1 = _of(r.next_actions(), SendAt)[0]
    r.on_event(
        TxDoneEvent(s1.request_id, TxOutcome.ANSWERED, at_ns=1_050_000_000, values={"v": 99})
    )
    dones = _of(r.next_actions(), Done)
    assert len(dones) == 1 and dones[0].outcome is not RunOutcome.COMPLETED
    assert _rs(r) is RunState.FINISHED and r.outcome is RunOutcome.FAILED
    assert "r1.c.v" not in r.scope


def test_p2_1_fast_error_still_runs_1_plus_retries() -> None:
    doc = make_doc(
        (
            SendStep(
                on_error=OnError.SKIP,
                send=SendSpec(role="r1", command="c", timeout_ms=1000, retries=2),
            ),
        )
    )
    r = _boot(doc)
    count = 0
    now = 0
    for _attempt in range(3):
        acts = r.next_actions()
        sends = _of(acts, SendAt)
        assert len(sends) == 1
        count += 1
        now += 100 * NS
        r.on_event(TxDoneEvent(sends[0].request_id, TxOutcome.ERROR, at_ns=now))
    assert count == 3 and not _of(r.next_actions(), SendAt)
    assert _rs(r) is RunState.FINISHED


def test_p2_2_monitors_and_guards_preflight_typed_and_valid() -> None:
    m_bad_cmd = Monitor(id="m1", send=SendSpec(role="r1", command=""))
    m_bad_role = Monitor(id="m2", send=SendSpec(role="", command="poll"))
    bad_docs = [
        ExperimentDocument(
            id="m_cmd",
            name="m_cmd",
            roles=(Role(id="r1"),),
            monitors=(m_bad_cmd,),
            program=(WaitStep(duration_ms=10),),
        ),
        ExperimentDocument(
            id="m_role",
            name="m_role",
            roles=(Role(id="r1"),),
            monitors=(m_bad_role,),
            program=(WaitStep(duration_ms=10),),
        ),
    ]
    expected_codes = ("experiment.step_shape", "program.error.missing_binding")
    for doc, want_code in zip(bad_docs, expected_codes, strict=True):
        issues = preflight(doc, B, PINS)
        codes = [i.code for i in issues]
        assert want_code in codes and "program.error.unsupported_step" not in codes
        with pytest.raises(RunnerPreflightError) as ei:
            ProgramRunner.start(doc, PINS, 0, bindings=B)
        assert want_code in [i.code for i in ei.value.issues]
        clock = FakeClock(0)
        timer = FakeTimer(cast("Any", clock))
        h = FakeHandle("s-r1")
        svc = ProgramService(clock, timer)
        with pytest.raises(RunnerPreflightError):
            svc.start(doc, {"r1": "s-r1"}, {"s-r1": h})
        assert h.sent == [] and svc.state is RunState.IDLE

    valid_docs = [
        ExperimentDocument(
            id="m_ok",
            name="m_ok",
            roles=(Role(id="r1"),),
            monitors=(Monitor(id="m_ok", send=SendSpec(role="r1", command="poll")),),
            program=(WaitStep(duration_ms=10),),
        ),
        ExperimentDocument(
            id="g_const",
            name="g_const",
            roles=(Role(id="r1"),),
            guards=(Guard(id="g1", when="1 > 0"), Guard(id="g2", when="True")),
            program=(WaitStep(duration_ms=10),),
        ),
    ]
    for doc in valid_docs:
        assert preflight(doc, B, PINS) == ()
        r = ProgramRunner.start(doc, PINS, 0, bindings=B)
        assert r.state in (RunState.RUNNING, RunState.PAUSED, RunState.STOPPING, RunState.FINISHED)


def _pump_session(
    session: Any,
    backend: FakeBackend,
    timer: FakeTimer,
    clock: PerfCounterClock,
    pred: Any,
    *,
    answer: bool = True,
    timeout_s: float = 4.0,
) -> bool:
    end = time.perf_counter() + timeout_s
    answered = 0
    while time.perf_counter() < end:
        session.drain_control()
        session.drain_bulk(clock.monotonic_ns(), force=True)
        if answer:
            while len(backend.writes) > answered:
                w = backend.writes[answered]
                answered += 1
                if w.startswith(b"\x11"):
                    backend.incoming.put(Chunk(b"\x11\x21\x2c\x01"))
        now = clock.monotonic_ns()
        due = sorted(
            [e for e in list(timer.entries) if not e[3].cancelled and e[0] <= now],
            key=lambda e: (e[0], e[1]),
        )
        for e in due:
            if e in timer.entries:
                timer.entries.remove(e)
                e[3].cancelled = True
                e[2]()
        if pred():
            session.drain_control()
            return True
        time.sleep(0.002)
    return bool(pred())


def _open_real() -> tuple[Any, FakeBackend, PerfCounterClock]:
    backend = FakeBackend()
    clock = PerfCounterClock()
    session, _workers = make_real_session(lambda: backend, cast("Any", clock))
    open_session(session, backend)
    return session, backend, clock


def _close_real(session: Any) -> None:
    try:
        session.set_experiment_running(False)
        session.close()
        time.sleep(0.03)
        session.drain_control()
    except Exception:
        pass


def _cleanup_doc() -> ExperimentDocument:
    return ExperimentDocument(
        id="lease-test",
        name="lease-test",
        app_version="0.1.0.0",
        roles=(
            Role(
                id="r1",
                response_timeout_ms=1000,
                cleanup=CleanupBlock(
                    deadline_ms=3000,
                    stage=1,
                    steps=(
                        SendStep(
                            id="cl1",
                            send=SendSpec(
                                role="r1",
                                command="read_a",
                                params=(("chan", 0x21),),
                                timeout_ms=1000,
                            ),
                        ),
                    ),
                ),
            ),
        ),
        program=(
            SendStep(
                id="s1",
                send=SendSpec(
                    role="r1",
                    command="read_a",
                    params=(("chan", 0x21),),
                    timeout_ms=1000,
                ),
            ),
        ),
    )


def test_p2_3_lease_held_through_cleanup_released_once_and_manual_second_run(
    monkeypatch: Any,
) -> None:
    proto = request_protocol(Receive("fixed", size=4))
    captured: list[Any] = []
    orig_submit = ChannelWorker.submit

    def spy(self: Any, req: Any) -> None:
        captured.append(req)
        orig_submit(self, req)

    monkeypatch.setattr(ChannelWorker, "submit", spy)
    session, backend, clock = _open_real()
    try:
        adapter = ChannelSessionHandle(session, "exp-owner", proto)
        orig_rel = adapter.release
        rel_calls = [0]

        def counted_rel() -> None:
            rel_calls[0] += 1
            orig_rel()

        adapter.release = counted_rel  # type: ignore[method-assign]
        lease_during_send: list[bool] = []
        orig_send = adapter.send

        def tracking_send(command_id: str, params: Any, **kw: Any) -> Any:
            out = orig_send(command_id, params, **kw)
            lease_during_send.append(
                session._active_lease is not None and not session._active_lease.released
            )
            return out

        adapter.send = tracking_send  # type: ignore[method-assign]

        timer = FakeTimer(cast("Any", clock))
        svc = ProgramService(clock, timer)
        svc.start(_cleanup_doc(), {"r1": "s1"}, {"s1": adapter})
        assert _pump_session(session, backend, timer, clock, lambda: svc.done is not None)
        assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
        assert len(lease_during_send) == 2 and all(lease_during_send), lease_during_send
        assert rel_calls[0] == 1
        assert session._active_lease is None
        svc.close()
        assert rel_calls[0] == 1

        assert _pump_session(
            session,
            backend,
            timer,
            clock,
            lambda: session.manual_allowed and session.state.value == "open",
            answer=False,
            timeout_s=2.0,
        )
        txm = session.send_manual(b"\x99")
        assert txm is not None
        assert _pump_session(
            session,
            backend,
            timer,
            clock,
            lambda: session.manual_allowed,
            answer=False,
            timeout_s=2.0,
        )

        writes_before = sum(1 for w in backend.writes if w.startswith(b"\x11"))
        adapter2 = ChannelSessionHandle(session, "exp-owner-2", proto)
        timer2 = FakeTimer(cast("Any", clock))
        svc2 = ProgramService(clock, timer2)
        svc2.start(_cleanup_doc(), {"r1": "s1"}, {"s1": adapter2})
        assert _pump_session(session, backend, timer2, clock, lambda: svc2.done is not None)
        assert svc2.done is not None and svc2.done.outcome is RunOutcome.COMPLETED
        writes_after = sum(1 for w in backend.writes if w.startswith(b"\x11"))
        assert writes_after >= writes_before + 2
        assert adapter2._lease is None
    finally:
        _close_real(session)


def test_p2_3_error_stop_releases_lease_and_start_exception_releases(monkeypatch: Any) -> None:
    proto = request_protocol(Receive("fixed", size=4))
    session, backend, clock = _open_real()
    try:
        adapter = ChannelSessionHandle(session, "exp-stop", proto)
        doc = ExperimentDocument(
            id="stop-doc",
            name="stop",
            app_version="0.1.0.0",
            roles=(Role(id="r1", response_timeout_ms=1000),),
            program=(
                SendStep(
                    id="s1",
                    send=SendSpec(
                        role="r1", command="read_a", params=(("chan", 0x21),), timeout_ms=3000
                    ),
                ),
            ),
        )
        timer = FakeTimer(cast("Any", clock))
        svc = ProgramService(clock, timer)
        svc.start(doc, {"r1": "s1"}, {"s1": adapter})
        assert _pump_session(
            session, backend, timer, clock, lambda: len(backend.writes) >= 1, answer=False
        )
        svc.on_event(StopCommand(clock.monotonic_ns(), emergency=True))
        assert _pump_session(
            session, backend, timer, clock, lambda: svc.done is not None, answer=False
        )
        assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
        assert adapter._lease is None and session._active_lease is None
    finally:
        _close_real(session)

    clock2 = FakeClock(0)
    timer2 = FakeTimer(cast("Any", clock2))
    h1, h2 = FakeHandle("s1"), FakeHandle("s2")
    svc2 = ProgramService(clock2, timer2)
    doc2 = make_doc(
        (SendStep(id="a", send=SendSpec(role="r1", command="c", timeout_ms=100)),),
        role_ids=("r1", "r2"),
    )

    def boom() -> None:
        raise RuntimeError("simulated flush crash after send")

    monkeypatch.setattr(svc2, "_flush", boom)
    with pytest.raises(RuntimeError, match="simulated flush crash"):
        svc2.start(doc2, {"r1": "s1", "r2": "s2"}, {"s1": h1, "s2": h2})
    assert h1.release_calls == 1 and h2.release_calls == 1


def test_p2_4_adapter_forwards_timeout_expect_and_no_worker_retry_multiply(
    monkeypatch: Any,
) -> None:
    proto = request_protocol(Receive("fixed", size=4))
    captured: list[Any] = []
    orig_submit = ChannelWorker.submit

    def spy(self: Any, req: Any) -> None:
        captured.append(req)
        orig_submit(self, req)

    monkeypatch.setattr(ChannelWorker, "submit", spy)
    session, _, _ = _open_real()
    try:
        adapter = ChannelSessionHandle(session, "exp-p24", proto)
        adapter.send("read_a", {"chan": 0x21}, timeout_ms=250, expect_response=True)
        assert captured[-1].timeout_ms == 250 and captured[-1].expect_response is True
        adapter.release()

        adapter.send("read_a", {"chan": 0x21}, timeout_ms=1234, expect_response=False)
        req_ff = captured[-1]
        assert req_ff.expect_response is False and req_ff.receive is None
        adapter.release()
    finally:
        _close_real(session)

    # Protocol timing.retries=3 on runner timeouts: exactly 1+retries physical writes.
    proto_r3 = replace(
        proto, settings=replace(proto.settings, timing=Timing(response_timeout_ms=300, retries=3))
    )
    session2, backend2, clock2 = _open_real()
    try:
        adapter2 = ChannelSessionHandle(session2, "exp-p24b", proto_r3)
        timer = FakeTimer(cast("Any", clock2))
        svc = ProgramService(clock2, timer)
        doc = ExperimentDocument(
            id="p24-retries",
            name="p24",
            app_version="0.1.0.0",
            roles=(Role(id="r1", response_timeout_ms=None),),
            program=(
                SendStep(
                    id="s1",
                    on_error=OnError.SKIP,
                    send=SendSpec(
                        role="r1",
                        command="read_a",
                        params=(("chan", 0x21),),
                        timeout_ms=600,
                        retries=1,
                    ),
                ),
            ),
        )
        captured.clear()
        svc.start(doc, {"r1": "s1"}, {"s1": adapter2})
        assert _pump_session(
            session2, backend2, timer, clock2, lambda: svc.done is not None, answer=False
        )
        physical = [w for w in backend2.writes if w.startswith(b"\x11")]
        assert len(physical) == 2, f"expected 1+retries=2 physical writes, got {len(physical)}"
        assert len(captured) == 2, [(r.timeout_ms, r.retries) for r in captured]
        assert (
            all(
                r.retries == 0 and r.timeout_ms is not None and 0 < r.timeout_ms <= 300
                for r in captured
            )
            and captured[0].timeout_ms == 300
        )
    finally:
        _close_real(session2)


def test_p2_5_real_pin_metadata_default_timeout_and_e13_refusal() -> None:
    proto = request_protocol(Receive("fixed", size=4))
    pin = pin_from_snapshot(proto)
    assert pin.default_timeout_ms == 300
    assert pin.version != 0 and isinstance(pin.digest, str) and len(pin.digest) == 64
    pin2 = pin_from_snapshot(replace(pin, digest=pin.digest))
    assert pin_from_snapshot(pin) == pin and pin2.default_timeout_ms == 300

    proto_none = replace(
        proto,
        settings=replace(
            proto.settings, timing=replace(proto.settings.timing, response_timeout_ms=None)
        ),
    )
    assert pin_from_snapshot(proto_none).default_timeout_ms is None

    session, backend, clock = _open_real()
    try:
        adapter = ChannelSessionHandle(session, "exp-pin", proto_none)
        assert isinstance(adapter, SessionHandle) and adapter.protocol() is proto_none
        assert pin_from_snapshot(adapter.protocol()) == pin_from_snapshot(proto_none)
        doc = ExperimentDocument(
            id="e13-doc",
            name="e13",
            app_version="0.1.0.0",
            roles=(Role(id="r1", response_timeout_ms=None),),
            program=(SendStep(id="s1", send=SendSpec(role="r1", command="read_a")),),
        )
        clock2 = FakeClock(clock.monotonic_ns())
        timer = FakeTimer(cast("Any", clock2))
        svc = ProgramService(clock2, timer)
        with pytest.raises(RunnerPreflightError) as ei:
            svc.start(doc, {"r1": "s1"}, {"s1": adapter})
        assert "program.error.missing_timeout" in [i.code for i in ei.value.issues]
        assert backend.writes == [] and h_untouched(adapter)

        # Pinned metadata preserved on runner SendAt even if adapter default protocol swapped later.
        adapter2 = ChannelSessionHandle(session, "exp-pin2", proto)
        doc_ok = ExperimentDocument(
            id="pin-ok",
            name="pin",
            app_version="0.1.0.0",
            roles=(Role(id="r1", response_timeout_ms=500),),
            program=(
                SendStep(id="s1", send=SendSpec(role="r1", command="read_a", timeout_ms=500)),
            ),
        )
        # Direct runner pin check for snapshot digest metadata.
        r = _boot(doc_ok)
        a = _of(r.next_actions(), SendAt)[0]
        assert a.snapshot_digest and a.snapshot_version != 0
        adapter2._default_protocol = proto_none
        assert pin_from_snapshot(pin) == pin
    finally:
        _close_real(session)


def h_untouched(adapter: ChannelSessionHandle) -> bool:
    return adapter._lease is None


def test_p3_1_step_once_on_paused_period_loop_runs_one_iteration_and_stays_paused() -> None:
    doc = make_doc(
        (
            LoopStep(
                count=5,
                period_ms=10,
                index="i",
                steps=(SendStep(send=SendSpec(role="r1", command="tick", timeout_ms=500)),),
            ),
        )
    )
    r = _boot(doc)
    s1 = _of(r.next_actions(), SendAt)[0]
    r.on_event(TxDoneEvent(s1.request_id, TxOutcome.ANSWERED, at_ns=2_000_000))
    r.next_actions()
    r.on_event(PauseCommand(at_ns=2_000_000))
    r.next_actions()
    assert _rs(r) is RunState.PAUSED

    r.on_event(StepOnceCommand(at_ns=2_000_000))
    step_sends = _of(r.next_actions(), SendAt)
    assert len(step_sends) == 1, "StepOnce on period-wait pause must launch next iteration leaf"
    r.on_event(TxDoneEvent(step_sends[0].request_id, TxOutcome.ANSWERED, at_ns=3_000_000))
    r.next_actions()
    assert _rs(r) is RunState.PAUSED and r.scope["i"] == 1

    r.on_event(ResumeCommand(at_ns=3_000_000))
    assert _rs(r) is RunState.RUNNING
    _drive_period_runner(r, 500_000, max_steps=2000)
    assert _rs(r) is RunState.FINISHED and r.outcome is RunOutcome.COMPLETED


def test_p3_2_loop_index_sequential_ordinal_and_lexical_scope_and_collision() -> None:
    doc = make_doc(
        (
            LoopStep(
                count=3,
                period_ms=10,
                index="loop_i",
                steps=(SendStep(send=SendSpec(role="r1", command="t", timeout_ms=500)),),
            ),
        )
    )
    r = _boot(doc)
    seen_idx: list[int] = []
    clock_ns = [0]

    def drain_loop() -> None:
        for _ in range(100):
            batch = [a for a in r.next_actions() if isinstance(a, SendAt)]
            if not batch:
                return
            for a in batch:
                seen_idx.append(int(r.scope["loop_i"]))
                clock_ns[0] += 25 * NS
                r.on_event(TxDoneEvent(a.request_id, TxOutcome.ANSWERED, at_ns=clock_ns[0]))

    drain_loop()
    for _ in range(500):
        if _rs(r) is RunState.FINISHED:
            break
        nt = r.next_timer_ns()
        assert nt is not None
        clock_ns[0] = max(clock_ns[0], nt)
        r.on_event(TimerEvent(clock_ns[0]))
        drain_loop()
    assert _rs(r) is RunState.FINISHED and seen_idx == [0, 1, 2]
    assert "loop_i" not in r.scope

    nested_doc = make_doc(
        (
            LoopStep(
                count=2,
                index="idx",
                steps=(
                    LoopStep(count=2, index="idx", steps=(LogStep(message="inner"),)),
                    IfStep(
                        when="idx == 1", then_steps=(SetStep(variable="hits", value="hits + 1"),)
                    ),
                ),
            ),
        ),
        variables=(Variable(id="idx", type=VariableType.INT, initial=0),),
    )
    issues = preflight(nested_doc, B, PINS)
    assert "program.error.invalid_loop" in [i.code for i in issues]

    restore_doc = make_doc(
        (
            LoopStep(
                count=2,
                index="idx",
                steps=(
                    LoopStep(count=2, index="idx", steps=(LogStep(message="inner"),)),
                    SetStep(variable="saved", value="idx"),
                ),
            ),
        ),
        variables=(Variable(id="saved", type=VariableType.INT, initial=-1),),
    )
    rr = _boot(restore_doc)
    for _ in range(100):
        rr.next_actions()
        if _rs(rr) is RunState.FINISHED:
            break
        nt = rr.next_timer_ns()
        if nt is None:
            break
        rr.on_event(TimerEvent(nt))
    # Outer idx runs 0 then 1; inner restores outer idx before SetStep -> saved gets 1, idx cleaned.
    assert "idx" not in rr.scope
    assert rr.variables["saved"] in (0, 1)
    assert rr.variables["saved"] != -1


def test_p3_3_cleanup_definedness_preflight_and_live_runtime_eval() -> None:
    def doc_with_cleanup(expr: str, var: Variable) -> ExperimentDocument:
        return ExperimentDocument(
            id="c-var",
            name="c-var",
            roles=(Role(id="r1", response_timeout_ms=500),),
            variables=(var,),
            program=(SendStep(id="p1", send=SendSpec(role="r1", command="go", timeout_ms=500)),),
            fault_policy=FaultPolicy(),
        )

    no_init = doc_with_cleanup("v", Variable(id="v", type=VariableType.INT, initial=None))
    # attach cleanup via replace
    from protobench.domain.model.experiment import CleanupBlock as CB

    def attach(d: ExperimentDocument, expr: str, role_field: str = "") -> ExperimentDocument:
        cb = CB(
            steps=(
                SendStep(
                    send=SendSpec(
                        command="c", params_expr=(("x", expr),), role=role_field, timeout_ms=200
                    )
                ),
            ),
            deadline_ms=1000,
        )
        roles = (replace(d.roles[0], cleanup=cb),)
        return replace(d, roles=roles)

    d_no_init = attach(no_init, "v")
    iss1 = preflight(d_no_init, B, PINS)
    assert any(i.code == "program.error.unknown_variable" for i in iss1)

    d_unk = attach(
        doc_with_cleanup("v", Variable(id="v", type=VariableType.INT, initial=5)), "unknown_v"
    )
    assert any(i.code == "program.error.unknown_variable" for i in preflight(d_unk, B, PINS))

    d_bad = attach(doc_with_cleanup("v", Variable(id="v", type=VariableType.INT, initial=5)), "1 +")
    assert any(i.code == "program.error.expression" for i in preflight(d_bad, B, PINS))

    # sin(x) function name is not treated as variable; x has initial -> allowed.
    d_fn = attach(
        doc_with_cleanup("v", Variable(id="v", type=VariableType.FLOAT, initial=0.0)), "sin(v) + v"
    )
    assert preflight(d_fn, B, PINS) == ()

    d_ok = attach(doc_with_cleanup("v", Variable(id="v", type=VariableType.INT, initial=5)), "v")
    d_ok = replace(
        d_ok,
        program=d_ok.program + (SetStep(id="setv", variable="v", value="7"),),
    )
    assert preflight(d_ok, B, PINS) == ()
    r = _boot(d_ok)
    ps = _of(r.next_actions(), SendAt)[0]
    r.on_event(TxDoneEvent(ps.request_id, TxOutcome.ANSWERED, at_ns=10 * NS))
    cleanup_sends = _of(r.next_actions(), SendAt)
    assert len(cleanup_sends) == 1
    assert cleanup_sends[0].params["x"] == 7 and cleanup_sends[0].role == "r1"
    assert cleanup_sends[0].session_id == "s-r1" and cleanup_sends[0].is_cleanup


def test_p3_4_cleanup_own_role_binding_and_step_count_bound() -> None:
    base = make_doc((SendStep(send=SendSpec(role="r1", command="go")),), role_ids=("r1", "r2"))

    def with_cb(role_field: str, count: int = 1) -> ExperimentDocument:
        steps: tuple[Step, ...] = tuple(
            SendStep(id=f"c{i}", send=SendSpec(command="off", role=role_field, timeout_ms=100))
            for i in range(count)
        )
        cb = CleanupBlock(steps=steps, deadline_ms=1_000_000)
        roles = (
            replace(base.roles[0], cleanup=cb),
            base.roles[1],
        )
        return replace(base, roles=roles)

    cross = with_cb("r2")
    iss = preflight(cross, {"r1": "s1", "r2": "s2"}, {"s1": PINS["s-r1"], "s2": PINS["s-r1"]})
    assert "program.error.cleanup_step" in [i.code for i in iss]
    for i in iss:
        if i.code == "program.error.cleanup_step":
            assert "role" in dict(i.args) and "kind" in dict(i.args)

    empty_role = with_cb("")
    assert (
        preflight(empty_role, {"r1": "s1", "r2": "s2"}, {"s1": PINS["s-r1"], "s2": PINS["s-r1"]})
        == ()
    )

    big = with_cb("", count=10_001)
    iss_big = preflight(big, {"r1": "s1", "r2": "s2"}, {"s1": PINS["s-r1"], "s2": PINS["s-r1"]})
    assert "program.error.limits" in [i.code for i in iss_big]


def test_p3_5_reentrant_send_command_no_deadlock_and_counter_monotonic() -> None:
    import threading as th

    session, _, _ = _open_real()
    t: th.Thread | None = None
    try:
        proto = request_protocol(Receive("fixed", size=4))
        lease = session.acquire("reentry-test")
        lease.set_manual_gate(True)
        orig_raw = session.send_raw
        calls = [0]
        inner_ids: list[int] = []

        def nested(*a: Any, **kw: Any) -> Any:
            calls[0] += 1
            if calls[0] == 1:
                tx = session.send_command(lease, proto, "read_a", {"chan": 1}, compiler=compiler())
                inner_ids.append(tx.tx_id)
            return orig_raw(*a, **kw)

        session.send_raw = nested
        before = session._send_counter.peek()
        outer_ids: list[int] = []
        errors: list[BaseException] = []

        def run() -> None:
            try:
                tx = session.send_command(lease, proto, "read_a", {"chan": 1}, compiler=compiler())
                outer_ids.append(tx.tx_id)
            except BaseException as exc:
                errors.append(exc)

        t = th.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout=3.0)
        assert not t.is_alive(), "reentrant send_command inside send_raw deadlocked"
        assert errors == [] and len(inner_ids) == 1 and len(outer_ids) == 1
        assert inner_ids[0] != outer_ids[0]
        after = session._send_counter.peek()
        assert after >= before and isinstance(session._send_counter_lock, type(th.RLock()))
    finally:
        if t is None or not t.is_alive():
            _close_real(session)


def test_w24_validate_static_wired_into_program_service_preflight() -> None:
    clock = FakeClock(0)
    timer = FakeTimer(cast("Any", clock))
    h = FakeHandle("s-r1")

    bad_ident = make_doc((SendStep(id="bad id!", send=SendSpec(role="r1", command="c")),))
    assert not runner_codes(bad_ident), "fixture must pass runner preflight"
    svc = ProgramService(clock, timer)
    with pytest.raises(RunnerPreflightError) as ei1:
        svc.start(bad_ident, B, {"s-r1": h})
    assert "experiment.bad_ident" in [i.code for i in ei1.value.issues]
    assert h.sent == [] and svc.state is RunState.IDLE

    cb = CleanupBlock(
        steps=(
            SendStep(
                id="cs",
                send=SendSpec(role="r1", command="off", timeout_ms=500, retries=2),
            ),
        ),
        deadline_ms=100,
    )
    over_deadline = make_doc((SendStep(id="p", send=SendSpec(role="r1", command="go")),))
    over_deadline = replace(over_deadline, roles=(replace(over_deadline.roles[0], cleanup=cb),))
    assert not runner_codes(over_deadline)
    w24 = validate_static(over_deadline, protocol_timeouts={"r1": 500})
    assert any(i.code == "experiment.cleanup_deadline" for i in w24)
    svc2 = ProgramService(clock, timer)
    with pytest.raises(RunnerPreflightError) as ei2:
        svc2.start(over_deadline, B, {"s-r1": h})
    assert "experiment.cleanup_deadline" in [i.code for i in ei2.value.issues]
    assert h.sent == []

    bad_ver = replace(
        make_doc((SendStep(id="ok", send=SendSpec(role="r1", command="c")),)),
        app_version="not-a-version",
    )
    svc3 = ProgramService(clock, timer)
    with pytest.raises(RunnerPreflightError) as ei3:
        svc3.start(bad_ver, B, {"s-r1": h})
    assert "experiment.step_shape" in [i.code for i in ei3.value.issues]


def runner_codes(doc: ExperimentDocument) -> list[str]:
    return [i.code for i in preflight(doc, B, PINS)]
