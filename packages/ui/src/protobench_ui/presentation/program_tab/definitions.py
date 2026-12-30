"""Program roles, variables and series edited as validated, undoable drafts."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QPushButton,
    QWidget,
)

from protobench_ui.application.experiment_editor import Definition, ExperimentEditor
from protobench_storage.formats.descriptors import DAY_LIMIT, ID, INT_MIN, INT_MAX
from protobench_storage.formats.document import FormatError
from protobench_storage.experiment import (
    ParamValue,
    Role,
    Series,
    SeriesSource,
    Variable,
    VariableType,
)
from protobench_storage.experiment_preflight import MAX_ROLES, MAX_VARIABLES, MAX_SERIES
from protobench_core.validation import Issue, issue
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.program_tab.form import (
    ProgramForm,
    ProgramPage,
    form_label,
    positive_number,
)
from protobench_ui.presentation.program_tab.properties import CommandIds
from protobench_ui.presentation.protocol.properties import plain_text

_CATEGORIES = (
    ("programs.definitions.roles", "programs.props.role", MAX_ROLES),
    ("programs.variables", "programs.props.variable", MAX_VARIABLES),
    ("programs.definitions.series", "programs.definitions.single_series", MAX_SERIES),
)
_TYPES = {
    VariableType.INT: "programs.definitions.integer",
    VariableType.FLOAT: "programs.definitions.float",
    VariableType.BOOL: "programs.definitions.boolean",
    VariableType.STRING: "programs.definitions.string",
}


def _editable(parent: QWidget) -> QComboBox:
    field = QComboBox(parent)
    field.setEditable(True)
    field.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return field


def _identifier(field: QComboBox) -> str:
    text = field.currentText()
    if not re.fullmatch(ID, text):
        raise FormatError(issue("programs.definitions.invalid_id", field.objectName()))
    return text


def _line(parent: QWidget, text: str) -> QLineEdit:
    field = QLineEdit(parent)
    # Imported titles and units may exceed the default QLineEdit limit in UTF-16.
    field.setMaxLength(max(field.maxLength(), 2 * len(text)))
    field.setText(text)
    return field


class DefinitionDialog(ProgramForm):
    """Keep drafts private to the dialog, including text in temporarily hidden fields."""

    def __init__(self, panel: DefinitionPanel, original: Definition | None) -> None:
        super().__init__(panel, panel.ctx, original.id if original else "")
        self.panel = panel
        self.editor = panel.editor
        self.snapshot = self.editor.model
        self.original = original
        self.category = panel.category.currentIndex()
        if self.category == 0:
            self._role(original if isinstance(original, Role) else Role(""))
        elif self.category == 1:
            self._variable(original if isinstance(original, Variable) else Variable(""))
        else:
            self._series(original if isinstance(original, Series) else Series(""))
        self.retranslate()
        self.fit_form(26 if self.category == 2 else 20)

    def _role(self, item: Role) -> None:
        self.role_draft = item
        self.title = _line(self, item.title)
        self._row("programs.props.name", self.title)
        self.protocol = _editable(self)
        self.protocol.addItems(self.panel.protocol_ids())
        self.protocol.setCurrentText(item.protocol.id)
        self._row("programs.definitions.protocol", self.protocol)
        self.timeout = QLineEdit(str(item.response_timeout_ms or ""), self)
        self._row("programs.rules.timeout", self.timeout)
        self.hint = form_label(self)
        self.form.addRow(self.hint)

    def _variable(self, item: Variable) -> None:
        self.value_type = QComboBox(self)
        for kind in _TYPES:
            self.value_type.addItem("", kind.value)
        self.value_type.setCurrentIndex(self.value_type.findData(item.type.value))
        self._row("programs.definitions.type", self.value_type)
        self.unit = _line(self, item.unit)
        self._row("programs.variable.unit", self.unit)
        self.initialized = QCheckBox(self)
        self.initialized.setChecked(item.initial is not None)
        self.form.addRow(self.initialized)
        self.value = _line(self, "" if item.initial is None else str(item.initial))
        self._row("programs.definitions.initial", self.value)
        self.string = self._text(
            "programs.definitions.text", item.initial if isinstance(item.initial, str) else ""
        )
        self.boolean = QCheckBox(self)
        self.boolean.setChecked(item.initial is True)
        self.form.addRow(self.boolean)
        self.initialized.toggled.connect(self._value_state)
        self.value_type.currentIndexChanged.connect(self._value_state)
        self._value_state()

    def _value_state(self) -> None:
        kind = VariableType(self.value_type.currentData())
        enabled = self.initialized.isChecked()
        self.form.setRowVisible(
            self.value, enabled and kind in (VariableType.INT, VariableType.FLOAT)
        )
        self.form.setRowVisible(self.string, enabled and kind is VariableType.STRING)
        self.form.setRowVisible(self.boolean, enabled and kind is VariableType.BOOL)

    def _series(self, item: Series) -> None:
        self.title = _line(self, item.title)
        self._row("programs.props.name", self.title)
        self.unit = _line(self, item.unit)
        self._row("programs.variable.unit", self.unit)
        self.source = QComboBox(self)
        self.source.addItems(["", ""])
        self.source.setCurrentIndex(int(bool(item.expression)))
        self._row("programs.definitions.source", self.source)
        self.role = QComboBox(self)
        self.role.addItems([r.id for r in self.snapshot.roles])
        if item.source:
            if self.role.findText(item.source.role) < 0:
                self.role.addItem(item.source.role)
            self.role.setCurrentText(item.source.role)
        self._row("programs.props.role", self.role)
        self.command = _editable(self)
        self._row("programs.props.command", self.command)
        self.field = _editable(self)
        self._row("programs.definitions.field", self.field)
        if item.source:
            self.command.setCurrentText(item.source.command)
            self.field.setCurrentText(item.source.field)
        self._commands()
        self.role.currentIndexChanged.connect(self._commands)
        self.command.currentTextChanged.connect(self._fields)
        self.expression = self._text("programs.definitions.expression", item.expression)
        self.base = QComboBox(self)
        self.base.addItem("", "")
        for series in self.snapshot.series:
            if series.id != item.id or series.id == item.base:
                self.base.addItem(series.id, series.id)
        self.base.setCurrentIndex(self.base.findData(item.base))
        self._row("programs.definitions.base", self.base)
        self.source.currentIndexChanged.connect(self._source_state)
        self._source_state()

    def _commands(self) -> None:
        selected = self.command.currentText()
        with QSignalBlocker(self.command):
            self.command.clear()
            if self.panel.command_ids:
                self.command.addItems(self.panel.command_ids(self.role.currentText()))
            self.command.setCurrentText(selected)
        self._fields()

    def _fields(self) -> None:
        selected = self.field.currentText()
        self.field.clear()
        self.field.addItems(self.panel.fields(self.role.currentText(), self.command.currentText()))
        self.field.setCurrentText(selected)

    def _source_state(self) -> None:
        expression = self.source.currentIndex() == 1
        for widget in (self.role, self.command, self.field):
            self.form.setRowVisible(widget, not expression)
        self.form.setRowVisible(self.expression, expression)
        self.form.setRowVisible(self.base, expression or bool(self.base.currentData()))

    def retranslate(self) -> None:
        super().retranslate()
        t = self.ctx.t
        self.setWindowTitle(t(_CATEGORIES[self.category][1]))
        if self.category == 0:
            self.hint.setText(t("programs.definitions.bind_hint"))
            self.timeout.setPlaceholderText(t("programs.definitions.default_timeout"))
        elif self.category == 1:
            self.initialized.setText(t("programs.definitions.initialized"))
            self.boolean.setText(t("programs.definitions.true"))
            for idx, key in enumerate(_TYPES.values()):
                self.value_type.setItemText(idx, t(key))
        else:
            self.source.setItemText(0, t("programs.definitions.reply"))
            self.source.setItemText(1, t("programs.definitions.expression"))
            self.base.setItemText(0, t("programs.definitions.none"))

    def _initial(self, kind: VariableType) -> ParamValue | None:
        if not self.initialized.isChecked():
            return None
        if kind is VariableType.BOOL:
            return self.boolean.isChecked()
        if kind is VariableType.STRING:
            if isinstance(self.original, Variable) and isinstance(self.original.initial, str):
                if not self.string.document().isModified():
                    return self.original.initial
            return plain_text(self.string)
        text = self.value.text().strip()
        if (
            isinstance(self.original, Variable)
            and kind is self.original.type
            and text == str(self.original.initial)
            and self.original.initial is not None
        ):
            return self.original.initial
        try:
            if kind is VariableType.INT:
                whole = int(text)
                if INT_MIN <= whole <= INT_MAX:
                    return whole
            else:
                value = float(text)
                if math.isfinite(value):
                    return value
        except ValueError:
            pass
        raise FormatError(issue("programs.definitions.invalid_number", self.value.objectName()))

    def _draft(self) -> Definition:
        name = self.identifier.text()
        if self.category == 0:
            timeout = (
                positive_number(self.timeout, DAY_LIMIT) if self.timeout.text().strip() else None
            )
            return replace(
                self.role_draft,
                id=name,
                title=self.title.text(),
                protocol=replace(self.role_draft.protocol, id=_identifier(self.protocol)),
                response_timeout_ms=timeout,
            )
        if self.category == 1:
            kind = VariableType(self.value_type.currentData())
            return Variable(name, kind, self._initial(kind), self.unit.text())
        item = Series(name, self.title.text(), self.unit.text(), base=self.base.currentData())
        if self.source.currentIndex() == 1:
            expression = plain_text(self.expression)
            if isinstance(self.original, Series) and not self.expression.document().isModified():
                expression = self.original.expression
            return replace(item, expression=expression)
        source = SeriesSource(
            self.role.currentText(), _identifier(self.command), _identifier(self.field)
        )
        original = self.original.source if isinstance(self.original, Series) else None
        if original and replace(original, counted_csv=None) == source:
            source = original
        return replace(item, source=source)

    def accept(self) -> None:
        if self.panel.editor is not self.editor or self.editor.model is not self.snapshot:
            self._show_problem(issue("programs.rules.stale"))
            return
        try:
            draft = self._draft()
        except FormatError as exc:
            self._show_problem(exc.problem)
            return
        problem = self.editor.change_definition(self.original, draft)
        if problem:
            self._show_problem(problem)
            return
        self.panel.category.setCurrentIndex(self.category)
        self.panel.records.setCurrentRow(self.panel.items.index(draft))
        super().accept()


class DefinitionPanel(ProgramPage):
    """One category at a time keeps the step inspector usable on small screens."""

    def __init__(
        self,
        parent: QWidget,
        ctx: UiContext,
        editor: ExperimentEditor,
        protocol_ids: Callable[[], tuple[str, ...]],
        fields: Callable[[str, str], tuple[str, ...]],
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.editor = editor
        self.protocol_ids = protocol_ids
        self.fields = fields
        self.command_ids: CommandIds | None = None
        self.dialog: DefinitionDialog | None = None
        self.problem: Issue | None = None
        self.category = QComboBox(self)
        for _ in _CATEGORIES:
            self.category.addItem("")
        self.records = QListWidget(self)
        self.records.setWordWrap(True)
        self.records.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.add = QPushButton(self)
        self.edit = QPushButton(self)
        self.remove = QPushButton(self)
        actions = QHBoxLayout()
        for button in (self.add, self.edit, self.remove):
            actions.addWidget(button)
        self.empty = form_label(self)
        self.error = form_label(self)
        self.error.setProperty("role", "danger")
        self.locked = form_label(self)
        layout = self.body
        layout.addWidget(self.category)
        layout.addLayout(actions)
        layout.addWidget(self.empty)
        layout.addWidget(self.records, 1)
        layout.addWidget(self.error)
        layout.addWidget(self.locked)
        self.add.clicked.connect(lambda: self._open(None))
        self.edit.clicked.connect(self._edit)
        self.remove.clicked.connect(self._remove)
        self.category.currentIndexChanged.connect(self._reset)
        self.records.itemActivated.connect(self._edit)
        self.records.currentRowChanged.connect(self._selection)

    def _selection(self) -> None:
        self.problem = None
        self._error()
        self.sync()

    @property
    def items(self) -> tuple[Definition, ...]:
        model = self.editor.model
        return (model.roles, model.variables, model.series)[self.category.currentIndex()]

    @property
    def current(self) -> Definition | None:
        index = self.records.currentRow()
        return self.items[index] if 0 <= index < len(self.items) else None

    def _edit(self) -> None:
        if self.current and self.edit.isEnabled():
            self._open(self.current)

    def _open(self, item: Definition | None) -> None:
        if self.dialog is None and self.editor.can_edit_structure():
            self.problem = None
            self._error()
            self.dialog = DefinitionDialog(self, item)
            self.dialog.finished.connect(self._closed)
            self.dialog.open()

    def _closed(self) -> None:
        self.dialog = None

    def _remove(self) -> None:
        if self.current:
            self.problem = self.editor.change_definition(self.current, None)
            self._error()

    def _error(self) -> None:
        self.error.setText(self.ctx.issue_text(self.problem) if self.problem else "")
        self.error.setVisible(self.problem is not None)

    def _summary(self, item: Definition) -> str:
        if isinstance(item, Role):
            description = item.protocol.id
        elif isinstance(item, Variable):
            description = self.ctx.t(_TYPES[item.type])
        elif item.source:
            description = f"{item.source.role}.{item.source.command}.{item.source.field}"
        else:
            description = item.expression
        title = item.title if isinstance(item, (Role, Series)) else ""
        name = f"{item.id} ({title})" if title else item.id
        return f"{name} - {description}"

    def sync(self) -> None:
        free = self.editor.can_edit_structure()
        self.locked.setVisible(not free)
        self.add.setEnabled(free and len(self.items) < _CATEGORIES[self.category.currentIndex()][2])
        self.edit.setEnabled(free and self.current is not None)
        self.remove.setEnabled(self.edit.isEnabled())
        if not free and self.dialog:
            self.dialog.reject()

    def _reset(self) -> None:
        self.problem = None
        self._error()
        self.records.setCurrentRow(0)
        self.refresh(self.editor)

    def refresh(self, editor: ExperimentEditor) -> None:
        if self.editor is not editor and self.dialog:
            self.dialog.reject()
        self.editor = editor
        row = self.records.currentRow()
        with QSignalBlocker(self.records):
            self.records.clear()
            self.records.addItems([self._summary(item) for item in self.items])
            self.records.setCurrentRow(min(max(0, row), len(self.items) - 1))
        self.empty.setVisible(not self.items)
        self.records.setAccessibleName(self.category.currentText())
        self.sync()

    def retranslate(self) -> None:
        t = self.ctx.t
        self.category.setAccessibleName(t("programs.definitions.title"))
        for idx, (key, _, _) in enumerate(_CATEGORIES):
            self.category.setItemText(idx, t(key))
        self.add.setText(t("programs.rules.add"))
        self.edit.setText(t("programs.rules.edit"))
        self.remove.setText(t("programs.rules.remove"))
        self.empty.setText(t("programs.definitions.empty"))
        self.locked.setText(t("programs.definitions.locked"))
        self._error()
        if self.dialog:
            self.dialog.retranslate()
