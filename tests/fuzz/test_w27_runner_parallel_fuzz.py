"""W27 fuzz: parallel join/cancel/settle/guard schedules on fake clock + hostile preflight."""

from __future__ import annotations

from typing import Any

from hypothesis import example, given, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from protobench.domain.model.experiment import (
    Branch,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    Guard,
    GuardAction,
    JoinMode,
    LogStep,
    Monitor,
    OnError,
    ParallelStep,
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
    VariableType,
    WaitFrameStep,
    WaitStep,
)
from protobench.domain.expr import ExprError, parse
from protobench.domain.program.monitor import settle_window_satisfied
from protobench.domain.program.runner import (
    Cancel,
    Done,
    FrameEvent,
    HoldChoice,
    HoldDecisionEvent,
    Log,
    PauseCommand,
    Prompt,
    PromptAnswerEvent,
    ProgramRunner,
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
PINS = {sid: ProtocolPin(default_timeout_ms=500) for sid in B.values()}


def _branch_steps(role: str, cmd: str, allow_set: bool) -> st.SearchStrategy[tuple[Step, ...]]:
    builders: list[st.SearchStrategy[Step]] = [
        st.builds(lambda dur: WaitStep(duration_ms=dur), st.integers(5, 150)),
        st.builds(
            lambda tmo, ret: SendStep(
                send=SendSpec(role=role, command=cmd, timeout_ms=tmo, retries=ret)
            ),
            st.integers(20, 120),
            st.integers(0, 2),
        ),
    ]
    if allow_set:
        builders.append(
            st.builds(lambda v: SetStep(variable="x", value=str(v)), st.integers(-5, 5))
        )
    return st.lists(st.one_of(*builders), max_size=3).map(tuple)


def _par_strategy() -> st.SearchStrategy[ParallelStep]:
    return st.builds(
        lambda s1, s2, s3, join, tmo, oe, skew: ParallelStep(
            id="p",
            branches=(Branch("b1", s1), Branch("b2", s2), Branch("b3", s3)),
            join=join,
            timeout_ms=tmo,
            on_error=oe,
            max_skew_ms=skew,
        ),
        _branch_steps("r1", "a", True),
        _branch_steps("r2", "b", False),
        _branch_steps("r3", "c", False),
        st.sampled_from(list(JoinMode)),
        st.integers(40, 500),
        st.sampled_from(list(OnError)),
        st.one_of(st.none(), st.integers(1, 50)),
    )


class ParallelRunnerMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.runner: ProgramRunner | None = None
        self.now = 1_000_000_000
        self.pending: dict[int, SendAt] = {}
        self.prompt_ids: set[int] = set()
        self.cleanup_seen = False
        self.done_count = 0
        self.program_sends_after_hold_batch = 0

    @initialize(
        par=_par_strategy(),
        settle_hold=st.integers(10, 120),
        guard_act=st.sampled_from(list(GuardAction)),
    )
    def init(self, par: ParallelStep, settle_hold: int, guard_act: GuardAction) -> None:
        doc = ExperimentDocument(
            id="fz",
            name="fz",
            app_version="0.1.0.0",
            roles=tuple(Role(id=r, response_timeout_ms=200) for r in B),
            series=(Series(id="t_ser", source=SeriesSource("r1", "a", "v")),),
            variables=(Variable(id="x", initial=0, type=VariableType.INT),),
            program=(
                par,
                SettleStep(
                    id="st",
                    value="t_ser",
                    tolerance=0.5,
                    hold_ms=settle_hold,
                    timeout_ms=settle_hold * 20 + 200,
                    target="0",
                ),
                WaitFrameStep(id="wf", role="r1", command="push", timeout_ms=300),
                LogStep(id="end", message="end"),
            ),
            monitors=(
                Monitor(
                    id="m1",
                    send=SendSpec(role="r3", command="poll", timeout_ms=40),
                    period_ms=60,
                    max_misses=50,
                ),
            ),
            guards=(Guard(id="g1", when="r1.read.temp > 90", action=guard_act),),
            fault_policy=FaultPolicy(
                on_step_error=FaultAction.HOLD,
                hold_timeout_ms=500,
                on_hold_timeout=FaultAction.STOP,
            ),
        )
        self.runner = ProgramRunner.start(doc, PINS, self.now, bindings=B)
        self._absorb(self.runner.next_actions())

    def _absorb(self, actions: list[Any]) -> None:
        hold_seen = False
        for a in actions:
            if (
                isinstance(a, Log)
                and a.issue is not None
                and a.issue.code == "program.hold.entered"
            ):
                hold_seen = True
            if isinstance(a, Cancel) and a.request_id is None:
                self.cleanup_seen = True
            if isinstance(a, Done):
                self.prompt_ids.clear()
                self.done_count += 1
                assert self.done_count == 1
                assert a.outcome in (RunOutcome.COMPLETED, RunOutcome.STOPPED, RunOutcome.FAILED)
            elif isinstance(a, Prompt):
                self.prompt_ids.add(a.prompt_id)
            elif isinstance(a, SendAt):
                if self.cleanup_seen:
                    assert a.is_cleanup and not a.is_monitor, (
                        "non-cleanup or monitor send after cleanup"
                    )
                if hold_seen and not a.is_cleanup and not a.is_monitor:
                    self.program_sends_after_hold_batch += 1
                self.pending.setdefault(a.request_id, a)
            elif isinstance(a, Cancel):
                for rid in list(self.pending):
                    pa = self.pending[rid]
                    if a.request_id == rid or (
                        a.request_id is None and pa.session_id == a.session_id
                    ):
                        self.pending.pop(rid, None)

    def _event(self, ev: Any) -> None:
        assert self.runner is not None
        was_done = self.runner.state is RunState.FINISHED
        self.runner.on_event(ev)
        acts = self.runner.next_actions()
        if was_done:
            assert acts == []
        self._absorb(acts)

    @rule(delta_ms=st.integers(1, 80), finish_count=st.integers(0, 3))
    def tick(self, delta_ms: int, finish_count: int) -> None:
        self.now += delta_ms * NS
        due = sorted(self.pending)[:finish_count]
        for rid in due:
            if rid not in self.pending:
                continue
            self.pending.pop(rid, None)
            t_done = self.now
            self._event(
                TxDoneEvent(
                    rid,
                    TxOutcome.ANSWERED,
                    at_ns=t_done,
                    values={"temp": 20.0, "v": 1},
                    sent_at_ns=t_done - 2 * NS,
                )
            )
        self._event(TimerEvent(self.now))

    @rule(vals=st.floats(-10.0, 100.0, allow_nan=False, allow_infinity=False))
    def values(self, vals: float) -> None:
        self._event(ValueEvent({"t_series": vals, "r1.read.temp": vals}, at_ns=self.now))

    @rule(pick=st.integers(0, 100))
    def operator(self, pick: int) -> None:
        if pick < 30:
            self._event(PauseCommand(self.now))
        elif pick < 60:
            self._event(ResumeCommand(self.now))
        elif pick < 85:
            self._event(FrameEvent("s1", "push", {"v": 1}, at_ns=self.now, role="r1"))
        else:
            self.stopped_emergency = True
            self._event(StopCommand(self.now, emergency=True))

    @rule(choice=st.sampled_from(list(HoldChoice)))
    def hold_decision(self, choice: HoldChoice) -> None:
        assert self.runner is not None
        if self.runner.state is RunState.HOLD:
            self._event(HoldDecisionEvent(choice, at_ns=self.now))

    @rule(data=st.data())
    def answer_prompt(self, data: st.DataObject) -> None:
        if self.prompt_ids:
            pid = data.draw(st.sampled_from(sorted(self.prompt_ids)))
            self.prompt_ids.discard(pid)
            self._event(PromptAnswerEvent(pid, True, at_ns=self.now))

    @rule(idx=st.integers(0, 2))
    def abandon_if_cleaning(self, idx: int) -> None:
        from protobench.domain.program.runner import AbandonCleanupEvent

        del idx
        assert self.runner is not None
        if self.runner.state is RunState.STOPPING:
            self._event(AbandonCleanupEvent(at_ns=self.now))

    @invariant()
    def runner_safety_invariants(self) -> None:
        assert self.runner is not None
        assert self.done_count <= 1
        assert self.program_sends_after_hold_batch == 0
        assert len(self.runner._queue) == 0
        if self.runner.state is RunState.FINISHED:
            assert self.done_count == 1


TestParallelRunner = ParallelRunnerMachine.TestCase


def _clean_settle_guard_doc(tol: float = 0.5) -> ExperimentDocument:
    return ExperimentDocument(
        id="clean",
        name="clean",
        roles=(Role(id="r1", response_timeout_ms=50),),
        variables=(Variable(id="x", initial=1.0),),
        series=(Series(id="sx", source=SeriesSource("r1", "read", "v")),),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="r1", command="read", timeout_ms=20),
                period_ms=100,
            ),
        ),
        guards=(Guard(id="g1", when="x > 0", action=GuardAction.EMERGENCY_STOP),),
        program=(
            SettleStep(id="s", value="sx", tolerance=tol, hold_ms=100, timeout_ms=500, target="10"),
        ),
    )


