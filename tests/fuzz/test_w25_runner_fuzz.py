"""W25 stateful runner fuzz (RuleBasedStateMachine) and property fuzz.

Pure Python runner on fake clock/timestamps only (zero Qt, zero wall clock), so both
``-n 0`` and ``-n 2`` run 2000 examples quickly with no Qt GC teardown risk. Profile
and example counts come from ``tests/conftest.py`` (``PROTOBENCH_FUZZ_PROFILE``,
``PROTOBENCH_FUZZ_EXAMPLES``).
"""

from __future__ import annotations

from collections.abc import Iterable

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from protobench.domain.expr import Value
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
    PromptMode,
    PromptStep,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    SetStep,
    Step,
    Variable,
    VariableType,
    WaitStep,
)
from protobench.domain.program.runner import (
    AbandonCleanupEvent,
    Action,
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
    RunEvent,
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
)
from protobench.domain.program.schedule import GridPlanKind, PeriodGrid

NS = 1_000_000
_BINDINGS = {"r1": "s1", "r2": "s2"}
_PINS = {sid: ProtocolPin(default_timeout_ms=200) for sid in _BINDINGS.values()}
_VAR_TYPES = {
    "a": VariableType.INT,
    "b": VariableType.FLOAT,
    "flag": VariableType.BOOL,
    "text": VariableType.STRING,
}

SMALL_INT = st.integers(min_value=-20, max_value=200)
SMALL_VALUE = st.one_of(
    st.integers(-10, 100),
    st.floats(min_value=-50, max_value=100, allow_nan=False, allow_infinity=False),
    st.booleans(),
    st.sampled_from(["x", "ok", ""]),
)

EXPR_STR = st.sampled_from(
    [
        "a + 1",
        "a > 3",
        "flag",
        "a == 2 and b < 10",
        "r1.c.v > 5",
        "len(text) < 3",
        "a / 2",
        "1 +",
        "unknown_name > 1",
        "counter() >= 0",
        "a % 3 == 0",
    ]
)


def _leaf_strategy() -> st.SearchStrategy[Step]:
    send = st.builds(
        lambda cmd, timeout, mode, retries, oe: SendStep(
            on_error=oe,
            send=SendSpec(
                role="r1" if cmd % 2 == 0 else "r2",
                command=f"c{cmd % 3}",
                params=(("p", 1),),
                params_expr=(("q", "a + 1"),) if cmd % 2 else (),
                await_mode=mode,
                timeout_ms=timeout,
                retries=retries,
            ),
        ),
        st.integers(0, 5),
        st.integers(5, 80),
        st.sampled_from([AwaitMode.RESPONSE, AwaitMode.NONE, None]),
        st.integers(0, 2),
        st.sampled_from(list(OnError)),
    )
    wait = st.builds(
        lambda dur, timeout, oe: WaitStep(
            duration_ms=dur,
            timeout_ms=timeout,
            on_error=oe,
        ),
        st.integers(0, 70),
        st.integers(5, 100),
        st.sampled_from(list(OnError)),
    )
    wait_until = st.builds(
        lambda expr, timeout, oe: WaitStep(
            until=expr,
            timeout_ms=timeout,
            on_error=oe,
        ),
        st.sampled_from(["a > 2", "r1.c.v > 5", "b > 0.5", "flag"]),
        st.integers(10, 90),
        st.sampled_from(list(OnError)),
    )
    set_s = st.builds(
        lambda var, src, oe: SetStep(variable=var, value=src, on_error=oe),
        st.sampled_from(["a", "b", "flag", "text"]),
        st.sampled_from(["1", "a + 1", "0.5", "True", "'s'", "'bad' + 1", "1.5", "a * 2"]),
        st.sampled_from(list(OnError)),
    )
    log = st.builds(lambda msg: LogStep(message=msg), st.sampled_from(["m", "tick", "x"]))
    rec = st.builds(lambda s: RecordStep(series=(s,)), st.sampled_from(["out", "a"]))
    prompt = st.builds(
        lambda mode, var, tmo, ot, oe: PromptStep(
            message="ok?",
            mode=mode,
            variable=var,
            timeout_ms=tmo,
            on_timeout=ot,
            on_error=oe,
        ),
        st.sampled_from(list(PromptMode)),
        st.sampled_from(["", "a", "flag", "text"]),
        st.sampled_from([None, 30, 60]),
        st.sampled_from([None, OnTimeout.CONTINUE, OnTimeout.HOLD, OnTimeout.STOP]),
        st.sampled_from(list(OnError)),
    )
    return st.one_of(send, wait, wait_until, set_s, log, rec, prompt)


