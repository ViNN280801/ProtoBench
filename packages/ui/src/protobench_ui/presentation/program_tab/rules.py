"""Experiment-wide monitor and guard lists and their transactional edit dialog."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from protobench_ui.application.experiment_editor import ExperimentEditor, Rule
from protobench_storage.formats.descriptors import DAY_LIMIT
from protobench_storage.formats.document import FormatError
from protobench_storage.experiment import Guard, GuardAction, Monitor
from protobench_storage.experiment_preflight import MAX_GUARDS, MAX_MONITORS
from protobench_frames.model.layout import MAX_FRAME
from protobench_core.validation import issue
from protobench_ui.presentation.connection.profile_tools import file_task
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.program_tab.form import (
    ProgramForm,
    ProgramPage,
    form_label,
    positive_number,
)
from protobench_ui.presentation.program_tab.properties import CommandIds, CommandNames
from protobench_ui.presentation.protocol.properties import plain_text

_ACTIONS = {
    GuardAction.PAUSE: "programs.pause",
    GuardAction.STOP: "programs.stop",
    GuardAction.EMERGENCY_STOP: "programs.emergency",
}


class RuleDialog(ProgramForm):
    """Keep the draft local until all fields and cross-references pass validation."""

    def __init__(self, panel: RulePanel, original: Rule | None) -> None:
        super().__init__(panel, panel.ctx, original.id if original else "")
        self.panel = panel
        self.editor = panel.editor
        self.snapshot = self.editor.model
        self.original = original
        if panel.monitor:
            self._poll(original if isinstance(original, Monitor) else Monitor(""))
        else:
            self._guard(original if isinstance(original, Guard) else Guard(""))
        self.retranslate()
        self.fit_form(35 if panel.monitor else 21)

    def _guard(self, rule: Guard) -> None:
        self.hint = form_label(self)
        self.form.addRow(self.hint)
        self.when = self._text("programs.props.when", rule.when)
        self.action = QComboBox(self)
        for action in _ACTIONS:
            self.action.addItem("", action.value)
        self.action.setCurrentIndex(self.action.findData(rule.action.value))
        self._row("programs.rules.action", self.action)
        self.message = self._text("programs.props.message", rule.message)

    def _poll(self, rule: Monitor) -> None:
        self.send = rule.send
        self.role = QComboBox(self)
        for role in self.snapshot.roles:
            self.role.addItem(role.id, role.id)
        if self.send.role:
            if self.role.findData(self.send.role) < 0:
                self.role.addItem(self.send.role, self.send.role)
            self.role.setCurrentIndex(self.role.findData(self.send.role))
        self._row("programs.props.role", self.role)
        self.command = QComboBox(self)
        self.command.setEditable(True)
        self.command.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.command.setCurrentText(self.send.command)
        self._row("programs.props.command", self.command)
        self.period = QLineEdit(str(rule.period_ms), self)
        self._row("programs.props.period", self.period)
        self.timeout = QLineEdit(
            "" if self.send.timeout_ms is None else str(self.send.timeout_ms), self
        )
        self._row("programs.rules.timeout", self.timeout)
        self.misses = QLineEdit(str(rule.max_misses), self)
        self._row("programs.rules.misses", self.misses)
        self.during_pause = QCheckBox(self)
        self.during_pause.setChecked(rule.during_pause)
        self.form.addRow(self.during_pause)
        self.hint = form_label(self)
        self.names = form_label(self)
        self.form.addRow(self.hint)
        self.form.addRow(self.names)
        self.params = self._text("programs.rules.params", json.dumps(self.send.params_dict()))
        self.expressions = self._text(
            "programs.rules.expressions", json.dumps(self.send.params_expr_dict())
        )
        if self.send.override or self.send.await_mode is not None or self.send.retries:
            options = {
                "override": self.send.override_tree(),
                "retries": self.send.retries,
                "await": self.send.await_mode,
            }
            self._text("programs.rules.options", json.dumps(options, indent=2)).setReadOnly(True)
        self._commands()
        self.role.currentIndexChanged.connect(self._commands)
        self.command.currentTextChanged.connect(self._names)

    def _commands(self) -> None:
        selected = self.command.currentText()
        self.command.clear()
        if self.panel.command_ids:
            self.command.addItems(self.panel.command_ids(self.role.currentText()))
        self.command.setCurrentText(selected)
        self._names()

    def _names(self) -> None:
        provider = self.panel.command_names
        names = provider(self.role.currentText(), self.command.currentText()) if provider else ()
        self.names.setText(self.ctx.t("programs.rules.names", names=", ".join(names)))
        self.names.setVisible(bool(names))

    def retranslate(self) -> None:
        t = self.ctx.t
        self.setWindowTitle(
            t("programs.rules.monitor") if self.panel.monitor else t("programs.rules.guard")
        )
        super().retranslate()
        if self.panel.monitor:
            self.timeout.setPlaceholderText(t("programs.props.timeout_default"))
            self.during_pause.setText(t("programs.rules.during_pause"))
            self.hint.setText(t("programs.rules.params_hint"))
            self._names()
        else:
            self.hint.setText(t("programs.rules.guard_hint"))
            for idx, key in enumerate(_ACTIONS.values()):
                self.action.setItemText(idx, t(key))

    def _parameters(self, field: QPlainTextEdit, shape: str) -> tuple[tuple[str, Any], ...]:
        text = plain_text(field).strip()
        if not text:
            return ()
        try:
            data = file_task(lambda: self.ctx.protocol_files().parse(text, shape))
        except FormatError as exc:
            raise FormatError(replace(exc.problem, path=field.objectName())) from exc
        return tuple(sorted(data.items()))

    def _draft(self) -> Rule:
        identifier = self.identifier.text()
        if not self.panel.monitor:
            original = self.original
            message = plain_text(self.message)
            if isinstance(original, Guard) and not self.message.document().isModified():
                message = original.message
            return Guard(
                identifier, plain_text(self.when), GuardAction(self.action.currentData()), message
            )
        timeout = positive_number(self.timeout, DAY_LIMIT) if self.timeout.text().strip() else None
        send = replace(
            self.send,
            role=self.role.currentText(),
            command=self.command.currentText(),
            timeout_ms=timeout,
            params=self._parameters(self.params, "{param_value}"),
            params_expr=self._parameters(self.expressions, "{expr}"),
        )
        return Monitor(
            identifier,
            send,
            positive_number(self.period, DAY_LIMIT),
            self.during_pause.isChecked(),
            positive_number(self.misses, MAX_FRAME),
        )

    def accept(self) -> None:
        try:
            draft = self._draft()
        except FormatError as exc:
            self._show_problem(exc.problem)
            return
        if self.panel.editor is not self.editor or self.editor.model is not self.snapshot:
            self._show_problem(issue("programs.rules.stale"))
            return
        problem = self.editor.change_rule(self.original, draft)
        if problem:
            self._show_problem(problem)
            return
        self.panel.select(draft)
        super().accept()


class RulePanel(ProgramPage):
    """One experiment collection, with no independent copy of the saved rules."""

    def __init__(
        self, parent: QWidget, ctx: UiContext, editor: ExperimentEditor, *, monitor: bool
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.editor = editor
        self.monitor = monitor
        self.command_ids: CommandIds | None = None
        self.command_names: CommandNames | None = None
        self.dialog: RuleDialog | None = None
        self.rules = QListWidget(self)
        self.rules.setWordWrap(True)
        self.rules.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rules.currentRowChanged.connect(self.sync)
        self.rules.itemActivated.connect(self._edit)
        self.add = QPushButton(self)
        self.edit = QPushButton(self)
        self.remove = QPushButton(self)
        self.add.clicked.connect(self._add)
        self.edit.clicked.connect(self._edit)
        self.remove.clicked.connect(self._remove)
        self.empty = form_label(self)
        self.locked = form_label(self)
        actions = QHBoxLayout()
        for button in (self.add, self.edit, self.remove):
            actions.addWidget(button)
        layout = self.body
        layout.addLayout(actions)
        layout.addWidget(self.empty)
        layout.addWidget(self.rules, 1)
        layout.addWidget(self.locked)

    @property
    def items(self) -> tuple[Rule, ...]:
        model = self.editor.model
        return model.monitors if self.monitor else model.guards

    @property
    def current(self) -> Rule | None:
        row = self.rules.currentRow()
        return self.items[row] if 0 <= row < len(self.items) else None

    def select(self, item: Rule) -> None:
        self.rules.setCurrentRow(self.items.index(item))

    def _add(self) -> None:
        if self.add.isEnabled():
            self._open(None)

    def _edit(self) -> None:
        if self.current and self.edit.isEnabled():
            self._open(self.current)

    def _open(self, item: Rule | None) -> None:
        if self.dialog is None and self.editor.can_edit_structure():
            self.dialog = RuleDialog(self, item)
            self.dialog.finished.connect(self._closed)
            self.dialog.open()

    def _closed(self) -> None:
        self.dialog = None

    def _remove(self) -> None:
        if self.current:
            self.editor.change_rule(self.current, None)

    def sync(self) -> None:
        free = self.editor.can_edit_structure()
        self.locked.setVisible(not free)
        self.add.setEnabled(
            free and len(self.items) < (MAX_MONITORS if self.monitor else MAX_GUARDS)
        )
        self.edit.setEnabled(free and self.current is not None)
        self.remove.setEnabled(self.edit.isEnabled())
        if not free and self.dialog:
            self.dialog.reject()

    def refresh(self, editor: ExperimentEditor) -> None:
        t = self.ctx.t
        if self.editor is not editor and self.dialog:
            self.dialog.reject()
        self.editor = editor
        row = self.rules.currentRow()
        self.rules.clear()
        for rule in self.items:
            if isinstance(rule, Monitor):
                summary = t(
                    "programs.rules.poll",
                    id=rule.id,
                    role=rule.send.role,
                    command=rule.send.command,
                    period=rule.period_ms,
                )
            else:
                summary = t(
                    "programs.rules.condition",
                    id=rule.id,
                    action=t(_ACTIONS[rule.action]),
                    when=rule.when,
                )
            self.rules.addItem(summary)
        self.rules.setCurrentRow(min(max(0, row), len(self.items) - 1))
        self.empty.setVisible(not self.items)
        self.sync()

    def retranslate(self) -> None:
        t = self.ctx.t
        self.add.setText(t("programs.rules.add"))
        self.edit.setText(t("programs.rules.edit"))
        self.remove.setText(t("programs.rules.remove"))
        self.empty.setText(
            t("programs.rules.empty_monitors") if self.monitor else t("programs.rules.empty_guards")
        )
        self.locked.setText(t("programs.rules.locked"))
        if self.dialog:
            self.dialog.retranslate()
