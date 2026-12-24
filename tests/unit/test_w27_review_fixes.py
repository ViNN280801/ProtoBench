"""W27 review fix regressions: P2-1..P2-4 and P3-5, P3-7..P3-9."""

from __future__ import annotations

import random
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.program_defaults import w27_default_step
from protobench.application.programs import ProgramService
from protobench.domain.model.experiment import (
    Variable,
    Branch,
    ExperimentDocument,
    Guard,
    GuardAction,
    LoopStep,
    Monitor,
    OnError,
    ParallelStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    SettleMode,
    SettleStep,
    Step,
    StepKind,
    WaitFrameStep,
    WaitStep,
)
from protobench.domain.program.monitor import settle_window_satisfied
from protobench.domain.program.runner import (
    DryRunDriver,
    FrameEvent,
    PauseCommand,
    ProgramRunner,
    ProtocolPin,
    ResumeCommand,
    RunOutcome,
    RunnerPreflightError,
    RunState,
    SendAt,
    StepOnceCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    ValueEvent,
    preflight,
)
from protobench.presentation.context import UiContext
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer
from unit.test_w27_runner_features import boot
from qt.test_w26_program_tab import make_area

NS = 1_000_000
B = {"r1": "s1", "r2": "s2"}
ROLES = (Role(id="r1", response_timeout_ms=200), Role(id="r2", response_timeout_ms=200))
PINS = {"s1": ProtocolPin(default_timeout_ms=200), "s2": ProtocolPin(default_timeout_ms=200)}
SER = (Series(id="sv", source=SeriesSource("r1", "read", "v")),)


def _active(r: ProgramRunner) -> Any:
    return r._active


def _state_of(r: ProgramRunner) -> RunState:
    return r.state


def _doc(prog: tuple[Step, ...], **kw: Any) -> ExperimentDocument:
    kw.setdefault("id", "t")
    kw.setdefault("name", "t")
    kw.setdefault("roles", ROLES)
    return ExperimentDocument(program=prog, **kw)


# --- P2-1 ---------------------------------------------------------------------


def test_p2_1_monitor_shape_codes_and_constant_guards_accepted() -> None:
    base = _doc((WaitStep(duration_ms=10),))
    m_cmd = preflight(
        ExperimentDocument(
            id="mc",
            name="mc",
            roles=ROLES,
            program=(WaitStep(duration_ms=10),),
            monitors=(Monitor(id="m1", send=SendSpec(role="r1", command="")),),
        ),
        B,
        PINS,
    )
    assert "experiment.step_shape" in {i.code for i in m_cmd}
    assert "program.error.unsupported_step" not in {i.code for i in m_cmd}
    with pytest.raises(RunnerPreflightError) as ei_cmd:
        ProgramRunner.start(
            ExperimentDocument(
                id="mc",
                name="mc",
                roles=ROLES,
                program=(WaitStep(duration_ms=10),),
                monitors=(Monitor(id="m1", send=SendSpec(role="r1", command="")),),
            ),
            PINS,
            0,
            bindings=B,
        )
    assert "experiment.step_shape" in {i.code for i in ei_cmd.value.issues}

    m_role = preflight(
        ExperimentDocument(
            id="mr",
            name="mr",
            roles=ROLES,
            program=(WaitStep(duration_ms=10),),
            monitors=(Monitor(id="m1", send=SendSpec(role="", command="read")),),
        ),
        B,
        PINS,
    )
    m_role_codes = {i.code for i in m_role}
    assert "program.error.missing_binding" in m_role_codes
    assert "program.error.unsupported_step" not in m_role_codes
    assert base is not None

    for when in ("1 > 0", "True", "pi > 3"):
        gd = _doc((WaitStep(duration_ms=10),), guards=(Guard(id="g", when=when),))
        assert preflight(gd, B, PINS) == ()
        r = ProgramRunner.start(gd, PINS, 0, bindings=B)
        assert r.state in (RunState.RUNNING, RunState.PAUSED, RunState.STOPPING, RunState.FINISHED)

    r_pause = ProgramRunner.start(
        _doc(
            (WaitStep(duration_ms=50),),
            guards=(Guard(id="gp", when="True", action=GuardAction.PAUSE, message="c0"),),
        ),
        PINS,
        0,
        bindings=B,
    )
    assert _state_of(r_pause) is RunState.PAUSED


