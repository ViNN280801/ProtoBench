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
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSplitter,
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

    def add_side_pane(self, pane: QWidget) -> None:
        """Put ``pane`` to the right of the table, in a splitter."""
        self.box.removeWidget(self.view)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.addWidget(self.view)
        self.splitter.addWidget(pane)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setChildrenCollapsible(False)
        self.box.insertWidget(self.box.indexOf(self._empty), self.splitter, 1)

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
        self.exchange_list.add_side_pane(self._build_detail())
        self.decode.toggled.connect(self._on_decode)
        self.detail.setVisible(self.decode.isChecked())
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
        self.filter = self._icon_button("exchange_filter")
        self.search = QLineEdit(self)
        self.search.setObjectName("exchange_search")
        self.search.setClearButtonEnabled(True)
        self.clear = QToolButton(self)
        self.clear.setObjectName("exchange_clear")
        self.collapse = QToolButton(self)
        self.collapse.setObjectName("exchange_collapse")
        self.copy = self._icon_button("exchange_copy")
        self.save = self._icon_button("exchange_save")
        self.float = self._icon_button("exchange_float")
        for button in (self.clear, self.collapse):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.clear.clicked.connect(self.clear_log)
        self.collapse.clicked.connect(self._not_implemented)
        row.addWidget(self.scope)
        row.addWidget(self.decode)
        row.addWidget(self.pause)
        row.addWidget(self.filter)
        row.addWidget(self.search, 1)
        row.addWidget(self.copy)
        row.addWidget(self.save)
        row.addWidget(self.clear)
        row.addWidget(self.float)
        row.addWidget(self.collapse)
        return row

    def _icon_button(self, name: str) -> QToolButton:
        """An icon-only tool button that reports "not implemented" (the skeleton)."""
        button = QToolButton(self)
        button.setObjectName(name)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.clicked.connect(self._not_implemented)
        return button

    def _build_detail(self) -> QFrame:
        """The record decoding pane beside the list, shown while decoding is on."""
        self.detail = QFrame(self)
        self.detail.setObjectName("exchange_detail")
        self.detail.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail.setMinimumWidth(self.detail.fontMetrics().averageCharWidth() * 24)
        self.detail_title = QLabel(self.detail)
        self.detail_title.setObjectName("exchange_detail_title")
        self.detail_title.setWordWrap(True)
        self.detail_copy = self._icon_button("exchange_detail_copy")
        self.detail_copy.setParent(self.detail)
        self.detail_hint = QLabel(self.detail)
        self.detail_hint.setObjectName("exchange_detail_hint")
        self.detail_hint.setProperty("role", "muted")
        self.detail_hint.setWordWrap(True)
        self.detail_hint.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        head = QHBoxLayout()
        head.addWidget(self.detail_title, 1)
        head.addWidget(self.detail_copy)
        box = QVBoxLayout(self.detail)
        box.setContentsMargins(4, 2, 4, 2)
        box.addLayout(head)
        box.addWidget(self.detail_hint, 1)
        return self.detail

    def _on_decode(self, on: bool) -> None:
        self.detail.setVisible(on)
        self.view.setColumnHidden(EXCHANGE_COLUMNS.index("decoded"), not on)

    def clear_log(self) -> None:
        """Remove every exchange record, keeping the Events and Problems tabs."""
        self.exchange_list.model.removeRows(0, self.exchange_list.model.rowCount())

    def show_tab(self, index: int) -> None:
        """Open Exchange, Events or Problems and make the dock visible."""
        self.tabs.setCurrentIndex(index)
        self.setVisible(True)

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
        self.pause.setIcon(icons.icon("pause-log"))
        self.pause.setToolTip(t("exchange.pause_tip"))
        self.filter.setIcon(icons.icon("filter"))
        self.filter.setToolTip(t("exchange.filter_tip"))
        self.filter.setAccessibleName(t("exchange.filter"))
        self.copy.setIcon(icons.icon("copy"))
        self.copy.setToolTip(t("exchange.copy_tip"))
        self.copy.setAccessibleName(t("exchange.copy"))
        self.save.setIcon(icons.icon("save-log"))
        self.save.setToolTip(t("exchange.save_tip"))
        self.save.setAccessibleName(t("exchange.save"))
        self.float.setIcon(icons.icon("reset-layout"))
        self.float.setToolTip(t("exchange.float_tip"))
        self.float.setAccessibleName(t("exchange.float"))
        self.detail_title.setText(t("exchange.detail.title"))
        self.detail_hint.setText(t("exchange.detail.hint"))
        self.detail_copy.setIcon(icons.icon("copy"))
        self.detail_copy.setToolTip(t("exchange.detail.copy_tip"))
        self.detail_copy.setAccessibleName(t("exchange.detail.copy"))
        self.search.setPlaceholderText(t("exchange.search_placeholder"))
        self.search.setAccessibleName(t("exchange.search"))
        self.clear.setText(t("exchange.clear"))
        self.clear.setIcon(icons.icon("delete"))
        self.clear.setToolTip(t("exchange.clear_tip"))
        self.collapse.setText(t("exchange.collapse"))
        self.collapse.setIcon(icons.icon("dock-bottom"))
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
