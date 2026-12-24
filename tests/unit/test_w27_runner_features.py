"""W27 pure runner tests: parallel, settle, wait_frame, skew, monitors, guards, preflight."""

from __future__ import annotations

from dataclasses import replace
from typing import Any


from protobench.domain.model.experiment import (
    Branch,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    Guard,
    GuardAction,
    JoinMode,
    LogStep,
    LoopStep,
    Monitor,
    OnError,
    ParallelStep,
    PromptMode,
    PromptStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    SetStep,
    SettleMode,
    SettleStep,
    Step,
    Variable,
    WaitFrameStep,
    WaitStep,
)
from protobench.domain.program.monitor import settle_window_satisfied
from protobench.domain.program.runner import (
    DEFAULT_PARALLEL_LEAD_MS,
    Cancel,
    Done,
    FrameEvent,
    Log,
    PauseCommand,
    ProgramRunner,
    Prompt,
    PromptAnswerEvent,
    ProtocolPin,
    ResumeCommand,
    RunOutcome,
    RunState,
    SendAt,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    ValueEvent,
    preflight,
)

NS = 1_000_000
B = {"r1": "s1", "r2": "s2", "r3": "s3"}
PINS = {sid: ProtocolPin(default_timeout_ms=200, digest="d") for sid in set(B.values())}


def state_of(r: ProgramRunner) -> RunState:
    return r.state


def active_of(r: ProgramRunner) -> Any:
    return r._active


def of(actions: list[Any], cls: type) -> list[Any]:
    return [a for a in actions if isinstance(a, cls)]


def make_doc(
    steps: tuple[Step, ...],
    *,
    roles: tuple[Role, ...] | None = None,
    monitors: tuple[Monitor, ...] = (),
    guards: tuple[Guard, ...] = (),
    series: tuple[Series, ...] = (),
    variables: tuple[Variable, ...] = (),
    policy: FaultPolicy | None = None,
    bindings: dict[str, str] | None = None,
) -> ExperimentDocument:
    bmap = B if bindings is None else bindings
    role_list: list[Role] = []
    for rid in sorted(set(bmap)):
        role_list.append(Role(id=rid, response_timeout_ms=200))
    return ExperimentDocument(
        id="w27",
        name="W27",
        app_version="0.1.0.0",
        roles=roles if roles is not None else tuple(role_list),
        variables=variables,
        series=series,
        program=steps,
        monitors=monitors,
        guards=guards,
        fault_policy=policy or FaultPolicy(on_step_error=FaultAction.HOLD),
    )


def boot(
    doc: ExperimentDocument,
    *,
    now: int = 1_000_000_000,
    bindings: dict[str, str] | None = None,
    pins: dict[str, ProtocolPin] | None = None,
) -> ProgramRunner:
    bmap = B if bindings is None else bindings
    pin_map = PINS if pins is None else pins
    return ProgramRunner.start(doc, pin_map, now, bindings=bmap)


def with_cleanup(roles: tuple[Role, ...], cleanup_cmd: str = "safe") -> tuple[Role, ...]:
    return tuple(
        Role(
            id=r.id,
            response_timeout_ms=r.response_timeout_ms,
            protocol=r.protocol,
            cleanup=CleanupBlock(
                deadline_ms=2000,
                steps=(
                    SendStep(
                        id=f"c_{r.id}",
                        send=SendSpec(role=r.id, command=cleanup_cmd, timeout_ms=100),
                    ),
                ),
            ),
        )
        for r in roles
    )


# --- Preflight --------------------------------------------------------------


def test_preflight_accepts_valid_w27_steps_monitors_guards() -> None:
    series = (Series(id="t", source=SeriesSource("r1", "read", "temp")),)
    doc = make_doc(
        (
            ParallelStep(
                id="p",
                timeout_ms=1000,
                branches=(
                    Branch(
                        "b1",
                        (SendStep(id="s1", send=SendSpec(role="r1", command="a", timeout_ms=100)),),
                    ),
                    Branch(
                        "b2",
                        (SendStep(id="s2", send=SendSpec(role="r2", command="b", timeout_ms=100)),),
                    ),
                ),
            ),
            SettleStep(
                id="st", value="t", tolerance=0.5, hold_ms=200, timeout_ms=2000, target="20"
            ),
            WaitFrameStep(id="wf", role="r2", command="push", timeout_ms=500),
        ),
        series=series,
        monitors=(
            Monitor(
                id="m1", send=SendSpec(role="r1", command="read", timeout_ms=50), period_ms=100
            ),
        ),
        guards=(Guard(id="g1", when="r1.read.temp > 90", action=GuardAction.EMERGENCY_STOP),),
    )
    assert preflight(doc, B, PINS) == ()
    r = boot(doc)
    assert state_of(r) is RunState.RUNNING