# --- P2-2 ---------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["send", "settle", "wait_frame"])
def test_p2_2_branch_deadlines_frozen_during_pause_and_shift_on_resume(kind: str) -> None:
    if kind == "send":
        steps: tuple[Step, ...] = (
            SendStep(id="bs", send=SendSpec(role="r1", command="a", timeout_ms=100)),
        )
    elif kind == "settle":
        steps = (
            SettleStep(
                id="bset",
                value="sv",
                tolerance=1.0,
                hold_ms=50,
                timeout_ms=100,
                target="0",
                min_samples=2,
            ),
        )
    else:
        steps = (WaitFrameStep(id="bw", role="r1", command="push", timeout_ms=100),)
    doc = _doc(
        (
            ParallelStep(
                id="p",
                timeout_ms=500,
                branches=(
                    Branch("b1", steps),
                    Branch("b2", (WaitStep(id="wl", duration_ms=4000),)),
                ),
            ),
        ),
        series=SER,
    )
    r = ProgramRunner.start(doc, PINS, 0, bindings=B)
    r.next_actions()
    r.on_event(PauseCommand(at_ns=5 * NS))
    r.next_actions()
    for t_ms in (150, 600, 1500):
        r.on_event(TimerEvent(at_ns=t_ms * NS))
        r.next_actions()
        assert _state_of(r) is RunState.PAUSED
        assert r.last_error is None

    r.on_event(ResumeCommand(at_ns=2000 * NS))
    r.next_actions()
    assert _state_of(r) is RunState.RUNNING
    # 5 ms elapsed before pause out of 100 ms budget -> 95 ms remaining after resume at 2000 ms.
    r.on_event(TimerEvent(at_ns=2094 * NS))
    r.next_actions()
    assert _state_of(r) is RunState.RUNNING
    r.on_event(TimerEvent(at_ns=2095 * NS))
    r.next_actions()
    assert (
        r.state in (RunState.HOLD, RunState.STOPPING, RunState.FINISHED) or r.last_error is not None
    )


def test_p2_2_parallel_deadline_shifted_on_resume() -> None:
    doc = _doc(
        (
            ParallelStep(
                id="p",
                timeout_ms=200,
                branches=(
                    Branch("b1", (WaitStep(duration_ms=1000),)),
                    Branch("b2", (WaitStep(duration_ms=1000),)),
                ),
            ),
        ),
    )
    r = ProgramRunner.start(doc, PINS, 0, bindings=B)
    r.next_actions()
    r.on_event(PauseCommand(at_ns=50 * NS))
    r.on_event(TimerEvent(at_ns=900 * NS))
    assert _state_of(r) is RunState.PAUSED
    r.on_event(ResumeCommand(at_ns=1000 * NS))
    r.next_actions()
    assert _state_of(r) is RunState.RUNNING
    # Parallel remaining budget was 150 ms -> expires at 1150 ms, not 1000 ms.
    r.on_event(TimerEvent(at_ns=1149 * NS))
    assert _state_of(r) is RunState.RUNNING
    r.on_event(TimerEvent(at_ns=1150 * NS))
    assert _state_of(r) is not RunState.RUNNING


# --- P2-3 ---------------------------------------------------------------------


def _boot_paused_boundary(second: Step) -> ProgramRunner:
    r = ProgramRunner.start(
        _doc(
            (
                SendStep(id="s0", send=SendSpec(role="r1", command="pre", timeout_ms=500)),
                second,
                SendStep(id="tail", send=SendSpec(role="r1", command="tail", timeout_ms=100)),
            ),
            series=SER,
        ),
        PINS,
        0,
        bindings=B,
    )
    s0 = next(a for a in r.next_actions() if isinstance(a, SendAt))
    r.on_event(PauseCommand(at_ns=1 * NS))
    r.on_event(TxDoneEvent(s0.request_id, TxOutcome.ANSWERED, at_ns=2 * NS, values={"v": 1}))
    r.next_actions()
    assert _state_of(r) is RunState.PAUSED and _active(r) is None
    return r