STEP_ST = st.recursive(
    _leaf_strategy(),
    lambda base: st.one_of(
        st.builds(
            lambda steps, count, period, oe, ov, idx: LoopStep(
                steps=steps,
                count=count,
                period_ms=period,
                on_error=oe,
                on_overrun=ov,
                index=idx,
            ),
            st.lists(base, max_size=3),
            st.sampled_from([0, 1, 2, 3, 4]),
            st.sampled_from([None, 10, 20, 40]),
            st.sampled_from(list(OnError)),
            st.sampled_from(list(OverrunPolicy)),
            st.sampled_from(["", "idx"]),
        ),
        st.builds(
            lambda when, th, el: IfStep(when=when, then_steps=th, else_steps=el),
            st.sampled_from(["a > 1", "flag", "r2.c.v > 3", "1 > 0"]),
            st.lists(base, max_size=2),
            st.lists(base, max_size=2),
        ),
    ),
    max_leaves=16,
)


def _cleanup_st(role_id: str) -> st.SearchStrategy[CleanupBlock | None]:
    return st.builds(
        lambda deadline, stage, n: (
            CleanupBlock(
                deadline_ms=deadline,
                stage=stage,
                steps=tuple(
                    SendStep(send=SendSpec(role=role_id, command="off", timeout_ms=20))
                    if i % 3 == 0
                    else WaitStep(duration_ms=5)
                    if i % 3 == 1
                    else LogStep(message="done")
                    for i in range(n)
                ),
            )
            if n > 0
            else None
        ),
        st.integers(20, 120),
        st.integers(1, 3),
        st.integers(0, 3),
    )


def build_random_doc(
    steps: tuple[Step, ...],
    cleanups: tuple[CleanupBlock | None, CleanupBlock | None],
    hold_default: FaultAction,
    fault_ms: int,
) -> ExperimentDocument:
    roles = (
        Role(id="r1", response_timeout_ms=100, cleanup=cleanups[0]),
        Role(id="r2", response_timeout_ms=100, cleanup=cleanups[1]),
    )
    return ExperimentDocument(
        id="fuzz",
        name="Fuzz",
        roles=roles,
        variables=(
            Variable(id="a", type=VariableType.INT, initial=1),
            Variable(id="b", type=VariableType.FLOAT, initial=2.0),
            Variable(id="flag", type=VariableType.BOOL, initial=True),
            Variable(id="text", type=VariableType.STRING, initial="s"),
        ),
        program=steps,
        fault_policy=FaultPolicy(
            on_step_error=hold_default,
            hold_timeout_ms=fault_ms,
            on_hold_timeout=FaultAction.STOP,
        ),
    )


DOC_ST = st.builds(
    build_random_doc,
    st.lists(STEP_ST, max_size=8),
    st.tuples(_cleanup_st("r1"), _cleanup_st("r2")),
    st.sampled_from(list(FaultAction)),
    st.integers(50, 400),
)


def _type_exact(vtype: VariableType, v: Value) -> bool:
    if vtype is VariableType.INT:
        return type(v) is int
    if vtype is VariableType.FLOAT:
        return type(v) is float
    if vtype is VariableType.BOOL:
        return type(v) is bool
    return isinstance(v, str)


ALLOWED_ACTIONS = (SendAt, WaitUntil, Prompt, Log, Record, Cancel, Done)
SUPPORTED_STEP_KINDS = {"send", "wait", "loop", "if", "set", "log", "record", "prompt"}


