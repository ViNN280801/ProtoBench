"""Shared scrollable editor for named program items."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from protobench_storage.formats.document import FormatError
from protobench_core.validation import Issue, issue
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.protocol.properties import invalid


def form_label(parent: QWidget) -> QLabel:
    label = QLabel(parent)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def positive_number(field: QLineEdit, maximum: int) -> int:
    text = field.text().strip()
    if text.isascii() and text.isdecimal() and len(text) <= len(str(maximum)):
        value = int(text)
        if 1 <= value <= maximum:
            return value
    raise FormatError(issue("programs.rules.number", field.objectName(), maximum=maximum))


class ProgramPage(QScrollArea):
    """Scroll one inspector page while keeping the tab bar within reach."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget(self)
        self.body = QVBoxLayout(content)
        self.body.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.body.setContentsMargins(3, 3, 3, 3)
        self.body.setSpacing(3)
        self.setWidget(content)


class ProgramForm(QDialog):
    def __init__(self, parent: QWidget, ctx: UiContext, identifier: str) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.ctx = ctx
        self.problem: Issue | None = None
        self.rows: dict[str, tuple[QLabel, QWidget]] = {}
        self.form_scroll = QScrollArea(self)
        self.form_scroll.setWidgetResizable(True)
        body = QWidget()
        self.form = QFormLayout(body)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form_scroll.setWidget(body)
        self.identifier = QLineEdit(identifier, self)
        self._row("programs.rules.identifier", self.identifier)
        self.error = form_label(self)
        self.error.setProperty("role", "danger")
        self.ok = QPushButton(self)
        self.ok.setProperty("role", "send")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept)
        self.cancel = QPushButton(self)
        self.cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self.ok)
        buttons.addWidget(self.cancel)
        layout = QVBoxLayout(self)
        layout.addWidget(self.form_scroll, 1)
        layout.addWidget(self.error)
        layout.addLayout(buttons)

    def fit_form(self, lines: int) -> None:
        metrics = self.fontMetrics()
        size = self.screen().availableGeometry().size()
        self.resize(
            min(metrics.averageCharWidth() * 76, size.width() * 9 // 10),
            min(metrics.height() * lines, size.height() * 9 // 10),
        )
        self.identifier.setFocus()

    def _row(self, key: str, field: QWidget) -> None:
        label = form_label(self)
        label.setBuddy(field)
        field.setObjectName(key)
        self.rows[key] = label, field
        self.form.addRow(label, field)

    def _text(self, key: str, value: str) -> QPlainTextEdit:
        field = QPlainTextEdit(self)
        field.setTabChangesFocus(True)
        field.setMinimumHeight(self.fontMetrics().height() * 4)
        field.setPlainText(value)
        self._row(key, field)
        return field

    def retranslate(self) -> None:
        t = self.ctx.t
        self.ok.setText(t("common.ok"))
        self.cancel.setText(t("common.cancel"))
        for key, (label, field) in self.rows.items():
            label.setText(t(key))
            field.setAccessibleName(t(key))
        self._show_problem(self.problem)

    def _show_problem(self, problem: Issue | None) -> None:
        self.problem = problem
        self.error.setVisible(problem is not None)
        for key, (_, field) in self.rows.items():
            bad = problem is not None and problem.path == key
            invalid(field, bad)
            if bad:
                self.form_scroll.ensureWidgetVisible(field)
                field.setFocus()
        if problem:
            self.error.setText(self.ctx.issue_text(problem))
