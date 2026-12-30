"""Settings page "Keys": editable shortcuts with a conflict check (UX72)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.shortcut_settings import load_shortcuts, save_shortcuts
from protobench_ui.application.shortcuts import ShortcutConflict, ShortcutMap
from protobench_core.validation import Issue
from protobench_ui.presentation.actions_qt import native, normalise, shortcut_defaults
from protobench_ui.presentation.context import UiContext


def join_native(sequences: tuple[str, ...]) -> str:
    """Sequences as the OS shows them, one per line part."""
    return "; ".join(native(s) for s in sequences)


class ShortcutEditor(QWidget):
    """Table of actions with their keys; record, remove, reset, reassign on conflict."""

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.setObjectName("shortcut_editor")
        self._defaults = shortcut_defaults(ctx.action_specs)
        self.shortcuts: ShortcutMap = load_shortcuts(
            ctx.settings, ctx.action_specs, self._defaults, normalise
        )
        self._pending: tuple[str, str, str] | None = None
        self._shown = ""  # the key the recorder shows for the selected action
        self._save_issue: Issue | None = None
        self.search = QLineEdit(self)
        self.search.setObjectName("keys_search")
        self.search.setClearButtonEnabled(True)
        self.reset_all_button = QPushButton(self)
        self.reset_all_button.setObjectName("keys_reset_all")
        self.table = QTableWidget(0, 3, self)
        self.table.setObjectName("keys_table")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.recorder = QKeySequenceEdit(self)
        self.recorder.setObjectName("keys_recorder")
        self.recorder.setClearButtonEnabled(True)
        self.remove_button = QPushButton(self)
        self.remove_button.setObjectName("keys_remove")
        self.reset_button = QPushButton(self)
        self.reset_button.setObjectName("keys_reset")
        self.banner = QFrame(self)
        self.banner.setObjectName("keys_conflict")
        self.banner.setProperty("role", "banner")
        self.banner_text = QLabel(self.banner)
        self.banner_text.setWordWrap(True)
        self.banner_text.setTextFormat(Qt.TextFormat.PlainText)
        self.reassign_button = QPushButton(self.banner)
        self.reassign_button.setObjectName("keys_reassign")
        self.cancel_button = QPushButton(self.banner)
        self.cancel_button.setObjectName("keys_cancel")
        banner_row = QHBoxLayout(self.banner)
        banner_row.addWidget(self.banner_text, 1)
        banner_row.addWidget(self.reassign_button)
        banner_row.addWidget(self.cancel_button)
        self.banner.hide()
        self.save_error = QLabel(self)
        self.save_error.setObjectName("keys_save_error")
        self.save_error.setProperty("role", "danger")
        self.save_error.setWordWrap(True)
        self.save_error.setTextFormat(Qt.TextFormat.PlainText)
        self.save_error.hide()
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        top.addWidget(self.reset_all_button)
        edit_row = QHBoxLayout()
        edit_row.addWidget(self.recorder, 1)
        edit_row.addWidget(self.remove_button)
        edit_row.addWidget(self.reset_button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addLayout(edit_row)
        layout.addWidget(self.banner)
        layout.addWidget(self.save_error)
        layout.addWidget(self.hint)
        self.search.textChanged.connect(self._filter)
        self.table.currentCellChanged.connect(self._on_cell)
        self.recorder.editingFinished.connect(self._on_recorded)
        self.remove_button.clicked.connect(self.remove_current)
        self.reset_button.clicked.connect(self.reset_current)
        self.reset_all_button.clicked.connect(self.reset_all)
        self.reassign_button.clicked.connect(self.reassign_pending)
        self.cancel_button.clicked.connect(self.cancel_pending)
        self._saving = False
        self._detach: list[Callable[[], None]] = [ctx.settings.subscribe(self._on_setting)]
        self._fill()

    def detach(self) -> None:
        """Stop following the settings (the window closes)."""
        for unsubscribe in self._detach:
            unsubscribe()
        self._detach.clear()

    def current_action(self) -> str | None:
        """Action id of the selected row."""
        item = self.table.item(self.table.currentRow(), 0)
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return value if isinstance(value, str) else None

    def select_action(self, action_id: str) -> None:
        """Select the row of ``action_id``."""
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == action_id:
                self.table.setCurrentCell(row, 0)
                return

    def record(self, sequence: str) -> None:
        """Put ``sequence`` (portable text) in place of the key the recorder showed for the
        selected action, or add it when none was shown; the other keys stay. Show the
        conflict when another action holds it."""
        action_id = self.current_action()
        if action_id is None or not sequence:
            return
        keys = self.shortcuts.effective(action_id)
        replaced = self._shown if self._shown in keys else ""
        new = (
            tuple(sequence if s == replaced else s for s in keys) if replaced else (*keys, sequence)
        )
        try:
            self.shortcuts.assign(action_id, new)
        except ShortcutConflict as exc:
            self._pending = (action_id, sequence, replaced)
            owner = self._label(exc.owner)
            self.banner_text.setText(
                self._ctx.t("keys.conflict", key=native(sequence), action=owner)
            )
            self.banner.show()
            return
        self._commit()

    def reassign_pending(self) -> None:
        """ "Reassign here": take the pending sequence from its owner."""
        if self._pending is None:
            return
        action_id, sequence, replaced = self._pending
        self.shortcuts.reassign(action_id, sequence)
        if replaced and replaced != sequence:
            kept = tuple(s for s in self.shortcuts.effective(action_id) if s != replaced)
            self.shortcuts.assign(action_id, kept)
        self._pending = None
        self.banner.hide()
        self._commit()

    def cancel_pending(self) -> None:
        """Drop the conflicting sequence."""
        self._pending = None
        self.banner.hide()
        self._on_select()

    def remove_current(self) -> None:
        """Remove every sequence of the selected action."""
        action_id = self.current_action()
        if action_id is not None:
            self.shortcuts.assign(action_id, ())
            self._commit()

    def reset_current(self) -> None:
        """Return the selected action to its defaults."""
        action_id = self.current_action()
        if action_id is not None:
            self.shortcuts.reset(action_id)
            self._commit()

    def reset_all(self) -> None:
        """Return every action to its defaults."""
        self.shortcuts.reset_all()
        self._commit()

    def retranslate(self) -> None:
        """Texts in the current language."""
        t = self._ctx.t
        self.search.setPlaceholderText(t("keys.search"))
        self.search.setAccessibleName(t("keys.search"))
        self.reset_all_button.setText(t("keys.reset_all"))
        self.remove_button.setText(t("keys.remove"))
        self.reset_button.setText(t("keys.reset"))
        self.reassign_button.setText(t("keys.reassign"))
        self.cancel_button.setText(t("common.cancel"))
        self.hint.setText(t("keys.hint"))
        self.recorder.setAccessibleName(t("keys.recorder"))
        self.table.setAccessibleName(t("settings.page.keys"))
        self.table.setHorizontalHeaderLabels(
            [t("keys.column.action"), t("keys.column.keys"), t("keys.column.default")]
        )
        self._show_save_issue()
        self._fill()

    def _label(self, action_id: str) -> str:
        spec = next(s for s in self._ctx.action_specs if s.id == action_id)
        return self._ctx.t(spec.label_key)

    def _fill(self) -> None:
        selected = self.current_action()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for action_id in self.shortcuts.action_ids():
            row = self.table.rowCount()
            self.table.insertRow(row)
            name = QTableWidgetItem(self._label(action_id))
            name.setData(Qt.ItemDataRole.UserRole, action_id)
            self.table.setItem(row, 0, name)
            self.table.setItem(
                row, 1, QTableWidgetItem(join_native(self.shortcuts.effective(action_id)))
            )
            self.table.setItem(
                row, 2, QTableWidgetItem(join_native(self.shortcuts.default(action_id)))
            )
        self.table.blockSignals(False)
        self._filter(self.search.text())
        if selected is not None:
            self.select_action(selected)
        elif self.table.rowCount():
            self.table.setCurrentCell(0, 0)
        self._on_select()

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in range(self.table.rowCount()):
            cells = [self.table.item(row, c) for c in range(3)]
            hay = " ".join(c.text() for c in cells if c is not None).casefold()
            self.table.setRowHidden(row, bool(needle) and needle not in hay)

    def _on_cell(self, *_cells: int) -> None:
        self._on_select()

    def _on_select(self) -> None:
        action_id = self.current_action()
        self.recorder.blockSignals(True)
        keys = self.shortcuts.effective(action_id) if action_id else ()
        self._shown = keys[0] if keys else ""
        self.recorder.setKeySequence(
            QKeySequence(keys[0], QKeySequence.SequenceFormat.PortableText)
            if keys
            else QKeySequence()
        )
        self.recorder.blockSignals(False)

    def _on_recorded(self) -> None:
        sequence = self.recorder.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        if sequence == self._shown:
            return  # focus left the recorder without a new key
        self.record(sequence)

    def _show_save_issue(self) -> None:
        found = self._save_issue
        self.save_error.setVisible(found is not None)
        if found is not None:
            self.save_error.setText(self._ctx.issue_text(found))

    def _commit(self) -> None:
        # The keys are written one by one; reloading between two writes would read a
        # half-saved state.
        self._saving = True
        try:
            self._save_issue = save_shortcuts(self._ctx.settings, self.shortcuts)
        finally:
            self._saving = False
        self._show_save_issue()
        self._fill()

    def _on_setting(self, name: str) -> None:
        if name.startswith("keys/") and not self._saving:
            fresh = load_shortcuts(
                self._ctx.settings, self._ctx.action_specs, self._defaults, normalise
            )
            if fresh.overrides() != self.shortcuts.overrides():
                self.shortcuts = fresh
                self._fill()
