"""Programs area: run bar, step tree-table, properties, operator prompt (UX61-UX64)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QTableView,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from protobench.presentation.context import UiContext

STEP_COLUMNS = ("number", "step", "what", "on_error", "progress")
VARIABLE_COLUMNS = ("name", "value", "unit", "updated")
RUN_BUTTONS = (("run", "run"), ("pause", "pause"), ("stop", "stop"), ("step", "step"))


class ProgramsArea(QWidget):
    """A program is a tree of steps; here only the empty editor."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("programs_area")
        self.buttons: dict[str, QToolButton] = {}
        bar = QHBoxLayout()
        for name, _icon in RUN_BUTTONS:
            run_button = QToolButton(self)
            run_button.setObjectName(f"programs_{name}")
            run_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            run_button.setEnabled(False)
            self.buttons[name] = run_button
            bar.addWidget(run_button)
        self._state = QLabel(self)
        self._state.setProperty("role", "muted")
        bar.addWidget(self._state)
        bar.addStretch(1)
        self.dry_run = QCheckBox(self)
        self.dry_run.setObjectName("programs_dry_run")
        self.follow = QCheckBox(self)
        self.follow.setObjectName("programs_follow")
        self.follow.setChecked(True)
        bar.addWidget(self.dry_run)
        bar.addWidget(self.follow)

        self.prompt = QFrame(self)
        self.prompt.setObjectName("programs_prompt")
        self.prompt.setProperty("role", "banner")
        self.prompt.setFrameShape(QFrame.Shape.StyledPanel)
        self._prompt_title = QLabel(self.prompt)
        font = self._prompt_title.font()
        font.setBold(True)
        self._prompt_title.setFont(font)
        self.prompt_text = QLabel(self.prompt)
        self.prompt_text.setWordWrap(True)
        self.prompt_continue = QPushButton(self.prompt)
        self.prompt_continue.setObjectName("programs_prompt_continue")
        self.prompt_stop = QPushButton(self.prompt)
        self.prompt_stop.setObjectName("programs_prompt_stop")
        for button in (self.prompt_continue, self.prompt_stop):
            button.clicked.connect(self._not_implemented)
        prompt_layout = QHBoxLayout(self.prompt)
        texts = QVBoxLayout()
        texts.addWidget(self._prompt_title)
        texts.addWidget(self.prompt_text)
        prompt_layout.addLayout(texts, 1)
        prompt_layout.addWidget(self.prompt_continue)
        prompt_layout.addWidget(self.prompt_stop)
        self.prompt.setVisible(False)

        self.add_step = QToolButton(self)
        self.add_step.setObjectName("programs_add_step")
        self.add_step.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_step.clicked.connect(self._not_implemented)
        tools = QHBoxLayout()
        tools.addWidget(self.add_step)
        tools.addStretch(1)
        self.steps_model = QStandardItemModel(0, len(STEP_COLUMNS), self)
        self.steps = QTreeView(self)
        self.steps.setObjectName("programs_steps")
        self.steps.setModel(self.steps_model)
        self.steps.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.steps.setRootIsDecorated(True)
        self._empty = QLabel(self)
        self._empty.setProperty("role", "muted")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_add = QPushButton(self)
        self.empty_add.setObjectName("programs_empty_add")
        self.empty_add.clicked.connect(self._not_implemented)
        left = QWidget(self)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addLayout(tools)
        left_layout.addWidget(self.steps, 1)
        left_layout.addWidget(self._empty)
        left_layout.addWidget(self.empty_add, 0, Qt.AlignmentFlag.AlignHCenter)

        self._props_title = QLabel(self)
        self._props_title.setFont(font)
        self._props_hint = QLabel(self)
        self._props_hint.setProperty("role", "muted")
        self._props_hint.setWordWrap(True)
        self._vars_title = QLabel(self)
        self._vars_title.setFont(font)
        self.vars_model = QStandardItemModel(0, len(VARIABLE_COLUMNS), self)
        self.variables = QTableView(self)
        self.variables.setObjectName("programs_variables")
        self.variables.setModel(self.vars_model)
        self.variables.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.variables.verticalHeader().hide()
        self.variables.horizontalHeader().setStretchLastSection(True)
        right = QWidget(self)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(self._props_title)
        right_layout.addWidget(self._props_hint)
        right_layout.addStretch(1)
        right_layout.addWidget(self._vars_title)
        right_layout.addWidget(self.variables)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(left)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        layout = QVBoxLayout(self)
        layout.addLayout(bar)
        layout.addWidget(self.prompt)
        layout.addWidget(self.splitter, 1)
        self.retranslate()

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        icons = self._ctx.icons
        for name, icon in RUN_BUTTONS:
            button = self.buttons[name]
            button.setText(t(f"programs.{name}"))
            button.setIcon(icons.icon(icon))
            button.setToolTip(t("programs.no_steps_reason"))
        self._state.setText(t("programs.state.idle"))
        self.dry_run.setText(t("programs.dry_run"))
        self.follow.setText(t("programs.follow"))
        self._prompt_title.setText(t("programs.prompt.title"))
        self.prompt_continue.setText(t("programs.prompt.continue"))
        self.prompt_stop.setText(t("programs.prompt.stop"))
        self.add_step.setText(t("programs.add_step"))
        self.add_step.setIcon(icons.icon("add-step"))
        self.steps_model.setHorizontalHeaderLabels(
            [t(f"programs.column.{c}") for c in STEP_COLUMNS]
        )
        self.steps.setAccessibleName(t("programs.steps"))
        self._empty.setText(t("programs.empty"))
        self.empty_add.setText(t("programs.add_step"))
        self._props_title.setText(t("programs.props.title"))
        self._props_hint.setText(t("programs.props.hint"))
        self._vars_title.setText(t("programs.variables"))
        self.vars_model.setHorizontalHeaderLabels(
            [t(f"programs.variable.{c}") for c in VARIABLE_COLUMNS]
        )
        self.variables.setAccessibleName(t("programs.variables"))
