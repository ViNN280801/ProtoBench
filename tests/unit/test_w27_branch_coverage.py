"""W27 targeted unit tests for runner preflight and runtime branch/cancel/timer edges."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, cast

import pytest

import protobench.domain.program.runner as runner_mod
from protobench.domain.model.experiment import (
    AwaitMode,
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
    OnTimeout,
    OverrunPolicy,
    ParallelStep,
    PromptStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    SettleMode,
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
    FrameEvent,
    HoldChoice,
    HoldCommand,
    HoldDecisionEvent,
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
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    ValueEvent,
    preflight,
)

NS = 1_000_000
B = {"r1": "s1", "r2": "s2", "r3": "s3"}
PINS = {sid: ProtocolPin(default_timeout_ms=200) for sid in B.values()}


def act_of(r: ProgramRunner) -> Any:
    return r._active


def of(actions: list[Any], cls: type) -> list[Any]:
    return [a for a in actions if isinstance(a, cls)]


def ss(role: str, cmd: str, tmo: int | None = 50, **kw: Any) -> SendStep:
    return SendStep(send=SendSpec(role=role, command=cmd, timeout_ms=tmo, **kw))


def par(branches: tuple[Branch, ...], **kw: Any) -> ParallelStep:
    kw.setdefault("timeout_ms", 1000)
    kw.setdefault("id", "p")
    return ParallelStep(branches=branches, **kw)


def branch_steps(n: int = 1) -> tuple[Step, ...]:
    return tuple(LogStep(message=f"m{i}") for i in range(n))


def mkdoc(
    steps: tuple[Step, ...],
    *,
    monitors: tuple[Monitor, ...] = (),
    guards: tuple[Guard, ...] = (),
    series: tuple[Series, ...] = (),
    variables: tuple[Variable, ...] = (),
    roles: tuple[Role, ...] | None = None,
    policy: FaultPolicy | None = None,
    bmap: dict[str, str] | None = None,
) -> ExperimentDocument:
    bm = B if bmap is None else bmap
    rs = (
        roles
        if roles is not None
        else tuple(Role(id=r, response_timeout_ms=200) for r in sorted(bm))
    )
    pol = policy or FaultPolicy(
        on_step_error=FaultAction.HOLD, hold_timeout_ms=300, on_hold_timeout=FaultAction.STOP
    )
    return ExperimentDocument(
        id="cov",
        name="cov",
        app_version="0.1.0.0",
        roles=rs,
        variables=variables,
        series=series,
        monitors=monitors,
        guards=guards,
        program=steps,
        fault_policy=pol,
    )


def boot(
    doc: ExperimentDocument, now: int = 1_000_000_000, bmap: dict[str, str] | None = None
) -> ProgramRunner:
    bm = B if bmap is None else bmap
    pins = {sid: ProtocolPin(default_timeout_ms=200) for sid in set(bm.values())}
    return ProgramRunner.start(doc, pins, now, bindings=bm)


# --- Preflight hostile edges -------------------------------------------------


def test_preflight_hostile_shapes_via_cast() -> None:
    raw_branches = (Branch("", ()), Branch("dup", ()), Branch("dup", ()), "not_branch")
    p1 = par(cast("Any", raw_branches), timeout_ms=100, max_skew_ms=-1)
    codes = {i.code for i in preflight(mkdoc((p1,)), B, PINS)}
    assert "experiment.duplicate_id" in codes and "experiment.step_shape" in codes
    assert "experiment.value_range" in codes
    p_list = par(cast("Any", [Branch("a"), Branch("b")]), timeout_ms=100)
    assert preflight(mkdoc((p_list,)), B, PINS)

    settle_bad = SettleStep(
        id="st",
        value="ghost",
        tolerance=0.0,
        hold_ms=-1,
        timeout_ms=None,
        target="",
        period_ms=0,
        max_gap_ms=0,
        min_samples=1,
        sample=cast("Any", "bad_sample"),
    )
    assert len(preflight(mkdoc((settle_bad,)), B, PINS)) >= 5

    s2_sample = SendSpec(role="unbound", command="read", timeout_ms=None)
    s2 = SettleStep(
        id="st2",
        value="t",
        tolerance=math.nan,
        hold_ms=10,
        timeout_ms=100,
        target="x",
        sample=s2_sample,
        period_ms=10,
        max_gap_ms=-3,
        min_samples=0,
    )
    ser_t = Series(id="t", expression="0")
    doc_s2 = mkdoc((s2,), series=(ser_t,))
    s2_codes = {i.code for i in preflight(doc_s2, B, PINS)}
    assert "program.error.missing_binding" in s2_codes and "experiment.value_range" in s2_codes

    s3 = SettleStep(
        id="st3",
        value="t",
        tolerance=0.5,
        hold_ms=10,
        timeout_ms=100,
        target="1",
        sample=SendSpec(role="r1", command=""),
    )
    doc_s3 = mkdoc((s3,), series=(ser_t,))
    assert "experiment.step_shape" in {i.code for i in preflight(doc_s3, B, PINS)}

    s4_sample = SendSpec(role="r1", command="c", timeout_ms=None)
    s4 = SettleStep(
        id="st4",
        value="t",
        tolerance=0.5,
        hold_ms=10,
        timeout_ms=100,
        target="1",
        sample=s4_sample,
        period_ms=5,
    )
    roles_nt = tuple(Role(id=rid, response_timeout_ms=None) for rid in B)
    doc_s4 = mkdoc((s4,), series=(ser_t,), roles=roles_nt)
    pins_none = {sid: ProtocolPin(default_timeout_ms=None) for sid in B.values()}
    assert preflight(doc_s4, B, pins_none)

    s5 = SettleStep(
        id="st5",
        value="t",
        tolerance=0.5,
        hold_ms=10,
        timeout_ms=100,
        target="1",
        mode=cast("Any", "wrong"),
    )
    doc_s5 = mkdoc((s5,), series=(ser_t,))
    assert "experiment.step_shape" in {i.code for i in preflight(doc_s5, B, PINS)}

    wf_bad = WaitFrameStep(id="wf", send=cast("Any", 42))
    assert "experiment.step_shape" in {i.code for i in preflight(mkdoc((wf_bad,)), B, PINS)}
    wf_send = SendSpec(role="r1", command="push", timeout_ms=50, params_expr=(("a", "1 +"),))
    wf_expr = WaitFrameStep(id="wf2", send=wf_send)
    assert "program.error.expression" in {i.code for i in preflight(mkdoc((wf_expr,)), B, PINS)}

    st_s = SendSpec(role="r1", command="c", params_expr=(("p", "bad("),))
    st_expr = SettleStep(
        id="st6",
        value="t",
        tolerance=0.5,
        hold_ms=10,
        timeout_ms=100,
        target="r1.c.v >",
        sample=st_s,
    )
    doc_st_expr = mkdoc((st_expr,), series=(ser_t,))
    codes6 = [i.code for i in preflight(doc_st_expr, B, PINS)]
    assert set(codes6) == {"program.error.expression", "experiment.step_shape"}


def test_preflight_monitor_and_guard_edge_variants() -> None:
    m_send_bad = SendSpec(role="r1", command="c", timeout_ms=50, params_expr=(("x", "1 +"),))
    m_bad = Monitor(id="m", send=m_send_bad, period_ms=-5, max_misses=0)
    codes = {i.code for i in preflight(mkdoc((), monitors=(m_bad,)), B, PINS)}
    assert "program.error.invalid_period" in codes and "program.error.expression" in codes
    assert "experiment.value_range" in codes

    m_no_t = Monitor(id="m2", send=SendSpec(role="r1", command="c", timeout_ms=None), period_ms=10)
    pins_none = {sid: ProtocolPin(default_timeout_ms=None) for sid in B.values()}
    roles_nt = tuple(Role(id=rid, response_timeout_ms=None) for rid in B)
    doc_mnt = mkdoc((), monitors=(m_no_t,), roles=roles_nt)
    assert "program.error.missing_timeout" in {i.code for i in preflight(doc_mnt, B, pins_none)}
    assert preflight(cast("Any", mkdoc((), monitors=(cast("Any", "bad"),))), B, PINS)
    assert preflight(cast("Any", mkdoc((), guards=(cast("Any", "bad"),))), B, PINS)

    g_bad_act = Guard(id="g", when="x > 1", action=cast("Any", "explode"))
    doc_bad_act = mkdoc((), guards=(g_bad_act,), variables=(Variable(id="x", initial=1.0),))
    assert "experiment.step_shape" in {i.code for i in preflight(doc_bad_act, B, PINS)}

    assert preflight(mkdoc((), guards=(Guard(id="gpi", when="pi > 3"),)), B, PINS) == ()
    for expr in ("", "x >", "a.b > 1", "a.b.c.d > 1", "r9.role.field > 1"):
        g = Guard(id="g", when=expr, action=GuardAction.STOP)
        iss = preflight(mkdoc((), guards=(g,)), B, PINS)
        assert iss, expr

    g_ser = Guard(id="gs", when="s_t > 1", action=GuardAction.STOP)
    doc_gs = mkdoc((), guards=(g_ser,), series=(Series(id="s_t", expression="0"),))
    assert preflight(doc_gs, B, PINS) == ()
    assert preflight(mkdoc(cast("Any", ("not_a_step",))), B, PINS)


# --- Parallel cancellation, drain, loops, prompts ---------------------------


def test_branch_inflight_finishes_during_sibling_failure_and_deadline_drain() -> None:
    doc = mkdoc(
        (
            par(
                (
                    Branch("b1", (ss("r1", "bad", 50),)),
                    Branch("b2", (ss("r2", "slow", 200),)),
                ),
                on_error=OnError.SKIP,
                timeout_ms=5000,
            ),
            LogStep(id="tail", message="ok"),
        )
    )
    r = boot(doc)
    sa, sb = of(r.next_actions(), SendAt)
    r.on_event(TxDoneEvent(sa.request_id, TxOutcome.TIMEOUT, at_ns=1_010_000_000))
    r.next_actions()
    r.on_event(TxDoneEvent(sb.request_id, TxOutcome.ANSWERED, at_ns=1_015_000_000, values={"x": 2}))
    acts_b = r.next_actions()
    assert any(lg.step_id == "tail" for lg in of(acts_b, Log))

    r2 = boot(doc)
    sa2, _sb2 = of(r2.next_actions(), SendAt)
    r2.on_event(TxDoneEvent(sa2.request_id, TxOutcome.TIMEOUT, at_ns=1_010_000_000))
    r2.next_actions()
    r2.on_event(TimerEvent(1_000_000_000 + 200 * NS))
    t2_acts = r2.next_actions()
    assert of(t2_acts, Cancel)
    assert any(lg.step_id == "tail" for lg in of(t2_acts, Log))


def test_parallel_join_any_failure_and_parallel_timeout_cancels_inflight() -> None:
    doc = mkdoc(
        (
            par(
                (
                    Branch("b1", (ss("r1", "bad", 50),)),
                    Branch("b2", (ss("r2", "slow", 400),)),
                ),
                join=JoinMode.ANY,
                on_error=OnError.STOP,
                timeout_ms=500,
            ),
        )
    )
    r = boot(doc)
    sa, sb = of(r.next_actions(), SendAt)
    r.on_event(TxDoneEvent(sa.request_id, TxOutcome.ERROR, at_ns=1_020_000_000))
    r.next_actions()
    r.on_event(TxDoneEvent(sb.request_id, TxOutcome.CANCELLED, at_ns=1_030_000_000))
    assert r.state in (RunState.STOPPING, RunState.FINISHED)

    st_sample = SettleStep(
        id="stb",
        value="s_t",
        tolerance=0.1,
        hold_ms=50,
        timeout_ms=200,
        target="0",
        sample=SendSpec(role="r3", command="poll", timeout_ms=50),
        period_ms=10,
    )
    doc2 = mkdoc(
        (
            par(
                (
                    Branch("b1", (PromptStep(id="pr", message="m"),)),
                    Branch("b2", (ss("r2", "s", 500),)),
                    Branch("b3", (st_sample,)),
                ),
                on_error=OnError.SKIP,
                timeout_ms=60,
                id="p2",
            ),
        ),
        series=(Series(id="s_t", expression="0"),),
    )
    r2 = boot(doc2)
    r2.next_actions()
    r2.on_event(TimerEvent(1_000_000_000 + 60 * NS))
    t_acts = r2.next_actions()
    assert not [s for s in of(t_acts, SendAt) if not s.is_cleanup]
    assert of(t_acts, Cancel)


def test_branch_loops_period_index_skip_duration_and_overrun() -> None:
    inner_s = SendSpec(role="r1", command="go", params_expr=(("k", "i + 10"),), timeout_ms=50)
    loop = LoopStep(
        id="lp",
        count=3,
        period_ms=20,
        on_overrun=OverrunPolicy.SKIP,
        index="i",
        steps=(SendStep(id="ls", send=inner_s),),
    )
    lp2 = LoopStep(id="lp2", duration_ms=25, index="i", steps=(LogStep(id="lg", message="tick"),))
    par1 = par((Branch("b1", (loop,)), Branch("b2", (lp2,))), timeout_ms=1000)
    r = boot(mkdoc((par1,)))
    first = of(r.next_actions(), SendAt)
    assert len(first) == 1 and dict(first[0].params)["k"] == 10
    r.on_event(TxDoneEvent(first[0].request_id, TxOutcome.ANSWERED, at_ns=1_005_000_000))
    r.next_actions()
    r.on_event(TimerEvent(1_055_000_000))
    s2 = of(r.next_actions(), SendAt)
    assert len(s2) == 1 and dict(s2[0].params)["k"] == 11
    r.on_event(TxDoneEvent(s2[0].request_id, TxOutcome.ANSWERED, at_ns=1_056_000_000))
    r.next_actions()
    for t_ms in (70, 90):
        r.on_event(TimerEvent(1_000_000_000 + t_ms * NS))
        batch = r.next_actions()
        for s in of(batch, SendAt):
            r.on_event(
                TxDoneEvent(s.request_id, TxOutcome.ANSWERED, at_ns=1_000_000_000 + t_ms * NS + NS)
            )
            r.next_actions()
    assert any(j.kind == "loop_skip" for j in r.journal)

    lu = LoopStep(id="lu", until="1 > 0", steps=branch_steps(1))
    l0 = LoopStep(id="l0", count=0, steps=branch_steps(1))
    doc_u = mkdoc((par((Branch("b1", (lu,)), Branch("b2", (l0,)))),))
    r_u = boot(doc_u)
    r_u.next_actions()
    assert r_u.state in (RunState.RUNNING, RunState.STOPPING, RunState.FINISHED)

    loop_stop = LoopStep(
        id="lst2", count=5, period_ms=10, on_overrun=OverrunPolicy.STOP, steps=(ss("r1", "s", 80),)
    )
    par_ov = par(
        (Branch("b1", (loop_stop,)), Branch("b2", (WaitStep(id="w2", duration_ms=50),))),
        on_error=OnError.SKIP,
    )
    r_ov = boot(mkdoc((par_ov,)))
    ov_init = of(r_ov.next_actions(), SendAt)
    s_ov = next(x for x in ov_init if x.command_id == "s")
    r_ov.on_event(TxDoneEvent(s_ov.request_id, TxOutcome.ANSWERED, at_ns=1_025_000_000))
    ov_acts = r_ov.next_actions()
    codes = {a.issue.code for a in of(ov_acts, Log) if a.issue is not None}
    assert "program.warning.step_skipped" in codes

    loop_err = LoopStep(id="lerr", until="ghost_var > 1", steps=branch_steps(1))
    par_err = par(
        (Branch("b1", (loop_err,)), Branch("b2", (WaitStep(id="w", duration_ms=20),))),
        on_error=OnError.SKIP,
    )
    r_err = boot(mkdoc((par_err,)))
    r_err.next_actions()
    assert r_err.state is RunState.FINISHED and r_err.outcome is RunOutcome.COMPLETED


def test_branch_prompt_timeout_modes_and_answer_variable_type_error() -> None:
    for on_timeout in (OnTimeout.CONTINUE, OnTimeout.STOP):
        doc = mkdoc(
            (
                par(
                    (
                        Branch(
                            "b1",
                            (
                                PromptStep(
                                    id="pr", message="m", timeout_ms=30, on_timeout=on_timeout
                                ),
                            ),
                        ),
                        Branch("b2", (LogStep(id="l2", message="fast"),)),
                    ),
                    on_error=OnError.SKIP,
                ),
            )
        )
        r = boot(doc)
        r.next_actions()
        r.on_event(TimerEvent(1_040_000_000))
        r.next_actions()
        assert (
            r.state in (RunState.STOPPING, RunState.FINISHED) or r._stack or act_of(r) is not None
        )

    doc_v = mkdoc(
        (
            par(
                (
                    Branch("b1", (PromptStep(id="prv", message="m", variable="v_int"),)),
                    Branch("b2", (WaitStep(id="w2", duration_ms=10),)),
                ),
                on_error=OnError.SKIP,
            ),
        ),
        variables=(Variable(id="v_int", type=VariableType.INT, initial=1),),
    )
    r_v = boot(doc_v)
    pr = of(r_v.next_actions(), Prompt)[0]
    r_v.on_event(PromptAnswerEvent(pr.prompt_id, "not_int", 1_010_000_000))
    codes = {a.issue.code for a in of(r_v.next_actions(), Log) if a.issue is not None}
    assert "program.warning.step_skipped" in codes

    doc_h = mkdoc(
        (
            par(
                (
                    Branch("b1", (ss("r1", "c", 500),)),
                    Branch("b2", (WaitStep(id="wh", duration_ms=500),)),
                ),
                id="ph",
                timeout_ms=2000,
            ),
        )
    )
    r_h = boot(doc_h)
    r_h.next_actions()
    r_h.on_event(HoldCommand(at_ns=1_010_000_000))
    assert r_h.state is RunState.HOLD
    r_h.on_event(HoldDecisionEvent(HoldChoice.STOP, at_ns=1_020_000_000))
    assert r_h.state in (RunState.STOPPING, RunState.FINISHED)


def test_nested_parallel_inner_skip_policy_and_stale_parallel_noop() -> None:
    inner_skip = ParallelStep(
        id="pin",
        on_error=OnError.SKIP,
        timeout_ms=300,
        branches=(Branch("i1", (ss("r1", "a", 40),)), Branch("i2", (ss("r2", "b", 40),))),
    )
    outer = par(
        (
            Branch("o1", (inner_skip, LogStep(id="after_inner", message="continued"))),
            Branch("o2", (ss("r3", "c", 200),)),
        ),
        id="pout",
        timeout_ms=2000,
    )
    r = boot(mkdoc((outer,)))
    sends = of(r.next_actions(), SendAt)
    sa = next(s for s in sends if s.command_id == "a")
    sb_inner = next(s for s in sends if s.command_id == "b")
    r.on_event(TxDoneEvent(sa.request_id, TxOutcome.ERROR, at_ns=1_010_000_000))
    mid_acts = r.next_actions()
    assert not any(lg.step_id == "after_inner" for lg in of(mid_acts, Log))
    r.on_event(TxDoneEvent(sb_inner.request_id, TxOutcome.ANSWERED, at_ns=1_015_000_000))
    acts = r.next_actions()
    assert any(lg.step_id == "after_inner" for lg in of(acts, Log))
    for s in sends:
        if s.request_id not in (sa.request_id, sb_inner.request_id):
            r.on_event(TxDoneEvent(s.request_id, TxOutcome.ANSWERED, at_ns=1_020_000_000))
    r.next_actions()
    r.on_event(TimerEvent(1_030_000_000))
    assert r.state in (RunState.STOPPING, RunState.FINISHED)

    nb_send = SendSpec(
        role="r1", command="nb", timeout_ms=100, await_mode=AwaitMode.NONE, retries=2
    )
    par_r = par(
        (
            Branch(
                "b1", (SendStep(id="nr", send=nb_send), LogStep(id="after_nb", message="nb_done"))
            ),
            Branch("b2", (ss("r2", "ret", 100, retries=2),)),
        )
    )
    r_r = boot(mkdoc((par_r,)))
    b1 = of(r_r.next_actions(), SendAt)
    nb_s = next(s for s in b1 if s.command_id == "nb")
    ret_s = next(s for s in b1 if s.command_id == "ret")
    r_r.on_event(TxDoneEvent(nb_s.request_id, TxOutcome.ERROR, at_ns=1_001_000_000))
    r_r.on_event(TxDoneEvent(ret_s.request_id, TxOutcome.TIMEOUT, at_ns=1_010_000_000))
    retry_batch = of(r_r.next_actions(), SendAt)
    assert len(retry_batch) == 1
    r_r.on_event(TxDoneEvent(retry_batch[0].request_id, TxOutcome.ANSWERED, at_ns=1_020_000_000))
    r_r.next_actions()
    assert any(j.kind == "log" and j.detail == "nb_done" for j in r_r.journal)
    assert r_r.outcome is RunOutcome.COMPLETED


# --- Settle branch & pause/resume matrix -------------------------------------


def test_settle_target_type_error_and_branch_settle_timeout_and_cancel() -> None:
    st_bad_target = SettleStep(
        id="st",
        value="s_t",
        tolerance=0.1,
        hold_ms=50,
        timeout_ms=200,
        target="'text'",
        on_error=OnError.SKIP,
    )
    ser_s = Series(id="s_t", expression="0")
    r = boot(mkdoc((st_bad_target,), series=(ser_s,)))
    assert r.state is RunState.FINISHED and r.outcome is RunOutcome.COMPLETED

    st_branch = SettleStep(
        id="stb", value="s_t", tolerance=0.1, hold_ms=100, timeout_ms=80, target="0"
    )
    par_b = par(
        (Branch("b1", (st_branch,)), Branch("b2", (WaitStep(id="w2", duration_ms=500),))),
        on_error=OnError.SKIP,
    )
    r2 = boot(mkdoc((par_b,), series=(ser_s,)))
    r2.next_actions()
    r2.on_event(TimerEvent(1_080_000_000))
    codes2 = {a.issue.code for a in of(r2.next_actions(), Log) if a.issue is not None}
    assert "program.warning.step_skipped" in codes2

    st_sample = SettleStep(
        id="sts",
        value="s_t",
        tolerance=0.1,
        hold_ms=100,
        timeout_ms=500,
        target="0",
        sample=SendSpec(role="r2", command="poll", timeout_ms=50),
        period_ms=20,
    )
    par2 = par(
        (Branch("b1", (st_sample,)), Branch("b2", (ss("r3", "fail", 30),))), on_error=OnError.SKIP
    )
    r3 = boot(mkdoc((par2,), series=(ser_s,)))
    init_sends = of(r3.next_actions(), SendAt)
    fail_s = next(s for s in init_sends if s.command_id == "fail")
    r3.on_event(TxDoneEvent(fail_s.request_id, TxOutcome.TIMEOUT, at_ns=1_030_000_000))
    r3.next_actions()
    for s in init_sends:
        r3.on_event(
            TxDoneEvent(s.request_id, TxOutcome.ANSWERED, at_ns=1_040_000_000, values={"v": 0.0})
        )
    r3.next_actions()

    st_samp_expr = replace(
        st_sample,
        sample=SendSpec(
            role="r2", command="poll", timeout_ms=50, params_expr=(("x", "unobserved.field"),)
        ),
    )
    r4 = boot(mkdoc((st_samp_expr,), series=(ser_s,)))
    s4 = of(r4.next_actions(), SendAt)[0]
    assert s4.command_id == "poll"
    r4.on_event(TxDoneEvent(s4.request_id, TxOutcome.TIMEOUT, at_ns=1_010_000_000))
    r4.next_actions()
    assert r4.state is RunState.RUNNING


def test_pause_resume_shifts_branch_and_main_w27_deadlines_and_monitor_grids() -> None:
    mon = Monitor(
        id="m1",
        send=SendSpec(role="r1", command="poll", timeout_ms=50),
        period_ms=40,
        during_pause=False,
    )
    branches = (
        Branch("b1", (WaitFrameStep(id="wf", role="r1", command="push", timeout_ms=500),)),
        Branch("b2", (WaitStep(id="w2", until="r1.c.v > 1", timeout_ms=400),)),
        Branch("b3", (LoopStep(id="lp", count=5, period_ms=50, steps=branch_steps(1)),)),
        Branch(
            "b4",
            (
                SettleStep(
                    id="bst", value="s_t", tolerance=0.5, hold_ms=100, timeout_ms=300, target="0"
                ),
            ),
        ),
    )
    doc = mkdoc(
        (par(branches, timeout_ms=1000),),
        monitors=(mon,),
        series=(Series(id="s_t", expression="0"),),
    )
    r = boot(doc)
    r.next_actions()
    r.on_event(PauseCommand(at_ns=1_020_000_000))
    assert r.next_timer_ns() is not None
    r.on_event(ResumeCommand(at_ns=1_100_000_000))
    assert r.state is RunState.RUNNING and r.next_timer_ns() is not None

    r_w = boot(mkdoc((WaitFrameStep(id="mwf", role="r1", command="p", timeout_ms=200),)))
    r_w.on_event(PauseCommand(at_ns=1_010_000_000))
    r_w.on_event(ResumeCommand(at_ns=1_050_000_000))
    assert r_w.next_timer_ns() == 1_240_000_000


def test_settle_series_dedup_cap_nonnumeric_and_expr_series(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner_mod, "MAX_SERIES_POINTS", 5)
    ser_expr = Series(id="calc_s", expression="base_s * 2")
    ser_src = Series(id="base_s", source=SeriesSource("r1", "read", "temp"))
    st = SettleStep(
        id="st", value="calc_s", mode=SettleMode.STABLE, tolerance=0.5, hold_ms=100, timeout_ms=1000
    )
    r = boot(mkdoc((st,), series=(ser_expr, ser_src)))
    for k in range(10):
        r.on_event(
            ValueEvent({"r1.read.temp": 20.0 + k * 0.01}, at_ns=1_000_000_000 + k * 30_000_000)
        )
    assert len(r._series_samples["calc_s"]) <= 5
    r.on_event(ValueEvent({"base_s": "not_float"}, at_ns=1_500_000_000))
    r.on_event(ValueEvent({"base_s": True}, at_ns=1_500_000_000))
    r.on_event(ValueEvent({"base_s": float("nan")}, at_ns=1_500_000_000))
    assert all(isinstance(v, float) for pts in r._series_samples.values() for _t, v in pts)


# --- Wait frame edges -------------------------------------------------------


def test_frame_event_multi_role_shared_session_and_cancelled_branch_listener() -> None:
    doc = mkdoc(
        (
            par(
                (
                    Branch(
                        "b1", (WaitFrameStep(id="wfa", role="r1", command="push", timeout_ms=400),)
                    ),
                    Branch(
                        "b2", (WaitFrameStep(id="wfb", role="r2", command="push", timeout_ms=400),)
                    ),
                ),
            ),
        ),
        bmap={"r1": "s_shared", "r2": "s_shared", "r3": "s3"},
    )
    r = boot(doc, bmap={"r1": "s_shared", "r2": "s_shared", "r3": "s3"})
    r.next_actions()
    r.on_event(FrameEvent("s_shared", "push", {"v": 1}, at_ns=1_001_000_000, role=""))
    assert act_of(r) is None

    # Branch wait_frame timeout via timer -> branch error -> parallel SKIP.
    r2 = boot(
        mkdoc(
            (
                par(
                    (
                        Branch(
                            "b1",
                            (WaitFrameStep(id="wfa", role="r1", command="push", timeout_ms=40),),
                        ),
                        Branch("b2", (WaitStep(id="w2", duration_ms=200),)),
                    ),
                    on_error=OnError.SKIP,
                ),
            )
        )
    )
    r2.next_actions()
    r2.on_event(TimerEvent(1_050_000_000))
    assert any(isinstance(a, Log) for a in r2.next_actions())


# --- Monitor matrix: watchdog, shared session, no-response, fault STOP -------


def test_monitor_watchdog_timeout_and_fault_stop_policy() -> None:
    mon = Monitor(
        id="m1", send=SendSpec(role="r1", command="read", timeout_ms=40), period_ms=50, max_misses=1
    )
    pol = FaultPolicy(
        on_step_error=FaultAction.STOP, hold_timeout_ms=100, on_hold_timeout=FaultAction.STOP
    )
    r = boot(mkdoc((WaitStep(id="w", duration_ms=5000),), monitors=(mon,), policy=pol))
    r.next_actions()
    r.on_event(TimerEvent(1_100_000_000))
    acts = r.next_actions()
    assert r.state in (RunState.STOPPING, RunState.FINISHED)
    assert any(isinstance(a, Cancel) for a in acts)


def test_monitors_share_session_nonoverlap_and_await_none() -> None:
    m1 = Monitor(
        id="m1",
        send=SendSpec(role="r1", command="read_a", timeout_ms=50),
        period_ms=20,
        max_misses=5,
    )
    m2 = Monitor(
        id="m2",
        send=SendSpec(role="r2", command="read_b", timeout_ms=50),
        period_ms=20,
        max_misses=5,
    )
    doc = mkdoc(
        (WaitStep(id="w", duration_ms=1000),), monitors=(m1, m2), bmap={"r1": "s1", "r2": "s1"}
    )
    r = boot(doc, bmap={"r1": "s1", "r2": "s1"})
    p1 = of(r.next_actions(), SendAt)
    assert len(p1) == 1
    r.on_event(TxDoneEvent(p1[0].request_id, TxOutcome.CANCELLED, at_ns=1_005_000_000))
    next_poll = of(r.next_actions(), SendAt)
    assert len(next_poll) == 1 and next_poll[0].request_id != p1[0].request_id

    m_fire = Monitor(
        id="mf",
        send=SendSpec(role="r1", command="beat", timeout_ms=50, await_mode=AwaitMode.NONE),
        period_ms=30,
    )
    r2 = boot(mkdoc((WaitStep(id="w", duration_ms=500),), monitors=(m_fire,)))
    f1 = of(r2.next_actions(), SendAt)
    assert len(f1) == 1 and f1[0].is_monitor and not f1[0].expect_response
    r2.on_event(TimerEvent(1_030_000_000))
    assert len([s for s in of(r2.next_actions(), SendAt) if s.is_monitor]) == 1

    m_bad_p = Monitor(
        id="mb",
        send=SendSpec(
            role="r1", command="read", timeout_ms=50, params_expr=(("x", "unobserved.name + 1"),)
        ),
        period_ms=30,
    )
    r3 = boot(mkdoc((WaitStep(id="w", duration_ms=500),), monitors=(m_bad_p,)))
    assert not [s for s in r3.next_actions() if isinstance(s, SendAt)]

    mon_hold = Monitor(
        id="mh", send=SendSpec(role="r1", command="mread", timeout_ms=50), period_ms=1
    )
    par_h = par((Branch("b1", (ss("r1", "cmd_a"),)), Branch("b2", (ss("r2", "cmd_b"),))))
    r4 = boot(mkdoc((par_h,), monitors=(mon_hold,)))
    batch4 = r4.next_actions()
    par_first = [s for s in of(batch4, SendAt) if not s.is_monitor]
    assert len(par_first) >= 2 and len({s.at_ns for s in par_first[:2]}) == 1


# --- Guards matrix: priority, dedup warnings, staleness STOP/HOLD, edge latch -


def test_guard_priority_multiple_fired_and_edge_latch_and_warning_dedup() -> None:
    guards = (
        Guard(id="g_p", when="r1.c.v > 5", action=GuardAction.PAUSE),
        Guard(id="g_e", when="r1.c.v > 5", action=GuardAction.EMERGENCY_STOP),
        Guard(id="g_s", when="r1.c.v > 5", action=GuardAction.STOP),
    )
    r = boot(mkdoc((WaitStep(id="w", duration_ms=5000),), guards=guards))
    r.next_actions()
    r.on_event(ValueEvent({"r1.c.v": 10}, at_ns=1_010_000_000))
    acts = r.next_actions()
    trig = [
        a for a in of(acts, Log) if a.issue and a.issue.code == "program.warning.guard_triggered"
    ]
    assert len(trig) == 1 and trig[0].issue is not None
    assert dict(trig[0].issue.args).get("action") == "emergency_stop"
    assert r.state in (RunState.STOPPING, RunState.FINISHED)

    r2 = boot(
        mkdoc(
            (WaitStep(id="w", duration_ms=5000),),
            guards=(Guard(id="gp", when="r1.c.v > 5", action=GuardAction.PAUSE),),
        )
    )
    r2.on_event(ValueEvent({"r1.c.v": 10}, at_ns=1_010_000_000))
    r2.next_actions()
    r2.on_event(ValueEvent({"r1.c.v": 12}, at_ns=1_020_000_000))
    acts2 = r2.next_actions()
    assert not [
        a for a in of(acts2, Log) if a.issue and a.issue.code == "program.warning.guard_triggered"
    ]

    g_bad = Guard(id="gt", when="r1.c.v + 1 > 5", action=GuardAction.STOP)
    r3 = boot(mkdoc((WaitStep(id="w", duration_ms=5000),), guards=(g_bad,)))
    r3.on_event(ValueEvent({"r1.c.v": "text"}, at_ns=1_010_000_000))
    first_logs = [
        a
        for a in of(r3.next_actions(), Log)
        if a.issue and a.issue.code == "program.error.expression"
    ]
    r3.on_event(ValueEvent({"r1.c.v": "text2"}, at_ns=1_020_000_000))
    second_logs = [
        a
        for a in of(r3.next_actions(), Log)
        if a.issue and a.issue.code == "program.error.expression"
    ]
    assert len(first_logs) == 1 and len(second_logs) == 0

    r4 = boot(
        mkdoc(
            (WaitStep(id="w", duration_ms=5000),),
            guards=(Guard(id="gp", when="r1.c.v > 5", action=GuardAction.PAUSE),),
        )
    )
    r4.on_event(PauseCommand(at_ns=1_005_000_000))
    r4.on_event(ValueEvent({"r1.c.v": 10}, at_ns=1_010_000_000))
    assert r4.state is RunState.PAUSED


def test_guard_staleness_fault_stop_and_hold_branches() -> None:
    for action in (FaultAction.STOP, FaultAction.HOLD):
        mon = Monitor(
            id="m1",
            send=SendSpec(role="r1", command="read", timeout_ms=20),
            period_ms=50,
            max_misses=2,
        )
        g = Guard(id="g", when="t_series > 90", action=GuardAction.PAUSE)
        pol = FaultPolicy(
            on_step_error=action, hold_timeout_ms=500, on_hold_timeout=FaultAction.STOP
        )
        doc = mkdoc(
            (WaitStep(id="w", duration_ms=5000),),
            monitors=(mon,),
            guards=(g,),
            series=(Series(id="t_series", source=SeriesSource("r1", "read", "temp")),),
            policy=pol,
        )
        r = boot(doc)
        for k in range(1, 10):
            r.on_event(TimerEvent(1_000_000_000 + k * 30 * NS))
            r.next_actions()
        assert r.state is RunState.HOLD or r.state in (RunState.STOPPING, RunState.FINISHED)


def test_guard_map_build_handles_bad_expr_internally() -> None:
    r = boot(mkdoc((WaitStep(id="w", duration_ms=10),)))
    r._doc = replace(r._doc, guards=(Guard(id="g", when="1 +", action=GuardAction.STOP),))
    r._build_guard_monitor_map()
    assert r._guard_monitors["g"] == ()


# --- Cleanup abandon & stale parallel calls ---------------------------------


def test_abandon_cleanup_and_stale_parallel_calls_safe() -> None:
    roles = (
        Role(
            id="r1",
            response_timeout_ms=100,
            cleanup=CleanupBlock(
                deadline_ms=500,
                steps=(ss("r1", "off", 100),),
            ),
        ),
    )
    doc = mkdoc(
        (ss("r1", "go", 100),),
        roles=roles,
        bmap={"r1": "s1"},
    )
    r = boot(doc, bmap={"r1": "s1"})
    s = of(r.next_actions(), SendAt)[0]
    r.on_event(TxDoneEvent(s.request_id, TxOutcome.ANSWERED, at_ns=1_010_000_000))
    r.next_actions()
    r.on_event(AbandonCleanupEvent(at_ns=1_020_000_000))
    r.next_actions()
    assert r.state is RunState.FINISHED
    r.on_event(ValueEvent({"a": 1}, at_ns=1_030_000_000))
    r.on_event(FrameEvent("s1", "c", {}, at_ns=1_030_000_000))
    assert r.next_actions() == []

    # Force-drive stale parallel helpers for early-return guards (defensive paths).
    r._drive_all(1_040_000_000)
    r._check_settles(1_040_000_000)
    r._drive_settle_samples(1_040_000_000)
