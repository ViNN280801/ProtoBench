"""Static preflight and protocol compatibility checks for experiments (ES 3.3, 4.8, 11.3)."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, fields, is_dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, cast

from protobench.domain import expr
from protobench.domain.expr.nodes import Name
from protobench.domain.model.experiment import (
    AwaitMode,
    CleanupBlock,
    ExperimentDocument,
    IfStep,
    LogStep,
    LoopStep,
    ParallelStep,
    PromptStep,
    ProtocolRef,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    SetStep,
    SettleMode,
    SettleStep,
    Step,
    VariableType,
    WaitFrameStep,
    WaitStep,
    iter_steps,
    resolve_timeout_ms,
)
from protobench.domain.model.layout import BitField, Field
from protobench.domain.model.protocol import Command, Parameter, Protocol
from protobench.domain.validation import Issue, Level, issue

DAY_LIMIT = 31622400000
IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MAX_ROLES = 32
MAX_STEPS = 10000
MAX_DEPTH = 16
MIN_BRANCHES = 2
MAX_BRANCHES = 32
MAX_VARIABLES = 256
MAX_SERIES = 256
MAX_MONITORS = 64
MAX_GUARDS = 64
MAX_PLOTS = 32
MAX_RECORD_SERIES = 64
MAX_CLEANUP_STEPS = 32
MAX_STAGE = 16
MAX_PLOT_CURVES = 32


@dataclass(frozen=True, slots=True)
class BoundProtocol:
    """Protocol bound to a role session, with optional identity from its file."""

    model: Protocol
    ref: ProtocolRef | None = None
    timeout_ms: int | None = None

    def default_timeout(self) -> int | None:
        if self.timeout_ms is not None:
            return self.timeout_ms
        return self.model.settings.timing.response_timeout_ms


def path_escapes(value: str) -> bool:
    """True when a relative reference leaves the experiment folder or names a device."""
    if not value:
        return False
    if "\x00" in value or "\\" in value or value.startswith("~"):
        return True
    posix = PurePosixPath(value)
    win = PureWindowsPath(value)
    if posix.is_absolute() or win.is_absolute() or bool(win.drive):
        return True
    return any(part in ("..", "") for part in posix.parts)


def _norm_bound(item: BoundProtocol | Protocol | None) -> BoundProtocol | None:
    if item is None or isinstance(item, BoundProtocol):
        return item
    return BoundProtocol(item)


def _walk_nodes(value: object) -> Iterator[object]:
    if isinstance(value, tuple):
        for sub in cast("tuple[object, ...]", value):
            yield from _walk_nodes(sub)
    elif is_dataclass(value) and not isinstance(value, type):
        yield value
        for f in fields(value):
            yield from _walk_nodes(getattr(value, f.name))


def _expr_names(
    source: str,
) -> tuple[Issue | None, frozenset[str], tuple[tuple[str, str, str], ...]]:
    try:
        parsed = expr.parse(source)
    except expr.ExprError as exc:
        return exc.to_issue(), frozenset(), ()
    names: set[str] = set()
    refs: list[tuple[str, str, str]] = []
    for node in _walk_nodes(parsed.root):
        if isinstance(node, Name):
            names.add(node.name)
            parts = node.name.split(".")
            if len(parts) == 3 and all(parts):
                refs.append((parts[0], parts[1], parts[2]))
    return None, frozenset(names), tuple(refs)


def step_depth(steps: tuple[Step, ...], depth: int = 1) -> int:
    """Nesting depth of a step tree; root steps are depth 1."""
    if depth > MAX_DEPTH:
        return depth
    worst = depth if steps else depth - 1
    for step in steps:
        if isinstance(step, ParallelStep):
            for branch in step.branches:
                worst = max(worst, step_depth(branch.steps, depth + 1))
        elif isinstance(step, LoopStep):
            worst = max(worst, step_depth(step.steps, depth + 1))
        elif isinstance(step, IfStep):
            worst = max(worst, step_depth((*step.then_steps, *step.else_steps), depth + 1))
    return worst


def _var_initial_ok(vtype: VariableType, value: object) -> bool:
    if vtype is VariableType.INT:
        return type(value) is int
    if vtype is VariableType.FLOAT:
        return (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )
    if vtype is VariableType.BOOL:
        return type(value) is bool
    return isinstance(value, str)


def _step_exprs(step: Step) -> tuple[str, ...]:
    if isinstance(step, WaitStep) and step.until is not None:
        return (step.until,)
    if isinstance(step, IfStep):
        return (step.when,)
    if isinstance(step, LoopStep) and step.until is not None:
        return (step.until,)
    if isinstance(step, SetStep):
        return (step.value,)
    if isinstance(step, SendStep):
        return tuple(v for _, v in step.send.params_expr)
    if isinstance(step, SettleStep):
        base = tuple(v for _, v in step.sample.params_expr) if step.sample is not None else ()
        return (step.target, *base) if step.target else base
    if isinstance(step, WaitFrameStep) and step.send is not None:
        return tuple(v for _, v in step.send.params_expr)
    return ()


def _doc_exprs(doc: ExperimentDocument) -> Iterator[str]:
    for g in doc.guards:
        yield g.when
    for s in doc.series:
        if s.expression:
            yield s.expression
    for m in doc.monitors:
        yield from (v for _, v in m.send.params_expr)
    for step in doc.all_steps():
        yield from _step_exprs(step)


class _Static:
    def __init__(
        self,
        doc: ExperimentDocument,
        protocol_timeouts: Mapping[str, int | None],
        check_time: Callable[[], None] | None,
    ) -> None:
        self.doc = doc
        self.protocol_timeouts = protocol_timeouts
        self.check_time = check_time or (lambda: None)
        self.issues: list[Issue] = []
        self._seen: set[tuple[str, str, tuple[tuple[str, str], ...], Level]] = set()
        self.role_ids = {r.id for r in doc.roles}
        self.var_ids = {v.id for v in doc.variables}
        self.series_ids = {s.id for s in doc.series}
        self.var_initial = {v.id: v.initial for v in doc.variables}
        self.step_ids: set[str] = set()
        self.step_count = 0
        self.program_writes = {
            s.variable
            for s in iter_steps(doc.program)
            if isinstance(s, (SetStep, PromptStep)) and s.variable
        }
        self.expr_refs: list[tuple[str, str, str, str]] = []
        self.cache: dict[
            str, tuple[Issue | None, frozenset[str], tuple[tuple[str, str, str], ...]]
        ] = {}

    def add(self, item: Issue) -> None:
        key = (item.code, item.path, item.args, item.level)
        if key not in self._seen:
            self._seen.add(key)
            self.issues.append(item)

    def ms(
        self,
        path: str,
        name: str,
        value: int | None,
        minimum: int = 1,
        maximum: int = DAY_LIMIT,
    ) -> None:
        if value is None:
            return
        if type(value) is not int or not minimum <= value <= maximum:
            self.add(
                issue(
                    "experiment.value_range",
                    path,
                    field=name,
                    value=value,
                    minimum=minimum,
                    maximum=maximum,
                )
            )

    def count_limit(self, path: str, name: str, count: int, maximum: int) -> None:
        if count > maximum:
            self.add(issue("experiment.limit", path, name=name, count=count, maximum=maximum))

    def ident(self, path: str, value: str) -> None:
        if not IDENT_RE.fullmatch(value):
            self.add(issue("experiment.bad_ident", path, id=value))

    def expr(self, source: str, path: str) -> frozenset[str]:
        if source not in self.cache:
            self.cache[source] = _expr_names(source)
        problem, names, refs = self.cache[source]
        if problem is not None:
            self.add(Issue(problem.code, problem.args, problem.level, path))
            return frozenset()
        for role_id, command_id, field_id in refs:
            self.expr_refs.append((role_id, command_id, field_id, path))
        return names

    def names_known(self, names: frozenset[str], path: str, scope: frozenset[str]) -> None:
        allowed = scope | self.var_ids | self.series_ids | frozenset(expr.CONSTANTS)
        for name in sorted(names):
            parts = name.split(".")
            if len(parts) == 1 and name in allowed:
                continue
            if len(parts) == 3 and parts[0] in self.role_ids:
                continue
            if len(parts) == 3:
                self.add(issue("experiment.unknown_id", path, kind="role", id=parts[0]))
            else:
                self.add(issue("experiment.unknown_id", path, kind="name", id=name))

    def timeout_ok(
        self,
        path: str,
        kind: str,
        timeout_ms: int | None,
        role: Role | None,
        extra: int | None = None,
    ) -> None:
        default = self.protocol_timeouts.get(role.id) if role is not None else None
        resolved = resolve_timeout_ms(timeout_ms or extra, role, default)
        if resolved is None or resolved <= 0:
            self.add(issue("experiment.timeout_missing", path, kind=kind))

    def send_spec(self, send: SendSpec, path: str, scope: frozenset[str]) -> None:
        if send.role not in self.role_ids:
            self.add(issue("experiment.unknown_id", path, kind="role", id=send.role))
        if not send.command:
            self.add(issue("experiment.step_shape", path, kind="send"))
        if set(send.params_dict()) & set(send.params_expr_dict()):
            self.add(issue("experiment.step_shape", path, kind="send"))
        for key, expr_src in send.params_expr:
            here = f"{path}.params_expr.{key}"
            self.names_known(self.expr(expr_src, here), here, scope)
        self.ms(path, "timeout_ms", send.timeout_ms)
        self.ms(path, "retries", send.retries, 0, 100)

    def cleanup(self, role: Role, block: CleanupBlock) -> None:
        base = f"roles[{role.id}].cleanup"
        self.ms(f"{base}.deadline_ms", "deadline_ms", block.deadline_ms)
        self.ms(f"{base}.stage", "stage", block.stage, 1, MAX_STAGE)
        self.count_limit(f"{base}.steps", "cleanup_steps", len(block.steps), MAX_CLEANUP_STEPS)
        if not block.steps:
            self.add(
                issue(
                    "experiment.limit",
                    f"{base}.steps",
                    name="cleanup_steps",
                    count=0,
                    maximum=MAX_CLEANUP_STEPS,
                )
            )
        worst = 0
        default = self.protocol_timeouts.get(role.id)
        for step in block.steps:
            here = f"{base}.steps[{step.id}]"
            if not isinstance(step, (SendStep, WaitStep, LogStep)) or (
                isinstance(step, WaitStep) and step.duration_ms is None
            ):
                self.add(issue("experiment.cleanup_kind", here, kind=step.kind.value))
                continue
            self.step(step, frozenset(), cleanup_role=role)
            if isinstance(step, SendStep):
                if step.send.role != role.id:
                    self.add(issue("experiment.cleanup_role", here, role=step.send.role))
                for _, expr_src in step.send.params_expr:
                    for name in sorted(self.expr(expr_src, here)):
                        if "." in name or self.var_initial.get(name) is None:
                            self.add(issue("experiment.cleanup_variable", here, name=name))
                if step.send.await_mode is not AwaitMode.NONE:
                    timeout = resolve_timeout_ms(step.send.timeout_ms, role, default) or 0
                    worst += timeout * max(1, step.send.retries)
            elif isinstance(step, WaitStep):
                worst += step.duration_ms or 0
        if worst > block.deadline_ms:
            self.add(
                issue("experiment.cleanup_deadline", base, worst=worst, deadline=block.deadline_ms)
            )

    def step(self, step: Step, scope: frozenset[str], cleanup_role: Role | None = None) -> None:
        self.step_count += 1
        if self.step_count % 64 == 0:
            self.check_time()
        here = f"step[{step.id}]"
        self.ident(here, step.id)
        if step.id in self.step_ids:
            self.add(issue("experiment.duplicate_id", here, id=step.id))
        self.step_ids.add(step.id)
        handler = _HANDLERS.get(type(step))
        if handler is not None:
            handler(self, step, here, scope, cleanup_role)

    def c_send(self, step: SendStep, here: str, scope: frozenset[str], _: Role | None) -> None:
        self.send_spec(step.send, here, scope)
        if step.send.await_mode is not AwaitMode.NONE:
            self.timeout_ok(here, "send", step.send.timeout_ms, self.doc.role(step.send.role))

    def c_wait(
        self, step: WaitStep, here: str, scope: frozenset[str], cleanup_role: Role | None
    ) -> None:
        self.ms(here, "duration_ms", step.duration_ms)
        self.ms(here, "timeout_ms", step.timeout_ms)
        if (step.duration_ms is not None) == (step.until is not None):
            self.add(issue("experiment.step_shape", here, kind="wait"))
        if step.until is not None:
            self.names_known(self.expr(step.until, here), here, scope)
            role = self.doc.role(cleanup_role.id) if cleanup_role else None
            self.timeout_ok(here, "wait", step.timeout_ms, role)

    def c_wait_frame(
        self, step: WaitFrameStep, here: str, scope: frozenset[str], _: Role | None
    ) -> None:
        role_id, command_id = step.target()
        if step.send is not None:
            self.send_spec(step.send, here, scope)
        if role_id not in self.role_ids or not command_id:
            self.add(issue("experiment.step_shape", here, kind="wait_frame"))
        self.ms(here, "timeout_ms", step.timeout_ms)
        extra = step.send.timeout_ms if step.send is not None else None
        self.timeout_ok(here, "wait_frame", step.timeout_ms or extra, self.doc.role(role_id))

    def c_settle(self, step: SettleStep, here: str, scope: frozenset[str], _: Role | None) -> None:
        if step.value not in self.series_ids:
            self.add(issue("experiment.unknown_id", here, kind="series", id=step.value))
        if not math.isfinite(step.tolerance) or step.tolerance <= 0:
            self.add(
                issue(
                    "experiment.value_range",
                    here,
                    field="tolerance",
                    value=step.tolerance,
                    minimum=1,
                    maximum=DAY_LIMIT,
                )
            )
        self.ms(here, "hold_ms", step.hold_ms)
        self.ms(here, "timeout_ms", step.timeout_ms)
        self.ms(here, "period_ms", step.period_ms)
        self.ms(here, "max_gap_ms", step.max_gap_ms)
        self.ms(here, "min_samples", step.min_samples, 2)
        role = None
        if step.sample is not None:
            self.send_spec(step.sample, here, scope)
            role = self.doc.role(step.sample.role)
            if step.period_ms is None:
                self.add(issue("experiment.step_shape", here, kind="settle"))
        if step.mode is SettleMode.WITHIN and not step.target:
            self.add(issue("experiment.step_shape", here, kind="settle"))
        if step.target:
            self.names_known(self.expr(step.target, here), here, scope)
        self.timeout_ok(here, "settle", step.timeout_ms, role)

    def c_parallel(
        self, step: ParallelStep, here: str, scope: frozenset[str], cleanup_role: Role | None
    ) -> None:
        self.timeout_ok(here, "parallel", step.timeout_ms, None)
        if step.max_skew_ms is not None:
            self.ms(here, "max_skew_ms", step.max_skew_ms)
        if not MIN_BRANCHES <= len(step.branches) <= MAX_BRANCHES:
            self.add(
                issue(
                    "experiment.limit",
                    here,
                    name="branches",
                    count=len(step.branches),
                    maximum=MAX_BRANCHES,
                )
            )
        branch_ids: set[str] = set()
        io: list[tuple[str, set[str], set[str]]] = []
        for branch in step.branches:
            bpath = f"{here}.branches[{branch.id}]"
            self.ident(bpath, branch.id)
            if branch.id in branch_ids:
                self.add(issue("experiment.duplicate_id", bpath, id=branch.id))
            branch_ids.add(branch.id)
            if not branch.steps:
                self.add(
                    issue("experiment.branch_empty", bpath, level=Level.WARNING, branch=branch.id)
                )
            for child in branch.steps:
                self.step(child, scope, cleanup_role)
            io.append(self._branch_io(branch.id, branch.steps, here))
        self._parallel_vars(step, here, io)

    def _branch_io(
        self, bid: str, steps: tuple[Step, ...], here: str
    ) -> tuple[str, set[str], set[str]]:
        all_sub = list(iter_steps(steps))
        b_writes = {
            s.variable for s in all_sub if isinstance(s, (SetStep, PromptStep)) and s.variable
        }
        b_reads: set[str] = set()
        for s in all_sub:
            for src in _step_exprs(s):
                b_reads |= self.expr(src, here)
        return bid, b_writes, b_reads

    def _parallel_vars(
        self, step: ParallelStep, here: str, io: list[tuple[str, set[str], set[str]]]
    ) -> None:
        indexes = {
            s.index
            for b in step.branches
            for s in iter_steps(b.steps)
            if isinstance(s, LoopStep) and s.index
        }
        for i, (_, w, _) in enumerate(io):
            for _, w2, _ in io[i + 1 :]:
                for var in sorted(w & w2):
                    self.add(issue("experiment.parallel_write", here, variable=var))
        for bid, _, reads in io:
            others: set[str] = set()
            for other_bid, w, _ in io:
                if other_bid != bid:
                    others |= w
            for var in sorted((reads & others) - indexes):
                self.add(issue("experiment.parallel_read_write", here, variable=var))

    def c_loop(
        self, step: LoopStep, here: str, scope: frozenset[str], cleanup_role: Role | None
    ) -> None:
        modes = sum(v is not None for v in (step.count, step.duration_ms, step.until))
        if modes != 1:
            self.add(issue("experiment.step_shape", here, kind="loop"))
        if step.count is not None:
            self.ms(here, "count", step.count, 1, 2**63 - 1)
        self.ms(here, "duration_ms", step.duration_ms)
        self.ms(here, "period_ms", step.period_ms)
        if step.until is not None:
            self.names_known(self.expr(step.until, here), here, scope)
        inner = scope
        if step.index:
            self.ident(here, step.index)
            inner = scope | {step.index}
        for child in step.steps:
            self.step(child, inner, cleanup_role)

    def c_if(
        self, step: IfStep, here: str, scope: frozenset[str], cleanup_role: Role | None
    ) -> None:
        self.names_known(self.expr(step.when, here), here, scope)
        for child in (*step.then_steps, *step.else_steps):
            self.step(child, scope, cleanup_role)

    def c_set(self, step: SetStep, here: str, scope: frozenset[str], _: Role | None) -> None:
        if step.variable not in self.var_ids:
            self.add(issue("experiment.unknown_id", here, kind="variable", id=step.variable))
        self.names_known(self.expr(step.value, here), here, scope)

    def c_record(self, step: RecordStep, here: str, _: frozenset[str], __: Role | None) -> None:
        bad_list = not 1 <= len(step.series) <= MAX_RECORD_SERIES or len(set(step.series)) != len(
            step.series
        )
        if bad_list:
            self.add(issue("experiment.step_shape", here, kind="record"))
        for name in step.series:
            if name not in self.series_ids:
                self.add(issue("experiment.unknown_id", here, kind="series", id=name))

    def c_prompt(self, step: PromptStep, here: str, _: frozenset[str], __: Role | None) -> None:
        if step.variable and step.variable not in self.var_ids:
            self.add(issue("experiment.unknown_id", here, kind="variable", id=step.variable))
        self.ms(here, "timeout_ms", step.timeout_ms)


_HANDLERS: dict[type[Step], Callable[[_Static, Any, str, frozenset[str], Role | None], None]] = {
    SendStep: _Static.c_send,
    WaitStep: _Static.c_wait,
    WaitFrameStep: _Static.c_wait_frame,
    SettleStep: _Static.c_settle,
    ParallelStep: _Static.c_parallel,
    LoopStep: _Static.c_loop,
    IfStep: _Static.c_if,
    SetStep: _Static.c_set,
    RecordStep: _Static.c_record,
    PromptStep: _Static.c_prompt,
}


def _series_checks(doc: ExperimentDocument, st: _Static) -> None:
    st.count_limit("series", "series", len(doc.series), MAX_SERIES)
    for s in doc.series:
        here = f"series[{s.id}]"
        st.ident(here, s.id)
        if (s.source is None) == (not s.expression):
            st.add(issue("experiment.step_shape", here, kind="series"))
        if s.source is not None:
            if s.source.role not in st.role_ids or not s.source.command or not s.source.field:
                st.add(issue("experiment.unknown_id", here, kind="role", id=s.source.role))
        if s.expression:
            st.names_known(st.expr(s.expression, here), here, frozenset())
        if s.base and s.base not in st.series_ids:
            st.add(issue("experiment.unknown_id", here, kind="series", id=s.base))


def _variable_checks(doc: ExperimentDocument, st: _Static) -> None:
    st.count_limit("variables", "variables", len(doc.variables), MAX_VARIABLES)
    for v in doc.variables:
        here = f"variables[{v.id}]"
        st.ident(here, v.id)
        if v.initial is not None and not _var_initial_ok(v.type, v.initial):
            st.add(issue("experiment.type_mismatch", here, name=v.id, expected=v.type.value))


def _role_list_checks(doc: ExperimentDocument, st: _Static) -> None:
    for r in doc.roles:
        here = f"roles[{r.id}]"
        st.ident(here, r.id)
        st.ms(here, "response_timeout_ms", r.response_timeout_ms)
        bad = r.protocol.file if path_escapes(r.protocol.file) else r.profile
        if path_escapes(bad):
            st.add(issue("experiment.path_escape", here, ref=bad))
        if r.cleanup is not None:
            st.cleanup(r, r.cleanup)


def _plot_monitor_guard_checks(doc: ExperimentDocument, st: _Static) -> None:
    for p in doc.plots:
        here = f"plots[{p.id}]"
        st.ident(here, p.id)
        if path_escapes(p.template):
            st.add(issue("experiment.path_escape", here, ref=p.template))
        if bool(p.x.time) == bool(p.x.series) or not (1 <= len(p.y) <= MAX_PLOT_CURVES):
            st.add(issue("experiment.step_shape", here, kind="plot"))
        if p.x.series and p.x.series not in st.series_ids:
            st.add(issue("experiment.unknown_id", here, kind="series", id=p.x.series))
        for c in p.y:
            if c.series not in st.series_ids:
                st.add(issue("experiment.unknown_id", here, kind="series", id=c.series))
    for m in doc.monitors:
        here = f"monitors[{m.id}]"
        st.ident(here, m.id)
        st.ms(here, "period_ms", m.period_ms)
        st.ms(here, "max_misses", m.max_misses, 1)
        st.send_spec(m.send, here, frozenset())
        for key, expr_src in m.send.params_expr:
            used = st.expr(expr_src, here)
            for var in sorted(used & st.program_writes):
                st.add(issue("experiment.monitor_variable", f"{here}.{key}", name=var))
    for g in doc.guards:
        here = f"guards[{g.id}]"
        st.ident(here, g.id)
        st.names_known(st.expr(g.when, here), here, frozenset())


def _duplicate_top_checks(doc: ExperimentDocument, st: _Static) -> None:
    for label, ids in (
        ("roles", [r.id for r in doc.roles]),
        ("variables", [v.id for v in doc.variables]),
        ("series", [s.id for s in doc.series]),
        ("monitors", [m.id for m in doc.monitors]),
        ("guards", [g.id for g in doc.guards]),
        ("plots", [p.id for p in doc.plots]),
    ):
        for dup, count in Counter(ids).items():
            if count > 1:
                st.add(issue("experiment.duplicate_id", label, id=dup))
    shared = st.var_ids & st.series_ids
    if shared:
        st.add(issue("experiment.duplicate_id", "variables", id=sorted(shared)[0]))


def validate_static(
    doc: ExperimentDocument,
    *,
    protocol_timeouts: Mapping[str, int | None] | None = None,
    check_time: Callable[[], None] | None = None,
) -> list[Issue]:
    """File/model static rules (ES 4.8, 11.3, E13, E14, E32)."""
    st = _Static(doc, dict(protocol_timeouts or {}), check_time)
    st.count_limit("roles", "roles", len(doc.roles), MAX_ROLES)
    st.count_limit("monitors", "monitors", len(doc.monitors), MAX_MONITORS)
    st.count_limit("guards", "guards", len(doc.guards), MAX_GUARDS)
    st.count_limit("plots", "plots", len(doc.plots), MAX_PLOTS)
    _duplicate_top_checks(doc, st)
    _role_list_checks(doc, st)
    _series_checks(doc, st)
    _variable_checks(doc, st)
    _plot_monitor_guard_checks(doc, st)
    for step in doc.program:
        st.step(step, frozenset())
    st.count_limit("program", "steps", st.step_count, MAX_STEPS)
    depth = step_depth(doc.program)
    if depth > MAX_DEPTH:
        st.add(issue("experiment.depth_limit", "program", depth=depth))
    st.check_time()
    return st.issues


def _command_fields(command: Command) -> set[str]:
    found: set[str] = set()
    layouts = list(command.response or ()) + [b for alt in command.alternatives for b in alt]
    for item in _walk_nodes(tuple(layouts)):
        if isinstance(item, (Field, BitField)):
            found.add(item.id)
    return found


def _param_type_ok(param: Parameter, value: object) -> bool:
    kind = param.type
    if (kind.startswith(("u", "i")) and kind[1:].isdigit()) or kind == "bcd":
        ok: bool = type(value) is int
    elif kind in ("f32", "f64"):
        ok = (
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        )
    elif kind in ("ascii", "text", "hex_text", "bytes"):
        ok = isinstance(value, str)
    else:
        ok = False
    if not ok:
        return False
    if kind.startswith("u") and kind[1:].isdigit() and type(value) is int and value < 0:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if param.min is not None and value < param.min:
            return False
        if param.max is not None and value > param.max:
            return False
    return True


class _Compat:
    def __init__(
        self, doc: ExperimentDocument, protocols: Mapping[str, BoundProtocol | Protocol | None]
    ) -> None:
        self.doc = doc
        self.protocols = protocols
        self.issues: list[Issue] = []
        self.seen: set[tuple[object, ...]] = set()
        self.bound = {rid: _norm_bound(v) for rid, v in protocols.items()}
        self.commands = {
            rid: {c.id: c for c in bp.model.commands}
            for rid, bp in self.bound.items()
            if bp is not None
        }
        self.fields_cache: dict[tuple[str, str], set[str]] = {}

    def add(self, item: Issue) -> None:
        key = (item.code, item.path, item.args)
        if key not in self.seen:
            self.seen.add(key)
            self.issues.append(item)

    def fields_for(self, role_id: str, command_id: str, cmd: Command) -> set[str]:
        key = (role_id, command_id)
        if key not in self.fields_cache:
            self.fields_cache[key] = _command_fields(cmd)
        return self.fields_cache[key]

    def check_command(self, role_id: str, command_id: str, path: str) -> Command | None:
        if self.bound.get(role_id) is None or role_id not in self.commands:
            return None
        cmd = self.commands[role_id].get(command_id)
        if cmd is None:
            self.add(issue("experiment.compat_command", path, role=role_id, command=command_id))
        return cmd

    def check_send(self, send: SendSpec, path: str) -> None:
        cmd = self.check_command(send.role, send.command, path)
        if cmd is None:
            return
        params = {p.id: p for p in cmd.params}
        pairs: tuple[tuple[str, object], ...] = tuple(send.params) + tuple(
            (k, None) for k in send.params_expr_dict()
        )
        for name, value in pairs:
            p = params.get(name)
            if p is None:
                self.add(
                    issue(
                        "experiment.compat_param",
                        path,
                        role=send.role,
                        command=send.command,
                        param=name,
                    )
                )
            elif value is not None and not _param_type_ok(p, value):
                self.add(
                    issue(
                        "experiment.compat_param_type",
                        path,
                        role=send.role,
                        command=send.command,
                        param=name,
                        expected=p.type,
                    )
                )
        if send.await_mode is AwaitMode.RESPONSE and not cmd.has_response:
            self.add(
                issue("experiment.compat_response", path, role=send.role, command=send.command)
            )

    def identity(self, role: Role) -> None:
        here = f"roles[{role.id}].protocol"
        bp = self.bound.get(role.id)
        if bp is None:
            self.add(issue("experiment.compat_missing_protocol", here, role=role.id))
            return
        ref = bp.ref
        if ref is None:
            return
        if ref.id and role.protocol.id and ref.id != role.protocol.id:
            self.add(
                issue(
                    "experiment.compat_id",
                    here,
                    level=Level.WARNING,
                    role=role.id,
                    expected=role.protocol.id,
                    actual=ref.id,
                )
            )
        if ref.version and role.protocol.version and ref.version != role.protocol.version:
            self.add(
                issue(
                    "experiment.compat_version",
                    here,
                    level=Level.WARNING,
                    role=role.id,
                    expected=role.protocol.version,
                    actual=ref.version,
                )
            )
        if ref.digest and role.protocol.digest and ref.digest != role.protocol.digest:
            self.add(issue("experiment.compat_digest", here, level=Level.WARNING, role=role.id))

    def steps_and_monitors(self) -> None:
        for step in self.doc.all_steps():
            if isinstance(step, SendStep) and self.bound.get(step.send.role) is not None:
                self.check_send(step.send, f"step[{step.id}].send")
            elif (
                isinstance(step, SettleStep)
                and step.sample is not None
                and self.bound.get(step.sample.role) is not None
            ):
                self.check_send(step.sample, f"step[{step.id}].sample")
            elif isinstance(step, WaitFrameStep):
                wid, cid = step.target()
                if self.bound.get(wid) is not None:
                    if step.send is not None:
                        self.check_send(step.send, f"step[{step.id}].send")
                    else:
                        self.check_command(wid, cid, f"step[{step.id}]")
        for m in self.doc.monitors:
            if self.bound.get(m.send.role) is not None:
                self.check_send(m.send, f"monitors[{m.id}].send")

    def series_and_refs(self) -> None:
        for s in self.doc.series:
            if s.source is not None and self.bound.get(s.source.role) is not None:
                cmd = self.check_command(s.source.role, s.source.command, f"series[{s.id}].source")
                if cmd is not None and s.source.field not in self.fields_for(
                    s.source.role, s.source.command, cmd
                ):
                    self.add(
                        issue(
                            "experiment.compat_field",
                            f"series[{s.id}].source",
                            role=s.source.role,
                            command=s.source.command,
                            field=s.source.field,
                        )
                    )
        st = _Static(self.doc, {}, None)
        for src in _doc_exprs(self.doc):
            st.expr(src, "expr")
        for rid, cid, fid, _ in st.expr_refs:
            cmd = self.check_command(rid, cid, "expr")
            if cmd is not None and fid not in self.fields_for(rid, cid, cmd):
                self.add(issue("experiment.compat_field", "expr", role=rid, command=cid, field=fid))

    def run(self) -> list[Issue]:
        for role in self.doc.roles:
            if role.id in self.protocols:
                self.identity(role)
        self.steps_and_monitors()
        self.series_and_refs()
        return self.issues


def check_compatibility(
    doc: ExperimentDocument,
    protocols: Mapping[str, BoundProtocol | Protocol | None],
) -> list[Issue]:
    """E4 content compatibility of role exchanges against bound protocol objects."""
    return _Compat(doc, protocols).run()


def preflight(
    doc: ExperimentDocument,
    *,
    protocols: Mapping[str, BoundProtocol | Protocol | None] | None = None,
    bindings: Mapping[str, str | None] | None = None,
    open_sessions: Collection[str] | None = None,
    protocol_timeouts: Mapping[str, int | None] | None = None,
) -> list[Issue]:
    """Run preflight: static rules + compatibility + role/session bindings (ES 3.3)."""
    timeouts = dict(protocol_timeouts or {})
    if protocols is not None:
        for rid, raw in protocols.items():
            bp = _norm_bound(raw)
            if bp is not None and bp.default_timeout() is not None:
                timeouts[rid] = bp.default_timeout()
    issues = list(validate_static(doc, protocol_timeouts=timeouts))
    if protocols is not None:
        issues.extend(check_compatibility(doc, protocols))
    if bindings is not None:
        if not doc.roles:
            issues.append(issue("experiment.no_roles", "roles"))
        for role in doc.roles:
            sid = bindings.get(role.id)
            if not sid:
                issues.append(issue("experiment.unbound_role", f"roles[{role.id}]", role=role.id))
            elif open_sessions is not None and sid not in open_sessions:
                issues.append(
                    issue(
                        "experiment.session_closed", f"roles[{role.id}]", role=role.id, session=sid
                    )
                )
    dedup: dict[tuple[object, ...], Issue] = {}
    for entry in issues:
        key = (entry.code, entry.path, entry.args, entry.level)
        dedup.setdefault(key, entry)
    return list(dedup.values())
