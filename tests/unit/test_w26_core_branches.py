"""Branch-focused unit tests for W26 core editor, merge helpers and run controller."""

from __future__ import annotations

from dataclasses import replace

from protobench.application.edits import EditCommand
from protobench_ui.application.experiment_editor import (
    EditMode,
    ExperimentEditor,
    PureUndoHistory,
    _compatible_node,
    _merge_value,
    default_experiment,
)
from protobench_ui.application.experiment_editor_run import ProgramRunController, _estimate_ns
from protobench.application.edits import Document as SnapshotDoc
from protobench.domain.model.experiment import (
    Branch,
    CleanupBlock,
    ExperimentDocument,
    FaultPolicy,
    IfStep,
    LogStep,
    LoopStep,
    OnError,
    ParallelStep,
    PromptStep,
    Role,
    SendSpec,
    SendStep,
    SetStep,
    StepKind,
    Variable,
    VariableType,
    WaitStep,
)
from protobench.domain.program.runner import (
    HoldChoice,
    ProtocolPin,
    RunState,
)
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer
from protobench.domain.transport import TxStatus


class _FakeStack:
    def __init__(self) -> None:
        self.can_u = True
        self.can_r = False
        self.u_calls = 0
        self.r_calls = 0

    def canUndo(self) -> bool:  # noqa: N802
        return self.can_u

    def canRedo(self) -> bool:  # noqa: N802
        return self.can_r

    def undo(self) -> None:
        self.u_calls += 1

    def redo(self) -> None:
        self.r_calls += 1


class _StackOnlyHistory:
    def __init__(self, stack: _FakeStack) -> None:
        self.stack = stack


class _NoStackHistory:
    pass


def _doc() -> ExperimentDocument:
    base = default_experiment()
    return replace(
        base,
        program=(
            SendStep(id="s0", send=SendSpec(role="meter", command="power", params=(("on", 1),))),
            WaitStep(id="w0", duration_ms=50),
            IfStep(
                id="i0",
                when="1 > 0",
                then_steps=(LogStep(id="l0", message="a"),),
                else_steps=(LogStep(id="l1", message="b"),),
            ),
        ),
    )


def test_pure_history_limit_trim_and_no_stack_fallbacks() -> None:
    h = PureUndoHistory(limit=2)
    d: SnapshotDoc[int] = SnapshotDoc(0)
    for n in (1, 2, 3, 4):
        h.push(EditCommand(d, n, "programs.undo.edit_step"))
    assert h.count == 2 and h.index == 2 and d.snapshot == 4
    assert h.undo() and h.undo() and not h.undo()
    assert d.snapshot == 2 and h.redo() and h.redo() and not h.redo()

    fs = _FakeStack()
    ed = ExperimentEditor(_doc(), history=_StackOnlyHistory(fs))
    assert ed.can_undo() and not ed.can_redo()
    assert not ed.can_redo()
    # Explicit branch checks on editor methods with fake stack flags:
    fs.can_u = False
    fs.can_r = True
    assert not ed.undo() and not ed.can_undo()
    assert ed.can_redo() and ed.redo()
    fs.can_u = True
    fs.can_r = False
    assert ed.undo() and not ed.redo()

    ed_none = ExperimentEditor(_doc(), history=_NoStackHistory())
    assert not ed_none.undo() and not ed_none.redo()
    assert not ed_none.can_undo() and not ed_none.can_redo()


def test_add_every_step_kind_and_default_merge_without_preserved_root() -> None:
    ed = ExperimentEditor(_doc())
    assert ed.preserved_root is None
    t = ed.merged_tree()
    assert t["app"]["version"] == "0.1.0.0"
    no_app = replace(_doc(), app_version="")
    ed2 = ExperimentEditor(no_app)
    assert ed2.model.app_version and ed2.merged_tree()["app"]["version"]
    for kind in StepKind:
        sid = ed.add_step(kind, index=0)
        assert sid is not None and ed.find_step(sid) is not None
    assert ed.add_step("not_kind") is None
    assert ed.add_step(StepKind.LOG, parent_id="s0") is None  # non-container parent
    assert ed.move_step("s0", 0) is False and ed.move_step("nope", 1) is False
    assert ed.reparent_step("nope", None) is False
    assert ed.reparent_step("s0", "s0") is False  # self parent refused
    assert not ed.remove_step("c_not_there")