class RunnerMachine(RuleBasedStateMachine):
    """Stateful model driving random ticks, tx outcomes, pause/step/stop/Hold/prompts."""

    def __init__(self) -> None:
        super().__init__()
        self.runner: ProgramRunner | None = None
        self.now = 0
        self.pending_tx: set[int] = set()
        self.prompt_ids: set[int] = set()
        self.done_count = 0
        self.sent_total = 0
        self.preflight_refusals = 0

    @initialize(doc=DOC_ST)
    def initialize_doc(self, doc: ExperimentDocument) -> None:
        try:
            self.runner = ProgramRunner.start(doc, _PINS, 0, bindings=_BINDINGS)
        except RunnerPreflightError:
            self.preflight_refusals += 1
            fallback = ExperimentDocument(
                id="fb",
                name="fb",
                roles=(Role(id="r1", response_timeout_ms=100),),
                program=(WaitStep(duration_ms=10),),
            )
            self.runner = ProgramRunner.start(
                fallback, {"s-r1": ProtocolPin()}, 0, bindings={"r1": "s-r1"}
            )
        init_actions = self._r().next_actions()
        self._assert_no_program_send_after_hold(init_actions)
        self._absorb(init_actions)

    def _r(self) -> ProgramRunner:
        assert self.runner is not None
        return self.runner

    @staticmethod
    def _assert_no_program_send_after_hold(actions: list[Action]) -> None:
        """Within an emitted action batch, no non-cleanup SendAt follows Hold entry."""
        hold_seen = False
        for action in actions:
            if isinstance(action, Log) and action.issue is not None:
                if action.issue.code == "program.hold.entered":
                    hold_seen = True
            elif hold_seen and isinstance(action, SendAt) and not action.is_cleanup:
                pytest.fail("program SendAt emitted after Hold entry in batch")

    def _absorb(self, actions: list[Action]) -> None:
        for action in actions:
            assert isinstance(action, ALLOWED_ACTIONS)
            if isinstance(action, Done):
                self.done_count += 1
                assert self.done_count <= 1
                assert action.outcome in (
                    RunOutcome.COMPLETED,
                    RunOutcome.STOPPED,
                    RunOutcome.FAILED,
                )
            elif isinstance(action, SendAt):
                assert action.session_id in set(_BINDINGS.values())
                if not action.is_cleanup:
                    assert action.session_id == _BINDINGS[action.role]
                self.pending_tx.add(action.request_id)
            elif isinstance(action, Prompt):
                assert action.message
                self.prompt_ids.add(action.prompt_id)

    def _send_event(self, event: RunEvent) -> None:
        r = self._r()
        was_finished = state_of(r) is RunState.FINISHED
        r.on_event(event)
        actions = r.next_actions()
        if was_finished:
            assert actions == [], "actions emitted after Done"
        if state_of(r) is RunState.PAUSED and not isinstance(event, StepOnceCommand):
            assert not [a for a in actions if isinstance(a, SendAt) and not a.is_cleanup]
        self._assert_no_program_send_after_hold(actions)
        self._absorb(actions)

    @rule(delta_ms=st.integers(0, 90))
    def advance_timer(self, delta_ms: int) -> None:
        self.now += delta_ms * NS
        self._send_event(TimerEvent(self.now))

    @precondition(lambda self: bool(self.pending_tx))
    @rule(idx=st.integers(0, 100000), ok=st.booleans(), status_pick=st.integers(0, 2))
    def finish_pending_tx(self, idx: int, ok: bool, status_pick: int) -> None:
        rid = sorted(self.pending_tx)[idx % len(self.pending_tx)]
        self.pending_tx.discard(rid)
        status = (
            TxOutcome.ANSWERED
            if ok
            else (TxOutcome.TIMEOUT if status_pick == 0 else TxOutcome.ERROR)
        )
        self._send_event(TxDoneEvent(rid, status, at_ns=self.now, values={"v": (idx % 7) - 2}))

    @rule(rid=st.integers(0, 2000), status_pick=st.integers(0, 3))
    def unknown_or_stale_tx(self, rid: int, status_pick: int) -> None:
        statuses = list(TxOutcome)
        self._send_event(TxDoneEvent(rid, statuses[status_pick], at_ns=self.now))

    @rule(choice=st.sampled_from(list(HoldChoice)))
    def hold_decision(self, choice: HoldChoice) -> None:
        self._send_event(HoldDecisionEvent(choice, at_ns=self.now))

    @rule(emergency=st.booleans())
    def stop(self, emergency: bool) -> None:
        self._send_event(StopCommand(self.now, emergency=emergency))

    @rule()
    def pause_or_resume_or_step(self) -> None:
        r = self._r()
        ev: RunEvent
        if state_of(r) is RunState.PAUSED:
            pick = self._now_int() % 3
            ev = ResumeCommand(self.now) if pick == 0 else StepOnceCommand(self.now)
        else:
            ev = PauseCommand(self.now)
        self._send_event(ev)

    def _now_int(self) -> int:
        return self.now

    @rule()
    def manual_hold(self) -> None:
        self._send_event(HoldCommand(self.now))

    @precondition(lambda self: bool(self.prompt_ids))
    @rule(idx=st.integers(0, 1000), data=st.data())
    def answer_prompt(self, idx: int, data: st.DataObject) -> None:
        pid = sorted(self.prompt_ids)[idx % len(self.prompt_ids)]
        self.prompt_ids.discard(pid)
        val = data.draw(SMALL_VALUE)
        self._send_event(PromptAnswerEvent(pid, val, at_ns=self.now))

    @rule(val=SMALL_VALUE, key=st.sampled_from(["r1.c.v", "r2.c.v", "a", "out"]))
    def external_values(self, val: Value, key: str) -> None:
        self._send_event(ValueEvent({key: val}, at_ns=self.now))

    @rule()
    def abandon_cleanup(self) -> None:
        self._send_event(AbandonCleanupEvent(self.now))

    @invariant()
    def variables_type_consistent_and_journal_monotonic(self) -> None:
        r = self.runner
        if r is None:
            return
        for name, vtype in _VAR_TYPES.items():
            assert name in r.variables
            assert _type_exact(vtype, r.variables[name]), (name, r.variables[name])
        seqs = [e.seq for e in r.journal]
        assert seqs == list(range(len(seqs)))
        runs = [e.run_ns for e in r.journal]
        assert all(b >= a for a, b in zip(runs, runs[1:], strict=False))
        assert state_of(r) in set(RunState)
        if state_of(r) is RunState.FINISHED:
            assert self.done_count == 1