def test_preflight_rejects_malformed_parallel_settle_wait_frame_and_monitor_guard() -> None:
    bad_parallel = make_doc((ParallelStep(id="p", timeout_ms=0, branches=(Branch("only", ()),)),))
    codes = {i.code for i in preflight(bad_parallel, B, PINS)}
    assert "program.error.missing_timeout" in codes
    assert preflight(bad_parallel, B, PINS)  # branch count also reported

    same_role_par = make_doc(
        (
            ParallelStep(
                id="p",
                timeout_ms=500,
                branches=(
                    Branch(
                        "b1",
                        (SendStep(id="s1", send=SendSpec(role="r1", command="a", timeout_ms=50)),),
                    ),
                    Branch(
                        "b2",
                        (SendStep(id="s2", send=SendSpec(role="r1", command="b", timeout_ms=50)),),
                    ),
                ),
            ),
        )
    )
    assert "program.error.parallel_role" in {i.code for i in preflight(same_role_par, B, PINS)}

    unbound_wf = make_doc((WaitFrameStep(id="w", role="ghost", command="x", timeout_ms=50),))
    assert "program.error.missing_binding" in {i.code for i in preflight(unbound_wf, B, PINS)}

    bad_monitor = make_doc(
        (),
        monitors=(Monitor(id="m1", send=SendSpec(role="unbound", command="read", timeout_ms=50)),),
    )
    assert preflight(bad_monitor, B, PINS)
    bad_mon_period = make_doc(
        (),
        monitors=(
            Monitor(id="m1", send=SendSpec(role="r1", command="read", timeout_ms=50), period_ms=0),
        ),
    )
    assert "program.error.invalid_period" in {i.code for i in preflight(bad_mon_period, B, PINS)}

    bad_guard_expr = make_doc(
        (), guards=(Guard(id="g", when="r1.read.temp >", action=GuardAction.STOP),)
    )
    assert "program.error.expression" in {i.code for i in preflight(bad_guard_expr, B, PINS)}
    unknown_var_guard = make_doc(
        (), guards=(Guard(id="g", when="ghost_var > 1", action=GuardAction.STOP),)
    )
    assert "program.error.unknown_variable" in {
        i.code for i in preflight(unknown_var_guard, B, PINS)
    }
    bad_guard_role = make_doc(
        (), guards=(Guard(id="g", when="r9.read.temp > 1", action=GuardAction.STOP),)
    )
    assert preflight(bad_guard_role, B, PINS)


# --- Parallel join, cancel, timeout, common send instant, skew --------------


def test_parallel_join_all_common_send_instant_and_skew_journalled() -> None:
    doc = make_doc(
        (
            ParallelStep(
                id="p",
                timeout_ms=2000,
                branches=(
                    Branch(
                        "b1",
                        (
                            SendStep(
                                id="sa", send=SendSpec(role="r1", command="a", timeout_ms=1000)
                            ),
                        ),
                    ),
                    Branch(
                        "b2",
                        (
                            SendStep(
                                id="sb", send=SendSpec(role="r2", command="b", timeout_ms=1000)
                            ),
                        ),
                    ),
                ),
            ),
            LogStep(id="after", message="joined"),
        )
    )
    r = boot(doc)
    acts = r.next_actions()
    sends = of(acts, SendAt)
    assert len(sends) == 2 and r.state is RunState.RUNNING
    expected_at = 1_000_000_000 + DEFAULT_PARALLEL_LEAD_MS * NS
    assert all(s.at_ns == expected_at for s in sends), [s.at_ns for s in sends]
    s1 = next(s for s in sends if s.role == "r1")
    s2 = next(s for s in sends if s.role == "r2")
    now = expected_at + 20 * NS
    r.on_event(
        TxDoneEvent(
            s1.request_id,
            TxOutcome.ANSWERED,
            at_ns=now,
            values={"v": 1},
            sent_at_ns=expected_at + 1 * NS,
        )
    )
    mid = r.next_actions()
    assert not of(mid, Log) and not [s for s in of(mid, SendAt) if not s.is_cleanup]
    # Branch B finishes 6 ms later in t_tx -> skew is 6 ms.
    r.on_event(
        TxDoneEvent(
            s2.request_id,
            TxOutcome.ANSWERED,
            at_ns=now + 5 * NS,
            values={"v": 2},
            sent_at_ns=expected_at + 7 * NS,
        )
    )
    done_acts = r.next_actions()
    assert [x.message for x in of(done_acts, Log) if x.step_id == "after"] == ["joined"]
    assert of(done_acts, Done)[0].outcome is RunOutcome.COMPLETED
    assert r.parallel_skews_ns["p"] == 6 * NS
    assert any(j.kind == "skew" and j.detail == str(6 * NS) for j in r.journal)


