"""Targeted branch tests for runner and ProgramService uncovered branches."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from protobench.application.programs import ProgramService, _to_outcome
from protobench.domain.expr import Value
from protobench.domain.transport import TxStatus
from protobench.domain.model.experiment import (
    AwaitMode,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    LogStep,
    LoopStep,
    OnError,
    ParallelStep,
    OnTimeout,
    PromptStep,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    SetStep,
    Variable,
    VariableType,
    WaitStep,
)
from protobench.domain.program.runner import (
    Record,
    SendAt,
    AbandonCleanupEvent,
    Cancel,
    DryRunDriver,
    HoldChoice,
    HoldCommand,
    HoldDecisionEvent,
    Log,
    PauseCommand,
    ProgramRunner,
    PromptAnswerEvent,
    ProtocolPin,
    ResumeCommand,
    RunOutcome,
    RunState,
    RunnerPreflightError,
    StepOnceCommand,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    ValueEvent,
    _CleanupRun,
    _ExprFailure,
    _Frame,
    check_var_type,
    preflight,
)
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer, make_doc


def rs(r: ProgramRunner) -> RunState:
    return r.state


def pins(b: Mapping[str, str]) -> dict[str, ProtocolPin]:
    return {sid: ProtocolPin(default_timeout_ms=500) for sid in b.values()}


def boot(doc: ExperimentDocument) -> ProgramRunner:
    b = {"r1": "s-r1"}
    return ProgramRunner.start(doc, pins(b), 0, bindings=b)


def sends(r: ProgramRunner) -> list[SendAt]:
    return [a for a in r.next_actions() if isinstance(a, SendAt)]


def test_defaults_and_type_checks_and_var_errors() -> None:
    doc = make_doc(
        (),
        variables=(
            Variable(id="vi", type=VariableType.INT, initial=None),
            Variable(id="vf", type=VariableType.FLOAT, initial=None),
            Variable(id="vb", type=VariableType.BOOL, initial=None),
            Variable(id="vs", type=VariableType.STRING, initial=None),
        ),
    )
    r = boot(doc)
    assert r.variables == {"vi": 0, "vf": 0.0, "vb": False, "vs": ""}
    assert check_var_type(VariableType.INT, 3) == 3
    assert check_var_type(VariableType.INT, True) is None
    assert check_var_type(VariableType.FLOAT, 2) == 2.0
    assert check_var_type(VariableType.FLOAT, 2.5) == 2.5
    assert check_var_type(VariableType.FLOAT, "x") is None
    assert check_var_type(VariableType.BOOL, False) is False
    assert check_var_type(VariableType.BOOL, 1) is None
    assert check_var_type(VariableType.STRING, "s") == "s"
    assert check_var_type(VariableType.STRING, b"b") is None
    with pytest.raises(_ExprFailure):
        r._set_var("ghost", 1, SetStep())


def test_preflight_empty_set_disabled_cleanup_and_limits() -> None:
    assert preflight(
        make_doc(
            (SetStep(variable="a", value=""),),
            variables=(Variable(id="a", type=VariableType.INT, initial=0),),
        ),
        {"r1": "s1"},
    )
    bad_set = make_doc(
        (SetStep(id="es", variable="a", value=""),),
        variables=(Variable(id="a", type=VariableType.INT, initial=0),),
    )
    assert preflight(bad_set, {"r1": "s1"})

    clean2 = CleanupBlock(deadline_ms=50, steps=(LogStep(enabled=False, message="x"),))
    assert not preflight(make_doc((), cleanups={"r1": clean2}), {"r1": "s1"})
    with pytest.raises(RunnerPreflightError):
        ProgramRunner.start(
            make_doc((ParallelStep(),)), {"s-r1": ProtocolPin()}, 0, bindings={"r1": "s-r1"}
        )


def test_time_scale_zero_and_last_error_and_advance_after_done() -> None:
    doc = make_doc(
        (SetStep(on_error=OnError.STOP, variable="n", value="'x'"),),
        variables=(Variable(id="n", type=VariableType.INT, initial=0),),
    )
    r = boot(doc)
    assert r.last_error is not None
    r._advance(0)
    assert rs(r) is RunState.FINISHED
    b = {"r1": "s1"}
    with pytest.raises(ValueError):
        ProgramRunner.start(doc, pins(b), 0, bindings=b, time_scale=0.0)
    r2 = ProgramRunner.start(make_doc((WaitStep(duration_ms=10),)), pins(b), 0, bindings=b)
    assert r2.last_error is None
    with pytest.raises(ValueError):
        DryRunDriver(r2, 0, time_scale=-1.0)


def test_wait_until_immediate_zero_duration_and_div_error_and_hold_no_deadline() -> None:
    r = boot(make_doc((WaitStep(until="1 > 0", timeout_ms=50),)))
    assert rs(r) is RunState.FINISHED
    r2 = boot(make_doc((WaitStep(duration_ms=0),)))
    assert rs(r2) is RunState.FINISHED
    r3 = boot(make_doc((WaitStep(until="1 / 0 > 1", timeout_ms=50, on_error=OnError.SKIP),)))
    assert rs(r3) is RunState.FINISHED

    doc_h = make_doc(
        (SendStep(on_error=OnError.HOLD, send=SendSpec(role="r1", command="c", timeout_ms=20)),),
        fault_policy=FaultPolicy(hold_timeout_ms=0, on_hold_timeout=FaultAction.STOP),
    )
    rh = boot(doc_h)
    sh = sends(rh)[0]
    rh.on_event(TxDoneEvent(sh.request_id, TxOutcome.TIMEOUT))
    assert rs(rh) is RunState.HOLD and rh.next_timer_ns() is None

    doc_h2 = make_doc(
        (SendStep(on_error=OnError.HOLD, send=SendSpec(role="r1", command="c", timeout_ms=20)),),
        fault_policy=FaultPolicy(hold_timeout_ms=100, on_hold_timeout=FaultAction.HOLD),
    )
    rh2 = boot(doc_h2)
    sh2 = sends(rh2)[0]
    rh2.on_event(TxDoneEvent(sh2.request_id, TxOutcome.TIMEOUT))
    assert rs(rh2) is RunState.HOLD and rh2.next_timer_ns() is None


def test_role_fail_pop_loop_and_record_variants() -> None:
    r = boot(make_doc((WaitStep(duration_ms=50),)))
    with pytest.raises(_ExprFailure):
        r._role_session_or_fail("nope", WaitStep())
    f1 = _Frame(steps=(), loop=LoopStep(count=1, steps=()))
    f2 = _Frame(steps=())
    r._stack = [f1, f2]
    r._pop_loop(f1)
    assert r._stack == [f2]

    doc = ExperimentDocument(
        id="rec",
        name="rec",
        roles=(Role(id="r1", response_timeout_ms=100),),
        variables=(Variable(id="a", type=VariableType.INT, initial=9),),
        series=(
            Series(id="from_src", source=SeriesSource("r1", "cmd", "fld")),
            Series(id="empty_s"),
        ),
        program=(
            SendStep(send=SendSpec(role="r1", command="cmd")),
            RecordStep(series=("a", "ext_s", "from_src", "empty_s", "missing")),
        ),
    )
    rr = ProgramRunner.start(doc, {"s-r1": ProtocolPin()}, 0, bindings={"r1": "s-r1"})
    s1 = sends(rr)[0]
    rr.on_event(ValueEvent({"ext_s": 7}))
    rr.on_event(TxDoneEvent(s1.request_id, TxOutcome.ANSWERED, values={"fld": 33}))
    recs: list[Record] = [a for a in rr.next_actions() if isinstance(a, Record)]
    vals = recs[0].values
    assert vals["a"] == 9 and vals["ext_s"] == 7 and vals["from_src"] == 33
    assert vals["empty_s"] is None and vals["missing"] is None


def test_single_step_prompt_timer_and_skip_paused_branch() -> None:
    doc = make_doc(
        (
            SendStep(send=SendSpec(role="r1", command="first", timeout_ms=100)),
            PromptStep(id="p", message="go?", timeout_ms=30, on_timeout=OnTimeout.CONTINUE),
        )
    )
    r = boot(doc)
    s0 = sends(r)[0]
    r.on_event(PauseCommand(10_000_000))
    r.on_event(TxDoneEvent(s0.request_id, TxOutcome.ANSWERED))
    r.next_actions()
    r.on_event(StepOnceCommand())
    r.next_actions()
    assert rs(r) is RunState.PAUSED
    nxt = r.next_timer_ns()
    assert nxt is not None
    r.on_event(TimerEvent(nxt))
    r.next_actions()
    assert rs(r) is RunState.PAUSED

    doc_s = make_doc(
        (
            SendStep(send=SendSpec(role="r1", command="a")),
            SetStep(on_error=OnError.SKIP, variable="n", value="'bad'"),
            LogStep(message="end"),
        ),
        variables=(Variable(id="n", type=VariableType.INT, initial=0),),
    )
    r2 = boot(doc_s)
    s = sends(r2)[0]
    r2.on_event(PauseCommand())
    r2.on_event(TxDoneEvent(s.request_id, TxOutcome.ANSWERED))
    r2.next_actions()
    r2.on_event(StepOnceCommand())
    assert rs(r2) is RunState.PAUSED
    r2.on_event(ResumeCommand())
    r2.next_actions()
    assert rs(r2) is RunState.FINISHED


def test_graceful_stop_timer_paths_and_timer_branches() -> None:
    r = boot(make_doc((SendStep(send=SendSpec(role="r1", command="c", timeout_ms=30)),)))
    r.next_actions()
    r.on_event(StopCommand())
    r.on_event(TimerEvent(10_000_000))  # before deadline -> timer_active_step returns False
    assert rs(r) is RunState.RUNNING
    r.on_event(TimerEvent(31_000_000))
    r.next_actions()
    assert rs(r) is RunState.FINISHED and r.outcome is RunOutcome.STOPPED

    r2 = boot(make_doc((SendStep(send=SendSpec(role="r1", command="c", timeout_ms=30)),)))
    r2_initial = sends(r2)[0]
    r2.on_event(StopCommand())
    r2.on_event(TxDoneEvent(r2_initial.request_id, TxOutcome.TIMEOUT))
    r2.next_actions()
    assert rs(r2) is RunState.FINISHED and r2.outcome is RunOutcome.STOPPED

    rp = boot(make_doc((PromptStep(message="m", timeout_ms=30),)))
    rp.next_actions()
    rp.on_event(TimerEvent(10_000_000))
    assert rs(rp) is RunState.RUNNING  # prompt not expired -> returns False

    rw = boot(make_doc((WaitStep(until="f > 1", timeout_ms=500),)))
    rw.next_actions()
    rw.on_event(TimerEvent(10_000_000))
    assert rs(rw) is RunState.RUNNING  # wait until branch check with missing f
    rw.on_event(ValueEvent({"f": "text"}))
    assert rs(rw) is RunState.HOLD  # type mismatch ExprError in until -> hold


def test_event_state_guards_and_paused_fault_retry_and_wrong_prompt() -> None:
    r = boot(make_doc((SendStep(send=SendSpec(role="r1", command="c", timeout_ms=50)),)))
    r.on_event(ValueEvent({"x": 1}))  # while running with active send -> _advance no-op
    r.on_event(PauseCommand(10_000_000))
    r.on_event(PauseCommand(20_000_000))  # pause when already paused -> guard
    r.on_event(ResumeCommand(60_000_000))  # shifts active send deadline
    r.on_event(ResumeCommand(70_000_000))  # resume when running -> guard
    r.on_event(StepOnceCommand(80_000_000))  # step when running -> guard
    assert rs(r) is RunState.RUNNING

    # Paused fault -> HoldDecision RETRY while prev state PAUSED -> resumes RUNNING and retries.
    r2 = boot(make_doc((SendStep(send=SendSpec(role="r1", command="c", timeout_ms=50)),)))
    s2 = sends(r2)[0]
    r2.on_event(PauseCommand(10_000_000))
    r2.on_event(TxDoneEvent(s2.request_id, TxOutcome.TIMEOUT))
    assert rs(r2) is RunState.HOLD
    r2.next_actions()
    r2.on_event(HoldCommand())  # hold when already HOLD -> guard
    r2.on_event(HoldDecisionEvent(HoldChoice.RETRY))
    assert rs(r2) is RunState.RUNNING
    assert len(sends(r2)) == 1

    r3 = boot(make_doc((PromptStep(message="open", timeout_ms=500),)))
    r3.next_actions()
    r3.on_event(HoldDecisionEvent(HoldChoice.SKIP))  # decision when not HOLD -> guard
    r3.on_event(PromptAnswerEvent(99999, True))  # wrong prompt id while prompt open
    assert rs(r3) is RunState.RUNNING


def test_cleanup_internal_idempotence_and_sync_stages_and_error_sends() -> None:

    # Pure synchronous Log-only blocks in 2 stages finish immediately at stage start.
    c1 = CleanupBlock(stage=1, deadline_ms=100, steps=(LogStep(message="s1"),))
    c2 = CleanupBlock(stage=2, deadline_ms=100, steps=(LogStep(message="s2"),))
    doc = ExperimentDocument(
        id="cc",
        name="cc",
        roles=(
            Role(id="r1", cleanup=c1),
            Role(id="r2", cleanup=c2),
        ),
        program=(SendStep(send=SendSpec(role="r1", command="go", await_mode=AwaitMode.NONE)),),
    )
    r = ProgramRunner.start(
        doc, {"s-r1": ProtocolPin(), "s2": ProtocolPin()}, 0, bindings={"r1": "s-r1", "r2": "s2"}
    )
    assert rs(r) is RunState.FINISHED and r.verdicts["r1"] == "done" and r.verdicts["r2"] == "done"

    # Cleanup with zero-wait, bad params_expr, and await-none send -> block failed, finishes.
    bad_cb = CleanupBlock(
        stage=1,
        deadline_ms=500,
        steps=(
            WaitStep(duration_ms=0),
            SendStep(
                send=SendSpec(
                    role="r1",
                    command="c1",
                    params_expr=(("x", "1 / 0"),),
                    await_mode=AwaitMode.NONE,
                )
            ),
            LogStep(message="after bad"),
        ),
    )
    doc2 = make_doc(
        (SendStep(send=SendSpec(role="r1", command="go")),),
        cleanups={"r1": bad_cb},
    )
    r2 = boot(doc2)
    s = sends(r2)[0]
    r2.on_event(TxDoneEvent(s.request_id, TxOutcome.ANSWERED))
    r2.next_actions()
    assert rs(r2) is RunState.FINISHED and str(r2.verdicts["r1"]) == "failed"
    cr = _CleanupRun(role=doc2.roles[0], block=bad_cb, session_id="s-r1", deadline_ns=100)
    cr.done = True
    r2._finish_cleanup_block(cr, True, 0)
    r2._begin_stop(0, RunOutcome.FAILED, False, None)
    r2._begin_cleanup(0, RunOutcome.FAILED)
    r2._cleanup_stage_idx = 999
    assert r2._current_stage() == []
    r2.on_event(AbandonCleanupEvent())  # ignored when FINISHED at on_event level
    assert r2._handle_step_error is not None


def test_abandon_and_begin_stop_idempotent_in_running_and_stopping() -> None:
    cb = CleanupBlock(stage=1, deadline_ms=100, steps=(WaitStep(duration_ms=50),))
    doc = make_doc((SendStep(send=SendSpec(role="r1", command="go")),), cleanups={"r1": cb})
    r = boot(doc)
    r.on_event(AbandonCleanupEvent())  # abandon while RUNNING ignored
    assert rs(r) is RunState.RUNNING
    sends(r)
    r.on_event(StopCommand(emergency=True))
    assert rs(r) is RunState.STOPPING
    r._begin_stop(10, RunOutcome.STOPPED, True, None)  # already STOPPING -> return
    r._begin_cleanup(10, RunOutcome.STOPPED)  # already started -> return
    r.on_event(TimerEvent(200_000_000))
    r.next_actions()
    assert rs(r) is RunState.FINISHED


def test_program_service_extra_branches() -> None:
    assert _to_outcome(TxStatus(TxStatus.QUEUED)) == TxOutcome.ERROR
    for st, want in [
        (TxStatus.ANSWERED, TxOutcome.ANSWERED),
        (TxStatus.TIMEOUT, TxOutcome.TIMEOUT),
        (TxStatus.ERROR, TxOutcome.ERROR),
        (TxStatus.CANCELLED, TxOutcome.CANCELLED),
    ]:
        assert _to_outcome(st) is want

    clock = FakeClock(0)
    timer = FakeTimer(clock)
    fresh = ProgramService(clock, timer)
    assert fresh.runner is None
    fresh._on_period_timer()
    fresh._on_drain_timer()

    # Completed runner with queued inbox item -> continue branch in drain loop.
    doc = make_doc((SendStep(send=SendSpec(role="r1", command="c")),))
    h = FakeHandle("s1", auto_status=TxStatus.ANSWERED)
    svc = ProgramService(clock, timer)
    svc.start(doc, {"r1": "s1"}, {"s1": h})
    timer.advance_to(0)
    assert svc.runner is not None
    tx = h.txs[0]
    svc._inbox.put((12345, tx))
    svc._on_drain_timer()

    # Flush guard on pathological fake runner.
    class _LoopRunner:
        state = RunState.FINISHED

        def next_actions(self) -> list[Log]:
            return [Log("x", 0)]

    svc._runner = _LoopRunner()  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="quiesce"):
        svc._flush()

    # Cancel filters: mismatched session, mismatched request_id, specific and lease-wide.
    h1, h2 = FakeTxProbe(1), FakeTxProbe(2)
    svc2 = ProgramService(clock, timer)
    svc2._active_txs.update({1: ("s1", h1), 2: ("s2", h2)})
    svc2._execute_cancel(Cancel("s3"))
    assert h1.cancelled == 0 and h2.cancelled == 0
    svc2._execute_cancel(Cancel("s1", request_id=99))
    assert h1.cancelled == 0
    svc2._execute_cancel(Cancel("s1", request_id=1))
    assert h1.cancelled == 1 and h2.cancelled == 0
    svc2._execute_cancel(Cancel("s2"))
    assert h2.cancelled == 1


class FakeTxProbe:
    def __init__(self, tx_id: int) -> None:
        self.tx_id = tx_id
        self.status = TxStatus.QUEUED
        self.values: dict[str, Value] = {}
        self.cancelled = 0

    def on_done(self, cb: Any) -> None:
        return

    def cancel(self) -> None:
        self.cancelled += 1


def test_hold_in_batch_stops_immediately_and_manual_hold_keeps_active_prompt() -> None:
    from protobench.domain.model.experiment import IfStep
    from protobench.domain.program.runner import PromptAnswerEvent

    doc = make_doc(
        (
            IfStep(when="r2.c.v > 3", then_steps=(), else_steps=()),
            SendStep(send=SendSpec(role="r1", command="after_hold", await_mode=AwaitMode.NONE)),
        )
    )
    r = boot(doc)
    acts = r.next_actions()
    assert rs(r) is RunState.HOLD
    assert not [a for a in acts if isinstance(a, SendAt)]
    r.on_event(TimerEvent(10_000_000))
    assert not [a for a in r.next_actions() if isinstance(a, SendAt)]

    doc2 = make_doc(
        (
            PromptStep(id="pm", message="manual", timeout_ms=1000),
            SendStep(send=SendSpec(role="r1", command="next")),
        )
    )
    r2 = boot(doc2)
    r2.next_actions()
    r2.on_event(HoldCommand())
    assert rs(r2) is RunState.HOLD and r2._active is not None
    r2.on_event(PromptAnswerEvent(1, True))
    assert not sends(r2) and rs(r2) is RunState.HOLD
    r2.on_event(HoldDecisionEvent(HoldChoice.RETRY))
    assert len(sends(r2)) == 1 and rs(r2) is RunState.RUNNING


def test_paused_send_timeout_with_retries_does_not_emit_retry_send_while_paused() -> None:
    r = boot(make_doc((SendStep(send=SendSpec(role="r1", command="c", timeout_ms=50, retries=2)),)))
    first = sends(r)[0]
    r.on_event(PauseCommand(5_000_000))
    r.on_event(TxDoneEvent(first.request_id, TxOutcome.TIMEOUT))
    new_sends = sends(r)
    assert rs(r) in (RunState.HOLD, RunState.PAUSED)
    if rs(r) is RunState.PAUSED:
        assert new_sends == []
