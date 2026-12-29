"""Pure experiment/program coordinator state machine (AD 7.2, AD 7.4, ES 4.7, E8).

Qt-free and stdlib/domain-only: never sleeps, never reads a wall or process clock, never
touches session handles or Qt. Time enters only through ``now`` at ``start`` and ``at_ns``
on input events (integer nanoseconds on one monotonic process clock, D1: the ``Clock``
port's ``perf_counter_ns``). ``time_scale`` never alters virtual clock arithmetic: dry
run ``time_scale`` changes simulated wall pacing only, so the semantic journal (run-time
ns + semantic entries, no wall times) is identical across scales (A69, E31, ES T11).

Input shape (adaptation of AD 7.2 ``start(program, snapshots_by_session, now)`` to W24):
- ``program``: typed :class:`ExperimentDocument` from
  ``protobench.domain.model.experiment`` (``doc.program`` root steps, ``doc.roles``
  cleanup blocks, ``doc.variables`` declarations, ``doc.fault_policy``).
- ``snapshots_by_session``: mapping ``session_id -> ProtocolPin`` pinned once at start
  (``ProtocolPin(version, digest, default_timeout_ms)`` carries D7/A44 snapshot metadata
  and the E13 protocol default timeout). Callers with ``SessionHandle`` objects build
  pins via ``pin_from_snapshot(handle.protocol())``; ``ProgramService`` does this.
- ``now``: initial run-clock reading in ns.
- ``bindings``: ``role_id -> session_id`` mapping or iterable of ``RoleBinding`` (E3:
  steps never store session ids; ``SendSpec.role`` is resolved through this mapping).
  Module-level ``start(program, snapshots_by_session, now, ...)`` and classmethod
  ``ProgramRunner.start(...)`` are equivalent entry points.

W25 step scope and wave boundary (wave table rows W25 vs W27/W28):
- Supported: ``send`` (params + params_expr, override tree, await response/none,
  timeout via ``resolve_timeout_ms`` E13, bounded retries), ``wait`` (duration and/or
  until with timeout), ``loop`` (count/duration/until, period_ms drift-free grid A43/E17
  with ``on_overrun`` SKIP/SHIFT/STOP, optional index variable), ``if``, ``set`` (typed
  ``VariableType`` check), ``log``, plus ``record`` (emits ``Record`` marker action;
  W29 owns recording storage) and ``prompt`` (emits ``Prompt`` action; timeout continue /
  hold / stop per ES 8.4). ``enabled=False`` steps are skipped.
- W27 scope: ``ParallelStep`` (structured ``join: all / any``, branch cancellation and
  sibling drain without new sends, common first-send ``at_ns`` lead, journalled skew and
  ``max_skew_ms`` policy, nested branches down to E32 depth), ``SettleStep`` (``within`` /
  ``stable`` windows with ES 4.4 coverage rules, optional ``sample`` exchange period,
  band-restart and post-pause window restart per E26, mandatory timeout and step policy),
  ``WaitFrameStep`` (spontaneous frame matching via ``FrameEvent`` per D15), monitors
  (drift-free ``PeriodGrid`` polls until cleanup start, ``during_pause``, ``max_misses``
  role fault) and guards (W21 ``expr`` conditions evaluated on input change with
  ``pause`` / ``stop`` / ``emergency_stop`` actions and monitor staleness faults).
- W28 scope: ``SessionStateEvent`` (role disconnect/reconnect state from session events:
  ``reconnecting``/``failed``/``stuck``/``closed`` enter Hold or Stop per
  ``FaultPolicy.on_disconnect``; auto-reconnect is given ``reconnect_wait_ms`` budget
  tracked in ``reconnect_deadlines_ns`` and logged once on expiry via
  ``program.hold.reconnect_expired`` while ``hold_timeout_ms`` bounds the total Hold;
  when session opens again in Hold ``program.hold.reconnected`` offers retry and
  ``HoldChoice.RETRY`` remains the operator decision). ``RebindRoleEvent`` (E23, Hold
  only, compatibility-gated by caller and ``compatible`` flag): switches role
  binding and pin and role monitor sessions, journals ``rebind`` with
  ``old->new`` session ids and emits ``Log`` issue ``program.hold.rebound`` naming
  both sessions; refusal stays in Hold and logs ``program.hold.rebind_refused``.
  ``TxDoneEvent.error == "disconnected"`` (D16) never auto-retries the failed
  in-flight transaction and routes to ``on_disconnect`` policy. Re-entering Hold
  while already in Hold preserves original held step and hold deadline.

Action protocol (``next_actions()`` returns and clears newly queued actions):
- ``SendAt``: ``request_id`` correlates ``TxDoneEvent.request_id``; ``session_id``,
  ``role``, ``command_id``, evaluated ``params``, ``at_ns`` (grid tick instant when on
  grid or non-past ``now_ns`` after a late SKIP wake for the first send of a period
  tick, else current run clock; ``None`` on retries), per-attempt worker
  ``timeout_ms`` (derived from E13 total budget and remaining attempts), ``expect_response``,
  ``step_id``, pinned ``snapshot_digest``/``snapshot_version``, ``is_cleanup``.
- ``WaitUntil(at_ns)``: hint to wake the runner at monotonic ``at_ns``; runner is
  recomputed from event timestamps, so stale/extra ``TimerEvent`` wakes are harmless.
- ``Prompt(prompt_id, step_id, message, mode, variable, timeout_ms)``: answer via
  ``PromptAnswerEvent(prompt_id, value, at_ns)``.
- ``Log(message, at_ns, step_id, issue)``: journal/log line; ``issue`` carries a
  ``program.*`` catalogue key and placeholders for user-visible faults/warnings.
- ``Record(series, values, at_ns, step_id)``: row sampling marker for a series sink
  (W29 recorder boundary). Values are evaluated series expressions or latest source
  values (``None`` if not yet observed).
- ``Cancel(session_id, request_id=None)``: cancel one run transaction (``request_id``
  set) or all pending run transactions on a session (``None``; sent once before cleanup
  per ES 8.3 / D4).
- ``ReconnectSession(session_id, role)``: one cleanup reconnect attempt for a
  disconnected role's session within its cleanup block deadline (ES 8.3); while the
  session remains disconnected cleanup emits no ``SendAt`` for it and a block whose
  reconnect does not succeed by its deadline (or on failed reconnect attempt) is
  reported ``CleanupVerdict.NOT_REACHABLE``.
- ``Done(outcome, at_ns, verdicts, error)``: terminal action emitted once; ``outcome``
  is ``completed`` / ``stopped`` / ``failed`` (ES 7) and ``verdicts`` maps role id to
  ``done`` / ``failed`` / ``not reachable`` / ``not needed`` cleanup verdicts. After
  ``Done`` the runner ignores all events and never emits another action.

Events (``on_event(event)``):
- ``TimerEvent(at_ns)``, ``TxDoneEvent(request_id, status, at_ns, values, error)``
  (``status`` is ``TxOutcome``), ``ValueEvent(values, at_ns)`` (updates last decoded /
  series scope values and re-evaluates waiting conditions without sleeping).
- Operator commands: ``PauseCommand`` (freezes program timers and period launches;
  in-flight sends finish), ``ResumeCommand`` (shifts frozen deadlines by pause
  duration, re-anchors loop grids at resume per A46 with no catch-up burst),
  ``StopCommand(emergency=False)`` (graceful stop lets active send finish within its
  step deadline and cancels waits/prompts; ``emergency=True`` cancels at once; both run
  cleanup; E25: second Stop during program phase escalates to immediate cancel and
  NEVER abandons cleanup), ``AbandonCleanupEvent`` (explicit confirmed abandon per
  ES 8.2 / E25; marks unfinished blocks failed and finishes immediately),
  ``StepOnceCommand`` (only while paused: runs exactly one next leaf step, including
  compound loop/if traversal to that leaf, then stops at the next step boundary still
  paused), ``HoldCommand`` (manual operator hold), ``HoldDecisionEvent(choice)`` in Hold
  (``RETRY`` re-runs failed leaf step or resumes, ``SKIP`` advances past failed step,
  ``STOP`` stops with cleanup), ``PromptAnswerEvent``, ``SessionStateEvent`` and
  ``RebindRoleEvent``.

Pause/single-step/Hold/error/cleanup semantics:
- Hold (ES 8.1): no new program steps start; active healthy in-flight exchange (when
  Hold came from outside or a sibling later wave) is not destroyed by Hold itself;
  hold timeout (``FaultPolicy.hold_timeout_ms`` with ``on_hold_timeout`` STOP) stops
  with cleanup. ``on_error: inherit`` uses ``fault_policy.on_step_error`` (default hold);
  ``retry`` uses ``SendSpec.retries`` bounded extra attempts then inherits fault policy;
  ``skip`` logs ``program.warning.step_skipped`` issue and continues next step (never
  silently); ``hold`` enters Hold; ``stop`` stops with cleanup (outcome ``failed``).
  Expression/variable failures follow the same policy (with 0 send retries for
  non-exchange errors). Programmed step timeout budget is total from step start (ES 4.3,
  D3: ``timeout_ms`` bounds the whole send step including retries; worker enforces its
  per-attempt budget via ``SendAt.timeout_ms``).
- Cleanup (A45, E24, E25, ES 8.3): runs on normal completion, stop/emergency stop and
  error/fault stop when at least one program command was sent and roles have blocks
  (roles without blocks or runs that sent nothing get verdict ``not needed``). Blocks
  run by ascending ``stage``; blocks within a stage run concurrently (independent
  per-block cursors/deadlines), each bounded by its own ``deadline_ms`` from stage start.
  One role's hung cleanup never blocks another role's block or the next stage; block
  deadlines across a stage give total bound ``sum(max stage deadlines)`` (ES 8.3).
  Before cleanup, pending transactions on bound sessions are cancelled (``Cancel``
  action). Unbound cleanup roles get ``not reachable`` without running. Cleanup steps
  are preflight-restricted to Send / fixed-duration Wait / Log. Step outcome on program
  failure is ``failed`` (fault) or ``stopped`` (operator); normal completion is
  ``completed`` with per-role cleanup verdicts.

Additional scope/timeout rules (ES 4.1, ES 4.3, ES 5.2, ES 8.3, D3):
- ``LoopStep.index`` is the sequential 0-based iteration ordinal (0..n-1) on both
  period and non-period loops (independent of skipped grid ticks) and is lexically
  scoped: removed on loop exit or restored to any prior value from an outer loop.
  Preflight refuses an ``index`` name colliding with a declared ``Variable`` id.
- Step timeout resolved via E13 is the total step budget from step start (ES 4.3),
  never reset on retry; worker ``SendAt.timeout_ms`` is a per-attempt budget (D3)
  derived as ``max(1, remaining_budget_ms // remaining_attempts)``. Deadline
  comparison uses the monotonic run clock ``now`` and ``now >= deadline_ns`` (deadline
  wins ties on both timer and ``TxDoneEvent`` paths): a late ``TxDoneEvent`` (even
  ``ANSWERED``) or timer deadline at/past budget routes timeout policy without
  emitting an expired retry ``SendAt``. Coordinator owns retries (worker retries=0
  via ``ChannelSessionHandle``) so physical attempts never exceed ``1 + retries``.
- Cleanup ``params_expr`` static rule is literal ES 8.3 definedness: expressions
  parse via W21 and reference only constants and variables declared with an initial
  value (so never undefined at a fault). At runtime cleanup evaluates against live
  variable values; ``SendSpec.role`` must be empty or equal to the block role id and
  emitted cleanup ``SendAt.role`` is always bound to the block role.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from enum import Enum, StrEnum
from types import MappingProxyType
from typing import Any, TypeAlias, cast

from protobench.domain.expr import (
    CONSTANTS,
    DEFAULT_LIMITS,
    Budget,
    Code,
    Environment,
    ExprError,
    Expression,
    FixedClock,
    Mode,
    Value,
    evaluate,
    parse,
)
from protobench.domain.expr.nodes import Name, children
from protobench.domain.model.experiment import (
    AwaitMode,
    Branch,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    Guard,
    GuardAction,
    IfStep,
    JoinMode,
    LogStep,
    LoopStep,
    Monitor,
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
    SetStep,
    SettleMode,
    SettleStep,
    Step,
    Variable,
    VariableType,
    WaitFrameStep,
    WaitStep,
    iter_steps,
    resolve_timeout_ms,
)
from protobench.domain.model.protocol import Protocol as ProtocolSpec
from protobench.domain.program.monitor import (
    guard_severity,
    sample_outside_band,
    settle_window_satisfied,
)
from protobench.domain.program.schedule import (
    MAX_DEPTH,
    MAX_ROLES,
    MAX_STEPS,
    MIN_PERIOD_MS,
    NS_PER_MS,
    GridPlanKind,
    PeriodGrid,
)
from protobench.domain.validation import Issue, issue
from protobench.domain.sample_block import SampleWindow


class RunState(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    HOLD = "hold"
    STOPPING = "stopping"
    FINISHED = "finished"


class RunOutcome(StrEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"
    FAILED = "failed"


class CleanupVerdict(StrEnum):
    DONE = "done"
    FAILED = "failed"
    NOT_REACHABLE = "not reachable"
    NOT_NEEDED = "not needed"


DEFAULT_PARALLEL_LEAD_MS = 10
MIN_PARALLEL_BRANCHES = 2
MAX_PARALLEL_BRANCHES = 32
MAX_SERIES_POINTS = 8192
MAX_FRAME_JOURNAL_ENTRIES = 12288
FRAME_JOURNAL_COMPACT_SLACK = 1024


class TxOutcome(StrEnum):
    ANSWERED = "answered"
    TIMEOUT = "timeout"
    ERROR = "error"
    CANCELLED = "cancelled"


class HoldChoice(StrEnum):
    RETRY = "retry"
    SKIP = "skip"
    STOP = "stop"


# --- Snapshot pin (A44, D7) -------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProtocolPin:
    """Pinned protocol snapshot metadata for one session at run start (A44)."""

    version: int = 0
    digest: str = ""
    default_timeout_ms: int | None = None


def _protocol_digest(protocol: ProtocolSpec) -> str:
    def _default(obj: object) -> object:
        if isinstance(obj, Enum):
            return obj.value
        if isinstance(obj, (bytes, bytearray)):
            return bytes(obj).hex()
        if is_dataclass(obj) and not isinstance(obj, type):
            return asdict(cast("Any", obj))
        raise TypeError(f"unsupported protocol field type: {type(obj).__name__}")

    raw = json.dumps(
        protocol, default=_default, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def pin_from_snapshot(
    snapshot: object,
    default_timeout_ms: int | None = None,
) -> ProtocolPin:
    """Build a ``ProtocolPin`` from a pin, real ``Protocol`` or metadata object.

    Real ``Protocol`` objects yield format version, SHA-256 of canonical JSON tree
    and ``settings.timing.response_timeout_ms`` (``None`` when no default is set,
    preserving E13 ``missing_timeout`` refusal). ``ProtocolPin`` passes through.
    """
    if isinstance(snapshot, ProtocolPin):
        return snapshot
    nested = getattr(snapshot, "protocol", None)
    proto = nested if isinstance(nested, ProtocolSpec) else snapshot
    if isinstance(proto, ProtocolSpec):
        raw_dt = proto.settings.timing.response_timeout_ms
        dt = (
            raw_dt
            if isinstance(raw_dt, int) and not isinstance(raw_dt, bool) and raw_dt > 0
            else default_timeout_ms
        )
        raw_v = getattr(snapshot, "format_version", None)
        if not (isinstance(raw_v, int) and not isinstance(raw_v, bool)):
            from protobench.domain.formats.descriptors import VERSION as fmt_version

            raw_v = fmt_version
        raw_d = getattr(snapshot, "digest", None)
        digest = raw_d if isinstance(raw_d, str) and raw_d else _protocol_digest(proto)
        return ProtocolPin(version=int(raw_v), digest=digest, default_timeout_ms=dt)
    raw_v = getattr(snapshot, "version", 0)
    version = raw_v if isinstance(raw_v, int) and not isinstance(raw_v, bool) else 0
    raw_d = getattr(snapshot, "digest", "")
    digest = raw_d if isinstance(raw_d, str) else ""
    raw_t = getattr(snapshot, "default_timeout_ms", None)
    dt = raw_t if raw_t is not None else default_timeout_ms
    if dt is not None and (not isinstance(dt, int) or isinstance(dt, bool) or dt <= 0):
        dt = None
    return ProtocolPin(version=version, digest=digest, default_timeout_ms=dt)


# --- Actions (AD 7.2) -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SendAt:
    request_id: int
    session_id: str
    role: str
    command_id: str
    params: Mapping[str, Value]
    at_ns: int | None
    timeout_ms: int | None
    expect_response: bool
    override: Mapping[str, object]
    step_id: str
    snapshot_digest: str = ""
    snapshot_version: int = 0
    is_cleanup: bool = False
    is_monitor: bool = False


@dataclass(frozen=True, slots=True)
class WaitUntil:
    at_ns: int


@dataclass(frozen=True, slots=True)
class Prompt:
    prompt_id: int
    step_id: str
    message: str
    mode: PromptMode
    variable: str
    timeout_ms: int | None


@dataclass(frozen=True, slots=True)
class Log:
    message: str
    at_ns: int
    step_id: str = ""
    issue: Issue | None = None


@dataclass(frozen=True, slots=True)
class Record:
    series: tuple[str, ...]
    values: Mapping[str, Value | None]
    at_ns: int
    step_id: str


@dataclass(frozen=True, slots=True)
class Cancel:
    session_id: str
    request_id: int | None = None


@dataclass(frozen=True, slots=True)
class ReconnectSession:
    session_id: str
    role: str = ""


@dataclass(frozen=True, slots=True)
class Done:
    outcome: RunOutcome
    at_ns: int
    verdicts: Mapping[str, CleanupVerdict]
    error: Issue | None = None


Action: TypeAlias = SendAt | WaitUntil | Prompt | Log | Record | Cancel | ReconnectSession | Done


# --- Events -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TimerEvent:
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class TxDoneEvent:
    request_id: int
    status: TxOutcome
    at_ns: int = 0
    values: Mapping[str, Value] = field(default_factory=dict[str, Value])
    error: str = ""
    sent_at_ns: int | None = None
    received_at_ns: int | None = None


@dataclass(frozen=True, slots=True)
class ValueEvent:
    values: Mapping[str, Value]
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class FrameEvent:
    """Spontaneous / unsolicited decoded frame (D15 ``Unsolicited``) for ``wait_frame``."""

    session_id: str
    command: str
    values: Mapping[str, Value] = field(default_factory=dict[str, Value])
    at_ns: int = 0
    role: str = ""


@dataclass(frozen=True, slots=True)
class PauseCommand:
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class ResumeCommand:
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class StopCommand:
    at_ns: int = 0
    emergency: bool = False


@dataclass(frozen=True, slots=True)
class StepOnceCommand:
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class HoldCommand:
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class HoldDecisionEvent:
    choice: HoldChoice
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class PromptAnswerEvent:
    prompt_id: int
    value: Value
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class AbandonCleanupEvent:
    at_ns: int = 0


@dataclass(frozen=True, slots=True)
class SessionStateEvent:
    session_id: str
    state: str
    at_ns: int = 0
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RebindRoleEvent:
    role_id: str
    session_id: str
    at_ns: int = 0
    pin: ProtocolPin = field(default_factory=ProtocolPin)
    compatible: bool = True
    reason: str = ""


RunEvent: TypeAlias = (
    TimerEvent
    | TxDoneEvent
    | ValueEvent
    | FrameEvent
    | PauseCommand
    | ResumeCommand
    | StopCommand
    | StepOnceCommand
    | HoldCommand
    | HoldDecisionEvent
    | PromptAnswerEvent
    | AbandonCleanupEvent
    | SessionStateEvent
    | RebindRoleEvent
)


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """Semantic journal line: virtual run time + content, never wall time (T11)."""

    seq: int
    run_ns: int
    kind: str
    step_id: str = ""
    role: str = ""
    detail: str = ""


class RunnerPreflightError(ValueError):
    """Typed refusal raised by ``start`` when :func:`preflight` finds errors."""

    def __init__(self, issues: Iterable[Issue]) -> None:
        self.issues = tuple(issues)
        super().__init__(", ".join(i.code for i in self.issues))


def _failure_step_arg(failure: Issue) -> str:
    for key, value in failure.args:
        if key == "step":
            return value
    return failure.code


class _ExprFailure(Exception):
    def __init__(self, failure: Issue) -> None:
        self.issue = failure
        super().__init__(failure.code)


# --- Preflight --------------------------------------------------------------


def normalize_bindings(
    bindings: Mapping[str, str] | Iterable[RoleBinding] | None,
) -> dict[str, str]:
    """Normalize a role->session mapping or ``RoleBinding`` iterable to a dict."""
    out: dict[str, str] = {}
    if bindings is None:
        return out
    if isinstance(bindings, Mapping):
        out.update(cast("Mapping[str, str]", bindings))
        return out
    for item in bindings:
        out[item.role_id] = item.session_id
    return out


def _as_bindings(
    bindings: Mapping[str, str] | Iterable[RoleBinding] | None,
) -> dict[str, str]:
    return normalize_bindings(bindings)


_SUPPORTED_CLEANUP = (SendStep, WaitStep, LogStep)
_SUPPORTED_CORE = (
    SendStep,
    WaitStep,
    LoopStep,
    IfStep,
    SetStep,
    LogStep,
    RecordStep,
    PromptStep,
    ParallelStep,
    SettleStep,
    WaitFrameStep,
)
_DAY_MS = 31_622_400_000


def _session_for(role_id: str, bmap: Mapping[str, str]) -> str | None:
    return bmap.get(role_id)


def _pin_for_session(session_id: str | None, pins: Mapping[str, ProtocolPin]) -> ProtocolPin:
    if session_id is not None and session_id in pins:
        return pins[session_id]
    return ProtocolPin()


def _first_step_role(step: Step | None) -> str:
    if step is None:
        return ""
    for node in iter_steps((step,)):
        if isinstance(node, SendStep) and node.send.role:
            return node.send.role
        if isinstance(node, SettleStep) and isinstance(node.sample, SendSpec):
            return node.sample.role
        if isinstance(node, WaitFrameStep) and node.target()[0]:
            return node.target()[0]
    return ""


def _step_label(step: object) -> str:
    raw_id = getattr(step, "id", "")
    if isinstance(raw_id, str) and raw_id:
        return raw_id
    kind = getattr(step, "kind", "step")
    return str(getattr(kind, "value", kind))


def _check_w27_timeout_rules(
    step: Step,
    label: str,
    bmap: Mapping[str, str],
    pins: Mapping[str, ProtocolPin],
    default_timeout: int | None,
    document: ExperimentDocument | None,
) -> list[Issue]:
    if isinstance(step, ParallelStep):
        if type(step.timeout_ms) is not int or step.timeout_ms <= 0:
            return [issue("program.error.missing_timeout", step=label)]
        return []
    if isinstance(step, SettleStep):
        sample_role = step.sample.role if isinstance(step.sample, SendSpec) else ""
        s_role_obj = document.role(sample_role) if (document is not None and sample_role) else None
        pin_dt = (
            _pin_for_session(bmap.get(sample_role), pins).default_timeout_ms
            if sample_role
            else default_timeout
        )
        t_set = resolve_timeout_ms(step.timeout_ms, s_role_obj, pin_dt)
        if t_set is None or t_set <= 0:
            return [issue("program.error.missing_timeout", step=label)]
        return []
    if isinstance(step, WaitFrameStep):
        send_wf = step.send if isinstance(step.send, SendSpec) else None
        eff = (
            step.timeout_ms
            if step.timeout_ms is not None
            else (send_wf.timeout_ms if send_wf is not None else None)
        )
        if type(eff) is not int or eff <= 0:
            return [issue("program.error.missing_timeout", step=label)]
    return []


def _check_timeout_rules(
    step: Step,
    bmap: Mapping[str, str],
    pins: Mapping[str, ProtocolPin],
    role_obj: Role | None,
    default_timeout: int | None,
    document: ExperimentDocument | None = None,
) -> list[Issue]:
    out: list[Issue] = []
    label = _step_label(step)
    if isinstance(step, SendStep) and step.send.role in bmap:
        pin = _pin_for_session(bmap[step.send.role], pins)
        if step.send.await_mode is not AwaitMode.NONE:
            t = resolve_timeout_ms(step.send.timeout_ms, role_obj, pin.default_timeout_ms)
            if t is None:
                out.append(issue("program.error.missing_timeout", step=label))
    if isinstance(step, WaitStep):
        t = resolve_timeout_ms(step.timeout_ms, None, default_timeout)
        if step.duration_ms is None and not step.until:
            out.append(issue("program.error.missing_timeout", step=label))
        elif step.until and step.duration_ms is None and t is None:
            out.append(issue("program.error.missing_timeout", step=label))
    if isinstance(step, LoopStep):
        if step.period_ms is not None and step.period_ms < MIN_PERIOD_MS:
            out.append(issue("program.error.invalid_period", step=label, period=step.period_ms))
        if step.count is None and step.duration_ms is None and not step.until:
            out.append(issue("program.error.invalid_loop", step=label))
        if step.count is not None and step.count < 0:
            out.append(issue("program.error.invalid_loop", step=label))
    out.extend(_check_w27_timeout_rules(step, label, bmap, pins, default_timeout, document))
    return out


def _check_expr_syntax(source: str, label: str) -> list[Issue]:
    try:
        parse(source)
    except ExprError as exc:
        return [issue("program.error.expression", step=label, reason=exc.code.value)]
    return []


def _check_w27_step_exprs(step: Step, label: str) -> list[Issue]:
    out: list[Issue] = []
    if isinstance(step, SendStep):
        for _name, src in step.send.params_expr:
            out.extend(_check_expr_syntax(src, label))
    if isinstance(step, SettleStep):
        if step.target:
            out.extend(_check_expr_syntax(step.target, label))
        if isinstance(step.sample, SendSpec):
            for _name, src in step.sample.params_expr:
                out.extend(_check_expr_syntax(src, label))
    if isinstance(step, WaitFrameStep) and isinstance(step.send, SendSpec):
        for _name, src in step.send.params_expr:
            out.extend(_check_expr_syntax(src, label))
    return out


def _check_expressions(step: Step) -> list[Issue]:
    label = _step_label(step)
    out: list[Issue] = []
    if isinstance(step, IfStep) and step.when:
        out.extend(_check_expr_syntax(step.when, label))
    if isinstance(step, WaitStep) and step.until:
        out.extend(_check_expr_syntax(step.until, label))
    if isinstance(step, LoopStep) and step.until:
        out.extend(_check_expr_syntax(step.until, label))
    if isinstance(step, SetStep):
        if step.value:
            out.extend(_check_expr_syntax(step.value, label))
        else:
            out.append(issue("program.error.expression", step=label, reason="empty"))
    out.extend(_check_w27_step_exprs(step, label))
    return out


def _cleanup_expr_names(source: str) -> set[str]:
    expr = parse(source)
    out: set[str] = set()
    stack: list[object] = [cast("Any", expr).root]
    while stack:
        node = stack.pop()
        if isinstance(node, Name):
            out.add(node.name)
        stack.extend(children(cast("Any", node)))
    return out


def _check_cleanup_send(role_id: str, st: SendStep, allowed_names: set[str]) -> list[Issue]:
    out: list[Issue] = []
    if st.send.role and st.send.role != role_id:
        out.append(issue("program.error.cleanup_step", role=role_id, kind="send.role"))
    label = _step_label(st)
    for _name, src in st.send.params_expr:
        try:
            names = _cleanup_expr_names(src)
        except ExprError as exc:
            out.append(issue("program.error.expression", step=label, reason=exc.code.value))
            continue
        for var_name in sorted(names):
            if var_name not in allowed_names:
                out.append(issue("program.error.unknown_variable", variable=var_name))
    return out


def _check_cleanup_block(role: Role, initial_var_ids: set[str]) -> list[Issue]:
    block = role.cleanup
    if block is None:
        return []
    out: list[Issue] = []
    if block.deadline_ms <= 0:
        out.append(issue("program.error.cleanup_step", role=role.id, kind="deadline"))
    allowed_names = initial_var_ids | {str(k) for k in CONSTANTS}
    for st in block.steps:
        if not st.enabled:
            continue
        if not isinstance(st, _SUPPORTED_CLEANUP):
            out.append(issue("program.error.cleanup_step", role=role.id, kind=st.kind.value))
        elif isinstance(st, WaitStep) and (st.duration_ms is None or st.until is not None):
            out.append(issue("program.error.cleanup_step", role=role.id, kind=st.kind.value))
        elif isinstance(st, SendStep):
            out.extend(_check_cleanup_send(role.id, st, allowed_names))
    return out


def _var_default(var: Variable) -> Value:
    if var.initial is not None:
        return var.initial
    if var.type is VariableType.INT:
        return 0
    if var.type is VariableType.FLOAT:
        return 0.0
    if var.type is VariableType.BOOL:
        return False
    return ""


def check_var_type(vtype: VariableType, value: Value) -> Value | None:
    """Validate/coerce a value to ``VariableType`` (strict bool vs int separation)."""
    if vtype is VariableType.INT:
        return value if type(value) is int else None
    if vtype is VariableType.FLOAT:
        if type(value) is int:
            return float(value)
        return value if type(value) is float else None
    if vtype is VariableType.BOOL:
        return value if type(value) is bool else None
    return value if isinstance(value, str) else None


def _branch_direct_send_roles(steps: tuple[Step, ...]) -> set[str]:
    roles: set[str] = set()
    stack: list[Step] = list(steps)
    while stack:
        node = stack.pop()
        if not node.enabled:
            continue
        if isinstance(node, SendStep):
            roles.add(node.send.role)
        elif isinstance(node, LoopStep):
            stack.extend(node.steps)
        elif isinstance(node, IfStep):
            stack.extend(node.then_steps)
            stack.extend(node.else_steps)
        elif isinstance(node, ParallelStep):
            for br in node.branches:
                br_any: Any = br
                if isinstance(br_any, Branch):
                    stack.extend(br_any.steps)
    return roles


def _range_issue(label: str, field_name: str, value: object, minimum: int) -> Issue:
    return issue(
        "experiment.value_range",
        path=label,
        field=field_name,
        value=value,
        minimum=minimum,
        maximum=_DAY_MS,
    )


def _check_parallel_step(st: ParallelStep, label: str) -> list[Issue]:
    out: list[Issue] = []
    raw_brs: Any = st.branches
    branches: list[object] = (
        list(cast("Iterable[object]", raw_brs)) if isinstance(raw_brs, tuple) else []
    )
    n = len(branches)
    if not MIN_PARALLEL_BRANCHES <= n <= MAX_PARALLEL_BRANCHES:
        out.append(
            issue(
                "experiment.limit",
                path=label,
                name="branches",
                count=n,
                maximum=MAX_PARALLEL_BRANCHES,
            )
        )
    seen_ids: set[str] = set()
    branch_roles: list[set[str]] = []
    for b_obj in branches:
        if not isinstance(b_obj, Branch):
            out.append(issue("experiment.step_shape", path=label, kind="branch"))
            continue
        if not b_obj.id or b_obj.id in seen_ids:
            out.append(issue("experiment.duplicate_id", path=label, id=b_obj.id or "branch"))
        seen_ids.add(b_obj.id)
        branch_roles.append(_branch_direct_send_roles(b_obj.steps))
    for i, rset in enumerate(branch_roles):
        for other in branch_roles[i + 1 :]:
            for rid in sorted(rset & other):
                out.append(issue("program.error.parallel_role", step=label, role=rid))
    if st.max_skew_ms is not None and (type(st.max_skew_ms) is not int or st.max_skew_ms <= 0):
        out.append(_range_issue(label, "max_skew_ms", st.max_skew_ms, 1))
    return out


def _check_settle_bounds(st: SettleStep, label: str) -> list[Issue]:
    out: list[Issue] = []
    tol: Any = st.tolerance
    if (
        isinstance(tol, bool)
        or not isinstance(tol, (int, float))
        or not math.isfinite(tol)
        or tol <= 0
    ):
        out.append(_range_issue(label, "tolerance", st.tolerance, 1))
    if type(st.hold_ms) is not int or st.hold_ms <= 0:
        out.append(_range_issue(label, "hold_ms", st.hold_ms, 1))
    if type(st.min_samples) is not int or st.min_samples < 2:
        out.append(_range_issue(label, "min_samples", st.min_samples, 2))
    if st.period_ms is not None and (type(st.period_ms) is not int or st.period_ms < MIN_PERIOD_MS):
        out.append(issue("program.error.invalid_period", step=label, period=st.period_ms))
    if st.max_gap_ms is not None and (type(st.max_gap_ms) is not int or st.max_gap_ms < 1):
        out.append(_range_issue(label, "max_gap_ms", st.max_gap_ms, 1))
    return out


def _check_settle_step(
    st: SettleStep,
    label: str,
    document: ExperimentDocument,
    bmap: Mapping[str, str],
    pins: Mapping[str, ProtocolPin],
) -> list[Issue]:
    out = _check_settle_bounds(st, label)
    series_ids = {s.id for s in document.series}
    val: Any = st.value
    if not isinstance(val, str) or not val or val not in series_ids:
        out.append(
            issue(
                "experiment.unknown_id",
                path=label,
                kind="series",
                id=val if isinstance(val, str) else "",
            )
        )
    mode_obj: Any = st.mode
    if not isinstance(mode_obj, SettleMode) or (mode_obj is SettleMode.WITHIN and (not st.target)):
        out.append(issue("experiment.step_shape", path=label, kind="settle"))
    sample_obj: Any = st.sample
    if sample_obj is None:
        return out
    if not isinstance(sample_obj, SendSpec):
        out.append(issue("experiment.step_shape", path=label, kind="sample"))
        return out
    if sample_obj.role not in bmap:
        out.append(issue("program.error.missing_binding", role=sample_obj.role, step=label))
    if not sample_obj.command or st.period_ms is None:
        out.append(issue("experiment.step_shape", path=label, kind="settle"))
        return out
    sample_pin_dt = _pin_for_session(bmap.get(sample_obj.role), pins).default_timeout_ms
    s_timeout = resolve_timeout_ms(
        sample_obj.timeout_ms, document.role(sample_obj.role), sample_pin_dt
    )
    if s_timeout is None:
        out.append(issue("program.error.missing_timeout", step=label))
    return out


def _check_wait_frame_step(st: WaitFrameStep, label: str, bmap: Mapping[str, str]) -> list[Issue]:
    out: list[Issue] = []
    send_obj: Any = st.send
    if send_obj is not None and not isinstance(send_obj, SendSpec):
        out.append(issue("experiment.step_shape", path=label, kind="wait_frame"))
        return out
    send = send_obj
    role_id: Any = send.role if send is not None else st.role
    cmd: Any = send.command if send is not None else st.command
    if not isinstance(role_id, str) or role_id not in bmap:
        out.append(
            issue(
                "program.error.missing_binding",
                role=role_id if isinstance(role_id, str) else "",
                step=label,
            )
        )
    if not isinstance(cmd, str) or not cmd:
        out.append(issue("experiment.step_shape", path=label, kind="wait_frame"))
    return out


def _monitor_one_preflight_issue(
    m_obj: object,
    document: ExperimentDocument,
    bmap: Mapping[str, str],
    pins: Mapping[str, ProtocolPin],
) -> list[Issue]:
    if not isinstance(m_obj, Monitor):
        return [issue("experiment.step_shape", path="monitor", kind="monitor")]
    m_id = m_obj.id or "monitor"
    send_obj: Any = m_obj.send
    if not isinstance(send_obj, SendSpec):
        return [issue("experiment.step_shape", path=m_id, kind="monitor")]
    send: Any = send_obj
    early: list[Issue] = []
    if not send.role or not isinstance(send.role, str):
        early.append(issue("program.error.missing_binding", role=str(send.role or ""), step=m_id))
    if not send.command or not isinstance(send.command, str):
        early.append(issue("experiment.step_shape", path=m_id, kind="monitor"))
    if early:
        return early
    role_ids = {r.id for r in document.roles}
    if send.role not in role_ids or send.role not in bmap:
        return [issue("program.error.missing_binding", role=send.role, step=m_id)]
    out: list[Issue] = []
    if type(m_obj.period_ms) is not int or m_obj.period_ms < MIN_PERIOD_MS:
        out.append(issue("program.error.invalid_period", step=m_id, period=m_obj.period_ms))
    if type(m_obj.max_misses) is not int or m_obj.max_misses < 1:
        out.append(_range_issue(m_id, "max_misses", m_obj.max_misses, 1))
    for _k, src in send.params_expr:
        out.extend(_check_expr_syntax(src, m_id))
    pin_dt = _pin_for_session(bmap.get(send.role), pins).default_timeout_ms
    if resolve_timeout_ms(send.timeout_ms, document.role(send.role), pin_dt) is None:
        out.append(issue("program.error.missing_timeout", step=m_id))
    return out


def _guard_names_issues(
    g_id: str,
    names: set[str],
    document: ExperimentDocument,
    bmap: Mapping[str, str],
) -> list[Issue]:
    if not names:
        return []
    out: list[Issue] = []
    var_ids = {v.id for v in document.variables}
    series_ids = {s.id for s in document.series}
    role_ids = {r.id for r in document.roles}
    for name in sorted(names):
        if name in var_ids or name in series_ids:
            continue
        if "." not in name:
            out.append(issue("program.error.unknown_variable", variable=name))
            continue
        parts = name.split(".")
        if len(parts) == 3 and parts[0] in role_ids:
            if parts[0] not in bmap:
                out.append(issue("program.error.missing_binding", role=parts[0], step=g_id))
        else:
            rid = parts[0] if parts and parts[0] else name
            out.append(issue("experiment.unknown_id", path=g_id, kind="role", id=rid))
    return out


def _guard_one_preflight_issue(
    g_obj: object, document: ExperimentDocument, bmap: Mapping[str, str]
) -> list[Issue]:
    if not isinstance(g_obj, Guard):
        return [issue("program.error.unsupported_step", kind="guard", step="guard")]
    g_id = g_obj.id or "guard"
    act_obj: Any = g_obj.action
    if not isinstance(act_obj, GuardAction):
        return [issue("experiment.step_shape", path=g_id, kind="guard")]
    when_obj: Any = g_obj.when
    if not isinstance(when_obj, str) or not when_obj.strip():
        return [issue("program.error.expression", step=g_id, reason="empty")]
    expr_issues = _check_expr_syntax(when_obj, g_id)
    if expr_issues:
        return expr_issues
    try:
        names = _cleanup_expr_names(when_obj) - {str(k) for k in CONSTANTS}
    except ExprError:
        return []
    return _guard_names_issues(g_id, names, document, bmap)


def _monitor_guard_issues(
    document: ExperimentDocument,
    bmap: Mapping[str, str],
    pins: Mapping[str, ProtocolPin],
) -> list[Issue]:
    out: list[Issue] = []
    for m_obj in document.monitors:
        out.extend(_monitor_one_preflight_issue(m_obj, document, bmap, pins))
    for g_obj in document.guards:
        out.extend(_guard_one_preflight_issue(g_obj, document, bmap))
    return out


def _check_one_step(
    st: Step,
    depth: int,
    document: ExperimentDocument,
    bmap: Mapping[str, str],
    pins: Mapping[str, ProtocolPin],
    default_timeout: int | None,
    var_ids: set[str],
) -> list[Issue]:
    label = _step_label(st)
    if not isinstance(st, _SUPPORTED_CORE) or not hasattr(st, "kind"):
        kind_val = getattr(st, "kind", "unknown")
        return [
            issue(
                "program.error.unsupported_step",
                kind=str(getattr(kind_val, "value", kind_val)),
                step=label,
            )
        ]
    role_obj = None
    if isinstance(st, SendStep):
        st_send: Any = st.send
        if isinstance(st_send, SendSpec):
            role_obj = document.role(st_send.role)
    out = _check_timeout_rules(st, bmap, pins, role_obj, default_timeout, document)
    out.extend(_check_expressions(st))
    if isinstance(st, SendStep) and st.send.role not in bmap:
        out.append(issue("program.error.missing_binding", role=st.send.role, step=label))
    if isinstance(st, ParallelStep):
        out.extend(_check_parallel_step(st, label))
    if isinstance(st, SettleStep):
        out.extend(_check_settle_step(st, label, document, bmap, pins))
    if isinstance(st, WaitFrameStep):
        out.extend(_check_wait_frame_step(st, label, bmap))
    if isinstance(st, LoopStep) and st.index and st.index in var_ids:
        out.append(issue("program.error.invalid_loop", step=label))
    if isinstance(st, SetStep) and st.variable not in var_ids:
        out.append(issue("program.error.unknown_variable", variable=st.variable))
    if isinstance(st, PromptStep) and st.variable and st.variable not in var_ids:
        out.append(issue("program.error.unknown_variable", variable=st.variable))
    has_children = isinstance(st, (LoopStep, IfStep, ParallelStep))
    if has_children and depth + 1 > MAX_DEPTH:
        out.append(issue("program.error.limits", path="depth", limit=MAX_DEPTH))
    return out


def _preflight_var_issues(document: ExperimentDocument) -> list[Issue]:
    out: list[Issue] = []
    for var in document.variables:
        if var.initial is not None and check_var_type(var.type, var.initial) is None:
            out.append(
                issue(
                    "program.error.variable_type",
                    variable=var.id,
                    expected=var.type.value,
                )
            )
    return out


def _preflight_children(st: Step, depth: int) -> list[tuple[tuple[Step, ...], int]]:
    if isinstance(st, LoopStep):
        return [(st.steps, depth + 1)]
    if isinstance(st, IfStep):
        return [(st.then_steps, depth + 1), (st.else_steps, depth + 1)]
    if isinstance(st, ParallelStep):
        st_brs: Any = st.branches
        return [(b.steps, depth + 1) for b in st_brs if isinstance(b, Branch)]
    return []


def _preflight_final_issues(
    out: list[Issue], document: ExperimentDocument, initial_var_ids: set[str], total_steps: int
) -> tuple[Issue, ...]:
    cleanup_total = sum(len(r.cleanup.steps) for r in document.roles if r.cleanup is not None)
    if total_steps + cleanup_total > MAX_STEPS and not any(
        i.code == "program.error.limits" and i.path == "steps" for i in out
    ):
        out.append(issue("program.error.limits", path="steps", limit=MAX_STEPS))
    for role in document.roles:
        out.extend(_check_cleanup_block(role, initial_var_ids))
    seen: set[tuple[str, tuple[tuple[str, str], ...], str]] = set()
    unique: list[Issue] = []
    for item in out:
        marker = (item.code, item.args, item.path)
        if marker not in seen:
            seen.add(marker)
            unique.append(item)
    return tuple(unique)


def preflight(
    document: ExperimentDocument,
    bindings: Mapping[str, str] | Iterable[RoleBinding] | None,
    snapshots: Mapping[str, ProtocolPin] | None = None,
) -> tuple[Issue, ...]:
    """Static runner preflight: E32 limits, step kinds, bindings, timeouts, syntax.

    Returns Issues with ``program.*`` catalogue codes; never raises on hostile trees
    (iterative traversal checks depth before descending).
    """
    bmap = _as_bindings(bindings)
    pins = snapshots or {}
    default_timeout = next(iter(pins.values()), ProtocolPin()).default_timeout_ms
    out: list[Issue] = []
    if len(document.roles) > MAX_ROLES:
        out.append(issue("program.error.limits", path="roles", limit=MAX_ROLES))

    var_ids = {v.id for v in document.variables}
    initial_var_ids = {v.id for v in document.variables if v.initial is not None}
    out.extend(_preflight_var_issues(document))
    out.extend(_monitor_guard_issues(document, bmap, pins))

    stack: list[tuple[tuple[Step, ...], int]] = [(document.program, 1)]
    total_steps = 0
    while stack:
        items, depth = stack.pop()
        if depth > MAX_DEPTH:
            continue
        total_steps += len(items)
        if total_steps > MAX_STEPS:
            out.append(issue("program.error.limits", path="steps", limit=MAX_STEPS))
            break
        for st in items:
            out.extend(_check_one_step(st, depth, document, bmap, pins, default_timeout, var_ids))
            stack.extend(_preflight_children(st, depth))

    return _preflight_final_issues(out, document, initial_var_ids, total_steps)


# --- Internal execution frames ----------------------------------------------


@dataclass(slots=True)
class _Frame:
    steps: tuple[Step, ...]
    pos: int = 0
    loop: LoopStep | None = None
    start_ns: int = 0
    iter_count: int = 0  # completed iterations
    launched: int = 0  # launched iterations (sequential index counter)
    grid: PeriodGrid | None = None
    in_body: bool = False
    wake_ns: int | None = None
    notified_wake: int | None = None
    had_prev_index: bool = False
    prev_index_value: Value = ""
    index_restored: bool = False


@dataclass(slots=True)
class _Active:
    kind: str  # send | wait | prompt
    step: Step
    session_id: str = ""
    req_id: int | None = None
    prompt_id: int | None = None
    deadline_ns: int | None = None
    wait_end_ns: int | None = None
    attempt: int = 0
    retries: int = 0
    retry_pending: bool = False
    timeout_ms: int | None = None
    budget_ms: int | None = None
    params: Mapping[str, Value] = field(default_factory=dict[str, Value])
    scope: _Scope | None = None
    frame_cmd: str = ""
    frame_role: str = ""
    window_floor_ns: int = 0
    window_origin_ns: int = 0
    target_val: Value | None = None
    sample_req_id: int | None = None
    sample_grid: PeriodGrid | None = None


@dataclass(slots=True)
class _CleanupRun:
    role: Role
    block: CleanupBlock
    session_id: str
    deadline_ns: int
    pos: int = 0
    done: bool = False
    failed: bool = False
    req_id: int | None = None
    wait_end_ns: int | None = None
    reconnect_attempts: int = 0


@dataclass(slots=True)
class _Scope:
    stack: list[_Frame]
    ext: dict[str, Value] = field(default_factory=dict[str, Value])
    active: _Active | None = None
    parallel: _ParallelRun | None = None
    done: bool = False
    failed: bool = False
    cancelling: bool = False
    failure: Issue | None = None
    first_send: bool = True
    common_at_ns: int | None = None
    first_req_id: int | None = None
    first_at_ns: int | None = None
    first_tx_ns: int | None = None
    tick_at_ns: int | None = None


@dataclass(slots=True)
class _ParallelRun:
    step: ParallelStep
    is_main: bool
    branches: list[_Scope]
    start_ns: int
    deadline_ns: int
    common_at_ns: int
    parent_scope: _Scope | None = None
    failing: bool = False
    failure: Issue | None = None


@dataclass(slots=True)
class _MonitorState:
    spec: Monitor
    grid: PeriodGrid
    session_id: str
    timeout_ms: int | None
    req_id: int | None = None
    deadline_ns: int | None = None
    misses: int = 0
    last_sample_ns: int = 0


class ProgramRunner:
    """Deterministic pure state machine over ``on_event`` and ``next_actions``."""

    def __init__(self) -> None:
        self._doc = ExperimentDocument(id="", name="")
        self._bmap: dict[str, str] = {}
        self._pins: Mapping[str, ProtocolPin] = MappingProxyType({})
        self._stack: list[_Frame] = []
        self._active: _Active | None = None
        self._state = RunState.IDLE
        self._outcome: RunOutcome | None = None
        self._last_error: Issue | None = None
        self._vars: dict[str, Value] = {}
        self._ext: dict[str, Value] = {}
        self._var_types: dict[str, VariableType] = {}
        self._series_by_id: dict[str, Series] = {}
        self._sample_windows: dict[str, SampleWindow] = {}
        self._expr_cache: dict[str, Expression] = {}
        self._queue: list[Action] = []
        self._journal: list[JournalEntry] = []
        self._journal_seq = 0
        self._frame_journal_count = 0
        self._oldest_frame_seq = 0
        self._journal_acked_seq = -1
        self._journal_sync_attached = False
        self._guard_last_sample_ns: dict[str, int] = {}
        self._guard_dep_keys: frozenset[str] = frozenset()
        self._guard_series_by_cmd: dict[tuple[str, str], dict[str, frozenset[str]]] = {}
        self._monitor_guard_fields: dict[int, tuple[tuple[str, frozenset[str]], ...]] = {}
        self._guard_nonfinite_seen: set[str] = set()
        self._req_counter = 0
        self._accepted_request_id: int | None = None
        self._prompt_counter = 0
        self._t0_ns = 0
        self._now_ns = 0
        self._wall_anchor_ns = 0
        self._paused_at_ns: int | None = None
        self._single_budget = 0
        self._single_inflight = False
        self._yield_ns: int | None = None
        self._leaf_budget = 256
        self._max_leaf_budget = 256
        self._stop_after_active: RunOutcome | None = None
        self._sent_any = False
        self._hold_deadline_ns: int | None = None
        self._held_step: Step | None = None
        self._hold_prev_state = RunState.RUNNING
        self._hold_error: Issue | None = None
        self._cleanup_stages: list[list[_CleanupRun]] = []
        self._cleanup_stage_idx = 0
        self._verdicts: dict[str, CleanupVerdict] = {}
        self._final_outcome: RunOutcome = RunOutcome.COMPLETED
        self._final_error: Issue | None = None
        self._cleanup_started = False
        self._current_tick_at_ns: int | None = None
        self._parallel: _ParallelRun | None = None
        self._series_samples: dict[str, list[tuple[int, float]]] = {}
        self._monitors: list[_MonitorState] = []
        self._monitor_req_ids: dict[int, _MonitorState] = {}
        self._monitor_hold_until: dict[str, int] = {}
        self._sample_req_owner: dict[int, _Scope | None] = {}
        self._guard_monitors: dict[str, tuple[_MonitorState, ...]] = {}
        self._guard_true: set[str] = set()
        self._guard_warned: set[str] = set()
        self._skew_ns_by_step: dict[str, int] = {}
        self._parallel_lead_ns = int(DEFAULT_PARALLEL_LEAD_MS * NS_PER_MS)
        self._hold_role_id = ""
        self._disconnected_sessions: set[str] = set()
        self._reconnect_deadlines: dict[str, int] = {}
        self._reconnect_expired_logged: set[str] = set()
        self._unconfirmed: dict[str, tuple[str, ...]] = {}

    # -- Construction / start (AD 7.2) ---------------------------------------

    @classmethod
    def start(
        cls,
        program: ExperimentDocument,
        snapshots_by_session: Mapping[str, ProtocolPin] | None = None,
        now: int = 0,
        *,
        bindings: Mapping[str, str] | Iterable[RoleBinding] | None = None,
        wall_anchor_ns: int = 0,
        time_scale: float = 1.0,
        max_leaf_per_advance: int = 256,
        parallel_lead_ms: float = DEFAULT_PARALLEL_LEAD_MS,
    ) -> ProgramRunner:
        if time_scale <= 0:
            raise ValueError(issue("program.error.time_scale", scale=time_scale).code)
        if not math.isfinite(parallel_lead_ms) or parallel_lead_ms < 0:
            raise ValueError("parallel_lead_ms must be finite and non-negative")
        bmap = _as_bindings(bindings)
        pins = dict(snapshots_by_session or {})
        for sid in bmap.values():
            pins.setdefault(sid, ProtocolPin())
        issues = preflight(program, bmap, pins)
        if issues:
            raise RunnerPreflightError(issues)
        self = cls()
        self._doc = program
        self._bmap = bmap
        self._pins = MappingProxyType(pins)
        self._t0_ns = now
        self._now_ns = now
        self._wall_anchor_ns = wall_anchor_ns
        self._max_leaf_budget = max(1, max_leaf_per_advance)
        for var in program.variables:
            self._var_types[var.id] = var.type
            self._vars[var.id] = _var_default(var)
        self._series_by_id = {s.id: s for s in program.series}
        self._sample_windows = {
            s.id: SampleWindow(s.source.counted_csv, now)
            for s in program.series
            if s.source is not None and s.source.counted_csv
        }
        self._parallel_lead_ns = int(round(parallel_lead_ms * NS_PER_MS))
        for m in program.monitors:
            m_send: Any = m.send
            if isinstance(m_send, SendSpec) and m.period_ms >= MIN_PERIOD_MS:
                sid = bmap.get(m.send.role, "")
                role_obj = program.role(m.send.role)
                m_timeout = resolve_timeout_ms(
                    m.send.timeout_ms,
                    role_obj,
                    pins[sid].default_timeout_ms if sid in pins else None,
                )
                grid = PeriodGrid(now, m.period_ms * NS_PER_MS, OverrunPolicy.SKIP)
                self._monitors.append(
                    _MonitorState(
                        spec=m,
                        grid=grid,
                        session_id=sid,
                        timeout_ms=m_timeout,
                        last_sample_ns=now,
                    )
                )
        self._build_guard_monitor_map()
        self._state = RunState.RUNNING
        self._journal_entry("state", detail=self._state.value)
        if program.program:
            self._stack.append(_Frame(steps=program.program))
        self._advance(now)
        self._drive_all(now)
        return self

    # -- Public read views ----------------------------------------------------

    @property
    def state(self) -> RunState:
        return self._state

    @property
    def accepted_request_id(self) -> int | None:
        """The reply accepted by the most recent event, before its actions are drained."""
        return self._accepted_request_id

    @property
    def outcome(self) -> RunOutcome | None:
        return self._outcome

    @property
    def last_error(self) -> Issue | None:
        return self._last_error

    @property
    def variables(self) -> Mapping[str, Value]:
        return MappingProxyType(dict(self._vars))

    @property
    def scope(self) -> Mapping[str, Value]:
        return self._scope()

    @property
    def journal(self) -> tuple[JournalEntry, ...]:
        return tuple(self._journal)

    def acknowledge_journal(self, up_to_seq: int) -> None:
        self._journal_sync_attached = True
        self._journal_acked_seq = max(self._journal_acked_seq, up_to_seq)
        self._maybe_compact_frame_journal()

    @property
    def verdicts(self) -> Mapping[str, CleanupVerdict]:
        return MappingProxyType(dict(self._verdicts))

    @property
    def document(self) -> ExperimentDocument:
        return self._doc

    @property
    def bindings(self) -> Mapping[str, str]:
        return MappingProxyType(dict(self._bmap))

    @property
    def held_role_id(self) -> str:
        return self._hold_role_id

    @property
    def held_step_id(self) -> str:
        return self._held_step.id if self._held_step is not None else ""

    @property
    def hold_deadline_ns(self) -> int | None:
        return self._hold_deadline_ns

    @property
    def stop_pending(self) -> bool:
        return self._stop_after_active is not None or self._state is RunState.STOPPING

    @property
    def disconnected_sessions(self) -> frozenset[str]:
        return frozenset(self._disconnected_sessions)

    @property
    def reconnect_deadlines_ns(self) -> Mapping[str, int]:
        return MappingProxyType(dict(self._reconnect_deadlines))

    @property
    def unconfirmed(self) -> Mapping[str, tuple[str, ...]]:
        return MappingProxyType(dict(self._unconfirmed))

    @property
    def cleanup_stage_info(self) -> tuple[int, int]:
        total = len(self._cleanup_stages)
        cur = min(self._cleanup_stage_idx + 1, total) if total else 0
        return (cur, total)

    @property
    def pinned_snapshots(self) -> Mapping[str, ProtocolPin]:
        return self._pins

    @property
    def parallel_skews_ns(self) -> Mapping[str, int]:
        """Last measured first-exchange ``t_tx`` skew in ns per ``parallel`` step id."""
        return MappingProxyType(dict(self._skew_ns_by_step))

    def update_pending_params(self, specs_by_step_id: Mapping[str, SendSpec]) -> bool:
        """Update ``SendSpec`` values of unstarted steps while ``PAUSED`` only.

        Loop-body steps apply to not-yet-executed future iterations; steps at or past the
        cursor of non-loop frames are pending. Protocol pins, completed steps and the
        already-built in-flight transaction are never touched.
        """
        if self._state is not RunState.PAUSED or not specs_by_step_id:
            return False

        def update_children(step: Step) -> Step:
            if isinstance(step, LoopStep):
                return replace(step, steps=update_list(step.steps, 0))
            if isinstance(step, IfStep):
                return replace(
                    step,
                    then_steps=update_list(step.then_steps, 0),
                    else_steps=update_list(step.else_steps, 0),
                )
            if isinstance(step, ParallelStep):
                return replace(
                    step,
                    branches=tuple(
                        replace(b, steps=update_list(b.steps, 0)) for b in step.branches
                    ),
                )
            return step

        def update_list(items: tuple[Step, ...], start: int) -> tuple[Step, ...]:
            out: list[Step] = []
            for index, item in enumerate(items):
                if index < start:
                    out.append(item)
                    continue
                new_item = (
                    replace(item, send=specs_by_step_id[item.id])
                    if isinstance(item, SendStep) and item.id in specs_by_step_id
                    else update_children(item)
                )
                out.append(new_item)
            return tuple(out)

        for frame in self._stack:
            start = 0 if frame.loop is not None else frame.pos
            frame.steps = update_list(frame.steps, start)
            if frame.loop is not None:
                frame.loop = replace(frame.loop, steps=frame.steps)
        return True

    def next_actions(self) -> list[Action]:
        """Return and clear actions queued since the previous call."""
        actions, self._queue = self._queue, []
        return actions

    def next_timer_ns(self) -> int | None:
        """Earliest clock instant the runner wants a ``TimerEvent`` wake (or None)."""
        if self._state in (RunState.FINISHED, RunState.IDLE):
            return None
        if self._state is RunState.STOPPING:
            return self._cleanup_wake_ns()
        candidates: list[int] = []
        if self._state is RunState.HOLD:
            if self._hold_deadline_ns is not None:
                candidates.append(self._hold_deadline_ns)
            for sid, dl in self._reconnect_deadlines.items():
                if sid in self._disconnected_sessions and sid not in self._reconnect_expired_logged:
                    candidates.append(dl)
        else:
            active_timer = self._active_timer_ns()
            if active_timer is not None:
                candidates.append(active_timer)
            if self._state is RunState.RUNNING and self._yield_ns is not None:
                candidates.append(self._yield_ns)
        if self._state is RunState.RUNNING:
            for frame in self._stack:
                if frame.loop is not None and not frame.in_body and frame.wake_ns is not None:
                    candidates.append(frame.wake_ns)
        self._collect_parallel_timer_candidates(
            candidates, include_loops=self._state is RunState.RUNNING
        )
        self._collect_monitor_timer_candidates(candidates)
        return min(candidates) if candidates else None

    # -- Event entry point -----------------------------------------------------

    def on_event(self, event: RunEvent) -> None:
        self._accepted_request_id = None
        if self._state in (RunState.FINISHED, RunState.IDLE):
            return
        self._now_ns = max(self._now_ns, event.at_ns)
        handlers = {
            TimerEvent: self._ev_timer,
            TxDoneEvent: self._ev_tx_done,
            ValueEvent: self._ev_value,
            FrameEvent: self._ev_frame,
            PauseCommand: self._ev_pause,
            ResumeCommand: self._ev_resume,
            StopCommand: self._ev_stop,
            StepOnceCommand: self._ev_step_once,
            HoldCommand: self._ev_hold,
            HoldDecisionEvent: self._ev_hold_decision,
            PromptAnswerEvent: self._ev_prompt_answer,
            AbandonCleanupEvent: self._ev_abandon_cleanup,
            SessionStateEvent: self._ev_session_state,
            RebindRoleEvent: self._ev_rebind_role,
        }
        handler = handlers.get(type(event))
        if handler is not None:
            cast("Callable[[RunEvent], None]", handler)(event)
        eval_guards = not isinstance(event, FrameEvent) or self._frame_touches_guard_inputs(event)
        self._drive_all(self._now_ns, eval_guards=eval_guards)

    # -- Scope / expression evaluation ----------------------------------------

    def _scope(self) -> dict[str, Value]:
        merged: dict[str, Value] = dict(self._ext)
        merged.update(self._vars)
        return merged

    def _eval(self, source: str, step: object, scope: Mapping[str, Value] | None = None) -> Value:
        try:
            expr = self._expr_cache.get(source)
            if expr is None:
                expr = parse(source)
                self._expr_cache[source] = expr
            env = Environment(
                mode=Mode.PREVIEW,
                clock=FixedClock(ms=max(0, (self._now_ns - self._t0_ns) // NS_PER_MS)),
            )
            env_scope = dict(scope) if scope is not None else self._scope()
            return evaluate(expr, env_scope, env, Budget(DEFAULT_LIMITS.max_steps))
        except ExprError as exc:
            raise _ExprFailure(
                issue("program.error.expression", step=_step_label(step), reason=exc.code.value)
            ) from exc

    def _eval_wait_until_bool(
        self, step: WaitStep, scope: Mapping[str, Value] | None = None
    ) -> bool:
        """Evaluate ``wait.until``: unobserved field/series names mean not yet True."""
        try:
            return bool(self._eval(step.until or "", step, scope=scope))
        except _ExprFailure as exc:
            reason = dict(exc.issue.args).get("reason", "")
            if reason in (Code.UNKNOWN_NAME.value, Code.UNKNOWN_NAME_HINT.value):
                return False
            raise

    def _journal_entry(
        self,
        kind: str,
        *,
        step_id: str = "",
        role: str = "",
        detail: str = "",
    ) -> None:
        self._journal.append(
            JournalEntry(
                seq=self._journal_seq,
                run_ns=self._now_ns - self._t0_ns,
                kind=kind,
                step_id=step_id,
                role=role,
                detail=detail,
            )
        )
        self._journal_seq += 1
        if kind == "frame":
            if not self._frame_journal_count:
                self._oldest_frame_seq = self._journal_seq - 1
            self._frame_journal_count += 1
            self._maybe_compact_frame_journal()

    def _maybe_compact_frame_journal(self) -> None:
        if self._frame_journal_count <= MAX_FRAME_JOURNAL_ENTRIES + FRAME_JOURNAL_COMPACT_SLACK:
            return
        # Ordered frames cannot be evicted until the writer acknowledges the oldest one.
        if self._journal_sync_attached and self._oldest_frame_seq > self._journal_acked_seq:
            return
        self._compact_frame_journal()

    def _compact_frame_journal(self) -> None:
        target_drop = self._frame_journal_count - MAX_FRAME_JOURNAL_ENTRIES
        acked = self._journal_acked_seq
        check_watermark = self._journal_sync_attached
        kept: list[JournalEntry] = []
        dropped = 0
        for entry in self._journal:
            if (
                dropped < target_drop
                and entry.kind == "frame"
                and (not check_watermark or entry.seq <= acked)
            ):
                dropped += 1
                continue
            kept.append(entry)
        if dropped:
            self._journal = kept
            self._frame_journal_count -= dropped
            self._oldest_frame_seq = next(e.seq for e in kept if e.kind == "frame")

    def _emit_log(self, iss: Issue, now: int, step: Step | None = None) -> None:
        self._queue.append(
            Log(message=iss.code, at_ns=now, step_id="" if step is None else step.id, issue=iss)
        )
        self._journal_entry("log", step_id="" if step is None else step.id, detail=iss.code)

    def _set_var(self, name: str, raw: Value, step: Step) -> None:
        vtype = self._var_types.get(name)
        if vtype is None:
            raise _ExprFailure(issue("program.error.unknown_variable", variable=name))
        value = check_var_type(vtype, raw)
        if value is None:
            raise _ExprFailure(
                issue("program.error.variable_type", variable=name, expected=vtype.value)
            )
        self._vars[name] = value
        self._journal_entry("set", step_id=step.id, detail=f"{name}={value!r}")

    # -- Advance loop and leaf dispatch ---------------------------------------

    def _can_continue_advance(self) -> bool:
        if self._state is RunState.RUNNING:
            return self._stop_after_active is None
        return self._state is RunState.PAUSED and self._single_budget > 0

    def _program_finished(self) -> bool:
        if self._state is not RunState.RUNNING or self._stack or self._active is not None:
            return False
        return self._stop_after_active is None

    def _advance(self, now: int) -> None:
        if self._state is RunState.FINISHED:
            return
        self._yield_ns = None
        self._leaf_budget = self._max_leaf_budget
        while self._stack and self._active is None and self._can_continue_advance():
            if self._leaf_budget <= 0:
                self._yield_ns = now
                self._queue.append(WaitUntil(now))
                return
            step = self._pull_leaf(now)
            if step is None:
                break
            self._dispatch_leaf(step, now)
        if self._program_finished():
            self._begin_cleanup(now, RunOutcome.COMPLETED)

    def _pull_leaf(self, now: int) -> Step | None:
        while self._stack:
            top = self._stack[-1]
            if top.loop is not None:
                if not top.in_body:
                    if self._advance_loop_idle(top, now):
                        continue
                    return None
                if top.pos >= len(top.steps):
                    top.in_body = False
                    top.iter_count += 1
                    self._current_tick_at_ns = None
                    continue
            if top.pos >= len(top.steps):
                self._stack.pop()
                continue
            step = top.steps[top.pos]
            top.pos += 1
            if not step.enabled:
                continue
            if isinstance(step, (LoopStep, IfStep)):
                self._dispatch_leaf(step, now)
                if not self._can_continue_advance():
                    return None
                continue
            self._leaf_budget -= 1
            if self._state is RunState.PAUSED:
                self._single_budget -= 1
            return step
        return None

    def _dispatch_leaf(self, step: Step, now: int) -> None:
        try:
            self._start_leaf(step, now)
        except _ExprFailure as exc:
            self._last_error = exc.issue
            self._handle_step_error(step, exc.issue, now, exchange_error=False)

    def _start_w27_leaf(self, step: Step, now: int) -> None:
        if isinstance(step, ParallelStep):
            self._start_parallel(step, now, None)
        elif isinstance(step, SettleStep):
            self._active = self._build_settle_active(step, now, None)
            if self._state is RunState.PAUSED:
                self._single_inflight = True
            self._drive_one_settle_sample(self._active, None, now)
        elif isinstance(step, WaitFrameStep):
            self._active = self._build_wait_frame_active(step, now)
            if self._state is RunState.PAUSED:
                self._single_inflight = True

    def _start_leaf_inner(self, step: Step, now: int) -> None:
        if isinstance(step, SetStep):
            value = self._eval(step.value, step)
            self._set_var(step.variable, value, step)
            self._check_guards(now)
        elif isinstance(step, LogStep):
            self._queue.append(Log(message=step.message, at_ns=now, step_id=step.id))
            self._journal_entry("log", step_id=step.id, detail=step.message)
        elif isinstance(step, IfStep):
            cond = self._eval(step.when, step)
            branch = step.then_steps if bool(cond) else step.else_steps
            self._journal_entry("if", step_id=step.id, detail="then" if bool(cond) else "else")
            if branch:
                self._stack.append(_Frame(steps=branch))
        elif isinstance(step, LoopStep):
            self._current_tick_at_ns = None
            self._enter_loop(step, now)
        elif isinstance(step, SendStep):
            self._start_send(step, now)
        elif isinstance(step, WaitStep):
            self._start_wait(step, now)
        elif isinstance(step, RecordStep):
            self._start_record(step, now)
        elif isinstance(step, PromptStep):
            self._start_prompt(step, now)

    def _start_leaf(self, step: Step, now: int) -> None:
        if isinstance(step, (ParallelStep, SettleStep, WaitFrameStep)):
            self._start_w27_leaf(step, now)
            return
        try:
            self._start_leaf_inner(step, now)
        except _ExprFailure as exc:
            self._last_error = exc.issue
            self._handle_step_error(step, exc.issue, now, exchange_error=False)

    # -- Loop (ES 4.1, 5.2, A43, E17, A46) --------------------------------------

    def _enter_loop(self, spec: LoopStep, now: int) -> None:
        if (spec.count is not None and spec.count <= 0) or (
            spec.duration_ms is not None and spec.duration_ms <= 0
        ):
            return
        grid = None
        if spec.period_ms is not None:
            grid = PeriodGrid(now, spec.period_ms * NS_PER_MS, spec.on_overrun)
        frame = _Frame(steps=spec.steps, loop=spec, start_ns=now, grid=grid)
        if spec.index:
            frame.had_prev_index = spec.index in self._ext
            frame.prev_index_value = self._ext.get(spec.index, "")
        self._stack.append(frame)

    def _loop_terminated(self, frame: _Frame, now: int) -> bool:
        spec = frame.loop
        assert spec is not None
        if spec.count is not None and frame.launched >= spec.count:
            return True
        if spec.duration_ms is not None and now - frame.start_ns >= spec.duration_ms * NS_PER_MS:
            return True
        if spec.until and bool(self._eval(spec.until, spec)):
            return True
        return False

    def _advance_loop_idle(self, frame: _Frame, now: int) -> bool:
        """Advance a loop between iterations. Returns True to continue outer loop."""
        spec = frame.loop
        assert spec is not None
        try:
            if self._loop_terminated(frame, now):
                self._pop_loop(frame)
                return True
        except _ExprFailure as exc:
            self._pop_loop(frame)
            self._handle_step_error(spec, exc.issue, now, exchange_error=False)
            return self._state is RunState.RUNNING and self._active is None

        grid = frame.grid
        if grid is None:
            self._launch_loop_body(frame, now, index=frame.launched)
            return True

        plan = grid.plan(now)
        if plan.kind is GridPlanKind.WAIT:
            if self._state is RunState.PAUSED and self._single_budget > 0:
                frame.wake_ns = None
                frame.notified_wake = None
                self._launch_loop_body(frame, now, index=frame.launched, grid_at_ns=now)
                return True
            frame.wake_ns = plan.at_ns
            if frame.notified_wake != plan.at_ns:
                frame.notified_wake = plan.at_ns
                self._queue.append(WaitUntil(plan.at_ns))
            return False
        if plan.kind is GridPlanKind.STOP_OVERRUN:
            self._pop_loop(frame)
            self._handle_step_error(
                spec,
                issue("program.error.overrun", step=_step_label(spec)),
                now,
                exchange_error=False,
            )
            return False
        # LAUNCH on absolute grid (or immediate non-past now_ns after lateness/SKIP); commit once.
        frame.wake_ns = None
        frame.notified_wake = None
        if plan.skipped:
            self._journal_entry("loop_skip", step_id=spec.id, detail=str(plan.skipped))
        grid.commit(plan)
        self._launch_loop_body(frame, now, index=frame.launched, grid_at_ns=plan.at_ns)
        return True

    def _pop_loop(self, frame: _Frame) -> None:
        if self._stack and self._stack[-1] is frame:
            self._stack.pop()
        else:
            self._stack = [f for f in self._stack if f is not frame]
        spec = frame.loop
        if spec is not None and spec.index and not frame.index_restored:
            if frame.had_prev_index:
                self._ext[spec.index] = frame.prev_index_value
            else:
                self._ext.pop(spec.index, None)
            frame.index_restored = True
        self._current_tick_at_ns = None

    def _launch_loop_body(
        self,
        frame: _Frame,
        now: int,
        *,
        index: int,
        grid_at_ns: int | None = None,
    ) -> None:
        spec = frame.loop
        assert spec is not None
        frame.launched += 1
        self._leaf_budget -= 1
        frame.in_body = True
        frame.pos = 0
        frame.wake_ns = None
        frame.notified_wake = None
        if spec.index:
            self._ext[spec.index] = index
        frame_iter_at = grid_at_ns if grid_at_ns is not None else now
        frame.start_ns = frame.start_ns
        self._current_tick_at_ns = frame_iter_at
        self._tick_owner_frame = frame

    # -- Send / Wait / Prompt / Record -----------------------------------------

    def _role_session_or_fail(self, role_id: str, step: Step) -> str:
        session_id = _session_for(role_id, self._bmap)
        if session_id is None:
            raise _ExprFailure(
                issue("program.error.missing_binding", role=role_id, step=_step_label(step))
            )
        return session_id

    def _default_timeout_for(self, role_id: str) -> int | None:
        sid = _session_for(role_id, self._bmap)
        pin = _pin_for_session(sid, self._pins)
        return pin.default_timeout_ms

    def _eval_send_params(self, spec: SendSpec, step: Step) -> dict[str, Value]:
        params: dict[str, Value] = dict(spec.params)
        for name, src in spec.params_expr:
            params[name] = self._eval(src, step)
        return params

    def _make_send_action(
        self,
        spec: SendSpec,
        role_id: str,
        session_id: str,
        params: Mapping[str, Value],
        timeout_ms: int | None,
        at_ns: int | None,
        step_id: str,
        is_cleanup: bool,
        is_monitor: bool = False,
    ) -> SendAt:
        pin = _pin_for_session(session_id, self._pins)
        self._req_counter += 1
        return SendAt(
            request_id=self._req_counter,
            session_id=session_id,
            role=role_id,
            command_id=spec.command,
            params=dict(params),
            at_ns=at_ns,
            timeout_ms=timeout_ms,
            expect_response=spec.await_mode is not AwaitMode.NONE,
            override=spec.override_tree(),
            step_id=step_id,
            snapshot_digest=pin.digest,
            snapshot_version=pin.version,
            is_cleanup=is_cleanup,
            is_monitor=is_monitor,
        )

    @staticmethod
    def _attempt_timeout_ms(
        budget_ms: int | None,
        attempt: int,
        retries: int,
        remaining_ns: int | None,
    ) -> int | None:
        """Per-attempt worker timeout (D3) from remaining total step budget (ES 4.3)."""
        if budget_ms is None:
            return None
        remaining_ms = budget_ms if remaining_ns is None else max(0, remaining_ns // NS_PER_MS)
        remaining_attempts = max(1, retries - attempt + 1)
        return max(1, remaining_ms // remaining_attempts)

    def _start_send(self, step: SendStep, now: int) -> None:
        spec = step.send
        session_id = self._role_session_or_fail(spec.role, step)
        role = self._doc.role(spec.role)
        pin = _pin_for_session(session_id, self._pins)
        budget_ms = resolve_timeout_ms(spec.timeout_ms, role, pin.default_timeout_ms)
        expect = spec.await_mode is not AwaitMode.NONE
        params = self._eval_send_params(spec, step)
        at_ns = self._current_tick_at_ns if self._current_tick_at_ns is not None else now
        self._current_tick_at_ns = None
        attempt_timeout_ms = self._attempt_timeout_ms(budget_ms, 0, spec.retries, None)
        send_at = self._make_send_action(
            spec, spec.role, session_id, params, attempt_timeout_ms, at_ns, step.id, False
        )
        self._sent_any = True
        self._queue.append(send_at)
        self._journal_entry("send", step_id=step.id, role=spec.role, detail=spec.command)
        if expect:
            self._active = _Active(
                kind="send",
                step=step,
                session_id=session_id,
                req_id=send_at.request_id,
                deadline_ns=(now + budget_ms * NS_PER_MS if budget_ms else None),
                timeout_ms=attempt_timeout_ms,
                budget_ms=budget_ms,
                retries=spec.retries,
                params=params,
            )
        if self._state is RunState.PAUSED:
            self._single_inflight = True

    def _start_wait(self, step: WaitStep, now: int) -> None:
        pin_dt = self._default_timeout_for("")  # protocol default fallback
        timeout_ms = resolve_timeout_ms(step.timeout_ms, None, pin_dt)
        wait_end = now + step.duration_ms * NS_PER_MS if step.duration_ms is not None else None
        deadline = now + timeout_ms * NS_PER_MS if (timeout_ms and step.until) else None
        if step.until and self._eval_wait_until_bool(step):
            self._journal_entry("step", step_id=step.id, detail="until")
            return
        if wait_end is not None and (step.duration_ms or 0) <= 0 and not step.until:
            self._journal_entry("step", step_id=step.id, detail="wait0")
            return
        self._active = _Active(
            kind="wait",
            step=step,
            deadline_ns=deadline,
            wait_end_ns=wait_end,
        )
        self._journal_entry("step", step_id=step.id, detail="wait")
        if self._state is RunState.PAUSED:
            self._single_inflight = True

    def _start_record(self, step: RecordStep, now: int) -> None:
        values: dict[str, Value | None] = {}
        for sid in step.series:
            values[sid] = self._series_value(sid, step)
        self._queue.append(Record(series=step.series, values=values, at_ns=now, step_id=step.id))
        self._journal_entry("record", step_id=step.id, detail=",".join(step.series))

    def _series_value(self, sid: str, step: Step) -> Value | None:
        series = self._series_by_id.get(sid)
        if series is None:
            if sid in self._vars:
                return self._vars[sid]
            return self._ext.get(sid)
        if series.expression:
            return self._eval(series.expression, step)
        if series.source is not None:
            if series.source.counted_csv is not None:
                return self._ext.get(sid)
            key = f"{series.source.role}.{series.source.command}.{series.source.field}"
            return self._ext.get(key)
        return None

    def _start_prompt(self, step: PromptStep, now: int) -> None:
        self._prompt_counter += 1
        deadline = now + step.timeout_ms * NS_PER_MS if step.timeout_ms else None
        self._active = _Active(
            kind="prompt",
            step=step,
            prompt_id=self._prompt_counter,
            deadline_ns=deadline,
            timeout_ms=step.timeout_ms,
        )
        self._queue.append(
            Prompt(
                prompt_id=self._prompt_counter,
                step_id=step.id,
                message=step.message,
                mode=step.mode,
                variable=step.variable,
                timeout_ms=step.timeout_ms,
            )
        )
        self._journal_entry("prompt", step_id=step.id)
        if self._state is RunState.PAUSED:
            self._single_inflight = True

    # -- Active step completion / error policy ----------------------------------

    def _active_timer_ns(self) -> int | None:
        active = self._active
        if active is None:
            return None
        if active.kind == "parallel":
            return None
        if self._state is RunState.PAUSED:
            if active.kind == "prompt":
                return active.deadline_ns
            if not self._single_inflight:
                return None
        if active.kind == "settle":
            values: list[int] = []
            if active.deadline_ns is not None:
                values.append(active.deadline_ns)
            if (
                active.sample_grid is not None
                and active.sample_req_id is None
                and (self._state is RunState.RUNNING or self._single_inflight)
            ):
                values.append(active.sample_grid.tick_ns())
            return min(values) if values else None
        if active.kind == "wait":
            values = [v for v in (active.deadline_ns, active.wait_end_ns) if v is not None]
            return min(values) if values else None
        return active.deadline_ns

    def _complete_active(self, now: int) -> None:
        self._active = None
        was_single = self._single_inflight
        self._single_inflight = False
        if self._stop_after_active is not None:
            outcome = self._stop_after_active
            self._stop_after_active = None
            self._begin_cleanup(now, outcome)
            return
        if self._state is RunState.PAUSED and not was_single:
            return
        self._advance(now)

    def _handle_step_error(
        self,
        step: Step,
        failure: Issue,
        now: int,
        *,
        exchange_error: bool,
    ) -> None:
        self._last_error = failure
        policy = step.on_error
        if policy is OnError.INHERIT or policy is OnError.RETRY:
            # Retry uses SendSpec.retries before reaching this fallback (ES 8.1).
            action = self._doc.fault_policy.on_step_error
            if action is FaultAction.HOLD:
                self._enter_hold(failure, self._failed_leaf_for_hold(step), now)
            else:
                self._begin_stop(now, RunOutcome.FAILED, True, failure)
        elif policy is OnError.SKIP:
            skip_issue = issue(
                "program.warning.step_skipped", step=_step_label(step), reason=failure.code
            )
            self._emit_log(skip_issue, now, step)
            if self._stop_after_active is None and self._state is RunState.RUNNING:
                self._advance(now)
            elif self._state is RunState.PAUSED and self._single_budget <= 0:
                return
        elif policy is OnError.HOLD:
            self._enter_hold(failure, self._failed_leaf_for_hold(step), now)
        else:
            self._begin_stop(now, RunOutcome.FAILED, True, failure)

    def _failed_leaf_for_hold(self, step: Step) -> Step | None:
        return None if isinstance(step, PromptStep) else step

    def _enter_hold(
        self,
        failure: Issue,
        retry_step: Step | None,
        now: int,
        *,
        keep_active: bool = False,
        role_id: str = "",
    ) -> None:
        already_hold = self._state is RunState.HOLD
        if not keep_active:
            self._active = None
            self._single_inflight = False
        if not already_hold:
            self._hold_prev_state = (
                self._state if self._state is RunState.PAUSED else RunState.RUNNING
            )
        self._state = RunState.HOLD
        self._hold_error = failure
        if not already_hold or self._held_step is None:
            self._held_step = retry_step
        self._hold_role_id = role_id or self._hold_role_id or _first_step_role(self._held_step)
        timeout_ms = self._doc.fault_policy.hold_timeout_ms
        if not already_hold:
            if self._doc.fault_policy.on_hold_timeout is FaultAction.STOP and timeout_ms > 0:
                self._hold_deadline_ns = now + timeout_ms * NS_PER_MS
            else:
                self._hold_deadline_ns = None
        eff_step = self._held_step if self._held_step is not None else retry_step
        label = _step_label(eff_step) if eff_step is not None else _failure_step_arg(failure)
        self._emit_log(issue("program.hold.entered", step=label, reason=failure.code), now)
        self._journal_entry("state", detail=self._state.value)

    # -- Event handlers ---------------------------------------------------------

    def _ev_timer(self, event: TimerEvent) -> None:
        now = self._now_ns
        if self._state is RunState.HOLD:
            if self._hold_deadline_ns is not None and now >= self._hold_deadline_ns:
                timeout_iss = issue(
                    "program.hold.timeout",
                    step=_step_label(self._held_step) if self._held_step else "hold",
                )
                self._begin_stop(now, RunOutcome.FAILED, True, timeout_iss)
            return
        if self._state is RunState.STOPPING:
            self._advance_cleanup(now)
            return
        active = self._active
        if active is not None and (self._state is not RunState.PAUSED or self._single_inflight):
            if self._timer_active_step(active, now):
                return
        self._advance(now)

    def _finish_stopped_active(self, now: int) -> bool:
        outcome = self._stop_after_active
        if outcome is None:
            return False
        self._stop_after_active = None
        self._begin_cleanup(now, outcome)
        return True

    def _timer_active_step(self, active: _Active, now: int) -> bool:
        if active.kind == "send":
            if active.deadline_ns is not None and now >= active.deadline_ns:
                if active.req_id is not None:
                    self._queue.append(Cancel(active.session_id, active.req_id))
                step = active.step
                self._active = None
                self._single_inflight = False
                if not self._finish_stopped_active(now):
                    self._handle_step_error(
                        step,
                        issue("program.error.step_timeout", step=_step_label(step)),
                        now,
                        exchange_error=True,
                    )
                return True
            return False
        if active.kind in ("settle", "wait_frame"):
            if active.deadline_ns is not None and now >= active.deadline_ns:
                step = active.step
                self._active = None
                self._single_inflight = False
                if not self._finish_stopped_active(now):
                    self._handle_step_error(
                        step,
                        issue("program.error.step_timeout", step=_step_label(step)),
                        now,
                        exchange_error=False,
                    )
                return True
            return False
        if active.kind == "wait":
            return self._timer_wait(active, now)
        if (
            active.kind == "prompt"
            and active.deadline_ns is not None
            and now >= active.deadline_ns
            and isinstance(active.step, PromptStep)
        ):
            self._on_prompt_timeout(active.step, now)
            return True
        return False

    def _timer_wait(self, active: _Active, now: int) -> bool:
        done = active.wait_end_ns is not None and now >= active.wait_end_ns
        expired = active.deadline_ns is not None and now >= active.deadline_ns
        if not done and expired:
            step = active.step
            self._active = None
            self._single_inflight = False
            if not self._finish_stopped_active(now):
                self._handle_step_error(
                    step,
                    issue("program.error.step_timeout", step=_step_label(step)),
                    now,
                    exchange_error=False,
                )
            return True
        if done:
            self._complete_active(now)
            return True
        if isinstance(active.step, WaitStep) and active.step.until:
            self._check_wait_until(active.step, now)
        return False

    def _check_wait_until(self, step: WaitStep, now: int) -> None:
        try:
            if self._eval_wait_until_bool(step):
                self._complete_active(now)
        except _ExprFailure as exc:
            self._active = None
            self._single_inflight = False
            self._handle_step_error(step, exc.issue, now, exchange_error=False)

    def _retry_budget_left(self, active: _Active, now: int) -> bool:
        return (
            active.attempt < active.retries
            and active.session_id in self._bmap.values()
            and (active.deadline_ns is None or now < active.deadline_ns)
            and self._stop_after_active is None
        )

    def _can_retry_send(self, active: _Active, now: int) -> bool:
        return self._state is RunState.RUNNING and self._retry_budget_left(active, now)

    def _emit_send_retry(self, active: _Active, now: int) -> None:
        step = active.step
        assert isinstance(step, SendStep)
        active.retry_pending = False
        active.attempt += 1
        remaining_ns = active.deadline_ns - now if active.deadline_ns is not None else None
        attempt_timeout_ms = self._attempt_timeout_ms(
            active.budget_ms, active.attempt, active.retries, remaining_ns
        )
        send_at = self._make_send_action(
            step.send,
            step.send.role,
            active.session_id,
            active.params,
            attempt_timeout_ms,
            None,
            step.id,
            False,
        )
        active.req_id = send_at.request_id
        self._queue.append(send_at)
        self._journal_entry(
            "retry", step_id=step.id, role=step.send.role, detail=str(active.attempt)
        )

    def _release_deferred_retry(self, now: int) -> bool:
        active = self._active
        if active is None or active.kind != "send" or not active.retry_pending:
            return False
        if not self._retry_budget_left(active, now):
            active.retry_pending = False
            active.req_id = None
            return False
        self._emit_send_retry(active, now)
        return True

    def _route_special_tx(self, event: TxDoneEvent, now: int) -> bool:
        if event.request_id in self._monitor_req_ids:
            self._ev_monitor_tx(event, now)
            return True
        if event.request_id in self._sample_req_owner:
            self._ev_sample_tx(event, now)
            return True
        return self._ev_branch_tx_done(event, now)

    def _ev_tx_done(self, event: TxDoneEvent) -> None:
        now = self._now_ns
        if self._state is RunState.STOPPING:
            self._on_cleanup_tx(event, now)
            return
        self._note_first_tx_stamp(event)
        if self._route_special_tx(event, now):
            return
        active = self._active
        if active is None or active.kind != "send" or active.req_id != event.request_id:
            return
        step = active.step
        assert isinstance(step, SendStep)
        if event.error == "disconnected":
            self._on_disconnected_main_tx(active.session_id, step, now)
            return
        if active.deadline_ns is not None and now >= active.deadline_ns:
            self._active = None
            self._single_inflight = False
            if self._stop_after_active is not None:
                outcome = self._stop_after_active
                self._stop_after_active = None
                self._begin_cleanup(now, outcome)
                return
            self._handle_step_error(
                step,
                issue("program.error.step_timeout", step=_step_label(step)),
                now,
                exchange_error=True,
            )
            return
        if event.status is TxOutcome.ANSWERED:
            self._accepted_request_id = event.request_id
            for key, val in event.values.items():
                self._ext[f"{step.send.role}.{step.send.command}.{key}"] = val
            self._record_response_series(step.send.role, step.send.command, event.values, now)
            self._journal_entry(
                "tx", step_id=step.id, role=step.send.role, detail=event.status.value
            )
            self._check_guards(now)
            if self._is_stopped_or_cleaning():
                return
            self._complete_active(now)
            return
        self._failed_send_tail(active, step, event, now)

    def _failed_send_tail(
        self, active: _Active, step: SendStep, event: TxDoneEvent, now: int
    ) -> None:
        if self._can_retry_send(active, now):
            self._emit_send_retry(active, now)
            return
        if self._state is RunState.PAUSED and self._retry_budget_left(active, now):
            active.retry_pending = True
            active.req_id = None
            return
        self._active = None
        self._single_inflight = False
        if self._stop_after_active is not None:
            outcome = self._stop_after_active
            self._stop_after_active = None
            self._begin_cleanup(now, outcome)
            return
        self._handle_step_error(
            step,
            issue("program.error.tx_failed", step=_step_label(step), status=event.status.value),
            now,
            exchange_error=True,
        )

    def _ev_value(self, event: ValueEvent) -> None:
        for key, val in event.values.items():
            self._ext[key] = val
        self._journal_entry("values", detail=str(len(event.values)))
        self._record_value_event_series(event.values, event.at_ns or self._now_ns)
        self._check_guards(self._now_ns)
        if self._state in (RunState.STOPPING, RunState.FINISHED) or self._cleanup_started:
            return
        if self._state is RunState.PAUSED:
            if self._single_inflight and self._active is not None and self._active.kind == "settle":
                self._check_settles(self._now_ns)
            return
        active = self._active
        if active is not None and active.kind == "wait" and isinstance(active.step, WaitStep):
            if active.step.until:
                self._check_wait_until(active.step, self._now_ns)
            return
        self._advance(self._now_ns)

    def _ev_pause(self, event: PauseCommand) -> None:
        if self._state is not RunState.RUNNING:
            return
        self._state = RunState.PAUSED
        self._paused_at_ns = self._now_ns
        self._yield_ns = None
        self._journal_entry("state", detail=self._state.value)

    def _ev_resume(self, event: ResumeCommand) -> None:
        if self._state is not RunState.PAUSED:
            return
        now = self._now_ns
        delta = max(0, now - (self._paused_at_ns or now))
        self._shift_frozen_deadlines(delta)
        self._resume_w27_deadlines(delta, now)
        for frame in self._stack:
            if frame.grid is not None:
                frame.grid.reanchor(now)
                frame.wake_ns = None
                frame.notified_wake = None
        self._paused_at_ns = None
        self._single_budget = 0
        self._single_inflight = False
        self._state = RunState.RUNNING
        self._journal_entry("state", detail=self._state.value)
        self._release_deferred_retry(now)
        self._advance(now)

    def _shift_frozen_deadlines(self, delta: int) -> None:
        if delta <= 0:
            return
        active = self._active
        if active is not None and active.kind in ("send", "wait"):
            if active.deadline_ns is not None:
                active.deadline_ns += delta
            if active.wait_end_ns is not None:
                active.wait_end_ns += delta

    def _ev_step_once(self, event: StepOnceCommand) -> None:
        if self._state is not RunState.PAUSED:
            return
        self._single_budget = 0
        if (
            self._active is not None
            and self._active.kind == "parallel"
            and self._parallel is not None
        ):
            self._step_active_parallel_paused(self._parallel, self._now_ns)
            return
        if self._active is not None:
            if self._release_deferred_retry(self._now_ns):
                self._single_inflight = True
            return
        self._single_inflight = False
        self._single_budget = 1
        self._advance(self._now_ns)
        self._single_budget = 0
        if self._active is None:
            self._single_inflight = False

    def _ev_stop(self, event: StopCommand) -> None:
        now = self._now_ns
        if self._state is RunState.STOPPING:
            # E25: second Stop never abandons cleanup (explicit confirmed abandon only).
            return
        if (
            not event.emergency
            and self._stop_after_active is None
            and self._active is not None
            and self._active.kind == "send"
            and self._active.req_id is not None
        ):
            self._stop_after_active = RunOutcome.STOPPED
            self._stack.clear()
            return
        emergency = (
            event.emergency
            or self._stop_after_active is not None
            or self._active is not None
            and self._active.kind == "send"
        )
        if (
            self._active is not None
            and self._active.kind == "send"
            and self._active.req_id is not None
            and emergency
        ):
            self._queue.append(Cancel(self._active.session_id, self._active.req_id))
        self._stop_after_active = None
        self._stack.clear()
        self._active = None
        self._single_inflight = False
        self._begin_stop(now, RunOutcome.STOPPED, True, None)

    def _ev_hold(self, event: HoldCommand) -> None:
        if self._state not in (RunState.RUNNING, RunState.PAUSED):
            return
        self._enter_hold(
            issue("program.hold.timeout", step="manual"),
            None,
            self._now_ns,
            keep_active=True,
        )

    def _ev_hold_decision(self, event: HoldDecisionEvent) -> None:
        if self._state is not RunState.HOLD:
            return
        now = self._now_ns
        if event.choice is HoldChoice.STOP:
            self._begin_stop(now, RunOutcome.FAILED, True, self._hold_error)
            return
        retry = self._held_step if event.choice is HoldChoice.RETRY else None
        next_state = self._hold_prev_state
        self._hold_deadline_ns = None
        self._held_step = None
        self._hold_error = None
        self._hold_role_id = ""
        self._state = next_state
        self._journal_entry("state", detail=self._state.value)
        if retry is not None:
            if self._state is RunState.PAUSED:
                self._state = RunState.RUNNING
            self._dispatch_leaf(retry, now)
        self._advance(now)

    def _ev_prompt_answer(self, event: PromptAnswerEvent) -> None:
        active = self._active
        if active is None or active.kind != "prompt" or active.prompt_id != event.prompt_id:
            if self._ev_branch_prompt_answer(event):
                return
            return
        step = active.step
        assert isinstance(step, PromptStep)
        self._active = None
        self._single_inflight = False
        self._journal_entry("answer", step_id=step.id, detail=repr(event.value))
        try:
            if step.variable:
                self._set_var(step.variable, event.value, step)
        except _ExprFailure as exc:
            self._handle_step_error(step, exc.issue, self._now_ns, exchange_error=False)
            return
        self._advance(self._now_ns)

    def _on_prompt_timeout(self, step: PromptStep, now: int) -> None:
        self._active = None
        self._single_inflight = False
        on_timeout = step.on_timeout or OnTimeout.CONTINUE
        if on_timeout is OnTimeout.CONTINUE:
            self._journal_entry("step", step_id=step.id, detail="prompt_timeout_continue")
            self._advance(now)
        elif on_timeout is OnTimeout.HOLD:
            self._enter_hold(
                issue("program.hold.timeout", step=_step_label(step)),
                None,
                now,
            )
        else:
            self._begin_stop(
                now,
                RunOutcome.FAILED,
                True,
                issue("program.error.step_timeout", step=_step_label(step)),
            )

    def _role_id_for_session(self, session_id: str) -> str:
        for rid, sid in self._bmap.items():
            if sid == session_id:
                return rid
        return ""

    def _step_for_session(self, session_id: str) -> Step | None:
        active = self._active
        if active is not None and active.kind in ("send", "settle"):
            if active.session_id == session_id:
                return active.step
            if isinstance(active.step, SettleStep) and isinstance(active.step.sample, SendSpec):
                if self._bmap.get(active.step.sample.role) == session_id:
                    return active.step
        for prun in self._iter_paruns():
            for b in prun.branches:
                ba = b.active
                if ba is not None and ba.session_id == session_id and ba.kind in ("send", "settle"):
                    return prun.step
        return None

    def _on_disconnected_main_tx(self, session_id: str, step: Step, now: int) -> None:
        self._disconnected_sessions.add(session_id)
        self._active = None
        self._single_inflight = False
        if self._stop_after_active is not None:
            outcome = self._stop_after_active
            self._stop_after_active = None
            self._begin_cleanup(now, outcome)
            return
        self._handle_disconnect_error(step, session_id, now)

    def _handle_disconnect_error(self, step: Step, session_id: str, now: int) -> None:
        failure = issue("program.error.tx_failed", step=_step_label(step), status="disconnected")
        self._last_error = failure
        if self._doc.fault_policy.on_disconnect is FaultAction.STOP:
            self._begin_stop(now, RunOutcome.FAILED, True, failure)
        else:
            role_id = (
                step.send.role
                if isinstance(step, SendStep)
                else self._role_id_for_session(session_id)
            )
            self._enter_hold(failure, self._failed_leaf_for_hold(step), now, role_id=role_id)

    def _check_reconnect_deadlines(self, now: int) -> None:
        if not self._reconnect_deadlines:
            return
        for sid, dl in list(self._reconnect_deadlines.items()):
            if (
                now >= dl
                and sid in self._disconnected_sessions
                and sid not in self._reconnect_expired_logged
            ):
                self._reconnect_expired_logged.add(sid)
                self._journal_entry("reconnect_timeout", detail=sid)
                self._emit_log(issue("program.hold.reconnect_expired", session=sid), now)

    def _ev_session_state(self, event: SessionStateEvent) -> None:
        now = self._now_ns
        sid = event.session_id
        if not sid or sid not in self._bmap.values():
            return
        if event.state == "open":
            self._on_session_open(sid, now)
        elif event.state in ("reconnecting", "failed", "stuck", "closed"):
            self._on_session_down(sid, event.state, now)

    def _on_session_open(self, sid: str, now: int) -> None:
        was_down = sid in self._disconnected_sessions
        self._disconnected_sessions.discard(sid)
        self._reconnect_deadlines.pop(sid, None)
        self._reconnect_expired_logged.discard(sid)
        self._journal_entry("session_state", detail=f"{sid}:open")
        if was_down and self._state is RunState.HOLD:
            self._emit_log(issue("program.hold.reconnected", session=sid), now)
            self._journal_entry("session_reconnected", detail=sid)
        if self._state is RunState.STOPPING:
            self._advance_cleanup(now)

    def _on_session_down(self, sid: str, state: str, now: int) -> None:
        self._disconnected_sessions.add(sid)
        for ms in self._monitors:
            if ms.session_id == sid and ms.req_id is not None:
                self._monitor_req_ids.pop(ms.req_id, None)
                ms.req_id = None
                ms.deadline_ns = None
        if self._cleanup_started or self._state in (RunState.STOPPING, RunState.FINISHED):
            if state != "reconnecting":
                for cr in self._current_stage():
                    if cr.session_id == sid and not cr.done and cr.reconnect_attempts >= 1:
                        self._finish_cleanup_block(cr, True, now, unreachable=True)
                self._advance_cleanup(now)
            return
        if self._doc.fault_policy.reconnect_wait_ms > 0 and sid not in self._reconnect_deadlines:
            self._reconnect_deadlines[sid] = (
                now + self._doc.fault_policy.reconnect_wait_ms * NS_PER_MS
            )
        self._journal_entry("session_state", detail=f"{sid}:{state}")
        if self._state is RunState.HOLD:
            return
        retry_step = self._held_step if self._held_step is not None else self._step_for_session(sid)
        role_id = self._role_id_for_session(sid)
        failure = issue(
            "program.error.tx_failed",
            step=_step_label(retry_step) if retry_step is not None else (role_id or sid),
            status=state,
        )
        if self._doc.fault_policy.on_disconnect is FaultAction.STOP:
            self._last_error = failure
            self._begin_stop(now, RunOutcome.FAILED, True, failure)
        else:
            # Retire outstanding exchanges before a retry can reuse this session.
            self._queue.append(Cancel(sid))
            self._enter_hold(failure, retry_step, now, role_id=role_id)

    def _ev_rebind_role(self, event: RebindRoleEvent) -> None:
        now = self._now_ns
        role = self._doc.role(event.role_id)
        if (
            self._state is not RunState.HOLD
            or role is None
            or not event.session_id
            or not event.compatible
        ):
            reason = event.reason or (
                "incompatible" if not event.compatible else "not_hold_or_role"
            )
            self._journal_entry("rebind_refused", role=event.role_id, detail=reason)
            self._emit_log(
                issue("program.hold.rebind_refused", role=event.role_id, reason=reason),
                now,
            )
            return
        old_sid = self._bmap.get(event.role_id, "")
        new_sid = event.session_id
        pin = event.pin
        if not pin.digest and not pin.default_timeout_ms and old_sid in self._pins:
            pin = self._pins[old_sid]
        self._bmap[event.role_id] = new_sid
        pins = dict(self._pins)
        pins[new_sid] = pin
        self._pins = MappingProxyType(pins)
        self._disconnected_sessions.discard(new_sid)
        self._reconnect_deadlines.pop(old_sid, None)
        self._reconnect_deadlines.pop(new_sid, None)
        self._reconnect_expired_logged.discard(new_sid)
        for ms in self._monitors:
            if ms.spec.send.role == event.role_id:
                if ms.req_id is not None:
                    self._monitor_req_ids.pop(ms.req_id, None)
                ms.session_id = new_sid
                ms.req_id = None
                ms.deadline_ns = None
                ms.misses = 0
                ms.grid.reanchor(now)
                ms.last_sample_ns = now
        self._journal_entry("rebind", role=event.role_id, detail=f"{old_sid}->{new_sid}")
        self._emit_log(
            issue(
                "program.hold.rebound",
                role=event.role_id,
                old_session=old_sid,
                new_session=new_sid,
            ),
            now,
        )

    # -- Stop and cleanup (A45, E24, E25, ES 8.2, ES 8.3) ------------------------

    def _begin_stop(
        self,
        now: int,
        outcome: RunOutcome,
        emergency: bool,
        failure: Issue | None,
    ) -> None:
        if self._state is RunState.STOPPING or self._state is RunState.FINISHED:
            return
        del emergency
        self._final_outcome = outcome
        self._final_error = failure or self._final_error
        self._active = None
        self._single_inflight = False
        self._stack.clear()
        self._begin_cleanup(now, outcome)

    def _begin_cleanup(self, now: int, outcome: RunOutcome) -> None:
        if self._cleanup_started or self._state is RunState.FINISHED:
            return
        self._cleanup_started = True
        self._hold_deadline_ns = None
        self._hold_role_id = ""
        self._reconnect_deadlines.clear()
        self._parallel = None
        self._sample_req_owner.clear()
        self._monitor_req_ids.clear()
        for ms in self._monitors:
            ms.req_id = None
            ms.deadline_ns = None
        self._final_outcome = outcome
        self._state = RunState.STOPPING
        self._journal_entry("state", detail=self._state.value)
        self._emit_log(issue("program.cleanup.started"), now)
        for sid in sorted(set(self._bmap.values())):
            self._queue.append(Cancel(sid))

        roles_with_blocks: dict[int, list[_CleanupRun]] = {}
        for role in self._doc.roles:
            block = role.cleanup
            if block is None or not block.steps or not self._sent_any:
                self._verdicts[role.id] = CleanupVerdict.NOT_NEEDED
                continue
            role_sid = _session_for(role.id, self._bmap)
            if role_sid is None:
                self._verdicts[role.id] = CleanupVerdict.NOT_REACHABLE
                self._emit_log(issue("program.cleanup.failed", role=role.id), now)
                continue
            cr = _CleanupRun(role=role, block=block, session_id=role_sid, deadline_ns=0)
            roles_with_blocks.setdefault(block.stage, []).append(cr)

        self._cleanup_stages = [roles_with_blocks[k] for k in sorted(roles_with_blocks)]
        self._cleanup_stage_idx = 0
        self._start_cleanup_stage(now)

    def _current_stage(self) -> list[_CleanupRun]:
        if 0 <= self._cleanup_stage_idx < len(self._cleanup_stages):
            return self._cleanup_stages[self._cleanup_stage_idx]
        return []

    def _start_cleanup_stage(self, now: int) -> None:
        while self._cleanup_stage_idx < len(self._cleanup_stages):
            stage = self._current_stage()
            for cr in stage:
                if not cr.done:
                    cr.deadline_ns = now + cr.block.deadline_ms * NS_PER_MS
                    if cr.session_id in self._disconnected_sessions:
                        if cr.reconnect_attempts == 0:
                            cr.reconnect_attempts += 1
                            self._queue.append(ReconnectSession(cr.session_id, cr.role.id))
                            self._journal_entry(
                                "cleanup_reconnect", role=cr.role.id, detail=cr.session_id
                            )
                    else:
                        self._cleanup_advance(cr, now)
            if all(cr.done for cr in stage):
                self._cleanup_stage_idx += 1
                continue
            return
        self._finish_run(now)

    def _cleanup_wake_ns(self) -> int | None:
        values: list[int] = []
        for cr in self._current_stage():
            if cr.done:
                continue
            values.append(cr.deadline_ns)
            if cr.wait_end_ns is not None:
                values.append(cr.wait_end_ns)
        return min(values) if values else None

    def _cleanup_advance(self, cr: _CleanupRun, now: int) -> None:
        if cr.session_id in self._disconnected_sessions:
            return
        steps = cr.block.steps
        guard = 0
        while not cr.done and cr.req_id is None and cr.wait_end_ns is None:
            guard += 1
            if guard > MAX_STEPS:
                cr.failed = True
                break
            if now >= cr.deadline_ns or cr.pos >= len(steps):
                self._finish_cleanup_block(cr, cr.failed or now >= cr.deadline_ns, now)
                return
            step = steps[cr.pos]
            cr.pos += 1
            if not step.enabled:
                continue
            if isinstance(step, SendStep):
                sid = cr.session_id
                spec = step.send
                role_id = cr.role.id
                pin = _pin_for_session(sid, self._pins)
                timeout_ms = resolve_timeout_ms(
                    spec.timeout_ms, self._doc.role(cr.role.id), pin.default_timeout_ms
                )
                try:
                    params = self._eval_send_params(spec, step)
                except _ExprFailure:
                    params = dict(spec.params)
                    cr.failed = True
                send_at = self._make_send_action(
                    spec, role_id, sid, params, timeout_ms, now, step.id, True
                )
                self._queue.append(send_at)
                self._journal_entry(
                    "cleanup_send", step_id=step.id, role=cr.role.id, detail=spec.command
                )
                if send_at.expect_response:
                    cr.req_id = send_at.request_id
                else:
                    continue
            elif isinstance(step, WaitStep):
                duration = step.duration_ms or 0
                if duration <= 0:
                    continue
                cr.wait_end_ns = now + duration * NS_PER_MS
            elif isinstance(step, LogStep):
                self._queue.append(Log(message=step.message, at_ns=now, step_id=step.id))
                self._journal_entry(
                    "cleanup_log", step_id=step.id, role=cr.role.id, detail=step.message
                )

    def _finish_cleanup_block(
        self, cr: _CleanupRun, failed: bool, now: int, *, unreachable: bool = False
    ) -> None:
        if cr.done:
            return
        cr.done = True
        if failed:
            cr.failed = True
            if cr.req_id is not None:
                self._queue.append(Cancel(cr.session_id, cr.req_id))
            self._verdicts[cr.role.id] = (
                CleanupVerdict.NOT_REACHABLE if unreachable else CleanupVerdict.FAILED
            )
            start = max(0, cr.pos - 1)
            unconfirmed = tuple(
                st.send.command
                for st in cr.block.steps[start:]
                if isinstance(st, SendStep) and st.enabled
            )
            self._unconfirmed[cr.role.id] = unconfirmed
            self._journal_entry(
                "cleanup_unconfirmed",
                role=cr.role.id,
                detail=",".join(unconfirmed) or "none",
            )
            code = "program.cleanup.unreachable" if unreachable else "program.cleanup.failed"
            self._emit_log(issue(code, role=cr.role.id), now)
        else:
            self._verdicts[cr.role.id] = CleanupVerdict.DONE
        cr.req_id = None
        cr.wait_end_ns = None
        self._journal_entry(
            "cleanup_verdict", role=cr.role.id, detail=self._verdicts[cr.role.id].value
        )

    def _advance_cleanup(self, now: int) -> None:
        stage = self._current_stage()
        for cr in stage:
            if cr.done:
                continue
            if cr.wait_end_ns is not None and now >= cr.wait_end_ns:
                cr.wait_end_ns = None
            if now >= cr.deadline_ns:
                unreachable = cr.session_id in self._disconnected_sessions
                self._finish_cleanup_block(cr, True, now, unreachable=unreachable)
            elif cr.session_id not in self._disconnected_sessions:
                self._cleanup_advance(cr, now)
        if all(cr.done for cr in stage):
            self._cleanup_stage_idx += 1
            self._start_cleanup_stage(now)

    def _on_cleanup_tx(self, event: TxDoneEvent, now: int) -> None:
        for cr in self._current_stage():
            if not cr.done and cr.req_id == event.request_id:
                cr.req_id = None
                if event.status is TxOutcome.ANSWERED:
                    self._accepted_request_id = event.request_id
                else:
                    cr.failed = True
                self._advance_cleanup(now)
                return

    def _ev_abandon_cleanup(self, event: AbandonCleanupEvent) -> None:
        if self._state is not RunState.STOPPING:
            return
        now = self._now_ns
        for cr in self._current_stage():
            if not cr.done:
                self._finish_cleanup_block(cr, True, now)
        for runs in self._cleanup_stages[self._cleanup_stage_idx + 1 :]:
            for cr in runs:
                if cr.role.id not in self._verdicts:
                    self._verdicts[cr.role.id] = CleanupVerdict.FAILED
                    self._unconfirmed[cr.role.id] = tuple(
                        st.send.command
                        for st in cr.block.steps
                        if isinstance(st, SendStep) and st.enabled
                    )
        self._finish_run(now)

    def _finish_run(self, now: int) -> None:
        if self._state is RunState.FINISHED:
            return
        self._state = RunState.FINISHED
        self._outcome = self._final_outcome
        for role in self._doc.roles:
            self._verdicts.setdefault(role.id, CleanupVerdict.NOT_NEEDED)
        done = Done(
            outcome=self._outcome,
            at_ns=now,
            verdicts=dict(self._verdicts),
            error=self._final_error,
        )
        self._journal_entry("done", detail=self._outcome.value)
        self._queue.append(done)

    # -- W27 parallel / settle / wait_frame / monitor / guard helpers -------------

    def _iter_paruns(self) -> Iterator[_ParallelRun]:
        if self._parallel is None:
            return
        stack: list[_ParallelRun] = [self._parallel]
        seen: set[int] = set()
        while stack:
            pr = stack.pop()
            if id(pr) in seen:
                continue
            seen.add(id(pr))
            yield pr
            for b in pr.branches:
                if b.parallel is not None:
                    stack.append(b.parallel)

    def _iter_parallel_pairs(self) -> Iterator[tuple[_ParallelRun, _Scope]]:
        for pr in self._iter_paruns():
            for b in pr.branches:
                yield pr, b

    def _iter_branch_scopes(self) -> Iterator[_Scope]:
        for _pr, b in self._iter_parallel_pairs():
            yield b

    def _scope_with(self, scope: _Scope | None) -> dict[str, Value]:
        merged: dict[str, Value] = dict(self._ext)
        if scope is not None:
            merged.update(scope.ext)
        merged.update(self._vars)
        return merged

    def _step_sessions(self, steps: tuple[Step, ...]) -> set[str]:
        sids: set[str] = set()
        stack: list[Step] = list(steps)
        while stack:
            node = stack.pop()
            if isinstance(node, SendStep):
                sid = _session_for(node.send.role, self._bmap)
                if sid is not None:
                    sids.add(sid)
            elif isinstance(node, LoopStep):
                stack.extend(node.steps)
            elif isinstance(node, IfStep):
                stack.extend(node.then_steps)
                stack.extend(node.else_steps)
            elif isinstance(node, ParallelStep):
                for br in node.branches:
                    stack.extend(br.steps)
            elif isinstance(node, SettleStep) and isinstance(node.sample, SendSpec):
                sid = _session_for(node.sample.role, self._bmap)
                if sid is not None:
                    sids.add(sid)
            elif isinstance(node, WaitFrameStep):
                rid, _cid = node.target()
                sid = _session_for(rid, self._bmap)
                if sid is not None:
                    sids.add(sid)
        return sids

    def _start_parallel(self, step: ParallelStep, now: int, parent_scope: _Scope | None) -> None:
        common_at = now + self._parallel_lead_ns
        b_scopes = [
            _Scope(
                stack=[_Frame(steps=b.steps)] if b.steps else [],
                common_at_ns=common_at,
            )
            for b in step.branches
        ]
        prun = _ParallelRun(
            step=step,
            is_main=parent_scope is None,
            branches=b_scopes,
            start_ns=now,
            deadline_ns=now + step.timeout_ms * NS_PER_MS,
            common_at_ns=common_at,
            parent_scope=parent_scope,
        )
        paused_launch = self._state is RunState.PAUSED
        if parent_scope is None:
            self._parallel = prun
            self._active = _Active(kind="parallel", step=step, deadline_ns=prun.deadline_ns)
        else:
            parent_scope.parallel = prun
        for sid in self._step_sessions(tuple(s for br in step.branches for s in br.steps)):
            self._monitor_hold_until[sid] = max(self._monitor_hold_until.get(sid, 0), common_at)
        self._journal_entry("parallel_start", step_id=step.id, detail=str(len(step.branches)))
        if paused_launch and parent_scope is None:
            self._step_active_parallel_paused(prun, now)
        else:
            self._drive_parallel(prun, now)

    def _parallel_attached(self, prun: _ParallelRun) -> bool:
        if prun.is_main:
            return self._parallel is prun
        ps = prun.parent_scope
        return ps is not None and ps.parallel is prun

    def _is_terminal_or_cleaning(self) -> bool:
        return self._cleanup_started or self._state in (
            RunState.STOPPING,
            RunState.FINISHED,
            RunState.IDLE,
        )

    def _is_stopped_or_cleaning(self) -> bool:
        return self._cleanup_started or self._state in (RunState.STOPPING, RunState.FINISHED)

    def _is_running(self) -> bool:
        return self._state is RunState.RUNNING

    def _branch_timers_live(self) -> bool:
        return self._state is RunState.RUNNING or (
            self._state is RunState.PAUSED and self._single_inflight
        )

    def _drive_parallel_one_branch(self, prun: _ParallelRun, b: _Scope, now: int) -> bool:
        if b.active is not None:
            self._scope_service_active(prun, b, now)
        if self._is_stopped_or_cleaning():
            return False
        if b.parallel is not None and not self._parallel_attached(b.parallel):
            b.parallel = None
        if b.parallel is not None:
            self._drive_parallel(b.parallel, now)
        if self._is_stopped_or_cleaning():
            return False
        if self._is_running() and not b.done and not b.failed and not b.cancelling:
            self._scope_advance(b, now)
            if not self._is_running() or self._is_stopped_or_cleaning():
                return False
        return True

    def _drive_parallel(self, prun: _ParallelRun, now: int) -> None:
        if self._is_terminal_or_cleaning() or not self._parallel_attached(prun):
            return
        for b in prun.branches:
            if not self._drive_parallel_one_branch(prun, b, now):
                return
        self._check_parallel_terminal(prun, now)

    def _step_active_parallel_paused(self, prun: _ParallelRun, now: int) -> None:
        for b in prun.branches:
            if b.done or b.failed or b.cancelling:
                continue
            if b.parallel is not None:
                self._step_active_parallel_paused(b.parallel, now)
            elif b.active is None:
                self._scope_advance(b, now, paused_step=True)
        self._check_parallel_terminal(prun, now)

    def _scope_service_send_timeout(
        self, scope: _Scope, active: _Active, prun: _ParallelRun, now: int
    ) -> None:
        if not self._branch_timers_live():
            return
        if active.deadline_ns is not None and now >= active.deadline_ns:
            if active.req_id is not None:
                self._queue.append(Cancel(active.session_id, active.req_id))
            scope.active = None
            if scope.cancelling or prun.failing:
                scope.done = True
            else:
                self._scope_handle_error(
                    scope,
                    active.step,
                    issue("program.error.step_timeout", step=_step_label(active.step)),
                    now,
                )

    def _scope_service_wait(
        self, prun: _ParallelRun, scope: _Scope, active: _Active, now: int
    ) -> None:
        del prun
        step = active.step
        if scope.cancelling:
            scope.active = None
            scope.done = True
            return
        if not self._is_running():
            return
        done = active.wait_end_ns is not None and now >= active.wait_end_ns
        expired = active.deadline_ns is not None and now >= active.deadline_ns
        if not done and expired:
            scope.active = None
            self._scope_handle_error(
                scope, step, issue("program.error.step_timeout", step=_step_label(step)), now
            )
            return
        if done:
            scope.active = None
            self._scope_advance(scope, now)
            return
        if isinstance(step, WaitStep) and step.until:
            try:
                if self._eval_wait_until_bool(step, scope=self._scope_with(scope)):
                    scope.active = None
                    self._scope_advance(scope, now)
            except _ExprFailure as exc:
                scope.active = None
                self._scope_handle_error(scope, step, exc.issue, now)

    def _scope_service_prompt(self, scope: _Scope, active: _Active, now: int) -> None:
        step = active.step
        if scope.cancelling:
            scope.active = None
            scope.done = True
            return
        if not self._branch_timers_live():
            return
        if not (
            isinstance(step, PromptStep)
            and active.deadline_ns is not None
            and now >= active.deadline_ns
        ):
            return
        scope.active = None
        on_timeout = step.on_timeout or OnTimeout.CONTINUE
        if on_timeout is OnTimeout.CONTINUE:
            self._journal_entry("step", step_id=step.id, detail="prompt_timeout_continue")
            self._scope_advance(scope, now)
        else:
            self._scope_handle_error(
                scope, step, issue("program.error.step_timeout", step=_step_label(step)), now
            )

    def _scope_service_settle(
        self, prun: _ParallelRun, scope: _Scope, active: _Active, now: int
    ) -> None:
        step = active.step
        if scope.cancelling:
            self._clear_settle_sample(active)
            scope.active = None
            scope.done = True
            return
        if not self._branch_timers_live():
            return
        if active.deadline_ns is not None and now >= active.deadline_ns:
            self._clear_settle_sample(active)
            scope.active = None
            self._scope_handle_error(
                scope, step, issue("program.error.step_timeout", step=_step_label(step)), now
            )
            return
        if not prun.failing and isinstance(step, SettleStep):
            self._drive_one_settle_sample(active, scope, now)
            self._check_one_settle(active, scope, now)

    def _scope_service_active(self, prun: _ParallelRun, scope: _Scope, now: int) -> None:
        active = scope.active
        if active is None:
            return
        if active.kind == "send":
            self._scope_service_send_timeout(scope, active, prun, now)
        elif active.kind == "wait":
            self._scope_service_wait(prun, scope, active, now)
        elif active.kind == "prompt":
            self._scope_service_prompt(scope, active, now)
        elif active.kind == "settle":
            self._scope_service_settle(prun, scope, active, now)
        elif active.kind == "wait_frame":
            if scope.cancelling:
                scope.active = None
                scope.done = True
            elif (
                self._branch_timers_live()
                and active.deadline_ns is not None
                and now >= active.deadline_ns
            ):
                scope.active = None
                self._scope_handle_error(
                    scope,
                    active.step,
                    issue("program.error.step_timeout", step=_step_label(active.step)),
                    now,
                )

    def _session_for_role(self, role_id: str) -> str:
        return self._bmap.get(role_id, "")

    def _clear_settle_sample(self, active: _Active) -> None:
        if active.sample_req_id is not None:
            rid = active.sample_req_id
            self._sample_req_owner.pop(rid, None)
            sid = active.session_id
            if (
                not sid
                and isinstance(active.step, SettleStep)
                and isinstance(active.step.sample, SendSpec)
            ):
                sid = _session_for(active.step.sample.role, self._bmap) or ""
            if sid:
                self._queue.append(Cancel(sid, rid))
            active.sample_req_id = None

    def _cancel_scope_non_send(self, scope: _Scope) -> None:
        a = scope.active
        if a is not None and a.kind != "send":
            if a.kind == "settle":
                self._clear_settle_sample(a)
            scope.active = None

    def _cancel_scope_sends(self, scope: _Scope) -> None:
        a = scope.active
        if a is not None and a.kind == "send" and a.req_id is not None:
            self._queue.append(Cancel(a.session_id, a.req_id))
            scope.active = None
        if a is not None and a.kind == "settle":
            self._clear_settle_sample(a)
            scope.active = None

    def _cancel_prun_branches(self, prun: _ParallelRun, *, cancel_inflight: bool) -> None:
        for b in prun.branches:
            if b.done:
                continue
            b.cancelling = True
            if cancel_inflight:
                self._cancel_scope_sends(b)
                self._cancel_scope_non_send(b)
            else:
                self._cancel_scope_non_send(b)
            if b.parallel is not None:
                self._cancel_prun_branches(b.parallel, cancel_inflight=cancel_inflight)
            if b.active is None and b.parallel is None:
                b.done = True

    def _check_parallel_terminal(self, prun: _ParallelRun, now: int) -> None:
        if self._cleanup_started or self._state in (RunState.STOPPING, RunState.FINISHED):
            return
        if not self._parallel_attached(prun):
            return
        if any(b.failed for b in prun.branches) and not prun.failing:
            prun.failing = True
            for b in prun.branches:
                if b.failed and b.failure is not None:
                    prun.failure = b.failure
                    break
            self._cancel_prun_branches(prun, cancel_inflight=False)
        if self._branch_timers_live() and now >= prun.deadline_ns:
            self._cancel_prun_branches(prun, cancel_inflight=True)
            iss = prun.failure or issue("program.error.step_timeout", step=_step_label(prun.step))
            self._finish_parallel(prun, False, iss, now)
            return
        if prun.failing:
            if all(b.done or (b.active is None and b.parallel is None) for b in prun.branches):
                iss = prun.failure or issue(
                    "program.error.step_timeout", step=_step_label(prun.step)
                )
                self._finish_parallel(prun, False, iss, now)
            return
        if prun.step.join is JoinMode.ANY:
            if any(b.done and not b.failed for b in prun.branches):
                self._cancel_prun_branches(prun, cancel_inflight=True)
                self._finish_parallel(prun, True, None, now)
            return
        if all(b.done and not b.failed for b in prun.branches):
            self._finish_parallel(prun, True, None, now)

    def _measure_skew(self, prun: _ParallelRun, now: int) -> Issue | None:
        stamps = [b.first_tx_ns for b in prun.branches if b.first_tx_ns is not None]
        if len(stamps) < 2:
            return None
        skew_ns = int(max(stamps) - min(stamps))
        self._skew_ns_by_step[prun.step.id] = skew_ns
        self._journal_entry("skew", step_id=prun.step.id, detail=str(skew_ns))
        limit_ms = prun.step.max_skew_ms
        if limit_ms is not None and skew_ns > limit_ms * NS_PER_MS:
            self._emit_log(
                issue(
                    "program.warning.skew_exceeded",
                    step=_step_label(prun.step),
                    skew_ms=f"{skew_ns / NS_PER_MS:.3f}",
                    limit=limit_ms,
                ),
                now,
            )
            if prun.step.on_error in (OnError.HOLD, OnError.STOP):
                return issue(
                    "program.error.tx_failed", step=_step_label(prun.step), status="skew_exceeded"
                )
        return None

    def _finish_parallel(
        self, prun: _ParallelRun, success: bool, failure: Issue | None, now: int
    ) -> None:
        if prun.is_main:
            if self._parallel is not prun:
                return
            self._parallel = None
        else:
            ps = prun.parent_scope
            if ps is None or ps.parallel is not prun:
                return
            ps.parallel = None
        self._drop_parallel_sample_map(prun)

        skew_failure = self._measure_skew(prun, now)
        if skew_failure is not None and success:
            success = False
            failure = skew_failure

        if prun.is_main:
            if self._active is not None and self._active.kind == "parallel":
                self._active = None
            if success:
                self._complete_active(now)
                return
            self._active = None
            self._single_inflight = False
            if failure is not None:
                self._handle_step_error(prun.step, failure, now, exchange_error=False)
            return
        scope = prun.parent_scope
        if scope is None or scope.done:
            return
        if success:
            self._scope_advance(scope, now)
            return
        iss = failure or issue("program.error.step_timeout", step=_step_label(prun.step))
        self._scope_handle_error(scope, prun.step, iss, now)

    def _drop_parallel_sample_map(self, prun: _ParallelRun) -> None:
        branch_ids = {id(b) for b in prun.branches}
        for rid, owner in list(self._sample_req_owner.items()):
            if owner is not None and id(owner) in branch_ids:
                self._sample_req_owner.pop(rid, None)

    def _scope_handle_error(self, scope: _Scope, step: Step, failure: Issue, now: int) -> None:
        self._last_error = failure
        if step.on_error is OnError.SKIP:
            skip_issue = issue(
                "program.warning.step_skipped", step=_step_label(step), reason=failure.code
            )
            self._emit_log(skip_issue, now, step)
            scope.active = None
            return
        scope.active = None
        scope.failed = True
        scope.failure = failure

    def _scope_pop_loop(self, scope: _Scope, frame: _Frame) -> None:
        scope.stack = [f for f in scope.stack if f is not frame]
        spec = frame.loop
        if spec is not None and spec.index and not frame.index_restored:
            if frame.had_prev_index:
                scope.ext[spec.index] = frame.prev_index_value
            else:
                scope.ext.pop(spec.index, None)
            frame.index_restored = True

    def _scope_loop_terminated(self, scope: _Scope, frame: _Frame, now: int) -> bool:
        spec = frame.loop
        assert spec is not None
        if spec.count is not None and frame.launched >= spec.count:
            return True
        if spec.duration_ms is not None and now - frame.start_ns >= spec.duration_ms * NS_PER_MS:
            return True
        if spec.until and bool(self._eval(spec.until, spec, scope=self._scope_with(scope))):
            return True
        return False

    def _scope_loop_idle(self, scope: _Scope, frame: _Frame, now: int) -> bool:
        spec = frame.loop
        assert spec is not None
        try:
            if self._scope_loop_terminated(scope, frame, now):
                self._scope_pop_loop(scope, frame)
                return True
        except _ExprFailure as exc:
            self._scope_pop_loop(scope, frame)
            self._scope_handle_error(scope, spec, exc.issue, now)
            return False

        grid = frame.grid
        if grid is None:
            self._scope_launch_body(scope, frame, now, grid_at_ns=None)
            return True
        plan = grid.plan(now)
        if plan.kind is GridPlanKind.WAIT:
            frame.wake_ns = plan.at_ns
            return False
        if plan.kind is GridPlanKind.STOP_OVERRUN:
            self._scope_pop_loop(scope, frame)
            self._scope_handle_error(
                scope, spec, issue("program.error.overrun", step=_step_label(spec)), now
            )
            return False
        frame.wake_ns = None
        if plan.skipped:
            self._journal_entry("loop_skip", step_id=spec.id, detail=str(plan.skipped))
        grid.commit(plan)
        self._scope_launch_body(scope, frame, now, grid_at_ns=plan.at_ns)
        return True

    def _scope_launch_body(
        self, scope: _Scope, frame: _Frame, now: int, grid_at_ns: int | None
    ) -> None:
        spec = frame.loop
        assert spec is not None
        index_val = frame.launched
        frame.launched += 1
        frame.in_body = True
        frame.pos = 0
        frame.wake_ns = None
        scope.tick_at_ns = grid_at_ns if grid_at_ns is not None else now
        if spec.index:
            scope.ext[spec.index] = index_val

    def _scope_compound_step(self, scope: _Scope, st: Step, now: int) -> bool:
        if isinstance(st, LoopStep):
            self._enter_scope_loop(scope, st, now)
            return True
        if isinstance(st, IfStep):
            try:
                cond = bool(self._eval(st.when, st, scope=self._scope_with(scope)))
            except _ExprFailure as exc:
                self._scope_handle_error(scope, st, exc.issue, now)
                return True
            branch = st.then_steps if cond else st.else_steps
            self._journal_entry("if", step_id=st.id, detail="then" if cond else "else")
            if branch:
                scope.stack.append(_Frame(steps=branch))
            return True
        return False

    def _scope_pull(self, scope: _Scope, now: int) -> Step | None:
        guard = 0
        while scope.stack:
            guard += 1
            if guard > MAX_STEPS:
                return None
            top = scope.stack[-1]
            if top.loop is not None:
                if not top.in_body:
                    if self._scope_loop_idle(scope, top, now):
                        continue
                    return None
                if top.pos >= len(top.steps):
                    top.in_body = False
                    top.iter_count += 1
                    scope.tick_at_ns = None
                    continue
            if top.pos >= len(top.steps):
                scope.stack.pop()
                self._scope_restore_frame_index(scope, top)
                continue
            st = top.steps[top.pos]
            top.pos += 1
            if not st.enabled:
                continue
            if self._scope_compound_step(scope, st, now):
                continue
            return st
        return None

    def _scope_restore_frame_index(self, scope: _Scope, frame: _Frame) -> None:
        if frame.loop is not None and not frame.index_restored:
            self._scope_pop_loop(scope, frame)

    def _enter_scope_loop(self, scope: _Scope, spec: LoopStep, now: int) -> None:
        if (spec.count is not None and spec.count <= 0) or (
            spec.duration_ms is not None and spec.duration_ms <= 0
        ):
            return
        grid = (
            PeriodGrid(now, spec.period_ms * NS_PER_MS, spec.on_overrun)
            if spec.period_ms is not None
            else None
        )
        frame = _Frame(steps=spec.steps, loop=spec, start_ns=now, grid=grid)
        if spec.index:
            frame.had_prev_index = spec.index in scope.ext
            frame.prev_index_value = scope.ext.get(spec.index, "")
        scope.stack.append(frame)

    def _scope_advance(self, scope: _Scope, now: int, *, paused_step: bool = False) -> None:
        if (
            scope.done
            or scope.failed
            or scope.cancelling
            or self._cleanup_started
            or not (self._is_running() or paused_step)
        ):
            return
        budget = 1 if paused_step else self._max_leaf_budget
        while (
            scope.active is None
            and scope.parallel is None
            and not scope.done
            and not scope.failed
            and not scope.cancelling
            and budget > 0
            and (self._is_running() or paused_step)
        ):
            budget -= 1
            step = self._scope_pull(scope, now)
            if step is None or scope.failed or scope.cancelling:
                break
            self._scope_start_leaf(scope, step, now)
            if self._cleanup_started or (not self._is_running() and not paused_step):
                return
        if (
            not scope.done
            and not scope.failed
            and scope.active is None
            and scope.parallel is None
            and not scope.stack
        ):
            scope.done = True

    def _scope_start_leaf(self, scope: _Scope, step: Step, now: int) -> None:
        try:
            self._scope_start_leaf_inner(scope, step, now)
        except _ExprFailure as exc:
            self._scope_handle_error(scope, step, exc.issue, now)

    def _scope_start_leaf_inner(self, scope: _Scope, step: Step, now: int) -> None:
        if isinstance(step, SetStep):
            value = self._eval(step.value, step, scope=self._scope_with(scope))
            self._set_var(step.variable, value, step)
            self._check_guards(now)
        elif isinstance(step, LogStep):
            self._queue.append(Log(message=step.message, at_ns=now, step_id=step.id))
            self._journal_entry("log", step_id=step.id, detail=step.message)
        elif isinstance(step, SendStep):
            self._scope_start_send(scope, step, now)
        elif isinstance(step, WaitStep):
            self._scope_start_wait(scope, step, now)
        elif isinstance(step, RecordStep):
            values: dict[str, Value | None] = {}
            for sid in step.series:
                values[sid] = self._series_value(sid, step)
            self._queue.append(
                Record(series=step.series, values=values, at_ns=now, step_id=step.id)
            )
            self._journal_entry("record", step_id=step.id, detail=",".join(step.series))
        elif isinstance(step, PromptStep):
            deadline = now + step.timeout_ms * NS_PER_MS if step.timeout_ms else None
            scope.active = _Active(
                kind="prompt", step=step, deadline_ns=deadline, timeout_ms=step.timeout_ms
            )
            self._prompt_counter += 1
            scope.active.prompt_id = self._prompt_counter
            self._queue.append(
                Prompt(
                    prompt_id=self._prompt_counter,
                    step_id=step.id,
                    message=step.message,
                    mode=step.mode,
                    variable=step.variable,
                    timeout_ms=step.timeout_ms,
                )
            )
            self._journal_entry("prompt", step_id=step.id)
        elif isinstance(step, ParallelStep):
            self._start_parallel(step, now, scope)
        elif isinstance(step, SettleStep):
            active = self._build_settle_active(step, now, scope)
            scope.active = active
            self._drive_one_settle_sample(active, scope, now)
            self._check_one_settle(active, scope, now)
        elif isinstance(step, WaitFrameStep):
            scope.active = self._build_wait_frame_active(step, now)

    def _scope_start_send(self, scope: _Scope, step: SendStep, now: int) -> None:
        spec = step.send
        session_id = self._role_session_or_fail(spec.role, step)
        role = self._doc.role(spec.role)
        pin = _pin_for_session(session_id, self._pins)
        budget_ms = resolve_timeout_ms(spec.timeout_ms, role, pin.default_timeout_ms)
        params: dict[str, Value] = dict(spec.params)
        branch_scope = self._scope_with(scope)
        for name, src in spec.params_expr:
            params[name] = self._eval(src, step, scope=branch_scope)
        if scope.first_send and scope.common_at_ns is not None:
            at_ns: int | None = scope.common_at_ns
        elif scope.tick_at_ns is not None:
            at_ns = scope.tick_at_ns
        else:
            at_ns = now
        scope.tick_at_ns = None
        attempt_timeout_ms = self._attempt_timeout_ms(budget_ms, 0, spec.retries, None)
        send_at = self._make_send_action(
            spec, spec.role, session_id, params, attempt_timeout_ms, at_ns, step.id, False
        )
        self._sent_any = True
        self._queue.append(send_at)
        self._journal_entry("send", step_id=step.id, role=spec.role, detail=spec.command)
        if scope.first_send:
            scope.first_send = False
            scope.first_req_id = send_at.request_id
            scope.first_at_ns = send_at.at_ns or now
            scope.first_tx_ns = send_at.at_ns or now
        if spec.await_mode is not AwaitMode.NONE:
            scope.active = _Active(
                kind="send",
                step=step,
                session_id=session_id,
                req_id=send_at.request_id,
                deadline_ns=(now + budget_ms * NS_PER_MS if budget_ms else None),
                timeout_ms=attempt_timeout_ms,
                budget_ms=budget_ms,
                retries=max(0, spec.retries),
                params=params,
                scope=scope,
            )

    def _scope_start_wait(self, scope: _Scope, step: WaitStep, now: int) -> None:
        pin_dt = next(iter(self._pins.values()), ProtocolPin()).default_timeout_ms
        timeout_ms = resolve_timeout_ms(step.timeout_ms, None, pin_dt)
        wait_end = now + step.duration_ms * NS_PER_MS if step.duration_ms is not None else None
        deadline = now + timeout_ms * NS_PER_MS if (timeout_ms and step.until) else None
        if step.until and self._eval_wait_until_bool(step, scope=self._scope_with(scope)):
            self._journal_entry("step", step_id=step.id, detail="until")
            return
        if wait_end is not None and (step.duration_ms or 0) <= 0 and not step.until:
            self._journal_entry("step", step_id=step.id, detail="wait0")
            return
        scope.active = _Active(kind="wait", step=step, deadline_ns=deadline, wait_end_ns=wait_end)

    def _ev_branch_tx_done(self, event: TxDoneEvent, now: int) -> bool:
        matches = [
            (pr, b)
            for pr, b in self._iter_parallel_pairs()
            if b.active is not None
            and b.active.kind == "send"
            and b.active.req_id == event.request_id
        ]
        if not matches:
            return False
        prun, scope = matches[0]
        active = scope.active
        assert active is not None
        step = active.step
        assert isinstance(step, SendStep)
        if (
            self._branch_timers_live()
            and active.deadline_ns is not None
            and now >= active.deadline_ns
        ):
            scope.active = None
            if scope.cancelling or prun.failing:
                scope.done = True
            else:
                self._scope_handle_error(
                    scope, step, issue("program.error.step_timeout", step=_step_label(step)), now
                )
            return True
        if event.status is TxOutcome.ANSWERED:
            self._accepted_request_id = event.request_id
            scope.active = None
            for key, val in event.values.items():
                self._ext[f"{step.send.role}.{step.send.command}.{key}"] = val
            self._record_response_series(step.send.role, step.send.command, event.values, now)
            self._journal_entry(
                "tx", step_id=step.id, role=step.send.role, detail=event.status.value
            )
            self._check_guards(now)
            if self._state in (RunState.STOPPING, RunState.FINISHED) or self._cleanup_started:
                return True
            if scope.cancelling or prun.failing:
                scope.done = True
                return True
            self._scope_advance(scope, now)
            return True
        if scope.cancelling or prun.failing:
            scope.active = None
            scope.done = True
            return True
        if event.error == "disconnected":
            self._disconnected_sessions.add(active.session_id)
            scope.active = None
            scope.failed = True
            scope.failure = issue(
                "program.error.tx_failed", step=_step_label(step), status="disconnected"
            )
            return True
        if (
            active.attempt < active.retries
            and self._state is RunState.RUNNING
            and self._stop_after_active is None
            and (active.deadline_ns is None or now < active.deadline_ns)
        ):
            active.attempt += 1
            remaining_ns = active.deadline_ns - now if active.deadline_ns is not None else None
            attempt_timeout_ms = self._attempt_timeout_ms(
                active.budget_ms, active.attempt, active.retries, remaining_ns
            )
            send_at = self._make_send_action(
                step.send,
                step.send.role,
                active.session_id,
                active.params,
                attempt_timeout_ms,
                None,
                step.id,
                False,
            )
            active.req_id = send_at.request_id
            self._queue.append(send_at)
            self._journal_entry(
                "retry", step_id=step.id, role=step.send.role, detail=str(active.attempt)
            )
            return True
        scope.active = None
        self._scope_handle_error(
            scope,
            step,
            issue("program.error.tx_failed", step=_step_label(step), status=event.status.value),
            now,
        )
        return True

    def _note_first_tx_stamp(self, event: TxDoneEvent) -> None:
        if event.sent_at_ns is None:
            return
        for b in self._iter_branch_scopes():
            if b.first_req_id is not None and b.first_req_id == event.request_id:
                b.first_tx_ns = int(event.sent_at_ns)

    def _ev_branch_prompt_answer(self, event: PromptAnswerEvent) -> bool:
        matches = [
            b
            for b in self._iter_branch_scopes()
            if b.active is not None
            and b.active.kind == "prompt"
            and b.active.prompt_id == event.prompt_id
        ]
        if not matches:
            return False
        scope = matches[0]
        active = scope.active
        assert active is not None
        step = active.step
        assert isinstance(step, PromptStep)
        scope.active = None
        self._journal_entry("answer", step_id=step.id, detail=repr(event.value))
        try:
            if step.variable:
                self._set_var(step.variable, event.value, step)
        except _ExprFailure as exc:
            self._scope_handle_error(scope, step, exc.issue, self._now_ns)
            return True
        if not scope.cancelling and self._state is RunState.RUNNING:
            self._scope_advance(scope, self._now_ns)
        return True

    def _collect_branch_active_timer(
        self, a: _Active | None, scope: _Scope, running: bool, candidates: list[int]
    ) -> None:
        if a is None:
            return
        if a.kind in ("prompt", "send") and a.deadline_ns is not None:
            candidates.append(a.deadline_ns)
            return
        if not running or scope.cancelling:
            return
        if a.kind == "wait":
            vals = [v for v in (a.deadline_ns, a.wait_end_ns) if v is not None]
            if vals:
                candidates.append(min(vals))
        elif a.kind == "settle":
            if a.deadline_ns is not None:
                candidates.append(a.deadline_ns)
            if a.sample_grid is not None and a.sample_req_id is None and a.deadline_ns is not None:
                next_sample = a.sample_grid.tick_ns()
                candidates.append(next_sample if next_sample > self._now_ns else a.deadline_ns)
        elif a.kind == "wait_frame" and a.deadline_ns is not None:
            candidates.append(a.deadline_ns)

    def _collect_parallel_timer_candidates(
        self, candidates: list[int], include_loops: bool
    ) -> None:
        if self._parallel is None:
            return
        running = self._state is RunState.RUNNING
        for pr in self._iter_paruns():
            candidates.append(pr.deadline_ns)
        for b in self._iter_branch_scopes():
            self._collect_branch_active_timer(b.active, b, running, candidates)
            if (
                include_loops
                and b.active is None
                and b.parallel is None
                and not b.done
                and not b.failed
            ):
                for frame in b.stack:
                    if frame.loop is not None and not frame.in_body and frame.wake_ns is not None:
                        candidates.append(frame.wake_ns)

    def _build_wait_frame_active(self, step: WaitFrameStep, now: int) -> _Active:
        send = step.send if isinstance(step.send, SendSpec) else None
        role_id = send.role if send is not None else step.role
        cmd = send.command if send is not None else step.command
        sid = self._role_session_or_fail(role_id, step)
        timeout_ms = (
            step.timeout_ms if step.timeout_ms is not None else (send.timeout_ms if send else None)
        )
        t_ms = timeout_ms if type(timeout_ms) is int and timeout_ms > 0 else 1
        self._journal_entry("step", step_id=step.id, detail="wait_frame")
        return _Active(
            kind="wait_frame",
            step=step,
            session_id=sid,
            deadline_ns=now + t_ms * NS_PER_MS,
            frame_cmd=cmd,
            frame_role=role_id,
        )

    @staticmethod
    def _wf_matches(active: _Active, session_id: str, command: str, now: int) -> bool:
        return (
            active.kind == "wait_frame"
            and active.session_id == session_id
            and (not active.frame_cmd or active.frame_cmd == command)
            and (active.deadline_ns is None or now < active.deadline_ns)
        )

    def _ev_frame(self, event: FrameEvent) -> None:
        if self._cleanup_started or self._state in (RunState.STOPPING, RunState.FINISHED):
            return
        now = self._now_ns
        roles: list[str] = (
            [event.role]
            if event.role
            else sorted({r for r, sid in self._bmap.items() if sid == event.session_id})
        )
        for r in roles:
            for k, val in event.values.items():
                self._ext[f"{r}.{event.command}.{k}"] = val
            if event.command:
                self._record_response_series(r, event.command, event.values, now)
        self._check_frame_guards(event, now)
        if self._is_stopped_or_cleaning():
            return

        main_match = False
        cur_main: _Active | None = self._active
        if (
            cur_main is not None
            and (self._is_running() or self._single_inflight)
            and self._wf_matches(cur_main, event.session_id, event.command, now)
        ):
            self._active = None
            main_match = True

        branch_hits: list[_Scope] = []
        for b in list(self._iter_branch_scopes()):
            wa: _Active | None = b.active
            if wa is not None and self._wf_matches(wa, event.session_id, event.command, now):
                b.active = None
                if b.cancelling:
                    b.done = True
                else:
                    branch_hits.append(b)
        self._journal_entry("frame", role=event.role, detail=event.command)
        if main_match:
            self._complete_active(now)
        for b in branch_hits:
            self._scope_advance(b, now)

    # -- W27 settle helpers ----------------------------------------------------

    def _series_role_for(self, series_id: str) -> str:
        ser = self._series_by_id.get(series_id)
        if ser is not None and ser.source is not None:
            return ser.source.role
        return ""

    def _build_settle_active(self, step: SettleStep, now: int, scope: _Scope | None) -> _Active:
        sample_role = step.sample.role if isinstance(step.sample, SendSpec) else ""
        role_id = sample_role or self._series_role_for(step.value)
        role_obj = self._doc.role(role_id) if role_id else None
        pin_dt = _pin_for_session(self._bmap.get(role_id), self._pins).default_timeout_ms
        timeout_ms = resolve_timeout_ms(step.timeout_ms, role_obj, pin_dt) or 1
        target_val: Value | None = None
        if step.mode is SettleMode.WITHIN:
            raw_target = self._eval(step.target or "0", step, scope=self._scope_with(scope))
            if isinstance(raw_target, bool) or not isinstance(raw_target, (int, float)):
                raise _ExprFailure(
                    issue("program.error.expression", step=_step_label(step), reason="target_type")
                )
            target_val = float(raw_target)
        hold_ns = step.hold_ms * NS_PER_MS
        sample_grid = (
            PeriodGrid(now, step.period_ms * NS_PER_MS, OverrunPolicy.SKIP)
            if isinstance(step.sample, SendSpec)
            and step.period_ms is not None
            and step.period_ms >= MIN_PERIOD_MS
            else None
        )
        self._journal_entry("step", step_id=step.id, detail="settle")
        return _Active(
            kind="settle",
            step=step,
            deadline_ns=now + timeout_ms * NS_PER_MS,
            timeout_ms=timeout_ms,
            window_floor_ns=now - hold_ns,
            window_origin_ns=now,
            target_val=target_val,
            sample_grid=sample_grid,
            scope=scope,
        )

    def _iter_active_settles(self) -> list[tuple[_Active, _Scope | None]]:
        out: list[tuple[_Active, _Scope | None]] = []
        if self._active is not None and self._active.kind == "settle":
            out.append((self._active, None))
        for b in self._iter_branch_scopes():
            if b.active is not None and b.active.kind == "settle":
                out.append((b.active, b))
        return out

    def _drive_settle_samples(self, now: int) -> None:
        if (
            not self._branch_timers_live()
            or self._cleanup_started
            or self._stop_after_active is not None
        ):
            return
        for active, scope in self._iter_active_settles():
            if scope is not None and not self._is_running():
                continue
            if active.deadline_ns is not None and now >= active.deadline_ns:
                continue
            if scope is not None and scope.cancelling:
                continue
            self._drive_one_settle_sample(active, scope, now)

    def _drive_one_settle_sample(self, active: _Active, scope: _Scope | None, now: int) -> None:
        step = active.step
        if not isinstance(step, SettleStep) or not isinstance(step.sample, SendSpec):
            return
        if active.sample_grid is None or active.sample_req_id is not None:
            return
        if not self._branch_timers_live():
            return
        plan = active.sample_grid.plan(now)
        if plan.kind is not GridPlanKind.LAUNCH:
            return
        active.sample_grid.commit(plan)
        spec = step.sample
        sid = _session_for(spec.role, self._bmap)
        if sid is None:
            return
        role_obj = self._doc.role(spec.role)
        pin_dt = _pin_for_session(sid, self._pins).default_timeout_ms
        s_budget = resolve_timeout_ms(spec.timeout_ms, role_obj, pin_dt) or active.timeout_ms or 1
        if active.deadline_ns is not None:
            rem_ms = max(1, (active.deadline_ns - now) // NS_PER_MS)
            tx_timeout = max(1, min(s_budget, rem_ms))
        else:
            tx_timeout = s_budget
        try:
            params: dict[str, Value] = dict(spec.params)
            branch_scope = self._scope_with(scope)
            for name, src in spec.params_expr:
                params[name] = self._eval(src, step, scope=branch_scope)
        except _ExprFailure:
            params = dict(spec.params)
        send_at = self._make_send_action(
            spec, spec.role, sid, params, tx_timeout, now, step.id, False
        )
        self._sent_any = True
        self._queue.append(send_at)
        self._journal_entry("settle_sample", step_id=step.id, role=spec.role, detail=spec.command)
        if send_at.expect_response:
            active.sample_req_id = send_at.request_id
            self._sample_req_owner[send_at.request_id] = scope

    def _ev_sample_tx(self, event: TxDoneEvent, now: int) -> None:
        self._sample_req_owner.pop(event.request_id, None)
        for active, scope in self._iter_active_settles():
            if active.sample_req_id == event.request_id:
                active.sample_req_id = None
                step = active.step
                if (
                    event.status is TxOutcome.ANSWERED
                    and isinstance(step, SettleStep)
                    and isinstance(step.sample, SendSpec)
                    and not self._cleanup_started
                    and self._state not in (RunState.STOPPING, RunState.FINISHED)
                ):
                    self._accepted_request_id = event.request_id
                    self._record_response_values_with_t(
                        role_id=step.sample.role,
                        command=step.sample.command,
                        values=event.values,
                        sample_t=event.at_ns,
                    )
                    self._check_guards(now)
                    self._check_one_settle(active, scope, now)
                return

    def _check_settles(self, now: int) -> None:
        if not self._branch_timers_live() or self._cleanup_started:
            return
        for active, scope in self._iter_active_settles():
            if not self._branch_timers_live() or self._cleanup_started:
                return
            if scope is not None and not self._is_running():
                continue
            self._check_one_settle(active, scope, now)

    def _check_one_settle(self, active: _Active, scope: _Scope | None, now: int) -> None:
        step = active.step
        if not isinstance(step, SettleStep):
            return
        if scope is None and self._active is not active:
            return
        if scope is not None and scope.active is not active:
            return
        if active.deadline_ns is not None and now >= active.deadline_ns:
            return  # deadline handled on timer path
        target_f = float(active.target_val) if active.target_val is not None else None
        max_gap_ns = step.max_gap_ms * NS_PER_MS if step.max_gap_ms is not None else None
        ok = settle_window_satisfied(
            self._series_samples.get(step.value, ()),
            now_ns=now,
            hold_ns=step.hold_ms * NS_PER_MS,
            tolerance=float(step.tolerance),
            target=target_f,
            mode=step.mode,
            min_samples=step.min_samples,
            max_gap_ns=max_gap_ns,
            floor_ns=active.window_floor_ns,
            hold_since_ns=active.window_origin_ns,
        )
        if not ok:
            return
        self._journal_entry("step", step_id=step.id, detail="settled")
        self._clear_settle_sample(active)
        if scope is None:
            self._complete_active(now)
        else:
            scope.active = None
            if scope.cancelling:
                scope.done = True
            elif self._state is RunState.RUNNING:
                self._scope_advance(scope, now)

    def _record_series_point(self, series_id: str, t_ns: int, value: Value) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        fv = float(value)
        if not math.isfinite(fv):
            return
        lst = self._series_samples.setdefault(series_id, [])
        if lst and lst[-1][0] >= t_ns:
            if lst[-1][0] == t_ns:
                return
        lst.append((t_ns, fv))
        if len(lst) > MAX_SERIES_POINTS:
            del lst[: len(lst) - MAX_SERIES_POINTS]
        self._ext[series_id] = fv
        for active, _scope in self._iter_active_settles():
            st = active.step
            if isinstance(st, SettleStep) and st.value == series_id:
                target_f = float(active.target_val) if active.target_val is not None else None
                if sample_outside_band(
                    fv, target=target_f, tolerance=float(st.tolerance), mode=st.mode
                ):
                    active.window_floor_ns = t_ns + 1
                    active.window_origin_ns = t_ns

    def _record_response_values_with_t(
        self, role_id: str, command: str, values: Mapping[str, Value], sample_t: int
    ) -> None:
        for key, val in values.items():
            self._ext[f"{role_id}.{command}.{key}"] = val
        for ser in self._series_by_id.values():
            if (
                ser.source is not None
                and ser.source.role == role_id
                and ser.source.command == command
            ):
                if ser.source.field in values:
                    value = values[ser.source.field]
                    window = self._sample_windows.get(ser.id)
                    if window is None:
                        self._record_series_point(ser.id, sample_t, value)
                    else:
                        for timestamp, point in window.read(value, sample_t):
                            self._record_series_point(ser.id, timestamp, point)
        self._update_expr_series(sample_t)

    def _record_response_series(
        self, role_id: str, command: str, values: Mapping[str, Value], now: int
    ) -> None:
        self._record_response_values_with_t(role_id, command, values, now)

    def _record_value_event_series(self, values: Mapping[str, Value], sample_t: int) -> None:
        for ser in self._series_by_id.values():
            if ser.id in values:
                self._record_series_point(ser.id, sample_t, values[ser.id])
            elif ser.source is not None:
                key = f"{ser.source.role}.{ser.source.command}.{ser.source.field}"
                if key in values:
                    self._record_series_point(ser.id, sample_t, values[key])
        self._update_expr_series(sample_t)

    def _update_expr_series(self, sample_t: int) -> None:
        for ser in self._series_by_id.values():
            if not ser.expression:
                continue
            try:
                val = self._eval(ser.expression, LogStep(id=ser.id), scope=self._scope())
            except _ExprFailure:
                continue
            self._record_series_point(ser.id, sample_t, val)

    # -- W27 monitor and guard helpers -----------------------------------------

    def _build_guard_monitor_map(self) -> None:
        self._guard_monitors.clear()
        names_by_guard: dict[str, frozenset[str]] = {}
        for g in self._doc.guards:
            g_obj: Any = g
            names: set[str] = set()
            if isinstance(g_obj, Guard):
                when_any: Any = g_obj.when
                if isinstance(when_any, str):
                    try:
                        names = _cleanup_expr_names(when_any)
                    except ExprError:
                        names = set()
            names_by_guard[g.id] = frozenset(names)
            dep = self._guard_series_dep_names(names)
            self._guard_monitors[g.id] = tuple(
                ms for ms in self._monitors if self._guard_matches_monitor(dep, ms)
            )
        self._build_guard_input_caches(names_by_guard)

    def _guard_matches_monitor(self, names: set[str], ms: _MonitorState) -> bool:
        m = ms.spec
        prefix = f"{m.send.role}.{m.send.command}."
        if any(n.startswith(prefix) for n in names):
            return True
        for ser in self._series_by_id.values():
            if (
                ser.id in names
                and ser.source is not None
                and ser.source.role == m.send.role
                and ser.source.command == m.send.command
            ):
                return True
        return False

    def _guard_series_dep_names(self, all_names: set[str]) -> set[str]:
        dep_names: set[str] = set(all_names)
        expr_by_series = {
            ser.id: ser.expression for ser in self._series_by_id.values() if ser.expression
        }
        for _ in range(len(expr_by_series) + 1):
            added = False
            for name in list(dep_names):
                src_expr = expr_by_series.get(name)
                if src_expr is None:
                    continue
                try:
                    deps = _cleanup_expr_names(src_expr)
                except ExprError:
                    continue
                fresh = deps - dep_names
                if fresh:
                    dep_names.update(fresh)
                    added = True
            if not added:
                break
        return dep_names

    def _build_guard_input_caches(self, names_by_guard: Mapping[str, frozenset[str]]) -> None:
        all_names: set[str] = set()
        for names in names_by_guard.values():
            all_names.update(names)
        dep_names = self._guard_series_dep_names(all_names)
        series_by_cmd: dict[tuple[str, str], dict[str, set[str]]] = {}
        for ser in self._series_by_id.values():
            if ser.id in dep_names and ser.source is not None:
                src = ser.source
                fmap = series_by_cmd.setdefault((src.role, src.command), {})
                fmap.setdefault(src.field, set()).add(ser.id)
        mon_guard_fields: dict[int, list[tuple[str, frozenset[str]]]] = {}
        for g_id, names in names_by_guard.items():
            self._guard_last_sample_ns.setdefault(g_id, self._now_ns)
            g_deps = self._guard_series_dep_names(set(names))
            for ms in self._guard_monitors.get(g_id, ()):
                prefix = f"{ms.spec.send.role}.{ms.spec.send.command}."
                fields: set[str] = {n[len(prefix) :] for n in g_deps if n.startswith(prefix)}
                for ser in self._series_by_id.values():
                    if (
                        ser.id in g_deps
                        and ser.source is not None
                        and ser.source.role == ms.spec.send.role
                        and ser.source.command == ms.spec.send.command
                    ):
                        fields.add(ser.source.field)
                if fields:
                    mon_guard_fields.setdefault(id(ms), []).append((g_id, frozenset(fields)))
        self._guard_dep_keys = frozenset(dep_names)
        self._guard_series_by_cmd = {
            key: {f: frozenset(ids) for f, ids in fmap.items()}
            for key, fmap in series_by_cmd.items()
        }
        self._monitor_guard_fields = {k: tuple(v) for k, v in mon_guard_fields.items()}

    def _check_frame_guards(self, event: FrameEvent, now: int) -> None:
        if self._frame_touches_guard_inputs(event):
            self._check_guards(now)
        elif (
            self._doc.guards
            and not self._cleanup_started
            and self._state not in (RunState.STOPPING, RunState.FINISHED, RunState.IDLE)
            and self._stop_after_active is None
        ):
            self._check_guard_staleness(now)

    def _frame_touches_guard_inputs(self, event: FrameEvent) -> bool:
        if not self._doc.guards:
            return False
        if not self._guard_dep_keys and not self._guard_series_by_cmd:
            return False
        roles: list[str] = (
            [event.role]
            if event.role
            else sorted({r for r, sid in self._bmap.items() if sid == event.session_id})
        )
        if self._guard_dep_keys:
            for r in roles:
                for k in event.values:
                    if f"{r}.{event.command}.{k}" in self._guard_dep_keys:
                        return True
        if event.values:
            for r in roles:
                field_map = self._guard_series_by_cmd.get((r, event.command))
                if field_map and any(k in field_map for k in event.values):
                    return True
        return False

    def _session_monitor_busy(
        self, session_id: str, except_ms: _MonitorState | None = None
    ) -> bool:
        for other in self._monitors:
            if (
                other is not except_ms
                and other.session_id == session_id
                and other.req_id is not None
            ):
                return True
        return False

    def _collect_monitor_timer_candidates(self, candidates: list[int]) -> None:
        if self._cleanup_started or self._state not in (
            RunState.RUNNING,
            RunState.PAUSED,
            RunState.HOLD,
        ):
            return
        if self._stop_after_active is not None:
            return
        for ms in self._monitors:
            if ms.req_id is not None:
                if ms.deadline_ns is not None:
                    candidates.append(ms.deadline_ns)
                continue
            if self._state is RunState.PAUSED and not ms.spec.during_pause:
                continue
            if ms.session_id in self._disconnected_sessions:
                continue
            if self._session_monitor_busy(ms.session_id, ms):
                continue
            due = ms.grid.tick_ns()
            hold = self._monitor_hold_until.get(ms.session_id, 0)
            candidates.append(max(due, hold))

    def _monitor_watchdog(self, ms: _MonitorState, now: int) -> None:
        if ms.req_id is not None and ms.deadline_ns is not None and now >= ms.deadline_ns:
            self._monitor_req_ids.pop(ms.req_id, None)
            self._queue.append(Cancel(ms.session_id, ms.req_id))
            ms.req_id = None
            self._monitor_miss(ms, now)

    def _monitor_poll_launchable(self, ms: _MonitorState, now: int) -> bool:
        if ms.req_id is not None:
            return False
        if self._stop_after_active is not None or self._cleanup_started:
            return False
        if self._state is RunState.PAUSED and not ms.spec.during_pause:
            return False
        if ms.session_id in self._disconnected_sessions:
            return False
        if self._monitor_hold_until.get(ms.session_id, 0) > now:
            return False
        return not self._session_monitor_busy(ms.session_id, ms)

    def _launch_monitor_poll(self, ms: _MonitorState, now: int) -> None:
        plan = ms.grid.plan(now)
        if plan.kind is not GridPlanKind.LAUNCH:
            return
        ms.grid.commit(plan)
        try:
            params = self._eval_send_params(ms.spec.send, LogStep(id=ms.spec.id))
        except _ExprFailure:
            self._monitor_miss(ms, now)
            return
        pin_dt = _pin_for_session(ms.session_id, self._pins).default_timeout_ms
        tx_timeout = (
            resolve_timeout_ms(ms.spec.send.timeout_ms, self._doc.role(ms.spec.send.role), pin_dt)
            or ms.timeout_ms
            or 100
        )
        send_at = self._make_send_action(
            ms.spec.send,
            ms.spec.send.role,
            ms.session_id,
            params,
            tx_timeout,
            plan.at_ns,
            ms.spec.id,
            False,
            is_monitor=True,
        )
        self._sent_any = True
        self._queue.append(send_at)
        self._journal_entry(
            "monitor_poll",
            step_id=ms.spec.id,
            role=ms.spec.send.role,
            detail=ms.spec.send.command,
        )
        if send_at.expect_response:
            ms.req_id = send_at.request_id
            watch_ms = tx_timeout + max(1, ms.spec.period_ms)
            ms.deadline_ns = now + watch_ms * NS_PER_MS
            self._monitor_req_ids[send_at.request_id] = ms

    def _advance_monitors(self, now: int) -> None:
        if self._cleanup_started or self._state not in (
            RunState.RUNNING,
            RunState.PAUSED,
            RunState.HOLD,
        ):
            return
        self._now_ns = max(self._now_ns, now)
        for ms in self._monitors:
            self._monitor_watchdog(ms, now)
            if self._is_stopped_or_cleaning():
                return
            if self._monitor_poll_launchable(ms, now):
                self._launch_monitor_poll(ms, now)

    def _monitor_miss(self, ms: _MonitorState, now: int) -> None:
        ms.misses += 1
        self._journal_entry(
            "monitor_miss", step_id=ms.spec.id, role=ms.spec.send.role, detail=str(ms.misses)
        )
        if (
            ms.misses >= max(1, ms.spec.max_misses)
            and not self._cleanup_started
            and self._state not in (RunState.STOPPING, RunState.FINISHED)
        ):
            failure = issue("program.error.tx_failed", step=ms.spec.id, status="monitor_misses")
            self._last_error = failure
            if self._doc.fault_policy.on_step_error is FaultAction.STOP:
                self._begin_stop(now, RunOutcome.FAILED, True, failure)
            else:
                self._enter_hold(failure, None, now)

    def _ev_monitor_tx(self, event: TxDoneEvent, now: int) -> None:
        ms = self._monitor_req_ids.pop(event.request_id, None)
        if ms is None:
            return
        ms.req_id = None
        ms.deadline_ns = None
        if self._cleanup_started or self._state in (RunState.STOPPING, RunState.FINISHED):
            return
        if event.status is TxOutcome.ANSWERED:
            self._accepted_request_id = event.request_id
            self._ev_monitor_answer(
                ms, event.values, event.received_at_ns or event.at_ns or now, now
            )
        elif event.status is TxOutcome.TIMEOUT or event.status is TxOutcome.ERROR:
            self._monitor_miss(ms, now)

    def _ev_monitor_answer(
        self, ms: _MonitorState, values: Mapping[str, Value], sample_t: int, now: int
    ) -> None:
        nonfinite_fields = {
            k
            for k, v in values.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isfinite(v)
        }
        watched = self._monitor_guard_fields.get(id(ms), ())
        valid_fields = set(values) - nonfinite_fields
        if not nonfinite_fields:
            for g_id, _fields in watched:
                self._guard_nonfinite_seen.discard(g_id)
                self._guard_last_sample_ns[g_id] = max(
                    self._guard_last_sample_ns.get(g_id, sample_t), sample_t
                )
            ms.misses = 0
            ms.last_sample_ns = sample_t
            self._record_response_values_with_t(
                role_id=ms.spec.send.role,
                command=ms.spec.send.command,
                values=values,
                sample_t=sample_t,
            )
            self._journal_entry(
                "monitor_ok", step_id=ms.spec.id, role=ms.spec.send.role, detail=str(ms.misses)
            )
            self._check_guards(now)
            return
        for g_id, fields in watched:
            if fields & valid_fields and not fields & nonfinite_fields:
                self._guard_last_sample_ns[g_id] = max(
                    self._guard_last_sample_ns.get(g_id, sample_t), sample_t
                )
        self._record_response_values_with_t(
            role_id=ms.spec.send.role,
            command=ms.spec.send.command,
            values=values,
            sample_t=sample_t,
        )
        bad_guards = [
            g_id
            for g_id, fields in watched
            if fields & nonfinite_fields and g_id not in self._guard_nonfinite_seen
        ]
        for g_id in bad_guards:
            self._guard_nonfinite_seen.add(g_id)
            if self._cleanup_started or self._state in (
                RunState.STOPPING,
                RunState.FINISHED,
                RunState.HOLD,
            ):
                continue
            self._guard_cannot_see(g_id, ms.spec.id, now, status="guard_nonfinite")
        if valid_fields:
            ms.misses += 1
            self._journal_entry(
                "monitor_miss",
                step_id=ms.spec.id,
                role=ms.spec.send.role,
                detail=str(ms.misses),
            )
        else:
            self._monitor_miss(ms, now)
        if not self._is_stopped_or_cleaning():
            self._check_guards(now)

    def _eval_guard_newly_true(self, now: int) -> list[tuple[int, int, Guard]]:
        scope = self._scope()
        newly: list[tuple[int, int, Guard]] = []
        for idx, g_raw in enumerate(self._doc.guards):
            g_obj: Any = g_raw
            if not isinstance(g_obj, Guard):
                continue
            g = g_obj
            if g.action is GuardAction.PAUSE and self._state is not RunState.RUNNING:
                continue
            try:
                val = bool(self._eval(g.when, g, scope=scope))
            except _ExprFailure as exc:
                reason = dict(exc.issue.args).get("reason", "")
                if reason in (Code.UNKNOWN_NAME.value, Code.UNKNOWN_NAME_HINT.value):
                    self._guard_true.discard(g.id)
                    continue
                if g.id not in self._guard_warned:
                    self._guard_warned.add(g.id)
                    self._emit_log(exc.issue, now)
                continue
            if val:
                if g.id not in self._guard_true:
                    self._guard_true.add(g.id)
                    newly.append((guard_severity(g.action), -idx, g))
            else:
                self._guard_true.discard(g.id)
        return newly

    def _guard_cannot_see(self, g_id: str, m_id: str, now: int, *, status: str) -> None:
        failure = issue("program.error.tx_failed", step=g_id, status=status)
        self._last_error = failure
        self._journal_entry("guard_fault", step_id=g_id, detail=m_id)
        if self._doc.fault_policy.on_step_error is FaultAction.STOP:
            self._begin_stop(now, RunOutcome.FAILED, True, failure)
        else:
            self._enter_hold(failure, None, now)

    def _check_guard_staleness(self, now: int) -> None:
        for g in self._doc.guards:
            mons = self._guard_monitors.get(g.id, ())
            for ms in mons:
                period_ns = ms.spec.period_ms * NS_PER_MS
                limit_ns = max(1, ms.spec.max_misses) * period_ns
                last_t = self._guard_last_sample_ns.get(g.id, ms.last_sample_ns)
                if now - last_t > limit_ns:
                    self._guard_cannot_see(g.id, ms.spec.id, now, status="guard_stale")
                    return

    def _check_guards(self, now: int) -> None:
        if (
            not self._doc.guards
            or self._cleanup_started
            or self._state in (RunState.STOPPING, RunState.FINISHED, RunState.IDLE)
            or self._stop_after_active is not None
        ):
            return
        newly = self._eval_guard_newly_true(now)
        if newly and not self._is_stopped_or_cleaning():
            _sev, _neg_idx, chosen = max(newly, key=lambda item: (item[0], item[1]))
            trig_issue = issue(
                "program.warning.guard_triggered",
                guard=chosen.id,
                action=chosen.action.value,
                message=chosen.message,
            )
            self._emit_log(trig_issue, now)
            self._journal_entry("guard", step_id=chosen.id, role="", detail=chosen.action.value)
            if chosen.action is GuardAction.EMERGENCY_STOP:
                self._ev_stop(StopCommand(at_ns=now, emergency=True))
            elif chosen.action is GuardAction.STOP:
                self._ev_stop(StopCommand(at_ns=now, emergency=False))
            else:
                self._ev_pause(PauseCommand(at_ns=now))
        if not self._is_stopped_or_cleaning():
            self._check_guard_staleness(now)

    # -- W27 shared drive, timers, resume --------------------------------------

    def _drive_all(self, now: int, *, eval_guards: bool = True) -> None:
        if self._is_terminal_or_cleaning():
            return
        self._check_reconnect_deadlines(now)
        if eval_guards:
            self._check_guards(now)
        if self._is_stopped_or_cleaning():
            return
        if self._parallel is not None:
            self._drive_parallel(self._parallel, now)
        if self._is_stopped_or_cleaning():
            return
        self._advance_monitors(now)
        if self._is_running():
            self._drive_settle_samples(now)
            self._check_settles(now)

    def _shift_w27_active(self, a: _Active | None, delta: int, now: int) -> None:
        if a is None or a.kind not in ("send", "wait", "settle", "wait_frame", "prompt"):
            return
        if a.deadline_ns is not None:
            a.deadline_ns += delta
        if a.wait_end_ns is not None:
            a.wait_end_ns += delta
        if a.kind == "settle":
            a.window_floor_ns = now
            a.window_origin_ns = now
            if a.sample_grid is not None:
                a.sample_grid.reanchor(now)

    def _resume_w27_deadlines(self, delta: int, now: int) -> None:
        main_a: _Active | None = self._active
        if main_a is not None and main_a.kind in ("settle", "wait_frame"):
            self._shift_w27_active(main_a, delta, now)
        for pr in list(self._iter_paruns()):
            pr.deadline_ns += delta
            for b in pr.branches:
                self._shift_w27_active(b.active, delta, now)
                for frame in b.stack:
                    if frame.grid is not None:
                        frame.grid.reanchor(now)
                        frame.wake_ns = None
        if (
            self._active is not None
            and self._active.kind == "parallel"
            and self._parallel is not None
        ):
            self._active.deadline_ns = self._parallel.deadline_ns
        for ms in self._monitors:
            if not ms.spec.during_pause and ms.req_id is None:
                ms.grid.reanchor(now)


def start(
    program: ExperimentDocument,
    snapshots_by_session: Mapping[str, ProtocolPin] | None = None,
    now: int = 0,
    *,
    bindings: Mapping[str, str] | Iterable[RoleBinding] | None = None,
    wall_anchor_ns: int = 0,
    time_scale: float = 1.0,
) -> ProgramRunner:
    """Module-level AD 7.2 ``start(program, snapshots_by_session, now)`` entry point."""
    return ProgramRunner.start(
        program,
        snapshots_by_session,
        now,
        bindings=bindings,
        wall_anchor_ns=wall_anchor_ns,
        time_scale=time_scale,
    )


# --- Virtual-time dry run (A69, E31) ------------------------------------------


@dataclass(frozen=True, slots=True)
class DryRunResult:
    outcome: RunOutcome
    journal: tuple[JournalEntry, ...]
    verdicts: Mapping[str, CleanupVerdict]
    virtual_elapsed_ns: int
    wall_elapsed_ns: int


@dataclass(frozen=True, slots=True)
class DryRunReply:
    values: Mapping[str, Value]
    delay_ns: int | None = None


type DryRunResponder = Callable[[str, str, Mapping[str, Value], int], DryRunReply | None]


class DryRunDriver:
    """Deterministic virtual-time scheduler for dry runs without worker threads (A69).

    Advances the virtual run clock directly to the next timer or simulated response
    instant; simulated wall time advances by ``virtual_delta / time_scale``. Because
    the runner reads only the virtual clock passed in event timestamps, scaled and
    unscaled runs produce the identical ``journal`` (ES T11).
    """

    def __init__(
        self,
        runner: ProgramRunner,
        clock_ns: int,
        *,
        time_scale: float = 1.0,
        latency_ms: int = 5,
        prompt_answer: Value = True,
        max_ticks: int = 200_000,
        responder: DryRunResponder | None = None,
    ) -> None:
        if time_scale <= 0:
            raise ValueError("time_scale must be positive")
        self.runner = runner
        self.clock_ns = clock_ns
        self._start_ns = clock_ns
        self.time_scale = time_scale
        self.latency_ns = latency_ms * NS_PER_MS
        self.prompt_answer = prompt_answer
        self.max_ticks = max_ticks
        self.responder = responder
        self.records: list[Record] = []
        self.wall_ns = 0
        self._pending: list[tuple[int, int, SendAt]] = []
        self._reply_values: dict[int, dict[str, Value]] = {}
        self._fields_by_cmd: dict[tuple[str, str], dict[str, Value]] = {}
        runner_any: Any = cast("Any", self.runner)
        for ser in runner_any._series_by_id.values():
            if ser.source is not None:
                bkey = (ser.source.role, ser.source.command)
                self._fields_by_cmd.setdefault(bkey, {}).setdefault(ser.source.field, 1)
        self._sim_frames: dict[int, tuple[int, FrameEvent]] = {}

    def _sync_sim_frames(self) -> None:
        runner_any: Any = cast("Any", self.runner)
        active_frames: dict[int, _Active] = {}
        if runner_any._active is not None and runner_any._active.kind == "wait_frame":
            active_frames[id(runner_any._active)] = runner_any._active
        for b in runner_any._iter_branch_scopes():
            if b.active is not None and b.active.kind == "wait_frame":
                active_frames[id(b.active)] = b.active
        for k in list(self._sim_frames):
            if k not in active_frames:
                del self._sim_frames[k]
        for k, act in active_frames.items():
            if k not in self._sim_frames:
                due = self.clock_ns + max(1, self.latency_ns)
                if act.deadline_ns is not None:
                    due = min(due, act.deadline_ns - 1)
                fe = FrameEvent(
                    session_id=act.session_id,
                    command=act.frame_cmd,
                    values={"ok": 1},
                    at_ns=due,
                    role=act.frame_role or "",
                )
                self._sim_frames[k] = (max(self.clock_ns, due), fe)

    @classmethod
    def run_document(
        cls,
        document: ExperimentDocument,
        *,
        bindings: Mapping[str, str] | Iterable[RoleBinding] | None = None,
        time_scale: float = 1.0,
        latency_ms: int = 5,
        prompt_answer: Value = True,
        max_ticks: int = 200_000,
        responder: DryRunResponder | None = None,
    ) -> DryRunResult:
        if time_scale <= 0:
            raise ValueError(issue("program.error.time_scale", scale=time_scale).code)
        bmap = _as_bindings(bindings) or {r.id: r.id for r in document.roles}
        pins = {sid: ProtocolPin() for sid in bmap.values()}
        start_now = 1_000_000_000
        runner = ProgramRunner.start(document, pins, start_now, bindings=bmap)
        driver = cls(
            runner,
            start_now,
            time_scale=time_scale,
            latency_ms=latency_ms,
            prompt_answer=prompt_answer,
            max_ticks=max_ticks,
            responder=responder,
        )
        return driver.run()

    def _handle_actions(self) -> Done | None:
        while True:
            actions = self.runner.next_actions()
            if not actions:
                return None
            for action in actions:
                if isinstance(action, SendAt):
                    sent_at = max(self.clock_ns, action.at_ns or self.clock_ns)
                    if action.expect_response:
                        if self.responder is None:
                            self._pending.append(
                                (sent_at + self.latency_ns, action.request_id, action)
                            )
                        else:
                            reply = self.responder(
                                action.role, action.command_id, action.params, sent_at
                            )
                            if reply is not None:
                                delay = (
                                    self.latency_ns
                                    if reply.delay_ns is None
                                    else max(0, reply.delay_ns)
                                )
                                self._pending.append((sent_at + delay, action.request_id, action))
                                self._reply_values[action.request_id] = dict(reply.values)
                elif isinstance(action, Record):
                    self.records.append(action)
                elif isinstance(action, Prompt):
                    self.runner.on_event(
                        PromptAnswerEvent(action.prompt_id, self.prompt_answer, self.clock_ns)
                    )
                elif isinstance(action, Cancel):
                    self._cancel_pending(action)
                elif isinstance(action, Done):
                    return action

    def _cancel_pending(self, action: Cancel) -> None:
        kept: list[tuple[int, int, SendAt]] = []
        for item in self._pending:
            act = item[2]
            same_session = act.session_id == action.session_id
            match_req = action.request_id is None or action.request_id == act.request_id
            if same_session and match_req:
                self._reply_values.pop(act.request_id, None)
            else:
                kept.append(item)
        self._pending = kept

    def run(self) -> DryRunResult:
        ticks = 0
        done = self._handle_actions()
        while done is None:
            ticks += 1
            if ticks > self.max_ticks:
                raise RuntimeError("dry run tick limit exceeded")
            self._sync_sim_frames()
            timer_ns = self.runner.next_timer_ns()
            tx_times = [due for due, _rid, _a in self._pending]
            frame_times = [due for due, _fe in self._sim_frames.values()]
            candidates = [
                t for t in ([timer_ns] if timer_ns is not None else []) + tx_times + frame_times
            ]
            if not candidates:
                raise RuntimeError("dry run stalled with no timer or pending transaction")
            target = max(self.clock_ns, min(candidates))
            delta = target - self.clock_ns
            self.wall_ns += int(delta / self.time_scale)
            self.clock_ns = target

            due = sorted((t, rid, a) for t, rid, a in self._pending if t <= self.clock_ns)
            for due_ns, rid, _act in due:
                self._pending.remove((due_ns, rid, _act))
                if self.responder is None:
                    vals: dict[str, Value] = {"ok": 1}
                    vals.update(self._fields_by_cmd.get((_act.role, _act.command_id), {}))
                else:
                    vals = dict(self._reply_values.pop(rid, {}))
                self.runner.on_event(
                    TxDoneEvent(rid, TxOutcome.ANSWERED, at_ns=due_ns, values=vals)
                )
            due_frames = sorted(
                (d, k, fe) for k, (d, fe) in list(self._sim_frames.items()) if d <= self.clock_ns
            )
            for due_ns, k, fe in due_frames:
                if k in self._sim_frames:
                    del self._sim_frames[k]
                    self.runner.on_event(
                        FrameEvent(fe.session_id, fe.command, fe.values, at_ns=due_ns, role=fe.role)
                    )
            if timer_ns is not None and timer_ns <= self.clock_ns and done is None:
                self.runner.on_event(TimerEvent(self.clock_ns))
            done = self._handle_actions()
        return DryRunResult(
            outcome=done.outcome,
            journal=self.runner.journal,
            verdicts=dict(done.verdicts),
            virtual_elapsed_ns=self.clock_ns - self._start_ns,
            wall_elapsed_ns=self.wall_ns,
        )