def test_parallel_max_skew_warning_default_and_stop_policy() -> None:
    def run_par(on_error: OnError) -> tuple[ProgramRunner, list[Any]]:
        doc = make_doc(
            (
                ParallelStep(
                    id="p",
                    timeout_ms=2000,
                    max_skew_ms=2,
                    on_error=on_error,
                    branches=(
                        Branch(
                            "b1",
                            (
                                SendStep(
                                    id="sa", send=SendSpec(role="r1", command="a", timeout_ms=1000)
                                ),
                            ),
                        ),
                        Branch(
                            "b2",
                            (
                                SendStep(
                                    id="sb", send=SendSpec(role="r2", command="b", timeout_ms=1000)
                                ),
                            ),
                        ),
                    ),
                ),
                LogStep(id="after", message="after"),
            )
        )
        r = boot(doc)
        s1, s2 = of(r.next_actions(), SendAt)
        base = 1_000_000_000 + DEFAULT_PARALLEL_LEAD_MS * NS
        r.on_event(
            TxDoneEvent(s1.request_id, TxOutcome.ANSWERED, at_ns=base + 20 * NS, sent_at_ns=base)
        )
        r.on_event(
            TxDoneEvent(
                s2.request_id, TxOutcome.ANSWERED, at_ns=base + 25 * NS, sent_at_ns=base + 5 * NS
            )
        )
        return r, r.next_actions()

    r_warn, acts_warn = run_par(OnError.INHERIT)
    assert [a.issue.code for a in of(acts_warn, Log) if a.issue is not None][:1] == [
        "program.warning.skew_exceeded"
    ]
    assert r_warn.parallel_skews_ns["p"] == 5 * NS

    r_stop, _acts_stop = run_par(OnError.STOP)
    # STOP error policy stops with cleanup; role verdicts NOT_NEEDED since no cleanup blocks.
    assert r_stop.state is RunState.STOPPING or r_stop.state is RunState.FINISHED
    while r_stop.state is not RunState.FINISHED:
        r_stop.on_event(TimerEvent(r_stop._now_ns + 1 * NS))
    assert r_stop.outcome is RunOutcome.FAILED


def test_parallel_join_any_cancels_siblings_and_advances_immediately() -> None:
    doc = make_doc(
        (
            ParallelStep(
                id="p",
                join=JoinMode.ANY,
                timeout_ms=5000,
                branches=(
                    Branch("b1", (WaitStep(id="w1", duration_ms=30),)),
                    Branch(
                        "b2",
                        (
                            SendStep(
                                id="sb", send=SendSpec(role="r2", command="slow", timeout_ms=3000)
                            ),
                        ),
                    ),
                ),
            ),
            LogStep(id="after", message="race_done"),
        )
    )
    r = boot(doc)
    sends = of(r.next_actions(), SendAt)
    assert len(sends) == 1 and sends[0].command_id == "slow"
    r.on_event(TimerEvent(1_000_000_000 + 30 * NS))
    acts = r.next_actions()
    cancels = of(acts, Cancel)
    assert any(c.request_id == sends[0].request_id for c in cancels)
    assert [a.message for a in of(acts, Log) if a.step_id == "after"] == ["race_done"]


