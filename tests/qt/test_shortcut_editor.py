"""Shortcut editor: table, search, record, conflict banner, reset and external changes."""

from __future__ import annotations

import pytest
from PySide6.QtGui import QKeySequence
from pytestqt.qtbot import QtBot

from protobench.application.ports import SyncStatus
from protobench.application.settings import app_keys as keys
from protobench.presentation.actions_qt import native
from protobench.presentation.context import UiContext
from protobench.presentation.shortcut_editor import ShortcutEditor, join_native

pytestmark = pytest.mark.qt


@pytest.fixture
def editor(qtbot: QtBot, ui_ctx: UiContext) -> ShortcutEditor:
    widget = ShortcutEditor(ui_ctx)
    qtbot.addWidget(widget)
    widget.retranslate()
    widget.show()
    return widget


def row_of(editor: ShortcutEditor, action_id: str) -> int:
    """Table row of ``action_id``."""
    for row in range(editor.table.rowCount()):
        item = editor.table.item(row, 0)
        if item is not None and item.data(0x0100) == action_id:
            return row
    raise AssertionError(action_id)


def cell(editor: ShortcutEditor, action_id: str, column: int) -> str:
    """Text of a table cell."""
    item = editor.table.item(row_of(editor, action_id), column)
    assert item is not None
    return item.text()


def saved(ctx: UiContext, action_id: str) -> tuple[str, ...]:
    """The stored override of ``action_id``."""
    return ctx.settings.get(keys.shortcut_key(action_id))


def test_join_native() -> None:
    assert join_native(()) == ""
    assert join_native(("Ctrl+T",)) == native("Ctrl+T")
    assert join_native(("Ctrl+T", "Ctrl+W")) == f"{native('Ctrl+T')}; {native('Ctrl+W')}"


