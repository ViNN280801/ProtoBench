"""Phase A experiment model value objects and tree mapping."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import cast

import pytest

from protobench.domain.model.experiment import (
    FORMAT_KIND,
    Alignment,
    AlignmentMethod,
    AwaitMode,
    Branch,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    Guard,
    GuardAction,
    IfStep,
    JoinMode,
    LogStep,
    LoopStep,
    Monitor,
    OnError,
    ParallelStep,
    ParamValue,
    PromptMode,
    PromptStep,
    RecordStep,
    Role,
    RoleBinding,
    SampleTime,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    SetStep,
    SettleMode,
    SettleStep,
    StepKind,
    Variable,
    VariableType,
    WaitFrameStep,
    WaitStep,
    iter_steps,
    resolve_timeout_ms,
    step_from_tree,
    step_to_tree,
)


def _sample_tree() -> dict[str, object]:
    return {
        "format": FORMAT_KIND,
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "a_of_t",
        "name": "A(T)",
        "roles": [
            {
                "id": "thermostat",
                "title": "Thermostat",
                "protocol": {
                    "id": "thermostat-demo",
                    "version": "1.0",
                    "file": "protocols/thermostat-demo.json",
                    "digest": "ab" * 32,
                },
                "profile": "profiles/thermostat.json",
                "response_timeout_ms": 2000,
                "sample_time": "rx",
                "cleanup": {
                    "stage": 2,
                    "deadline_ms": 5000,
                    "steps": [
                        {
                            "id": "safe_t",
                            "kind": "send",
                            "send": {
                                "role": "thermostat",
                                "command": "set_temperature",
                                "params": {"T": 25.0},
                            },
                        },
                        {
                            "id": "safe_wait",
                            "kind": "wait",
                            "duration_ms": 100,
                        },
                    ],
                },
            },
            {
                "id": "photometer",
                "protocol": {"id": "photometer-demo"},
            },
        ],
        "variables": [{"id": "i", "type": "int", "initial": 0}],
        "series": [
            {
                "id": "t_bath",
                "source": {
                    "role": "thermostat",
                    "command": "read_temperature",
                    "field": "T",
                },
            },
            {"id": "t_point", "expression": "thermostat.read_temperature.T"},
        ],
        "monitors": [
            {
                "id": "m_t",
                "period_ms": 1000,
                "during_pause": False,
                "max_misses": 3,
                "send": {"role": "thermostat", "command": "read_temperature"},
            }
        ],
        "guards": [
            {
                "id": "g_hot",
                "when": "t_bath > 95.0",
                "action": "emergency_stop",
                "message": "hot",
            }
        ],
        "program": [
            {
                "id": "prep",
                "kind": "parallel",
                "join": "any",
                "timeout_ms": 60000,
                "max_skew_ms": 50,
                "branches": [
                    {
                        "id": "b1",
                        "steps": [
                            {
                                "id": "s1",
                                "kind": "send",
                                "on_error": "skip",
                                "send": {
                                    "role": "photometer",
                                    "command": "measure",
                                    "await": "response",
                                    "timeout_ms": 500,
                                    "retries": 2,
                                    "params_expr": {"wl": "i * 2"},
                                },
                            },
                            {
                                "id": "wf",
                                "kind": "wait_frame",
                                "role": "photometer",
                                "command": "push",
                            },
                        ],
                    },
                    {
                        "id": "b2",
                        "steps": [
                            {"id": "w1", "kind": "wait", "until": "i > 0", "timeout_ms": 1000}
                        ],
                    },
                ],
            },
            {
                "id": "ramp",
                "kind": "loop",
                "count": 5,
                "period_ms": 1000,
                "on_overrun": "shift",
                "index": "i",
                "steps": [
                    {"id": "set_i", "kind": "set", "variable": "i", "value": "i + 1"},
                    {
                        "id": "branch",
                        "kind": "if",
                        "when": "i > 2",
                        "then": [{"id": "lg", "kind": "log", "message": "high"}],
                        "else": [
                            {
                                "id": "rec",
                                "kind": "record",
                                "series": ["t_point"],
                                "enabled": False,
                                "title": "rec",
                            }
                        ],
                    },
                    {
                        "id": "st",
                        "kind": "settle",
                        "value": "t_bath",
                        "mode": "stable",
                        "tolerance": 0.2,
                        "hold_ms": 1000,
                        "timeout_ms": 5000,
                        "period_ms": 200,
                        "min_samples": 4,
                        "max_gap_ms": 500,
                    },
                ],
            },
            {
                "id": "ask",
                "kind": "prompt",
                "message": "go?",
                "mode": "input",
                "variable": "answer",
                "timeout_ms": 60000,
                "on_timeout": "continue",
            },
        ],
        "fault_policy": {
            "on_step_error": "stop",
            "on_disconnect": "stop",
            "reconnect_wait_ms": 1000,
            "hold_timeout_ms": 5000,
            "on_hold_timeout": "stop",
        },
        "alignment": {"method": "linear", "max_gap_ms": 100, "max_row_skew_ms": 10},
        "plots": [
            {
                "id": "p1",
                "x": {"series": "t_point"},
                "y": [{"id": "c1", "series": "t_bath", "axis": "right"}],
                "alignment": {"method": "rows"},
                "style": {"color": "red"},
            }
        ],
        "description": "demo",
    }


def test_document_round_trip_tree() -> None:
    tree = _sample_tree()
    doc = ExperimentDocument.from_tree(tree)
    expected = dict(tree)
    expected["fault_policy"] = {
        k: v
        for k, v in cast("dict[str, object]", tree["fault_policy"]).items()
        if k != "on_hold_timeout"
    }
    assert doc.to_tree() == expected
    assert ExperimentDocument.from_tree(doc.to_tree()) == doc


def test_steps_cover_all_kinds_and_projection() -> None:
    doc = ExperimentDocument.from_tree(_sample_tree())
    kinds = {s.kind for s in iter_steps(doc.program)}
    assert kinds == {
        StepKind.PARALLEL,
        StepKind.SEND,
        StepKind.WAIT_FRAME,
        StepKind.WAIT,
        StepKind.LOOP,
        StepKind.SET,
        StepKind.IF,
        StepKind.LOG,
        StepKind.RECORD,
        StepKind.SETTLE,
        StepKind.PROMPT,
    }
    all_model_kinds = {
        cls.kind
        for cls in (
            SendStep,
            WaitStep,
            WaitFrameStep,
            SettleStep,
            ParallelStep,
            LoopStep,
            IfStep,
            SetStep,
            RecordStep,
            PromptStep,
            LogStep,
        )
    }
    assert kinds == all_model_kinds
    for step in doc.all_steps():
        assert step_from_tree(step_to_tree(step)) == step


def test_immutability_and_defaults() -> None:
    spec = SendSpec(role="r", command="c", params=(("p", 1),))
    with pytest.raises(FrozenInstanceError):
        spec.role = "other"  # type: ignore[misc]
    step = LoopStep(id="l", steps=(SetStep(id="s", variable="v", value="1"),))
    assert step.on_error is OnError.INHERIT and step.enabled is True
    assert step.kind is StepKind.LOOP
    assert resolve_timeout_ms(None, Role("r", response_timeout_ms=500)) == 500
    assert resolve_timeout_ms(20, Role("r", response_timeout_ms=500), 100) == 20
    assert resolve_timeout_ms(None, None, None) is None


def test_role_binding_and_policy_enums() -> None:
    binding = RoleBinding("thermostat", "session-1")
    assert binding.role_id == "thermostat"
    doc = ExperimentDocument.from_tree(_sample_tree())
    role = doc.role("thermostat")
    assert role is not None and role.sample_time is SampleTime.RX
    assert role.cleanup is not None and role.cleanup.stage == 2
    assert role.protocol.digest == "ab" * 32
    assert doc.role("missing") is None
    assert doc.fault_policy.on_step_error is FaultAction.STOP
    policy_default = FaultPolicy()
    assert policy_default.on_step_error is FaultAction.HOLD
    spec = SendSpec(role="r", command="c", await_mode=AwaitMode.NONE, retries=3)
    assert spec.params_dict() == {}
    branch = Branch("b", ())
    assert ParallelStep(id="p", branches=(branch,)).join is JoinMode.ALL
    assert SettleStep(id="x").mode is SettleMode.WITHIN
    assert Guard("g", "x > 1", GuardAction.PAUSE).action is GuardAction.PAUSE
    assert Monitor("m").during_pause is True
    assert Series("s", source=SeriesSource("r", "c", "f")).expression == ""
    assert Variable("v", VariableType.BOOL, True).initial is True
    assert Alignment(AlignmentMethod.ROWS).method is AlignmentMethod.ROWS
    assert PromptStep(id="p", mode=PromptMode.CONFIRM).timeout_ms is None
    assert CleanupBlock().stage == 1
    values: tuple[ParamValue, ...] = (1, 1.5, True, "s")
    assert len(values) == 4