def test_parallel_branch_failure_cancels_new_sibling_sends_and_applies_parallel_policy() -> None:
    doc = make_doc(
        (
            ParallelStep(
                id="p",
                on_error=OnError.SKIP,
                timeout_ms=3000,
                branches=(
                    Branch(
                        "b1",
                        (
                            SendStep(
                                id="sa", send=SendSpec(role="r1", command="bad", timeout_ms=100)
                            ),
                        ),
                    ),
                    Branch(
                        "b2",
                        (
                            LoopStep(
                                id="lp",
                                count=100,
                                steps=(
                                    SendStep(
                                        id="sb",
                                        send=SendSpec(role="r2", command="poll", timeout_ms=500),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            LogStep(id="after", message="continued"),
        )
    )
    r = boot(doc)
    sends = of(r.next_actions(), SendAt)
    s_b = next(s for s in sends if s.role == "r2")
    s_a = next(s for s in sends if s.role == "r1")
    t1 = 1_100_000_000
    # Branch A fails -> sibling B loop must not send new commands; B in-flight finishes.
    r.on_event(TxDoneEvent(s_a.request_id, TxOutcome.ERROR, at_ns=t1))
    after_fail = r.next_actions()
    assert not [s for s in of(after_fail, SendAt) if not s.is_cleanup]
    r.on_event(TxDoneEvent(s_b.request_id, TxOutcome.ANSWERED, at_ns=t1 + 5 * NS))
    after_b = r.next_actions()
    assert not [s for s in of(after_b, SendAt) if not s.is_cleanup]
    assert [a.message for a in of(after_b, Log) if a.step_id == "after"] == ["continued"]
    assert any(
        isinstance(a, Log) and a.issue and a.issue.code == "program.warning.step_skipped"
        for a in after_b
    )


def test_parallel_branch_failure_stop_policy_stops_with_cleanup() -> None:
    roles = with_cleanup((Role(id="r1", response_timeout_ms=200),))
    doc = make_doc(
        (
            ParallelStep(
                id="p",
                on_error=OnError.STOP,
                timeout_ms=3000,
                branches=(
                    Branch(
                        "b1",
                        (
                            SendStep(
                                id="sa", send=SendSpec(role="r1", command="bad", timeout_ms=100)
                            ),
                        ),
                    ),
                    Branch("b2", (WaitStep(id="w2", duration_ms=50),)),
                ),
            ),
        ),
        roles=roles,
    )
    r = boot(doc)
    s_a = next(s for s in of(r.next_actions(), SendAt) if s.role == "r1")
    r.on_event(TxDoneEvent(s_a.request_id, TxOutcome.TIMEOUT, at_ns=1_050_000_000))
    acts = r.next_actions()
    cleanup_sends = [s for s in of(acts, SendAt) if s.is_cleanup]
    assert [s.command_id for s in cleanup_sends] == ["safe"]
    c_req = cleanup_sends[0].request_id
    r.on_event(TxDoneEvent(c_req, TxOutcome.ANSWERED, at_ns=1_051_000_000))
    done = of(r.next_actions(), Done)
    assert len(done) == 1 and done[0].outcome is RunOutcome.FAILED
    assert r.state is RunState.FINISHED


def test_parallel_timeout_bounds_join_exact_virtual_deadline() -> None:
    doc = make_doc(
        (
            ParallelStep(
                id="p",
                on_error=OnError.SKIP,
                timeout_ms=50,
                branches=(
                    Branch("b1", (WaitStep(id="w1", duration_ms=1000),)),
                    Branch("b2", (WaitStep(id="w2", duration_ms=2000),)),
                ),
            ),
            LogStep(id="after", message="after"),
        )
    )
    r = boot(doc)
    r.next_actions()
    assert r.next_timer_ns() == 1_000_000_000 + 50 * NS
    r.on_event(TimerEvent(1_000_000_000 + 50 * NS))
    acts = r.next_actions()
    assert any(a.step_id == "after" for a in of(acts, Log))
    assert any(
        isinstance(a, Log) and a.issue and a.issue.code == "program.warning.step_skipped"
        for a in acts
    )


def test_parallel_branch_prompt_blocks_only_its_branch() -> None:
    doc = make_doc(
        (
            ParallelStep(
                id="p",
                timeout_ms=2000,
                branches=(
                    Branch(
                        "b1", (PromptStep(id="pr", message="Confirm", mode=PromptMode.CONFIRM),)
                    ),
                    Branch(
                        "b2",
                        (
                            SendStep(
                                id="sb", send=SendSpec(role="r2", command="go", timeout_ms=200)
                            ),
                        ),
                    ),
                ),
            ),
            LogStep(id="after", message="both_done"),
        )
    )
    r2 = boot(doc)
    batch = r2.next_actions()
    sb = next(s for s in of(batch, SendAt))
    prompt_list = of(batch, Prompt)
    assert len(prompt_list) == 1
    pid = prompt_list[0].prompt_id
    r2.on_event(TxDoneEvent(sb.request_id, TxOutcome.ANSWERED, at_ns=1_010_000_000))
    assert not [a for a in of(r2.next_actions(), Log) if a.step_id == "after"]
    r2.on_event(PromptAnswerEvent(pid, True, 1_020_000_000))
    assert [a.message for a in of(r2.next_actions(), Log) if a.step_id == "after"] == ["both_done"]


def test_nested_parallel_inside_branch_completes() -> None:
    inner = ParallelStep(
        id="inner",
        timeout_ms=1000,
        branches=(
            Branch(
                "i1", (SendStep(id="ia", send=SendSpec(role="r1", command="a", timeout_ms=200)),)
            ),
            Branch(
                "i2", (SendStep(id="ib", send=SendSpec(role="r3", command="c", timeout_ms=200)),)
            ),
        ),
    )
    outer = ParallelStep(
        id="outer",
        timeout_ms=3000,
        branches=(
            Branch("o1", (inner,)),
            Branch(
                "o2", (SendStep(id="ob", send=SendSpec(role="r2", command="b", timeout_ms=200)),)
            ),
        ),
    )
    r = boot(make_doc((outer, LogStep(id="after", message="done"))))
    pending = {s.request_id: s for s in of(r.next_actions(), SendAt)}
    assert len(pending) == 3
    now = 1_010_000_000
    guard = 0
    seen_logs: list[Log] = []
    while pending:
        guard += 1
        assert guard < 50
        rid = sorted(pending)[0]
        pending.pop(rid)
        r.on_event(TxDoneEvent(rid, TxOutcome.ANSWERED, at_ns=now))
        batch = r.next_actions()
        seen_logs.extend(of(batch, Log))
        for ns in of(batch, SendAt):
            pending[ns.request_id] = ns
        now += 1 * NS
    seen_logs.extend(of(r.next_actions(), Log))
    assert any(a.step_id == "after" and a.message == "done" for a in seen_logs)


# --- Wait frame -------------------------------------------------------------


def test_wait_frame_matches_session_and_command_and_records_values() -> None:
    doc = make_doc(
        (
            WaitFrameStep(id="wf", role="r1", command="push", timeout_ms=500),
            SendStep(
                id="after",
                send=SendSpec(
                    role="r2", command="use", params_expr=(("v", "r1.push.v"),), timeout_ms=100
                ),
            ),
        )
    )
    r = boot(doc)
    assert state_of(r) is RunState.RUNNING
    r.on_event(FrameEvent("s2", "push", {"v": 99}, at_ns=1_001_000_000, role="r2"))
    r.on_event(FrameEvent("s1", "other", {"v": 5}, at_ns=1_002_000_000, role="r1"))
    assert state_of(r) is RunState.RUNNING and not of(r.next_actions(), SendAt)
    r.on_event(FrameEvent("s1", "push", {"v": 42}, at_ns=1_003_000_000, role="r1"))
    sends = of(r.next_actions(), SendAt)
    assert len(sends) == 1 and dict(sends[0].params)["v"] == 42
    assert r.next_timer_ns() is not None


def test_wait_frame_timeout_exact_deadline_and_skip() -> None:
    doc = make_doc(
        (
            WaitFrameStep(
                id="wf", role="r1", command="push", timeout_ms=250, on_error=OnError.SKIP
            ),
            LogStep(id="after", message="ok"),
        )
    )
    r = boot(doc)
    assert r.next_timer_ns() == 1_000_000_000 + 250 * NS
    r.on_event(TimerEvent(1_000_000_000 + 250 * NS - 1))
    assert not of(r.next_actions(), Log)
    r.on_event(TimerEvent(1_000_000_000 + 250 * NS))
    assert [a.message for a in of(r.next_actions(), Log) if a.step_id == "after"] == ["ok"]


# --- Settle -----------------------------------------------------------------


def _temp_series() -> tuple[Series, ...]:
    return (Series(id="t_series", source=SeriesSource("r1", "read", "temp")),)


def test_settle_within_window_coverage_gap_and_exact_completion() -> None:
    st = SettleStep(
        id="st",
        value="t_series",
        mode=SettleMode.WITHIN,
        tolerance=0.5,
        hold_ms=1000,
        timeout_ms=10_000,
        target="20.0",
        min_samples=3,
        max_gap_ms=400,
    )
    r = boot(make_doc((st,), series=_temp_series()))
    t0 = 1_000_000_000
    # Samples every 250 ms from t0; max_gap 300 ms, hold 1000 ms, min_samples 3.
    r.on_event(ValueEvent({"r1.read.temp": 20.1}, at_ns=t0))
    for k in range(1, 3):
        r.on_event(ValueEvent({"r1.read.temp": 20.1}, at_ns=t0 + k * 250 * NS))
    # At t0+500 window starts at t0-500; oldest sample t0 is 500 ms
    # after window start (> max_gap 300).
    r.on_event(TimerEvent(t0 + 500 * NS))
    assert active_of(r) is not None
    # Sample at t0+750 makes window start t0-250; oldest sample t0 is 250 ms after start (<=300).
    r.on_event(ValueEvent({"r1.read.temp": 20.1}, at_ns=t0 + 750 * NS))
    assert active_of(r) is not None
    r.on_event(ValueEvent({"r1.read.temp": 20.1}, at_ns=t0 + 999 * NS))
    assert active_of(r) is not None
    r.on_event(ValueEvent({"r1.read.temp": 20.1}, at_ns=t0 + 1000 * NS))
    assert active_of(r) is None


def test_settle_band_restart_and_stable_timeout_hold_default() -> None:
    st = SettleStep(
        id="st",
        value="t_series",
        mode=SettleMode.STABLE,
        tolerance=0.2,
        hold_ms=500,
        timeout_ms=1200,
        min_samples=2,
        max_gap_ms=300,
    )
    r = boot(make_doc((st,), series=_temp_series()))
    t0 = 1_000_000_000
    for k, val in enumerate((20.0, 20.05, 20.08, 20.1)):
        r.on_event(ValueEvent({"t_series": val}, at_ns=t0 + k * 200 * NS))
    # At t0+600 window [t0+100, t0+600] has samples at 200,400,600:
    # oldest 100 ms from start (<=300),
    # gaps 200 ms (<=300), span 0.05 <= 0.2 -> settled.
    assert active_of(r) is None

    st2 = SettleStep(
        id="st2",
        value="t_series",
        mode=SettleMode.STABLE,
        tolerance=0.05,
        hold_ms=200,
        timeout_ms=1000,
    )
    r2 = boot(make_doc((st2,), series=_temp_series()))
    for k in range(10):
        val = 20.0 if k % 2 == 0 else 21.0
        r2.on_event(ValueEvent({"t_series": val}, at_ns=t0 + k * 100 * NS))
    assert active_of(r2) is not None
    r2.on_event(TimerEvent(t0 + 1000 * NS))
    assert state_of(r2) is RunState.HOLD


def test_settle_within_out_of_band_restarts_window_and_pause_restarts() -> None:
    st = SettleStep(
        id="st", value="t_series", tolerance=0.5, hold_ms=500, timeout_ms=10_000, target="20"
    )
    r_first = boot(make_doc((st,), series=_temp_series()))
    t0 = 1_000_000_000
    r_first.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0))
    r_first.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0 + 250 * NS))
    r_first.on_event(TimerEvent(t0 + 500 * NS))
    assert active_of(r_first) is None

    r_second = boot(make_doc((st,), series=_temp_series()))
    r_second.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0))
    r_second.on_event(ValueEvent({"t_series": 25.0}, at_ns=t0 + 300 * NS))
    r_second.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0 + 400 * NS))
    r_second.on_event(TimerEvent(t0 + 500 * NS))
    assert active_of(r_second) is not None
    r_second.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0 + 800 * NS))
    assert active_of(r_second) is None

    r_third = boot(make_doc((st,), series=_temp_series()))
    r_third.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0))
    r_third.on_event(PauseCommand(at_ns=t0 + 100 * NS))
    r_third.on_event(ResumeCommand(at_ns=t0 + 10_000 * NS))
    assert active_of(r_third) is not None
    r_third.on_event(TimerEvent(t0 + 10_500 * NS))
    assert active_of(r_third) is not None
    r_third.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0 + 10_200 * NS))
    r_third.on_event(ValueEvent({"t_series": 20.0}, at_ns=t0 + 10_500 * NS))
    assert active_of(r_third) is None