@given(
    source=st.text(max_size=200),
    tol=st.floats(-1000, 1000, allow_nan=False),
    hold=st.integers(-50, 5000),
)
def test_hostile_guard_and_settle_inputs_preflight_returns_issues_only(
    source: str, tol: float, hold: int
) -> None:
    doc = ExperimentDocument(
        id="h",
        name="h",
        roles=(Role(id="r1", response_timeout_ms=50),),
        variables=(Variable(id="x", initial=1.0),),
        series=(Series(id="sx", source=SeriesSource("r1", "read", "v")),),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="r1", command="read", timeout_ms=20),
                period_ms=max(1, abs(hold)),
            ),
        ),
        guards=(Guard(id="g1", when=source, action=GuardAction.EMERGENCY_STOP),),
        program=(
            SettleStep(
                id="s", value="sx", tolerance=tol, hold_ms=hold, timeout_ms=100, target=source
            ),
        ),
    )
    issues = preflight(doc, B, PINS)
    assert preflight(doc, B, PINS) == issues
    codes = {i.code for i in issues}
    assert all(c.startswith(("program.", "experiment.", "expr.")) for c in codes)
    if tol <= 0.0 or hold <= 0:
        assert issues and "experiment.value_range" in codes
    try:
        parse(source)
        syntax_ok = True
    except ExprError:
        syntax_ok = False
    if not syntax_ok or not source.strip():
        assert issues and "program.error.expression" in codes
    clean = preflight(_clean_settle_guard_doc(), B, PINS)
    assert clean == ()
    assert preflight(_clean_settle_guard_doc(tol=0.0), B, PINS) != ()


