"""Insert steps in the selected loop or branch without changing the root toolbar."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QMenu, QToolButton, QWidget

from protobench_storage.experiment import IfStep, LoopStep, ParallelStep, StepKind
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.program_tab.labels import KIND_KEYS
from protobench_ui.presentation.program_tab.step_model import StepTreeModel


class BranchTools(QWidget):
    """A separate destination picker and step menu for the current nesting level."""

    def __init__(
        self,
        ctx: UiContext,
        model: StepTreeModel,
        kinds: Sequence[StepKind],
        insert: Callable[[StepKind, str, str], str | None],
        select: Callable[[str], None],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._model = model
        self._insert = insert
        self._select = select
        self._container = ""
        self._ancestor = ""
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.up = QToolButton(self)
        self.up.setObjectName("programs_parent")
        self.up.clicked.connect(self._go_up)
        row.addWidget(self.up)
        self.destination = QComboBox(self)
        self.destination.setObjectName("programs_branch")
        self.destination.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        row.addWidget(self.destination, 1)
        self.add = QToolButton(self)
        self.add.setObjectName("programs_add_inside")
        self.add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu = QMenu(self.add)
        self.add.setMenu(self.menu)
        self.actions_by_kind: dict[StepKind, QAction] = {}
        for kind in kinds:
            action = self.menu.addAction("")
            action.setObjectName(f"programs_inside_{kind.value}")
            action.triggered.connect(partial(self._add, kind))
            self.actions_by_kind[kind] = action
        row.addWidget(self.add)
        self.hide()

    def retranslate(self) -> None:
        t = self._ctx.t
        self.add.setText(t("program_builder.inside"))
        self.add.setAccessibleName(self.add.text())
        self.add.setIcon(self._ctx.icons.icon("add-step"))
        self.add.setToolTip(t("program_builder.inside_hint"))
        self.up.setToolTip(t("program_builder.parent"))
        self.up.setAccessibleName(self.up.toolTip())
        self.up.setIcon(self._ctx.icons.icon("move-up"))
        self.destination.setAccessibleName(t("program_builder.destination"))
        for kind, action in self.actions_by_kind.items():
            action.setText(t(KIND_KEYS[kind]))

    def _go_up(self) -> None:
        if self._ancestor:
            self._select(self._ancestor)

    def _add(self, kind: StepKind, _checked: bool = False) -> None:
        slot = self.destination.currentData()
        if self._container and self.isEnabled() and isinstance(slot, str):
            self._insert(kind, self._container, slot)

    def sync(self, index: QModelIndex) -> None:
        node = self._model.node_at(index)
        self._container = self._ancestor = ""
        self.destination.clear()
        if node is None or node.kind == "cleanup_group" or (node.fixed and node.step):
            self.hide()
            return
        ancestor = node.parent
        branch = node if node.step is None else ancestor
        if branch and branch.kind in ("parallel_branch", "else_branch"):
            ancestor = branch.parent
        if ancestor and ancestor.step:
            self._ancestor = ancestor.step.id
        self.up.setVisible(bool(self._ancestor))
        container = node if isinstance(node.step, (LoopStep, IfStep, ParallelStep)) else ancestor
        if not container or not isinstance(container.step, (LoopStep, IfStep, ParallelStep)):
            self.hide()
            return
        self._container = container.step.id
        self._populate(container.step, container.number)
        if container is not node and branch:
            slot = "else" if branch.kind == "else_branch" else branch.role_id
            self.destination.setCurrentIndex(max(0, self.destination.findData(slot)))
        self.show()

    def _populate(self, step: LoopStep | IfStep | ParallelStep, number: int) -> None:
        t = self._ctx.t
        if isinstance(step, LoopStep):
            targets = [("steps", t("program_builder.loop_target", number=number))]
        elif isinstance(step, IfStep):
            targets = [
                ("then", t("program_builder.then_target", number=number)),
                ("else", t("program_builder.else_target", number=number)),
            ]
        else:
            targets = [
                (branch.id, t("program_builder.parallel_target", number=number, branch=branch.id))
                for branch in step.branches
            ]
        for key, label in targets:
            self.destination.addItem(label, key)
