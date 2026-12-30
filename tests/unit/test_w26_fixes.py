"""W26 review fix regression tests: editor modes/defaults and paused param updates."""

from __future__ import annotations

import importlib
from dataclasses import replace
from pathlib import Path

from protobench.application.experiment_editor import EditMode, ExperimentEditor, default_experiment
from protobench.application.programs import ProgramService
from protobench.domain.model.experiment import (
    ExperimentDocument,
    LoopStep,
    RecordStep,
    SendSpec,
    SendStep,
    Series,
    StepKind,
)
from protobench.domain.program.runner import (
    PauseCommand,
    ResumeCommand,
    RunState,
)
from protobench.domain.transport import TxStatus
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.application.program_defaults import add_w27_default_step
from protobench_ui.presentation.areas.programs import _ADD_KIND_ORDER
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer


def _codec() -> ExperimentCodec:
    return ExperimentCodec(importlib.import_module)


def _send_doc(wl: int = 500, count: int = 4, period_ms: int = 50) -> ExperimentDocument:
    codec = _codec()
    tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "pedit_unit",
        "name": "Paused params",
        "roles": [
            {
                "id": "meter",
                "protocol": {"id": "spectro_demo"},
                "response_timeout_ms": 1000,
            }
        ],
        "program": [
            {
                "id": "lp",
                "kind": "loop",
                "count": count,
                "period_ms": period_ms,
                "steps": [
                    {
                        "id": "sw",
                        "kind": "send",
                        "send": {
                            "role": "meter",
                            "command": "set_wl",
                            "params": {"wl": wl},
                            "timeout_ms": 500,
                        },
                    }
                ],
            }
        ],
    }
    return codec.validate(tree).experiment


def test_editor_undo_redo_enforces_locked_and_params_only_rule() -> None:
    ed = ExperimentEditor(default_experiment())
    s_send = ed.add_step(StepKind.SEND, role_id="meter")
    assert s_send is not None
    assert ed.set_send_param(s_send, "on", 1)
    model_with_param = ed.model

    ed.set_edit_mode(EditMode.LOCKED)
    assert not ed.can_undo() and not ed.can_redo()
    assert not ed.undo() and not ed.redo()
    assert ed.model == model_with_param

    ed.set_edit_mode(EditMode.PARAMS_ONLY)
    assert ed.can_undo()
    assert ed.undo()
    assert ed.model != model_with_param
    # Remaining history entry is structural Add step: PARAMS_ONLY refuses it cleanly.
    assert not ed.can_undo() and not ed.undo()
    assert ed.can_redo() and ed.redo()
    assert ed.model == model_with_param

    # Structural command on top in PARAMS_ONLY is never undone by editor.undo().
    ed.set_edit_mode(EditMode.FREE)
    assert ed.add_step(StepKind.WAIT, role_id="meter") is not None
    model_after_wait = ed.model
    ed.set_edit_mode(EditMode.PARAMS_ONLY)
    assert not ed.can_undo() and not ed.undo()
    assert ed.model == model_after_wait

    ed.set_edit_mode(EditMode.FREE)
    assert ed.undo() and ed.model != model_after_wait
    ed.set_edit_mode(EditMode.PARAMS_ONLY)
    assert not ed.can_redo() and not ed.redo()
    assert ed.model != model_after_wait
    ed.set_edit_mode(EditMode.LOCKED)
    assert not ed.undo() and not ed.redo()