def test_p2_3_single_step_parallel_and_repeated_units_to_completion() -> None:
    par = ParallelStep(
        id="p",
        timeout_ms=1000,
        branches=(
            Branch(
                "b1", (SendStep(id="sa", send=SendSpec(role="r1", command="a", timeout_ms=200)),)
            ),
            Branch(
                "b2", (SendStep(id="sb", send=SendSpec(role="r2", command="b", timeout_ms=200)),)
            ),
        ),
    )
    r = _boot_paused_boundary(par)
    r.on_event(StepOnceCommand(at_ns=2 * NS))
    sends = [a for a in r.next_actions() if isinstance(a, SendAt)]
    assert len(sends) == 2
    assert _active(r) is not None and _state_of(r) is RunState.PAUSED
    r.on_event(TimerEvent(at_ns=2000 * NS))
    assert _state_of(r) is RunState.PAUSED and r.last_error is None

    for s in sends:
        r.on_event(TxDoneEvent(s.request_id, TxOutcome.ANSWERED, at_ns=2010 * NS, values={"v": 1}))
    r.next_actions()
    # Advance completed branch scopes to their done boundaries.
    for _ in range(3):
        if _active(r) is None:
            break
        r.on_event(StepOnceCommand(at_ns=2011 * NS))
        r.next_actions()
    assert _active(r) is None and _state_of(r) is RunState.PAUSED
    r.on_event(StepOnceCommand(at_ns=2012 * NS))
    tail_sends = [a for a in r.next_actions() if isinstance(a, SendAt)]
    assert len(tail_sends) == 1 and tail_sends[0].command_id == "tail"
    r.on_event(TxDoneEvent(tail_sends[0].request_id, TxOutcome.ANSWERED, at_ns=2013 * NS))
    r.next_actions()
    assert _state_of(r) is RunState.PAUSED
    r.on_event(ResumeCommand(at_ns=2014 * NS))
    r.next_actions()
    assert _state_of(r) is RunState.FINISHED and r.outcome is RunOutcome.COMPLETED


def test_p2_3_single_step_settle_and_wait_frame_timers_and_completion() -> None:
    rs = _boot_paused_boundary(
        SettleStep(
            id="st",
            value="sv",
            tolerance=1.0,
            hold_ms=50,
            timeout_ms=200,
            target="1",
            min_samples=2,
        )
    )
    rs.on_event(StepOnceCommand(at_ns=2 * NS))
    rs.next_actions()
    assert rs.next_timer_ns() is not None
    rs.on_event(ValueEvent({"sv": 1.0}, at_ns=10 * NS))
    rs.on_event(ValueEvent({"sv": 1.0}, at_ns=60 * NS))
    rs.on_event(TimerEvent(at_ns=65 * NS))
    assert any(j.detail == "settled" for j in rs.journal)
    assert _active(rs) is None and _state_of(rs) is RunState.PAUSED

    rw = _boot_paused_boundary(
        WaitFrameStep(id="wf", role="r1", command="push", timeout_ms=100, on_error=OnError.SKIP)
    )
    rw.on_event(StepOnceCommand(at_ns=2 * NS))
    rw.next_actions()
    assert rw.next_timer_ns() is not None
    rw.on_event(TimerEvent(at_ns=200 * NS))
    assert _active(rw) is None and _state_of(rw) is RunState.PAUSED

    rw2 = _boot_paused_boundary(WaitFrameStep(id="wf2", role="r1", command="push", timeout_ms=100))
    rw2.on_event(StepOnceCommand(at_ns=2 * NS))
    rw2.next_actions()
    assert rw2.next_timer_ns() is not None
    rw2.on_event(FrameEvent("s1", "push", {"v": 5}, at_ns=30 * NS, role="r1"))
    assert _active(rw2) is None and _state_of(rw2) is RunState.PAUSED


def _prog_sends(actions: list[Any]) -> list[SendAt]:
    return [a for a in actions if isinstance(a, SendAt) and not a.is_cleanup and not a.is_monitor]


def _lp(steps: tuple[Step, ...], count: int, period: int) -> LoopStep:
    return LoopStep(steps=steps, count=count, period_ms=period)


