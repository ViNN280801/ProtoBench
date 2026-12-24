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
- Deferred to W27/W28 and refused by :func:`preflight` (typed ``RunnerPreflightError``
  before run start, never silently ignored): ``ParallelStep``, ``SettleStep``,
  ``WaitFrameStep``, monitors, guards, disconnect auto-reconnect policies. ``ParallelStep``
  arrival in W27 extends the coordinator loop over branches; single sequential branch
  here is the N=1 / non-parallel case (D8, E2).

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
  ``STOP`` stops with cleanup), ``PromptAnswerEvent``.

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
from collections.abc import Callable, Iterable, Mapping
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
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    IfStep,
    LogStep,
    LoopStep,
    OnError,
    OnTimeout,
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
    SettleStep,
    Step,
    Variable,
    VariableType,
    WaitFrameStep,
    WaitStep,
    resolve_timeout_ms,
)
from protobench.domain.model.protocol import Protocol as ProtocolSpec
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
class Done:
    outcome: RunOutcome
    at_ns: int
    verdicts: Mapping[str, CleanupVerdict]
    error: Issue | None = None


Action: TypeAlias = SendAt | WaitUntil | Prompt | Log | Record | Cancel | Done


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


@dataclass(frozen=True, slots=True)
class ValueEvent:
    values: Mapping[str, Value]
    at_ns: int = 0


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


RunEvent: TypeAlias = (
    TimerEvent
    | TxDoneEvent
    | ValueEvent
    | PauseCommand
    | ResumeCommand
    | StopCommand
    | StepOnceCommand
    | HoldCommand
    | HoldDecisionEvent
    | PromptAnswerEvent
    | AbandonCleanupEvent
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
)


def _session_for(role_id: str, bmap: Mapping[str, str]) -> str | None:
    return bmap.get(role_id)


def _pin_for_session(session_id: str | None, pins: Mapping[str, ProtocolPin]) -> ProtocolPin:
    if session_id is not None and session_id in pins:
        return pins[session_id]
    return ProtocolPin()


def _step_label(step: Step) -> str:
    return step.id or str(step.kind)


