"""Author a named program from an offline protocol and safely change documents."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog, QLineEdit, QSpinBox

from protobench.application.protocol_editor import Row
from protobench.domain.model.experiment import (
    IfStep,
    LoopStep,
    ParallelStep,
    SendStep,
    StepKind,
    WaitStep,
)
from protobench.domain.model.protocol import Command, Protocol
from protobench.presentation import messages
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.program_tab import builder
from protobench.presentation.program_tab.builder import NewProgramDialog, ProgramSource

pytestmark = pytest.mark.qt


@pytest.fixture
def window(ui_ctx: UiContext) -> Iterator[MainWindow]:
    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    owner = MainWindow(ui_ctx)
    owner.show()
    owner.activateWindow()
    try:
        yield owner
    finally:
        owner.shutdown()
        owner.close()
        owner.deleteLater()


def _enter_program(dialog: NewProgramDialog) -> int:
    dialog.name.setText("   ")
    assert not dialog.create_button.isEnabled()
    dialog.name.setText("  Stability  ")
    assert dialog.create_button.isEnabled()
    assert dialog.command.currentIndex() == 0
    if dialog.command.isEnabled():
        dialog.command.setCurrentIndex(1)
    dialog.create_button.click()
    return dialog.result()


def _command(area: ProgramsArea) -> str:
    step = area.editor.model.program[0]
    assert isinstance(step, SendStep)
    return step.send.command


def test_create_offline_select_by_name_edit_and_save(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    protocol = tab.protocol
    protocol.add("commands")
    first = protocol.row
    protocol.change(first, "name", "Read status")
    protocol.add("commands")
    second = protocol.row
    protocol.change(second, "name", "Read voltage")
    protocol.change(second, "code", "01")
    area = tab.programs
    tab.work.setCurrentWidget(area)
    QApplication.processEvents()
    monkeypatch.setattr(NewProgramDialog, "exec", _enter_program)
    # UUIDs may begin with a digit, which is invalid at the start of a program ID.
    monkeypatch.setattr(builder, "uuid4", lambda: UUID("01234567-89ab-cdef-0123-456789abcdef"))
    area.new_button.click()
    initial = area.editor
    model = initial.model
    assert model.name == "Stability"
    assert initial.document.modified and not initial.can_undo()
    assert model.roles[0].protocol.id == protocol.draft.record(Row())["protocol"]["id"]
    assert not area.bindings() and not area._handles
    assert _command(area) == first.key
    combo = area.properties_panel.widgets["command"]
    assert isinstance(combo, QComboBox)
    assert combo.currentText() == "Read status"
    index = combo.findText("Read voltage")
    assert index > 0
    combo.setCurrentIndex(index)
    combo.activated.emit(index)
    assert _command(area) == second.key
    assert area.undo_edit() and _command(area) == first.key
    assert area.redo_edit() and _command(area) == second.key

    QApplication.processEvents()
    title = area.properties_panel.widgets["title"]
    assert isinstance(title, QLineEdit)
    title.setFocus()
    assert title.hasFocus()
    QTest.keyClicks(title, "Read once")
    target = tmp_path / "saved.json"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", staticmethod(lambda *args: (str(target), ""))
    )
    window.actions_["file_save"].trigger()
    assert area.editor.path == target, area.problem_label.text()
    assert area.editor.model.program[0].title == "Read once"
    assert not area.editor.document.modified
    assert tab.work.currentWidget() is area
    assert area.open_from_path(target)
    assert _command(area) == second.key
    assert area.editor.model.program[0].title == "Read once"


def test_new_empty_program_cancel_and_keep_unsaved_edits(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    area = tab.programs
    monkeypatch.setattr(NewProgramDialog, "exec", _enter_program)
    assert area.new_dialog()
    previous = area.editor
    assert not previous.model.program and previous.document.modified
    monkeypatch.setattr(messages, "ask", lambda *args, **kw: 1)
    assert not area.new_dialog()
    assert area.editor is previous
    assert area.add_step_of_kind(StepKind.WAIT)
    monkeypatch.setattr(messages, "ask", lambda *args, **kw: 2)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *args: ("", "")))
    assert not area.new_dialog()
    assert area.editor is previous and len(previous.model.program) == 1
    monkeypatch.setattr(messages, "ask", lambda *args, **kw: 0)
    assert area.new_dialog()
    assert area.editor is not previous and not area.editor.can_undo()


def test_direct_add_uses_active_draft_and_ignores_other_protocol(window: MainWindow) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    tab.protocol.add("commands")
    key = tab.protocol.row.key
    area = tab.programs
    area.empty_add.click()
    role = area.editor.model.roles[0]
    assert role.protocol.id == tab.protocol.draft.record(Row())["protocol"]["id"]
    combo = area.properties_panel.widgets["command"]
    assert isinstance(combo, QComboBox) and combo.findData(key) >= 0
    tab.protocol.change(Row(), "protocol.id", "other_protocol")
    assert area.offline_protocol(role.id) is None
    assert area.editor.model.roles[0] == role
    assert not area.bindings()


def test_duplicate_command_titles_and_unsolicited_frames(
    window: MainWindow, ui_ctx: UiContext
) -> None:
    source = ProgramSource(
        "demo",
        "Demo",
        Protocol((), (Command("a"), Command("b"), Command("c", direction="unsolicited"))),
        {"a": "Read", "b": "Read", "c": "Alert"},
    )
    dialog = NewProgramDialog(ui_ctx, source, window)
    try:
        assert dialog.command.count() == 3
        assert dialog.command.itemText(1) != dialog.command.itemText(2)
        assert dialog.command.findData("c") < 0
        dialog.name.setText("My test")
        dialog.command.setCurrentIndex(2)
        dialog.retranslate()
        assert dialog.name.text() == "My test" and dialog.command.currentData() == "b"
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_run_tooltips_follow_open_remove_and_undo(window: MainWindow, ui_ctx: UiContext) -> None:
    area = window.tab_for(window.sessions.sessions[0]).programs
    source = ProgramSource("demo", "Demo", Protocol((), (Command("read"),)))
    no_steps = ui_ctx.t("programs.no_steps_reason")
    assert area.buttons["run"].toolTip() == no_steps
    area.open_catalog_program(source.document("Example", "read"))
    assert area.buttons["run"].isEnabled()
    for button in area.buttons.values():
        assert button.toolTip() == button.text()
    assert area.remove_selected_step()
    assert not area.buttons["run"].isEnabled()
    assert area.buttons["run"].toolTip() == no_steps
    assert area.undo_edit()
    assert area.buttons["run"].toolTip() == ui_ctx.t("programs.run")


def test_insert_in_loop_and_return_to_parent(window: MainWindow, tmp_path: Path) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    area = tab.programs
    tab.work.setCurrentWidget(area)
    area.add_kind_actions[StepKind.LOOP].trigger()
    tools = area.branch_tools
    assert not tools.isHidden() and tools.destination.currentData() == "steps"
    count = area.properties_panel.widgets["count"]
    assert isinstance(count, QSpinBox)
    count.setValue(30)
    count.editingFinished.emit()
    tools.actions_by_kind[StepKind.WAIT].trigger()
    loop = area.editor.model.program[0]
    assert isinstance(loop, LoopStep) and loop.count == 30
    assert len(loop.steps) == 1 and isinstance(loop.steps[0], WaitStep)
    assert loop.steps[0].duration_ms == 1000
    assert area.steps.isExpanded(area.steps_model.index_of_step(loop.id))
    assert area.steps_model.step_id_at(area.steps.currentIndex()) == loop.steps[0].id
    tools.actions_by_kind[StepKind.LOG].trigger()
    tools.up.click()
    assert area.steps_model.step_id_at(area.steps.currentIndex()) == loop.id
    area.add_kind_actions[StepKind.LOG].trigger()
    assert len(area.editor.model.program) == 2
    assert tools.isHidden()
    path = tmp_path / "loop.json"
    assert area.save_to_path(path).ok
    assert area.open_from_path(path)
    loaded = area.editor.model.program[0]
    assert isinstance(loaded, LoopStep) and loaded.count == 30
    assert [child.kind for child in loaded.steps] == [StepKind.WAIT, StepKind.LOG]


def test_nested_condition_and_parallel_branch_targets(window: MainWindow) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    area = tab.programs
    tab.work.setCurrentWidget(area)
    tools = area.branch_tools
    area.add_kind_actions[StepKind.IF].trigger()
    assert tools.destination.currentData() == "then"
    tools.actions_by_kind[StepKind.WAIT].trigger()
    tools.destination.setCurrentIndex(tools.destination.findData("else"))
    tools.actions_by_kind[StepKind.PARALLEL].trigger()
    condition = area.editor.model.program[0]
    assert isinstance(condition, IfStep) and len(condition.then_steps) == 1
    parallel = condition.else_steps[0]
    assert isinstance(parallel, ParallelStep) and tools.destination.count() == 2
    parent = area.steps_model.index_of_step(parallel.id)
    branch = area.steps_model.index(1, 0, parent)
    area.steps.setCurrentIndex(branch)
    assert tools.destination.currentData() == parallel.branches[1].id
    tools.actions_by_kind[StepKind.SETTLE].trigger()
    updated = area.editor.find_step(parallel.id)
    assert isinstance(updated, ParallelStep)
    assert not updated.branches[0].steps
    assert updated.branches[1].steps[0].kind is StepKind.SETTLE
    inserted = area.editor.model
    assert len(inserted.series) == 1
    assert area.undo_edit()
    assert not area.editor.model.series and area.editor.find_step(parallel.id) == parallel
    assert area.redo_edit() and area.editor.find_step(parallel.id) == updated


def test_timed_loop_mode_is_one_undoable_change(window: MainWindow) -> None:
    area = window.tab_for(window.sessions.sessions[0]).programs
    area.add_kind_actions[StepKind.LOOP].trigger()
    mode = area.properties_panel.widgets["loop_mode"]
    assert isinstance(mode, QComboBox)
    mode.setCurrentIndex(1)
    timed = area.editor.model.program[0]
    assert isinstance(timed, LoopStep)
    assert timed.duration_ms == 30_000 and timed.count is None
    assert area.undo_edit()
    original = area.editor.model.program[0]
    assert isinstance(original, LoopStep)
    assert original.count == 10 and original.duration_ms is None


def test_first_step_preserves_a_matching_role_and_explicit_unbind(window: MainWindow) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    area = tab.programs
    role = area.editor.model.roles[0]
    tab.protocol.change(Row(), "protocol.id", role.protocol.id)
    area.set_bindings({role.id: ""})
    first = area.add_step_of_kind(StepKind.SEND)
    assert first
    step = area.editor.model.program[0]
    assert isinstance(step, SendStep) and step.send.role == role.id
    assert area.editor.model.roles == (role,)
    assert area.bindings() == {role.id: ""}
