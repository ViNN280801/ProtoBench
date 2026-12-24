"""Unit tests for W28 runner/service/controller fault, Hold, rebind and D16 paths."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

import pytest

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.programs import ChannelSessionHandle, ProgramService
from protobench.application.transport.session import SessionStateError
from protobench.domain.model.experiment import (
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    Monitor,
    OnError,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
    Step,
    WaitStep,
)
from protobench.domain.program.runner import (
    Action,
    AbandonCleanupEvent,
    Cancel,
    CleanupVerdict,
    Done,
    HoldChoice,
    HoldDecisionEvent,
    HoldCommand,
    Log,
    PauseCommand,
    ProgramRunner,
    ProtocolPin,
    RebindRoleEvent,
    ReconnectSession,
    ResumeCommand,
    RunOutcome,
    RunState,
    SendAt,
    SessionStateEvent,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
)
from protobench.domain.transport import ChannelState, SessionClosed, StateChanged, TxStatus
from protobench.domain.validation import issue

from integration.w28_fixtures import PH_PROTOCOL_ID, photometer_protocol
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer


def _of(actions: Iterable[Action], cls: type[Any]) -> list[Any]:
    return [a for a in actions if isinstance(a, cls)]


def _r1_doc(
    program: tuple[Step, ...],
    *,
    policy: FaultPolicy | None = None,
    cleanups: Mapping[str, CleanupBlock | None] | None = None,
    monitors: tuple[Monitor, ...] = (),
) -> ExperimentDocument:
    return ExperimentDocument(
        id="u",
        name="u",
        roles=(
            Role(
                id="r1",
                protocol=ProtocolRef("p"),
                response_timeout_ms=100,
                cleanup=(cleanups or {}).get("r1"),
            ),
        ),
        program=program,
        fault_policy=policy or FaultPolicy(),
        monitors=monitors,
    )


def _start(
    doc: ExperimentDocument, sid: str = "s1", bmap: Mapping[str, str] | None = None
) -> ProgramRunner:
    b = dict(bmap or {"r1": sid})
    return ProgramRunner.start(doc, {sid: ProtocolPin(default_timeout_ms=100)}, 0, bindings=b)


def test_w28_disconnect_hold_reconnect_budget_open_offer_and_held_preserved() -> None:
    cb = CleanupBlock(
        deadline_ms=200,
        steps=(SendStep(id="c_off", send=SendSpec(role="r1", command="off")),),
    )
    step = SendStep(
        id="s", send=SendSpec(role="r1", command="go", timeout_ms=1000), on_error=OnError.HOLD
    )
    mon = Monitor(
        id="m1",
        send=SendSpec(role="r1", command="poll", timeout_ms=15),
        period_ms=20,
        max_misses=1,
    )
    doc = _r1_doc(
        (step,),
        policy=FaultPolicy(
            on_disconnect=FaultAction.HOLD,
            reconnect_wait_ms=100,
            hold_timeout_ms=1000,
            on_hold_timeout=FaultAction.STOP,
        ),
        cleanups={"r1": cb},
        monitors=(mon,),
    )
    r = _start(doc)
    init_acts = r.next_actions()
    s1 = [a for a in init_acts if isinstance(a, SendAt) and not a.is_monitor][0]
    m1 = [a for a in init_acts if isinstance(a, SendAt) and a.is_monitor][0]
    r.on_event(SessionStateEvent("s1", "reconnecting", at_ns=10_000_000))
    r.next_actions()
    st_now = r.state
    assert st_now is RunState.HOLD and r.held_step_id == "s" and r.held_role_id == "r1"
    assert r.disconnected_sessions == frozenset({"s1"})
    first_dl = r.hold_deadline_ns
    assert first_dl == 1_010_000_000

    r.on_event(TimerEvent(110_000_000))
    expired_logs = [
        a
        for a in r.next_actions()
        if isinstance(a, Log) and a.issue and a.issue.code == "program.hold.reconnect_expired"
    ]
    assert len(expired_logs) == 1 and r.hold_deadline_ns == first_dl and r.held_step_id == "s"

    r.on_event(TxDoneEvent(m1.request_id, TxOutcome.TIMEOUT, at_ns=120_000_000))
    r.next_actions()
    assert r.hold_deadline_ns == first_dl and r.held_step_id == "s"
    assert s1.request_id != m1.request_id

    r.on_event(SessionStateEvent("s1", "open", at_ns=130_000_000))
    logs = [a for a in r.next_actions() if isinstance(a, Log)]
    st_after_open = r.state
    assert st_after_open is RunState.HOLD and r.disconnected_sessions == frozenset()
    assert any(a.issue and a.issue.code == "program.hold.reconnected" for a in logs)
    r.on_event(HoldDecisionEvent(HoldChoice.RETRY, at_ns=140_000_000))
    retry_sends = [a for a in r.next_actions() if isinstance(a, SendAt) and not a.is_monitor]
    st_retry = r.state
    assert len(retry_sends) == 1 and retry_sends[0].session_id == "s1"
    assert retry_sends[0].request_id != s1.request_id and st_retry is RunState.RUNNING


def test_w28_d16_disconnected_never_auto_retries_and_disconnect_stop_policy() -> None:
    doc = _r1_doc(
        (SendStep(id="s", send=SendSpec(role="r1", command="c", timeout_ms=500, retries=3)),)
    )
    r = _start(doc)
    s1 = _of(r.next_actions(), SendAt)[0]
    r.on_event(TxDoneEvent(s1.request_id, TxOutcome.ERROR, at_ns=5_000_000, error="disconnected"))
    acts = r.next_actions()
    st_now = r.state
    assert st_now is RunState.HOLD
    assert _of(acts, SendAt) == [], "D16: failed in-flight transaction must never auto-resend"
    assert "s1" in r.disconnected_sessions

    stop_doc = _r1_doc(
        (SendStep(id="s", send=SendSpec(role="r1", command="c", timeout_ms=500)),),
        policy=FaultPolicy(on_disconnect=FaultAction.STOP),
        cleanups={
            "r1": CleanupBlock(
                deadline_ms=200,
                steps=(SendStep(id="c_off", send=SendSpec(role="r1", command="off")),),
            )
        },
    )
    r_stop = _start(stop_doc)
    a1 = _of(r_stop.next_actions(), SendAt)[0]
    r_stop.on_event(
        TxDoneEvent(a1.request_id, TxOutcome.ERROR, at_ns=10_000_000, error="disconnected")
    )
    c_acts = r_stop.next_actions()
    st_stop = r_stop.state
    assert st_stop is RunState.STOPPING and r_stop.held_step_id == ""
    assert _of(c_acts, ReconnectSession) and _of(c_acts, SendAt) == []
    r_stop.on_event(SessionStateEvent("s1", "open", at_ns=12_000_000))
    assert any(x.is_cleanup for x in _of(r_stop.next_actions(), SendAt))


@pytest.mark.parametrize("state", ["stuck", "failed", "closed"])
def test_w28_fault_session_states_enter_hold(state: str) -> None:
    r = _start(_r1_doc((SendStep(id="s", send=SendSpec(role="r1", command="c")),)))
    r.next_actions()
    r.on_event(SessionStateEvent("s1", state, at_ns=10_000_000))
    r.next_actions()
    st_now = r.state
    assert st_now is RunState.HOLD and r.held_step_id == "s"


def test_w28_pure_rebind_refusal_switch_pin_journal_and_retry_on_new_session() -> None:
    doc = _r1_doc((SendStep(id="s", send=SendSpec(role="r1", command="c", timeout_ms=100)),))
    r = _start(doc, "s_old", {"r1": "s_old"})
    s_old = _of(r.next_actions(), SendAt)[0]
    r.on_event(TxDoneEvent(s_old.request_id, TxOutcome.TIMEOUT, at_ns=10_000_000))
    r.next_actions()
    st_hold = r.state
    assert st_hold is RunState.HOLD

    r.on_event(RebindRoleEvent("r1", "s_new", at_ns=11_000_000, compatible=False, reason="bad_sig"))
    acts_bad = r.next_actions()
    st_bad = r.state
    assert st_bad is RunState.HOLD and r.bindings["r1"] == "s_old"
    assert any(e.kind == "rebind_refused" for e in r.journal)
    assert any(
        a.issue and a.issue.code == "program.hold.rebind_refused" for a in _of(acts_bad, Log)
    )

    pin = ProtocolPin(version=3, digest="new_digest", default_timeout_ms=250)
    r.on_event(RebindRoleEvent("r1", "s_new", at_ns=12_000_000, pin=pin, compatible=True))
    acts_ok = r.next_actions()
    assert r.bindings["r1"] == "s_new" and r.pinned_snapshots["s_new"].digest == "new_digest"
    rebound_logs = [
        a for a in _of(acts_ok, Log) if a.issue and a.issue.code == "program.hold.rebound"
    ]
    assert len(rebound_logs) == 1
    args = dict(rebound_logs[0].issue.args)
    assert args["old_session"] == "s_old" and args["new_session"] == "s_new"
    assert any(
        e.kind == "rebind" and "s_old" in e.detail and "s_new" in e.detail for e in r.journal
    )

    r.on_event(HoldDecisionEvent(HoldChoice.RETRY, at_ns=13_000_000))
    s_new = _of(r.next_actions(), SendAt)
    st_after_retry = r.state
    assert len(s_new) == 1 and s_new[0].session_id == "s_new"
    assert s_new[0].snapshot_digest == "new_digest" and st_after_retry is RunState.RUNNING
    r.on_event(RebindRoleEvent("r1", "s_third", at_ns=14_000_000, compatible=True))
    assert r.bindings["r1"] == "s_new" and r.state is RunState.RUNNING
    assert issue("program.hold.rebind_refused", role="r1", reason="x").code == (
        "program.hold.rebind_refused"
    )


def test_w28_rebind_updates_role_monitors() -> None:
    mon = Monitor(id="m1", send=SendSpec(role="r1", command="poll", timeout_ms=50), period_ms=100)
    doc = _r1_doc((SendStep(id="s", send=SendSpec(role="r1", command="c")),), monitors=(mon,))
    r = _start(doc)
    r.next_actions()
    r.on_event(HoldCommand(at_ns=1_000_000))
    r.on_event(RebindRoleEvent("r1", "s_new", at_ns=2_000_000, compatible=True))
    acts = r.next_actions()
    mon_sends = [a for a in _of(acts, SendAt) if a.is_monitor]
    assert mon_sends and all(a.session_id == "s_new" for a in mon_sends)


def test_w28_second_stop_emergency_and_abandon_requires_explicit_event() -> None:
    cb = CleanupBlock(
        deadline_ms=10_000,
        steps=(SendStep(id="c_lamp", send=SendSpec(role="r1", command="lamp_off")),),
    )
    doc = _r1_doc(
        (SendStep(id="s", send=SendSpec(role="r1", command="go", timeout_ms=5000)),),
        cleanups={"r1": cb},
    )
    r = _start(doc)
    s1 = _of(r.next_actions(), SendAt)[0]
    r.on_event(StopCommand(at_ns=10_000_000, emergency=False))
    st_grace = r.state
    assert r.stop_pending and st_grace is RunState.RUNNING
    r.on_event(StopCommand(at_ns=20_000_000, emergency=False))
    acts = r.next_actions()
    st_stop = r.state
    assert st_stop is RunState.STOPPING
    assert any(isinstance(x, Cancel) and x.request_id == s1.request_id for x in acts)
    assert any(isinstance(x, SendAt) and x.is_cleanup for x in acts)
    r.on_event(StopCommand(at_ns=30_000_000, emergency=False))
    st_second = r.state
    assert st_second is RunState.STOPPING
    r.on_event(AbandonCleanupEvent(at_ns=40_000_000))
    done = _of(r.next_actions(), Done)
    st_fin = r.state
    assert st_fin is RunState.FINISHED and done and done[0].outcome is RunOutcome.STOPPED
    assert r.verdicts["r1"] is CleanupVerdict.FAILED and "lamp_off" in r.unconfirmed["r1"]


def test_w28_cleanup_unreachable_role_emits_reconnect_once_and_no_cleanup_send() -> None:
    cb = CleanupBlock(
        deadline_ms=150,
        steps=(SendStep(id="c_lamp", send=SendSpec(role="r1", command="lamp_off")),),
    )
    doc = _r1_doc(
        (SendStep(id="s", send=SendSpec(role="r1", command="go", timeout_ms=100)),),
        policy=FaultPolicy(hold_timeout_ms=50, on_hold_timeout=FaultAction.STOP),
        cleanups={"r1": cb},
    )
    r = _start(doc)
    r.next_actions()
    r.on_event(SessionStateEvent("s1", "closed", at_ns=5_000_000))
    r.next_actions()
    st_hold = r.state
    assert st_hold is RunState.HOLD
    r.on_event(TimerEvent(56_000_000))
    cleanup_acts = r.next_actions()
    st_stop = r.state
    assert st_stop is RunState.STOPPING
    assert _of(cleanup_acts, ReconnectSession) and _of(cleanup_acts, SendAt) == []
    r.on_event(TimerEvent(57_000_000))
    assert _of(r.next_actions(), SendAt) == []
    r.on_event(TimerEvent(206_000_000))
    done = _of(r.next_actions(), Done)
    assert done and r.verdicts["r1"] is CleanupVerdict.NOT_REACHABLE
    assert str(r.verdicts["r1"]) == "not reachable"


class _RebindHandle(FakeHandle):
    def __init__(self, session_id: str, proto: object, *, reconnect_ok: bool = True) -> None:
        super().__init__(session_id, auto_status=None)
        self.current_snap = proto
        self.reconnect_ok = reconnect_ok
        self.reconnect_calls = 0
        self.begin_calls = 0

    def begin_run(self) -> None:
        self.begin_calls += 1

    def reconnect(self) -> bool:
        self.reconnect_calls += 1
        return self.reconnect_ok


class _BeginFailHandle(_RebindHandle):
    def begin_run(self) -> None:
        raise RuntimeError("lease busy")


def _svc_doc() -> ExperimentDocument:
    return ExperimentDocument(
        id="svc",
        name="svc",
        roles=(
            Role(
                id="ph",
                protocol=ProtocolRef(PH_PROTOCOL_ID),
                response_timeout_ms=100,
                cleanup=CleanupBlock(
                    deadline_ms=200,
                    steps=(SendStep(id="c_lamp", send=SendSpec(role="ph", command="lamp_off")),),
                ),
            ),
        ),
        program=(
            SendStep(id="s1", send=SendSpec(role="ph", command="start", timeout_ms=100)),
            SendStep(id="s2", send=SendSpec(role="ph", command="measure", timeout_ms=100)),
        ),
    )


def test_w28_service_manual_gate_rebind_and_reconnect_hooks() -> None:
    proto = photometer_protocol()
    bad_proto = photometer_protocol("w28_bad_ph", compatible=False)
    doc = _svc_doc()
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    h1 = _RebindHandle("s_old", proto, reconnect_ok=True)
    h2 = _RebindHandle("s_new", proto)
    hb = _RebindHandle("s_bad", bad_proto)
    hfail = _BeginFailHandle("s_fail", proto)
    plain = FakeHandle("s_plain")
    svc = ProgramService(clock, timer)
    assert not svc.can_send_manual("ph")
    svc.start(doc, {"ph": "s_old"}, {"s_old": h1, "s_new": h2, "s_plain": plain})
    assert h1.begin_calls == 1
    assert not svc.reconnect_session_for_role("s_plain")
    with pytest.raises(SessionStateError):
        svc.send_manual("ph", "lamp_off")
    svc.on_event(PauseCommand(clock.now_ns))
    assert svc.can_send_manual("ph")
    mtx = svc.send_manual("ph", "lamp_off", timeout_ms=50)
    assert h1.sent[-1].command_id == "lamp_off" and mtx is not None
    svc.on_event(ResumeCommand(clock.now_ns))
    assert not svc.can_send_manual("ph")

    assert not svc.rebind_role("ph", "s_new", h2)[0]
    h1.txs[0].finish(TxStatus.ANSWERED, {})
    timer.advance_to(clock.now_ns)
    measure_call = next(c for c in h1.sent if c.command_id == "measure")
    measure_call.tx.finish(TxStatus.TIMEOUT, {})
    timer.advance_to(clock.now_ns)
    st_hold = svc.state
    assert st_hold is RunState.HOLD
    ok_b, iss_b = svc.rebind_role("ph", "s_bad", hb, retry=True)
    st_b = svc.state
    assert not ok_b and iss_b and st_b is RunState.HOLD
    ok_f, _ = svc.rebind_role("ph", "s_fail", hfail, retry=True)
    st_f = svc.state
    assert not ok_f and st_f is RunState.HOLD
    ok_ghost, _ = svc.rebind_role("ghost_role", "s_new", h2)
    assert not ok_ghost

    ok_rebind, _ = svc.rebind_role("ph", "s_new", h2, retry=True)
    assert ok_rebind and svc.runner is not None
    assert svc.runner.bindings["ph"] == "s_new"
    assert svc.handle_for_session("s_new") is h2
    assert h2.begin_calls >= 1
    assert svc.handle_for_session("s_old") is None
    assert svc.reconnect_session_for_role("ph") is True and h2.reconnect_calls == 1
    h2.reconnect_ok = False
    assert not svc.reconnect_session_for_role("ph")
    assert not svc.reconnect_session_for_role("missing_role")
    svc.close()
    svc.close()


def test_w28_controller_rebind_abandon_and_views() -> None:
    proto = photometer_protocol()
    doc = ExperimentDocument(
        id="ctl",
        name="ctl",
        roles=(
            Role(
                id="ph",
                protocol=ProtocolRef(PH_PROTOCOL_ID),
                response_timeout_ms=100,
                cleanup=CleanupBlock(
                    deadline_ms=500,
                    steps=(SendStep(id="c_lamp", send=SendSpec(role="ph", command="lamp_off")),),
                ),
            ),
        ),
        program=(SendStep(id="m", send=SendSpec(role="ph", command="measure", timeout_ms=50)),),
        fault_policy=FaultPolicy(hold_timeout_ms=0),
    )
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    h_old = _RebindHandle("s_old", proto)
    h_new = _RebindHandle("s_new", proto)
    ctl = ProgramRunController(clock, timer)
    assert ctl.held_role_id == "" and ctl.held_step_id == "" and ctl.cleanup_stage_info == (0, 0)
    assert not ctl.rebind_role("ph", "s_missing_sess")
    assert not ctl.abandon_cleanup()
    assert not ctl.can_send_manual("ph")
    assert ctl.start(doc, {"ph": "s_old"}, {"s_old": h_old, "s_new": h_new})
    timer.advance_to(clock.now_ns + 60_000_000)
    st_hold = ctl.state
    assert st_hold is RunState.HOLD and ctl.held_role_id == "ph" and ctl.held_step_id == "m"
    sp0 = ctl.stop_pending
    assert ctl.hold_deadline_ns is None and not sp0
    assert ctl.rebind_role("ph", "s_new") is True
    assert ctl.bindings["ph"] == "s_new" and ctl.last_rebind_issues == ()
    assert ctl.reconnect_role() is True and h_new.reconnect_calls == 1
    assert ctl.reconnect_role("ph") is True
    ctl.stop(emergency=True)
    st_stop = ctl.state
    sp1 = ctl.stop_pending
    assert st_stop is RunState.STOPPING and sp1
    ok_ab = ctl.abandon_cleanup()
    assert ok_ab is True
    _st2 = ctl.state
    assert _st2 is RunState.FINISHED
    assert ctl.role_state("ph") == "unsafe" and "lamp_off" in ctl.unconfirmed["ph"]
    ctl.force_release_handles()
    ctl.close()


def test_w28_controller_disconnect_lookup_and_can_send_manual_paths() -> None:
    proto = photometer_protocol()
    doc = replace(
        _r1_doc((SendStep(id="s", send=SendSpec(role="r1", command="go", timeout_ms=50)),)),
        roles=(
            Role(
                id="r1",
                protocol=ProtocolRef(PH_PROTOCOL_ID),
                response_timeout_ms=50,
                cleanup=CleanupBlock(
                    deadline_ms=100,
                    steps=(SendStep(id="c_lamp", send=SendSpec(role="r1", command="lamp_off")),),
                ),
            ),
        ),
    )
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    h = _RebindHandle("s1", proto)
    ctl = ProgramRunController(clock, timer)
    assert ctl.start(doc, {"r1": "s1"}, {"s1": h})
    ctl.service.on_event(SessionStateEvent("s1", "closed", clock.now_ns))
    st_hold = ctl.state
    assert st_hold is RunState.HOLD and ctl.disconnected_sessions == frozenset({"s1"})
    assert ctl.reconnect_role("r1") is True
    assert ctl.can_send_manual("r1")
    tx = ctl.send_manual("r1", "lamp_off")
    assert tx is not None and h.sent[-1].command_id == "lamp_off"
    ctl.stop(emergency=True)


def test_w28_extra_runner_rebind_step_lookup_and_disconnect_during_graceful_stop() -> None:
    from protobench.domain.model.experiment import (
        Branch,
        ParallelStep,
        Series,
        SeriesSource,
        SettleStep,
    )

    par = ParallelStep(
        id="par",
        timeout_ms=500,
        branches=(
            Branch(
                id="b1",
                steps=(SendStep(id="p1", send=SendSpec(role="r1", command="a", timeout_ms=200)),),
            ),
            Branch(
                id="b2",
                steps=(SendStep(id="p2", send=SendSpec(role="r2", command="b", timeout_ms=200)),),
            ),
        ),
    )
    doc = ExperimentDocument(
        id="pp",
        name="pp",
        roles=(Role(id="r1", response_timeout_ms=200), Role(id="r2", response_timeout_ms=200)),
        program=(par,),
        fault_policy=FaultPolicy(hold_timeout_ms=5000),
    )
    r = ProgramRunner.start(
        doc, {"s1": ProtocolPin(), "s2": ProtocolPin()}, 0, bindings={"r1": "s1", "r2": "s2"}
    )
    r.next_actions()
    r.on_event(SessionStateEvent("s2", "failed", at_ns=5_000_000))
    st_r = r.state
    assert st_r is RunState.HOLD and r.held_step_id == "par"
    assert r.held_role_id in ("r1", "r2")

    s_doc = ExperimentDocument(
        id="ss",
        name="ss",
        roles=(Role(id="r1", response_timeout_ms=100),),
        program=(
            SettleStep(
                id="st",
                value="x",
                tolerance=0.5,
                target="10",
                timeout_ms=500,
                hold_ms=10,
                sample=SendSpec(role="r1", command="poll", timeout_ms=50),
                period_ms=50,
                min_samples=2,
                max_gap_ms=100,
            ),
        ),
        series=(Series(id="x", source=SeriesSource("r1", "poll", "v")),),
    )
    rs = ProgramRunner.start(
        s_doc, {"s1": ProtocolPin(default_timeout_ms=100)}, 0, bindings={"r1": "s1"}
    )
    rs.next_actions()
    rs.on_event(SessionStateEvent("s1", "closed", at_ns=3_000_000))
    st_rs = rs.state
    assert st_rs is RunState.HOLD and rs.held_step_id == "st"

    g_doc = _r1_doc(
        (SendStep(id="gs", send=SendSpec(role="r1", command="go", timeout_ms=1000)),),
        cleanups={
            "r1": CleanupBlock(
                deadline_ms=200,
                steps=(SendStep(id="gc", send=SendSpec(role="r1", command="lamp_off")),),
            )
        },
    )
    rg = _start(g_doc)
    g1 = _of(rg.next_actions(), SendAt)[0]
    rg.on_event(StopCommand(at_ns=5_000_000, emergency=False))
    rg.next_actions()
    assert rg.stop_pending
    rg.on_event(TxDoneEvent(g1.request_id, TxOutcome.ERROR, at_ns=6_000_000, error="disconnected"))
    acts_g = rg.next_actions()
    st_g = rg.state
    assert st_g is RunState.STOPPING
    assert _of(acts_g, ReconnectSession) and _of(acts_g, SendAt) == []
    rg.on_event(SessionStateEvent("s1", "open", at_ns=7_000_000))
    assert any(x.is_cleanup for x in _of(rg.next_actions(), SendAt))


class _MiniTx:
    def __init__(self) -> None:
        self.tx_id = 99
        self.status = TxStatus.ANSWERED
        self.decoded: tuple[Any, ...] = ()
        self.sent_at_ns = 1
        self.received_at_ns = 2

    def on_done(self, cb: Any) -> None:
        cb(self)

    def cancel(self) -> None:
        pass


class _MiniLease:
    def __init__(self) -> None:
        self.released = False

    def set_manual_gate(self, _o: bool) -> None:
        pass

    def release(self) -> None:
        self.released = True


class _MiniSessionObj:
    def __init__(self) -> None:
        self.session_id = "cs_extra"
        self.state = ChannelState.OPEN
        self.open_calls = 0
        self.reconnect_calls = 0
        self.fail_reconnect = False
        self._listeners: list[Any] = []
        self.sent_cmds: list[str] = []
        self.all_cmds: list[str] = []

    def acquire(self, owner: str) -> Any:
        return _MiniLease()

    def set_experiment_running(self, running: bool) -> None:
        pass

    def open(self) -> None:
        self.open_calls += 1
        self.state = ChannelState.OPEN

    def reconnect(self) -> None:
        if self.fail_reconnect:
            raise SessionStateError("channel.error.invalid_state")
        self.reconnect_calls += 1
        self.state = ChannelState.RECONNECTING

    def subscribe(self, _kinds: Any, listener: Any) -> Any:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def send_command(self, _l: Any, _p: Any, command_id: str, *_a: Any, **_k: Any) -> Any:
        self.all_cmds.append(command_id)
        if command_id == "lamp_off":
            self.sent_cmds.append(command_id)
        return _MiniTx()


def test_w28_extra_channel_session_handle_reconnect_manual_and_state() -> None:
    proto = photometer_protocol()
    fs = _MiniSessionObj()
    adapter = ChannelSessionHandle(fs, "owner-x", proto)  # type: ignore[arg-type]
    assert adapter.reconnect() is True and fs.reconnect_calls == 1
    fs.state = ChannelState.RECONNECTING
    assert adapter.reconnect() is True and fs.reconnect_calls == 1
    fs.state = ChannelState.CLOSED
    assert adapter.reconnect() is True and fs.open_calls == 1
    fs.state = ChannelState.OPEN
    fs.fail_reconnect = True
    assert not adapter.reconnect()

    states: list[str] = []
    unsub = adapter.subscribe_state(states.append)
    for cb in fs._listeners:
        cb(StateChanged(ChannelState.OPEN))
        cb(SessionClosed())
    assert states == ["open", "closed"]
    unsub()

    adapter.send_manual("lamp_off", {}, timeout_ms=50)
    assert fs.sent_cmds == ["lamp_off"]

    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    svc = ProgramService(clock, timer)
    svc.start(_svc_doc(), {"ph": "cs_extra"}, {"cs_extra": adapter})
    svc.on_event(PauseCommand(clock.now_ns))
    tx = svc.send_manual("ph", "lamp_off")
    assert tx is not None and fs.sent_cmds == ["lamp_off", "lamp_off"]
    assert "start" in fs.all_cmds
    svc.close()


def test_w28_extra_service_send_manual_missing_handle() -> None:
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    svc2 = ProgramService(clock, timer)
    svc2.start(_svc_doc(), {"ph": "s_absent"}, {})
    if svc2.state in (RunState.RUNNING, RunState.PAUSED, RunState.HOLD):
        svc2.on_event(PauseCommand(clock.now_ns))
        if svc2.can_send_manual("ph"):
            with pytest.raises(SessionStateError):
                svc2.send_manual("ph", "lamp_off")


def test_w28_extra_controller_handle_lookup_and_reconnect_fallback() -> None:
    proto = photometer_protocol()
    doc = ExperimentDocument(
        id="clook",
        name="clook",
        roles=(
            Role(
                id="ph",
                protocol=ProtocolRef(PH_PROTOCOL_ID),
                response_timeout_ms=50,
                cleanup=CleanupBlock(
                    deadline_ms=200,
                    steps=(SendStep(id="c1", send=SendSpec(role="ph", command="lamp_off")),),
                ),
            ),
        ),
        program=(
            WaitStep(id="w1", duration_ms=5000),
            SendStep(id="m", send=SendSpec(role="ph", command="measure", timeout_ms=50)),
        ),
    )
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    h = _RebindHandle("s_actual", proto)
    ctl = ProgramRunController(clock, timer)
    assert not ctl.reconnect_role()
    assert ctl.start(doc, {"ph": "s_actual"}, {"ph": h})
    timer.advance_to(clock.now_ns + 1_000_000)
    ctl.service.on_event(HoldCommand(clock.now_ns))
    assert ctl.state == RunState.HOLD and ctl.held_role_id == ""
    ctl.service.on_event(SessionStateEvent("s_actual", "closed", clock.now_ns + 1_000_000))
    timer.advance_to(clock.now_ns + 2_000_000)
    assert ctl.disconnected_sessions == frozenset({"s_actual"})
    assert ctl.reconnect_role() is True and h.reconnect_calls == 1
    ctl.stop(emergency=True)
    timer.advance_to(clock.now_ns + 10_000_000)
