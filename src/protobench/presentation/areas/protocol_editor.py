"""Protocol area: command table, properties, frame-blocks strip (UX41-UX46, UX55, UX59)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSplitter,
    QTableView,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench.presentation.context import UiContext

COLUMNS = ("problem", "name", "request", "params", "response", "timeout", "overrides")
STAGES = ("fields", "length_crc", "escaping", "wire")
DIRECTIONS = ("request", "response")


def _muted(parent: QWidget, wrap: bool = True) -> QLabel:
    label = QLabel(parent)
    label.setProperty("role", "muted")
    label.setWordWrap(wrap)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


class BlocksStrip(QFrame):
    """Placeholder of the frame view: stage switch, request/response switch, empty area."""

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.setObjectName("blocks_strip")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._title = QLabel(self)
        font = self._title.font()
        font.setBold(True)
        self._title.setFont(font)
        self.stage_group = QButtonGroup(self)
        self.stage_buttons: dict[str, QRadioButton] = {}
        self.direction_group = QButtonGroup(self)
        self.direction_buttons: dict[str, QRadioButton] = {}
        head = QHBoxLayout()
        head.addWidget(self._title)
        for stage in STAGES:
            button = QRadioButton(self)
            button.setObjectName(f"blocks_stage_{stage}")
            self.stage_group.addButton(button)
            self.stage_buttons[stage] = button
            head.addWidget(button)
        self.stage_buttons["wire"].setChecked(True)
        head.addStretch(1)
        for direction in DIRECTIONS:
            button = QRadioButton(self)
            button.setObjectName(f"blocks_direction_{direction}")
            self.direction_group.addButton(button)
            self.direction_buttons[direction] = button
            head.addWidget(button)
        self.direction_buttons["request"].setChecked(True)
        self._empty = _muted(self)
        self._empty.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        layout.addLayout(head)
        layout.addWidget(self._empty, 1)
        self.retranslate()

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        self._title.setText(t("blocks.title"))
        for stage, button in self.stage_buttons.items():
            button.setText(t(f"blocks.stage.{stage}"))
        for direction, button in self.direction_buttons.items():
            button.setText(t(f"blocks.direction.{direction}"))
        self._empty.setText(t("blocks.empty"))
        self.setAccessibleName(t("blocks.title"))


class ProtocolArea(QWidget):
    """Table left, properties right, frame blocks below (UX41)."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("protocol_area")
        self.add_command = QToolButton(self)
        self.add_command.setObjectName("protocol_add_command")
        self.add_group = QToolButton(self)
        self.add_group.setObjectName("protocol_add_group")
        self.remove = QToolButton(self)
        self.remove.setObjectName("protocol_remove")
        self.remove.setEnabled(False)
        for button in (self.add_command, self.add_group, self.remove):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_command.clicked.connect(self._not_implemented)
        self.add_group.clicked.connect(self._not_implemented)
        self.filter = QLineEdit(self)
        self.filter.setObjectName("protocol_filter")
        self.filter.setClearButtonEnabled(True)
        tools = QHBoxLayout()
        tools.addWidget(self.add_command)
        tools.addWidget(self.add_group)
        tools.addWidget(self.remove)
        tools.addStretch(1)
        tools.addWidget(self.filter)

        self.model = QStandardItemModel(0, len(COLUMNS), self)
        self.table = QTableView(self)
        self.table.setObjectName("protocol_table")
        self.table.setModel(self.model)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self._empty = _muted(self)
        self.empty_add = QPushButton(self)
        self.empty_add.setObjectName("protocol_empty_add")
        self.empty_add.clicked.connect(self._not_implemented)
        self.empty_open = QPushButton(self)
        self.empty_open.setObjectName("protocol_empty_open")
        self.empty_open.clicked.connect(self._not_implemented)
        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(self.empty_add)
        actions.addWidget(self.empty_open)
        actions.addStretch(1)
        left = QWidget(self)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addLayout(tools)
        left_layout.addWidget(self.table, 1)
        left_layout.addWidget(self._empty)
        left_layout.addLayout(actions)

        self.props = QTabWidget(self)
        self.props.setObjectName("protocol_props")
        self._props_hint = _muted(self)
        self._overrides_hint = _muted(self)
        self.props.addTab(self._props_hint, "")
        self.props.addTab(self._overrides_hint, "")
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(left)
        self.splitter.addWidget(self.props)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.blocks = BlocksStrip(ctx, self)
        layout = QVBoxLayout(self)
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.blocks)
        self.retranslate()

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        icons = self._ctx.icons
        self.add_command.setText(t("protocol.add_command"))
        self.add_command.setIcon(icons.icon("add-command"))
        self.add_group.setText(t("protocol.add_group"))
        self.add_group.setIcon(icons.icon("add-group"))
        self.remove.setText(t("protocol.remove"))
        self.remove.setIcon(icons.icon("delete"))
        self.remove.setToolTip(t("protocol.remove_reason"))
        self.filter.setPlaceholderText(t("protocol.filter"))
        self.filter.setAccessibleName(t("protocol.filter"))
        self.model.setHorizontalHeaderLabels(
            ["" if c == "problem" else t(f"protocol.column.{c}") for c in COLUMNS]
        )
        self.model.horizontalHeaderItem(0).setToolTip(t("protocol.column.problem"))
        self.table.setAccessibleName(t("protocol.table"))
        self._empty.setText(t("protocol.empty"))
        self.empty_add.setText(t("protocol.empty_add"))
        self.empty_open.setText(t("protocol.empty_open"))
        self.props.setTabText(0, t("protocol.props.title"))
        self.props.setTabText(1, t("protocol.overrides.title"))
        self._props_hint.setText(t("protocol.props.hint"))
        self._overrides_hint.setText(t("protocol.overrides.hint"))
        self.blocks.retranslate()