def state_of(r: ProgramRunner) -> RunState:
    return r.state


def _not_done(r: ProgramRunner) -> bool:
    return state_of(r) is not RunState.FINISHED


TestRunnerMachine = RunnerMachine.TestCase


# --- Non-state-machine fuzz properties ---------------------------------------


@given(text=st.text(max_size=300))
def test_fuzz_hostile_expression_strings(text: str) -> None:
    doc = ExperimentDocument(
        id="h",
        name="h",
        roles=(Role(id="r1", response_timeout_ms=50),),
        variables=(Variable(id="a", type=VariableType.INT, initial=0),),
        program=(
            SetStep(value=text, variable="a", on_error=OnError.SKIP),
            IfStep(when=text, then_steps=(LogStep(message="t"),)),
            WaitStep(until=text, timeout_ms=30),
            SendStep(
                send=SendSpec(role="r1", command="c", params_expr=(("x", text),)),
            ),
        ),
    )
    issues = preflight(doc, _BINDINGS, _PINS)
    assert isinstance(issues, tuple)
    try:
        r = ProgramRunner.start(doc, _PINS, 0, bindings=_BINDINGS)
    except RunnerPreflightError:
        return
    r.on_event(TimerEvent(1_000_000_000))
    for _ in range(3):
        r.on_event(TimerEvent(2_000_000_000))
        acts = r.next_actions()
        assert all(isinstance(a, ALLOWED_ACTIONS) for a in acts)


@given(depth=st.integers(min_value=1, max_value=300))
def test_fuzz_deep_nested_loops_bounded_refusal_or_run(depth: int) -> None:
    leaf: Step = LogStep(message="x")
    steps: Step = leaf
    for _ in range(depth):
        steps = LoopStep(count=1, steps=(steps,))
    doc = ExperimentDocument(
        id="deep",
        name="deep",
        roles=(Role(id="r1"),),
        program=(steps,),
    )
    try:
        r = ProgramRunner.start(doc, _PINS, 0, bindings={"r1": "s1"})
    except RunnerPreflightError as exc:
        assert any("limits" in i.code for i in exc.issues)
        return
    # Depth <= 16 accepted: drive a few timer events to completion without recursion blowup.
    for t in range(1, 30):
        r.on_event(TimerEvent(t * 1_000_000))
        r.next_actions()
    assert r.variables is not None