def test_update_step_type_matrix_and_fields() -> None:
    model = replace(
        _doc(),
        program=(
            SendStep(id="s0", send=SendSpec(role="meter", command="power", timeout_ms=100)),
            WaitStep(id="w0", duration_ms=50, timeout_ms=200),
            LoopStep(id="lp", count=5, period_ms=100),
            IfStep(id="i0", when="1 > 0"),
            SetStep(id="st", variable="v", value="1"),
            PromptStep(id="pr", message="m"),
            LogStep(id="lg", message="l"),
        ),
    )
    ed = ExperimentEditor(model)
    assert not ed.update_step("s0", title=5)
    assert not ed.update_step("s0", enabled="yes")
    assert not ed.update_step("s0", when=3)
    assert not ed.update_step("s0", on_error="retry")
    assert not ed.update_step("s0", duration_ms=1.5)
    assert not ed.update_step("s0", count=5)  # inapplicable field on SendStep -> no-op
    assert ed.update_step("s0", command="other", role_id="meter", timeout_ms=None)
    assert ed.update_step("w0", duration_ms=120, timeout_ms=300)
    assert ed.update_step("lp", count=8, period_ms=250, duration_ms=1000)
    assert ed.update_step("i0", when="2 > 1")
    assert ed.update_step("st", variable="v", value="2")
    assert ed.update_step("pr", message="new message")
    assert ed.update_step("lg", message="new log")
    assert ed.set_on_error("s0", OnError.RETRY)
    assert not ed.set_send_param("s0", "on", object())
    assert not ed.set_send_params("s0", 123)
    assert not ed.set_send_params("s0", {})
    assert not ed.set_send_params("s0", {"": 1, "ok": object()})
    assert not ed.set_send_params("w0", {"a": 1})
    assert ed.set_send_params("s0", {"on": 0, "extra": 2.5})
    ed.set_edit_mode(EditMode.LOCKED)
    assert not ed.set_send_params("s0", {"on": 1})
    assert not ed.update_step("s0", timeout_ms=200)
    assert not ed.reparent_step("s0", None)
    assert not ed.set_fault_policy(FaultPolicy())


def test_variable_and_role_branch_matrix_and_policies() -> None:
    ed = ExperimentEditor(_doc())
    assert not ed.update_variable("v", type="float")
    assert not ed.update_variable("v", unit=12)
    assert not ed.update_variable("v", initial=object())
    assert ed.update_variable("v", type=VariableType.FLOAT, initial=None, unit="nm")
    v = next(v for v in ed.model.variables if v.id == "v")
    assert v.initial is None and v.unit == "nm"
    ed.set_edit_mode(EditMode.LOCKED)
    assert not ed.update_variable("v", unit="m") and not ed.add_variable(Variable("z"))
    assert (
        not ed.add_role(Role(id="r2"))
        and not ed.remove_role("meter")
        and not ed.update_role("meter")
    )
    ed.set_edit_mode(EditMode.FREE)

    assert ed.add_role(Role(id="r2", response_timeout_ms=100))
    assert ed.update_role(
        "r2",
        title="Second",
        protocol_id="proto2",
        response_timeout_ms=250,
        cleanup=CleanupBlock(deadline_ms=1000),
    )
    assert ed.update_role("r2", cleanup=None)
    assert not ed.update_role("absent_role", title="x")
    assert ed.set_fault_policy(FaultPolicy(hold_timeout_ms=5000))
    assert ed.remove_role("r2") and ed.model.role("r2") is None


def test_compatible_node_and_merge_value_non_dict_items() -> None:
    codec_model = default_experiment().to_tree()
    from protobench.infrastructure.formats import ExperimentCodec
    import importlib

    codec = ExperimentCodec(importlib.import_module)
    t = codec_model
    t["program"] = [
        {"id": "same", "kind": "send", "send": {"role": "meter", "command": "c"}},
    ]
    t["roles"][0]["id"] = "meter"
    t["program"][0]["id"] = "meter"
    # Role id "meter" and step id "meter" share key in global id index -> both must merge cleanly.
    doc = codec.validate(t)
    ed = ExperimentEditor(preserved_doc=doc, codec=codec)
    merged = ed.merged_tree()
    assert merged["roles"][0]["id"] == "meter" and merged["program"][0]["id"] == "meter"
    from protobench_ui.application.experiment_editor import _index_nodes

    idx = _index_nodes(doc.root)
    cands = idx["meter"]
    role_node = next(n for n in cands if any(k == "protocol" for k, _ in n.members))
    step_node = next(n for n in cands if any(k == "kind" for k, _ in n.members))
    assert not _compatible_node(role_node, {"id": "meter", "kind": "send"})
    assert not _compatible_node(step_node, {"id": "meter", "kind": "wait"})
    assert not _compatible_node(role_node, {"id": "meter", "steps": []})
    assert not _compatible_node(role_node, {"id": "meter", "type": "float"})
    assert not _compatible_node(step_node, {"id": "meter", "protocol": {}})
    assert _merge_value(None, [1, "two", {"k": "v"}], {}) == [1, "two", {"k": "v"}]


def test_preflight_dedup_and_protocol_timeout_map() -> None:
    ed = ExperimentEditor(_doc())
    pins = {
        "sess-1": ProtocolPin(default_timeout_ms=1000),
        "sess-x": ProtocolPin(default_timeout_ms=None),
    }
    issues = ed.preflight_issues({"meter": "sess-1"}, pins)
    markers = [(i.code, i.args, i.path) for i in issues]
    assert len(markers) == len(set(markers))
    assert isinstance(issues, tuple)


