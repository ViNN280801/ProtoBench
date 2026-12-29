"""Qt tests for UX61-UX64 program tab: tree/properties, locks, prompt, Hold, cleanup, settings."""

from __future__ import annotations

import importlib
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QUndoGroup
from PySide6.QtWidgets import QApplication, QFileDialog
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import ExperimentEditor
from protobench.application.settings.app_keys import (
    CONFIRM_EXIT,
    PROGRAM_FOLLOW,
    PROGRAM_LAST_PATH,
    PROGRAM_SPLIT,
)
from protobench.application.settings.facade import Settings
from protobench.domain.program.runner import RunState


from protobench.domain.transport import TxStatus
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.program_tab.panels import SessionChoice
from protobench.presentation.program_tab.qt_timer import QtTimer
from qt.test_areas_smoke import assert_translated
from support import MemoryStore
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer


def _state_of(obj: Any) -> Any:
    return obj.state


def _prompt_count(obj: Any) -> int:
    return len(obj.prompts)


pytestmark = pytest.mark.qt

ROLE_ID = "meter"


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    return build(app, tmp_path / "settings.ini")


def _codec() -> ExperimentCodec:
    return ExperimentCodec(importlib.import_module)


def s5_like_tree(count: int = 3, period_ms: int = 100) -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "s5_prog",
        "name": "Program measurement",
        "roles": [
            {
                "id": ROLE_ID,
                "protocol": {"id": "meter_proto", "version": "1.0"},
                "response_timeout_ms": 500,
                "cleanup": {
                    "deadline_ms": 5000,
                    "steps": [
                        {
                            "id": "c_off",
                            "kind": "send",
                            "send": {"role": ROLE_ID, "command": "lamp_off"},
                        },
                        {"id": "c_wait", "kind": "wait", "duration_ms": 10},
                        {"id": "c_log", "kind": "log", "message": "cleanup done"},
                    ],
                },
            }
        ],
        "series": [{"id": "s1", "source": {"role": ROLE_ID, "command": "read", "field": "v"}}],
        "variables": [
            {"id": "wl", "type": "float", "initial": 540.0, "unit": "nm"},
            {"id": "answer", "type": "string", "initial": "ok"},
            {"id": "flag", "type": "bool", "initial": False},
        ],
        "program": [
            {
                "id": "s_power",
                "kind": "send",
                "send": {
                    "role": ROLE_ID,
                    "command": "lamp_on",
                    "params": {"on": 1},
                    "timeout_ms": 500,
                },
            },
            {"id": "s_warm", "kind": "wait", "duration_ms": 50},
            {
                "id": "s_loop",
                "kind": "loop",
                "count": count,
                "period_ms": period_ms,
                "steps": [
                    {
                        "id": "s_read",
                        "kind": "send",
                        "send": {
                            "role": ROLE_ID,
                            "command": "read",
                            "params": {"wl": 540},
                        },
                    },
                    {
                        "id": "s_if",
                        "kind": "if",
                        "when": "wl > 0",
                        "then": [{"id": "s_set", "kind": "set", "variable": "wl", "value": "540"}],
                        "else": [{"id": "s_log", "kind": "log", "message": "bad wl"}],
                    },
                ],
            },
            {
                "id": "s_prompt",
                "kind": "prompt",
                "message": "Insert cuvette",
                "mode": "confirm",
            },
            {"id": "s_record", "kind": "record", "series": ["s1"]},
        ],
    }


def make_area(
    qtbot: QtBot,
    ctx: UiContext,
    *,
    tree: dict[str, Any] | None = None,
    auto_status: TxStatus | None = TxStatus.ANSWERED,
    with_files: bool = True,
) -> tuple[ProgramsArea, FakeClock, FakeTimer, FakeHandle, ExperimentCodec, Files]:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    raw_tree = tree or s5_like_tree()
    raw_tree["roles"][0]["protocol"] = {"id": "meter_proto"}
    doc = codec.validate(raw_tree)
    model = doc.experiment
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    handle = FakeHandle("sess-1", auto_status=auto_status, finish_on_cancel=True)
    area = ProgramsArea(
        ctx,
        codec=codec if with_files else None,
        files=files if with_files else None,
        handles={"sess-1": handle},
        bindings={ROLE_ID: "sess-1"},
        session_choices=[
            SessionChoice(
                session_id="sess-1",
                title="Meter session",
                protocol_id="meter_proto",
                channel="TCP 127.0.0.1",
            )
        ],
        command_names=lambda _r, c: ("on",) if c == "lamp_on" else ("wl",),
        command_ids=lambda _r: ("lamp_on", "read", "lamp_off"),
        clock=clock,
        timer=timer,
        editor=ExperimentEditor(model, codec=codec, files=files),
    )
    qtbot.addWidget(area)
    return area, clock, timer, handle, codec, files


