"""Bottom dock of the main window: Exchange, Events, Problems (UX18-UX25, UX60)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTableView,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench.presentation.context import UiContext

EXCHANGE_COLUMNS = ("time", "session", "direction", "client", "bytes", "decoded")
EVENT_COLUMNS = ("time", "source", "message")
PROBLEM_COLUMNS = ("severity", "where", "what")
SCOPES = ("current", "all")


class _EmptyList(QWidget):
    """A table with column headers and the empty-state line under it (UX78)."""

    def __init__(self, column_count: int) -> None:
        super().__init__()
        self.model = QStandardItemModel(0, column_count, self)
        self.view = QTableView(self)
        self.view.setModel(self.model)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.verticalHeader().hide()
        self.view.horizontalHeader().setStretchLastSection(True)
        self._empty = QLabel(self)
        self._empty.setProperty("role", "muted")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.addWidget(self.view, 1)
        self.box.addWidget(self._empty)

    def set_texts(self, headers: list[str], empty: str, name: str) -> None:
        """Header labels, the empty-state line and the accessible name."""
        self.model.setHorizontalHeaderLabels(headers)
        self._empty.setText(empty)
        self.view.setAccessibleName(name)


class ExchangeDock(QDockWidget):
    """Window-level dock with the byte log, channel and program events, and problems."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("exchange_dock")
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("exchange_tabs")
        self.exchange_list = _EmptyList(len(EXCHANGE_COLUMNS))
        self.view = self.exchange_list.view
        self.view.setObjectName("exchange_view")
        self.view.setColumnHidden(EXCHANGE_COLUMNS.index("client"), True)
        self.events_list = _EmptyList(len(EVENT_COLUMNS))
        self.problems_list = _EmptyList(len(PROBLEM_COLUMNS))
        self.exchange_list.box.insertLayout(0, self._build_toolbar())
        self.tabs.addTab(self.exchange_list, "")
        self.tabs.addTab(self.events_list, "")
        self.tabs.addTab(self.problems_list, "")
        self.setWidget(self.tabs)
        self.retranslate()

    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.scope = QComboBox(self)
        self.scope.setObjectName("exchange_scope")
        for scope in SCOPES:
            self.scope.addItem("", scope)
        self.decode = QCheckBox(self)
        self.decode.setObjectName("exchange_decode")
        self.decode.setChecked(True)
        self.pause = QToolButton(self)
        self.pause.setObjectName("exchange_pause")
        self.pause.setCheckable(True)
        self.pause.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.search = QLineEdit(self)
        self.search.setObjectName("exchange_search")
        self.search.setClearButtonEnabled(True)
        self.clear = QToolButton(self)
        self.clear.setObjectName("exchange_clear")
        self.collapse = QToolButton(self)
        self.collapse.setObjectName("exchange_collapse")
        for button in (self.clear, self.collapse):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.clicked.connect(self._not_implemented)
        row.addWidget(self.scope)
        row.addWidget(self.decode)
        row.addWidget(self.pause)
        row.addWidget(self.search, 1)
        row.addWidget(self.clear)
        row.addWidget(self.collapse)
        return row

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        icons = self._ctx.icons
        self.setWindowTitle(t("exchange.title"))
        self.tabs.setTabText(0, t("exchange.title"))
        self.tabs.setTabText(1, t("events.title"))
        self.tabs.setTabText(2, t("problems.title"))
        for index, scope in enumerate(SCOPES):
            self.scope.setItemText(index, t(f"exchange.scope.{scope}"))
        self.scope.setAccessibleName(t("exchange.scope.label"))
        self.scope.setToolTip(t("exchange.scope.label"))
        self.decode.setText(t("exchange.decode"))
        self.decode.setToolTip(t("exchange.decode_tip"))
        self.pause.setText(t("exchange.pause"))
        self.pause.setIcon(icons.icon("pause"))
        self.pause.setToolTip(t("exchange.pause_tip"))
        self.search.setPlaceholderText(t("exchange.search_placeholder"))
        self.search.setAccessibleName(t("exchange.search"))
        self.clear.setText(t("exchange.clear"))
        self.clear.setIcon(icons.icon("trash"))
        self.clear.setToolTip(t("exchange.clear_tip"))
        self.collapse.setText(t("exchange.collapse"))
        self.collapse.setIcon(icons.icon("chevron-down"))
        self.collapse.setToolTip(t("exchange.collapse_tip"))
        self.exchange_list.set_texts(
            [t(f"exchange.column.{c}") for c in EXCHANGE_COLUMNS],
            t("exchange.empty"),
            t("exchange.title"),
        )
        self.events_list.set_texts(
            [t(f"events.column.{c}") for c in EVENT_COLUMNS], t("events.empty"), t("events.title")
        )
        self.problems_list.set_texts(
            [t(f"problems.column.{c}") for c in PROBLEM_COLUMNS],
            t("problems.empty"),
            t("problems.title"),
        )