def test_estimate_ns_and_run_controller_branch_edges() -> None:
    # Various estimators through public start and controller properties.
    assert _estimate_ns((LoopStep(count=3, duration_ms=100),)) == 100_000_000
    assert _estimate_ns((LoopStep(count=4, steps=(WaitStep(duration_ms=25),)),)) == 100_000_000
    assert _estimate_ns((LoopStep(count=4, steps=(LoopStep(until="x > 0"),)),)) is None
    assert _estimate_ns((LoopStep(until="x > 0"),)) is None
    assert (
        _estimate_ns(
            (
                IfStep(
                    when="1",
                    then_steps=(WaitStep(duration_ms=10),),
                    else_steps=(WaitStep(duration_ms=20),),
                ),
            )
        )
        == 20_000_000
    )
    assert (
        _estimate_ns(
            (
                IfStep(
                    when="1",
                    then_steps=(LoopStep(until="x"),),
                ),
            ),
        )
        is None
    )
    assert (
        _estimate_ns(
            (
                ParallelStep(
                    branches=(Branch("a", (WaitStep(duration_ms=10),)), Branch("b", ())),
                    timeout_ms=100,
                ),
            )
        )
        == 10_000_000
    )
    assert (
        _estimate_ns(
            (ParallelStep(branches=(Branch("a", (LoopStep(until="x"),)),), timeout_ms=100),)
        )
        is None
    )

    # Controller with no on_prompt callback and parallel tree tracking.
    doc = replace(
        _doc(),
        roles=(Role(id="meter", response_timeout_ms=500), Role(id="aux", response_timeout_ms=500)),
        program=(
            LoopStep(
                id="lp",
                count=2,
                steps=(SendStep(id="s0", send=SendSpec(role="meter", command="power")),),
            ),
            ParallelStep(
                id="par",
                timeout_ms=1000,
                branches=(
                    Branch("b1", (SendStep(id="pa", send=SendSpec(role="meter", command="x")),)),
                    Branch("b2", (SendStep(id="pb", send=SendSpec(role="meter", command="y")),)),
                ),
            ),
        ),
    )
    clock = FakeClock(100_000_000)
    timer = FakeTimer(clock)
    handle = FakeHandle("sess-1", auto_status=TxStatus.ANSWERED)
    handle2 = FakeHandle("sess-2", auto_status=TxStatus.ANSWERED)
    ctl = ProgramRunController(clock, timer)
    ctl.refresh()
    assert ctl.sends_for("s0") == 0
    assert not ctl.start(
        doc, {"meter": "sess-1", "aux": "sess-2"}, {"sess-1": handle, "sess-2": handle2}
    )
    # Parallel steps unsupported by W25 runner -> preflight refusal clean.
    assert ctl.preflight_issues
    # Sequential program with loop -> runs and finishes, loop count clamped.
    doc2 = replace(
        doc,
        program=(
            LoopStep(
                id="lp",
                count=2,
                steps=(SendStep(id="s0", send=SendSpec(role="meter", command="power")),),
            ),
        ),
    )
    assert ctl.start(
        doc2, {"meter": "sess-1", "aux": "sess-2"}, {"sess-1": handle, "sess-2": handle2}
    )
    timer.advance_to(clock.now_ns)
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert ctl.loop_iterations("lp")[1] == 2 and ctl.sends_for("s0") >= 1
    assert ctl.answer_prompt(1, True) is False

    # Prompt active at finish: answer_prompt refused when FINISHED for stale id.
    doc3 = replace(doc2, program=(PromptStep(id="pp", message="hi"),))
    c2 = ProgramRunController(clock, timer)
    assert c2.start(doc3, {"meter": "sess-1"}, {"sess-1": handle})
    c2.stop(emergency=True)
    timer.advance_to(clock.now_ns)
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert not c2.answer_prompt(1, True) and not c2.hold_decision(HoldChoice.SKIP)


def test_role_state_finished_verdict_mapping() -> None:
    # Fresh track has no role_ids -> unbound not returned; force via real start and fake verdicts.
    clock = FakeClock(0)
    timer = FakeTimer(clock)
    c = ProgramRunController(clock, timer)
    handle = FakeHandle("s1", auto_status=TxStatus.ANSWERED)
    doc = replace(default_experiment(), program=(WaitStep(id="w", duration_ms=1),))
    assert c.start(doc, {"meter": "s1"}, {"s1": handle})
    timer.advance_to(clock.now_ns + 1_000_000)
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert c.state is RunState.FINISHED
    assert c.role_state("meter") in ("safe", "ready")
    assert c.role_state("ghost_role") == "unbound"
