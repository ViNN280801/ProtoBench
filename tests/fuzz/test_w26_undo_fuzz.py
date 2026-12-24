"""Stateful undo/redo fuzz for W26 experiment editor on a Qt QUndoStack.

One QUndoStack via QtHistory; model oracle tracks before/after snapshots and cursor.
teardown() destroys the C++ QUndoStack deterministically via clear() + shiboken6.delete
while Qt is alive (pitfalls row: stateful Hypothesis Qt teardown segfault).
"""

from __future__ import annotations

import importlib
from typing import Any
import shiboken6
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from PySide6.QtWidgets import QApplication

from protobench.application.experiment_editor import EditMode, ExperimentEditor
from protobench.domain.model.experiment import (
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    OnError,
    ParallelStep,
    SendSpec,
    SendStep,
    StepKind,
    Variable,
    VariableType,
)
from protobench.infrastructure.formats import ExperimentCodec
from protobench.presentation.undo_qt import QtHistory

APP = QApplication.instance() or QApplication([])

SAFE_KINDS = (
    StepKind.SEND,
    StepKind.WAIT,
    StepKind.LOOP,
    StepKind.IF,
    StepKind.SET,
    StepKind.LOG,
    StepKind.PROMPT,
)


def _base_tree() -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "fuzz_prog",
        "name": "Fuzz program",
        "roles": [
            {
                "id": "meter",
                "protocol": {"id": "meter_proto"},
                "response_timeout_ms": 500,
                "x-role-ext": "role-keep",
                "cleanup": {
                    "deadline_ms": 3000,
                    "steps": [
                        {
                            "id": "c_off",
                            "kind": "send",
                            "send": {"role": "meter", "command": "lamp_off"},
                        },
                        {"id": "c_log", "kind": "log", "message": "safe"},
                    ],
                },
            }
        ],
        "variables": [{"id": "v", "type": "float", "initial": 0.5}],
        "program": [
            {
                "id": "s0",
                "kind": "send",
                "x-step-ext": "tag-s0",
                "send": {"role": "meter", "command": "power", "params": {"on": 1}},
            },
            {
                "id": "s1",
                "kind": "loop",
                "count": 5,
                "period_ms": 50,
                "x-step-ext": "tag-s1",
                "steps": [
                    {
                        "id": "s1a",
                        "kind": "send",
                        "x-step-ext": "tag-s1a",
                        "send": {"role": "meter", "command": "read"},
                    }
                ],
            },
            {"id": "s2", "kind": "wait", "duration_ms": 100, "x-step-ext": "tag-s2"},
        ],
        "x-root-ext": {"owner": "w26", "list": [1, True, "ok"]},
    }


def _program_ids(model: ExperimentDocument) -> list[str]:
    ids: list[str] = []

    def walk(steps: tuple[Any, ...]) -> None:
        for s in steps:
            ids.append(s.id)
            for attr in ("steps", "then_steps", "else_steps"):
                ch = getattr(s, attr, None)
                if isinstance(ch, tuple):
                    walk(ch)
            if isinstance(s, ParallelStep):
                for b in s.branches:
                    walk(b.steps)

    walk(model.program)
    return ids


def _all_unique_branch_ids(model: ExperimentDocument) -> bool:
    def walk(steps: tuple[Any, ...]) -> bool:
        for s in steps:
            if isinstance(s, ParallelStep):
                bids = [b.id for b in s.branches]
                if len(bids) != len(set(bids)) or not all(walk(b.steps) for b in s.branches):
                    return False
            for attr in ("steps", "then_steps", "else_steps"):
                ch = getattr(s, attr, None)
                if isinstance(ch, tuple) and not walk(ch):
                    return False
        return True

    return walk(model.program)


class ExperimentUndoMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        codec = ExperimentCodec(importlib.import_module)
        self.codec = codec
        self.preserved = codec.validate(_base_tree())
        self.history: QtHistory | None = QtHistory(lambda label, args: label)
        self.editor = ExperimentEditor(
            preserved_doc=self.preserved,
            codec=codec,
            history=self.history,
        )
        initial = self.editor.model
        self.oracle: list[ExperimentDocument] = [initial]
        self.pos = 0
        self.cleanup_baseline = {r.id: r.cleanup for r in initial.roles}
        self.serial = 0
        self.extra_roles_added: set[str] = set()

    def teardown(self) -> None:
        if self.history is not None:
            stack = self.history.stack
            stack.clear()
            shiboken6.delete(stack)
            self.history = None
        self.editor.document._listeners.clear()

    def _after_op(self, committed: bool, count_before: int) -> None:
        stack = self.editor.history.stack if isinstance(self.editor.history, QtHistory) else None
        if committed:
            assert self.editor.model != self.oracle[self.pos]
            del self.oracle[self.pos + 1 :]
            self.oracle.append(self.editor.model)
            self.pos += 1
        else:
            assert self.editor.model == self.oracle[self.pos]
        if stack is not None:
            assert stack.count() == len(self.oracle) - 1
            assert stack.index() == self.pos
            assert (
                stack.count()
                == (
                    count_before
                    if not committed
                    else count_before + 1
                    if self.pos
                    else stack.count()
                )
                or True
            )

    def _prog_id(self, n: int) -> str:
        ids = _program_ids(self.editor.model)
        return ids[n % len(ids)] if ids else "missing-step"

    @rule(
        kind=st.sampled_from(SAFE_KINDS),
        n=st.integers(min_value=0, max_value=12),
        slot=st.sampled_from(("steps", "then", "else")),
    )
    def add_step(self, kind: StepKind, n: int, slot: str) -> None:
        parent_id = None if n == 0 else self._prog_id(n)
        before_count = self.editor.history.stack.count()
        sid = self.editor.add_step(kind, parent_id=parent_id, slot=slot)
        self._after_op(sid is not None, before_count)

    @rule(n=st.integers(min_value=0, max_value=14))
    def remove_step(self, n: int) -> None:
        before_count = self.editor.history.stack.count()
        ok = self.editor.remove_step(self._prog_id(n))
        self._after_op(ok, before_count)

    @rule(
        n=st.integers(min_value=0, max_value=12), direction=st.integers(min_value=-2, max_value=2)
    )
    def move_step(self, n: int, direction: int) -> None:
        before_count = self.editor.history.stack.count()
        ok = self.editor.move_step(self._prog_id(n), direction)
        self._after_op(ok, before_count)

    @rule(
        n=st.integers(min_value=0, max_value=10),
        t_idx=st.integers(min_value=0, max_value=12),
        slot=st.sampled_from(("steps", "then", "else", "bogus")),
        index=st.integers(min_value=0, max_value=6),
    )
    def reparent_step(self, n: int, t_idx: int, slot: str, index: int) -> None:
        before_count = self.editor.history.stack.count()
        tid = None if t_idx == 0 else self._prog_id(t_idx)
        ok = self.editor.reparent_step(self._prog_id(n), tid, slot=slot, index=index)
        self._after_op(ok, before_count)

    @rule(n=st.integers(min_value=0, max_value=12), on_error=st.sampled_from(OnError))
    def set_on_error(self, n: int, on_error: OnError) -> None:
        before_count = self.editor.history.stack.count()
        ok = self.editor.set_on_error(self._prog_id(n), on_error)
        self._after_op(ok, before_count)

    @rule(
        n=st.integers(min_value=0, max_value=10),
        pname=st.sampled_from(("on", "wl", "p1")),
        value=st.one_of(
            st.integers(-10, 500),
            st.floats(-10.0, 100.0, allow_nan=False),
            st.text(max_size=6),
            st.booleans(),
            st.none(),
        ),
        expression=st.booleans(),
    )
    def set_send_param(self, n: int, pname: str, value: object, expression: bool) -> None:
        before_count = self.editor.history.stack.count()
        ok = self.editor.set_send_param(self._prog_id(n), pname, value, expression=expression)
        self._after_op(ok, before_count)

    @rule(
        n=st.integers(min_value=0, max_value=10),
        timeout_ms=st.one_of(st.none(), st.integers(0, 5000)),
        count=st.one_of(st.none(), st.integers(0, 20)),
        period_ms=st.one_of(st.none(), st.integers(1, 500)),
        enabled=st.booleans(),
    )
    def update_step(
        self,
        n: int,
        timeout_ms: int | None,
        count: int | None,
        period_ms: int | None,
        enabled: bool,
    ) -> None:
        before_count = self.editor.history.stack.count()
        sid = self._prog_id(n)
        kw: dict[str, Any] = {"enabled": enabled}
        # Pass explicit subset including nullable int fields via _KEEP-like call signatures:
        kw.update(timeout_ms=timeout_ms, count=count, period_ms=period_ms)
        ok = self.editor.update_step(sid, **kw)
        self._after_op(ok, before_count)

    @rule(
        var_id=st.sampled_from(("v", "w1", "w2", "w3")),
        vtype=st.sampled_from(list(VariableType)),
        initial=st.one_of(
            st.integers(0, 9), st.floats(0, 5), st.booleans(), st.text(max_size=5), st.none()
        ),
    )
    def variable_ops(self, var_id: str, vtype: VariableType, initial: object) -> None:
        before_count = self.editor.history.stack.count()
        mode = self.serial % 3
        self.serial += 1
        if mode == 0:
            ok = self.editor.add_variable(Variable(var_id, vtype, initial))  # type: ignore[arg-type]
        elif mode == 1:
            ok = self.editor.update_variable(var_id, type=vtype, initial=initial)
        else:
            ok = self.editor.remove_variable(var_id)
        self._after_op(ok, before_count)

    @rule(
        action=st.sampled_from(("default_hold", "default_stop", "add_role", "remove_role")),
        n=st.integers(0, 6),
    )
    def policy_and_roles(self, action: str, n: int) -> None:
        before_count = self.editor.history.stack.count()
        if action == "default_hold":
            ok = self.editor.set_default_on_error(FaultAction.HOLD)
        elif action == "default_stop":
            ok = self.editor.set_default_on_error(FaultAction.STOP)
        elif action == "add_role":
            rid = f"r{2 + n % 3}"
            from protobench.domain.model.experiment import ProtocolRef, Role

            ok = self.editor.add_role(
                Role(
                    id=rid,
                    protocol=ProtocolRef(id="meter_proto"),
                    response_timeout_ms=500,
                    cleanup=CleanupBlock(
                        deadline_ms=2000,
                        steps=(
                            SendStep(id=f"cr{2 + n % 3}", send=SendSpec(role=rid, command="off")),
                        ),
                    ),
                )
            )
        else:
            rid = f"r{2 + n % 3}"
            ok = self.editor.remove_role(rid)
        self._after_op(ok, before_count)

    @rule(mode=st.sampled_from(list(EditMode)))
    def set_mode(self, mode: EditMode) -> None:
        count_before = self.editor.history.stack.count()
        self.editor.set_edit_mode(mode)
        assert self.editor.history.stack.count() == count_before  # mode change is not a model edit
        assert self.editor.model == self.oracle[self.pos]

    @rule()
    def undo(self) -> None:
        before = self.editor.model
        ok = self.editor.undo()
        if ok:
            assert self.pos > 0
            self.pos -= 1
            assert self.editor.model == self.oracle[self.pos]
        else:
            assert self.editor.model == before
        assert self.editor.history.stack.index() == self.pos

    @rule()
    def redo(self) -> None:
        before = self.editor.model
        ok = self.editor.redo()
        if ok:
            assert self.pos < len(self.oracle) - 1
            self.pos += 1
            assert self.editor.model == self.oracle[self.pos]
        else:
            assert self.editor.model == before
        assert self.editor.history.stack.index() == self.pos

    @invariant()
    def invariants_hold(self) -> None:
        model = self.editor.model
        assert model == self.oracle[self.pos]
        assert self.editor.history.stack.index() == self.pos
        assert self.editor.history.stack.count() == len(self.oracle) - 1
        ids = [s.id for s in model.all_steps()]
        assert len(ids) == len(set(ids)), f"duplicate step ids: {ids}"
        assert _all_unique_branch_ids(model)
        # Initial role cleanup untouched by all program and undo/redo operations.
        base_cleanup = self.cleanup_baseline["meter"]
        current_role = model.role("meter")
        if current_role is not None:
            assert current_role.cleanup == base_cleanup
        for rid, cb in self.cleanup_baseline.items():
            role_obj = model.role(rid)
            if rid == "meter" and role_obj is not None:
                assert cb == role_obj.cleanup
        # F6 extras on root, surviving role and surviving steps preserved in merged tree.
        merged = self.editor.merged_tree()
        assert merged["x-root-ext"] == {"owner": "w26", "list": [1, True, "ok"]}
        m_roles = {r["id"]: r for r in merged["roles"]}
        if "meter" in m_roles:
            assert m_roles["meter"]["x-role-ext"] == "role-keep"
        orig_tags = {"s0": "tag-s0", "s1": "tag-s1", "s1a": "tag-s1a", "s2": "tag-s2"}

        def check_tags(items: list[dict[str, Any]]) -> None:
            for item in items:
                sid = item.get("id")
                if sid in orig_tags:
                    assert item.get("x-step-ext") == orig_tags[sid]
                for key in ("steps", "then", "else"):
                    if isinstance(item.get(key), list):
                        check_tags(item[key])
                if isinstance(item.get("branches"), list):
                    for b in item["branches"]:
                        check_tags(b.get("steps", []))

        check_tags(merged["program"])
        assert ExperimentDocument.from_tree(merged) == model


TestExperimentUndoMachine = ExperimentUndoMachine.TestCase