def test_p2_step_once_across_empty_period_loops_plain_timer_sends_nothing() -> None:
    prog = (
        _lp((), 0, 10),
        _lp((), 0, 10),
        _lp((), 0, 10),
        _lp((), 2, 10),
        WaitStep(duration_ms=1, timeout_ms=5),
        SendStep(send=SendSpec(role="r1", command="c0", timeout_ms=5)),
        SendStep(send=SendSpec(role="r1", command="c0", timeout_ms=5)),
    )
    r = ProgramRunner.start(
        ExperimentDocument(
            id="d",
            name="d",
            roles=(Role(id="r1", response_timeout_ms=50),),
            program=prog,
        ),
        {"s1": ProtocolPin(default_timeout_ms=50)},
        0,
        bindings={"r1": "s1"},
    )
    r.next_actions()
    r.on_event(PauseCommand(at_ns=0))
    assert _prog_sends(r.next_actions()) == []
    r.on_event(StepOnceCommand(at_ns=1 * NS))
    _prog_sends(r.next_actions())
    r.on_event(StepOnceCommand(at_ns=2 * NS))
    _prog_sends(r.next_actions())
    assert _state_of(r) is RunState.PAUSED
    r.on_event(TimerEvent(at_ns=3 * NS))
    assert _prog_sends(r.next_actions()) == []
    assert _state_of(r) is RunState.PAUSED
    assert r._single_budget == 0 and not r._single_inflight and _active(r) is None

    for step_idx in range(12):
        if _state_of(r) is not RunState.PAUSED:
            break
        r.on_event(StepOnceCommand(at_ns=(4 + step_idx * 2) * NS))
        r.next_actions()
        if _state_of(r) is not RunState.PAUSED:
            break
        r.on_event(TimerEvent(at_ns=(5 + step_idx * 2) * NS))
        acts = r.next_actions()
        if _state_of(r) is RunState.PAUSED:
            assert _prog_sends(acts) == []
            assert r._single_budget == 0
            if _active(r) is None:
                assert not r._single_inflight


def _rand_paused_event(
    r: ProgramRunner,
    choice: str,
    rng: random.Random,
    pending: set[int],
    now: int,
) -> tuple[int, bool, list[Any]]:
    if choice == "step":
        now += NS
        r.on_event(StepOnceCommand(at_ns=now))
        return now, True, r.next_actions()
    if choice == "timer":
        now += rng.choice((0, 1, 2, 20)) * NS
        r.on_event(TimerEvent(at_ns=now))
        return now, False, r.next_actions()
    if choice == "pause":
        r.on_event(PauseCommand(at_ns=now))
        return now, False, r.next_actions()
    if choice == "value" or not pending:
        r.on_event(ValueEvent({"sv": 1.0}, at_ns=now))
        return now, False, r.next_actions()
    rid = sorted(pending)[rng.randrange(len(pending))]
    pending.discard(rid)
    r.on_event(TxDoneEvent(rid, TxOutcome.ANSWERED, at_ns=now, values={"v": 1}))
    return now, False, r.next_actions()


