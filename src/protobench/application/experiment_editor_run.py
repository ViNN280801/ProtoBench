"""Qt-free run controller over W25 ``ProgramService`` for the experiment tab UI.

All methods run on the GUI driving thread. A callback-wrapping ``Timer`` port refreshes
run-view state after timer, transaction-drain and runner wakes without touching Qt, so
the controller is driven by fake timers in unit tests and ``QTimer`` in production.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from protobench.application.ports import Clock, SessionHandle, Timer, TimerHandle, TransactionHandle
from protobench.application.programs import ProgramService
from protobench.application.transport.session import SessionStateError
from protobench.domain.expr import Value
from protobench.domain.model.experiment import (
    ExperimentDocument,
    IfStep,
    LoopStep,
    WaitStep,
    ParallelStep,
    PromptMode,
    Step,
)
from protobench.domain.program.runner import (
    AbandonCleanupEvent,
    Action,
    CleanupVerdict,
    Done,
    HoldChoice,
    HoldDecisionEvent,
    Log,
    PauseCommand,
    Prompt,
    PromptAnswerEvent,
    ResumeCommand,
    RunEvent,
    RunnerPreflightError,
    RunOutcome,
    RunState,
    SendAt,
    StepOnceCommand,
    StopCommand,
    normalize_bindings,
)
from protobench.domain.validation import Issue, issue

if TYPE_CHECKING:
    from protobench.application.run_journal import JournaledProgramService
    from protobench.application.run_recording import RunRecordingJob

NS_PER_MS = 1_000_000


@dataclass(frozen=True, slots=True)
class PromptRequest:
    prompt_id: int
    step_id: str
    message: str
    mode: PromptMode
    variable: str
    timeout_ms: int | None
    opened_ns: int


@dataclass(frozen=True, slots=True)
class ExchangeInfo:
    role: str
    session_id: str
    command_id: str
    step_id: str
    started_ns: int
    timeout_ms: int | None
    is_cleanup: bool


class _CallbackTimer:
    """``Timer`` wrapper that notifies the controller after each fired callback."""

    def __init__(self, timer: Timer, owner: ProgramRunController) -> None:
        self._timer = timer
        self._owner = owner

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        def wrapped() -> None:
            try:
                cb()
            finally:
                self._owner.after_async()

        return self._timer.call_at(t_ns, wrapped)


def _estimate_ns(steps: tuple[Step, ...]) -> int | None:
    total = 0
    for step in steps:
        if isinstance(step, LoopStep):
            if step.duration_ms is not None:
                total += step.duration_ms * NS_PER_MS
            elif step.count is not None and step.period_ms is not None:
                total += step.count * step.period_ms * NS_PER_MS
            elif step.count is not None:
                body = _estimate_ns(step.steps)
                if body is None:
                    return None
                total += step.count * body
            else:
                return None
        elif isinstance(step, WaitStep) and step.duration_ms is not None:
            total += step.duration_ms * NS_PER_MS
        elif isinstance(step, IfStep):
            then_ns = _estimate_ns(step.then_steps)
            else_ns = _estimate_ns(step.else_steps)
            if then_ns is None or else_ns is None:
                return None
            total += max(then_ns, else_ns)
        elif isinstance(step, ParallelStep):
            branches = [_estimate_ns(b.steps) for b in step.branches]
            if any(b is None for b in branches):
                return None
            total += max((b or 0) for b in branches)
    return total


@dataclass
class _Track:
    started_ns: int = 0
    finished_ns: int | None = None
    next_journal_seq: int = 0
    current_step: str = ""
    done_steps: set[str] = field(default_factory=set[str])
    sends_by_step: dict[str, int] = field(default_factory=dict[str, int])
    loop_ancestors: dict[str, tuple[str, ...]] = field(default_factory=dict[str, tuple[str, ...]])
    loop_totals: dict[str, int | None] = field(default_factory=dict[str, int | None])
    in_flight: dict[str, ExchangeInfo] = field(default_factory=dict[str, ExchangeInfo])
    prompts: dict[int, PromptRequest] = field(default_factory=dict[int, PromptRequest])
    role_ids: set[str] = field(default_factory=set[str])
    last_role: str = ""
    cleanup_active: bool = False
    planned_ns: int | None = None
    last_log: str = ""


class ProgramRunController:
    """GUI-thread run driver and observable run-view snapshot source."""

    def __init__(
        self,
        clock: Clock,
        timer: Timer,
        *,
        on_change: Callable[[], None] | None = None,
        on_prompt: Callable[[int], None] | None = None,
        service_factory: Callable[[Clock, Timer, Callable[[Action], None]], ProgramService]
        | None = None,
    ) -> None:
        self._clock = clock
        self._on_change = on_change
        self._on_prompt = on_prompt
        self._timer = _CallbackTimer(timer, self)
        self._factory = service_factory or _default_service_factory
        self._service: ProgramService | JournaledProgramService = self._factory(
            clock, self._timer, self._on_action
        )
        self._recording: RunRecordingJob | None = None
        self._preflight_issues: tuple[Issue, ...] = ()
        self._dry_run = False
        self._track = _Track()
        self._active_handles: dict[str, SessionHandle] = {}
        self._close_requested = False
        self._warnings: list[Issue] = []
        self._warning_keys: set[tuple[str, tuple[tuple[str, str], ...]]] = set()

    def clear_result(self) -> None:
        """Detach a finished run before displaying a different program."""
        if self.state not in (RunState.IDLE, RunState.FINISHED):
            return
        if self.state is RunState.FINISHED:
            self._service = self._factory(self._clock, self._timer, self._on_action)
        self._recording = None
        self._preflight_issues = ()
        self._dry_run = False
        self._track = _Track()
        self._active_handles.clear()
        self._warnings.clear()
        self._warning_keys.clear()

    def set_callbacks(
        self,
        on_change: Callable[[], None] | None,
        on_prompt: Callable[[int], None] | None = None,
    ) -> None:
        self._on_change = on_change
        self._on_prompt = on_prompt

    @property
    def service(self) -> ProgramService | JournaledProgramService:
        return self._service

    @property
    def state(self) -> RunState:
        return self._service.state

    @property
    def outcome(self) -> RunOutcome | None:
        runner = self._service.runner
        return runner.outcome if runner is not None else None

    @property
    def done(self) -> Done | None:
        return self._service.done

    @property
    def preflight_issues(self) -> tuple[Issue, ...]:
        return self._preflight_issues

    @property
    def dry_run(self) -> bool:
        return self._dry_run

    @property
    def current_step_id(self) -> str:
        return "" if self.state is RunState.STOPPING else self._track.current_step

    @property
    def done_step_ids(self) -> frozenset[str]:
        return frozenset(self._track.done_steps)

    @property
    def in_flight(self) -> Mapping[str, ExchangeInfo]:
        return dict(self._track.in_flight)

    @property
    def prompts(self) -> tuple[PromptRequest, ...]:
        return tuple(self._track.prompts.values())

    @property
    def variables(self) -> Mapping[str, Value]:
        runner = self._service.runner
        return dict(runner.variables) if runner is not None else {}

    @property
    def warnings(self) -> tuple[Issue, ...]:
        return tuple(self._warnings)

    @property
    def last_error(self) -> Issue | None:
        runner = self._service.runner
        return runner.last_error if runner is not None else None

    @property
    def verdicts(self) -> Mapping[str, CleanupVerdict]:
        runner = self._service.runner
        return dict(runner.verdicts) if runner is not None else {}

    @property
    def unconfirmed(self) -> Mapping[str, tuple[str, ...]]:
        runner = self._service.runner
        return dict(runner.unconfirmed) if runner is not None else {}

    @property
    def held_role_id(self) -> str:
        runner = self._service.runner
        return runner.held_role_id if runner is not None else ""

    @property
    def held_step_id(self) -> str:
        runner = self._service.runner
        return runner.held_step_id if runner is not None else ""

    @property
    def hold_deadline_ns(self) -> int | None:
        runner = self._service.runner
        return runner.hold_deadline_ns if runner is not None else None

    @property
    def disconnected_sessions(self) -> frozenset[str]:
        runner = self._service.runner
        return runner.disconnected_sessions if runner is not None else frozenset()

    @property
    def stop_pending(self) -> bool:
        runner = self._service.runner
        return runner.stop_pending if runner is not None else False

    @property
    def cleanup_stage_info(self) -> tuple[int, int]:
        runner = self._service.runner
        return runner.cleanup_stage_info if runner is not None else (0, 0)

    @property
    def bindings(self) -> dict[str, str]:
        runner = self._service.runner
        return dict(runner.bindings) if runner is not None else {}

    @property
    def last_rebind_issues(self) -> tuple[Issue, ...]:
        return tuple(self._service.last_rebind_issues)

    @property
    def elapsed_ns(self) -> int:
        if not self._track.started_ns:
            return 0
        end = (
            self._track.finished_ns
            if self._track.finished_ns is not None
            else self._clock.monotonic_ns()
        )
        return max(0, end - self._track.started_ns)

    @property
    def remaining_ns(self) -> int | None:
        if self._track.planned_ns is None:
            return None
        return max(0, self._track.planned_ns - self.elapsed_ns)

    def loop_iterations(self, loop_step_id: str) -> tuple[int, int | None]:
        count = 0
        for step_id, loops in self._track.loop_ancestors.items():
            if loop_step_id in loops:
                count += self._track.sends_by_step.get(step_id, 0)
        total = self._track.loop_totals.get(loop_step_id)
        return (min(count, total) if total is not None else count, total)

    def sends_for(self, step_id: str) -> int:
        return self._track.sends_by_step.get(step_id, 0)

    def start(
        self,
        document: ExperimentDocument,
        bindings: Mapping[str, str],
        handles: Mapping[str, SessionHandle],
        *,
        dry_run: bool = False,
        recording: RunRecordingJob | None = None,
    ) -> bool:
        if (
            self._service.state not in (RunState.IDLE, RunState.FINISHED)
            or not handles
            or (dry_run and recording is not None)
        ):
            if recording is not None and recording is not self._recording:
                recording.cancel()
            return False
        if not self._select_service(document, bindings, handles, recording):
            return False
        self._close_requested = False
        self._warnings = []
        self._warning_keys = set()
        bmap = normalize_bindings(dict(bindings))
        self._track = self._new_track(document)
        try:
            self._service.start(document, bmap, dict(handles))
        except RunnerPreflightError as exc:
            self._preflight_issues = tuple(exc.issues)
        except SessionStateError as exc:
            self._preflight_issues = (issue(exc.message_key or "channel.error.session_busy"),)
        except Exception:
            if recording is not None:
                recording.cancel()
            raise
        else:
            self._preflight_issues = (
                tuple(self._service.preflight_issues) if self._service.runner is None else ()
            )
        if self._preflight_issues:
            if recording is not None:
                recording.reject()
            self._track = _Track()
            self._notify()
            return False
        self._active_handles = dict(handles)
        self._preflight_issues = ()
        self._dry_run = dry_run
        self.after_async()
        return True

    def _new_track(self, document: ExperimentDocument) -> _Track:
        totals: dict[str, int | None] = {}
        leaf_ancestors: dict[str, tuple[str, ...]] = {}
        all_stack: list[tuple[Step, tuple[str, ...]]] = [
            (s, ()) for s in reversed(document.program)
        ]
        while all_stack:
            step, anc = all_stack.pop()
            leaf_ancestors[step.id] = anc
            child_anc = anc + (step.id,) if isinstance(step, LoopStep) else anc
            if isinstance(step, LoopStep):
                totals[step.id] = step.count
                all_stack.extend((c, child_anc) for c in reversed(step.steps))
            elif isinstance(step, IfStep):
                all_stack.extend((c, child_anc) for c in reversed(step.then_steps))
                all_stack.extend((c, child_anc) for c in reversed(step.else_steps))
            elif isinstance(step, ParallelStep):
                for branch in step.branches:
                    all_stack.extend((c, child_anc) for c in reversed(branch.steps))
        return _Track(
            started_ns=self._clock.monotonic_ns(),
            loop_ancestors=leaf_ancestors,
            loop_totals=totals,
            role_ids={r.id for r in document.roles},
            planned_ns=_estimate_ns(document.program),
        )

    def _select_service(
        self,
        document: ExperimentDocument,
        bindings: Mapping[str, str],
        handles: Mapping[str, SessionHandle],
        recording: RunRecordingJob | None,
    ) -> bool:
        if recording is not None:
            adapter = recording.attach(document, bindings, handles, self._timer, self._on_action)
            if adapter is None:
                self._preflight_issues = (recording.problem or issue("programs.recording.stale"),)
                return False
            self._service = adapter
        elif self._recording is not None:
            self._service = self._factory(self._clock, self._timer, self._on_action)
        self._recording = recording
        return True

    def pause(self) -> bool:
        if self.state is not RunState.RUNNING:
            return False
        return self._send_event(PauseCommand(self._clock.monotonic_ns()))

    def resume(self) -> bool:
        if self.state is not RunState.PAUSED:
            return False
        return self._send_event(ResumeCommand(self._clock.monotonic_ns()))

    def step_once(self) -> bool:
        if self.state is not RunState.PAUSED:
            return False
        return self._send_event(StepOnceCommand(self._clock.monotonic_ns()))

    def stop(self, emergency: bool = False) -> bool:
        if self.state not in (RunState.RUNNING, RunState.PAUSED, RunState.HOLD):
            return False
        return self._send_event(StopCommand(self._clock.monotonic_ns(), emergency=emergency))

    def rebind_role(
        self,
        role_id: str,
        session_id: str,
        handle: SessionHandle | None = None,
        *,
        retry: bool = False,
    ) -> bool:
        target = handle or self._handle_for_session(session_id)
        if target is None:
            return False
        ok, _issues = self._service.rebind_role(role_id, session_id, target, retry=retry)
        if ok:
            self._active_handles[session_id] = target
        self.after_async()
        return ok

    def _handle_for_session(self, session_id: str) -> SessionHandle | None:
        direct = self._active_handles.get(session_id)
        if direct is not None:
            return direct
        for h in self._active_handles.values():
            if h.session_id == session_id:
                return h
        return None

    def reconnect_role(self, role_id: str = "") -> bool:
        runner = self._service.runner
        role = role_id or self.held_role_id
        if not role and runner is not None:
            for sid in sorted(self.disconnected_sessions):
                for rid, bsid in runner.bindings.items():
                    if bsid == sid:
                        role = rid
                        break
                if role:
                    break
        if not role:
            return False
        ok = self._service.reconnect_session_for_role(role)
        self.after_async()
        return ok

    def abandon_cleanup(self) -> bool:
        if self.state is not RunState.STOPPING:
            return False
        return self._send_event(AbandonCleanupEvent(self._clock.monotonic_ns()))

    def can_send_manual(self, role_id: str) -> bool:
        return self._service.can_send_manual(role_id)

    def send_manual(
        self,
        role_id: str,
        command_id: str,
        params: Mapping[str, Value] | None = None,
        *,
        timeout_ms: int | None = None,
        expect_response: bool = True,
    ) -> TransactionHandle:
        return self._service.send_manual(
            role_id,
            command_id,
            params,
            timeout_ms=timeout_ms,
            expect_response=expect_response,
        )

    def hold_decision(self, choice: HoldChoice) -> bool:
        if self.state is not RunState.HOLD:
            return False
        return self._send_event(HoldDecisionEvent(choice, self._clock.monotonic_ns()))

    def answer_prompt(self, prompt_id: int, value: Value) -> bool:
        if prompt_id not in self._track.prompts or self.state in (RunState.IDLE, RunState.FINISHED):
            return False
        ok = self._send_event(PromptAnswerEvent(prompt_id, value, self._clock.monotonic_ns()))
        if ok:
            self._track.prompts.pop(prompt_id, None)
            self._notify()
        return ok

    def refresh(self) -> None:
        self._sync_journal()
        self._notify()

    @property
    def active_handles(self) -> tuple[SessionHandle, ...]:
        return tuple(self._active_handles.values())

    def update_pending_params(self, document: ExperimentDocument) -> bool:
        if self._service.state is not RunState.PAUSED:
            return False
        ok = self._service.update_pending_params(document)
        self._preflight_issues = tuple(self._service.preflight_issues)
        self.after_async()
        return ok

    def close(self) -> None:
        if self._close_requested:
            return
        self._close_requested = True
        self._service.close()
        self.after_async()

    def force_release_handles(self) -> None:
        if self._recording is not None:
            self._recording.cancel()
        handles = list(self._active_handles.values())
        self._active_handles.clear()
        for handle in handles:
            handle.release()
        self.after_async()

    def role_state(self, role_id: str) -> str:
        if self._track.role_ids and role_id not in self._track.role_ids:
            return "unbound"
        state = self.state
        if state is RunState.FINISHED:
            verdict = self.verdicts.get(role_id)
            if verdict is CleanupVerdict.DONE:
                return "safe"
            if verdict is CleanupVerdict.NOT_NEEDED:
                return "ready"
            return "unsafe"
        if state is RunState.STOPPING or self._track.cleanup_active:
            return "cleanup"
        if state is RunState.HOLD:
            return "fault" if self._track.last_role in ("", role_id) else "waiting"
        if role_id in self._track.in_flight:
            return "busy"
        if state in (RunState.PAUSED, RunState.RUNNING):
            return "waiting"
        return "ready"

    def _send_event(self, event: RunEvent) -> bool:
        self._service.on_event(event)
        self.after_async()
        return True

    def after_async(self) -> None:
        if self._service.done is not None:
            self._track.finished_ns = self._service.done.at_ns
        self._sync_journal()
        self._notify()

    def _sync_journal(self) -> None:
        runner = self._service.runner
        if runner is None:
            return
        entries = runner.journal
        # Frame compaction can shorten the journal between refreshes, even before Done.
        seen = bisect_left(entries, self._track.next_journal_seq, key=lambda item: item.seq)
        for entry in entries[seen:]:
            self._apply_journal(entry.kind, entry.step_id, entry.role, entry.detail)
            self._track.next_journal_seq = entry.seq + 1

    def _apply_journal(self, kind: str, step_id: str, role: str, detail: str) -> None:
        track = self._track
        if kind in ("send", "step", "prompt", "set", "record") and step_id:
            if track.current_step and track.current_step != step_id:
                track.done_steps.add(track.current_step)
            track.current_step = step_id
            track.done_steps.discard(step_id)
            if kind == "step" and detail == "prompt_timeout_continue":
                self._drop_prompts_for_step(step_id)
        elif kind == "answer":
            self._drop_prompts_for_step(step_id)
        elif kind == "tx" and role in track.in_flight:
            if track.in_flight[role].step_id == step_id:
                del track.in_flight[role]
        elif kind == "state" and detail in ("hold", "stopping"):
            if track.last_role in track.in_flight:
                del track.in_flight[track.last_role]
        elif kind == "log":
            track.last_log = detail
            if detail == "program.warning.step_skipped" and step_id == track.current_step:
                track.current_step = ""
        elif kind == "done":
            self._finish_progress(detail)

    def _finish_progress(self, outcome: str) -> None:
        track = self._track
        if track.current_step and outcome == RunOutcome.COMPLETED.value:
            track.done_steps.add(track.current_step)
        track.current_step = ""
        track.prompts.clear()
        track.in_flight.clear()
        track.cleanup_active = False

    def _drop_prompts_for_step(self, step_id: str) -> None:
        stale = [pid for pid, req in self._track.prompts.items() if req.step_id == step_id]
        for pid in stale:
            del self._track.prompts[pid]

    def _on_action(self, action: Action) -> None:
        track = self._track
        now = self._clock.monotonic_ns()
        if isinstance(action, SendAt):
            track.in_flight[action.role] = ExchangeInfo(
                role=action.role,
                session_id=action.session_id,
                command_id=action.command_id,
                step_id=action.step_id,
                started_ns=now,
                timeout_ms=action.timeout_ms,
                is_cleanup=action.is_cleanup,
            )
            track.last_role = action.role
            if action.is_cleanup:
                track.cleanup_active = True
            else:
                track.sends_by_step[action.step_id] = track.sends_by_step.get(action.step_id, 0) + 1
        elif isinstance(action, Prompt):
            track.prompts[action.prompt_id] = PromptRequest(
                prompt_id=action.prompt_id,
                step_id=action.step_id,
                message=action.message,
                mode=action.mode,
                variable=action.variable,
                timeout_ms=action.timeout_ms,
                opened_ns=now,
            )
            if self._on_prompt is not None:
                self._on_prompt(action.prompt_id)
        elif isinstance(action, Log):
            iss = action.issue
            if iss is not None and iss.code.startswith("program.warning."):
                wkey = (iss.code, tuple(iss.args))
                if wkey not in self._warning_keys:
                    self._warning_keys.add(wkey)
                    self._warnings.append(iss)
        elif isinstance(action, Done):
            track.prompts.clear()
            track.in_flight.clear()
            track.cleanup_active = False
            track.finished_ns = action.at_ns

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()


def _default_service_factory(
    clock: Clock, timer: Timer, listener: Callable[[Action], None]
) -> ProgramService:
    return ProgramService(clock, timer, listener=listener)
