"""W25 pure state machine tests on fake clock/events only (no wall clock, no Qt)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TypeVar

import pytest
from unit.test_w25_support import bindings_for, make_doc

from protobench.domain.model.experiment import (
    AwaitMode,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    IfStep,
    LogStep,
    LoopStep,
    OnError,
    OnTimeout,
    OverrunPolicy,
    ParallelStep,
    PromptMode,
    PromptStep,
    RecordStep,
    Role,
    RoleBinding,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    SetStep,
    SettleStep,
    Step,
    Variable,
    VariableType,
    WaitFrameStep,
    WaitStep,
)
from protobench.domain.program.runner import (
    AbandonCleanupEvent,
    Cancel,
    Done,
    HoldChoice,
    HoldCommand,
    HoldDecisionEvent,
    Log,
    PauseCommand,
    ProgramRunner,
    Prompt,
    PromptAnswerEvent,
    ProtocolPin,
    Record,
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
    ValueEvent,
    WaitUntil,
    preflight,
    start,
)

T = TypeVar("T")


def runner_state(r: ProgramRunner) -> RunState:
    return r.state


def pins_for(bindings: Mapping[str, str]) -> dict[str, ProtocolPin]:
    return {sid: ProtocolPin(default_timeout_ms=500) for sid in bindings.values()}


def boot(
    doc: ExperimentDocument,
    bindings: Mapping[str, str] | None = None,
) -> ProgramRunner:
    b = dict(bindings) if bindings is not None else bindings_for()
    return ProgramRunner.start(doc, pins_for(b), 0, bindings=b)


def _not_finished(r: ProgramRunner) -> bool:
    return runner_state(r) is not RunState.FINISHED


def drain(r: ProgramRunner) -> list[object]:
    return list(r.next_actions())


def of_type(actions: Iterable[object], cls: type[T]) -> list[T]:
    return [a for a in actions if isinstance(a, cls)]


def test_ad72_module_level_start_and_send_wait_happy_path_with_params_expr() -> None:
    b = {"r": "s-r"}
    doc = ExperimentDocument(
        id="e",
        name="E",
        roles=(Role(id="r", response_timeout_ms=800),),
        variables=(Variable(id="n", type=VariableType.INT, initial=3),),
        program=(
            SendStep(
                id="s1",
                send=SendSpec(
                    role="r",
                    command="set_v",
                    params=(("mode", 1),),
                    params_expr=(("n2", "n * 2"),),
                    timeout_ms=250,
                ),
            ),
            WaitStep(id="w1", duration_ms=100),
        ),
    )
    r = start(doc, pins_for(b), 0, bindings=[RoleBinding("r", "s-r")])
    actions = drain(r)
    sends = of_type(actions, SendAt)
    assert len(sends) == 1
    send = sends[0]
    assert send.session_id == "s-r" and send.params == {"mode": 1, "n2": 6}
    assert send.timeout_ms == 250 and send.expect_response and send.at_ns == 0

    r.on_event(TxDoneEvent(send.request_id, TxOutcome.ANSWERED, values={"temp": 20.5}))
    assert runner_state(r) is RunState.RUNNING
    r.on_event(TimerEvent(99_000_000))
    assert runner_state(r) is RunState.RUNNING
    r.on_event(TimerEvent(100_000_000))
    done = of_type(drain(r), Done)
    assert len(done) == 1 and done[0].outcome is RunOutcome.COMPLETED
    assert runner_state(r) is RunState.FINISHED
    assert r.journal[-1].kind == "done"


def test_send_await_none_override_record_log_set_if() -> None:
    doc = ExperimentDocument(
        id="d",
        name="D",
        roles=(Role(id="r1", response_timeout_ms=500),),
        variables=(Variable(id="x", type=VariableType.INT, initial=0),),
        series=(Series(id="out", source=SeriesSource("r1", "fire", "v")),),
        program=(
            SetStep(id="set1", variable="x", value="10 + 5"),
            IfStep(
                id="if1",
                when="x == 15",
                then_steps=(LogStep(id="l1", message="then branch"),),
                else_steps=(LogStep(id="l2", message="no"),),
            ),
            SendStep(
                id="s1",
                send=SendSpec(
                    role="r1",
                    command="fire",
                    await_mode=AwaitMode.NONE,
                    override=(("disable_rules", ["rule_a"]),),
                ),
            ),
            RecordStep(id="rec1", series=("out",)),
        ),
    )
    r = boot(doc)
    actions = drain(r)
    send = of_type(actions, SendAt)[0]
    assert send.expect_response is False and send.override["disable_rules"] == ["rule_a"]
    assert of_type(actions, Log)[0].message == "then branch"
    rec = of_type(actions, Record)[0]
    assert rec.series == ("out",) and rec.values["out"] is None
    assert r.variables["x"] == 15 and runner_state(r) is RunState.FINISHED


def test_record_expression_series_value() -> None:
    doc = ExperimentDocument(
        id="d",
        name="D",
        roles=(),
        series=(Series(id="twice", expression="base * 2"),),
        variables=(Variable(id="base", type=VariableType.FLOAT, initial=2.5),),
        program=(RecordStep(series=("twice",)),),
    )
    r = boot(doc, {})
    rec = of_type(drain(r), Record)[0]
    assert rec.values["twice"] == 5.0


def test_disabled_steps_and_if_else_false_condition() -> None:
    doc = make_doc(
        (
            SendStep(id="skip", enabled=False, send=SendSpec(role="r1", command="nope")),
            IfStep(
                id="if",
                when="1 > 2",
                then_steps=(SetStep(variable="a", value="1"),),
                else_steps=(SetStep(variable="a", value="2"),),
            ),
        ),
        variables=(Variable(id="a", type=VariableType.INT, initial=0),),
    )
    r = boot(doc)
    assert not of_type(drain(r), SendAt)
    assert r.variables["a"] == 2 and runner_state(r) is RunState.FINISHED


def test_loop_count_period_grid_and_index_scope() -> None:
    doc = make_doc(
        (
            LoopStep(
                id="lp",
                count=3,
                period_ms=10,
                index="i",
                steps=(SendStep(send=SendSpec(role="r1", command="ping")),),
            ),
        )
    )
    r = boot(doc)
    first = of_type(drain(r), SendAt)[0]
    assert first.at_ns == 0
    r.on_event(TxDoneEvent(first.request_id, TxOutcome.ANSWERED, values={"ok": 1}, at_ns=3_000_000))
    waits = of_type(drain(r), WaitUntil)
    assert waits[-1].at_ns == 10_000_000
    r.on_event(TimerEvent(10_000_000))
    s2 = of_type(drain(r), SendAt)[0]
    assert s2.at_ns == 10_000_000 and r.scope["i"] == 1


def test_loop_non_blocking_until_yields_and_duration_bound() -> None:
    doc_u = make_doc(
        (LoopStep(id="lu", until="k >= 600", steps=(SetStep(variable="k", value="k + 1"),)),),
        variables=(Variable(id="k", type=VariableType.INT, initial=0),),
    )
    r_u = boot(doc_u)
    drain(r_u)
    ticks = 0
    while runner_state(r_u) is not RunState.FINISHED and ticks < 50:
        r_u.on_event(TimerEvent(r_u.next_timer_ns() or 0))
        drain(r_u)
        ticks += 1
    assert runner_state(r_u) is RunState.FINISHED and r_u.variables["k"] == 600

    # Never-terminating non-blocking until loop yields via timer instead of hanging.
    doc_false = make_doc((LoopStep(id="lf", until="1 > 2", steps=(LogStep(message="x"),)),))
    r_false = boot(doc_false)
    drain(r_false)
    assert runner_state(r_false) is RunState.RUNNING and r_false.next_timer_ns() is not None

    doc_d = make_doc(
        (LoopStep(id="ld", duration_ms=25, period_ms=10, steps=(WaitStep(duration_ms=7),)),)
    )
    r_d = boot(doc_d)
    drain(r_d)
    t = 0
    while runner_state(r_d) is not RunState.FINISHED and t < 1_000_000_000:
        r_d.on_event(TimerEvent(t))
        drain(r_d)
        t = r_d.next_timer_ns() or (t + 5_000_000)
    assert runner_state(r_d) is RunState.FINISHED and t <= 40_000_000


def test_loop_until_expr_error_uses_error_policy_and_count_zero() -> None:
    doc = make_doc(
        (
            LoopStep(
                count=0,
                steps=(SendStep(send=SendSpec(role="r1", command="never")),),
            ),
            LoopStep(
                count=2, on_error=OnError.SKIP, until="missing_fn(1)", steps=(LogStep(message="b"),)
            ),
        )
    )
    r = boot(doc)
    assert not of_type(drain(r), SendAt)
    assert runner_state(r) is RunState.FINISHED


def test_loop_period_overrun_skip_counts_and_stop_policy() -> None:
    doc = make_doc(
        (
            LoopStep(
                id="lp",
                count=3,
                period_ms=10,
                on_overrun=OverrunPolicy.SKIP,
                steps=(WaitStep(duration_ms=35),),
            ),
        )
    )
    r = boot(doc)
    drain(r)
    r.on_event(TimerEvent(35_000_000))
    drain(r)
    # Overrun tick 1 launches once immediately at 35 ms and next body wait runs to 70 ms.
    assert r.next_timer_ns() == 70_000_000
    r.on_event(TimerEvent(70_000_000))
    drain(r)
    r.on_event(TimerEvent(105_000_000))
    drain(r)
    assert runner_state(r) is RunState.FINISHED

    doc_stop = make_doc(
        (
            LoopStep(
                id="lps",
                count=2,
                period_ms=10,
                on_overrun=OverrunPolicy.STOP,
                on_error=OnError.SKIP,
                steps=(WaitStep(duration_ms=25),),
            ),
        )
    )
    r_s = boot(doc_stop)
    drain(r_s)
    r_s.on_event(TimerEvent(25_000_000))
    assert runner_state(r_s) is RunState.FINISHED


def test_error_policies_inherit_hold_retry_skip_stop_and_retries() -> None:
    doc = make_doc((SendStep(id="s", send=SendSpec(role="r1", command="c", timeout_ms=50)),))
    r = boot(doc)
    s1 = of_type(drain(r), SendAt)[0]
    r.on_event(TxDoneEvent(s1.request_id, TxOutcome.TIMEOUT))
    assert runner_state(r) is RunState.HOLD
    assert any(
        a.issue is not None and a.issue.code == "program.hold.entered"
        for a in of_type(drain(r), Log)
    )
    r.on_event(HoldDecisionEvent(HoldChoice.RETRY))
    s2 = of_type(drain(r), SendAt)[0]
    assert runner_state(r) is RunState.RUNNING
    r.on_event(TxDoneEvent(s2.request_id, TxOutcome.ANSWERED, values={"v": 2}))
    assert runner_state(r) is RunState.FINISHED and r.scope["r1.c.v"] == 2

    # Skip policy emits program.warning.step_skipped and continues.
    doc_skip = make_doc(
        (
            SendStep(
                id="bad",
                on_error=OnError.SKIP,
                send=SendSpec(role="r1", command="c", timeout_ms=30),
            ),
            SetStep(variable="x", value="7"),
        ),
        variables=(Variable(id="x", type=VariableType.INT, initial=0),),
    )
    r_sk = boot(doc_skip)
    sk = of_type(drain(r_sk), SendAt)[0]
    r_sk.on_event(TxDoneEvent(sk.request_id, TxOutcome.ERROR))
    assert runner_state(r_sk) is RunState.FINISHED and r_sk.variables["x"] == 7

    # Retry policy bounded by retries=2 then fault policy STOP.
    doc_retry = make_doc(
        (
            SendStep(
                id="rt",
                on_error=OnError.RETRY,
                send=SendSpec(role="r1", command="c", timeout_ms=20, retries=2),
            ),
        ),
        fault_policy=FaultPolicy(on_step_error=FaultAction.STOP),
    )
    r_rt = boot(doc_retry)
    for _attempt in range(3):
        cur = of_type(drain(r_rt), SendAt)
        assert len(cur) == 1
        r_rt.on_event(TxDoneEvent(cur[0].request_id, TxOutcome.TIMEOUT))
    assert runner_state(r_rt) is RunState.FINISHED and r_rt.outcome is RunOutcome.FAILED

    # Step deadline budget expires without worker callback -> Cancel + stop + Done.
    r_t = boot(
        make_doc(
            (
                SendStep(
                    id="to",
                    on_error=OnError.STOP,
                    send=SendSpec(role="r1", command="c", timeout_ms=40),
                ),
            )
        )
    )
    drain(r_t)
    r_t.on_event(TimerEvent(41_000_000))
    acts = drain(r_t)
    assert of_type(acts, Done)
    assert of_type(acts, Cancel)

    # Variable type mismatch uses error policy.
    doc_vt = make_doc(
        (SetStep(id="vs", on_error=OnError.STOP, variable="b", value="'text'"),),
        variables=(Variable(id="b", type=VariableType.BOOL, initial=False),),
    )
    r_vt = boot(doc_vt)
    assert runner_state(r_vt) is RunState.FINISHED and r_vt.outcome is RunOutcome.FAILED

    # Runtime unknown function in wait until condition -> error policy skip.
    doc_runtime_ex = make_doc(
        (WaitStep(id="w", on_error=OnError.SKIP, until="nonexistent_var > 1", timeout_ms=100),)
    )
    r_ex = boot(doc_runtime_ex)
    r_ex.on_event(TimerEvent(101_000_000))
    assert runner_state(r_ex) is RunState.FINISHED

    # Explicit OnError.HOLD on set type failure then skip resumes.
    doc_h = make_doc(
        (
            SetStep(on_error=OnError.HOLD, variable="n", value="1.5"),
            SetStep(variable="n", value="2"),
        ),
        variables=(Variable(id="n", type=VariableType.INT, initial=0),),
    )
    r_h = boot(doc_h)
    assert runner_state(r_h) is RunState.HOLD
    drain(r_h)
    r_h.on_event(HoldDecisionEvent(HoldChoice.SKIP))
    assert r_h.variables["n"] == 2 and runner_state(r_h) is RunState.FINISHED


def test_prompt_modes_answers_input_type_and_timeout_actions() -> None:
    doc = make_doc(
        (
            PromptStep(
                id="p", message="Enter", mode=PromptMode.INPUT, variable="val", timeout_ms=100
            ),
        ),
        variables=(Variable(id="val", type=VariableType.FLOAT, initial=1.5),),
    )
    r = boot(doc)
    prompts = of_type(drain(r), Prompt)
    assert len(prompts) == 1 and prompts[0].mode is PromptMode.INPUT
    r.on_event(PromptAnswerEvent(prompts[0].prompt_id, 3.25))
    assert r.variables["val"] == 3.25 and runner_state(r) is RunState.FINISHED

    # Prompt input wrong type uses error policy.
    r_bad = boot(doc)
    p_bad = of_type(drain(r_bad), Prompt)[0]
    r_bad.on_event(PromptAnswerEvent(p_bad.prompt_id, "not-a-float"))
    assert runner_state(r_bad) is RunState.HOLD

    # Unknown/stale prompt answer ignored.
    r.on_event(PromptAnswerEvent(999, 1))

    doc_c = make_doc(
        (
            PromptStep(
                id="pc",
                message="Continue?",
                mode=PromptMode.CONFIRM,
                variable="ok",
                timeout_ms=50,
                on_timeout=OnTimeout.CONTINUE,
            ),
        ),
        variables=(Variable(id="ok", type=VariableType.BOOL, initial=True),),
    )
    r_c = boot(doc_c)
    drain(r_c)
    r_c.on_event(TimerEvent(60_000_000))
    assert runner_state(r_c) is RunState.FINISHED and r_c.variables["ok"] is True

    doc_h = make_doc(
        (
            PromptStep(id="ph", message="Hold?", timeout_ms=50, on_timeout=OnTimeout.HOLD),
            LogStep(message="after"),
        )
    )
    r_h = boot(doc_h)
    drain(r_h)
    r_h.on_event(TimerEvent(60_000_000))
    assert runner_state(r_h) is RunState.HOLD
    drain(r_h)
    r_h.on_event(HoldDecisionEvent(HoldChoice.RETRY))  # _held_step None -> resumes after prompt
    assert runner_state(r_h) is RunState.FINISHED

    doc_s = make_doc(
        (PromptStep(id="ps", message="Stop?", timeout_ms=30, on_timeout=OnTimeout.STOP),)
    )
    r_s = boot(doc_s)
    drain(r_s)
    r_s.on_event(TimerEvent(31_000_000))
    assert runner_state(r_s) is RunState.FINISHED and r_s.outcome is RunOutcome.FAILED


def test_pause_resume_freezes_wait_and_period_grid_no_burst_t7() -> None:
    doc = make_doc(
        (
            LoopStep(
                id="lp",
                count=3,
                period_ms=10,
                steps=(SendStep(send=SendSpec(role="r1", command="p", timeout_ms=500)),),
            ),
        )
    )
    r = boot(doc)
    s0 = of_type(drain(r), SendAt)[0]
    r.on_event(TxDoneEvent(s0.request_id, TxOutcome.ANSWERED))
    drain(r)
    r.on_event(PauseCommand(4_000_000))
    assert runner_state(r) is RunState.PAUSED and r.next_timer_ns() is None
    r.on_event(TimerEvent(100_004_000_000))
    assert not of_type(drain(r), SendAt)
    r.on_event(ResumeCommand(100_004_000_000))
    resumed_sends = of_type(drain(r), SendAt)
    assert len(resumed_sends) == 1

    rw = boot(make_doc((WaitStep(duration_ms=50),)))
    drain(rw)
    rw.on_event(PauseCommand(10_000_000))
    rw.on_event(TimerEvent(1_000_000_000))
    assert runner_state(rw) is RunState.PAUSED and not of_type(drain(rw), Done)
    rw.on_event(ResumeCommand(1_010_000_000))  # delta 1000 ms -> remaining 40 ms -> due at 1050 ms
    assert runner_state(rw) is RunState.RUNNING
    rw.on_event(TimerEvent(1_049_000_000))
    assert runner_state(rw) is RunState.RUNNING
    rw.on_event(TimerEvent(1_050_000_000))
    assert runner_state(rw) is RunState.FINISHED


def test_single_step_runs_one_leaf_and_stays_paused() -> None:
    r = boot(
        make_doc(
            (
                SetStep(variable="x", value="1"),
                SendStep(send=SendSpec(role="r1", command="c", timeout_ms=100)),
            ),
            variables=(Variable(id="x", type=VariableType.INT, initial=0),),
        )
    )
    assert r.variables["x"] == 1 and len(of_type(drain(r), SendAt)) == 1
    r.on_event(StopCommand(emergency=True))
    assert runner_state(r) is RunState.FINISHED

    doc2 = make_doc(
        (
            SendStep(send=SendSpec(role="r1", command="a")),
            SetStep(variable="x", value="1"),
            SendStep(send=SendSpec(role="r1", command="b")),
            WaitStep(duration_ms=20),
        ),
        variables=(Variable(id="x", type=VariableType.INT, initial=0),),
    )
    r2 = boot(doc2)
    first = of_type(drain(r2), SendAt)[0]
    r2.on_event(PauseCommand())
    r2.on_event(TxDoneEvent(first.request_id, TxOutcome.ANSWERED))
    drain(r2)
    assert runner_state(r2) is RunState.PAUSED and r2.variables["x"] == 0
    r2.on_event(StepOnceCommand())
    assert runner_state(r2) is RunState.PAUSED and r2.variables["x"] == 1
    assert not of_type(drain(r2), SendAt)
    r2.on_event(StepOnceCommand())
    b_send = of_type(drain(r2), SendAt)
    assert len(b_send) == 1 and runner_state(r2) is RunState.PAUSED
    r2.on_event(TxDoneEvent(b_send[0].request_id, TxOutcome.ANSWERED))
    assert runner_state(r2) is RunState.PAUSED
    # Step into Wait leaf and complete it while paused via single-step timer.
    r2.on_event(StepOnceCommand())
    drain(r2)
    nxt = r2.next_timer_ns()
    assert nxt is not None and runner_state(r2) is RunState.PAUSED
    r2.on_event(TimerEvent(nxt))
    assert runner_state(r2) is RunState.PAUSED
    r2.on_event(StepOnceCommand())  # past end of stack -> stays paused then resume finishes
    r2.on_event(ResumeCommand())
    drain(r2)
    assert runner_state(r2) is RunState.FINISHED


def test_manual_hold_and_hold_timeout_stops_with_cleanup() -> None:
    cleanups = {
        "r1": CleanupBlock(
            deadline_ms=200, stage=1, steps=(SendStep(send=SendSpec(role="r1", command="safe")),)
        )
    }
    doc = make_doc(
        (SendStep(send=SendSpec(role="r1", command="go", timeout_ms=50)),),
        cleanups=cleanups,
        fault_policy=FaultPolicy(hold_timeout_ms=500, on_hold_timeout=FaultAction.STOP),
    )
    r = boot(doc)
    drain(r)
    r.on_event(HoldCommand())
    assert runner_state(r) is RunState.HOLD
    drain(r)
    r.on_event(TimerEvent(501_000_000))
    assert runner_state(r) is RunState.STOPPING
    cleanup_sends = of_type(drain(r), SendAt)
    assert len(cleanup_sends) == 1 and cleanup_sends[0].is_cleanup
    r.on_event(TxDoneEvent(cleanup_sends[0].request_id, TxOutcome.ANSWERED))
    done = of_type(drain(r), Done)
    assert done and r.outcome is RunOutcome.FAILED


def test_cleanup_three_triggers_stages_deadlines_and_isolation_t5() -> None:
    cleanup_r1 = CleanupBlock(
        deadline_ms=50,
        stage=1,
        steps=(
            SendStep(id="c1", send=SendSpec(role="r1", command="shutter_close", timeout_ms=40)),
            WaitStep(id="cw", duration_ms=5),
            LogStep(message="r1 safe"),
        ),
    )
    cleanup_r2 = CleanupBlock(
        deadline_ms=60,
        stage=1,
        steps=(SendStep(id="c2", send=SendSpec(role="r2a", command="lamp_off", timeout_ms=30)),),
    )
    cleanup_r2_stage2 = CleanupBlock(
        deadline_ms=40,
        stage=2,
        steps=(SendStep(send=SendSpec(role="r2", command="lamp_verify", timeout_ms=20)),),
    )
    doc = ExperimentDocument(
        id="c",
        name="C",
        roles=(
            Role(id="r1", cleanup=cleanup_r1),
            Role(id="r2a", cleanup=cleanup_r2),
            Role(id="r2", cleanup=cleanup_r2_stage2),
            Role(id="r3"),
        ),
        program=(SendStep(send=SendSpec(role="r1", command="start")),),
    )
    b = {"r1": "s1", "r2a": "s2a", "r2": "s2", "r3": "s3"}
    r = boot(doc, b)
    s = of_type(drain(r), SendAt)[0]
    r.on_event(TxDoneEvent(s.request_id, TxOutcome.ANSWERED))
    clean_sends = of_type(drain(r), SendAt)
    assert sorted(x.command_id for x in clean_sends) == ["lamp_off", "shutter_close"]
    for x in clean_sends:
        if x.command_id == "lamp_off":
            r.on_event(TxDoneEvent(x.request_id, TxOutcome.ANSWERED))
    drain(r)
    r.on_event(TimerEvent(55_000_000))
    after_s1 = drain(r)
    s2_cmds = [x.command_id for x in of_type(after_s1, SendAt)]
    assert "lamp_verify" in s2_cmds
    for x in of_type(after_s1, SendAt):
        r.on_event(TxDoneEvent(x.request_id, TxOutcome.ANSWERED))
    final = of_type(drain(r), Done)[-1]
    assert str(final.verdicts["r1"]) == "failed"
    assert str(final.verdicts["r2a"]) == "done" and str(final.verdicts["r2"]) == "done"
    assert str(final.verdicts["r3"]) == "not needed"
    assert final.outcome is RunOutcome.COMPLETED

    # Block with send error then continues to later steps and finishes block failed.
    rb = boot(doc, b)
    sb = of_type(drain(rb), SendAt)[0]
    rb.on_event(TxDoneEvent(sb.request_id, TxOutcome.ANSWERED))
    s_sends = of_type(drain(rb), SendAt)
    for x in s_sends:
        rb.on_event(
            TxDoneEvent(
                x.request_id,
                TxOutcome.ANSWERED if x.command_id == "lamp_off" else TxOutcome.TIMEOUT,
            )
        )
    drain(rb)
    # Advance past r1 WaitStep(5ms) to finish r1 block.
    t_next = rb.next_timer_ns()
    assert t_next is not None
    rb.on_event(TimerEvent(t_next))
    more = of_type(drain(rb), SendAt)
    for x in more:
        rb.on_event(TxDoneEvent(x.request_id, TxOutcome.ANSWERED))
    assert runner_state(rb) is RunState.FINISHED and rb.verdicts["r1"] == "failed"

    # Operator stop and error stop triggers with unbound cleanup roles.
    for mode in ("stop", "error"):
        rr = boot(doc, {"r1": "s1"})
        first = of_type(drain(rr), SendAt)[0]
        if mode == "stop":
            rr.on_event(StopCommand())
            rr.on_event(TxDoneEvent(first.request_id, TxOutcome.ANSWERED))
            drain(rr)
            assert runner_state(rr) is RunState.STOPPING
        else:
            rr.on_event(TxDoneEvent(first.request_id, TxOutcome.ERROR))
            assert runner_state(rr) is RunState.HOLD
            drain(rr)
            rr.on_event(HoldDecisionEvent(HoldChoice.STOP))
            assert runner_state(rr) is RunState.STOPPING
        # Drive remaining cleanup sends and timers to completion.
        t = rr.next_timer_ns() or 0
        guard = 0
        while _not_finished(rr) and guard < 200:
            guard += 1
            pending = of_type(drain(rr), SendAt)
            for a in pending:
                rr.on_event(TxDoneEvent(a.request_id, TxOutcome.ANSWERED))
            nxt = rr.next_timer_ns()
            t = (nxt if nxt is not None else t) + 1
            rr.on_event(TimerEvent(t))
        drain(rr)
        assert runner_state(rr) is RunState.FINISHED
        assert str(rr.verdicts["r2a"]) == "not reachable"


def test_graceful_vs_emergency_stop_and_abandon_cleanup() -> None:
    cb = CleanupBlock(
        deadline_ms=10_000,
        steps=(SendStep(send=SendSpec(role="r1", command="lamp_off")), WaitStep(duration_ms=5000)),
    )
    doc = make_doc((SendStep(send=SendSpec(role="r1", command="go")),), cleanups={"r1": cb})
    r = boot(doc)
    first = of_type(drain(r), SendAt)[0]
    r.on_event(StopCommand())  # graceful: active send allowed to finish
    assert runner_state(r) is RunState.RUNNING
    r.on_event(TxDoneEvent(first.request_id, TxOutcome.ANSWERED))
    assert runner_state(r) is RunState.STOPPING
    drain(r)
    r.on_event(StopCommand())
    assert runner_state(r) is RunState.STOPPING
    r.on_event(AbandonCleanupEvent())
    done = of_type(drain(r), Done)
    assert done and runner_state(r) is RunState.FINISHED and done[0].outcome is RunOutcome.STOPPED
    assert str(done[0].verdicts["r1"]) == "failed"

    # Emergency stop cancels active send at once and starts cleanup; second emergency Stop
    # during cleanup leaves cleanup running per E25; timeout of cleanup wait bounded.
    r2 = boot(doc)
    drain(r2)
    r2.on_event(StopCommand(emergency=True))
    acts = drain(r2)
    assert of_type(acts, Cancel) and runner_state(r2) is RunState.STOPPING
    # Second stop in cleanup does not finish run.
    r2.on_event(StopCommand(emergency=True))
    assert runner_state(r2) is RunState.STOPPING
    r2.on_event(AbandonCleanupEvent())
    assert runner_state(r2) is RunState.FINISHED

    # Clean cleanup completion with zero-command run skips cleanup -> not needed.
    r3 = boot(
        make_doc(
            (SetStep(variable="x", value="1"),),
            variables=(Variable(id="x", type=VariableType.INT, initial=0),),
            cleanups={"r1": cb},
        )
    )
    drain(r3)
    assert runner_state(r3) is RunState.FINISHED and str(r3.verdicts["r1"]) == "not needed"


def test_a44_snapshot_pin_and_events_after_done_ignored() -> None:
    b = {"r1": "s1"}
    pin = ProtocolPin(version=7, digest="abc", default_timeout_ms=500)
    doc = make_doc((SendStep(send=SendSpec(role="r1", command="c")),))
    r = ProgramRunner.start(doc, {"s1": pin}, 0, bindings=b)
    a1 = of_type(drain(r), SendAt)[0]
    assert a1.snapshot_digest == "abc" and a1.snapshot_version == 7
    r.on_event(TxDoneEvent(a1.request_id, TxOutcome.ANSWERED))
    assert runner_state(r) is RunState.FINISHED
    drain(r)
    before = r.journal
    r.on_event(StopCommand())
    r.on_event(TimerEvent(999_000_000))
    r.on_event(HoldDecisionEvent(HoldChoice.STOP))
    assert r.journal == before and drain(r) == [] and r.pinned_snapshots["s1"].digest == "abc"


def test_preflight_rejections_typed_and_limits() -> None:
    bad_docs = [
        make_doc((ParallelStep(branches=()),)),
        make_doc((SettleStep(),)),
        make_doc((WaitFrameStep(role="r1", command="x"),)),
        make_doc((SendStep(send=SendSpec(role="unbound", command="x")),)),
        make_doc((WaitStep(id="w"),)),
        make_doc((LoopStep(steps=(LogStep(message="x"),), period_ms=0, count=2),)),
        make_doc((LoopStep(steps=(LogStep(message="x"),)),)),
        make_doc((LoopStep(count=-1, steps=()),)),
        make_doc((SetStep(variable="ghost", value="1"),)),
        make_doc((PromptStep(variable="ghost"),)),
        make_doc(
            (SetStep(variable="x", value="1 +"),),
            variables=(Variable(id="x", type=VariableType.INT, initial=0),),
        ),
        make_doc(
            (SendStep(send=SendSpec(role="r1", command="x")),),
            variables=(Variable(id="x", type=VariableType.BOOL, initial="bad"),),
        ),
    ]
    for doc in bad_docs:
        issues = preflight(doc, bindings_for())
        assert issues, doc.program[0]
        with pytest.raises(RunnerPreflightError) as exc_info:
            boot(doc)
        assert exc_info.value.issues

    doc_nt = ExperimentDocument(
        id="nt",
        name="nt",
        roles=(Role(id="r1", response_timeout_ms=None),),
        program=(SendStep(send=SendSpec(role="r1", command="c")),),
    )
    issues_nt = preflight(doc_nt, {"r1": "s1"}, {"s1": ProtocolPin(default_timeout_ms=None)})
    assert any("missing_timeout" in i.code for i in issues_nt)
    doc_wu = ExperimentDocument(
        id="wu",
        name="wu",
        roles=(Role(id="r1"),),
        program=(WaitStep(until="1 > 0"),),
    )
    assert preflight(doc_wu, {"r1": "s1"}, {"s1": ProtocolPin(default_timeout_ms=None)})

    nested: Step = LogStep(message="x")
    for _ in range(25):
        nested = LoopStep(count=1, steps=(nested,))
    assert preflight(make_doc((nested,)), bindings_for())
    assert preflight(make_doc(tuple(LogStep(message="x") for _ in range(10_001))), bindings_for())
    assert preflight(
        ExperimentDocument(id="m", name="m", roles=tuple(Role(id=f"r{i}") for i in range(33))),
        {},
    )

    for bad_c in (
        CleanupBlock(deadline_ms=0, steps=()),
        CleanupBlock(steps=(WaitStep(duration_ms=10, until="x"),)),
        CleanupBlock(steps=(ParallelStep(),)),
    ):
        assert preflight(make_doc((), cleanups={"r1": bad_c}), bindings_for())


def test_value_event_updates_condition_without_polling_sleep() -> None:
    r = boot(make_doc((WaitStep(until="role.c.temp > 50", timeout_ms=5000),)))
    drain(r)
    r.on_event(ValueEvent({"role.c.temp": 40.0}))
    assert runner_state(r) is RunState.RUNNING
    r.on_event(ValueEvent({"role.c.temp": 60.0}))
    assert runner_state(r) is RunState.FINISHED

    r2 = boot(make_doc((WaitStep(until="t > 50", timeout_ms=5000),)))
    drain(r2)
    r2.on_event(ValueEvent({"t": 51}))
    assert runner_state(r2) is RunState.FINISHED