def test_add_all_runnable_kinds_defaults_pass_preflight_and_save(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    assert {k.value for k in _ADD_KIND_ORDER} == {
        "send",
        "wait",
        "loop",
        "if",
        "set",
        "record",
        "prompt",
        "log",
        "parallel",
        "settle",
        "wait_frame",
    }
    ed = ExperimentEditor(default_experiment(), codec=codec, files=files)
    w27_kinds = {"parallel", "settle", "wait_frame"}
    for kind in _ADD_KIND_ORDER:
        if kind.value in w27_kinds:
            sid = add_w27_default_step(ed, kind, role_id="meter")
        else:
            sid = ed.add_step(kind, role_id="meter")
        assert sid is not None, kind
        errors = [i for i in ed.static_issues() if i.level is Level.ERROR]
        assert errors == [], (kind, errors)
        assert ed.preflight_issues({"meter": "s1"}) == ()
        res = ed.save(tmp_path / f"{kind.value}.json")
        assert res.ok, (kind, res.issues, res.error)


def test_record_default_series_and_undo_removes_series_atomically(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    ed = ExperimentEditor(default_experiment(), codec=codec, files=files)
    rid = ed.add_step(StepKind.RECORD, role_id="meter")
    assert rid is not None
    rec = ed.find_step(rid)
    assert (
        isinstance(rec, RecordStep)
        and rec.series
        and rec.series[0] in {s.id for s in ed.model.series}
    )
    assert "series" not in [i.code for i in ed.static_issues()]
    assert len(ed.model.series) == 1
    assert ed.undo()
    assert all(step.id != rid for step in ed.model.all_steps())
    assert not tuple(ed.model.series)

    custom = replace(default_experiment(), series=(Series(id="existing_s", expression="0"),))
    ed2 = ExperimentEditor(custom, codec=codec, files=files)
    rid2 = ed2.add_step(StepKind.RECORD)
    assert rid2 is not None
    rec2 = ed2.find_step(rid2)
    assert isinstance(rec2, RecordStep) and rec2.series == ("existing_s",)
    assert len(ed2.model.series) == 1


def test_service_update_pending_params_paused_only_atomic_and_pins_kept() -> None:
    doc = _send_doc(500)
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    handle = FakeHandle("sess1", auto_status=None, finish_on_cancel=True)
    svc = ProgramService(clock, timer)
    svc.start(doc, {"meter": "sess1"}, {"sess1": handle})
    runner = svc.runner
    assert runner is not None
    assert svc.state.value == "running" and len(handle.sent) == 1
    first_tx = handle.txs[0]
    pins_before = runner.pinned_snapshots

    # Refused while running.
    assert not svc.update_pending_params(_send_doc(777))
    svc.on_event(PauseCommand(clock.monotonic_ns()))
    assert svc.state.value == "paused"

    # Invalid candidate (syntax error + changed param) is refused atomically.
    lp_step = doc.program[0]
    assert isinstance(lp_step, LoopStep)
    s1 = lp_step.steps[0]
    assert isinstance(s1, SendStep)
    s2 = SendStep(id="sw2", send=SendSpec(role="meter", command="set_wl", params=(("wl", 500),)))
    bad_step = SendStep(
        id="sw2",
        send=replace(s2.send, params_expr=(("wl", "("),), params=()),
    )
    invalid_doc = replace(
        doc,
        program=(
            replace(
                lp_step,
                steps=(replace(s1, send=replace(s1.send, params=(("wl", 999),))), bad_step),
            ),
        ),
    )
    assert not svc.update_pending_params(invalid_doc)
    assert svc.preflight_issues
    assert svc.state.value == "paused"

    # Valid paused update to loop body applies to future iterations only, never pins.
    assert svc.update_pending_params(_send_doc(777))
    assert svc.preflight_issues == ()
    assert runner.pinned_snapshots == pins_before

    svc.on_event(ResumeCommand(clock.monotonic_ns()))
    # Complete in-flight first transaction; subsequent loop sends must carry 777.
    first_tx.finish(TxStatus.ANSWERED)
    timer.advance_to(clock.now_ns)
    for _ in range(4):
        timer.advance_to(clock.now_ns + 50_000_000)
        for tx in list(handle.txs):
            if not tx._done:
                tx.finish(TxStatus.ANSWERED)
        timer.advance_to(clock.now_ns)
    wl_params = [c.params["wl"] for c in handle.sent]
    assert wl_params[0] == 500
    assert 777 in wl_params[1:], wl_params
    assert runner.state.value in ("running", "paused", "finished")


def test_runner_update_pending_params_refuses_non_paused() -> None:
    from protobench.domain.program.runner import ProgramRunner, pin_from_snapshot

    doc = _send_doc(500)
    runner = ProgramRunner.start(
        doc, {"sess1": pin_from_snapshot(None)}, 0, bindings={"meter": "sess1"}
    )
    spec = SendSpec(role="meter", command="set_wl", params=(("wl", 777),))
    assert runner.state is RunState.RUNNING
    assert not runner.update_pending_params({"sw": spec})