@given(
    period_ms=st.integers(min_value=1, max_value=40),
    lateness_ms=st.lists(st.integers(min_value=0, max_value=80), min_size=10, max_size=120),
)
def test_fuzz_grid_skip_never_drifts_or_bursts(period_ms: int, lateness_ms: list[int]) -> None:
    p = period_ms * NS
    grid = PeriodGrid(123_000_000, p, OverrunPolicy.SKIP)
    last_index = -1
    committed_skips = 0
    for lateness in lateness_ms:
        wake_target = grid.tick_ns()
        assert (wake_target - 123_000_000) % p == 0, "phase anchor must stay on original grid"
        now = wake_target + lateness * NS
        plan = grid.plan(now)
        assert plan.kind is GridPlanKind.LAUNCH and plan.at_ns == now, (
            "late wake launches non-past now"
        )
        assert plan.index > last_index
        last_index = plan.index
        committed_skips += plan.skipped
        grid.commit(plan)
        assert grid.skipped_total == committed_skips
        assert grid.t0_ns == 123_000_000
        assert grid.next_index > plan.index, (
            "commit must advance next_index monotonically past launch"
        )


@given(
    count=st.integers(min_value=1, max_value=20),
    period_ms=st.integers(min_value=1, max_value=20),
    lateness_us=st.lists(st.integers(min_value=0, max_value=40_000), min_size=0, max_size=60),
)
@example(count=5, period_ms=10, lateness_us=[500] * 16)
def test_fuzz_period_loop_liveness_under_random_lateness(
    count: int, period_ms: int, lateness_us: list[int]
) -> None:
    doc = ExperimentDocument(
        id="lf",
        name="lf",
        roles=(Role(id="r1", response_timeout_ms=1000),),
        program=(
            LoopStep(
                count=count,
                period_ms=period_ms,
                on_overrun=OverrunPolicy.SKIP,
                steps=(SendStep(id="ls", send=SendSpec(role="r1", command="c", timeout_ms=1000)),),
            ),
        ),
    )
    r = ProgramRunner.start(
        doc, {"s1": ProtocolPin(default_timeout_ms=200)}, 0, bindings={"r1": "s1"}
    )
    now = 0
    sends = 0
    dones = 0
    max_steps = count * 4 + 30
    for timer_step in range(max_steps):
        for a in r.next_actions():
            if isinstance(a, SendAt) and not a.is_cleanup:
                sends += 1
                r.on_event(TxDoneEvent(a.request_id, TxOutcome.ANSWERED, at_ns=now))
            elif isinstance(a, Done):
                dones += 1
        if r.state is RunState.FINISHED:
            break
        nt = r.next_timer_ns()
        assert nt is not None
        lat = lateness_us[timer_step % len(lateness_us)] if lateness_us else 0
        now = max(now, nt) + lat * 1_000
        r.on_event(TimerEvent(now))
    for a in r.next_actions():
        if isinstance(a, Done):
            dones += 1
    assert r.state is RunState.FINISHED, "bounded period loop livelocked under timer lateness"
    assert r.outcome is RunOutcome.COMPLETED and sends == count and dones == 1


@given(
    budget_ms=st.integers(min_value=60, max_value=2000),
    retries=st.integers(min_value=0, max_value=5),
)
@example(budget_ms=3000, retries=2)
def test_fuzz_retry_attempt_bound_and_step_deadline(budget_ms: int, retries: int) -> None:
    doc = ExperimentDocument(
        id="rt",
        name="rt",
        roles=(Role(id="r1", response_timeout_ms=budget_ms),),
        program=(
            SendStep(
                id="rs",
                on_error=OnError.SKIP,
                send=SendSpec(role="r1", command="c", timeout_ms=budget_ms, retries=retries),
            ),
        ),
    )
    r = ProgramRunner.start(
        doc, {"s1": ProtocolPin(default_timeout_ms=200)}, 0, bindings={"r1": "s1"}
    )
    now = 0
    sends = 0
    post_deadline_sends = 0
    for _ in range(retries + 5):
        for a in r.next_actions():
            if isinstance(a, SendAt):
                sends += 1
                if now >= budget_ms * NS:
                    post_deadline_sends += 1
                now = max(now, r._now_ns) + int(a.timeout_ms or 1) * NS
                r.on_event(TxDoneEvent(a.request_id, TxOutcome.TIMEOUT, at_ns=now))
        if r.state is RunState.FINISHED:
            break
    r.next_actions()
    assert r.state is RunState.FINISHED
    assert 1 <= sends <= 1 + retries
    assert post_deadline_sends == 0


def _cleanup_bound_ms(doc: ExperimentDocument) -> int:
    stages: dict[int, int] = {}
    for role in doc.roles:
        if role.cleanup is not None:
            stages[role.cleanup.stage] = max(
                stages.get(role.cleanup.stage, 0), role.cleanup.deadline_ms
            )
    return sum(stages.values()) + 50


