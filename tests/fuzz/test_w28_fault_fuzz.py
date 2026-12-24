"""W28 Hypothesis properties and state machine over fault/Hold/stop/rebind/cleanup/pause.

Oracles track side effects only in initialize/rules (never call side-effecting
``next_actions()`` inside ``@invariant``). Pinned counterexamples use ``@example``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from hypothesis import HealthCheck, example, given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from protobench.domain.model.experiment import (
    AwaitMode,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    LoopStep,
    Monitor,
    OnError,
    OverrunPolicy,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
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
    Prompt,
    ProtocolPin,
    RebindRoleEvent,
    ReconnectSession,
    Record,
    ResumeCommand,
    RunOutcome,
    SendAt,
    SessionStateEvent,
    StepOnceCommand,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    WaitUntil,
)
from protobench.domain.program.schedule import GridPlanKind, PeriodGrid

NS = 1_000_000
_BINDINGS = {"r1": "s-r1", "r2": "s-r2"}
_PINS = {"s-r1": ProtocolPin(default_timeout_ms=100), "s-r2": ProtocolPin(default_timeout_ms=100)}
_ALL_ACTION_TYPES = (
    SendAt,
    WaitUntil,
    Prompt,
    Log,
    Record,
    Cancel,
    ReconnectSession,
    Done,
)


def _state_value(runner: ProgramRunner) -> str:
    return runner.state.value


def _cleanup_bound_ms(doc: ExperimentDocument) -> int:
    stages: dict[int, int] = {}
    for role in doc.roles:
        cb = role.cleanup
        if cb is not None and cb.steps:
            stages[cb.stage] = max(stages.get(cb.stage, 0), cb.deadline_ms)
    return sum(stages.values())


def _grid_doc(period_ms: int, count: int = 200) -> ExperimentDocument:
    return ExperimentDocument(
        id="fgrid",
        name="fgrid",
        roles=(Role(id="r1", protocol=ProtocolRef("p"), response_timeout_ms=50),),
        program=(
            LoopStep(
                id="lp",
                period_ms=period_ms,
                count=count,
                on_overrun=OverrunPolicy.SKIP,
                steps=(
                    SendStep(
                        id="gs",
                        send=SendSpec(
                            role="r1",
                            command="c",
                            timeout_ms=20,
                            await_mode=AwaitMode.NONE,
                        ),
                    ),
                ),
            ),
        ),
        fault_policy=FaultPolicy(hold_timeout_ms=0),
    )


@given(
    period_ms=st.integers(5, 500),
    pre_ticks=st.integers(0, 8),
    pause_ms=st.integers(0, 150_000),
    jitter_ms=st.integers(0, 3),
)
@example(period_ms=100, pre_ticks=4, pause_ms=100_000, jitter_ms=0)
@example(period_ms=5, pre_ticks=0, pause_ms=0, jitter_ms=3)
@example(period_ms=500, pre_ticks=8, pause_ms=149_999, jitter_ms=2)
def test_fuzz_pause_period_loop_keeps_period_no_program_while_paused_no_burst(
    period_ms: int, pre_ticks: int, pause_ms: int, jitter_ms: int
) -> None:
    doc = _grid_doc(period_ms)
    t0 = 1_000_000_000
    r = ProgramRunner.start(
        doc, {"s-r1": ProtocolPin(default_timeout_ms=50)}, t0, bindings={"r1": "s-r1"}
    )
    now = t0
    actions = r.next_actions()
    loop_sends = [a for a in actions if isinstance(a, SendAt)]
    assert loop_sends, "first periodic tick launched at loop start"

    target_ticks = max(1, pre_ticks)
    ticks_before = 1
    while ticks_before < target_ticks:
        nxt = r.next_timer_ns()
        if nxt is None:
            break
        now = max(now, nxt) + jitter_ms * NS
        r.on_event(TimerEvent(now))
        new_sends = [a for a in r.next_actions() if isinstance(a, SendAt)]
        ticks_before += len(new_sends)

    pause_start = now + 7 * NS
    r.on_event(PauseCommand(pause_start))
    now = pause_start
    assert _state_value(r) == "paused"

    remaining_pause = pause_ms * NS
    while remaining_pause > 0:
        step_ns = min(remaining_pause, (5000 + jitter_ms) * NS)
        now += step_ns
        remaining_pause -= step_ns
        r.on_event(TimerEvent(now))
        paused_sends = [a for a in r.next_actions() if isinstance(a, SendAt)]
        assert paused_sends == [], "zero program SendAt while paused"

    r.on_event(ResumeCommand(now))
    assert _state_value(r) == "running"
    resume_acts = [a for a in r.next_actions() if isinstance(a, SendAt)]
    assert len(resume_acts) <= 1, "at most one immediate tick at resume, never a burst"

    window_end = now + 4 * period_ms * NS
    post_ticks: list[int] = [now] if resume_acts else []
    guard = 0
    while now < window_end and guard < 50:
        guard += 1
        nxt = r.next_timer_ns()
        if nxt is None or nxt > window_end:
            break
        now = max(now, nxt)
        r.on_event(TimerEvent(now))
        post_sends = [a for a in r.next_actions() if isinstance(a, SendAt)]
        post_ticks.extend([now] * len(post_sends))
    assert len(post_ticks) <= 5, (period_ms, pause_ms, post_ticks)
    diffs = [b - a for a, b in zip(post_ticks, post_ticks[1:], strict=False)]
    assert all(d == period_ms * NS for d in diffs), (period_ms, diffs)


@given(period_ns=st.integers(1_000_000, 500_000_000), now_offset_ms=st.integers(0, 5000))
@example(period_ns=100_000_000, now_offset_ms=123)
def test_fuzz_period_grid_plan_pure_and_skip_math(period_ns: int, now_offset_ms: int) -> None:
    g = PeriodGrid(0, period_ns, OverrunPolicy.SKIP)
    now = now_offset_ms * NS
    p1 = g.plan(now)
    p2 = g.plan(now)
    assert p1 == p2 and g.next_index == 0 and g.skipped_total == 0
    if p1.kind is GridPlanKind.LAUNCH:
        g.commit(p1)
        assert g.next_index >= 1
        start_t = g.tick_ns()
        for _ in range(5):
            pl = g.plan(g.tick_ns())
            assert pl.kind is GridPlanKind.LAUNCH and pl.skipped == 0
            g.commit(pl)
        assert g.tick_ns() - start_t == 5 * period_ns


@given(
    step_timeout_ms=st.integers(50, 400),
    retries=st.integers(1, 5),
    on_disc_stop=st.booleans(),
    at_ms=st.integers(1, 30),
)
@example(step_timeout_ms=100, retries=3, on_disc_stop=False, at_ms=1)
@example(step_timeout_ms=50, retries=5, on_disc_stop=True, at_ms=30)
def test_fuzz_d16_disconnected_error_never_auto_resends(
    step_timeout_ms: int, retries: int, on_disc_stop: bool, at_ms: int
) -> None:
    doc = ExperimentDocument(
        id="d16",
        name="d16",
        roles=(Role(id="r1", protocol=ProtocolRef("p"), response_timeout_ms=step_timeout_ms),),
        program=(
            SendStep(
                id="s",
                on_error=OnError.RETRY,
                send=SendSpec(role="r1", command="c", timeout_ms=step_timeout_ms, retries=retries),
            ),
        ),
        fault_policy=FaultPolicy(
            on_disconnect=FaultAction.STOP if on_disc_stop else FaultAction.HOLD
        ),
    )
    r = ProgramRunner.start(doc, _PINS, 0, bindings=_BINDINGS)
    a1 = [a for a in r.next_actions() if isinstance(a, SendAt)][0]
    r.on_event(TxDoneEvent(a1.request_id, TxOutcome.ERROR, at_ns=at_ms * NS, error="disconnected"))
    acts = r.next_actions()
    resends = [a for a in acts if isinstance(a, SendAt) and not a.is_cleanup]
    assert resends == [], "D16 forbids automatic re-send of disconnected in-flight transaction"
    assert a1.request_id not in [a.request_id for a in acts if isinstance(a, SendAt)]
    if on_disc_stop:
        assert _state_value(r) in ("stopping", "finished")
    else:
        assert _state_value(r) == "hold" and r.held_step_id == "s"


@given(
    hold_timeout_ms=st.integers(200, 5000),
    fault_ms=st.integers(1, 50),
    second_ms=st.integers(100, 150),
)
@example(hold_timeout_ms=500, fault_ms=10, second_ms=120)
def test_fuzz_hold_reentry_never_extends_deadline_or_loses_held_step(
    hold_timeout_ms: int, fault_ms: int, second_ms: int
) -> None:
    mon = Monitor(
        id="m1",
        send=SendSpec(role="r1", command="poll", timeout_ms=10),
        period_ms=1000,
        max_misses=1,
    )
    doc = ExperimentDocument(
        id="h",
        name="h",
        roles=(Role(id="r1", protocol=ProtocolRef("p"), response_timeout_ms=100),),
        program=(SendStep(id="s", send=SendSpec(role="r1", command="c", timeout_ms=500)),),
        monitors=(mon,),
        fault_policy=FaultPolicy(hold_timeout_ms=hold_timeout_ms, on_hold_timeout=FaultAction.STOP),
    )
    r = ProgramRunner.start(doc, _PINS, 0, bindings=_BINDINGS)
    init_acts = r.next_actions()
    step_send = [a for a in init_acts if isinstance(a, SendAt) and not a.is_monitor][0]
    r.on_event(TxDoneEvent(step_send.request_id, TxOutcome.TIMEOUT, at_ns=fault_ms * NS))
    r.next_actions()
    assert _state_value(r) == "hold" and r.held_step_id == "s"
    dl = r.hold_deadline_ns
    assert dl is not None
    assert dl == fault_ms * NS + hold_timeout_ms * NS

    for _ in range(3):
        r.on_event(TimerEvent(dl - 1))
        r.next_actions()
    r.on_event(SessionStateEvent("s-r1", "failed", at_ns=(fault_ms + second_ms) * NS))
    r.next_actions()
    assert _state_value(r) == "hold" and r.held_step_id == "s" and r.hold_deadline_ns == dl


@given(
    new_sid=st.sampled_from(["s-alt", "s-r1", ""]),
    compatible=st.booleans(),
)
@example(new_sid="s-alt", compatible=True)
@example(new_sid="s-alt", compatible=False)
@example(new_sid="", compatible=True)
def test_fuzz_rebind_only_compatible_in_hold_and_retry_targets_new_session(
    new_sid: str, compatible: bool
) -> None:
    doc = ExperimentDocument(
        id="rb",
        name="rb",
        roles=(
            Role(id="r1", protocol=ProtocolRef("p"), response_timeout_ms=50),
            Role(id="r2", protocol=ProtocolRef("p"), response_timeout_ms=50),
        ),
        program=(
            SendStep(id="s1", send=SendSpec(role="r1", command="c", timeout_ms=50)),
            SendStep(id="s2", send=SendSpec(role="r2", command="d", timeout_ms=50)),
        ),
    )
    r = ProgramRunner.start(doc, _PINS, 0, bindings=dict(_BINDINGS))
    s1 = [a for a in r.next_actions() if isinstance(a, SendAt)][0]
    r.on_event(TxDoneEvent(s1.request_id, TxOutcome.TIMEOUT, at_ns=5 * NS))
    r.next_actions()
    assert _state_value(r) == "hold"

    r.on_event(
        RebindRoleEvent("r1", new_sid, at_ns=6 * NS, compatible=compatible, reason="incompat")
    )
    r.next_actions()
    accepted = compatible and bool(new_sid)
    if accepted:
        assert r.bindings["r1"] == new_sid and _state_value(r) == "hold"
    else:
        assert r.bindings["r1"] == "s-r1" and _state_value(r) == "hold"
        r.on_event(HoldDecisionEvent(HoldChoice.SKIP, at_ns=7 * NS))
        r.next_actions()
        return

    r.on_event(HoldDecisionEvent(HoldChoice.RETRY, at_ns=7 * NS))
    acts = r.next_actions()
    sends = [a for a in acts if isinstance(a, SendAt) and not a.is_cleanup and not a.is_monitor]
    assert sends and all(a.session_id == new_sid for a in sends)
    assert r.bindings["r1"] == new_sid


@given(stale_offset=st.integers(1, 50))
@example(stale_offset=1)
@example(stale_offset=17)
def test_fuzz_stale_disconnected_tx_event_does_not_block_connected_role_cleanup(
    stale_offset: int,
) -> None:
    from protobench.domain.model.experiment import CleanupBlock

    doc = ExperimentDocument(
        id="stale",
        name="stale",
        roles=(
            Role(
                id="r1",
                protocol=ProtocolRef("p"),
                response_timeout_ms=50,
                cleanup=CleanupBlock(
                    stage=1,
                    deadline_ms=200,
                    steps=(SendStep(id="c1", send=SendSpec(role="r1", command="off")),),
                ),
            ),
        ),
        program=(SendStep(id="s1", send=SendSpec(role="r1", command="go", timeout_ms=40)),),
        fault_policy=FaultPolicy(hold_timeout_ms=0),
    )
    r = ProgramRunner.start(doc, _PINS, 0, bindings={"r1": "s-r1"})
    first = [a for a in r.next_actions() if isinstance(a, SendAt)][0]
    # Complete first tx; then deliver a stale disconnected TxDone for the OLD request id.
    r.on_event(TxDoneEvent(first.request_id, TxOutcome.ANSWERED, at_ns=1 * NS))
    r.next_actions()
    r.on_event(TimerEvent(40 * NS))
    r.next_actions()
    stale_t = (40 + stale_offset) * NS
    r.on_event(TxDoneEvent(first.request_id, TxOutcome.ERROR, at_ns=stale_t, error="disconnected"))
    r.next_actions()
    # Session itself never disconnected -> stale tx error must not mark it unreachable.
    assert "s-r1" not in r.disconnected_sessions


DocVals = tuple[int, FaultAction, FaultAction, int, int, int, int]


def _doc_from_vals(vals: DocVals) -> ExperimentDocument:
    ht, on_s, on_d, rw, retr, lcnt, cdl = vals
    roles = tuple(
        Role(
            id=rid,
            protocol=ProtocolRef("p"),
            response_timeout_ms=80,
            cleanup=CleanupBlock(
                stage=1,
                deadline_ms=cdl,
                steps=(
                    SendStep(
                        id=f"c_{rid}", send=SendSpec(role=rid, command="lamp_off", timeout_ms=150)
                    ),
                    WaitStep(id=f"cw_{rid}", duration_ms=10),
                ),
            ),
        )
        for rid in ("r1", "r2")
    )
    return ExperimentDocument(
        id="fz",
        name="fz",
        roles=roles,
        fault_policy=FaultPolicy(
            on_step_error=on_s,
            on_disconnect=on_d,
            reconnect_wait_ms=rw,
            hold_timeout_ms=ht,
            on_hold_timeout=FaultAction.STOP,
        ),
        program=(
            SendStep(
                id="m1",
                send=SendSpec(role="r1", command="c", timeout_ms=80, retries=retr),
            ),
            LoopStep(
                id="lp",
                period_ms=40,
                count=lcnt,
                steps=(SendStep(id="lp_s", send=SendSpec(role="r2", command="c", timeout_ms=60)),),
            ),
        ),
    )


def _doc_vals_strategy() -> st.SearchStrategy[DocVals]:
    return st.tuples(
        st.integers(100, 800),
        st.sampled_from([FaultAction.HOLD, FaultAction.STOP]),
        st.sampled_from([FaultAction.HOLD, FaultAction.STOP]),
        st.integers(30, 250),
        st.integers(0, 2),
        st.integers(2, 6),
        st.integers(200, 600),
    )


@settings(
    stateful_step_count=30,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
class W28FaultMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.runner: ProgramRunner | None = None
        self.now = 0
        self.doc: ExperimentDocument | None = None
        self.pending: dict[int, str] = {}
        self.tx_session: dict[int, str] = {}
        self.seen_req_ids: set[int] = set()
        self.done_count = 0
        self.stop_event_seen = False
        self.post_stop_program_sends = 0
        self.program_sends_in_pause_batch = 0
        self.cleanup_start_ns: int | None = None
        self.cleanup_bound_ms = 0
        self.cleanup_sends_to_down = 0
        self.unbound_cleanup_sends = 0
        self.binding_mismatches = 0
        self.duplicate_req_ids = 0
        self.journal_not_monotonic = 0
        self._max_journal_run_ns = 0

    @initialize(vals=_doc_vals_strategy())
    def start_run(self, vals: DocVals) -> None:
        doc = _doc_from_vals(vals)
        self.doc = doc
        self.cleanup_bound_ms = _cleanup_bound_ms(doc)
        self.runner = ProgramRunner.start(doc, _PINS, 0, bindings=dict(_BINDINGS))
        self._absorb(self.runner.next_actions())

    def _absorb_tx_done(self, a: Done) -> None:
        assert self.doc is not None
        self.done_count += 1
        assert self.done_count <= 1
        assert a.outcome in (RunOutcome.COMPLETED, RunOutcome.STOPPED, RunOutcome.FAILED)
        assert set(a.verdicts.keys()) == {role.id for role in self.doc.roles}
        for v in a.verdicts.values():
            assert isinstance(v, CleanupVerdict)
        if self.cleanup_start_ns is not None:
            elapsed_ms = (a.at_ns - self.cleanup_start_ns) / NS
            assert elapsed_ms <= self.cleanup_bound_ms + 100

    def _absorb_send(self, a: SendAt) -> None:
        r = self.runner
        assert r is not None
        assert a.session_id
        if a.request_id in self.seen_req_ids:
            self.duplicate_req_ids += 1
        self.seen_req_ids.add(a.request_id)
        self.pending[a.request_id] = a.step_id
        self.tx_session[a.request_id] = a.session_id
        if not a.is_cleanup and not a.is_monitor:
            if self.stop_event_seen:
                self.post_stop_program_sends += 1
            if a.at_ns is not None and (
                a.role not in r.bindings or r.bindings[a.role] != a.session_id
            ):
                self.binding_mismatches += 1
        if a.is_cleanup:
            if a.session_id not in r.bindings.values():
                self.unbound_cleanup_sends += 1
            if a.session_id in r.disconnected_sessions:
                self.cleanup_sends_to_down += 1
            if r.bindings.get(a.role) != a.session_id:
                self.binding_mismatches += 1

    def _absorb_cancel(self, a: Cancel) -> None:
        if a.request_id is None:
            for rid in [k for k, sid in self.tx_session.items() if sid == a.session_id]:
                self.pending.pop(rid, None)
                self.tx_session.pop(rid, None)
        else:
            self.pending.pop(a.request_id, None)
            self.tx_session.pop(a.request_id, None)

    def _absorb(self, actions: list[Action]) -> None:
        r = self.runner
        assert r is not None
        if self.cleanup_start_ns is None and _state_value(r) == "stopping":
            self.cleanup_start_ns = self.now
        for a in actions:
            assert isinstance(a, _ALL_ACTION_TYPES), type(a)
            if isinstance(a, Done):
                self._absorb_tx_done(a)
            elif isinstance(a, SendAt):
                self._absorb_send(a)
            elif isinstance(a, Cancel):
                self._absorb_cancel(a)

    def _run_event(self, ev: Any) -> list[Action]:
        r = self.runner
        assert r is not None
        if ev.at_ns < self.now:
            ev = replace(ev, at_ns=self.now)
        self.now = max(self.now, ev.at_ns)
        was_finished = _state_value(r) == "finished"
        was_paused = _state_value(r) == "paused"
        r.on_event(ev)
        if isinstance(ev, StopCommand):
            self.stop_event_seen = True
        actions = r.next_actions()
        if was_finished:
            assert actions == []
        self._absorb(actions)
        if was_paused and not isinstance(
            ev, (ResumeCommand, StepOnceCommand, StopCommand, HoldDecisionEvent)
        ):
            for a in actions:
                if isinstance(a, SendAt) and not a.is_cleanup and not a.is_monitor:
                    self.program_sends_in_pause_batch += 1
        if r.journal:
            last_rn = r.journal[-1].run_ns
            if last_rn < self._max_journal_run_ns:
                self.journal_not_monotonic += 1
            self._max_journal_run_ns = max(self._max_journal_run_ns, last_rn)
        return actions

    @rule(delta_ms=st.integers(0, 80))
    def tick_timer(self, delta_ms: int) -> None:
        self._run_event(TimerEvent(self.now + delta_ms * NS))

    @precondition(lambda self: bool(self.pending))
    @rule(idx=st.integers(0, 10000), status_idx=st.integers(0, 3))
    def finish_tx(self, idx: int, status_idx: int) -> None:
        keys = sorted(self.pending)
        rid = keys[idx % len(keys)]
        self.pending.pop(rid, None)
        self.tx_session.pop(rid, None)
        st_map = (TxOutcome.ANSWERED, TxOutcome.TIMEOUT, TxOutcome.ERROR, TxOutcome.CANCELLED)
        status = st_map[status_idx % 4]
        self._run_event(TxDoneEvent(rid, status, at_ns=self.now, values={"v": idx % 3}))

    @precondition(lambda self: bool(self.pending))
    @rule(idx=st.integers(0, 10000))
    def disconnect_fail_tx(self, idx: int) -> None:
        keys = sorted(self.pending)
        rid = keys[idx % len(keys)]
        step_id = self.pending.get(rid, "")
        self.pending.pop(rid, None)
        self.tx_session.pop(rid, None)
        actions = self._run_event(
            TxDoneEvent(rid, TxOutcome.ERROR, at_ns=self.now, error="disconnected"),
        )
        auto_resends = [
            a
            for a in actions
            if isinstance(a, SendAt) and not a.is_cleanup and a.step_id == step_id
        ]
        assert auto_resends == [], "D16: disconnected in-flight tx must not auto-resend"

    @rule(state_idx=st.integers(0, 4))
    def session_state_event(self, state_idx: int) -> None:
        r = self.runner
        assert r is not None
        states = ("open", "reconnecting", "failed", "closed", "stuck")
        st_val = states[state_idx % len(states)]
        sids = sorted(set(r.bindings.values()))
        sid = sids[state_idx % len(sids)]
        self._run_event(SessionStateEvent(sid, st_val, at_ns=self.now))

    @rule(choice=st.sampled_from(list(HoldChoice)))
    def hold_decision(self, choice: HoldChoice) -> None:
        self._run_event(HoldDecisionEvent(choice, at_ns=self.now))

    @rule(role_idx=st.integers(0, 2), new_idx=st.integers(0, 2), compatible=st.booleans())
    def rebind(self, role_idx: int, new_idx: int, compatible: bool) -> None:
        r = self.runner
        assert r is not None
        roles = ["r1", "r2", "ghost"]
        sids = ["s-r1", "s-r2", "s-new"]
        role = roles[role_idx]
        new_sid = sids[new_idx]
        before_bindings = dict(r.bindings)
        was_hold = _state_value(r) == "hold"
        self._run_event(RebindRoleEvent(role, new_sid, at_ns=self.now, compatible=compatible))
        if role in before_bindings:
            if was_hold and compatible and new_sid:
                assert r.bindings.get(role) == new_sid
            else:
                assert r.bindings.get(role) == before_bindings[role]

    @rule(emergency=st.booleans())
    def stop(self, emergency: bool) -> None:
        self._run_event(StopCommand(self.now, emergency=emergency))

    @rule()
    def pause_resume_step(self) -> None:
        r = self.runner
        assert r is not None
        if _state_value(r) == "paused":
            ev: Any = ResumeCommand(self.now) if self.now % 2 else StepOnceCommand(self.now)
        else:
            ev = PauseCommand(self.now)
        self._run_event(ev)

    @rule()
    def manual_hold(self) -> None:
        self._run_event(HoldCommand(self.now))

    @rule()
    def abandon(self) -> None:
        self._run_event(AbandonCleanupEvent(self.now))

    @invariant()
    def safety_counters_clean(self) -> None:
        r = self.runner
        assert r is not None
        assert self.done_count <= 1
        assert self.post_stop_program_sends == 0
        assert self.program_sends_in_pause_batch == 0
        assert self.cleanup_sends_to_down == 0
        assert self.unbound_cleanup_sends == 0
        assert self.binding_mismatches == 0
        assert self.duplicate_req_ids == 0
        assert self.journal_not_monotonic == 0
        assert _state_value(r) in {"idle", "running", "paused", "hold", "stopping", "finished"}
        if _state_value(r) == "finished":
            assert self.done_count == 1


TestW28FaultMachine = W28FaultMachine.TestCase
