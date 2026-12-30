"""Undo actions in one workspace never target the focused sibling."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget
from pytestqt.qtbot import QtBot

from protobench_storage.experiment import StepKind
from protobench_ui import create_context, create_workspace


def test_program_focus_does_not_redirect_sibling_actions(qtbot: QtBot) -> None:
    host = QWidget()
    qtbot.addWidget(host)
    layout = QHBoxLayout(host)
    first = create_workspace(create_context(), host)
    second = create_workspace(create_context(), host)
    layout.addWidget(first)
    layout.addWidget(second)
    host.show()
    host.activateWindow()
    first.actions_["view_protocol"].trigger()
    second.actions_["view_programs"].trigger()
    protocol = first.tab_for(first.sessions.sessions[0]).protocol
    programs = second.tab_for(second.sessions.sessions[0]).programs
    assert programs.editor.add_step(StepKind.LOG)
    edited = programs.editor.model
    programs.steps.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.waitUntil(programs.steps.hasFocus)
    first.retranslate()
    undo, redo = first.actions_["edit_undo"], first.actions_["edit_redo"]
    assert not undo.isEnabled() and not redo.isEnabled()

    protocol.add_command.click()
    programs.steps.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.waitUntil(programs.steps.hasFocus)
    assert protocol.model.rowCount() == 2 and undo.isEnabled()
    undo.trigger()
    assert programs.editor.model == edited and protocol.model.rowCount() == 1
    assert not undo.isEnabled() and redo.isEnabled()
    assert QApplication.focusWidget() is programs.steps
    assert programs.undo_edit()
    undone = programs.editor.model
    assert undone != edited
    redo.trigger()
    assert programs.editor.model == undone and protocol.model.rowCount() == 2
    assert undo.isEnabled() and not redo.isEnabled()
    first.shutdown()
    second.shutdown()