def test_p2_step_once_random_sequences_no_sends_on_plain_paused_events() -> None:
    send_a = SendStep(send=SendSpec(role="r1", command="a", timeout_ms=20))
    send_b = SendStep(send=SendSpec(role="r1", command="b", timeout_ms=20))
    send_c = SendStep(send=SendSpec(role="r2", command="c", timeout_ms=20))
    send_d = SendStep(send=SendSpec(role="r1", command="d", timeout_ms=20))
    settle = SettleStep(
        id="st",
        value="sv",
        tolerance=1.0,
        hold_ms=50,
        timeout_ms=200,
        target="1",
        min_samples=2,
    )
    base = (
        LoopStep(steps=(), count=0, period_ms=10),
        LoopStep(steps=(), count=3, period_ms=10),
        WaitStep(duration_ms=2, timeout_ms=20),
        send_a,
    )
    looped = (
        LoopStep(steps=(send_b,), count=2, period_ms=15),
        send_c,
    )
    mixed = (WaitStep(duration_ms=1, timeout_ms=10), settle, send_d)
    programs = (base, looped, mixed) * 4
    for seed, prog in enumerate(programs):
        rng = random.Random(1000 + seed)
        r = ProgramRunner.start(_doc(prog, series=SER), PINS, 0, bindings=B)
        pending: set[int] = set()
        for a in r.next_actions():
            if isinstance(a, SendAt):
                pending.add(a.request_id)
        r.on_event(PauseCommand(at_ns=1 * NS))
        assert _prog_sends(r.next_actions()) == []
        now = 1 * NS
        for _ in range(200):
            choice = rng.choice(("step", "timer", "timer", "pause", "tx", "value"))
            now, is_step, acts = _rand_paused_event(r, choice, rng, pending, now)
            for a in acts:
                if isinstance(a, SendAt):
                    pending.add(a.request_id)
            if _state_of(r) is RunState.PAUSED:
                assert r._single_budget == 0
                if not is_step:
                    assert _prog_sends(acts) == []
                if _active(r) is None:
                    assert not r._single_inflight
            if _state_of(r) is RunState.FINISHED:
                break


def _boot_paused_single_step_send() -> tuple[ProgramRunner, int]:
    prog = (
        SendStep(send=SendSpec(role="r1", command="pre", timeout_ms=100)),
        SendStep(
            on_error=OnError.STOP,
            send=SendSpec(role="r1", command="c0", timeout_ms=100, retries=2),
        ),
        SendStep(send=SendSpec(role="r1", command="next", timeout_ms=100)),
    )
    r = ProgramRunner.start(_doc(prog), PINS, 0, bindings=B)
    pre = [a for a in r.next_actions() if isinstance(a, SendAt)]
    assert len(pre) == 1 and pre[0].command_id == "pre"
    r.on_event(PauseCommand(at_ns=1 * NS))
    r.next_actions()
    r.on_event(TxDoneEvent(pre[0].request_id, TxOutcome.ANSWERED, at_ns=2 * NS, values={"v": 1}))
    acts = r.next_actions()
    assert _state_of(r) is RunState.PAUSED and _prog_sends(acts) == []
    r.on_event(StepOnceCommand(at_ns=3 * NS))
    step_sends = _prog_sends(r.next_actions())
    assert len(step_sends) == 1 and step_sends[0].command_id == "c0"
    assert _state_of(r) is RunState.PAUSED and _active(r) is not None
    return r, step_sends[0].request_id


def test_p2_paused_stepped_send_failed_tx_defers_retry_to_resume_and_completes() -> None:
    r, req0 = _boot_paused_single_step_send()
    r.on_event(TxDoneEvent(req0, TxOutcome.TIMEOUT, at_ns=4 * NS))
    acts = r.next_actions()
    assert _state_of(r) is RunState.PAUSED and _prog_sends(acts) == []

    for t in (5, 6, 7):
        r.on_event(TimerEvent(at_ns=t * NS))
        assert _prog_sends(r.next_actions()) == []
        r.on_event(TxDoneEvent(req0, TxOutcome.ERROR, at_ns=t * NS))
        assert _prog_sends(r.next_actions()) == []
        assert _state_of(r) is RunState.PAUSED

    r.on_event(ResumeCommand(at_ns=10 * NS))
    resumed_sends = _prog_sends(r.next_actions())
    assert _state_of(r) is RunState.RUNNING and len(resumed_sends) == 1
    assert resumed_sends[0].command_id == "c0" and resumed_sends[0].request_id != req0

    r.on_event(TxDoneEvent(resumed_sends[0].request_id, TxOutcome.TIMEOUT, at_ns=11 * NS))
    retry2 = _prog_sends(r.next_actions())
    assert len(retry2) == 1 and retry2[0].command_id == "c0"
    r.on_event(TxDoneEvent(retry2[0].request_id, TxOutcome.ERROR, at_ns=12 * NS))
    assert _prog_sends(r.next_actions()) == []
    assert _state_of(r) is RunState.FINISHED and r.outcome is RunOutcome.FAILED


