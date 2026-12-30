"""Tree-table model for program steps with loop/if indents and fixed cleanup rows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import overload
from typing import Any, Callable, cast

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QObject, QPersistentModelIndex, Qt
from PySide6.QtGui import QBrush, QFont, QPalette
from PySide6.QtWidgets import QApplication

from protobench_storage.experiment import (
    ExperimentDocument,
    IfStep,
    LoopStep,
    OnError,
    FaultAction,
    ParallelStep,
    SendStep,
    Step,
)
from protobench_ui.presentation.connection.device_text import literal_tooltip
from protobench_ui.presentation.program_tab.labels import (
    KIND_KEYS,
    TFunc,
    blank_t,
    on_error_text,
    step_summary,
)

STEP_COLUMNS = ("number", "step", "what", "on_error", "progress")
STEP_ID_ROLE = Qt.ItemDataRole.UserRole + 1
STEP_FIXED_ROLE = Qt.ItemDataRole.UserRole + 2
_ROOT_INDEX = QModelIndex()


def _node_list() -> list[_Node]:
    return []


@dataclass(eq=False)
class _Node:
    kind: str  # step | cleanup_group | else_branch
    step: Step | None = None
    role_id: str = ""
    fixed: bool = False
    number: int = 0
    row: int = 0
    children: list[_Node] = field(default_factory=_node_list)
    parent: _Node | None = field(default=None, repr=False, compare=False)


class StepTreeModel(QAbstractItemModel):
    """Displays program steps as a tree plus one fixed cleanup block per role."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._t: TFunc = blank_t
        self._root = _Node(kind="root")
        self._flat: list[_Node] = []
        self._by_step_id: dict[str, _Node] = {}
        self._program_step_ids: set[str] = set()
        self._editability: tuple[bool, ...] = ()
        self._default_action = "hold"
        self._current_id = ""
        self._done_ids: frozenset[str] = frozenset()
        self._loop_counts: dict[str, tuple[int, int | None]] = {}
        self._issues: dict[str, str] = {}
        self._cleanup_active = False
        self._can_edit_error: Callable[[str], bool] = lambda _sid: False
        self._on_edit_error: Callable[[str, OnError], bool] = lambda _sid, _oe: False
        self._headers: list[str] = []

    def set_translator(
        self,
        t: TFunc,
        default_action: str,
        headers: list[str],
        *,
        can_edit_error: Callable[[str], bool] | None = None,
        on_edit_error: Callable[[str, OnError], bool] | None = None,
    ) -> None:
        self._t = t
        self._default_action = default_action
        self._headers = headers
        if can_edit_error is not None:
            self._can_edit_error = can_edit_error
            self._editability = self._compute_editability()
        if on_edit_error is not None:
            self._on_edit_error = on_edit_error
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(STEP_COLUMNS) - 1)
        self.layoutChanged.emit()

    def retranslate(self, t: TFunc, default_action: str, headers: list[str]) -> None:
        self.set_translator(t, default_action, headers)

    def set_document(self, document: ExperimentDocument) -> None:
        self._default_action = document.fault_policy.on_step_error.value
        self.beginResetModel()
        self._current_id = ""
        self._done_ids = frozenset()
        self._loop_counts = {}
        self._cleanup_active = False
        self._root = _Node(kind="root")
        counter = [0]
        for step in document.program:
            node = self._make_node(step, self._root, counter)
            node.row = len(self._root.children)
            self._root.children.append(node)
        for role in document.roles:
            if role.cleanup is not None:
                group = _Node(kind="cleanup_group", role_id=role.id, fixed=True, parent=self._root)
                for child in role.cleanup.steps:
                    group.children.append(
                        _Node(
                            kind="step",
                            step=child,
                            role_id=role.id,
                            fixed=True,
                            number=0,
                            row=len(group.children),
                            parent=group,
                        )
                    )
                group.row = len(self._root.children)
                self._root.children.append(group)
        self._flat = self._collect_nodes(self._root)
        for parent_node in [self._root, *self._flat]:
            for row, child_node in enumerate(parent_node.children):
                child_node.row = row
        self._by_step_id = {}
        for node in self._flat:
            if node.step is not None:
                self._by_step_id.setdefault(node.step.id, node)
        self._program_step_ids = {
            node.step.id for node in self._flat if node.step is not None and not node.fixed
        }
        self._editability = self._compute_editability()
        self.endResetModel()

    def _collect_nodes(self, root: _Node) -> list[_Node]:
        out: list[_Node] = []

        def walk(n: _Node) -> None:
            for child in n.children:
                out.append(child)
                walk(child)

        walk(root)
        return out

    def _make_node(self, step: Step, parent: _Node, counter: list[int]) -> _Node:
        counter[0] += 1
        node = _Node(kind="step", step=step, fixed=False, number=counter[0], parent=parent)
        if isinstance(step, LoopStep):
            node.children = [self._make_node(s, node, counter) for s in step.steps]
        elif isinstance(step, IfStep):
            node.children = [self._make_node(s, node, counter) for s in step.then_steps]
            if step.else_steps:
                branch = _Node(kind="else_branch", fixed=True, row=len(node.children), parent=node)
                branch.children = [self._make_node(s, branch, counter) for s in step.else_steps]
                node.children.append(branch)
        elif isinstance(step, ParallelStep):
            for b in step.branches:
                branch = _Node(
                    kind="parallel_branch",
                    role_id=b.id,
                    fixed=True,
                    row=len(node.children),
                    parent=node,
                )
                branch.children = [self._make_node(s, branch, counter) for s in b.steps]
                node.children.append(branch)
        return node

    def set_run_progress(
        self,
        current_id: str,
        done_ids: frozenset[str],
        loop_counts: dict[str, tuple[int, int | None]],
        *,
        cleanup_active: bool = False,
    ) -> None:
        if (
            current_id == self._current_id
            and done_ids == self._done_ids
            and loop_counts == self._loop_counts
            and cleanup_active == self._cleanup_active
        ):
            return
        old_current = self._current_id
        old_done = self._done_ids
        old_loops = self._loop_counts
        self._current_id = current_id
        self._done_ids = done_ids
        self._loop_counts = loop_counts
        self._cleanup_active = cleanup_active
        roles = [
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.FontRole,
            Qt.ItemDataRole.BackgroundRole,
        ]
        last_col = len(STEP_COLUMNS) - 1
        for node in self._flat:
            step = node.step
            if step is None:
                continue
            sid = step.id
            if (
                sid != old_current
                and sid != current_id
                and (sid in old_done) == (sid in done_ids)
                and old_loops.get(sid) == loop_counts.get(sid)
                and (sid in old_loops) == (sid in loop_counts)
            ):
                continue
            top = self._index_of(node, 0)
            if top.isValid():
                self.dataChanged.emit(top, self._index_of(node, last_col), roles)

    def _compute_editability(self) -> tuple[bool, ...]:
        return tuple(
            self._can_edit_error(node.step.id)
            for node in self._flat
            if node.step is not None and not node.fixed
        )

    def has_program_step(self, step_id: str) -> bool:
        return step_id in self._program_step_ids

    def emit_error_flags_changed(self) -> None:
        current = self._compute_editability()
        if current == self._editability:
            return
        self._editability = current
        if not self._root.children:
            return
        top = self.index(0, 3)
        bottom = self.index(len(self._root.children) - 1, 3)
        self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.DisplayRole])

    def set_step_issues(self, issues: dict[str, str]) -> None:
        updated = dict(issues)
        if updated == self._issues:
            return
        self._issues = updated
        if not self._root.children:
            return
        self.dataChanged.emit(
            self.index(0, 0),
            self.index(len(self._root.children) - 1, len(STEP_COLUMNS) - 1),
        )

    def node_at(self, index: QModelIndex | QPersistentModelIndex) -> _Node | None:
        if not index.isValid():
            return None
        return cast("_Node | None", index.internalPointer())

    def step_id_at(self, index: QModelIndex) -> str:
        node = self.node_at(index)
        return node.step.id if node is not None and node.step is not None else ""

    def index_of_step(self, step_id: str, column: int = 0) -> QModelIndex:
        node = self._by_step_id.get(step_id)
        return self._index_of(node, column) if node is not None else QModelIndex()

    def _index_of(self, node: _Node, column: int) -> QModelIndex:
        parent = node.parent
        if parent is None:
            return QModelIndex()
        parent_index = QModelIndex() if parent is self._root else self._index_of(parent, 0)
        return self.index(node.row, column, parent_index)

    def columnCount(  # noqa: N802
        self, parent: QModelIndex | QPersistentModelIndex = _ROOT_INDEX
    ) -> int:
        return len(STEP_COLUMNS)

    def rowCount(  # noqa: N802
        self, parent: QModelIndex | QPersistentModelIndex = _ROOT_INDEX
    ) -> int:
        if not parent.isValid():
            return len(self._root.children)
        node = self.node_at(parent)
        if node is None or parent.column() != 0:
            return 0
        return len(node.children)

    def index(
        self,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex = _ROOT_INDEX,
    ) -> QModelIndex:
        if row < 0 or column < 0 or column >= len(STEP_COLUMNS):
            return QModelIndex()
        if not parent.isValid():
            children = self._root.children
        else:
            pnode = self.node_at(parent)
            if pnode is None or parent.column() != 0:
                return QModelIndex()
            children = pnode.children
        if row >= len(children):
            return QModelIndex()
        return self.createIndex(row, column, children[row])

    @overload
    def parent(self) -> QObject: ...

    @overload
    def parent(self, index: QModelIndex | QPersistentModelIndex) -> QModelIndex: ...

    def parent(  # noqa: N802
        self, index: QModelIndex | QPersistentModelIndex | None = None
    ) -> Any:
        if index is None:
            return super().parent()
        node = self.node_at(index)
        if node is None or node.parent is None or node.parent is self._root:
            return QModelIndex()
        return self._index_of(node.parent, 0)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        node = self.node_at(index)
        if node is None:
            return None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return self._display(node, index.column())
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(node)
        if role == Qt.ItemDataRole.FontRole:
            return self._font_for(node)
        if role == Qt.ItemDataRole.BackgroundRole:
            return self._brush_for(node)
        if role == Qt.ItemDataRole.UserRole:
            return KIND_KEYS.get(node.step.kind) if node.step is not None else None
        if role == STEP_ID_ROLE:
            return node.step.id if node.step is not None else ""
        if role == STEP_FIXED_ROLE:
            return node.fixed
        return None

    def _tooltip(self, node: _Node) -> str:
        if node.step is None:
            return literal_tooltip(self._display(node, 2) or self._display(node, 1))
        tip = step_summary(node.step, self._t)
        issue_text = self._issues.get(node.step.id)
        text = f"{tip}\n{issue_text}" if issue_text else tip
        return literal_tooltip(text)

    def _font_for(self, node: _Node) -> QFont | None:
        if node.step is not None and node.step.id == self._current_id:
            font = QFont()
            font.setBold(True)
            return font
        return None

    def _brush_for(self, node: _Node) -> QBrush | None:
        if node.step is not None and node.step.id == self._current_id:
            app = QApplication.instance()
            if isinstance(app, QApplication):
                color = app.palette().color(QPalette.ColorRole.Highlight)
                color.setAlpha(48)
                return QBrush(color)
        return None

    def _display(self, node: _Node, col: int) -> str:
        if col == 0:
            return str(node.number) if node.kind == "step" and not node.fixed else ""
        if col == 1:
            return self._label_col(node)
        if col == 2:
            return self._what_col(node)
        if col == 3:
            return self._error_col(node)
        if col == 4:
            return self._progress_col(node)
        return ""

    def _label_col(self, node: _Node) -> str:
        if node.kind == "cleanup_group":
            return self._t("programs.cleanup.block")
        if node.kind == "else_branch":
            return self._t("programs.branch.else")
        if node.kind == "parallel_branch":
            base = self._t("programs.branch.parallel")
            return f"{base} {node.role_id}" if node.role_id else base
        if node.step is None:
            return ""
        label = self._t(KIND_KEYS[node.step.kind])
        if isinstance(node.step, SendStep) and node.step.send.role:
            return f"{label} [{node.step.send.role}]"
        return label

    def _what_col(self, node: _Node) -> str:
        if node.kind == "cleanup_group":
            return self._t("programs.cleanup.fixed_note")
        if node.step is None:
            return ""
        return step_summary(node.step, self._t)

    def _error_col(self, node: _Node) -> str:
        if node.step is None:
            return ""
        action = FaultAction.HOLD if self._default_action == "hold" else FaultAction.STOP
        return on_error_text(node.step.on_error, action, self._t)

    def _progress_col(self, node: _Node) -> str:
        step = node.step
        if step is None or node.kind == "cleanup_group":
            return ""
        if step.id == self._current_id:
            return self._t(
                "programs.progress.cleanup" if node.fixed else "programs.progress.current"
            )
        if step.id in self._done_ids:
            return self._t("programs.progress.done")
        if step.id in self._loop_counts:
            done, total = self._loop_counts[step.id]
            if total is not None:
                return self._t("programs.progress.iter", done=done, count=total)
        return ""

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        base = super().flags(index)
        node = self.node_at(index)
        if node is None:
            return Qt.ItemFlag.NoItemFlags
        result = base | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if (
            not node.fixed
            and index.column() == 3
            and self._can_edit_error(node.step.id if node.step else "")
        ):
            result |= Qt.ItemFlag.ItemIsEditable
        return result

    def setData(  # noqa: N802
        self,
        index: QModelIndex | QPersistentModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        node = self.node_at(index)
        if node is None or node.fixed or index.column() != 3 or role != Qt.ItemDataRole.EditRole:
            return False
        try:
            if isinstance(value, OnError):
                policy = value
            elif isinstance(value, str):
                policy = OnError(value)
            else:
                policy = OnError(list(OnError)[int(value)])
        except (ValueError, KeyError, IndexError, TypeError):
            return False
        step_id = node.step.id if node.step is not None else ""
        if not self._on_edit_error(step_id, policy):
            return False
        idx3 = self._index_of(node, 3)
        self.dataChanged.emit(idx3, idx3, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole])
        return True

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and 0 <= section < len(self._headers)
        ):
            return self._headers[section]
        return super().headerData(section, orientation, role)