def test_settle_own_sample_exchange_and_emergency_stop_cleanup_order() -> None:
    roles = with_cleanup((Role(id="r1", response_timeout_ms=200),))
    st = SettleStep(
        id="st",
        value="t_series",
        tolerance=0.5,
        hold_ms=500,
        timeout_ms=5000,
        target="20",
        sample=SendSpec(role="r1", command="read_t", timeout_ms=50),
        period_ms=100,
        min_samples=2,
    )
    doc = make_doc((st,), roles=roles, series=_temp_series(), bindings={"r1": "s1"})
    r = boot(doc, bindings={"r1": "s1"}, pins={"s1": ProtocolPin(default_timeout_ms=200)})
    first = of(r.next_actions(), SendAt)
    assert len(first) == 1 and first[0].command_id == "read_t" and not first[0].is_cleanup
    # Complete sample 0 at t0+20ms with in-band temperature.
    r.on_event(
        TxDoneEvent(
            first[0].request_id, TxOutcome.ANSWERED, at_ns=1_020_000_000, values={"temp": 20.0}
        )
    )
    r.next_actions()
    # Advance to next sample tick t0+100ms.
    r.on_event(TimerEvent(1_100_000_000))
    s2 = of(r.next_actions(), SendAt)
    assert len(s2) == 1 and s2[0].command_id == "read_t"
    r.on_event(
        TxDoneEvent(
            s2[0].request_id, TxOutcome.ANSWERED, at_ns=1_110_000_000, values={"temp": 20.1}
        )
    )
    r.on_event(TimerEvent(1_300_000_000))
    r.next_actions()  # drain pre-stop settle sample actions
    # Still settling (window not yet full); emergency stop during settle.
    assert active_of(r) is not None and active_of(r).kind == "settle"
    r.on_event(StopCommand(at_ns=1_320_000_000, emergency=True))
    stop_acts = r.next_actions()
    non_cleanup_sends = [s for s in of(stop_acts, SendAt) if not s.is_cleanup]
    assert non_cleanup_sends == []
    cleanup_sends = [s for s in of(stop_acts, SendAt) if s.is_cleanup]
    assert [s.command_id for s in cleanup_sends] == ["safe"]
    cancels = of(stop_acts, Cancel)
    assert cancels and stop_acts.index(cancels[0]) < stop_acts.index(cleanup_sends[0])
    # Further timer events while cleanup pending never emit program or monitor sends.
    r.on_event(TimerEvent(1_400_000_000))
    later = r.next_actions()
    assert not [s for s in of(later, SendAt) if not s.is_cleanup]