def test_p2_paused_stepped_send_deferred_retry_released_by_step_once_not_timer() -> None:
    r, req0 = _boot_paused_single_step_send()
    r.on_event(TxDoneEvent(req0, TxOutcome.ERROR, at_ns=4 * NS))
    assert _prog_sends(r.next_actions()) == [] and _state_of(r) is RunState.PAUSED

    r.on_event(StepOnceCommand(at_ns=5 * NS))
    r1_sends = _prog_sends(r.next_actions())
    assert len(r1_sends) == 1 and _state_of(r) is RunState.PAUSED

    r.on_event(TxDoneEvent(r1_sends[0].request_id, TxOutcome.TIMEOUT, at_ns=6 * NS))
    assert _prog_sends(r.next_actions()) == [] and _state_of(r) is RunState.PAUSED
    r.on_event(TimerEvent(at_ns=7 * NS))
    assert _prog_sends(r.next_actions()) == [] and _state_of(r) is RunState.PAUSED

    r.on_event(StepOnceCommand(at_ns=8 * NS))
    r2_sends = _prog_sends(r.next_actions())
    assert len(r2_sends) == 1 and r2_sends[0].command_id == "c0"

    r.on_event(
        TxDoneEvent(r2_sends[0].request_id, TxOutcome.ANSWERED, at_ns=9 * NS, values={"v": 2})
    )
    after_ok = r.next_actions()
    assert _state_of(r) is RunState.PAUSED and _prog_sends(after_ok) == []
    assert _active(r) is None and not r._single_inflight

    r.on_event(StepOnceCommand(at_ns=10 * NS))
    nxt = _prog_sends(r.next_actions())
    assert len(nxt) == 1 and nxt[0].command_id == "next"
    r.on_event(TxDoneEvent(nxt[0].request_id, TxOutcome.ANSWERED, at_ns=11 * NS, values={"v": 3}))
    assert _state_of(r) is RunState.PAUSED and _prog_sends(r.next_actions()) == []
    r.on_event(ResumeCommand(at_ns=12 * NS))
    r.next_actions()
    assert _state_of(r) is RunState.FINISHED and r.outcome is RunOutcome.COMPLETED


# --- P2-4 ---------------------------------------------------------------------


def test_p2_4_pure_window_exact_gap_and_hold_boundaries() -> None:
    def win_ok(samples: list[tuple[int, float]], now_ms: int, hold_ms: int = 100) -> bool:
        return settle_window_satisfied(
            samples,
            now_ns=now_ms * NS,
            hold_ns=hold_ms * NS,
            tolerance=0.5,
            target=10.0,
            mode=SettleMode.WITHIN,
            min_samples=2,
            max_gap_ns=50 * NS,
            floor_ns=0,
            hold_since_ns=100 * NS,
        )

    exact = [(100 * NS, 10.0), (150 * NS, 10.0)]
    assert win_ok(exact, 200)  # right age exactly 50 ms, interior gap 50 ms, hold 100 ms exact
    assert not win_ok(exact, 199)  # hold elapsed 99 ms (< hold 100 ms)
    assert not win_ok([(100 * NS, 10.0), (149 * NS, 10.0)], 200)  # right age 51 ms (> 50 ms)
    assert not win_ok([(100 * NS, 10.0), (151 * NS, 10.0)], 200)  # interior gap 51 ms (> 50 ms)
    assert not win_ok([(0, 10.0), (1 * NS, 10.1)], 1000, hold_ms=1000)  # 999 ms silence


def test_p2_4_runner_origin_not_presatisfied_and_dead_sensor_never_settles() -> None:
    r = boot(
        _doc(
            (
                SettleStep(
                    id="st",
                    value="sv",
                    tolerance=1.0,
                    hold_ms=1000,
                    timeout_ms=5000,
                    target="10",
                    min_samples=2,
                    max_gap_ms=None,
                ),
            ),
            series=SER,
        ),
        bindings=B,
        pins=PINS,
        now=0,
    )
    assert _active(r).window_origin_ns == 0
    r.on_event(ValueEvent({"sv": 10.0}, at_ns=0))
    r.on_event(ValueEvent({"sv": 10.1}, at_ns=1 * NS))
    for t_ms in (500, 999, 1000, 1500):
        r.on_event(TimerEvent(at_ns=t_ms * NS))
        assert _active(r) is not None and _active(r).kind == "settle"


