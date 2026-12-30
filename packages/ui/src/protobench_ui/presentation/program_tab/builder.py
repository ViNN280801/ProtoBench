"""Name a new program and optionally choose a request from the current protocol."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.edits import EditCommand
from protobench_ui.application.experiment_editor import ExperimentEditor
from protobench_storage.experiment import (
    ExperimentDocument,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
)
from protobench_frames.model.protocol import Protocol
from protobench_ui.presentation.context import UiContext


@dataclass(frozen=True, slots=True)
class ProgramSource:
    """Authoring metadata only. A protocol draft is never a live session."""

    protocol_id: str
    title: str
    protocol: Protocol
    names: Mapping[str, str] = field(default_factory=dict[str, str])

    def labels(self, *, requests_only: bool = True) -> dict[str, str]:
        requests = {
            cmd.id: self.names.get(cmd.id, "").strip() or cmd.id
            for cmd in self.protocol.commands
            if not requests_only or cmd.opens_request
        }
        counts = Counter(requests.values())
        return {
            key: name
            if name == key or (counts[name] == 1 and name not in requests)
            else f"{name} ({key})"
            for key, name in requests.items()
        }

    def document(self, name: str, first_command: str = "") -> ExperimentDocument:
        role = Role(
            id="device",
            title=self.title,
            protocol=ProtocolRef(self.protocol_id),
            response_timeout_ms=self.protocol.settings.timing.response_timeout_ms or 1000,
        )
        return ExperimentDocument(
            id="p" + uuid4().hex[:31],
            name=name,
            roles=(role,),
            program=(
                (SendStep(id="first", send=SendSpec(role=role.id, command=first_command)),)
                if first_command
                else ()
            ),
        )


class NewProgramDialog(QDialog):
    def __init__(self, ctx: UiContext, source: ProgramSource, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("programs_new_dialog")
        self._ctx = ctx
        self._source = source
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(9)
        self.protocol_label = QLabel(self)
        self.protocol_label.setTextFormat(Qt.TextFormat.PlainText)
        self.protocol_label.setWordWrap(True)
        self.protocol_label.setProperty("role", "heading")
        layout.addWidget(self.protocol_label)
        self.name_label = QLabel(self)
        self.name = QLineEdit(self)
        self.name.setObjectName("programs_new_name")
        self.name.setMaxLength(120)
        self.name.setClearButtonEnabled(True)
        self.name_label.setBuddy(self.name)
        layout.addWidget(self.name_label)
        layout.addWidget(self.name)
        self.command_label = QLabel(self)
        self.command = QComboBox(self)
        self.command.setObjectName("programs_new_command")
        self.command.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.command_label.setBuddy(self.command)
        self.command.addItem("", "")
        for key, label in source.labels().items():
            self.command.addItem(label, key)
        self.command.setEnabled(self.command.count() > 1)
        layout.addWidget(self.command_label)
        layout.addWidget(self.command)
        self.hint = QLabel(self)
        self.hint.setProperty("role", "muted")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.cancel_button = QPushButton(self)
        self.cancel_button.clicked.connect(self.reject)
        self.create_button = QPushButton(self)
        self.create_button.setObjectName("programs_new_create")
        self.create_button.setProperty("role", "send")
        self.create_button.setDefault(True)
        self.create_button.setEnabled(False)
        self.name.textChanged.connect(self._validate)
        self.create_button.clicked.connect(self.accept)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.create_button)
        layout.addLayout(buttons)
        self.retranslate()
        unsubscribe = ctx.translator.subscribe(lambda _: self.retranslate())
        self.finished.connect(unsubscribe)
        self.destroyed.connect(unsubscribe)
        self.resize(self.fontMetrics().averageCharWidth() * 54, self.sizeHint().height())
        self.name.setFocus()

    def _validate(self, value: str) -> None:
        self.create_button.setEnabled(bool(value.strip()) and bool(self._source.protocol_id))

    def retranslate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("program_builder.new"))
        self.name_label.setText(t("program_builder.name"))
        self.name.setPlaceholderText(t("program_builder.placeholder"))
        self.protocol_label.setText(
            t("program_builder.protocol", name=self._source.title or self._source.protocol_id)
        )
        self.command_label.setText(t("program_builder.first"))
        self.command.setItemText(0, t("program_builder.blank"))
        if not self._source.protocol_id:
            self.hint.setText(t("program_builder.invalid"))
        elif self.command.count() == 1:
            self.hint.setText(t("program_builder.no_commands"))
        else:
            self.hint.setText(t("program_builder.hint"))
        self.create_button.setText(t("program_builder.create"))
        self.cancel_button.setText(t("common.cancel"))

    def new_editor(self) -> ExperimentEditor:
        # Keep creation outside the undo stack, but treat the named draft as unsaved.
        editor = ExperimentEditor()
        model = self._source.document(self.name.text().strip(), self.command.currentData())
        EditCommand(
            editor.document,
            replace(model, app_version=editor.model.app_version),
            "program_builder.new",
        ).redo()
        return editor