def _check_cleanup_actions(
    r: ProgramRunner,
    actions: Iterable[object],
    now: int,
    st: list[int],
) -> bool:
    """Process drained cleanup actions; st = [answered, seen_done]. Return True on Done."""
    for act in actions:
        if st[1]:
            pytest.fail("action emitted after Done")
        if isinstance(act, Done):
            st[1] = 1
            return True
        if isinstance(act, SendAt):
            assert act.is_cleanup, "non-cleanup send after cleanup started"
            st[0] += 1
            if st[0] % 2 == 1:
                r.on_event(TxDoneEvent(act.request_id, TxOutcome.ANSWERED, at_ns=now))
    return False


@given(
    cleanups=st.tuples(_cleanup_st("r1"), _cleanup_st("r2")),
    trigger=st.sampled_from(["normal", "stop", "emergency", "error"]),
)
def test_fuzz_cleanup_completes_within_total_stage_deadline_bound(
    cleanups: tuple[CleanupBlock | None, CleanupBlock | None],
    trigger: str,
) -> None:
    steps: tuple[Step, ...] = (SendStep(send=SendSpec(role="r1", command="go", timeout_ms=30)),)
    doc = build_random_doc(steps, cleanups, FaultAction.STOP, 200)
    r = ProgramRunner.start(doc, _PINS, 0, bindings=_BINDINGS)
    first_sends = [a for a in r.next_actions() if isinstance(a, SendAt)]
    now = 0
    for a in first_sends:
        status = TxOutcome.ANSWERED if trigger != "error" else TxOutcome.TIMEOUT
        if trigger == "emergency":
            break
        r.on_event(TxDoneEvent(a.request_id, status, at_ns=now))
    if trigger in ("stop", "emergency"):
        r.on_event(StopCommand(now, emergency=(trigger == "emergency")))
    r.next_actions()

    total_bound_ms = _cleanup_bound_ms(doc)
    ticks = 0
    st = [0, 0]
    while _not_done(r) and ticks < 1000 and not st[1]:
        ticks += 1
        if _check_cleanup_actions(r, r.next_actions(), now, st) or not _not_done(r):
            break
        nxt = r.next_timer_ns()
        assert nxt is not None, "active cleanup without finite next timer"
        now = max(now + 1, nxt)
        r.on_event(TimerEvent(now))
    for tail in r.next_actions():
        if st[1] or isinstance(tail, Done):
            assert not st[1], "action emitted after Done"
            st[1] = 1
    assert state_of(r) is RunState.FINISHED, f"cleanup failed to finish: {state_of(r)}"
    assert now // NS <= total_bound_ms + 5, (now // NS, total_bound_ms)
    assert set(r.verdicts) == {"r1", "r2"}
    r.on_event(StopCommand(now + 999 * NS, emergency=True))
    assert r.next_actions() == []


@given(data=st.just(True))
@example(True)
def test_pinned_counterexample_send_then_hold_batch_order(data: bool) -> None:
    """Pinned counterexample (full 2000 seeds 1349457413 and 2629962524).

    Earlier batch emitted a non-blocking SendAt and then a failing IfStep entered
    Hold at batch end; verify no SendAt follows the hold.entered Log action.
    """
    assert data
    doc = ExperimentDocument(
        id="pin-hold-order",
        name="Pin hold order",
        roles=(Role(id="r1", response_timeout_ms=100),),
        variables=(Variable(id="a", type=VariableType.INT, initial=1),),
        program=(
            SendStep(send=SendSpec(role="r1", command="c0", await_mode=AwaitMode.NONE)),
            IfStep(when="r2.c.v > 3", then_steps=(), else_steps=()),
        ),
        fault_policy=FaultPolicy(on_step_error=FaultAction.HOLD, hold_timeout_ms=50),
    )
    r = ProgramRunner.start(doc, _PINS, 0, bindings=_BINDINGS)
    actions = r.next_actions()
    assert state_of(r) is RunState.HOLD
    hold_positions = [
        i
        for i, a in enumerate(actions)
        if isinstance(a, Log) and a.issue is not None and a.issue.code == "program.hold.entered"
    ]
    assert hold_positions
    hold_pos = hold_positions[0]
    assert not any(isinstance(a, SendAt) for a in actions[hold_pos + 1 :])
    r.on_event(TimerEvent(10_000_000))
    assert not [a for a in r.next_actions() if isinstance(a, SendAt)]