# --- Monitors ---------------------------------------------------------------


def test_monitor_periodic_cadence_feeds_series_and_stops_at_cleanup() -> None:
    m = Monitor(
        id="m1",
        send=SendSpec(role="r1", command="read", timeout_ms=50),
        period_ms=100,
        max_misses=3,
    )
    r = boot(make_doc((WaitStep(id="w", duration_ms=1000),), monitors=(m,), series=_temp_series()))
    polls = of(r.next_actions(), SendAt)
    assert len(polls) == 1 and polls[0].is_monitor and polls[0].role == "r1"
    # Complete first poll with temp value.
    r.on_event(
        TxDoneEvent(
            polls[0].request_id, TxOutcome.ANSWERED, at_ns=1_010_000_000, values={"temp": 21.5}
        )
    )
    r.next_actions()
    assert r._ext.get("r1.read.temp") == 21.5
    # Next monitor due on drift-free grid around t0+100ms (not drifting by response latency).
    nt = r.next_timer_ns()
    assert nt is not None and nt <= 1_100_000_000
    r.on_event(TimerEvent(1_100_000_000))
    p2 = of(r.next_actions(), SendAt)
    assert len(p2) == 1 and p2[0].is_monitor
    # Emergency stop -> cleanup Cancel first, zero monitor polls afterwards.
    r.on_event(StopCommand(at_ns=1_110_000_000, emergency=True))
    s_acts = r.next_actions()
    assert not [s for s in of(s_acts, SendAt) if s.is_monitor]
    r.on_event(TimerEvent(1_200_000_000))
    assert not [s for s in of(r.next_actions(), SendAt) if s.is_monitor]


