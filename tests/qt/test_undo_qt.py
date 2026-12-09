"""Qt undo: command adapter, history, merge, retranslation and the Ctrl+Z routing filter."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence, QUndoCommand
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QWidget,
)
from pytestqt.qtbot import QtBot

from protobench.application.edits import Document, EditCommand
from protobench.presentation.undo_qt import (
    UNDO_LIMIT,
    QtHistory,
    UndoCommandAdapter,
    UndoShortcutFilter,
    editor_has_undo,
)

LABELS = {"en": "set {value}", "ru": "put {value}"}


class Labels:
    def __init__(self) -> None:
        self.language = "en"

    def __call__(self, key: str, args: dict[str, str]) -> str:
        return f"{key}:" + LABELS[self.language].format(**args)


def test_history_push_undo_redo_and_labels(qapp: QApplication) -> None:
    labels = Labels()
    history = QtHistory(labels)
    assert history.stack.undoLimit() == UNDO_LIMIT
    doc = Document(0)
    assert not history.can_undo()
    history.push(EditCommand(doc, 1, "k", {"value": "1"}))
    history.push(EditCommand(doc, 2, "k", {"value": "2"}))
    assert doc.snapshot == 2
    assert history.can_undo()
    assert history.stack.undoText() == "k:set 2"
    labels.language = "ru"
    history.retranslate()
    assert history.stack.undoText() == "k:put 2"
    history.stack.undo()
    assert doc.snapshot == 1
    history.stack.redo()
    assert doc.snapshot == 2
    history.stack.push(QUndoCommand("foreign"))
    history.retranslate()


def test_merging_commands_become_one_step(qapp: QApplication) -> None:
    history = QtHistory(Labels())
    doc = Document(0)
    for value in (1, 2, 3):
        history.push(EditCommand(doc, value, "k", {"value": str(value)}, merge_key="spin"))
    assert history.stack.count() == 1
    history.push(EditCommand(doc, 9, "k", {"value": "9"}))
    assert history.stack.count() == 2
    history.stack.undo()
    history.stack.undo()
    assert doc.snapshot == 0


def test_adapter_ids_and_foreign_merge(qapp: QApplication) -> None:
    doc = Document(0)
    plain = UndoCommandAdapter(EditCommand(doc, 1, "k", {"value": "1"}), Labels())
    keyed = UndoCommandAdapter(EditCommand(doc, 1, "k", {"value": "1"}, merge_key="m"), Labels())
    assert plain.id() == -1
    assert 0 <= keyed.id() <= 0x7FFFFFFF
    assert not keyed.mergeWith(QUndoCommand("x"))
    assert not keyed.mergeWith(plain)


def test_editor_has_undo(qtbot: QtBot) -> None:
    line = QLineEdit()
    text = QPlainTextEdit()
    spin = QSpinBox()
    for widget in (line, text, spin):
        qtbot.addWidget(widget)
    assert not editor_has_undo(line, redo=False)
    line.setText("")
    line.insert("abc")
    assert editor_has_undo(line, redo=False)
    line.undo()
    assert editor_has_undo(line, redo=True)
    assert not editor_has_undo(text, redo=False)
    text.insertPlainText("x")
    assert editor_has_undo(text, redo=False)
    assert not editor_has_undo(text, redo=True)
    assert not editor_has_undo(spin, redo=False)
    assert not editor_has_undo(QPushButton(), redo=False)
    assert not editor_has_undo(None, redo=False)


def override(widget: QWidget, key: Qt.Key, modifiers: Qt.KeyboardModifier) -> QKeyEvent:
    event = QKeyEvent(QEvent.Type.ShortcutOverride, key, modifiers)
    QApplication.sendEvent(widget, event)
    return event


def test_filter_routes_ctrl_z(qtbot: QtBot) -> None:
    undo_keys = [QKeySequence("Ctrl+Z")]
    redo_keys = [QKeySequence("Ctrl+Y")]
    filt = UndoShortcutFilter(lambda: undo_keys, lambda: redo_keys)
    host = QWidget()
    qtbot.addWidget(host)
    line = QLineEdit(host)
    button = QPushButton(host)
    host.show()
    qtbot.waitExposed(host)
    line.setFocus()
    qtbot.waitUntil(lambda: QApplication.focusWidget() is line, timeout=1000)
    ctrl = Qt.KeyboardModifier.ControlModifier

    assert filt.eventFilter(line, QEvent(QEvent.Type.KeyPress)) is False
    # Nothing to undo in the field: the window action takes Ctrl+Z and Ctrl+Y.
    assert filt.eventFilter(line, override(line, Qt.Key.Key_Z, ctrl)) is True
    assert filt.eventFilter(line, override(line, Qt.Key.Key_Y, ctrl)) is True
    # Other keys and unfocused or non-text widgets are left alone.
    assert filt.eventFilter(line, override(line, Qt.Key.Key_A, ctrl)) is False
    assert filt.eventFilter(button, override(button, Qt.Key.Key_Z, ctrl)) is False
    # The field has its own step: it keeps the key.
    line.insert("typed")
    assert filt.eventFilter(line, override(line, Qt.Key.Key_Z, ctrl)) is False
    assert filt.eventFilter(line, override(line, Qt.Key.Key_Y, ctrl)) is True
    line.undo()
    assert filt.eventFilter(line, override(line, Qt.Key.Key_Y, ctrl)) is False