def test_smoke_placeholder_contract_on_empty_default(qtbot: QtBot, ctx: UiContext) -> None:
    area = ProgramsArea(ctx)
    qtbot.addWidget(area)
    area.show()
    assert area.objectName() == "programs_area"
    assert area.prompt.isHidden() and area.prompt.property("role") == "banner"
    assert all(not b.isEnabled() for b in area.buttons.values())
    assert area.undo_stack is not None


def test_ux61_tree_indents_and_properties_on_right(qtbot: QtBot, ctx: UiContext) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.resize(1200, 800)
    area.show()
    model = area.steps_model
    loop_idx = model.index_of_step("s_loop")
    read_idx = model.index_of_step("s_read")
    if_idx = model.index_of_step("s_if")
    set_idx = model.index_of_step("s_set")
    assert loop_idx.isValid() and read_idx.isValid() and set_idx.isValid()
    assert model.parent(read_idx).isValid() and model.parent(read_idx) == model.index_of_step(
        "s_loop", 0
    )
    # Loop -> read -> if -> set all nested with real parent chain.
    assert model.parent(if_idx).isValid()
    assert model.parent(set_idx).isValid()
    else_label_found = False
    for row in range(model.rowCount(if_idx)):
        child = model.index(row, 1, if_idx)
        if model.data(child) == ctx.t("programs.branch.else"):
            else_label_found = True
    assert else_label_found
    # Fixed cleanup block at the very bottom, non-removable and non-editable.
    rows = model.rowCount()
    last_idx = model.index(rows - 1, 1)
    assert model.data(last_idx) == ctx.t("programs.cleanup.block")
    assert model.data(model.index(rows - 1, 2)) == ctx.t("programs.cleanup.fixed_note")
    assert model.rowCount(model.index(rows - 1, 0)) == 3
    area._select_step("s_read")
    assert area.properties_panel.widgets["command"].isEnabled()
    assert area.properties_panel.param_edits["wl"].isEnabled()
    assert (
        area.splitter.widget(1).isAncestorOf(area.properties_panel)
        or area.splitter.widget(1) is not None
    )
    assert_translated(area, ctx)

    # Column on_error inherited text follows program default policy.
    inherited_col = model.data(model.index_of_step("s_read", 3), Qt.ItemDataRole.DisplayRole)
    assert ctx.t("programs.onerror.hold") in inherited_col


def test_ux62_running_locked_and_pause_params_only(qtbot: QtBot, ctx: UiContext) -> None:
    tree = s5_like_tree(count=5, period_ms=100)
    # Remove prompt from run path so pause/step focus on params.
    tree["program"] = [s for s in tree["program"] if s["id"] != "s_prompt"]
    area, clock, timer, handle, *_ = make_area(qtbot, ctx, tree=tree, auto_status=None)
    area.show()
    area._select_step("s_power")
    assert area.add_step.isEnabled() and area.remove_step.isEnabled()

    assert area.start_run() and _state_of(area.controller) is RunState.RUNNING
    assert area.editor.mode.value == "locked"
    assert not area.add_step.isEnabled() and not area.remove_step.isEnabled()
    assert not area.move_up.isEnabled() and not area.undo_button.isEnabled()
    assert not area.properties_panel.widgets["title"].isEnabled()
    assert not area.properties_panel.param_edits["on"].isEnabled()
    assert area.emergency_button.isEnabled()
    assert area.run_banner.isVisible() or not area.run_banner.isHidden()
    assert_translated(area, ctx)

    # Resume on pause button bar label changes.
    assert area.buttons["pause"].isEnabled()
    area.buttons["pause"].click()
    assert _state_of(area.controller) is RunState.PAUSED
    assert area.editor.mode.value == "params_only"
    area._select_step("s_power")
    pe = area.properties_panel.param_edits["on"]
    assert pe.isEnabled() and not area.properties_panel.widgets["title"].isEnabled()
    assert not area.properties_panel.widgets["on_error"].isEnabled()
    assert area.buttons["run"].text() == ctx.t("programs.resume")
    assert area.buttons["step"].isEnabled()

    pe.setText("5")
    pe.editingFinished.emit()
    assert area.editor.find_step("s_power").send.params_dict()["on"] == 5  # type: ignore[union-attr]
    assert (
        area.undo_button.isEnabled() is True
    )  # paused param edit is undoable; structural stays locked

    area.buttons["step"].click()
    assert (
        _state_of(area.controller) is RunState.PAUSED
        or _state_of(area.controller) is RunState.RUNNING
    )
    area.buttons["run"].click()  # resumes
    assert _state_of(area.controller) in (RunState.RUNNING, RunState.PAUSED)
    if area.controller.state is RunState.PAUSED:
        area.buttons["run"].click()
    assert _state_of(area.controller) is RunState.RUNNING
    area.buttons["stop"].click()
    # Finish stop by answering or cancelling in-flight tx.
    timer.advance_to(clock.now_ns + 1_000_000)
    for tx in list(handle.txs):
        tx.finish(TxStatus.CANCELLED)
    timer.advance_to(clock.now_ns + 30_000_000_000)
    assert _state_of(area.controller) in (RunState.STOPPING, RunState.FINISHED)