def _check_timeout_rules(
    step: Step,
    bmap: Mapping[str, str],
    pins: Mapping[str, ProtocolPin],
    role_obj: Role | None,
    default_timeout: int | None,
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
    return out


def _check_expr_syntax(source: str, label: str) -> list[Issue]:
    try:
        parse(source)
    except ExprError as exc:
        return [issue("program.error.expression", step=label, reason=exc.code.value)]
    return []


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
    if isinstance(step, SendStep):
        for _name, src in step.send.params_expr:
            out.extend(_check_expr_syntax(src, label))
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
    if isinstance(st, (ParallelStep, SettleStep, WaitFrameStep)) or not isinstance(
        st, _SUPPORTED_CORE
    ):
        return [issue("program.error.unsupported_step", kind=st.kind.value, step=label)]
    role_obj = document.role(st.send.role) if isinstance(st, SendStep) else None
    out = _check_timeout_rules(st, bmap, pins, role_obj, default_timeout)
    out.extend(_check_expressions(st))
    if isinstance(st, SendStep) and st.send.role not in bmap:
        out.append(issue("program.error.missing_binding", role=st.send.role, step=label))
    if isinstance(st, LoopStep) and st.index and st.index in var_ids:
        out.append(issue("program.error.invalid_loop", step=label))
    if isinstance(st, SetStep) and st.variable not in var_ids:
        out.append(issue("program.error.unknown_variable", variable=st.variable))
    if isinstance(st, PromptStep) and st.variable and st.variable not in var_ids:
        out.append(issue("program.error.unknown_variable", variable=st.variable))
    has_children = isinstance(st, (LoopStep, IfStep))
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


def _unsupported_feature_issues(document: ExperimentDocument) -> list[Issue]:
    out: list[Issue] = []
    if document.monitors:
        m_id = getattr(document.monitors[0], "id", "") or "monitor"
        out.append(issue("program.error.unsupported_step", kind="monitor", step=m_id))
    if document.guards:
        g_id = getattr(document.guards[0], "id", "") or "guard"
        out.append(issue("program.error.unsupported_step", kind="guard", step=g_id))
    return out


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
    out.extend(_unsupported_feature_issues(document))

    stack: list[tuple[tuple[Step, ...], int]] = [(document.program, 1)]
    total_steps = 0
    while stack:
        items, depth = stack.pop()
        if depth > MAX_DEPTH:
            continue  # already reported at parent edge
        total_steps += len(items)
        if total_steps > MAX_STEPS:
            out.append(issue("program.error.limits", path="steps", limit=MAX_STEPS))
            break
        for st in items:
            out.extend(_check_one_step(st, depth, document, bmap, pins, default_timeout, var_ids))
            if isinstance(st, LoopStep):
                stack.append((st.steps, depth + 1))
            elif isinstance(st, IfStep):
                stack.append((st.then_steps, depth + 1))
                stack.append((st.else_steps, depth + 1))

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
    timeout_ms: int | None = None
    budget_ms: int | None = None
    params: Mapping[str, Value] = field(default_factory=dict[str, Value])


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
        self._expr_cache: dict[str, Expression] = {}
        self._queue: list[Action] = []
        self._journal: list[JournalEntry] = []
        self._req_counter = 0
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
    ) -> ProgramRunner:
        if time_scale <= 0:
            raise ValueError(issue("program.error.time_scale", scale=time_scale).code)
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
        self._state = RunState.RUNNING
        self._journal_entry("state", detail=self._state.value)
        if program.program:
            self._stack.append(_Frame(steps=program.program))
        self._advance(now)
        return self

    # -- Public read views ----------------------------------------------------

    @property
    def state(self) -> RunState:
        return self._state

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

    @property
    def verdicts(self) -> Mapping[str, CleanupVerdict]:
        return MappingProxyType(dict(self._verdicts))

    @property
    def pinned_snapshots(self) -> Mapping[str, ProtocolPin]:
        return self._pins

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
        if self._state is RunState.HOLD:
            return self._hold_deadline_ns
        if self._state is RunState.STOPPING:
            return self._cleanup_wake_ns()
        candidates: list[int] = []
        active_timer = self._active_timer_ns()
        if active_timer is not None:
            candidates.append(active_timer)
        if self._state is RunState.RUNNING:
            if self._yield_ns is not None:
                candidates.append(self._yield_ns)
            for frame in self._stack:
                if frame.loop is not None and not frame.in_body and frame.wake_ns is not None:
                    candidates.append(frame.wake_ns)
        return min(candidates) if candidates else None

    # -- Event entry point -----------------------------------------------------

    def on_event(self, event: RunEvent) -> None:
        if self._state in (RunState.FINISHED, RunState.IDLE):
            return
        self._now_ns = max(self._now_ns, event.at_ns)
        handlers = {
            TimerEvent: self._ev_timer,
            TxDoneEvent: self._ev_tx_done,
            ValueEvent: self._ev_value,
            PauseCommand: self._ev_pause,
            ResumeCommand: self._ev_resume,
            StopCommand: self._ev_stop,
            StepOnceCommand: self._ev_step_once,
            HoldCommand: self._ev_hold,
            HoldDecisionEvent: self._ev_hold_decision,
            PromptAnswerEvent: self._ev_prompt_answer,
            AbandonCleanupEvent: self._ev_abandon_cleanup,
        }
        handler = handlers.get(type(event))
        if handler is not None:
            cast("Callable[[RunEvent], None]", handler)(event)

    # -- Scope / expression evaluation ----------------------------------------

    def _scope(self) -> dict[str, Value]:
        merged: dict[str, Value] = dict(self._ext)
        merged.update(self._vars)
        return merged

    def _eval(self, source: str, step: Step) -> Value:
        try:
            expr = self._expr_cache.get(source)
            if expr is None:
                expr = parse(source)
                self._expr_cache[source] = expr
            env = Environment(
                mode=Mode.PREVIEW,
                clock=FixedClock(ms=max(0, (self._now_ns - self._t0_ns) // NS_PER_MS)),
            )
            return evaluate(expr, self._scope(), env, Budget(DEFAULT_LIMITS.max_steps))
        except ExprError as exc:
            raise _ExprFailure(
                issue("program.error.expression", step=_step_label(step), reason=exc.code.value)
            ) from exc

    def _eval_wait_until_bool(self, step: WaitStep) -> bool:
        """Evaluate ``wait.until``: unobserved field/series names mean not yet True."""
        try:
            return bool(self._eval(step.until or "", step))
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
                seq=len(self._journal),
                run_ns=self._now_ns - self._t0_ns,
                kind=kind,
                step_id=step_id,
                role=role,
                detail=detail,
            )
        )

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

    def _start_leaf(self, step: Step, now: int) -> None:
        if isinstance(step, SetStep):
            value = self._eval(step.value, step)
            self._set_var(step.variable, value, step)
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
        if self._state is RunState.PAUSED:
            if active.kind == "prompt":
                return active.deadline_ns
            if not self._single_inflight:
                return None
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
    ) -> None:
        if not keep_active:
            self._active = None
            self._single_inflight = False
        self._hold_prev_state = self._state if self._state is RunState.PAUSED else RunState.RUNNING
        self._state = RunState.HOLD
        self._hold_error = failure
        self._held_step = retry_step
        timeout_ms = self._doc.fault_policy.hold_timeout_ms
        if self._doc.fault_policy.on_hold_timeout is FaultAction.STOP and timeout_ms > 0:
            self._hold_deadline_ns = now + timeout_ms * NS_PER_MS
        else:
            self._hold_deadline_ns = None
        label = _step_label(retry_step) if retry_step is not None else _failure_step_arg(failure)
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

    def _can_retry_send(self, active: _Active, now: int) -> bool:
        allowed = self._state is RunState.RUNNING or (
            self._state is RunState.PAUSED and self._single_inflight
        )
        return (
            active.attempt < active.retries
            and active.session_id in self._bmap.values()
            and (active.deadline_ns is None or now < active.deadline_ns)
            and allowed
            and self._stop_after_active is None
        )

    def _ev_tx_done(self, event: TxDoneEvent) -> None:
        now = self._now_ns
        if self._state is RunState.STOPPING:
            self._on_cleanup_tx(event, now)
            return
        active = self._active
        if active is None or active.kind != "send" or active.req_id != event.request_id:
            return
        step = active.step
        assert isinstance(step, SendStep)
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
            for key, val in event.values.items():
                self._ext[f"{step.send.role}.{step.send.command}.{key}"] = val
            self._journal_entry(
                "tx", step_id=step.id, role=step.send.role, detail=event.status.value
            )
            self._complete_active(now)
            return
        if self._can_retry_send(active, now):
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
        if self._state is RunState.PAUSED:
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
        self._single_budget = 1
        self._advance(self._now_ns)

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

    def _finish_cleanup_block(self, cr: _CleanupRun, failed: bool, now: int) -> None:
        if cr.done:
            return
        cr.done = True
        if failed:
            cr.failed = True
            if cr.req_id is not None:
                self._queue.append(Cancel(cr.session_id, cr.req_id))
            self._verdicts[cr.role.id] = CleanupVerdict.FAILED
            self._emit_log(issue("program.cleanup.failed", role=cr.role.id), now)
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
                self._finish_cleanup_block(cr, True, now)
            else:
                self._cleanup_advance(cr, now)
        if all(cr.done for cr in stage):
            self._cleanup_stage_idx += 1
            self._start_cleanup_stage(now)

    def _on_cleanup_tx(self, event: TxDoneEvent, now: int) -> None:
        for cr in self._current_stage():
            if not cr.done and cr.req_id == event.request_id:
                cr.req_id = None
                if event.status is not TxOutcome.ANSWERED:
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
        self.wall_ns = 0
        self._pending: list[tuple[int, int, SendAt]] = []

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
                        self._pending.append((sent_at + self.latency_ns, action.request_id, action))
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
            if not (same_session and match_req):
                kept.append(item)
        self._pending = kept

    def run(self) -> DryRunResult:
        ticks = 0
        done = self._handle_actions()
        while done is None:
            ticks += 1
            if ticks > self.max_ticks:
                raise RuntimeError("dry run tick limit exceeded")
            timer_ns = self.runner.next_timer_ns()
            tx_times = [due for due, _rid, _a in self._pending]
            candidates = [t for t in ([timer_ns] if timer_ns is not None else []) + tx_times]
            if not candidates:
                raise RuntimeError("dry run stalled with no timer or pending transaction")
            target = max(self.clock_ns, min(candidates))
            delta = target - self.clock_ns
            self.wall_ns += int(delta / self.time_scale)
            self.clock_ns = target

            due = sorted((t, rid, a) for t, rid, a in self._pending if t <= self.clock_ns)
            for due_ns, rid, _act in due:
                self._pending.remove((due_ns, rid, _act))
                self.runner.on_event(
                    TxDoneEvent(rid, TxOutcome.ANSWERED, at_ns=due_ns, values={"ok": 1})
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
