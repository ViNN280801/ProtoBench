"""W26 pure experiment editor session: edits, undo, F6 extras merge, UX62/64 gates, save."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from protobench.application.edits import Document as SnapshotDoc
from protobench.application.experiment_editor import (
    EditMode,
    ExperimentEditor,
    PureUndoHistory,
    default_experiment,
)
from protobench.domain.model.experiment import (
    Branch,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    IfStep,
    LogStep,
    LoopStep,
    OnError,
    ParallelStep,
    Role,
    SendSpec,
    SendStep,
    SetStep,
    StepKind,
    Variable,
    VariableType,
)
from protobench.domain.model.experiment_preflight import validate_static
from protobench.domain.program.runner import ProtocolPin
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files


def _codec() -> ExperimentCodec:
    return ExperimentCodec(importlib.import_module)


def _base_model() -> ExperimentDocument:
    return ExperimentDocument(
        id="s5_prog",
        name="S5 measurement",
        app_version="0.1.0.0",
        roles=(
            Role(
                id="meter",
                protocol=default_experiment().roles[0].protocol,
                response_timeout_ms=1000,
                cleanup=CleanupBlock(
                    deadline_ms=5000,
                    steps=(SendStep(id="c_off", send=SendSpec(role="meter", command="off")),),
                ),
            ),
        ),
        variables=(Variable("i0", VariableType.FLOAT, 12873.0, "counts"),),
        program=(
            SendStep(id="s_on", send=SendSpec(role="meter", command="power", params=(("on", 1),))),
            LoopStep(
                id="loop",
                count=10,
                period_ms=1000,
                steps=(
                    SendStep(id="s_read", send=SendSpec(role="meter", command="read")),
                    LogStep(id="s_log", message="tick"),
                ),
            ),
            IfStep(
                id="cond",
                when="i0 > 0",
                then_steps=(SetStep(id="st", variable="i0", value="1"),),
            ),
        ),
    )


def _rich_tree() -> dict[str, Any]:
    doc = ExperimentCodec(importlib.import_module).from_model(_base_model())
    tree = doc.root.tree()
    tree["x-root"] = {"keep": [1, "two", True], "nested": {"a": 1}}
    tree["app"]["x-app"] = "meta"
    tree["roles"][0]["x-role"] = "keep-role"
    tree["roles"][0]["cleanup"]["x-clean"] = 7
    tree["program"][0]["x-step"] = {"tag": "on"}
    tree["program"][0]["send"]["x-send"] = "ext"
    tree["program"][1]["x-loop"] = [True, 2]
    tree["program"][1]["steps"][0]["x-inner"] = "child"
    tree["variables"][0]["x-var"] = {"u": 1}
    return tree


def test_default_experiment_and_pure_undo_history() -> None:
    base = default_experiment()
    assert base.app_version and base.roles and base.roles[0].response_timeout_ms
    assert not [i for i in validate_static(base) if i.level is Level.ERROR]

    history = PureUndoHistory(limit=10)
    doc: SnapshotDoc[int] = SnapshotDoc(0)
    from protobench.application.edits import EditCommand

    assert not history.can_undo() and not history.can_redo()
    assert not history.undo() and not history.redo()
    for n in range(1, 4):
        history.push(EditCommand(doc, n, "programs.undo.edit_step"))
    assert history.count == 3 and history.index == 3 and doc.snapshot == 3
    assert history.undo() and doc.snapshot == 2
    assert history.can_redo()
    history.push(EditCommand(doc, 9, "programs.undo.edit_step"))
    assert not history.can_redo() and doc.snapshot == 9 and history.count == 3
    history.clear()
    assert history.count == 0 and not history.can_undo()


def test_one_undo_step_per_committed_edit_and_oracle() -> None:
    model = _base_model()
    ed = ExperimentEditor(model)
    snaps = [ed.model]
    index = 0

    def commit(ok: bool) -> None:
        nonlocal index
        if ok:
            assert ed.model != snaps[index]
            del snaps[index + 1 :]
            snaps.append(ed.model)
            index += 1
        assert ed.history.count == len(snaps) - 1

    commit(ed.set_on_error("s_on", OnError.RETRY))
    commit(ed.update_step("s_on", title="Power", command="power", timeout_ms=250))
    commit(ed.set_send_param("s_on", "on", 0))
    commit(ed.add_step(StepKind.WAIT) is not None)
    commit(ed.move_step("cond", -1))
    commit(ed.reparent_step("s_on", "loop"))
    assert not ed.reparent_step("loop", "s_on")  # cycle refused, no undo step
    commit(ed.add_variable(Variable("extra", VariableType.INT, 5)))
    commit(ed.update_variable("extra", initial=7, unit="V"))
    commit(ed.remove_variable("extra"))

    steps = 0
    while index > 0:
        assert ed.undo()
        index -= 1
        assert ed.model == snaps[index]
        steps += 1
    assert not ed.undo() and not ed.can_undo()
    for expected in range(1, len(snaps)):
        assert ed.redo()
        assert ed.model == snaps[expected]
    assert not ed.redo() and not ed.can_redo()
    assert steps == len(snaps) - 1
    # Cleanup block untouched across every program edit and undo/redo.
    for s in snaps:
        assert s.roles[0].cleanup == model.roles[0].cleanup


def test_edit_payload_type_guards_never_corrupt_model() -> None:
    ed = ExperimentEditor(_base_model())
    assert not ed.update_step("missing", title="x")
    assert not ed.update_step("s_on", timeout_ms="bad")
    assert not ed.update_step("s_on", timeout_ms=True)
    assert not ed.update_step("loop", count="10")
    assert not ed.update_step("s_on", message="no")
    assert not ed.update_step("s_on")
    assert not ed.set_on_error("s_on", "bad")
    assert not ed.set_send_param("loop", "x", 1)
    assert not ed.set_send_param("s_on", "", 1)
    assert ed.set_send_param("s_on", "on", None)
    assert "on" not in ed.find_step("s_on").send.params_dict()  # type: ignore[union-attr]
    assert ed.set_send_param("s_on", "wl", "0.5", expression=True)
    assert ed.find_step("s_on").send.params_expr_dict() == {"wl": "0.5"}  # type: ignore[union-attr]
    assert ed.set_send_param("s_on", "wl", 540)  # replaces expression with plain param
    send = ed.find_step("s_on")
    assert isinstance(send, SendStep)
    assert send.send.params_expr_dict() == {} and send.send.params_dict()["wl"] == 540

    assert not ed.add_variable(Variable("i0", VariableType.INT, 1))
    assert not ed.add_role(Role(id="meter"))
    assert not ed.update_role("absent", title="x")
    assert not ed.remove_role("absent")
    assert not ed.set_default_on_error("bad")
    assert ed.set_default_on_error(FaultAction.STOP)
    assert ed.model.fault_policy.on_step_error is FaultAction.STOP


def test_add_move_remove_steps_and_depth_guard() -> None:
    ed = ExperimentEditor(_base_model())
    loop_child = ed.add_step(StepKind.LOG, parent_id="loop")
    assert loop_child is not None and ed.find_step(loop_child) is not None
    assert ed.reparent_step(loop_child, "cond", slot="then")
    assert ed.reparent_step(loop_child, "cond", slot="else")
    assert not ed.reparent_step(loop_child, "cond", slot="bogus")
    assert not ed.reparent_step("loop", "s_on")  # s_on is not a container
    assert ed.reparent_step(loop_child, None)  # back to root program
    root_steps = ed.model.program
    assert root_steps[-1].id == loop_child
    assert ed.remove_step(loop_child) and ed.find_step(loop_child) is None
    assert not ed.remove_step("missing")
    assert ed.move_step("cond", -1)
    assert not ed.move_step("s_on", -1)

    par = ParallelStep(
        id="par",
        timeout_ms=5000,
        branches=(
            Branch(id="b1", steps=(LogStep(id="p1", message="a"),)),
            Branch(id="b2", steps=(LogStep(id="p2", message="b"),)),
        ),
    )
    ed_p = ExperimentEditor(
        ExperimentDocument(id="p", name="p", app_version="0.1.0.0", program=(par,))
    )
    par_added = ed_p.add_step(StepKind.LOG, parent_id="par", slot="b2")
    assert par_added is not None
    assert ed_p.reparent_step(par_added, "par", slot="b1")
    assert not ed_p.reparent_step(par_added, "par", slot="missing_branch")
    assert ed_p.find_step(par_added) is not None
    assert ed_p.remove_step(par_added) and ed_p.find_step(par_added) is None

    # Build a chain up to MAX_DEPTH and verify deeper additions are refused.
    ed2 = ExperimentEditor(default_experiment())
    parent: str | None = None
    for _ in range(16):
        parent = ed2.add_step(StepKind.LOOP, parent_id=parent)
        assert parent is not None
    assert ed2.add_step(StepKind.LOG, parent_id=parent) is None
    ids = [s.id for s in ed2.model.all_steps()]
    assert len(ids) == len(set(ids))


def test_ux62_edit_modes_lock_structure_and_allow_only_params_on_pause() -> None:
    ed = ExperimentEditor(_base_model())
    modes: list[EditMode] = []
    unsub = ed.on_mode_change(modes.append)
    ed.set_edit_mode(EditMode.LOCKED)
    assert not ed.can_edit_structure() and not ed.can_edit_parameters()
    assert ed.add_step(StepKind.WAIT) is None
    assert not ed.remove_step("s_on")
    assert not ed.move_step("cond", -1)
    assert not ed.set_on_error("s_on", OnError.SKIP)
    assert not ed.set_send_param("s_on", "on", 0)
    assert not ed.update_step("s_on", title="nope")
    assert ed.history.count == 0

    ed.set_edit_mode(EditMode.PARAMS_ONLY)
    assert not ed.can_edit_structure() and ed.can_edit_parameters()
    assert ed.can_edit_parameter_of("s_on") and not ed.can_edit_parameter_of("loop")
    assert not ed.can_edit_parameter_of("nope")
    assert ed.add_step(StepKind.WAIT) is None and not ed.remove_step("s_on")
    assert ed.set_send_param("s_on", "on", 0)
    assert ed.set_send_params("s_on", {"on": 1, "power": 2})
    assert ed.update_step("s_on", timeout_ms=300)
    assert not ed.update_step("s_on", title="still locked")
    assert not ed.update_step("s_on", timeout_ms=300, command="other")
    step_found = ed.find_step("s_on")
    assert isinstance(step_found, SendStep) and step_found.send.command == "power"
    unsub()
    ed.set_edit_mode(EditMode.FREE)
    assert modes == [EditMode.LOCKED, EditMode.PARAMS_ONLY]


def test_ux64_on_error_inherit_and_program_default() -> None:
    ed = ExperimentEditor(_base_model())
    assert ed.model.program[0].on_error is OnError.INHERIT
    pol_now: FaultAction = ed.model.fault_policy.on_step_error
    assert pol_now is FaultAction.HOLD
    assert ed.set_default_on_error(FaultAction.STOP)
    pol_next: FaultAction = ed.model.fault_policy.on_step_error
    assert pol_next is FaultAction.STOP
    assert ed.set_on_error("s_on", OnError.HOLD)
    assert ed.find_step("s_on").on_error is OnError.HOLD  # type: ignore[union-attr]
    assert ed.set_on_error("s_on", OnError.INHERIT)


def test_f6_extras_merge_across_reorder_remove_add_undo_and_three_formats(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    preserved = codec.validate(_rich_tree())
    ed = ExperimentEditor(preserved_doc=preserved, codec=codec, files=files)
    assert ed.model.roles[0].cleanup is not None

    extra_ids = [s.id for s in ed.model.program]
    assert ed.remove_step("s_log")
    assert not ed.move_step("loop", 0)
    assert ed.move_step("loop", -1)
    assert [s.id for s in ed.model.program] == ["loop", "s_on", "cond"]
    assert ed.move_step("loop", 1)
    assert [s.id for s in ed.model.program] == ["s_on", "loop", "cond"]
    new_id = ed.add_step(StepKind.SEND, role_id="meter")
    assert new_id is not None
    assert ed.set_on_error("loop", OnError.SKIP)
    assert ed.set_on_error("loop", OnError.INHERIT)
    assert ed.find_step(extra_ids[0]) is not None
    assert ed.update_step(extra_ids[0], title="renamed")

    # Undo everything: extras come back identically (including cleared then restored on_error).
    while ed.undo():
        pass
    restored_tree = ed.merged_tree()
    assert restored_tree == preserved.root.tree()

    # Redo and apply structural changes again, then save in JSON, YAML and INI.
    while ed.redo():
        pass
    merged = ed.merged_tree()
    assert merged["x-root"] == preserved.root.tree()["x-root"]
    assert merged["roles"][0]["x-role"] == "keep-role"
    assert merged["roles"][0]["cleanup"]["x-clean"] == 7
    assert merged["variables"][0]["x-var"] == {"u": 1}
    by_id = {s["id"]: s for s in merged["program"]}
    assert "x-step" in by_id[extra_ids[0]] and by_id[extra_ids[0]]["send"]["x-send"] == "ext"
    assert by_id[extra_ids[1]]["x-loop"] == [True, 2]
    assert by_id[extra_ids[1]]["steps"][0]["x-inner"] == "child"
    assert "on_error" not in by_id[extra_ids[1]]  # inherit omitted from known tree

    path = tmp_path / "exp.json"
    saved = ed.save(path)
    assert saved.ok and saved.path == path and ed.path == path
    assert not ed.document.modified

    # Reopen from real file on disk in all three formats and repeat edits + undo/redo.
    for suffix, fmt in ((".json", "json"), (".yaml", "yaml"), (".ini", "ini")):
        fpath = tmp_path / f"round{suffix}"
        saved_once = ed.save(fpath)
        assert saved_once.ok, saved_once
        ed2 = ExperimentEditor.open_file(fpath, codec=codec, files=files)
        assert ed2.path == fpath
        assert ed2.merged_tree()["x-root"] == preserved.root.tree()["x-root"]
        assert ed2.set_send_param("s_on", "on", 99)
        assert ed2.undo() and ed2.redo()
        res = ed2.save()
        assert res.ok and res.path == fpath
        back = codec.decode(codec.encode(files.read(fpath), fmt), fmt)
        back_tree = back.root.tree()
        assert back_tree["x-root"] == preserved.root.tree()["x-root"]
        assert back_tree["roles"][0]["x-role"] == "keep-role"


def test_save_preflight_gate_blocks_errors_and_missing_services(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    model = _base_model()
    # Invalid program: unknown command on step and missing app version fixed by default.
    bad = ExperimentDocument(
        id="bad",
        name="bad",
        app_version="0.1.0.0",
        roles=model.roles,
        program=(SendStep(id="bad1", send=SendSpec(role="ghost", command="read")),),
    )
    ed = ExperimentEditor(bad, codec=codec, files=files)
    issues = ed.static_issues()
    assert any(i.level is Level.ERROR for i in issues)
    res = ed.save(tmp_path / "never.json")
    assert not res.ok and res.issues and not (tmp_path / "never.json").exists()
    run_issues = ed.preflight_issues(
        {"meter": "sess-1"}, {"sess-1": ProtocolPin(default_timeout_ms=1000)}
    )
    assert any(i.code == "program.error.missing_binding" for i in run_issues)

    no_services = ExperimentEditor(_base_model())
    out = no_services.save(tmp_path / "x.json")
    assert not out.ok and out.needs_services
    no_path = ExperimentEditor(_base_model(), codec=codec, files=files)
    out2 = no_path.save()
    assert not out2.ok and out2.needs_path

    # Hostile invalid scalar type in title (non-ascii is fine, overlong breaks schema maxLength).
    hostile = ExperimentDocument(
        id="bad id with spaces",
        name="n" * 600,
        app_version="0.1.0.0",
        roles=model.roles,
        program=(),
    )
    ed_h = ExperimentEditor(hostile, codec=codec, files=files)
    out3 = ed_h.save(tmp_path / "hostile.json")
    assert not out3.ok and (out3.error is not None or out3.issues)

    from protobench.domain.formats.document import FormatError
    from protobench.domain.validation import issue

    class BrokenCodec:
        def validate(self, tree: Any, *, source: str = "") -> Any:
            raise FormatError(issue("formats.value"), 1, source)

        def from_model(self, model: ExperimentDocument) -> Any:
            raise FormatError(issue("formats.value"), 1, "")

    ed_b = ExperimentEditor(_base_model(), codec=BrokenCodec(), files=files)
    failed = ed_b.save(tmp_path / "broken.json")
    assert not failed.ok and failed.error is not None and failed.error.code == "formats.value"


def test_open_file_and_preflight_without_bindings(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    model = _base_model()
    tree = model.to_tree()
    tree["app"] = {"version": "0.1.0.0"}
    path = tmp_path / "loaded.json"
    files.save(codec.validate(tree), path)
    ed = ExperimentEditor.open_file(path, codec=codec, files=files)
    assert ed.path == path and ed.disk_digest and ed.preserved_root is not None
    assert ed.model.id == model.id
    # Bindings missing for role meter -> runner preflight error reported.
    errs = ed.preflight_issues({}, {})
    assert any(i.code == "program.error.missing_binding" for i in errs)


def test_f6_cross_container_reparent_keeps_step_extras_regression() -> None:
    codec = _codec()
    tree = _rich_tree()
    preserved = codec.validate(tree)
    ed = ExperimentEditor(preserved_doc=preserved, codec=codec, files=None)
    # s_on moved into loop's child list: Node lived in root list, target container differs.
    assert ed.reparent_step("s_on", "loop", index=0)
    merged = ed.merged_tree()
    by_id: dict[str, Any] = {}

    def collect(items: list[dict[str, Any]]) -> None:
        for item in items:
            by_id[item["id"]] = item
            for key in ("steps", "then", "else"):
                if isinstance(item.get(key), list):
                    collect(item[key])

    collect(merged["program"])
    assert by_id["s_on"]["x-step"] == {"tag": "on"}
    assert by_id["s_on"]["send"]["x-send"] == "ext"
    assert "s_on" not in {s["id"] for s in merged["program"]}
    assert ed.undo()
    assert "s_on" in {s["id"] for s in ed.merged_tree()["program"]}
    assert ed.redo()
    root_after_redo = {s["id"] for s in ed.merged_tree()["program"]}
    assert "s_on" not in root_after_redo and "loop" in root_after_redo
    loop_after = next(s for s in ed.merged_tree()["program"] if s["id"] == "loop")
    moved = next(s for s in loop_after["steps"] if s["id"] == "s_on")
    assert moved["x-step"] == {"tag": "on"}