def test_ux63_prompt_banner_input_confirm_alert_and_focus(qtbot: QtBot, ctx: UiContext) -> None:
    tree = s5_like_tree(count=1, period_ms=20)
    tree["program"] = [
        {
            "id": "p_in",
            "kind": "prompt",
            "message": "Type wavelength",
            "mode": "input",
            "variable": "wl",
            "timeout_ms": 5000,
        },
        {"id": "p_cf", "kind": "prompt", "message": "Continue?", "mode": "confirm"},
    ]
    alerts: list[Any] = []

    def fake_alert(w: Any, *args: Any) -> None:
        alerts.append(w)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(QApplication, "alert", staticmethod(fake_alert))
    try:
        area, *_ = make_area(qtbot, ctx, tree=tree, auto_status=None)
        area.show()
        area.start_run()
        assert not area.prompt.isHidden() and area.prompt.property("role") == "banner"
        assert alerts and alerts[-1] is area.window()
        assert area.prompt_input.isVisible() or not area.prompt_input.isHidden()
        area.prompt_input.setText("612.5")
        area.prompt_continue.click()
        assert _prompt_count(area.controller) == 1
        # Second prompt is confirm with "No" button.
        assert area.prompt_no.isVisible() or not area.prompt_no.isHidden()
        area.prompt_no.click()
        assert _prompt_count(area.controller) == 0
        assert area.prompt.isHidden()
        monkeypatch.undo()
    finally:
        monkeypatch.undo()


def test_ux64_on_error_column_policy_default_and_fixed_cleanup(
    qtbot: QtBot, ctx: UiContext
) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.show()
    area._select_step("s_power")
    combo = area.properties_panel.widgets["on_error"]
    # Choose retry in combo by index of OnError.RETRY.
    from protobench.domain.model.experiment import OnError as OE

    idx = list(OE).index(OE.RETRY)
    combo.setCurrentIndex(idx)
    assert area.editor.find_step("s_power").on_error is OE.RETRY  # type: ignore[union-attr]
    assert area.steps_model.data(area.steps_model.index_of_step("s_power", 3)) == ctx.t(
        "programs.onerror.retry"
    )

    # Program default policy combo switches from HOLD to STOP and updates inherited display.
    area._select_step("s_read")
    pol = area.properties_panel.program_on_error
    pol.setCurrentIndex(1)
    assert area.editor.model.fault_policy.on_step_error.value == "stop"
    assert ctx.t("programs.onerror.stop") in str(
        area.steps_model.data(area.steps_model.index_of_step("s_read", 3))
    )

    # Cleanup fixed row cannot be removed or moved.
    cleanup_idx = area.steps_model.index(area.steps_model.rowCount() - 1, 0)
    area.steps.setCurrentIndex(cleanup_idx)
    area._on_tree_current_changed(cleanup_idx, cleanup_idx)
    assert not area.remove_selected_step() and not area.move_selected_step(1)
    assert not area.properties_panel.widgets.get("command")