def test_table_lists_every_action_with_keys(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    assert editor.table.rowCount() == len(ui_ctx.action_specs)
    assert editor.table.columnCount() == 3
    for spec in ui_ctx.action_specs:
        assert cell(editor, spec.id, 0) == ui_ctx.t(spec.label_key)
        assert cell(editor, spec.id, 1) == join_native(editor.shortcuts.effective(spec.id))
        assert cell(editor, spec.id, 2) == join_native(editor.shortcuts.default(spec.id))
    assert editor.current_action() == ui_ctx.action_specs[0].id


def test_header_and_texts_are_translated(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    header = editor.table.horizontalHeaderItem(0)
    assert header is not None
    assert header.text() == ui_ctx.t("keys.column.action")
    assert editor.reset_all_button.text() == ui_ctx.t("keys.reset_all")
    assert editor.search.placeholderText() == ui_ctx.t("keys.search")
    ui_ctx.translator.set_language("ru")
    editor.retranslate()
    assert editor.hint.text() == ui_ctx.t("keys.hint")
    assert editor.remove_button.text() == ui_ctx.t("keys.remove")
    assert cell(editor, "file_exit", 0) == ui_ctx.t("action.file_exit")


def test_search_hides_rows(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.search.setText(ui_ctx.t("action.file_exit"))
    hidden = [editor.table.isRowHidden(r) for r in range(editor.table.rowCount())]
    assert not editor.table.isRowHidden(row_of(editor, "file_exit"))
    assert sum(not h for h in hidden) >= 1
    assert any(hidden)
    editor.search.setText("zzzz-nothing")
    assert all(editor.table.isRowHidden(r) for r in range(editor.table.rowCount()))
    editor.search.clear()
    assert not any(editor.table.isRowHidden(r) for r in range(editor.table.rowCount()))


def test_selection_shows_first_key_in_recorder(editor: ShortcutEditor) -> None:
    editor.select_action("file_new_session")
    assert editor.current_action() == "file_new_session"
    keys_ = editor.shortcuts.effective("file_new_session")
    assert editor.recorder.keySequence() == QKeySequence(
        keys_[0], QKeySequence.SequenceFormat.PortableText
    )
    editor.select_action("no_such_action")
    assert editor.current_action() == "file_new_session"


def test_action_without_keys_clears_recorder(editor: ShortcutEditor) -> None:
    editor.select_action("file_exit")
    editor.remove_current()
    assert editor.recorder.keySequence().isEmpty()


def test_record_new_sequence_is_saved(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.select_action("session_rename")
    editor.record("Ctrl+Alt+Shift+R")
    assert saved(ui_ctx, "session_rename") == ("Ctrl+Alt+Shift+R",)
    assert cell(editor, "session_rename", 1) == native("Ctrl+Alt+Shift+R")
    assert editor.current_action() == "session_rename"
    assert editor.banner.isHidden()


def test_save_error_is_shown_retranslated_and_hidden_after_a_good_save(
    editor: ShortcutEditor, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    status = {"value": SyncStatus.ACCESS_ERROR}
    monkeypatch.setattr(ui_ctx.settings._store, "sync", lambda: status["value"])
    editor.select_action("session_rename")
    assert editor.save_error.isHidden()

    editor.record("Ctrl+Alt+Shift+R")

    assert not editor.save_error.isHidden()
    assert editor.save_error.property("role") == "danger"
    assert editor.save_error.text() == ui_ctx.t("settings.save_failed")
    ui_ctx.translator.set_language("ru")
    editor.retranslate()
    assert editor.save_error.text() == ui_ctx.t("settings.save_failed")

    status["value"] = SyncStatus.OK
    editor.record("Ctrl+Alt+Shift+M")
    assert editor.save_error.isHidden()


def test_recorder_editing_finished_records(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.select_action("session_rename")
    editor.recorder.setKeySequence(QKeySequence("Ctrl+Alt+Shift+M"))
    editor.recorder.editingFinished.emit()
    assert saved(ui_ctx, "session_rename") == ("Ctrl+Alt+Shift+M",)


def test_record_ignored_without_selection_or_sequence(
    editor: ShortcutEditor, ui_ctx: UiContext
) -> None:
    editor.select_action("session_rename")
    editor.record("")
    assert saved(ui_ctx, "session_rename") == ()
    editor.table.setRowCount(0)
    editor.record("Ctrl+Alt+Shift+X")
    assert editor.banner.isHidden()


def conflicting_pair(editor: ShortcutEditor) -> tuple[str, str, str]:
    """(action to edit, owner, sequence of the owner)."""
    owner = "file_close_session"
    sequence = editor.shortcuts.effective(owner)[0]
    return "file_new_session", owner, sequence


def test_conflict_shows_banner_and_keeps_old_keys(
    editor: ShortcutEditor, ui_ctx: UiContext
) -> None:
    target, owner, sequence = conflicting_pair(editor)
    before = editor.shortcuts.effective(target)
    editor.select_action(target)
    editor.record(sequence)
    assert not editor.banner.isHidden()
    assert editor.banner_text.text() == ui_ctx.t(
        "keys.conflict", key=native(sequence), action=ui_ctx.t("action." + owner)
    )
    assert editor.shortcuts.effective(target) == before
    assert saved(ui_ctx, target) == ()


def test_conflict_cancel_hides_banner(editor: ShortcutEditor) -> None:
    target, _owner, sequence = conflicting_pair(editor)
    editor.select_action(target)
    editor.record(sequence)
    editor.cancel_button.click()
    assert editor.banner.isHidden()
    assert editor._pending is None
    editor.reassign_pending()
    assert editor.shortcuts.effective(target) != (sequence,)


def test_conflict_reassign_moves_the_key(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    target, owner, sequence = conflicting_pair(editor)
    editor.select_action(target)
    editor.record(sequence)
    editor.reassign_button.click()
    assert editor.banner.isHidden()
    assert editor.shortcuts.effective(target) == (sequence,)
    assert sequence not in editor.shortcuts.effective(owner)
    assert saved(ui_ctx, target) == (sequence,)
    assert cell(editor, target, 1) == native(sequence)


def test_remove_and_reset_current(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.select_action("file_new_session")
    default = editor.shortcuts.default("file_new_session")
    editor.remove_button.click()
    assert editor.shortcuts.effective("file_new_session") == ()
    assert saved(ui_ctx, "file_new_session") == ()
    assert cell(editor, "file_new_session", 1) == ""
    editor.reset_button.click()
    assert editor.shortcuts.effective("file_new_session") == default
    assert cell(editor, "file_new_session", 1) == join_native(default)


def test_reset_all_clears_every_override(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.select_action("session_rename")
    editor.record("Ctrl+Alt+Shift+R")
    editor.select_action("file_exit")
    editor.remove_current()
    assert editor.shortcuts.overrides()
    editor.reset_all_button.click()
    assert editor.shortcuts.overrides() == {}
    assert not ui_ctx.settings.has(keys.shortcut_key("session_rename"))
    assert not ui_ctx.settings.has(keys.shortcut_key("file_exit"))


def test_remove_and_reset_do_nothing_without_selection(editor: ShortcutEditor) -> None:
    editor.table.setRowCount(0)
    editor.remove_current()
    editor.reset_current()
    assert editor.shortcuts.overrides() == {}


def test_follows_settings_changes_until_detached(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.shortcut_key("session_rename"), ("Ctrl+Alt+Shift+K",))
    assert cell(editor, "session_rename", 1) == native("Ctrl+Alt+Shift+K")
    ui_ctx.settings.set(keys.THEME, "dark")
    assert editor.shortcuts.effective("session_rename") == ("Ctrl+Alt+Shift+K",)
    editor.detach()
    ui_ctx.settings.set(keys.shortcut_key("session_rename"), ("Ctrl+Alt+Shift+J",))
    assert cell(editor, "session_rename", 1) == native("Ctrl+Alt+Shift+K")


def test_refill_keeps_the_selected_row(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.select_action("session_next")
    ui_ctx.settings.set(keys.shortcut_key("session_rename"), ("Ctrl+Alt+Shift+K",))
    assert editor.current_action() == "session_next"


def test_leaving_the_recorder_keeps_every_key(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.select_action("edit_redo")
    before = editor.shortcuts.effective("edit_redo")
    assert len(before) > 1
    editor.recorder.setFocus()
    editor.recorder.editingFinished.emit()  # what a focus-out sends
    assert editor.shortcuts.effective("edit_redo") == before
    assert saved(ui_ctx, "edit_redo") == ()


def test_recording_replaces_only_the_shown_key(editor: ShortcutEditor, ui_ctx: UiContext) -> None:
    editor.select_action("edit_redo")
    first, *rest = editor.shortcuts.effective("edit_redo")
    assert editor.recorder.keySequence().toString() == QKeySequence(first).toString()
    editor.record("Ctrl+Alt+Shift+Y")
    assert editor.shortcuts.effective("edit_redo") == ("Ctrl+Alt+Shift+Y", *rest)
    assert saved(ui_ctx, "edit_redo") == ("Ctrl+Alt+Shift+Y", *rest)


def test_recording_adds_a_key_to_an_action_without_keys(
    editor: ShortcutEditor, ui_ctx: UiContext
) -> None:
    editor.select_action("help_about")
    editor.remove_current()
    editor.record("Ctrl+Alt+Shift+A")
    assert saved(ui_ctx, "help_about") == ("Ctrl+Alt+Shift+A",)


def test_reassign_keeps_the_other_keys(editor: ShortcutEditor) -> None:
    owner = "file_close_session"
    sequence = editor.shortcuts.effective(owner)[0]
    editor.select_action("edit_redo")
    first, *rest = editor.shortcuts.effective("edit_redo")
    editor.record(sequence)
    editor.reassign_button.click()
    assert set(editor.shortcuts.effective("edit_redo")) == {sequence, *rest}
    assert first not in editor.shortcuts.effective("edit_redo")
