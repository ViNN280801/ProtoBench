"""Bottom dock of the main window: Exchange, Events, Problems (UX18-UX25, UX60)."""

from __future__ import annotations

from collections.abc import Callable

from functools import partial
from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtWidgets import QMenu, QHeaderView, QApplication
from protobench_ui.application.settings import monitor
from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.keys import SettingKey
from protobench_observation.exchange import Exchange, VIEWS
from protobench_ui.presentation.areas.capture import CaptureControls
from protobench_ui.presentation.areas.log_time_picker import LogClock
from protobench_ui.presentation.areas.records import Records, EXCHANGE_COLUMNS
from protobench_ui.presentation.settings_window import PathLabel
from PySide6.QtGui import QHideEvent, QMouseEvent, QPaintEvent, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QRubberBand,
    QScrollArea,
    QTableView,
    QTabBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import PanelSplitter, paint_grip


EVENT_COLUMNS = ("time", "source", "message")
PROBLEM_COLUMNS = ("severity", "where", "what")
SCOPES = ("current", "all")


class ExchangeWindow(QMainWindow):
    """The native dock separator belongs to the window hosting the exchange."""

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("desktop_workspace")
        center = QWidget(self)
        self.setCentralWidget(center)
        self.content = QVBoxLayout(center)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(0)
        self.exchange = ExchangeDock(ctx, self)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.exchange)
        self.exchange.reset_height()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.isSeparator(event.position().toPoint())
            and self.dockWidgetArea(self.exchange) == Qt.DockWidgetArea.BottomDockWidgetArea
        ):
            self.exchange.reset_height()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _ExpandGrip(QWidget):
    """Keep the collapsed strip under the mouse until the upward drag ends."""

    def __init__(self, dock: ExchangeDock) -> None:
        super().__init__(dock.strip)
        self._dock = dock
        self._start: int | None = None
        self._line: QRubberBand | None = None
        self.setObjectName("exchange_grip")
        self.setFixedHeight(max(6, self.fontMetrics().height() // 2))
        self.setCursor(Qt.CursorShape.SplitVCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, event: QPaintEvent) -> None:
        paint_grip(self, vertical=False)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = event.globalPosition().toPoint().y()
            event.accept()
            return
        super().mousePressEvent(event)

    def _target(self, event: QMouseEvent, window: QMainWindow) -> int:
        center = window.centralWidget()
        bottom = center.geometry().bottom() + 1
        height = bottom - window.mapFromGlobal(event.globalPosition().toPoint()).y()
        available = bottom - center.minimumSizeHint().height() - self.height()
        return max(self._dock.minimumSizeHint().height(), min(available, height))

    def _dragging(self, event: QMouseEvent) -> bool:
        if self._start is None:
            return False
        distance = self._start - event.globalPosition().toPoint().y()
        return distance >= QApplication.startDragDistance()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        window = self._dock.parentWidget()
        if self._dragging(event) and isinstance(window, QMainWindow):
            if self._line is None:
                self._line = QRubberBand(QRubberBand.Shape.Line, window)
            top = window.centralWidget().geometry().bottom() - self._target(event, window)
            self._line.setGeometry(0, top, window.width(), self.height())
            self._line.show()
        elif self._line is not None:
            self._line.hide()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        window = self._dock.parentWidget()
        if event.button() == Qt.MouseButton.LeftButton and isinstance(window, QMainWindow):
            if self._dragging(event):
                height = self._target(event, window)
                self._dock.restore_panel()
                window.resizeDocks([self._dock], [height], Qt.Orientation.Vertical)
            self._clear()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dock.restore_panel()
            self._dock.reset_height()

    def hideEvent(self, event: QHideEvent) -> None:
        self._clear()
        super().hideEvent(event)

    def _clear(self) -> None:
        self._start = None
        if self._line is not None:
            self._line.hide()
            self._line.deleteLater()
            self._line = None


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
        self.view.setShowGrid(False)
        self.view.setAlternatingRowColors(True)
        self.view.horizontalHeader().setStretchLastSection(True)
        self._empty = QLabel(self)
        self.empty = self._empty
        self._empty.setProperty("role", "muted")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(9, 4, 9, 6)
        self.box.addWidget(self.view, 1)
        self.box.addWidget(self._empty)

    def remember_widths(self, settings: Settings, keys: tuple[SettingKey[int], ...]) -> None:
        """Bind the adjustable columns, leaving the last one free to fill the viewport."""
        header = self.view.horizontalHeader()
        restoring = False

        def save(index: int, _old: int, width: int) -> None:
            if not restoring and 0 <= index < len(keys) and width > 0:
                settings.set(keys[index], min(width, monitor.MAX_COLUMN_WIDTH))

        def restore(name: str) -> None:
            nonlocal restoring
            for index, key in enumerate(keys):
                if key.name != name:
                    continue
                width = settings.get(key) or header.defaultSectionSize()
                if header.sectionSize(index) == width:
                    return
                restoring = True
                try:
                    header.resizeSection(index, width)
                finally:
                    restoring = False

        for key in keys:
            restore(key.name)
        header.sectionResized.connect(save)
        self.destroyed.connect(settings.subscribe(restore))

    def add_side_pane(self, pane: QWidget) -> None:
        """Put ``pane`` to the right of the table, in a splitter."""
        self.box.removeWidget(self.view)
        self.splitter = PanelSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setObjectName("exchange_splitter")
        self.view.setMinimumWidth(20 * self.view.fontMetrics().height())
        self.splitter.addWidget(self.view)
        self.splitter.addWidget(pane)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.reset_requested.connect(partial(self.set_detail_percent, 25))
        self.splitter.splitterMoved.connect(self._remember_detail)
        self.set_detail_percent(25)
        self.box.insertWidget(self.box.indexOf(self._empty), self.splitter, 1)

    def set_detail_percent(self, percent: int) -> None:
        self.detail_percent = percent
        self.splitter.set_percent(100 - percent)

    def _remember_detail(self) -> None:
        # Keep the user's ratio even if the pane is hidden or constrained at the next save.
        table, detail = self.splitter.sizes()
        if table and detail:
            self.detail_percent = max(1, min(95, round(100 * detail / (table + detail))))

    def set_texts(self, headers: list[str], empty: str, name: str) -> None:
        """Header labels, the empty-state line and the accessible name."""
        self.model.setHorizontalHeaderLabels(headers)
        self._empty.setText(empty)
        self.view.setAccessibleName(name)


class _ExchangePages(QScrollArea):
    """Allow a narrow side dock to scroll its tools without shrinking the table rows."""

    def __init__(self, tabs: QTabWidget) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setWidget(tabs)
        self.viewport().setAutoFillBackground(False)
        tabs.setAutoFillBackground(False)

    def minimumSizeHint(self) -> QSize:
        height = self.widget().minimumSizeHint().height()
        return QSize(super().minimumSizeHint().width(), height)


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
        del on_not_implemented
        self.setObjectName("exchange_dock")
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("exchange_tabs")
        self.exchange_list = _EmptyList(len(EXCHANGE_COLUMNS))
        self.view = self.exchange_list.view
        self.view.setObjectName("exchange_view")
        self.view.setColumnHidden(EXCHANGE_COLUMNS.index("client"), True)
        self.events_list = _EmptyList(len(EVENT_COLUMNS))
        self.problems_list = _EmptyList(len(PROBLEM_COLUMNS))
        self.events_list.remember_widths(ctx.settings, monitor.EVENT_WIDTHS)
        self.problems_list.remember_widths(ctx.settings, monitor.PROBLEM_WIDTHS)
        self.exchange_list.box.insertLayout(0, self._build_toolbar())
        self.exchange_list.add_side_pane(self._build_detail())
        self.decode.toggled.connect(self._on_decode)
        self.detail.setVisible(self.decode.isChecked())
        self.tabs.addTab(self.exchange_list, "")
        self.tabs.addTab(self.events_list, "")
        self.tabs.addTab(self.problems_list, "")
        self.setWidget(_ExchangePages(self.tabs))
        self._build_header()
        self._install()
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

        row.addWidget(self.scope)
        row.addWidget(self.decode)
        row.addWidget(self.pause)
        row.addWidget(self.filter)
        row.addWidget(self.search, 1)
        row.addWidget(self.copy)
        row.addWidget(self.save)
        row.addWidget(self.clear)
        return row

    def _build_header(self) -> None:
        # Leave the space between the tabs and actions free for native dock dragging.
        header = QFrame(self)
        header.setObjectName("exchange_header")
        row = QHBoxLayout(header)
        row.setContentsMargins(9, 4, 9, 4)
        row.setSpacing(4)
        self.sections = QTabBar(header)
        self.sections.setObjectName("exchange_sections")
        self.sections.setDrawBase(False)
        self.sections.setExpanding(False)
        for _ in range(self.tabs.count()):
            self.sections.addTab("")
        self.tabs.tabBar().hide()
        self.sections.currentChanged.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self.sections.setCurrentIndex)
        row.addWidget(self.sections)
        row.addStretch()
        self.close_button = self._icon_button("exchange_close")
        self.close_button.clicked.connect(self.close)
        row.addWidget(self.float)
        row.addWidget(self.collapse)
        row.addWidget(self.close_button)
        self.setTitleBarWidget(header)

    def _icon_button(self, name: str) -> QToolButton:
        """An icon-only tool button with a translated accessible label."""
        button = QToolButton(self)
        button.setObjectName(name)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)

        return button

    def _build_detail(self) -> QFrame:
        """The record decoding pane beside the list, shown while decoding is on."""
        self.detail = QFrame(self)
        self.detail.setObjectName("exchange_detail")
        self.detail.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail.setMinimumWidth(self.detail.fontMetrics().averageCharWidth() * 46)
        self.detail_title = QLabel(self.detail)
        self.detail_title.setObjectName("exchange_detail_title")
        self.detail_title.setProperty("role", "heading")
        self.detail_title.setWordWrap(True)
        self.detail_copy = self._icon_button("exchange_detail_copy")
        self.detail_copy.setParent(self.detail)
        self.detail_hint = QLabel(self.detail)
        self.detail_hint.setObjectName("exchange_detail_hint")
        self.detail_hint.setProperty("role", "muted")
        self.detail_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_hint.setWordWrap(True)
        self.detail_hint.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        head = QHBoxLayout()
        head.addWidget(self.detail_title, 1)
        head.addWidget(self.detail_copy)
        box = QVBoxLayout(self.detail)
        box.setContentsMargins(9, 4, 9, 5)
        box.addLayout(head)
        scroller = QScrollArea(self.detail)
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(QFrame.Shape.NoFrame)
        scroller.setWidget(self.detail_hint)
        scroller.viewport().setAutoFillBackground(False)
        self.detail_hint.setAutoFillBackground(False)
        box.addWidget(scroller, 1)
        return self.detail

    def _on_decode(self, on: bool) -> None:
        self._loading = True
        self.table.decode = on
        if self._ctx.settings.get(monitor.DECODE) != on:
            self._ctx.settings.set(monitor.DECODE, on)
        self.view.setColumnHidden(4, on and self._hide_payload)
        self.detail.setVisible(on)
        self.view.setColumnHidden(EXCHANGE_COLUMNS.index("decoded"), not on)
        self._loading = False
        self._detail()

    def clear_log(self) -> None:
        """Remove every exchange record, keeping the Events and Problems tabs."""
        for log in self.selected():
            log.clear()
        self.reset()

    def show_tab(self, index: int) -> None:
        """Open Exchange, Events or Problems and make the dock visible."""
        self.tabs.setCurrentIndex(index)
        self.restore_panel()

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        icons = self._ctx.icons
        self.setWindowTitle(t("exchange.title"))
        self.sections.setAccessibleName(t("exchange.title"))
        self.tabs.setTabText(0, t("exchange.title"))
        self.tabs.setTabText(1, t("events.title"))
        self.tabs.setTabText(2, t("problems.title"))
        for i in range(self.tabs.count()):
            self.sections.setTabText(i, self.tabs.tabText(i))
        self.close_button.setIcon(icons.icon("session-close"))
        self.close_button.setAccessibleName(t("common.close"))
        self.close_button.setToolTip(t("common.close"))
        for index, scope in enumerate(SCOPES):
            self.scope.setItemText(index, t(f"exchange.scope.{scope}"))
        self.scope.setItemText(2, t("monitor.scope"))
        self.scope.setAccessibleName(t("exchange.scope.label"))
        self.byte_mode.setAccessibleName(t("monitor.view_mode"))
        self.clock.refresh(self.table.clock, self.table.time_zone)
        for i, v in enumerate(VIEWS):
            self.byte_mode.setItemText(i, t(f"monitor.view.{v}"))
        for i, b in enumerate(self.strip_tabs):
            b.setText(self.tabs.tabText(i))
        self.capture.retranslate()
        self.table.headerDataChanged.emit(
            Qt.Orientation.Horizontal, 0, self.table.columnCount() - 1
        )
        self.view.viewport().update()
        self.scope.setToolTip(t("exchange.scope.label"))
        self.decode.setText(t("exchange.decode"))
        self.decode.setToolTip(t("exchange.decode_tip"))
        self.pause.setText(t("exchange.pause"))
        self.pause.setIcon(icons.icon("pause-log"))
        self.pause.setToolTip(t("exchange.pause_tip"))
        self.filter.setIcon(icons.icon("filter"))
        self.filter.setToolTip(t("exchange.filter_tip"))
        self.filter.setAccessibleName(t("exchange.filter"))
        self.quick_find.setIcon(icons.icon("search"))
        self.quick_find.setAccessibleName(t("exchange.search"))
        self.quick_find.setToolTip(t("exchange.search"))
        for shortcut, source in ((self.quick_filter, self.filter), (self.quick_pause, self.pause)):
            shortcut.setIcon(source.icon())
            shortcut.setAccessibleName(source.accessibleName() or source.text())
            shortcut.setToolTip(source.toolTip())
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

        self._detail()
        self.reset()

    def _install(self) -> None:
        self.logs: dict[str, Exchange] = {}
        self.current = ""
        self.chosen: set[str] = set()
        self._new = 0
        self._moving = False
        self._loading = True
        self.table = Records(self._ctx, self)
        self.view.setModel(self.table)
        self.view.setWordWrap(False)
        header = self.view.horizontalHeader()
        header.setSectionsMovable(True)
        header.setStretchLastSection(False)
        self.view.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._default_columns()
        self._restore_columns()
        self._hide_payload = self.view.isColumnHidden(4)
        self.decode.setChecked(self._ctx.settings.get(monitor.DECODE))
        self._on_decode(self.decode.isChecked())
        self._loading = False
        header.sectionResized.connect(self._store_columns)
        header.sectionMoved.connect(self._store_columns)
        self.view.selectionModel().currentChanged.connect(self._detail)
        self.scope.addItem("")
        self.scope.activated.connect(self._choose)
        self.scope.currentIndexChanged.connect(self.reset)
        self.search.textChanged.connect(self.reset)
        self.pause.setChecked(not self._ctx.settings.get(monitor.FOLLOW))
        self.pause.toggled.connect(self._pause)
        self.view.verticalScrollBar().valueChanged.connect(self._scroll)
        self.collapse.clicked.connect(self.collapse_panel)
        self.float.clicked.connect(lambda: self.setFloating(not self.isFloating()))
        self.copy.clicked.connect(self._copy)
        self.detail_copy.clicked.connect(self._copy_detail)
        self.save.clicked.connect(self._save)
        self.filter.clicked.connect(self._filter_menu)
        self.view.horizontalHeader().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.horizontalHeader().customContextMenuRequested.connect(self._filter_menu)
        self._build_strip()
        self.capture = CaptureControls(self._ctx)
        self.tail = QToolButton()
        self.tail.clicked.connect(lambda: self.pause.setChecked(False))
        self.lost = QLabel()
        self.lost.setProperty("role", "danger")
        self.byte_mode = QComboBox()
        for value in VIEWS:
            self.byte_mode.addItem("", value)
        self.clock = LogClock(self._ctx)
        self.byte_mode.setCurrentIndex(self.byte_mode.findData(self.table.view))
        self.byte_mode.currentIndexChanged.connect(
            lambda: self._ctx.settings.set(monitor.VIEW, str(self.byte_mode.currentData()))
        )
        row = QHBoxLayout()
        for widget in (self.byte_mode, self.clock, self.tail, self.lost):
            row.addWidget(widget)
        row.addWidget(self.capture, 1)
        self.exchange_list.box.insertLayout(1, row)
        self.exchange_list.box.setSpacing(4)
        self.tail.hide()
        self.lost.hide()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.destroyed.connect(self._ctx.settings.subscribe(self._setting))

    def _build_strip(self) -> None:
        self.strip = QFrame(self.parentWidget() or self)
        self.strip.setObjectName("exchange_strip")
        self.strip.setProperty("role", "card")
        self.strip.hide()
        body = QVBoxLayout(self.strip)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.grip = _ExpandGrip(self)
        body.addWidget(self.grip)
        strip = QHBoxLayout()
        body.addLayout(strip)
        strip.setContentsMargins(9, 0, 9, 5)
        strip.setSpacing(4)
        self.strip_tabs: list[QToolButton] = []
        for i in range(self.tabs.count()):
            button = QToolButton(self.strip)
            button.setObjectName(f"exchange_tab_{i}")
            button.clicked.connect(partial(self.show_tab, i))
            self.strip_tabs.append(button)
            strip.addWidget(button)
        self.last = PathLabel("", self.strip)
        self.last.setObjectName("exchange_latest")
        self.counts = QLabel(self.strip)
        self.counts.setProperty("role", "muted")
        strip.addSpacing(6)
        strip.addWidget(self.last, 1)
        strip.addWidget(self.counts)
        strip.addSpacing(6)
        self.quick_find = self._icon_button("exchange_find")
        self.quick_find.clicked.connect(self._find)
        self.quick_filter = self._icon_button("exchange_quick_filter")
        self.quick_filter.clicked.connect(self._filter_menu)
        self.quick_pause = self._icon_button("exchange_quick_pause")
        self.quick_pause.setCheckable(True)
        self.quick_pause.setChecked(self.pause.isChecked())
        self.quick_pause.toggled.connect(self.pause.setChecked)
        self.pause.toggled.connect(self.quick_pause.setChecked)
        for shortcut in (self.quick_find, self.quick_filter, self.quick_pause):
            strip.addWidget(shortcut)

    def _find(self) -> None:
        self.show_tab(0)
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def _default_columns(self) -> None:
        header = self.view.horizontalHeader()
        for i, size in enumerate((24, 15, 19, 27, 42, 36, 32)):
            header.moveSection(header.visualIndex(i), i)
            self.view.setColumnHidden(i, False)
            self.view.setColumnWidth(i, size * self.fontMetrics().averageCharWidth())

    def _reset_view(self) -> None:
        settings = self._ctx.settings
        for key in (
            monitor.DECODE,
            monitor.FOLLOW,
            monitor.VIEW,
            monitor.CLOCK,
            monitor.TIME_ZONE,
            monitor.PRECISION,
            *monitor.EVENT_WIDTHS,
            *monitor.PROBLEM_WIDTHS,
        ):
            settings.reset(key)
        self._loading = True
        self._default_columns()
        self._hide_payload = False
        self._on_decode(self.decode.isChecked())
        settings.reset(monitor.COLUMNS)
        self.search.clear()
        self._filter("", "")

    def _restore_columns(self) -> None:
        values = self._ctx.settings.get(monitor.COLUMNS)
        if len(values) != len(EXCHANGE_COLUMNS):
            return
        try:
            parsed = [tuple(map(int, x.split(","))) for x in values]
            if not all(len(x) == 3 for x in parsed):
                return
            if sorted(x[0] for x in parsed) != list(range(len(parsed))):
                return
            if not all(0 <= width <= 8192 and hidden in (0, 1) for _, width, hidden in parsed):
                return
        except ValueError:
            return
        h = self.view.horizontalHeader()
        for pos, (index, width, hidden) in enumerate(parsed):
            h.moveSection(h.visualIndex(index), pos)
            self.view.setColumnHidden(index, bool(hidden))
            if width:
                self.view.setColumnWidth(index, width)

    def _store_columns(self) -> None:
        if self._loading:
            return
        h = self.view.horizontalHeader()
        sections = (h.logicalIndex(i) for i in range(h.count()))
        values = tuple(
            f"{i},{min(h.sectionSize(i), 8192)},"
            f"{int(self._hide_payload if i == 4 else h.isSectionHidden(i))}"
            for i in sections
        )
        self._ctx.settings.set(monitor.COLUMNS, values)

    def _setting(self, key: str) -> None:
        settings = self._ctx.settings
        if key == monitor.LIMIT.name:
            for log in self.logs.values():
                log.resize(settings.get(monitor.LIMIT))
            self.reset()
        if key == monitor.DECODE.name:
            self.decode.setChecked(settings.get(monitor.DECODE))
        if key == monitor.FOLLOW.name:
            self.pause.setChecked(not settings.get(monitor.FOLLOW))
        if key in (
            monitor.VIEW.name,
            monitor.CLOCK.name,
            monitor.TIME_ZONE.name,
            monitor.PRECISION.name,
        ):
            self.table.options()
            with QSignalBlocker(self.byte_mode):
                self.byte_mode.setCurrentIndex(self.byte_mode.findData(self.table.view))
            self.clock.refresh(self.table.clock, self.table.time_zone)
            self.view.viewport().update()
            self._refresh_latest()

    def _filter_menu(self) -> None:
        t = self._ctx.t
        menu = QMenu(self)
        f = self.table.filter
        directions = menu.addMenu(t("monitor.direction"))
        for key in ("", "tx", "rx", "event", "errors"):
            title = {"": "monitor.direction", "errors": "monitor.only_errors"}.get(
                key, f"monitor.dir.{key}"
            )
            act = directions.addAction(t(title), partial(self._direction, key))
            act.setCheckable(True)
            act.setChecked(f.direction == key)
        clients = menu.addMenu(t("exchange.column.client"))
        peers = sorted({r.peer for log in self.selected() for r in log.since(0).records if r.peer})
        for peer in ("", *peers):
            act = clients.addAction(peer or t("monitor.peer"), partial(self._client, peer))
            act.setCheckable(True)
            act.setChecked(f.client == peer)
        cols = menu.addMenu(t("monitor.columns"))
        for i, name in enumerate(EXCHANGE_COLUMNS):
            act = cols.addAction(t(f"exchange.column.{name}"))
            act.setCheckable(True)
            act.setChecked(not self.view.isColumnHidden(i))
            act.setEnabled(i not in (2, 5) and (self.decode.isChecked() or i != 4))
            act.toggled.connect(partial(self._column, i))
        digits = menu.addMenu(t("monitor.digits"))
        for n in range(7):
            act = digits.addAction(str(n), partial(self._ctx.settings.set, monitor.PRECISION, n))
            act.setCheckable(True)
            act.setChecked(n == self.table.precision)
        follow = menu.addAction(t("monitor.follow"))
        follow.setCheckable(True)
        follow.setChecked(not self.pause.isChecked())

        def set_follow(checked: bool) -> None:
            self.pause.setChecked(not checked)

        follow.toggled.connect(set_follow)
        menu.addSeparator()
        menu.addAction(t("monitor.defaults_view"), self._reset_view)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        anchor = self.quick_filter if self.strip.isVisible() else self.filter
        menu.popup(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _column(self, index: int, on: bool) -> None:
        if index == 4:
            self._hide_payload = not on
        self.view.setColumnHidden(index, not on)
        self._store_columns()

    def _direction(self, key: str) -> None:
        self._filter(key, self.table.filter.client)

    def _client(self, peer: str) -> None:
        self._filter(self.table.filter.direction, peer)

    def _filter(self, direction: str, peer: str) -> None:
        self.table.filter.direction = direction
        self.table.filter.client = peer
        self.reset()

    def bind(self, logs: dict[str, Exchange], names: dict[str, str], current: str) -> None:
        changed = current != self.current or logs != self.logs
        self.current = current
        self.logs = logs
        self.table.names = names
        self.capture.names = names
        self.capture.log = logs.get(current)
        self.capture.refresh()
        self.chosen.intersection_update(logs)
        if changed:
            self.table.filter.client = ""
            self.reset()
        self.view.viewport().update()

    def _choose(self, index: int) -> None:
        if index != 2:
            return
        menu = QMenu(self)
        for sid, name in self.table.names.items():
            act = menu.addAction(name.replace("&", "&&"))
            act.setCheckable(True)
            act.setChecked(sid in self.chosen)
            act.toggled.connect(partial(self._select, sid))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.scope.mapToGlobal(self.scope.rect().bottomLeft()))

    def _select(self, sid: str, checked: bool) -> None:
        if checked:
            self.chosen.add(sid)
        else:
            self.chosen.discard(sid)
        self.reset()

    def selected(self) -> list[Exchange]:
        scope = self.scope.currentIndex()
        if scope == 1:
            return list(self.logs.values())
        keys = {self.current} if scope == 0 else self.chosen
        return [log for sid, log in self.logs.items() if sid in keys]

    def reset(self) -> None:
        self._new = 0
        self.table.filter.search = self.search.text()
        self.refresh(True)

    def refresh(self, reset: bool = False) -> None:
        logs = self.selected()
        self._moving = True
        count = self.table.collect(logs, reset)
        t = self._ctx.t
        self.counts.setText(
            t(
                "monitor.counts",
                tx=sum(log.stats.tx_bytes for log in logs),
                rx=sum(log.stats.rx_bytes for log in logs),
            )
        )

        if reset or self.capture.has_status or self.capture.fmt == "pcapng":
            self.capture.refresh()
        if any(log.channel.value == "tcp_server" for log in logs) and not self._ctx.settings.has(
            monitor.COLUMNS
        ):
            self._loading = True
            self.view.setColumnHidden(3, False)
            self._loading = False
        if not reset and not count and self.table.lost == 0:
            self._moving = False
            return
        if self.pause.isChecked():
            self._new += count
        else:
            self.view.scrollToBottom()
        self._moving = False
        self.tail.setVisible(self.pause.isChecked())
        self.tail.setText(t("monitor.tail", n=self._new))
        self.lost.setVisible(self.table.lost > 0)
        self.lost.setText(t("monitor.lost", n=self.table.lost))
        empty = self.exchange_list.empty
        empty.setVisible(not self.table.rows)
        empty.setText(t("monitor.no_matches" if self.search.text() else "exchange.empty"))
        self._refresh_latest()

    def _refresh_latest(self) -> None:
        latest = self.exchange_list.empty.text()
        if self.table.rows:
            item = self.table.rows[-1]
            latest = "    ".join(self.table.cell(item, c) for c in (0, 2, 4))
        if self.table.lost:
            latest = f"{self.lost.text()}  {latest}"
        self.last.setText(latest)
        self.last.setToolTip(latest)

    def _scroll(self, value: int) -> None:
        if not self._moving:
            self.pause.setChecked(value < self.view.verticalScrollBar().maximum())

    def _pause(self, on: bool) -> None:
        self._ctx.settings.set(monitor.FOLLOW, not on)
        if not on:
            self._new = 0
            self.view.scrollToBottom()
        self.tail.setVisible(on)
        self.tail.setText(self._ctx.t("monitor.tail", n=self._new))

    def _save(self) -> None:
        if self.table.rows:
            self.capture.start(tuple(self.table.rows))

    def _copy(self) -> None:
        selected = sorted(i.row() for i in self.view.selectionModel().selectedRows())
        if not selected:
            return
        rows = self.table.rows
        text = "\n".join(
            "\t".join(
                self.table.cell(rows[i], j, True)
                for j in range(self.table.columnCount())
                if not self.view.isColumnHidden(j)
            )
            for i in selected
        )
        QApplication.clipboard().setText(text)

    def _detail(self) -> None:
        index = self.view.currentIndex()
        text = self._ctx.t("exchange.detail.hint")
        if self.decode.isChecked() and index.isValid() and index.row() < len(self.table.rows):
            text = self.table.detail(self.table.rows[index.row()])
        self.detail_hint.setText(text)

    def _copy_detail(self) -> None:
        if self.view.currentIndex().isValid():
            QApplication.clipboard().setText(self.detail_hint.text())

    def reset_height(self) -> None:
        window = self.parentWidget()
        if isinstance(window, QMainWindow) and not self.isFloating():
            height = self.minimumSizeHint().height() + 3 * window.fontMetrics().height()
            window.resizeDocks([self], [height], Qt.Orientation.Vertical)

    def collapse_panel(self) -> None:
        self._ctx.settings.set(monitor.COLLAPSED, True)
        window = self.parentWidget()
        self.grip.setVisible(
            isinstance(window, QMainWindow)
            and not self.isFloating()
            and window.dockWidgetArea(self) == Qt.DockWidgetArea.BottomDockWidgetArea
        )
        self.strip.show()
        self.hide()

    def restore_panel(self) -> None:
        self._ctx.settings.set(monitor.COLLAPSED, False)
        self.strip.hide()
        self.show()