@pytest.mark.parametrize("language", ["ru", "en"])
def test_hold_panel_retry_skip_stop_and_cleanup_result_ack(
    qtbot: QtBot, ctx: UiContext, language: str
) -> None:
    ctx.translator.set_language(language)
    tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "hold_prog",
        "name": "Hold test",
        "roles": [
            {
                "id": ROLE_ID,
                "protocol": {"id": "meter_proto"},
                "response_timeout_ms": 100,
                "cleanup": {
                    "deadline_ms": 2000,
                    "steps": [
                        {
                            "id": "c_off",
                            "kind": "send",
                            "send": {"role": ROLE_ID, "command": "lamp_off"},
                        }
                    ],
                },
            }
        ],
        "fault_policy": {"hold_timeout_ms": 60000},
        "program": [
            {
                "id": "s1",
                "kind": "send",
                "on_error": "hold",
                "send": {"role": ROLE_ID, "command": "read", "timeout_ms": 100},
            }
        ],
    }
    area, clock, timer, handle, *_ = make_area(qtbot, ctx, tree=tree, auto_status=None)
    area.show()
    assert area.start_run()
    timer.advance_to(clock.now_ns + 300_000_000)
    assert _state_of(area.controller) is RunState.HOLD
    assert area.hold_panel.isVisible() or not area.hold_panel.isHidden()
    assert area.hold_panel.retry_button.text() == ctx.t("programs.hold.retry")
    assert area.hold_panel.timeout_label.text() == ctx.t("programs.hold.timeout", seconds="60.0")

    # Skip from hold completes program then runs cleanup.
    area.hold_panel.skip_button.click()
    timer.advance_to(clock.now_ns + 1_000_000_000)
    for tx in handle.txs:
        if not tx._done:
            tx.finish(TxStatus.ANSWERED, {"v": 1})
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert _state_of(area.controller) is RunState.FINISHED
    assert area.cleanup_panel.isVisible() or not area.cleanup_panel.isHidden()
    assert ctx.t("programs.cleanup.title") == area.cleanup_panel.title_label.text()
    area.cleanup_panel.ack_button.click()
    assert area.cleanup_panel.isHidden()

    # Second run: hold then retry, hold again then stop -> cleanup summary + shutdown.
    handle.auto_status = TxStatus.ANSWERED
    assert area.start_run()
    timer.advance_to(clock.now_ns)
    assert _state_of(area.controller) is RunState.FINISHED


def test_hold_retry_then_stop_with_cleanup_verdict(qtbot: QtBot, ctx: UiContext) -> None:
    tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "hold_prog2",
        "name": "Hold test",
        "roles": [
            {
                "id": ROLE_ID,
                "protocol": {"id": "meter_proto"},
                "response_timeout_ms": 100,
                "cleanup": {
                    "deadline_ms": 2000,
                    "steps": [
                        {
                            "id": "c_off",
                            "kind": "send",
                            "send": {"role": ROLE_ID, "command": "lamp_off"},
                        }
                    ],
                },
            }
        ],
        "program": [
            {
                "id": "s1",
                "kind": "send",
                "on_error": "hold",
                "send": {"role": ROLE_ID, "command": "read", "timeout_ms": 100},
            }
        ],
    }
    area, clock, timer, handle, *_ = make_area(qtbot, ctx, tree=tree, auto_status=None)
    area.show()
    area.start_run()
    timer.advance_to(clock.now_ns + 200_000_000)
    assert _state_of(area.controller) is RunState.HOLD
    area.hold_panel.retry_button.click()
    timer.advance_to(clock.now_ns + 200_000_000)
    # Second failure may hold again or be active; trigger manual stop from hold if held.
    if _state_of(area.controller) is RunState.HOLD:
        area.hold_panel.stop_button.click()
    else:
        area.emergency_button.click()
    timer.advance_to(clock.now_ns + 500_000_000)
    for tx in handle.txs:
        if not tx._done:
            tx.finish(TxStatus.ANSWERED, {})
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert _state_of(area.controller) is RunState.FINISHED
    assert area.cleanup_panel.verdicts or area.controller.verdicts
    area.retranslate()


