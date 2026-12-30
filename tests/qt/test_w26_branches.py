"""Branch coverage and interaction edge tests for W26 program tab widgets and models."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog, QSpinBox
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import ExperimentEditor
from protobench.domain.model.experiment import LogStep, OnError, PromptStep
from protobench.domain.program.runner import CleanupVerdict
from protobench.domain.transport import TxStatus as _TxStatus
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.program_tab.panels import BindingPanel, SessionChoice
from protobench_ui.presentation.program_tab.properties import _parse_value
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer

pytestmark = pytest.mark.qt


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    return build(app, tmp_path / "branches.ini")


def _area_with(
    qtbot: QtBot, ctx: UiContext, steps: list[dict[str, Any]]
) -> tuple[ProgramsArea, FakeTimer, FakeClock, FakeHandle]:
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "branch_prog",
        "name": "Branch program",
        "roles": [
            {
                "id": "meter",
                "protocol": {"id": "meter_proto"},
                "response_timeout_ms": 500,
                "cleanup": {
                    "deadline_ms": 3000,
                    "steps": [
                        {"id": "c1", "kind": "send", "send": {"role": "meter", "command": "off"}}
                    ],
                },
            }
        ],
        "series": [{"id": "s1", "source": {"role": "meter", "command": "read", "field": "v"}}],
        "variables": [
            {"id": "v", "type": "float", "initial": 1.5},
            {"id": "iv", "type": "int", "initial": 2},
            {"id": "bv", "type": "bool", "initial": False},
        ],
        "program": steps,
    }
    model = codec.validate(tree).experiment
    clock = FakeClock(10_000_000)
    timer = FakeTimer(clock)
    handle = FakeHandle("sess-1")
    area = ProgramsArea(
        ctx,
        editor=ExperimentEditor(model, codec=codec, files=files),
        codec=codec,
        files=files,
        handles={"sess-1": handle},
        bindings={},
        command_names=lambda _r, c: ("wl", "flag") if c else (),
        command_ids=lambda _r: ("cmd_a", "cmd_b"),
        clock=clock,
        timer=timer,
    )
    qtbot.addWidget(area)
    return area, timer, clock, handle


def test_properties_every_step_kind_and_signal_paths(qtbot: QtBot, ctx: UiContext) -> None:
    steps: list[dict[str, Any]] = [
        {
            "id": "s_send",
            "kind": "send",
            "send": {
                "role": "meter",
                "command": "cmd_a",
                "params_expr": {"wl": "v*2"},
                "timeout_ms": 100,
            },
        },
        {"id": "s_wait", "kind": "wait", "duration_ms": 100, "timeout_ms": 300},
        {"id": "s_loop", "kind": "loop", "count": 4, "period_ms": 50, "steps": []},
        {"id": "s_if", "kind": "if", "when": "v > 1", "then": []},
        {"id": "s_set", "kind": "set", "variable": "v", "value": "2"},
        {"id": "s_prompt", "kind": "prompt", "message": "hello", "mode": "info"},
        {"id": "s_log", "kind": "log", "message": "log line"},
        {"id": "s_rec", "kind": "record", "series": ["s1"]},
    ]
    area, *_ = _area_with(qtbot, ctx, steps)
    pp = area.properties_panel

    # Send with params_expr only (expr_mode True) and timeout spin edits.
    area._select_step("s_send")
    wl_edit = pp.param_edits["wl"]
    assert bool(wl_edit.property("expr_mode"))
    wl_edit.setText("v*3")
    wl_edit.editingFinished.emit()
    s0 = area.editor.find_step("s_send")
    assert s0.send.params_expr_dict()["wl"] == "v*3"  # type: ignore[union-attr]

    cmd_combo = pp.widgets["command"]
    assert isinstance(cmd_combo, QComboBox)
    cmd_combo.setCurrentText("cmd_b")
    pp._commit_command("cmd_b")
    assert area.editor.find_step("s_send").send.command == "cmd_b"  # type: ignore[union-attr]
    pp._on_command_activated(0)

    pp._on_role_index(0)

    timeout_spin = pp.widgets["timeout_ms"]
    assert isinstance(timeout_spin, QSpinBox)
    timeout_spin.setValue(450)
    timeout_spin.editingFinished.emit()
    assert area.editor.find_step("s_send").send.timeout_ms == 450  # type: ignore[union-attr]
    timeout_spin.setValue(0)
    timeout_spin.editingFinished.emit()
    assert area.editor.find_step("s_send").send.timeout_ms is None  # type: ignore[union-attr]

    # Command with zero parameters renders translated empty-params hint.
    area.editor.set_send_param("s_send", "wl", None, expression=True)
    area.editor.set_send_param("s_send", "flag", None)
    # Override command_names to empty by rebuilding panel with no names:
    pp.bind(area.editor, lambda: None, command_names=lambda _r, _c: ())
    area._select_step("s_send")
    assert_translated_labels_only(area)

    # Wait step duration & timeout.
    area._select_step("s_wait")
    d_spin = pp.widgets["duration_ms"]
    d_spin.setValue(222)
    pp._commit_int("duration_ms", d_spin)
    assert area.editor.find_step("s_wait").duration_ms == 222  # type: ignore[union-attr]
    pp._commit_timeout(120)

    # Loop count & period.
    area._select_step("s_loop")
    c_spin = pp.widgets["count"]
    p_spin = pp.widgets["period_ms"]
    c_spin.setValue(9)
    pp._commit_int("count", c_spin)
    p_spin.setValue(75)
    pp._commit_period(75)
    pp._commit_period(None)
    assert area.editor.find_step("s_loop").count == 9  # type: ignore[union-attr]

    # If when, Set variable/value, Prompt message, Log message, checkbox enabled.
    area._select_step("s_if")
    w_edit = pp.widgets["when"]
    w_edit.setText("v > 2")
    w_edit.editingFinished.emit()
    assert area.editor.find_step("s_if").when == "v > 2"  # type: ignore[union-attr]

    area._select_step("s_set")
    var_edit, val_edit = pp.widgets["variable"], pp.widgets["value"]
    var_edit.setText("iv")
    var_edit.editingFinished.emit()
    val_edit.setText("5")
    val_edit.editingFinished.emit()

    for sid, field in (("s_prompt", "message"), ("s_log", "message")):
        area._select_step(sid)
        edit = pp.widgets[field]
        edit.setText("changed")
        edit.editingFinished.emit()
        found_step = area.editor.find_step(sid)
        assert isinstance(found_step, (PromptStep, LogStep)) and found_step.message == "changed"

    area._select_step("s_log")
    cb = pp.widgets["enabled"]
    cb.setChecked(False)
    assert area.editor.find_step("s_log").enabled is False  # type: ignore[union-attr]

    # Unapplicable/no-editor guards.
    pp._commit_text("title", "x")  # valid title commit
    pp.show_step(None)
    pp._commit_text("title", "ignored")
    pp._commit_enabled(True)
    pp._commit_on_error()
    pp._commit_role()
    pp._commit_timeout(1)
    pp._commit_period(5)
    pp._program_policy_changed(-1)
    pp.program_on_error.setCurrentIndex(0)
    pp._program_policy_changed(0)


def assert_translated_labels_only(area: ProgramsArea) -> None:

    assert area._ctx.translator.missing == frozenset()


def test_parse_value_and_prompt_input_coercion_matrix(qtbot: QtBot, ctx: UiContext) -> None:
    assert _parse_value("True", True) is True
    assert _parse_value("False", True) is False
    assert _parse_value("true", None) is True
    assert _parse_value("2.5", 1.0) == 2.5
    assert _parse_value("abc", 1.0) == "abc"
    assert _parse_value("7", 1) == 7
    assert _parse_value("abc", 1) == "abc"
    assert _parse_value("3.25", None) == 3.25
    assert _parse_value("plain", None) == "plain"
    assert _parse_value("bad", 1.5) == "bad"

    area, *_ = _area_with(qtbot, ctx, [{"id": "s0", "kind": "log", "message": "x"}])
    assert area._coerce_prompt_input("iv", "42") == 42
    assert area._coerce_prompt_input("iv", "bad") == "bad"
    assert area._coerce_prompt_input("v", "2.75") == 2.75
    assert area._coerce_prompt_input("v", "bad") == "bad"
    assert area._coerce_prompt_input("bv", "true") is True
    assert area._coerce_prompt_input("bv", "0") is False
    assert area._coerce_prompt_input("bv", "other") == "other"
    assert area._coerce_prompt_input("missing", "raw") == "raw"


def test_step_model_setdata_roles_flags_and_progress(qtbot: QtBot, ctx: UiContext) -> None:
    area, *_ = _area_with(
        qtbot,
        ctx,
        [
            {"id": "s0", "kind": "send", "send": {"role": "meter", "command": "c"}},
            {
                "id": "lp",
                "kind": "loop",
                "count": 5,
                "period_ms": 10,
                "steps": [{"id": "ch", "kind": "log", "message": "m"}],
            },
        ],
    )
    m = area.steps_model
    m.retranslate(
        ctx.t,
        "stop",
        [ctx.t(f"programs.column.{c}") for c in ("number", "step", "what", "on_error", "progress")],
    )
    idx = m.index_of_step("s0", 3)
    assert m.setData(idx, "retry", Qt.ItemDataRole.EditRole)
    idx = m.index_of_step("s0", 3)
    assert m.data(idx) == ctx.t("programs.onerror.retry")

    assert m.setData(idx, list(OnError).index(OnError.SKIP), Qt.ItemDataRole.EditRole)
    idx = m.index_of_step("s0", 3)
    assert m.setData(idx, "not-an-error") is False
    assert m.setData(m.index(0, 0), "retry", Qt.ItemDataRole.DisplayRole) is False

    # Invalid index checks and column guard in parent/index.
    inv = QModelIndex()
    assert m.data(inv) is None and m.flags(inv) == Qt.ItemFlag.NoItemFlags
    assert m.node_at(inv) is None and m.step_id_at(inv) == ""
    assert m.index(99, 0).isValid() is False and m.index(0, 99).isValid() is False
    assert m.rowCount(inv) >= 1 and m.columnCount(inv) == 5
    assert m.headerData(0, Qt.Orientation.Vertical) == 1
    assert m.headerData(99, Qt.Orientation.Horizontal) == 100
    assert m.headerData(0, Qt.Orientation.Horizontal) == ctx.t("programs.column.number")
    assert m.index_of_step("nonexistent").isValid() is False

    # Current step progress & font/background and loop progress column.
    m.set_run_progress("lp", frozenset({"s0"}), {"lp": (2, 5)})
    lp_idx = m.index_of_step("lp", 4)
    assert m.data(lp_idx, Qt.ItemDataRole.FontRole) is not None
    assert m.data(lp_idx, Qt.ItemDataRole.BackgroundRole) is not None
    assert m.data(lp_idx, Qt.ItemDataRole.ToolTipRole)
    m.set_run_progress("ch", frozenset({"lp"}), {"lp": (2, 5)})
    assert m.data(m.index_of_step("lp", 4)) == ctx.t("programs.progress.done")
    m.set_run_progress("other", frozenset(), {"lp": (2, 5)})
    assert m.data(m.index_of_step("lp", 4)) == ctx.t("programs.progress.iter", done=2, count=5)
    m.set_run_progress("c1", frozenset(), {}, cleanup_active=True)
    cleanup_child = m.index_of_step("c1", 4)
    assert m.data(cleanup_child) == ctx.t("programs.progress.cleanup")
    m.set_step_issues({"s0": "Problem on step"})
    assert "Problem on step" in str(m.data(m.index_of_step("s0", 0), Qt.ItemDataRole.ToolTipRole))

    # Fixed cleanup group row data roles and flags.
    top = m.rowCount() - 1
    grp0 = m.index(top, 0)
    grp1 = m.index(top, 1)
    assert m.data(grp0, Qt.ItemDataRole.ToolTipRole) == ctx.t("programs.cleanup.fixed_note")
    assert m.data(grp1, Qt.ItemDataRole.UserRole) is None
    assert m.data(grp1, Qt.ItemDataRole.UserRole + 1) == ""
    assert m.data(grp1, Qt.ItemDataRole.UserRole + 2) is True
    assert not (m.flags(grp1) & Qt.ItemFlag.ItemIsEditable)


def test_binding_hold_cleanup_panel_branches(qtbot: QtBot, ctx: UiContext) -> None:
    calls: list[tuple[str, str]] = []
    bp = BindingPanel(lambda r, s: calls.append((r, s)))
    qtbot.addWidget(bp)
    bp.retranslate(ctx.t)
    doc = _area_with(qtbot, ctx, [])[0].editor.model
    choices = [SessionChoice("s1", "Session 1", protocol_id="other_proto", channel="CH")]
    bp.set_state(doc, bindings={}, choices=choices, role_states={}, locked=False)
    combo = bp.combo_for_role("meter")
    assert combo is not None and not combo.isEnabled()  # protocol mismatch -> no compatible choices
    # Without protocol filter on role:
    doc2 = type(doc).from_tree(
        {
            **doc.to_tree(),
            "app": {"version": "0.1.0.0"},
            "roles": [{"id": "meter", "protocol": {"id": "meter_proto"}}],
            "program": [],
        }
    )
    choices2 = [SessionChoice("s1", "S1", protocol_id="meter_proto", channel="CH1")]
    bp.set_state(
        doc2,
        bindings={"meter": "s1"},
        choices=choices2,
        role_states={"meter": "ready"},
        locked=False,
    )
    combo2 = bp.combo_for_role("meter")
    assert combo2 is not None and combo2.isEnabled()
    combo2.setCurrentIndex(0)  # unbound selection
    assert calls[-1] == ("meter", "")
    bp.set_state(
        doc2, bindings={"meter": "gone_session"}, choices=choices2, role_states={}, locked=True
    )
    combo2_after = bp.combo_for_role("meter")
    assert combo2_after is not None and not combo2_after.isEnabled()
    bp.update_states({"meter": "busy"}, locked=False)

    area, *_ = _area_with(
        qtbot, ctx, [{"id": "s0", "kind": "send", "send": {"role": "meter", "command": "c"}}]
    )
    hp = area.hold_panel
    hp.update_hold("meter", "s0", "cause", None)
    assert hp.timeout_label.text() == ""
    hp.retranslate(ctx.t)
    assert hp.context_label.text()

    cp = area.cleanup_panel
    cp.show_verdicts({"meter": CleanupVerdict.DONE})
    assert ctx.t("programs.cleanup.summary_ok") in cp.body_label.text()
    ctx.translator.set_language("ru")
    cp.retranslate(ctx.t)
    assert ctx.t("programs.cleanup.summary_ok") in cp.body_label.text()
    ctx.translator.set_language("en")
    cp.retranslate(ctx.t)


def test_programs_area_extra_paths_and_dialog_cancellation(
    qtbot: QtBot, ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    area, timer, clock, handle = _area_with(
        qtbot, ctx, [{"id": "s0", "kind": "send", "send": {"role": "meter", "command": "c"}}]
    )
    # Empty area empty_add button adds a SEND step via real click.
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    empty_model = codec.validate(
        {
            "format": "protobench.experiment",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "id": "empty_e",
            "name": "Empty",
            "roles": [{"id": "meter", "protocol": {"id": "meter_proto"}}],
            "program": [],
        }
    ).experiment
    empty_area = ProgramsArea(
        ctx,
        editor=ExperimentEditor(empty_model, codec=codec, files=files),
        codec=codec,
        files=files,
    )
    qtbot.addWidget(empty_area)
    empty_area.show()
    assert empty_area.empty_add.isVisible() and not empty_area.buttons["run"].isEnabled()
    empty_area.empty_add.click()
    assert len(empty_area.editor.model.program) == 1
    assert empty_area.buttons["run"].isEnabled()

    # Save dialog cancelled -> needs_path and no file.
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", "")))
    res = area.save_to_path()
    assert not res.ok and res.needs_path
    assert not area.save_as_dialog()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))
    assert not area.open_dialog()

    # Binding rebind while running refused and tab_suffix dry-run marker.
    assert area.rebind_role("meter", "sess-1")
    area.set_session_choices((SessionChoice("sess-1", "Session One", "p", "ch"),))
    area.set_dry_run_handles({"sess-1": handle}, {"meter": "sess-1"})
    area.dry_run.setChecked(True)
    assert area.start_run() and area.controller.state.value == "running"
    assert not area.rebind_role("meter", "other-sess")
    assert ctx.t("programs.tab.dry_suffix") in area.tab_suffix()
    area.emergency_button.click()
    for tx in handle.txs:
        tx.finish(_TxStatus.CANCELLED)
    timer.advance_to(clock.now_ns + 10_000_000_000)
    area.shutdown()
    area.shutdown()  # idempotent second call
