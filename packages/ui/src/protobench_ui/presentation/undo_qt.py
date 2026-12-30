"""Qt side of the undo model (product spec 14.2, architecture A48-A56).

One ``QUndoStack`` per session in a ``QUndoGroup`` that follows the active tab. Commands are
:class:`~protobench_ui.application.edits.Edit` objects wrapped in :class:`UndoCommandAdapter`;
their text is the translated label and is retranslated on a language switch. The
:class:`UndoShortcutFilter` decides who takes Ctrl+Z in a focused text field: the field when
it has its own undo, the session history otherwise.
"""

from __future__ import annotations

import zlib
from itertools import count
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QKeyEvent, QKeySequence, QUndoCommand, QUndoStack
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QPlainTextEdit, QTextEdit

from protobench_ui.application.edits import Edit

_TRANSITIONS = count(1)
UNDO_LIMIT = 1000  # A55: steps per session

type Label = Callable[[str, dict[str, str]], str]


class UndoCommandAdapter(QUndoCommand):
    """A ``QUndoCommand`` around an application edit."""

    def __init__(self, edit: Edit, label: Label) -> None:
        super().__init__()
        self.edit = edit
        self.last_transition = 0
        self._label = label
        self.retranslate()

    def retranslate(self) -> None:
        """Set the text from the edit's label key in the current language."""
        self.setText(self._label(self.edit.label_key, self.edit.label_args))

    def redo(self) -> None:
        self.edit.redo()
        self.last_transition = next(_TRANSITIONS)

    def undo(self) -> None:
        self.edit.undo()
        self.last_transition = next(_TRANSITIONS)

    def id(self) -> int:
        key = self.edit.merge_key
        return -1 if key is None else zlib.crc32(key.encode("utf-8")) & 0x7FFFFFFF

    def mergeWith(self, other: QUndoCommand) -> bool:  # noqa: N802 - Qt override
        if not isinstance(other, UndoCommandAdapter):
            return False
        merged = self.edit.merge(other.edit)
        if merged:
            self.last_transition = other.last_transition
            self.retranslate()
        return merged


class QtHistory:
    """:class:`~protobench_ui.application.edits.HistoryPort` over a ``QUndoStack``."""

    def __init__(self, label: Label, parent: QObject | None = None) -> None:
        self.stack = QUndoStack(parent)
        self.stack.setUndoLimit(UNDO_LIMIT)  # only effective on an empty stack
        self._label = label

    def push(self, command: Edit) -> None:
        self.stack.push(UndoCommandAdapter(command, self._label))

    @staticmethod
    def transition(stack: QUndoStack, redo: bool) -> int:
        """When the next candidate in this direction last changed the document."""
        index = stack.index() if redo else stack.index() - 1
        if not 0 <= index < stack.count():
            return -1
        command = stack.command(index)
        return command.last_transition if isinstance(command, UndoCommandAdapter) else 0

    def can_undo(self) -> bool:
        return self.stack.canUndo()

    def retranslate(self) -> None:
        """Retranslate every command of the stack."""
        for index in range(self.stack.count()):
            command = self.stack.command(index)
            if isinstance(command, UndoCommandAdapter):
                command.retranslate()


_TEXT_EDITORS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


def editor_has_undo(widget: QObject | None, redo: bool) -> bool:
    """True when ``widget`` is a text field with its own step to undo (or redo)."""
    if isinstance(widget, QLineEdit):
        return widget.isRedoAvailable() if redo else widget.isUndoAvailable()
    if isinstance(widget, (QTextEdit, QPlainTextEdit)):
        doc = widget.document()
        return doc.isRedoAvailable() if redo else doc.isUndoAvailable()
    if isinstance(widget, QAbstractSpinBox):
        line = widget.findChild(QLineEdit)
        return editor_has_undo(line, redo)
    return False


class UndoShortcutFilter(QObject):
    """Routes Ctrl+Z / Ctrl+Y in focused text fields (product spec 14.2).

    A text field accepts ``ShortcutOverride`` for its own undo keys, so a window action with
    the same key never fires while it has focus. This filter lets the field keep the key
    when it has something to undo, and hands it to the window action otherwise.
    """

    def __init__(
        self,
        undo_keys: Callable[[], list[QKeySequence]],
        redo_keys: Callable[[], list[QKeySequence]],
    ) -> None:
        super().__init__()
        self._undo_keys = undo_keys
        self._redo_keys = redo_keys

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() != QEvent.Type.ShortcutOverride or not isinstance(event, QKeyEvent):
            return False
        if not isinstance(watched, _TEXT_EDITORS) or watched is not QApplication.focusWidget():
            return False
        pressed = QKeySequence(event.keyCombination())
        for redo, keys in ((False, self._undo_keys()), (True, self._redo_keys())):
            if any(k.matches(pressed) == QKeySequence.SequenceMatch.ExactMatch for k in keys):
                if editor_has_undo(watched, redo):
                    return False
                event.ignore()
                return True
        return False