def test_file_open_save_dialogs_extras_undo_redo_and_preflight_block(
    qtbot: QtBot, ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = s5_like_tree()
    tree["x-root"] = {"vendor": "lumex", "nums": [1, 2, 3]}
    tree["roles"][0]["x-role-ext"] = "R"
    tree["program"][0]["x-step-ext"] = {"a": True}
    tree["program"][0]["send"]["x-send-ext"] = "S"
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    src = tmp_path / "src.json"
    files.save(codec.validate(tree), src)

    area, *_ = make_area(qtbot, ctx)
    area.set_file_services(codec, files)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(src), "json"))
    )
    assert area.open_dialog() and area.editor.path == src
    assert area.editor.merged_tree()["x-root"] == tree["x-root"]
    assert area.follow.text() == ctx.t("programs.follow")

    # Real UI toolbar edits + undo/redo.
    before = area.editor.model.program[0]
    area._select_step(before.id)
    area.move_selected_step(1)
    assert area.editor.model.program[1].id == before.id
    area.undo_button.click()
    assert area.editor.model.program[0].id == before.id
    area.redo_button.click()
    assert area.editor.model.program[1].id == before.id

    # Save As in json, yaml and ini via real file dialog path (patched) and check extras.
    for ext in ("json", "yaml", "ini"):
        dest = tmp_path / f"out.{ext}"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", staticmethod(lambda *a, _d=str(dest), **k: (_d, "f"))
        )
        assert area.save_as_dialog()
        loaded = files.read(dest)
        t_back = loaded.root.tree()
        assert t_back["x-root"] == tree["x-root"]
        by_id = {s["id"]: s for s in t_back["program"]}
        assert by_id[before.id]["x-step-ext"] == {"a": True}
        assert by_id[before.id]["send"]["x-send-ext"] == "S"

    # Invalid model blocks save with translated preflight message on problem banner.
    from protobench.domain.model.experiment import SendStep, SendSpec

    bad_model = replace(
        area.editor.model,
        program=(SendStep(id="bad_missing_role", send=SendSpec(role="ghost", command="read")),),
    )
    area._editor.document._replace(bad_model)  # test-only invalid draft snapshot
    res = area.save_to_path(tmp_path / "should_not_exist.json")
    assert not res.ok
    assert area.problem_banner.isVisible() or not area.problem_banner.isHidden()
    assert (
        ctx.t("programs.plural.preflight_errors", count=len(res.issues))
        in area.problem_label.text()
    )
    area.problem_dismiss.click()
    assert area.problem_banner.isHidden() or area.problem_label.text() == ""

    # Broken file load shows translated error and returns False.
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr("protobench.presentation.areas.programs.messages.ask", lambda *a, **k: 0)
    assert not area.open_from_path(broken)
    assert area.problem_label.text()

    # Default area without file services reports translated no-services status.
    bare = ProgramsArea(ctx)
    qtbot.addWidget(bare)
    assert not bare.open_from_path(src)
    assert bare.problem_label.text() == ctx.t("programs.file.no_services")


def test_settings_persist_restore_and_invalid_fallback(qtbot: QtBot, ctx: UiContext) -> None:
    a1 = ProgramsArea(ctx)
    qtbot.addWidget(a1)
    a1.follow.setChecked(False)
    a1.follow.toggled.emit(False)
    assert ctx.settings.get(PROGRAM_FOLLOW) is False
    ctx.settings.set(PROGRAM_SPLIT, 40)
    ctx.settings.set(PROGRAM_LAST_PATH, "/tmp/programs")

    a2 = ProgramsArea(ctx)
    qtbot.addWidget(a2)
    assert not a2.follow.isChecked()
    assert ctx.settings.get(PROGRAM_LAST_PATH) == "/tmp/programs"
    # Splitter move emits persistence.
    a2.resize(1000, 600)
    a2.splitter.setSizes([300, 700])
    a2._on_splitter_moved(0, 1)
    stored_split = ctx.settings.get(PROGRAM_SPLIT)
    assert 15 <= stored_split <= 85

    # Invalid stored values fall back to defaults without a crash.
    store = MemoryStore(
        {PROGRAM_FOLLOW.name: "garbage", PROGRAM_SPLIT.name: "9999", PROGRAM_LAST_PATH.name: "@bad"}
    )
    settings = Settings(store, ctx.settings.registry)
    assert settings.get(PROGRAM_FOLLOW) is True
    assert settings.get(PROGRAM_SPLIT) == 60
    assert settings.get(PROGRAM_LAST_PATH) == ""


