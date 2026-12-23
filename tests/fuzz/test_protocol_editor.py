"""Stateful model of the real Qt history, independent from the row projection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule
from PySide6.QtWidgets import QApplication

from protobench import lazy
from protobench.application.edits import Document, EditCommand
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.formats.document import FormatError
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.presentation.undo_qt import QtHistory

pytestmark = pytest.mark.fuzz
APP = QApplication.instance() or QApplication([])


class ProtocolHistory(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.history = QtHistory(lambda label, _: label)
        self.document = Document(Draft.new("Fixture", "0.1.0.0"))
        self.oracle: list[list[tuple[str, str]]] = [[]]
        self.index = 0
        self.serial = 0

    def commit(self, draft: Draft, rows: list[tuple[str, str]]) -> None:
        self.history.push(EditCommand(self.document, draft, "editor.edit"))
        self.index += 1
        self.oracle[self.index :] = [rows]

    @rule(label=st.text(max_size=16))
    def add(self, label: str) -> None:
        self.serial += 1
        key = str(self.serial)
        self.commit(
            self.document.snapshot.add(Row("commands", key), label),
            [*self.oracle[self.index], (key, label)],
        )

    @precondition(lambda self: bool(self.oracle[self.index]))
    @rule(
        index=st.integers(min_value=0, max_value=500),
        action=st.sampled_from(("drop", "move", "rename")),
    )
    def edit(self, index: int, action: str) -> None:
        model = self.oracle[self.index].copy()
        pos = index % len(model)
        key, name = model.pop(pos)
        row = Row("commands", key)
        draft = self.document.snapshot
        if action == "drop":
            updated = draft.remove([row])
        elif action == "move":
            model.append((key, name))
            updated = draft.move(row, None)
        else:
            model.insert(pos, (key, name + "!"))
            updated = draft.change(row, "name", name + "!")
        self.commit(updated, model)

    @rule()
    def undo(self) -> None:
        self.history.stack.undo()
        self.index = max(0, self.index - 1)

    @rule()
    def redo(self) -> None:
        self.history.stack.redo()
        self.index = min(self.index + 1, len(self.oracle) - 1)

    @invariant()
    def ordered_identity_and_content(self) -> None:
        commands = self.document.snapshot.items("commands")
        assert [(item["id"], item["name"]) for item in commands] == self.oracle[self.index]
        assert self.history.stack.index() == self.index
        assert self.history.stack.canRedo() == (self.index < len(self.oracle) - 1)


TestProtocolHistory = ProtocolHistory.TestCase


@given(
    st.text(max_size=4096),
    st.sampled_from(("[Block]", "Overrides", "[Variant]", "Response", "[Hint]", "{scalar}")),
)
def test_fragment_is_bounded_and_typed(text: str, shape: str) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", Path())
    try:
        value: Any = files.parse(text, shape)
    except FormatError as exc:
        assert exc.problem.code
    else:
        assert isinstance(value, list if shape.startswith("[") else dict)


@given(
    st.one_of(
        st.text(max_size=512), st.from_regex(r"[0-9A-F]{2} \{[a-z]{1,3}:u16be\}", fullmatch=True)
    ),
    st.booleans(),
)
def test_request_template_atomic(text: str, as_text: bool) -> None:
    from protobench.application.request_template import append_template

    row = Row("commands", "read")
    draft = Draft.new("Fixture", "0.1.0.0").add(row, "Read")
    before = draft.tree()
    try:
        changed = append_template(draft, row, text, as_text)
    except ValueError:
        pass
    else:
        blocks = changed.record(row)["payload"]
        assert len({b["id"] for b in blocks}) == len(blocks)
    assert draft.tree() == before