def test_monitor_during_pause_false_and_max_misses_role_fault() -> None:
    m = Monitor(
        id="m1",
        send=SendSpec(role="r1", command="read", timeout_ms=50),
        period_ms=100,
        during_pause=False,
        max_misses=2,
    )
    r = boot(make_doc((WaitStep(id="w", duration_ms=5000),), monitors=(m,)))
    first = of(r.next_actions(), SendAt)[0]
    r.on_event(PauseCommand(at_ns=1_005_000_000))
    # In-flight monitor tx finishes while paused.
    r.on_event(
        TxDoneEvent(
            first.request_id, TxOutcome.ANSWERED, at_ns=1_010_000_000, values={"temp": 20.0}
        )
    )
    r.next_actions()
    r.on_event(TimerEvent(1_200_000_000))
    assert not [s for s in of(r.next_actions(), SendAt) if s.is_monitor]

    m2 = replace(m, during_pause=True)
    r2 = boot(make_doc((WaitStep(id="w", duration_ms=5000),), monitors=(m2,)))
    p1 = of(r2.next_actions(), SendAt)[0]
    r2.on_event(TxDoneEvent(p1.request_id, TxOutcome.TIMEOUT, at_ns=1_050_000_000))
    r2.next_actions()
    assert state_of(r2) is RunState.RUNNING
    r2.on_event(TimerEvent(1_100_000_000))
    p2 = of(r2.next_actions(), SendAt)[0]
    r2.on_event(TxDoneEvent(p2.request_id, TxOutcome.TIMEOUT, at_ns=1_150_000_000))
    # Second consecutive miss reaches max_misses=2 -> role fault via fault policy (HOLD default).
    assert r2.state in (RunState.HOLD, RunState.STOPPING, RunState.FINISHED)


# --- Guards -----------------------------------------------------------------


def test_guard_emergency_stop_immediate_on_sample_and_cleanup() -> None:
    roles = with_cleanup((Role(id="r1", response_timeout_ms=200),))
    g = Guard(id="g_hot", when="r1.read.temp >= 96", action=GuardAction.EMERGENCY_STOP)
    m = Monitor(id="m1", send=SendSpec(role="r1", command="read", timeout_ms=40), period_ms=50)
    r = boot(
        make_doc(
            (WaitStep(id="w", duration_ms=60_000),),
            roles=roles,
            monitors=(m,),
            guards=(g,),
            bindings={"r1": "s1"},
        ),
        bindings={"r1": "s1"},
        pins={"s1": ProtocolPin(default_timeout_ms=200)},
    )
    polls = of(r.next_actions(), SendAt)
    mon_poll = next(s for s in polls if s.is_monitor)
    r.on_event(
        TxDoneEvent(
            mon_poll.request_id, TxOutcome.ANSWERED, at_ns=1_005_000_000, values={"temp": 80.0}
        )
    )
    acts_ok = r.next_actions()
    assert not any(isinstance(a, Done) for a in acts_ok)
    # Next monitor poll on 50 ms grid at t0+50 ms = 1_050_000_000.
    r.on_event(TimerEvent(1_050_000_000))
    p2 = next(s for s in of(r.next_actions(), SendAt) if s.is_monitor)
    # Runaway sample reaching 96 on current monitor poll triggers emergency stop and cleanup.
    r.on_event(
        TxDoneEvent(p2.request_id, TxOutcome.ANSWERED, at_ns=1_050_000_000, values={"temp": 96.2})
    )
    acts_stop = r.next_actions()
    assert not [s for s in of(acts_stop, SendAt) if not s.is_cleanup]
    cs = of(acts_stop, SendAt)
    assert [s.command_id for s in cs if s.is_cleanup] == ["safe"]
    assert any(
        a.issue is not None and a.issue.code == "program.warning.guard_triggered"
        for a in of(acts_stop, Log)
    )