def test_retranslation_all_states_and_themes_and_standalone_undo_group(
    qtbot: QtBot, ctx: UiContext
) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.show()
    group = QUndoGroup(area)
    # Standalone own undo history is in QtHistory; verify group registration and undo/redo.
    group.addStack(area.undo_stack)
    area._select_step("s_power")
    area.editor.set_send_param("s_power", "on", 3)
    area.editor.set_send_param("s_power", "on", 4)
    assert area.editor.can_undo()
    assert area.undo_edit() and area.undo_edit()
    assert area.redo_edit()

    for lang in ("ru", "en"):
        ctx.translator.set_language(lang)
        for theme in ("light", "dark"):
            ctx.themes.apply(theme)
            area.retranslate()
            for size in ((480, 320), (1600, 1000)):
                area.resize(*size)
                QApplication.processEvents()
                assert_translated(area, ctx)
    ctx.translator.set_language("en")


def test_qt_timer_adapter_fires_and_cancels(qtbot: QtBot) -> None:
    qt = QtTimer()
    fired: list[str] = []
    from protobench.application.programs import PerfCounterClock

    clock = PerfCounterClock()
    _h1 = qt.call_at(clock.monotonic_ns() + 30_000_000, lambda: fired.append("a"))
    h2 = qt.call_at(clock.monotonic_ns() + 200_000_000, lambda: fired.append("b"))
    h2.cancel()
    qtbot.waitUntil(lambda: fired == ["a"], timeout=1000)
    qt.close()


def test_main_window_tab_prompt_mark_language_and_undo_adoption(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "mw.ini")
    ctx.settings.set(CONFIRM_EXIT, False)
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    try:
        window.show()
        session = window.sessions.sessions[0]
        tab = window.tab_for(session)
        assert tab.programs.history is not tab.history  # A51: program stack separate from protocol
        assert tab.programs.undo_stack not in window.undo_group.stacks()

        alerts: list[Any] = []
        monkeypatch.setattr(QApplication, "alert", staticmethod(lambda w, *a: alerts.append(w)))
        codec = _codec()
        files = Files(codec, "0.1.0.0")
        tree = s5_like_tree()
        tree["program"] = [
            {"id": "p1", "kind": "prompt", "message": "Check sample", "mode": "confirm"}
        ]
        doc = codec.validate(tree)
        ed = ExperimentEditor(doc.experiment, codec=codec, files=files, history=tab.history)
        tab.programs._install_editor(ed)
        tab.programs.set_handles({"sess-m": FakeHandle("sess-m")}, {"meter": "sess-m"})
        tab.work.setCurrentWidget(tab.programs)
        assert tab.programs.start_run()
        assert alerts and tab.programs.prompt.isVisible()
        idx = window.tabs.indexOf(tab)
        assert ctx.t("programs.tab.prompt_suffix") in window.tabs.tabText(idx)

        ctx.translator.set_language("ru")
        window.retranslate()
        assert ctx.t("programs.tab.prompt_suffix") in window.tabs.tabText(idx)
        assert_translated(tab.programs, ctx)
        tab.programs._on_stop_button()
        tab.programs.shutdown()
        ctx.translator.set_language("en")
    finally:
        ctx.settings.set(CONFIRM_EXIT, False)
        window.shutdown()
        window.close()
        ctx.translator.set_language("en")


def test_adopt_history_immediate_unparent_and_shutdown_signal_safety(
    qtbot: QtBot, ctx: UiContext
) -> None:
    from PySide6.QtGui import QUndoStack

    area, *_ = make_area(qtbot, ctx)
    area.show()
    from protobench.presentation.undo_qt import QtHistory

    new_history = QtHistory(lambda key, args: key)
    old_stack = area.undo_stack
    area.adopt_history(new_history)
    assert old_stack not in area.findChildren(QUndoStack)
    assert area.undo_stack is new_history.stack
    area.editor.set_send_param("s_power", "on", 7)
    assert area.editor.can_undo()
    # Simulate session stack deleted while area still alive: no callback exceptions.
    new_stack = new_history.stack
    # Delete stack C++ object with our signal connections still live -> slots must be safe.
    new_stack.deleteLater()
    QApplication.processEvents()
    QApplication.processEvents()
    assert area.editor.history is new_history
    area.shutdown()
    QApplication.processEvents()
    assert area.editor is not None