# --- P3-5 ---------------------------------------------------------------------


def test_p3_5_service_preflight_dedupes_field_and_expr_issues() -> None:
    bad = ExperimentDocument(
        id="b",
        name="b",
        app_version="0.1.0.0",
        roles=ROLES,
        series=SER,
        program=(
            SettleStep(
                id="st",
                value="sv",
                tolerance=-2.0,
                hold_ms=0,
                timeout_ms=100,
                target="x +",
                on_error=OnError.SKIP,
            ),
        ),
    )
    svc = ProgramService(FakeClock(), FakeTimer(FakeClock()))
    with pytest.raises(RunnerPreflightError) as ei:
        svc.start(bad, {"r1": "s1", "r2": "s2"}, {"s1": FakeHandle("s1")})
    iss = list(ei.value.issues)
    tol = [
        i
        for i in iss
        if i.code == "experiment.value_range"
        and i.args
        and dict(i.args).get("field") == "tolerance"
    ]
    hold = [
        i
        for i in iss
        if i.code == "experiment.value_range" and dict(i.args).get("field") == "hold_ms"
    ]
    assert len(tol) == 1 and len(hold) == 1
    expr_issues = [
        i
        for i in iss
        if i.code == "expr.error.expected_expression"
        or (
            i.code == "program.error.expression"
            and "expr.error" in str(dict(i.args).get("reason", ""))
        )
    ]
    assert len(expr_issues) == 1


# --- P3-7 ---------------------------------------------------------------------


def test_p3_7_controller_surfaces_guard_and_skew_warnings_and_guard_message() -> None:
    from protobench.domain.program.runner import Log
    from protobench.domain.validation import issue

    clock = FakeClock()
    timer = FakeTimer(clock)
    ctrl = ProgramRunController(clock, timer)
    doc = ExperimentDocument(
        id="g",
        name="g",
        app_version="0.1.0.0",
        roles=(Role(id="r1", response_timeout_ms=100),),
        program=(WaitStep(id="w1", duration_ms=1000),),
        guards=(Guard(id="g1", when="True", action=GuardAction.PAUSE, message="SENTINEL"),),
    )
    h = FakeHandle("s1")
    assert ctrl.start(doc, {"r1": "s1"}, {"s1": h})
    ws = ctrl.warnings
    g_warnings = [w for w in ws if w.code == "program.warning.guard_triggered"]
    assert g_warnings and any(
        "SENTINEL" in str(dict(w.args).get("message", "")) for w in g_warnings
    )
    n_before = len(ws)
    ctrl._sync_journal()
    assert len(ctrl.warnings) == n_before

    iss = issue("program.warning.skew_exceeded", step="p", skew_ms="10.000", limit=1)
    ctrl._on_action(Log(message=iss.code, at_ns=clock.monotonic_ns(), issue=iss))
    ctrl._on_action(Log(message=iss.code, at_ns=clock.monotonic_ns(), issue=iss))
    skew_ws = [w for w in ctrl.warnings if w.code == "program.warning.skew_exceeded"]
    assert len(skew_ws) == 1
    ctrl.close()


def test_p3_7_area_status_shows_controller_warnings(qtbot: QtBot, ui_ctx: UiContext) -> None:
    a, *_ = make_area(qtbot, ui_ctx)
    try:
        doc = ExperimentDocument(
            id="gw",
            name="gw",
            app_version="0.1.0.0",
            roles=(Role(id="r1", response_timeout_ms=100),),
            program=(WaitStep(id="w1", duration_ms=1000),),
            guards=(Guard(id="g1", when="True", action=GuardAction.PAUSE, message="UI_SENTINEL"),),
        )
        assert a.controller.start(doc, {"r1": "s1"}, {"s1": FakeHandle("s1")})
        a._on_run_change()
        assert "UI_SENTINEL" in a.status_note.text()
    finally:
        a.shutdown()