@given(par=_par_strategy())
def test_parallel_liveness_under_non_starving_schedule(par: ParallelStep) -> None:
    doc = ExperimentDocument(
        id="live",
        name="live",
        roles=tuple(Role(id=r, response_timeout_ms=80) for r in B),
        variables=(Variable(id="x", initial=0, type=VariableType.INT),),
        program=(par, LogStep(id="tail", message="tail")),
        fault_policy=FaultPolicy(
            on_step_error=FaultAction.STOP, hold_timeout_ms=50, on_hold_timeout=FaultAction.STOP
        ),
    )
    # Strip branch `until`-free waits/sends that are finite by construction: run to completion.
    r = ProgramRunner.start(doc, PINS, 0, bindings=B)
    pending: dict[int, SendAt] = {}
    now = 0

    def absorb(acts: list[Any]) -> None:
        for a in acts:
            if isinstance(a, SendAt):
                pending[a.request_id] = a
            elif isinstance(a, Cancel):
                for rid in list(pending):
                    if a.request_id == rid or (
                        a.request_id is None and pending[rid].session_id == a.session_id
                    ):
                        pending.pop(rid, None)

    absorb(r.next_actions())
    steps = 0
    while r.state is not RunState.FINISHED and steps < 3000:
        steps += 1
        if pending:
            rid = sorted(pending)[0]
            pending.pop(rid)
            now += 5 * NS
            r.on_event(
                TxDoneEvent(
                    rid, TxOutcome.ANSWERED, at_ns=now, values={"v": 1}, sent_at_ns=now - NS
                )
            )
        else:
            nt = r.next_timer_ns()
            now = max(now + 1 * NS, nt if nt is not None else now + 1 * NS)
            r.on_event(TimerEvent(now))
        absorb(r.next_actions())
    assert r.state is RunState.FINISHED, (r.state, par)
    assert r.outcome is not None


@example(samples=[(0, 10.0), (50_000_000, 10.1), (100_000_000, 10.0)], hold_ms=100, tol=0.2)
@given(
    samples=st.lists(
        st.tuples(
            st.integers(0, 10_000), st.floats(-100, 100, allow_nan=False, allow_infinity=False)
        ),
        max_size=40,
    ),
    hold_ms=st.integers(1, 500),
    tol=st.floats(0.01, 10.0, allow_nan=False, allow_infinity=False),
)
def test_settle_window_math_bounded_never_raises(
    samples: list[tuple[int, float]], hold_ms: int, tol: float
) -> None:
    now_ms = 10_000
    now_ns = now_ms * NS
    win_lo = now_ns - hold_ms * NS
    rel = sorted((min(t, hold_ms), v) for t, v in samples)
    ordered = sorted((win_lo + dt * NS, v) for dt, v in rel)
    win = [(t, v) for t, v in ordered if win_lo <= t <= now_ns]
    ok = settle_window_satisfied(
        ordered,
        now_ns=now_ns,
        hold_ns=hold_ms * NS,
        tolerance=tol,
        target=10.0,
        mode=SettleMode.WITHIN,
        min_samples=2,
        max_gap_ns=50 * NS,
        floor_ns=0,
    )
    if ok:
        assert len(win) >= 2
        assert all(abs(v - 10.0) <= tol for _t, v in win)
        assert win[0][0] - win_lo <= 50 * NS
        assert now_ns - win[-1][0] <= 50 * NS
        for i in range(1, len(win)):
            assert win[i][0] - win[i - 1][0] <= 50 * NS
    stale = [(win_lo, 10.0), (win_lo + NS, 10.0)]
    assert not settle_window_satisfied(
        stale,
        now_ns=now_ns,
        hold_ns=1000 * NS,
        tolerance=tol,
        target=10.0,
        mode=SettleMode.WITHIN,
        min_samples=2,
        max_gap_ns=100 * NS,
        floor_ns=0,
    )

    good = [(now_ns - hold_ms * NS, 10.0), (now_ns, 10.0)]
    assert settle_window_satisfied(
        good,
        now_ns=now_ns,
        hold_ns=hold_ms * NS,
        tolerance=tol,
        target=10.0,
        mode=SettleMode.WITHIN,
        min_samples=2,
        max_gap_ns=hold_ms * NS,
        floor_ns=0,
    )
