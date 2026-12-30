"""Immutable experiment documents and program steps."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
from collections.abc import Callable
from typing import Any, ClassVar

from protobench_storage.document_header import EXPERIMENT_KIND as FORMAT_KIND
from protobench_storage.document_header import VERSION as FORMAT_VERSION

type ParamValue = str | int | float | bool


class StepKind(StrEnum):
    SEND = "send"
    WAIT = "wait"
    WAIT_FRAME = "wait_frame"
    SETTLE = "settle"
    PARALLEL = "parallel"
    LOOP = "loop"
    IF = "if"
    SET = "set"
    RECORD = "record"
    PROMPT = "prompt"
    LOG = "log"


class OnError(StrEnum):
    INHERIT = "inherit"
    RETRY = "retry"
    SKIP = "skip"
    HOLD = "hold"
    STOP = "stop"


class FaultAction(StrEnum):
    HOLD = "hold"
    STOP = "stop"


class OnTimeout(StrEnum):
    CONTINUE = "continue"
    HOLD = "hold"
    STOP = "stop"


class AwaitMode(StrEnum):
    RESPONSE = "response"
    NONE = "none"


class SettleMode(StrEnum):
    WITHIN = "within"
    STABLE = "stable"


class JoinMode(StrEnum):
    ALL = "all"
    ANY = "any"


class OverrunPolicy(StrEnum):
    SKIP = "skip"
    SHIFT = "shift"
    STOP = "stop"


class PromptMode(StrEnum):
    INFO = "info"
    CONFIRM = "confirm"
    INPUT = "input"


class SampleTime(StrEnum):
    TX = "tx"
    RX = "rx"
    MID = "mid"


class AlignmentMethod(StrEnum):
    ROWS = "rows"
    LINEAR = "linear"
    HOLD = "hold"
    NEAREST = "nearest"


class VariableType(StrEnum):
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    STRING = "string"


class GuardAction(StrEnum):
    PAUSE = "pause"
    STOP = "stop"
    EMERGENCY_STOP = "emergency_stop"


@dataclass(frozen=True, slots=True)
class ProtocolRef:
    id: str
    version: str = ""
    digest: str = ""
    file: str = ""


@dataclass(frozen=True, slots=True)
class SendSpec:
    role: str = ""
    command: str = ""
    params: tuple[tuple[str, ParamValue], ...] = ()
    params_expr: tuple[tuple[str, str], ...] = ()
    override: tuple[tuple[str, Any], ...] = ()
    await_mode: AwaitMode | None = None
    timeout_ms: int | None = None
    retries: int = 0

    def params_dict(self) -> dict[str, ParamValue]:
        return dict(self.params)

    def params_expr_dict(self) -> dict[str, str]:
        return dict(self.params_expr)

    def override_tree(self) -> dict[str, Any]:
        return deepcopy(dict(self.override))


@dataclass(frozen=True, slots=True)
class Step:
    id: str = ""
    on_error: OnError = OnError.INHERIT
    enabled: bool = True
    title: str = ""
    kind: ClassVar[StepKind]


@dataclass(frozen=True, slots=True)
class SendStep(Step):
    send: SendSpec = field(default_factory=SendSpec)
    kind: ClassVar[StepKind] = StepKind.SEND


@dataclass(frozen=True, slots=True)
class WaitStep(Step):
    duration_ms: int | None = None
    until: str | None = None
    timeout_ms: int | None = None
    kind: ClassVar[StepKind] = StepKind.WAIT


@dataclass(frozen=True, slots=True)
class WaitFrameStep(Step):
    send: SendSpec | None = None
    role: str = ""
    command: str = ""
    timeout_ms: int | None = None
    kind: ClassVar[StepKind] = StepKind.WAIT_FRAME

    def target(self) -> tuple[str, str]:
        if self.send is not None:
            return self.send.role, self.send.command
        return self.role, self.command


@dataclass(frozen=True, slots=True)
class SettleStep(Step):
    value: str = ""
    mode: SettleMode = SettleMode.WITHIN
    tolerance: float = 0.0
    hold_ms: int = 0
    timeout_ms: int | None = None
    target: str = ""
    sample: SendSpec | None = None
    period_ms: int | None = None
    min_samples: int = 2
    max_gap_ms: int | None = None
    kind: ClassVar[StepKind] = StepKind.SETTLE


@dataclass(frozen=True, slots=True)
class Branch:
    id: str
    steps: tuple[Step, ...] = ()


@dataclass(frozen=True, slots=True)
class ParallelStep(Step):
    branches: tuple[Branch, ...] = ()
    timeout_ms: int = 0
    join: JoinMode = JoinMode.ALL
    max_skew_ms: int | None = None
    kind: ClassVar[StepKind] = StepKind.PARALLEL


@dataclass(frozen=True, slots=True)
class LoopStep(Step):
    steps: tuple[Step, ...] = ()
    count: int | None = None
    duration_ms: int | None = None
    until: str | None = None
    period_ms: int | None = None
    on_overrun: OverrunPolicy = OverrunPolicy.SKIP
    index: str = ""
    kind: ClassVar[StepKind] = StepKind.LOOP


@dataclass(frozen=True, slots=True)
class IfStep(Step):
    when: str = ""
    then_steps: tuple[Step, ...] = ()
    else_steps: tuple[Step, ...] = ()
    kind: ClassVar[StepKind] = StepKind.IF


@dataclass(frozen=True, slots=True)
class SetStep(Step):
    variable: str = ""
    value: str = ""
    kind: ClassVar[StepKind] = StepKind.SET


@dataclass(frozen=True, slots=True)
class RecordStep(Step):
    series: tuple[str, ...] = ()
    kind: ClassVar[StepKind] = StepKind.RECORD


@dataclass(frozen=True, slots=True)
class PromptStep(Step):
    message: str = ""
    mode: PromptMode = PromptMode.INFO
    variable: str = ""
    timeout_ms: int | None = None
    on_timeout: OnTimeout | None = None
    kind: ClassVar[StepKind] = StepKind.PROMPT


@dataclass(frozen=True, slots=True)
class LogStep(Step):
    message: str = ""
    kind: ClassVar[StepKind] = StepKind.LOG


type StepNode = (
    SendStep
    | WaitStep
    | WaitFrameStep
    | SettleStep
    | ParallelStep
    | LoopStep
    | IfStep
    | SetStep
    | RecordStep
    | PromptStep
    | LogStep
)


@dataclass(frozen=True, slots=True)
class Variable:
    id: str
    type: VariableType = VariableType.FLOAT
    initial: ParamValue | None = None
    unit: str = ""


@dataclass(frozen=True, slots=True)
class SampleBlock:
    """A rolling CSV window with a cumulative counter and newest sample first."""

    period_ms: int
    samples: int


@dataclass(frozen=True, slots=True)
class SeriesSource:
    role: str
    command: str
    field: str
    counted_csv: SampleBlock | None = None


@dataclass(frozen=True, slots=True)
class Series:
    id: str
    title: str = ""
    unit: str = ""
    source: SeriesSource | None = None
    expression: str = ""
    base: str = ""


@dataclass(frozen=True, slots=True)
class Monitor:
    id: str
    send: SendSpec = field(default_factory=SendSpec)
    period_ms: int = 1000
    during_pause: bool = True
    max_misses: int = 5

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Monitor):
            return NotImplemented
        # True, 1 and 1.0 compare equal in Python but encode different poll parameters.
        return (
            self.id == other.id
            and self.period_ms == other.period_ms
            and self.during_pause == other.during_pause
            and self.max_misses == other.max_misses
            and self.send == other.send
            and all(
                type(a) is type(b)
                for (_, a), (_, b) in zip(self.send.params, other.send.params, strict=True)
            )
        )


@dataclass(frozen=True, slots=True)
class Guard:
    id: str
    when: str = ""
    action: GuardAction = GuardAction.STOP
    message: str = ""


@dataclass(frozen=True, slots=True)
class CleanupBlock:
    deadline_ms: int = 5000
    stage: int = 1
    steps: tuple[Step, ...] = ()


@dataclass(frozen=True, slots=True)
class Role:
    id: str
    protocol: ProtocolRef = field(default_factory=lambda: ProtocolRef(""))
    title: str = ""
    profile: str = ""
    response_timeout_ms: int | None = None
    sample_time: SampleTime = SampleTime.MID
    cleanup: CleanupBlock | None = None


@dataclass(frozen=True, slots=True)
class FaultPolicy:
    on_step_error: FaultAction = FaultAction.HOLD
    on_disconnect: FaultAction = FaultAction.HOLD
    reconnect_wait_ms: int = 30000
    hold_timeout_ms: int = 600000
    on_hold_timeout: FaultAction = FaultAction.STOP


@dataclass(frozen=True, slots=True)
class Alignment:
    method: AlignmentMethod | None = None
    max_gap_ms: int | None = None
    max_row_skew_ms: int | None = None


@dataclass(frozen=True, slots=True)
class PlotAxis:
    time: str = ""
    series: str = ""


@dataclass(frozen=True, slots=True)
class PlotCurve:
    id: str
    series: str = ""
    axis: str = "left"


@dataclass(frozen=True, slots=True)
class PlotBinding:
    id: str
    x: PlotAxis = field(default_factory=PlotAxis)
    y: tuple[PlotCurve, ...] = ()
    title: str = ""
    alignment: Alignment | None = None
    template: str = ""
    style: tuple[tuple[str, Any], ...] = ()

    def style_tree(self) -> dict[str, Any]:
        return deepcopy(dict(self.style))


@dataclass(frozen=True, slots=True)
class RoleBinding:
    role_id: str
    session_id: str


def _pairs(obj: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
    return tuple((k, deepcopy(obj[k])) for k in sorted(obj))


def _send_from(obj: Mapping[str, Any]) -> SendSpec:
    raw_await = obj.get("await")
    return SendSpec(
        role=obj["role"],
        command=obj["command"],
        params=tuple((k, obj["params"][k]) for k in sorted(obj.get("params", {}))),
        params_expr=tuple((k, obj["params_expr"][k]) for k in sorted(obj.get("params_expr", {}))),
        override=_pairs(obj["override"]) if "override" in obj else (),
        await_mode=None if raw_await is None else AwaitMode(raw_await),
        timeout_ms=obj.get("timeout_ms"),
        retries=obj.get("retries", 0),
    )


def _send_to(spec: SendSpec) -> dict[str, Any]:
    out: dict[str, Any] = {"role": spec.role, "command": spec.command}
    if spec.params:
        out["params"] = dict(spec.params)
    if spec.params_expr:
        out["params_expr"] = dict(spec.params_expr)
    if spec.override:
        out["override"] = spec.override_tree()
    if spec.await_mode is not None:
        out["await"] = spec.await_mode.value
    if spec.timeout_ms is not None:
        out["timeout_ms"] = spec.timeout_ms
    if spec.retries:
        out["retries"] = spec.retries
    return out


def step_from_tree(obj: Mapping[str, Any]) -> StepNode:
    kind = StepKind(obj["kind"])
    common: dict[str, Any] = {
        "id": obj["id"],
        "on_error": OnError(obj.get("on_error", OnError.INHERIT)),
        "enabled": obj.get("enabled", True),
        "title": obj.get("title", ""),
    }
    if kind is StepKind.SEND:
        return SendStep(**common, send=_send_from(obj["send"]))
    if kind is StepKind.WAIT:
        return WaitStep(
            **common,
            duration_ms=obj.get("duration_ms"),
            until=obj.get("until"),
            timeout_ms=obj.get("timeout_ms"),
        )
    if kind is StepKind.WAIT_FRAME:
        return WaitFrameStep(
            **common,
            send=_send_from(obj["send"]) if "send" in obj else None,
            role=obj.get("role", ""),
            command=obj.get("command", ""),
            timeout_ms=obj.get("timeout_ms"),
        )
    if kind is StepKind.SETTLE:
        return SettleStep(
            **common,
            value=obj["value"],
            mode=SettleMode(obj["mode"]),
            tolerance=obj["tolerance"],
            hold_ms=obj["hold_ms"],
            timeout_ms=obj.get("timeout_ms"),
            target=obj.get("target", ""),
            sample=_send_from(obj["sample"]) if "sample" in obj else None,
            period_ms=obj.get("period_ms"),
            min_samples=obj.get("min_samples", 2),
            max_gap_ms=obj.get("max_gap_ms"),
        )
    if kind is StepKind.PARALLEL:
        return ParallelStep(
            **common,
            branches=tuple(
                Branch(b["id"], tuple(step_from_tree(s) for s in b["steps"]))
                for b in obj["branches"]
            ),
            timeout_ms=obj["timeout_ms"],
            join=JoinMode(obj.get("join", JoinMode.ALL)),
            max_skew_ms=obj.get("max_skew_ms"),
        )
    if kind is StepKind.LOOP:
        return LoopStep(
            **common,
            steps=tuple(step_from_tree(s) for s in obj["steps"]),
            count=obj.get("count"),
            duration_ms=obj.get("duration_ms"),
            until=obj.get("until"),
            period_ms=obj.get("period_ms"),
            on_overrun=OverrunPolicy(obj.get("on_overrun", OverrunPolicy.SKIP)),
            index=obj.get("index", ""),
        )
    if kind is StepKind.IF:
        return IfStep(
            **common,
            when=obj["when"],
            then_steps=tuple(step_from_tree(s) for s in obj["then"]),
            else_steps=tuple(step_from_tree(s) for s in obj.get("else", ())),
        )
    if kind is StepKind.SET:
        return SetStep(**common, variable=obj["variable"], value=obj["value"])
    if kind is StepKind.RECORD:
        return RecordStep(**common, series=tuple(obj["series"]))
    if kind is StepKind.PROMPT:
        raw_timeout = obj.get("on_timeout")
        return PromptStep(
            **common,
            message=obj["message"],
            mode=PromptMode(obj["mode"]),
            variable=obj.get("variable", ""),
            timeout_ms=obj.get("timeout_ms"),
            on_timeout=None if raw_timeout is None else OnTimeout(raw_timeout),
        )
    return LogStep(**common, message=obj["message"])


def _wait_tree(step: WaitStep) -> dict[str, Any]:
    return {
        key: getattr(step, key)
        for key in ("duration_ms", "until", "timeout_ms")
        if getattr(step, key) is not None
    }


def _wait_frame_tree(step: WaitFrameStep) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if step.send is not None:
        out["send"] = _send_to(step.send)
    if step.role:
        out["role"] = step.role
    if step.command:
        out["command"] = step.command
    if step.timeout_ms is not None:
        out["timeout_ms"] = step.timeout_ms
    return out


def _settle_tree(step: SettleStep) -> dict[str, Any]:
    out: dict[str, Any] = {
        "value": step.value,
        "mode": step.mode.value,
        "tolerance": step.tolerance,
        "hold_ms": step.hold_ms,
    }
    if step.target:
        out["target"] = step.target
    if step.sample is not None:
        out["sample"] = _send_to(step.sample)
    for key in ("timeout_ms", "period_ms", "max_gap_ms"):
        value = getattr(step, key)
        if value is not None:
            out[key] = value
    if step.min_samples != 2:
        out["min_samples"] = step.min_samples
    return out


def _parallel_tree(step: ParallelStep) -> dict[str, Any]:
    out: dict[str, Any] = {
        "branches": [
            {"id": b.id, "steps": [step_to_tree(s) for s in b.steps]} for b in step.branches
        ],
        "timeout_ms": step.timeout_ms,
    }
    if step.join is not JoinMode.ALL:
        out["join"] = step.join.value
    if step.max_skew_ms is not None:
        out["max_skew_ms"] = step.max_skew_ms
    return out


def _loop_tree(step: LoopStep) -> dict[str, Any]:
    out: dict[str, Any] = {"steps": [step_to_tree(s) for s in step.steps]}
    for key in ("count", "duration_ms", "until", "period_ms"):
        value = getattr(step, key)
        if value is not None:
            out[key] = value
    if step.on_overrun is not OverrunPolicy.SKIP:
        out["on_overrun"] = step.on_overrun.value
    if step.index:
        out["index"] = step.index
    return out


def _if_tree(step: IfStep) -> dict[str, Any]:
    out: dict[str, Any] = {
        "when": step.when,
        "then": [step_to_tree(s) for s in step.then_steps],
    }
    if step.else_steps:
        out["else"] = [step_to_tree(s) for s in step.else_steps]
    return out


def _prompt_tree(step: PromptStep) -> dict[str, Any]:
    out: dict[str, Any] = {"message": step.message, "mode": step.mode.value}
    if step.variable:
        out["variable"] = step.variable
    if step.timeout_ms is not None:
        out["timeout_ms"] = step.timeout_ms
    if step.on_timeout is not None:
        out["on_timeout"] = step.on_timeout.value
    return out


_STEP_BODY: dict[type[Step], Callable[[Any], dict[str, Any]]] = {
    SendStep: lambda s: {"send": _send_to(s.send)},
    WaitStep: _wait_tree,
    WaitFrameStep: _wait_frame_tree,
    SettleStep: _settle_tree,
    ParallelStep: _parallel_tree,
    LoopStep: _loop_tree,
    IfStep: _if_tree,
    SetStep: lambda s: {"variable": s.variable, "value": s.value},
    RecordStep: lambda s: {"series": list(s.series)},
    PromptStep: _prompt_tree,
    LogStep: lambda s: {"message": s.message},
}


def step_to_tree(step: Step) -> dict[str, Any]:
    body = _STEP_BODY.get(type(step))
    if body is None:
        raise TypeError(f"unsupported step class: {type(step).__name__}")
    out: dict[str, Any] = {"id": step.id, "kind": step.kind.value}
    if step.title:
        out["title"] = step.title
    if not step.enabled:
        out["enabled"] = False
    if step.on_error is not OnError.INHERIT:
        out["on_error"] = step.on_error.value
    out.update(body(step))
    return out


def _alignment_from(obj: Mapping[str, Any]) -> Alignment:
    raw = obj.get("method")
    return Alignment(
        None if raw is None else AlignmentMethod(raw),
        obj.get("max_gap_ms"),
        obj.get("max_row_skew_ms"),
    )


def _alignment_to(a: Alignment) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if a.method is not None:
        out["method"] = a.method.value
    if a.max_gap_ms is not None:
        out["max_gap_ms"] = a.max_gap_ms
    if a.max_row_skew_ms is not None:
        out["max_row_skew_ms"] = a.max_row_skew_ms
    return out


@dataclass(frozen=True, slots=True)
class ExperimentDocument:
    id: str
    name: str
    format_version: int = FORMAT_VERSION
    app_version: str = ""
    roles: tuple[Role, ...] = ()
    variables: tuple[Variable, ...] = ()
    series: tuple[Series, ...] = ()
    program: tuple[Step, ...] = ()
    monitors: tuple[Monitor, ...] = ()
    guards: tuple[Guard, ...] = ()
    fault_policy: FaultPolicy = field(default_factory=FaultPolicy)
    alignment: Alignment = field(default_factory=Alignment)
    plots: tuple[PlotBinding, ...] = ()
    description: str = ""

    def role(self, role_id: str) -> Role | None:
        for item in self.roles:
            if item.id == role_id:
                return item
        return None

    def all_steps(self) -> Iterator[Step]:
        """Pre-order walk of program and cleanup steps (cleanup last)."""
        yield from iter_steps(self.program)
        for role in self.roles:
            if role.cleanup is not None:
                yield from iter_steps(role.cleanup.steps)

    @classmethod
    def from_tree(cls, tree: Mapping[str, Any]) -> ExperimentDocument:
        fault_raw = tree.get("fault_policy", {})
        policy = FaultPolicy(
            on_step_error=FaultAction(fault_raw.get("on_step_error", FaultAction.HOLD)),
            on_disconnect=FaultAction(fault_raw.get("on_disconnect", FaultAction.HOLD)),
            reconnect_wait_ms=fault_raw.get("reconnect_wait_ms", 30000),
            hold_timeout_ms=fault_raw.get("hold_timeout_ms", 600000),
            on_hold_timeout=FaultAction(fault_raw.get("on_hold_timeout", FaultAction.STOP)),
        )
        roles = tuple(
            Role(
                id=r["id"],
                protocol=ProtocolRef(
                    id=r["protocol"]["id"],
                    version=r["protocol"].get("version", ""),
                    digest=r["protocol"].get("digest", ""),
                    file=r["protocol"].get("file", ""),
                ),
                title=r.get("title", ""),
                profile=r.get("profile", ""),
                response_timeout_ms=r.get("response_timeout_ms"),
                sample_time=SampleTime(r.get("sample_time", SampleTime.MID)),
                cleanup=(
                    CleanupBlock(
                        deadline_ms=r["cleanup"]["deadline_ms"],
                        stage=r["cleanup"].get("stage", 1),
                        steps=tuple(step_from_tree(s) for s in r["cleanup"]["steps"]),
                    )
                    if "cleanup" in r
                    else None
                ),
            )
            for r in tree["roles"]
        )
        series_items: list[Series] = []
        for s in tree.get("series", ()):
            src = s.get("source")
            series_items.append(
                Series(
                    id=s["id"],
                    title=s.get("title", ""),
                    unit=s.get("unit", ""),
                    source=(
                        None
                        if src is None
                        else SeriesSource(
                            src["role"],
                            src["command"],
                            src["field"],
                            SampleBlock(
                                src["counted_csv"]["period_ms"], src["counted_csv"]["samples"]
                            )
                            if "counted_csv" in src
                            else None,
                        )
                    ),
                    expression=s.get("expression", ""),
                    base=s.get("base", ""),
                )
            )
        plots = tuple(
            PlotBinding(
                id=p["id"],
                x=PlotAxis(p["x"].get("time", ""), p["x"].get("series", "")),
                y=tuple(PlotCurve(c["id"], c["series"], c.get("axis", "left")) for c in p["y"]),
                title=p.get("title", ""),
                alignment=(_alignment_from(p["alignment"]) if "alignment" in p else None),
                template=p.get("template", ""),
                style=_pairs(p["style"]) if "style" in p else (),
            )
            for p in tree.get("plots", ())
        )
        return cls(
            id=tree["id"],
            name=tree["name"],
            format_version=tree.get("format_version", FORMAT_VERSION),
            app_version=tree.get("app", {}).get("version", ""),
            roles=roles,
            variables=tuple(
                Variable(
                    v["id"],
                    VariableType(v["type"]),
                    v.get("initial"),
                    v.get("unit", ""),
                )
                for v in tree.get("variables", ())
            ),
            series=tuple(series_items),
            program=tuple(step_from_tree(s) for s in tree["program"]),
            monitors=tuple(
                Monitor(
                    m["id"],
                    _send_from(m["send"]),
                    m["period_ms"],
                    m.get("during_pause", True),
                    m.get("max_misses", 5),
                )
                for m in tree.get("monitors", ())
            ),
            guards=tuple(
                Guard(
                    g["id"],
                    g["when"],
                    GuardAction(g["action"]),
                    g.get("message", ""),
                )
                for g in tree.get("guards", ())
            ),
            fault_policy=policy,
            alignment=_alignment_from(tree.get("alignment", {})),
            plots=plots,
            description=tree.get("description", ""),
        )

    def to_tree(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "format": FORMAT_KIND,
            "format_version": self.format_version,
            "id": self.id,
            "name": self.name,
            "roles": _roles_to_tree(self.roles),
            "program": [step_to_tree(s) for s in self.program],
        }
        if self.app_version:
            out["app"] = {"version": self.app_version}
        if self.description:
            out["description"] = self.description
        if self.variables:
            out["variables"] = [_variable_to(v) for v in self.variables]
        if self.series:
            out["series"] = [_series_to(s) for s in self.series]
        if self.monitors:
            out["monitors"] = [_monitor_to(m) for m in self.monitors]
        if self.guards:
            out["guards"] = [_guard_to(g) for g in self.guards]
        fault_out = _fault_to(self.fault_policy)
        if fault_out:
            out["fault_policy"] = fault_out
        alignment_out = _alignment_to(self.alignment)
        if alignment_out:
            out["alignment"] = alignment_out
        if self.plots:
            out["plots"] = [_plot_to(p) for p in self.plots]
        return out


def _role_to(r: Role) -> dict[str, Any]:
    proto: dict[str, Any] = {"id": r.protocol.id}
    for key in ("version", "digest", "file"):
        value = getattr(r.protocol, key)
        if value:
            proto[key] = value
    item: dict[str, Any] = {"id": r.id, "protocol": proto}
    if r.title:
        item["title"] = r.title
    if r.profile:
        item["profile"] = r.profile
    if r.response_timeout_ms is not None:
        item["response_timeout_ms"] = r.response_timeout_ms
    if r.sample_time is not SampleTime.MID:
        item["sample_time"] = r.sample_time.value
    if r.cleanup is not None:
        cleanup: dict[str, Any] = {
            "deadline_ms": r.cleanup.deadline_ms,
            "steps": [step_to_tree(s) for s in r.cleanup.steps],
        }
        if r.cleanup.stage != 1:
            cleanup["stage"] = r.cleanup.stage
        item["cleanup"] = cleanup
    return item


def _roles_to_tree(roles: tuple[Role, ...]) -> list[dict[str, Any]]:
    return [_role_to(r) for r in roles]


def _variable_to(var: Variable) -> dict[str, Any]:
    out: dict[str, Any] = {"id": var.id, "type": var.type.value}
    if var.initial is not None:
        out["initial"] = var.initial
    if var.unit:
        out["unit"] = var.unit
    return out


def _series_to(s: Series) -> dict[str, Any]:
    item: dict[str, Any] = {"id": s.id}
    if s.title:
        item["title"] = s.title
    if s.unit:
        item["unit"] = s.unit
    if s.source is not None:
        source: dict[str, Any] = {
            "role": s.source.role,
            "command": s.source.command,
            "field": s.source.field,
        }
        block = s.source.counted_csv
        if block is not None:
            source["counted_csv"] = {"period_ms": block.period_ms, "samples": block.samples}
        item["source"] = source
    if s.expression:
        item["expression"] = s.expression
    if s.base:
        item["base"] = s.base
    return item


def _monitor_to(m: Monitor) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": m.id,
        "send": _send_to(m.send),
        "period_ms": m.period_ms,
    }
    if not m.during_pause:
        out["during_pause"] = False
    if m.max_misses != 5:
        out["max_misses"] = m.max_misses
    return out


def _guard_to(g: Guard) -> dict[str, Any]:
    out: dict[str, Any] = {"id": g.id, "when": g.when, "action": g.action.value}
    if g.message:
        out["message"] = g.message
    return out


def _fault_to(policy: FaultPolicy) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, default in (
        ("on_step_error", FaultAction.HOLD),
        ("on_disconnect", FaultAction.HOLD),
        ("on_hold_timeout", FaultAction.STOP),
    ):
        value: FaultAction = getattr(policy, key)
        if value is not default:
            out[key] = value.value
    for key, default_ms in (("reconnect_wait_ms", 30000), ("hold_timeout_ms", 600000)):
        value_ms: int = getattr(policy, key)
        if value_ms != default_ms:
            out[key] = value_ms
    return out


def _plot_to(p: PlotBinding) -> dict[str, Any]:
    x: dict[str, Any] = {}
    if p.x.time:
        x["time"] = p.x.time
    if p.x.series:
        x["series"] = p.x.series
    curves: list[dict[str, Any]] = []
    for c in p.y:
        curve: dict[str, Any] = {"id": c.id, "series": c.series}
        if c.axis != "left":
            curve["axis"] = c.axis
        curves.append(curve)
    item: dict[str, Any] = {"id": p.id, "x": x, "y": curves}
    if p.title:
        item["title"] = p.title
    if p.alignment is not None:
        item["alignment"] = _alignment_to(p.alignment)
    if p.template:
        item["template"] = p.template
    if p.style:
        item["style"] = p.style_tree()
    return item


def iter_steps(steps: tuple[Step, ...] | list[Step]) -> Iterator[Step]:
    for step in steps:
        yield step
        if isinstance(step, LoopStep):
            yield from iter_steps(step.steps)
        elif isinstance(step, IfStep):
            yield from iter_steps(step.then_steps)
            yield from iter_steps(step.else_steps)
        elif isinstance(step, ParallelStep):
            for branch in step.branches:
                yield from iter_steps(branch.steps)


def resolve_timeout_ms(
    timeout_ms: int | None,
    role: Role | None = None,
    protocol_default_ms: int | None = None,
) -> int | None:
    """E13: step timeout -> role default -> protocol default."""
    for candidate in (
        timeout_ms,
        None if role is None else role.response_timeout_ms,
        protocol_default_ms,
    ):
        if candidate is not None and candidate > 0:
            return candidate
    return None