def test_p3_8_parallel_role_consistent_for_nested_parallel() -> None:
    inner = ParallelStep(
        id="inner",
        timeout_ms=500,
        branches=(
            Branch(
                "ib1", (SendStep(id="x1", send=SendSpec(role="r1", command="a", timeout_ms=200)),)
            ),
            Branch(
                "ib2", (SendStep(id="y1", send=SendSpec(role="r2", command="b", timeout_ms=200)),)
            ),
        ),
    )
    d_conflict = _doc(
        (
            ParallelStep(
                id="outer",
                timeout_ms=1000,
                branches=(
                    Branch("b1", (inner,)),
                    Branch(
                        "b2",
                        (SendStep(id="z1", send=SendSpec(role="r1", command="c", timeout_ms=200)),),
                    ),
                ),
            ),
        )
    )
    codes = {i.code for i in preflight(d_conflict, B, PINS)}
    assert "program.error.parallel_role" in codes

    inner_ok = ParallelStep(
        id="inner2",
        timeout_ms=500,
        branches=(
            Branch(
                "ic1", (SendStep(id="x2", send=SendSpec(role="r2", command="b", timeout_ms=200)),)
            ),
        ),
    )
    d_ok = _doc(
        (
            ParallelStep(
                id="outer2",
                timeout_ms=1000,
                branches=(
                    Branch("b1", (inner_ok,)),
                    Branch(
                        "b2",
                        (SendStep(id="z2", send=SendSpec(role="r1", command="c", timeout_ms=200)),),
                    ),
                ),
            ),
        )
    )
    assert "program.error.parallel_role" not in {i.code for i in preflight(d_ok, B, PINS)}


# --- P3-9 and defaults branches ------------------------------------------------


def test_p3_9_dry_run_settle_field_and_wait_frame_complete_deterministically() -> None:
    roles = (Role(id="r1", response_timeout_ms=100),)
    d_settle = ExperimentDocument(
        id="ds",
        name="ds",
        roles=roles,
        app_version="0.1.0.0",
        series=(Series(id="s_v", source=SeriesSource("r1", "read", "v")),),
        program=(
            SettleStep(
                id="st",
                value="s_v",
                tolerance=0.5,
                hold_ms=100,
                timeout_ms=500,
                target="1",
                sample=SendSpec(role="r1", command="read", timeout_ms=50),
                period_ms=20,
            ),
        ),
    )
    d_wf = ExperimentDocument(
        id="dw",
        name="dw",
        roles=roles,
        app_version="0.1.0.0",
        program=(WaitFrameStep(id="wf", role="r1", command="push", timeout_ms=100),),
    )
    r1 = DryRunDriver.run_document(d_settle, bindings={"r1": "s1"})
    r2 = DryRunDriver.run_document(d_wf, bindings={"r1": "s1"})
    assert r1.outcome is RunOutcome.COMPLETED and r2.outcome is RunOutcome.COMPLETED
    s1 = DryRunDriver.run_document(d_settle, bindings={"r1": "s1"}, time_scale=1.0)
    s10 = DryRunDriver.run_document(d_settle, bindings={"r1": "s1"}, time_scale=10.0)
    assert s1.journal == s10.journal and s1.virtual_elapsed_ns == s10.virtual_elapsed_ns


def test_program_defaults_extra_branches_covered() -> None:
    model = ExperimentDocument(
        id="m",
        name="m",
        roles=(Role(id="r1"),),
        variables=(Variable(id="srs1", initial=0),),
    )
    st, extra = w27_default_step(StepKind.SETTLE, "s1", "missing_role", model)
    assert isinstance(st, SettleStep) and len(extra) == 1 and st.value == extra[0].id
    assert st.value.startswith("srs1_")
    wf_node, _ = w27_default_step(StepKind.WAIT_FRAME, "w1", "missing_role", model)
    assert isinstance(wf_node, WaitFrameStep) and wf_node.role == "r1"
    with pytest.raises(ValueError):
        w27_default_step(StepKind.SEND, "s9", "r1", model)


def test_qt_timer_parented_to_app_for_clean_teardown() -> None:
    from PySide6.QtCore import QCoreApplication

    from protobench.presentation.program_tab.qt_timer import QtTimer

    qt = QtTimer()
    assert qt.parent() is QCoreApplication.instance()
    qt.call_at(0, lambda: None)
    qt.close()
    assert qt._closed is True