def test_guard_pause_and_graceful_stop_actions_and_variable_input() -> None:
    g_pause = Guard(id="gp", when="r1.read.level > 5", action=GuardAction.PAUSE)
    doc = make_doc(
        (WaitStep(id="w", duration_ms=10_000),),
        variables=(Variable(id="level", initial=0.0),),
        guards=(g_pause,),
    )
    r = boot(doc)
    r.on_event(ValueEvent({"r1.read.level": 6.0}, at_ns=1_010_000_000))
    st_paused: RunState = r.state
    assert st_paused is RunState.PAUSED
    r.on_event(ResumeCommand(at_ns=1_020_000_000))
    st_resumed: RunState = r.state
    assert st_resumed is RunState.RUNNING

    # Guard driven by program Set variable input fires right after SetStep executes.
    g_var = Guard(id="gv", when="level > 5", action=GuardAction.PAUSE)
    r_var = boot(
        make_doc(
            (SetStep(id="sv", variable="level", value="6"), LogStep(id="after_var", message="no")),
            variables=(Variable(id="level", initial=0.0),),
            guards=(g_var,),
        )
    )
    r_var.next_actions()
    assert r_var.state is RunState.PAUSED
    assert not any(
        a.step_id == "after_var" for a in r_var.journal if a.kind == "log" and a.detail == "no"
    )

    g_stop = Guard(id="gs", when="r1.read.level > 5", action=GuardAction.STOP)
    r2 = boot(
        make_doc(
            (WaitStep(id="w", duration_ms=10_000),),
            variables=(Variable(id="level", initial=0.0),),
            guards=(g_stop,),
        )
    )
    r2.on_event(ValueEvent({"r1.read.level": 7.0}, at_ns=1_010_000_000))
    assert r2.state in (RunState.STOPPING, RunState.FINISHED)
    assert r2._final_outcome is RunOutcome.STOPPED


# --- Pure settle window math ------------------------------------------------


def test_settle_window_math_rules() -> None:
    hold_ns = 100 * NS
    base = 1_000 * NS
    samples = [
        (base, 10.0),
        (base + 40 * NS, 10.1),
        (base + 80 * NS, 10.2),
        (base + 100 * NS, 10.05),
    ]
    assert settle_window_satisfied(
        samples,
        now_ns=base + hold_ns,
        hold_ns=hold_ns,
        tolerance=0.3,
        target=10.0,
        mode=SettleMode.WITHIN,
        min_samples=3,
        max_gap_ns=50 * NS,
        floor_ns=base,
    )
    # Neighbour gap 60 ms > max_gap 50 ms -> false.
    gapped = [(base, 10.0), (base + 60 * NS, 10.0), (base + 100 * NS, 10.0)]
    assert not settle_window_satisfied(
        gapped,
        now_ns=base + hold_ns,
        hold_ns=hold_ns,
        tolerance=0.3,
        target=10.0,
        mode=SettleMode.WITHIN,
        min_samples=2,
        max_gap_ns=50 * NS,
        floor_ns=base,
    )
    # min_samples not met -> false.
    assert not settle_window_satisfied(
        samples[:2],
        now_ns=base + hold_ns,
        hold_ns=hold_ns,
        tolerance=0.3,
        target=10.0,
        mode=SettleMode.WITHIN,
        min_samples=3,
        max_gap_ns=None,
        floor_ns=base,
    )


def test_monitor_keeps_polling_in_hold_while_program_sends_do_not() -> None:
    """ES 4.5 and T3: Hold blocks new program steps but monitors keep polling."""
    m = Monitor(
        id="m1",
        send=SendSpec(role="r1", command="read", timeout_ms=50),
        period_ms=100,
        max_misses=5,
    )
    doc = make_doc((WaitStep(id="w", duration_ms=5000),), monitors=(m,))
    r = boot(doc)
    first = [s for s in r.next_actions() if isinstance(s, SendAt)]
    assert len(first) == 1 and first[0].is_monitor
    r.on_event(
        TxDoneEvent(
            first[0].request_id, TxOutcome.ANSWERED, at_ns=1_010_000_000, values={"temp": 21.0}
        )
    )
    r.next_actions()
    # Complete branch/wait? Force Hold via HoldCommand.
    r.on_event(PauseCommand(at_ns=1_020_000_000))
    assert state_of(r) is RunState.PAUSED
    r.on_event(ResumeCommand(at_ns=1_025_000_000))
    # Trigger monitor-driven fault hold with max_misses=1 monitor.
    m1 = Monitor(
        id="m2",
        send=SendSpec(role="r1", command="read", timeout_ms=50),
        period_ms=100,
        max_misses=1,
    )
    r2 = boot(make_doc((WaitStep(id="w", duration_ms=5000),), monitors=(m1,)))
    p1 = [s for s in r2.next_actions() if isinstance(s, SendAt)][0]
    r2.on_event(TxDoneEvent(p1.request_id, TxOutcome.TIMEOUT, at_ns=1_050_000_000))
    r2.next_actions()
    assert state_of(r2) is RunState.HOLD
    r2.on_event(TimerEvent(1_100_000_000))
    polls_in_hold = [s for s in r2.next_actions() if isinstance(s, SendAt) and s.is_monitor]
    assert len(polls_in_hold) == 1 and r2.next_timer_ns() is not None
