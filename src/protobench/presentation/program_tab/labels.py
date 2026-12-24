"""Pure mapping from model/run enums and steps to dictionary keys and summaries."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from protobench.domain.model.experiment import (
    FaultAction,
    IfStep,
    LogStep,
    LoopStep,
    OnError,
    ParallelStep,
    PromptStep,
    RecordStep,
    SendStep,
    SetStep,
    SettleStep,
    Step,
    StepKind,
    WaitFrameStep,
    WaitStep,
)
from protobench.domain.program.runner import CleanupVerdict, RunState

TFunc = Callable[..., str]


def blank_t(key: str, /, **kw: object) -> str:
    return ""


KIND_KEYS: dict[StepKind, str] = {
    StepKind.SEND: "programs.kind.send",
    StepKind.WAIT: "programs.kind.wait",
    StepKind.WAIT_FRAME: "programs.kind.wait_frame",
    StepKind.SETTLE: "programs.kind.settle",
    StepKind.PARALLEL: "programs.kind.parallel",
    StepKind.LOOP: "programs.kind.loop",
    StepKind.IF: "programs.kind.if",
    StepKind.SET: "programs.kind.set",
    StepKind.RECORD: "programs.kind.record",
    StepKind.PROMPT: "programs.kind.prompt",
    StepKind.LOG: "programs.kind.log",
}

STEP_ICONS: dict[StepKind, str] = {
    StepKind.SEND: "send",
    StepKind.WAIT: "step-wait",
    StepKind.WAIT_FRAME: "step-wait",
    StepKind.SETTLE: "step-wait",
    StepKind.PARALLEL: "step-loop",
    StepKind.LOOP: "step-loop",
    StepKind.IF: "step-cond",
    StepKind.SET: "step-var",
    StepKind.RECORD: "step-record",
    StepKind.PROMPT: "step-prompt",
    StepKind.LOG: "step-log",
}

ON_ERROR_KEYS: dict[OnError, str] = {
    OnError.INHERIT: "programs.onerror.inherit",
    OnError.RETRY: "programs.onerror.retry",
    OnError.SKIP: "programs.onerror.skip",
    OnError.HOLD: "programs.onerror.hold",
    OnError.STOP: "programs.onerror.stop",
}

FAULT_KEYS: dict[FaultAction, str] = {
    FaultAction.HOLD: "programs.onerror.hold",
    FaultAction.STOP: "programs.onerror.stop",
}

RUN_STATE_KEYS: dict[RunState, str] = {
    RunState.IDLE: "programs.state.idle",
    RunState.RUNNING: "programs.state.running",
    RunState.PAUSED: "programs.state.paused",
    RunState.HOLD: "programs.state.hold",
    RunState.STOPPING: "programs.state.stopping",
    RunState.FINISHED: "programs.state.finished",
}

VERDICT_KEYS: dict[CleanupVerdict, str] = {
    CleanupVerdict.DONE: "programs.cleanup.verdict.done",
    CleanupVerdict.FAILED: "programs.cleanup.verdict.failed",
    CleanupVerdict.NOT_REACHABLE: "programs.cleanup.verdict.not_reachable",
    CleanupVerdict.NOT_NEEDED: "programs.cleanup.verdict.not_needed",
}

ROLE_STATE_KEYS: dict[str, str] = {
    "ready": "programs.rolestate.ready",
    "busy": "programs.rolestate.busy",
    "waiting": "programs.rolestate.waiting",
    "fault": "programs.rolestate.fault",
    "cleanup": "programs.rolestate.cleanup",
    "safe": "programs.rolestate.safe",
    "unsafe": "programs.rolestate.unsafe",
    "unbound": "programs.rolestate.unbound",
    "closed": "programs.rolestate.closed",
}


def on_error_text(on_error: OnError, default_action: FaultAction, t: TFunc) -> str:
    if on_error is OnError.INHERIT:
        return t("programs.onerror.default_value", policy=t(FAULT_KEYS[default_action]))
    return t(ON_ERROR_KEYS[on_error])


def _fmt_value(value: object) -> str:
    if isinstance(value, float):
        return format(value, "g")
    return str(value)


def _send_what(step: SendStep, t: TFunc) -> str:
    params = dict(step.send.params)
    exprs = dict(step.send.params_expr)
    pieces = [f"{k}={_fmt_value(v)}" for k, v in sorted(params.items())]
    pieces += [f"{k}={v}" for k, v in sorted(exprs.items())]
    base = (
        t("programs.what.send_params", command=step.send.command, params=", ".join(pieces))
        if pieces
        else t("programs.what.send", command=step.send.command)
    )
    return f"{base} [{step.send.role}]"


def _wait_what(step: WaitStep, t: TFunc) -> str:
    if step.duration_ms is not None:
        return t("programs.what.wait", ms=step.duration_ms)
    return f"{step.until or ''}"


def _loop_what(step: LoopStep, t: TFunc) -> str:
    if step.count is not None and step.period_ms is not None:
        return t("programs.plural.loop_count", count=step.count, period=step.period_ms)
    if step.duration_ms is not None:
        return t("programs.what.loop_duration", ms=step.duration_ms)
    return t("programs.what.loop_other")


def _if_what(step: IfStep, t: TFunc) -> str:
    return t("programs.what.if", when=step.when)


def _set_what(step: SetStep, t: TFunc) -> str:
    return t("programs.what.set", variable=step.variable, value=step.value)


def _record_what(step: RecordStep, t: TFunc) -> str:
    if step.series:
        return t("programs.what.record", series=", ".join(step.series))
    return t("programs.what.record_empty")


def _prompt_what(step: PromptStep, t: TFunc) -> str:
    return t("programs.what.prompt", message=step.message)


def _log_what(step: LogStep, t: TFunc) -> str:
    return t("programs.what.log", message=step.message)


def _frame_what(step: WaitFrameStep, t: TFunc) -> str:
    _role, cmd = step.target()
    return t("programs.what.frame", command=cmd)


def _settle_what(step: SettleStep, t: TFunc) -> str:
    return t("programs.what.settle", value=step.value)


def _parallel_what(step: ParallelStep, t: TFunc) -> str:
    return t("programs.what.parallel", count=len(step.branches))


def _timeout_of(step: Step) -> int | None:
    if isinstance(step, SendStep):
        return step.send.timeout_ms
    if isinstance(step, (WaitStep, WaitFrameStep, SettleStep, PromptStep, ParallelStep)):
        return step.timeout_ms
    return None


_TYPED_BUILDERS: dict[type[Step], Callable[[Any, TFunc], str]] = {
    SendStep: _send_what,
    WaitStep: _wait_what,
    WaitFrameStep: _frame_what,
    SettleStep: _settle_what,
    ParallelStep: _parallel_what,
    LoopStep: _loop_what,
    IfStep: _if_what,
    SetStep: _set_what,
    RecordStep: _record_what,
    PromptStep: _prompt_what,
    LogStep: _log_what,
}


def step_summary(step: Step, t: TFunc) -> str:
    fn = _TYPED_BUILDERS.get(type(step))
    base = fn(step, t) if fn is not None else t(KIND_KEYS[step.kind])
    timeout_ms = _timeout_of(step)
    if timeout_ms is not None and timeout_ms > 0:
        base += t("programs.what.timeout_suffix", ms=timeout_ms)
    if step.title:
        return f"{step.title}: {base}"
    return base


def format_hms(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def role_state_text(role_state: str, t: TFunc) -> str:
    return t(ROLE_STATE_KEYS.get(role_state, "programs.rolestate.ready"))


def verdict_text(verdict: CleanupVerdict, t: TFunc) -> str:
    return t(VERDICT_KEYS[verdict])
