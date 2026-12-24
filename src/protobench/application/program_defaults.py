"""Preflight-valid default steps for W27 runnable kinds (parallel, settle, wait_frame).

Used by ``ProgramsArea.add_step_of_kind`` so defaults pass both ``validate_static``
(``ExperimentEditor.static_issues`` with no ERROR-level findings) and runner preflight
(``ExperimentEditor.preflight_issues``), and commit atomically with any auto-created
series into the editor undo stack (single undo removes both, like W26 ``record``).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

from protobench.application.experiment_editor import ExperimentEditor
from protobench.domain.model.experiment import (
    Branch,
    ExperimentDocument,
    JoinMode,
    ParallelStep,
    Series,
    SettleMode,
    SettleStep,
    Step,
    StepKind,
    WaitFrameStep,
)

W27_ADD_STEP_KINDS: tuple[StepKind, ...] = (
    StepKind.PARALLEL,
    StepKind.SETTLE,
    StepKind.WAIT_FRAME,
)


def w27_default_step(
    kind: StepKind,
    sid: str,
    role_id: str,
    model: ExperimentDocument,
) -> tuple[Step, tuple[Series, ...]]:
    """Build a W27 default step and any new ``Series`` rows it needs (pure)."""
    rid = (
        role_id
        if any(r.id == role_id for r in model.roles)
        else (model.roles[0].id if model.roles else role_id)
    )
    if kind is StepKind.PARALLEL:
        base = sid[:30]
        return (
            ParallelStep(
                id=sid,
                timeout_ms=5000,
                join=JoinMode.ALL,
                branches=(Branch(id=f"{base}a", steps=()), Branch(id=f"{base}b", steps=())),
            ),
            (),
        )
    if kind is StepKind.SETTLE:
        if model.series:
            series_id = model.series[0].id
            extra: tuple[Series, ...] = ()
        else:
            existing = {s.id for s in model.series} | {v.id for v in model.variables}
            candidate = f"sr{sid}"[:32]
            suffix = 1
            while candidate in existing:
                candidate = f"sr{sid}_{suffix}"[:32]
                suffix += 1
            series_id = candidate
            extra = (Series(id=series_id, expression="0"),)
        return (
            SettleStep(
                id=sid,
                value=series_id,
                mode=SettleMode.WITHIN,
                tolerance=0.1,
                hold_ms=1000,
                timeout_ms=5000,
                target="0",
            ),
            extra,
        )
    if kind is StepKind.WAIT_FRAME:
        return (
            WaitFrameStep(id=sid, role=rid, command="cmd", timeout_ms=5000),
            (),
        )
    raise ValueError(f"not a W27 add-step kind: {kind}")


def add_w27_default_step(
    editor: ExperimentEditor,
    kind: StepKind,
    role_id: str | None = None,
) -> str | None:
    """Add a preflight-valid W27 default step to ``editor`` in one undo command."""
    if not editor.can_edit_structure():
        return None
    model = editor.model
    rid = role_id or (model.roles[0].id if model.roles else "meter")
    ed_any = cast("Any", editor)
    sid: str = ed_any._new_id()
    node, extra_series = w27_default_step(kind, sid, rid, model)
    after = replace(
        model,
        program=model.program + (node,),
        series=model.series + extra_series,
    )
    if not ed_any._commit(after, "programs.undo.add_step"):
        return None
    return sid
