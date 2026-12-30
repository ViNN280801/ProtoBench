"""Read-only observation of a selected session or a local recording."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
from html import escape
from pathlib import Path
from threading import Event, Thread
from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeyEvent, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from protobench_observation.exchange import MIB
from protobench_ui.application.settings import monitor
from protobench_ui.application.settings.app_keys import OBSERVATION_SPLIT
from protobench_observation.observation import LiveFeed, ReadOnlyExchange, Recorder, Source, Trace
from protobench_observation.observation_filters import FilterError, Filters
from protobench_ui.application.observation_external import Receiver, Request
from protobench_observation.observation_index import ObservationIndex, Page
from protobench_transports.devices import ChannelKind
from protobench_transports.network import TcpSettings, UdpSettings
from protobench_transports.serial_settings import SerialSettings
from protobench_engine.transport import ChannelState
from protobench_ui.presentation import messages
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import WorkspaceColumns
from protobench_ui.presentation.observation_filters import FilterBar
from protobench_ui.presentation.observation_table import Inspector, ObservationTable
from protobench_ui.presentation.settings_window import PathLabel

if TYPE_CHECKING:
    from protobench_ui.presentation.session_tab import SessionTab

type Inputs = Callable[[], list[tuple[Source, ReadOnlyExchange]]]


def source_for(tab: SessionTab, ctx: UiContext) -> Source:
    """Snapshot labels without polling a device or touching its transport."""
    entry = tab.panel.current_entry()
    info = entry.info if entry is not None and entry.present else None
    draft = tab.panel.draft()
    channel = tab.panel.channel
    if channel and channel.state == ChannelState.OPEN and ctx.channel_kinds:
        snapshot = ctx.channel_kinds.device(channel.session_id)
        if snapshot:
            draft, info = snapshot
    settings = draft.settings if draft else None
    name = tab.session.name
    address = info.open_target if info else ""
    if isinstance(settings, TcpSettings):
        address = f"{settings.host}:{settings.port}"
    elif isinstance(settings, UdpSettings):
        address = f"{settings.remote_host}:{settings.remote_port}"
    elif isinstance(settings, SerialSettings):
        address = settings.port
    protocol = tab.protocol.draft.name
    if info is None or info.kind not in (ChannelKind.USB, ChannelKind.HID, ChannelKind.SERIAL):
        return Source(tab.session.id, name, address=address, protocol=protocol)
    vendor_source = next((p.source for p in info.properties if p.key == "manufacturer"), "")
    return Source(
        tab.session.id,
        f"{name} · {info.system_name}",
        info.prop("manufacturer"),
        info.prop("product") or info.description,
        info.prop("vid"),
        info.prop("pid"),
        info.prop("serial_number"),
        info.open_target,
        protocol,
        vendor_source,
    )


def _execute(job: Callable[[], Trace | None], result: Future[Trace | None]) -> None:
    try:
        result.set_result(job())
    except Exception as exc:
        result.set_exception(exc)


class ObservationWindow(QDialog):
    def __init__(
        self,
        ctx: UiContext,
        sources: Inputs,
        initial: str,
        parent: QWidget | None = None,
        *,
        occupied: Callable[[], set[str]] | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.ctx = ctx
        self._sources = sources
        self._occupied = occupied
        self._index: ObservationIndex | None = None
        self._page: Page | None = None
        self._writer: Recorder | None = None
        self._task: Future[Trace | None] | None = None
        self._cancel = Event()
        self._invalid: int | None = None
        self._revision = 0
        self._last_filters = Filters()
        self._message = ""
        self._origin = ""
        self._path = ""
        self._opening = False
        self._closing = False
        self._receiver: Receiver | None = None
        self._workspace = False
        self._layout()
        self._refresh_sources(initial)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(16)
        self.retranslate()
        self.resize(
            self.fontMetrics().horizontalAdvance("0") * 138, self.fontMetrics().height() * 38
        )

    @property
    def live(self) -> bool:
        return bool(self._index and self._index.feed and not self._index.feed.ended)

    @property
    def busy(self) -> bool:
        return self._task is not None

    @property
    def writing(self) -> bool:
        return self._writer is not None and not self._writer.wait(0.0)

    def _layout(self) -> None:
        self._root = layout = QVBoxLayout(self)
        self._actions = actions = QHBoxLayout()
        layout.addLayout(actions)
        self.session_label = QLabel(self)
        actions.addWidget(self.session_label)
        self.devices = QComboBox(self)
        self.session_label.setBuddy(self.devices)
        self.devices.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        actions.addWidget(self.devices, 1)
        self.start = QPushButton(self)
        self.start.setProperty("role", "send")
        self.external = QPushButton(self)
        self.external.clicked.connect(lambda: self.choose_interface())
        self.open_file = QPushButton(self)
        self.pause = QPushButton(self)
        self.pause.setCheckable(True)
        self.related = QPushButton(self)
        self.export = QPushButton(self)
        for button in (self.start, self.external, self.open_file, self.pause):
            actions.addWidget(button)
        self.info = PathLabel("", self)
        layout.addWidget(self.info)
        self.filters = FilterBar(self.ctx, self)
        layout.addWidget(self.filters)
        self._split = split = WorkspaceColumns(self, self.ctx, OBSERVATION_SPLIT, (22, 19))
        split.setObjectName("observation_splitter")
        layout.addWidget(split, 1)
        self.table = QTableView(split)
        self.model = ObservationTable(self.ctx, self.table)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 10)
        self.table.setWordWrap(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.horizontalHeader().setSectionsMovable(True)
        header = self.table.horizontalHeader()
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._columns)
        unit = self.fontMetrics().horizontalAdvance("0")
        for i, width in enumerate(
            (5, 23, 9, 20, 8, 24, 18, 12, 20, 16, 14, 15, 15, 16, 16, 16, 8, 8, 14, 8)
        ):
            self.table.setColumnWidth(i, unit * width)
        self.inspector = Inspector(self.ctx, split)
        self.hex_view = self.inspector.hex_view
        self.summary = QLabel(self)
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.summary)
        self._recording = recording = QHBoxLayout()
        layout.addLayout(recording)
        self.record = QPushButton(self)
        self.size_limit = QSpinBox(self)
        self.size_limit.setRange(1, 4096)
        self.size_limit.setValue(monitor.SIZE.default)
        self.segments = QSpinBox(self)
        self.segments.setRange(1, 1000)
        self.segments.setValue(monitor.COUNT.default)
        self.reset_limits = QPushButton(self)
        self.reset_limits.setObjectName("recording_defaults")
        self.reset_limits.clicked.connect(self._reset_limits)
        self.file_status = PathLabel("", self)
        recording.addWidget(self.record)
        recording.addWidget(self.size_limit)
        recording.addWidget(self.segments)
        recording.addWidget(self.reset_limits)
        recording.addWidget(self.file_status, 1)
        recording.addWidget(self.related)
        recording.addWidget(self.export)
        self.start.clicked.connect(self._toggle)
        self.open_file.clicked.connect(self._choose_file)
        self.record.clicked.connect(self._toggle_recording)
        self.pause.toggled.connect(self._pause_scroll)
        self.related.clicked.connect(self._related)
        self.export.clicked.connect(self._export)
        self.filters.changed.connect(self._search)
        self.table.selectionModel().currentRowChanged.connect(self._selection)
        self.table.customContextMenuRequested.connect(self._menu)
        self.devices.currentIndexChanged.connect(self._show_source)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    def prepare_workspace(self) -> None:
        """Use the desktop header for file actions and retain a single live event model."""
        if self._workspace:
            return
        self._workspace = True
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(8)
        self._root.removeItem(self._actions)
        self._root.removeItem(self._recording)
        self._actions.removeWidget(self.open_file)
        self._recording.removeWidget(self.export)
        self.open_file.hide()
        self.export.hide()
        source = QFrame(self)
        source.setProperty("role", "card")
        # Its two rows can wrap when resized, so a wide layout must not set the parent minimum.
        source.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._recording.setStretch(1, 1)
        self._recording.setStretch(2, 1)
        card = QVBoxLayout(source)
        card.setContentsMargins(12, 7, 12, 7)
        self._bars = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._bars.addLayout(self._actions, 1)
        self._bars.addLayout(self._recording)
        card.addLayout(self._bars)
        status = QHBoxLayout()
        status.addWidget(self.info, 3)
        status.addWidget(self.file_status, 2)
        self.info.setProperty("role", "muted")
        self.file_status.setProperty("role", "muted")
        card.addLayout(status)
        self._root.insertWidget(0, source)
        self._root.removeWidget(self.filters)
        search = QFrame(self)
        search.setProperty("role", "card")
        controls = QHBoxLayout(search)
        controls.setContentsMargins(12, 7, 12, 7)
        controls.addWidget(self.filters)
        self._root.insertWidget(1, search)
        self._options = self.filters.prepare_workspace(self)
        self._options.hide()
        self._root.insertWidget(2, self._options, 1)
        self.filters.expanded.toggled.connect(self._show_filters)
        self._show_filters(self.filters.expanded.isChecked())
        self._workspace_inspector()
        self.refresh_icons()
        self._reflow()
        self.retranslate()

    def refresh_icons(self) -> None:
        if not self._workspace:
            return
        self.filters.refresh_icons()
        for button, name in (
            (self.external, "session-new"),
            (self.reset_limits, "profile-reset"),
            (self.record, "save"),
            (self.pause, "pause"),
        ):
            button.setIcon(self.ctx.icons.icon(name))

    def _show_filters(self, expanded: bool) -> None:
        old, new = (self._split, self._options) if expanded else (self._options, self._split)
        old.hide()
        new.show()

    def _workspace_inspector(self) -> None:
        # Keep every column available while leading with the time, direction and payload.
        self.model.direction_icons = True
        header = self.table.horizontalHeader()
        for target, index in enumerate((0, 1, 3, 5, 4)):
            header.moveSection(header.visualIndex(index), target)
        self.table.verticalHeader().setDefaultSectionSize(2 * self.fontMetrics().height())
        self.inspector.setParent(self)
        inspector = QFrame(self._split)
        inspector.setProperty("role", "card")
        detail = QVBoxLayout(inspector)
        self._inspect_title = QLabel(inspector)
        self._inspect_title.setProperty("role", "heading")
        detail.addWidget(self._inspect_title)
        self.inspector.prepare_workspace()
        detail.addWidget(self.inspector, 1)
        detail.addWidget(self.related)
        self._split.addWidget(inspector)

    def _reflow(self) -> None:
        width = self._actions.minimumSize().width() + self._recording.minimumSize().width()
        narrow = self.width() < width + 3 * self.fontMetrics().height()
        direction = QBoxLayout.Direction
        target = direction.TopToBottom if narrow else direction.LeftToRight
        if target != self._bars.direction():
            self._bars.setDirection(target)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._workspace:
            self._reflow()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._workspace:
            if event.key() == Qt.Key.Key_Escape and self.filters.expanded.isChecked():
                self.filters.expanded.setChecked(False)
                event.accept()
            else:
                QWidget.keyPressEvent(self, event)
        else:
            super().keyPressEvent(event)

    def _refresh_sources(self, selected: str) -> None:
        available = self._sources()
        if self.live and self._index and not self._receiver:
            active = self._index.page.source
            current = next((s for s, _ in available if s.session == active.session), None)
            if current is None or current.identity != active.identity:
                self._stop()
        self.devices.blockSignals(True)
        self.devices.clear()
        for source, _ in available:
            self.devices.addItem(
                " · ".join(
                    x
                    for x in (
                        source.name,
                        source.manufacturer,
                        source.model,
                        source.address,
                        source.vid,
                        source.pid,
                        source.serial,
                    )
                    if x
                ),
                source.session,
            )
        self.devices.setCurrentIndex(self.devices.findData(selected))
        self.devices.blockSignals(False)
        self._show_source()

    def _show_source(self) -> None:
        t = self.ctx.t
        text = t("observation.scope")
        self.devices.setToolTip(escape(self.devices.currentText()))
        if self._index:
            source = self._index.page.source
            vendor = source.manufacturer or t("observation.unknown")
            if source.origin and source.manufacturer:
                vendor += f" ({source.origin})"
            text = " · ".join(
                x
                for x in (
                    self._origin,
                    source.name,
                    vendor,
                    source.model,
                    source.vid,
                    source.pid,
                    source.address,
                    source.serial,
                    source.protocol,
                )
                if x
            )
            if source.origin == "pcapng" and source.protocol == "TCP":
                text += " · " + t("observation.tcp_role")
        self.info.setText(text)
        self.info.setToolTip(escape(text))

    def choose_interface(self, kind: ChannelKind | None = None) -> None:
        """Choose a passive input independently of the active session and its transport."""
        from protobench_ui.presentation.observation_inputs import InputDialog

        if not self.ctx.external or self.live or self.busy or self.writing:
            return
        occupied = self._occupied() if self._occupied else {s.address for s, _ in self._sources()}
        dialog = InputDialog(self.ctx, self.ctx.external, occupied, self, kind=kind)
        try:
            if dialog.exec():
                self.attach(dialog.request())
        finally:
            dialog.deleteLater()

    def attach(self, request: Request) -> None:
        if self.live or self.busy or self.writing or not self.ctx.external:
            return
        self._receiver = Receiver(self.ctx.external, request)
        self._load_trace(Trace(request.source, ()), LiveFeed(self._receiver), "")

    def _toggle(self) -> None:
        if self.live:
            self._stop()
            return
        selected = self.devices.currentData()
        for source, log in self._sources():
            if source.session == selected:
                self._load_trace(Trace(source, ()), LiveFeed(log), "")
                return
        self._refresh_sources("")
        self._message = "observation.missing"

    def _stop(self) -> None:
        if self._receiver and not self._receiver.done.is_set():
            self._receiver.stop()
            return
        if self._index and self._index.feed:
            self._index.feed.close()
        self._message = "observation.ended"
        self._controls()

    def refresh(self, selected: str = "") -> None:
        key = self.devices.currentData() if self.live or not selected else selected
        self._refresh_sources(str(key or ""))
        if not self._timer.isActive():
            self._timer.start()
        self._controls()

    def _load_trace(self, trace: Trace, feed: LiveFeed | None, origin: str) -> None:
        if self._index:
            self._index.close()
        self._page = None
        self._origin = origin
        self._message = self._path = ""
        self._writer = None
        self.model.update_page(None)
        self.inspector.display(None)
        self.filters.set_anchor(None)
        self._index = ObservationIndex(trace, feed)
        self._search(new_source=True)
        self._show_source()
        self._controls()

    def _search(self, *, new_source: bool = False) -> None:
        if self._index is None:
            return
        filters = self.filters.filters()
        try:
            self._revision = self._index.search(filters)
            self._last_filters = filters
            self._invalid = None
        except FilterError as exc:
            self._invalid = exc.position
            if new_source:
                # Keep current bounds when only the search expression is unfinished.
                last = self._last_filters
                try:
                    fallback = replace(filters, query=last.query, mode=last.mode)
                    self._revision = self._index.search(fallback)
                except FilterError:
                    self._revision = self._index.search(last)
        self.filters.show_error(self._invalid)
        self._controls()

    def _pause_scroll(self) -> None:
        if not self.pause.isChecked() and self.live:
            self.table.scrollToBottom()
        self._controls()

    def _selection(self) -> None:
        index = self.table.currentIndex()
        row = (
            self.model.rows[index.row()]
            if index.isValid() and index.row() < len(self.model.rows)
            else None
        )
        self.inspector.display(row, self.model.source)
        self.related.setEnabled(bool(row and row.tx_ref is not None))

    def _related(self) -> None:
        current = self.table.currentIndex().row()
        if current < 0:
            return
        row = self.model.rows[current]
        for index, other in enumerate(self.model.rows):
            if other.tx_ref == row.tx_ref and other.direction != row.direction:
                self.table.selectRow(index)
                self.table.scrollTo(self.model.index(index, 0))
                return
        self._message = "observation.no_pair"

    def column_menu(self) -> QMenu:
        menu = QMenu(self.table)
        for i in range(self.model.columnCount()):
            action = menu.addAction(str(self.model.headerData(i, Qt.Orientation.Horizontal)))
            action.setCheckable(True)
            action.setChecked(not self.table.isColumnHidden(i))
            action.setEnabled(i != 0)

            def toggle(visible: bool, column: int = i) -> None:
                self.table.setColumnHidden(column, not visible)

            action.toggled.connect(toggle)
        return menu

    def _columns(self, point: QPoint) -> None:
        menu = self.column_menu()
        menu.exec(self.table.horizontalHeader().mapToGlobal(point))
        menu.deleteLater()

    def _menu(self, point: QPoint) -> None:
        index = self.table.indexAt(point)
        pair = self.model.rule_at(index)
        selected = self.table.selectionModel().selectedRows()
        menu = QMenu(self.table)
        t = self.ctx.t
        if pair:
            field, value = pair
            for key, negative in (("only", False), ("exclude", True)):
                action = menu.addAction(t(f"observation.{key}"))
                action.setEnabled(self.filters.can_add_rule(field, value, negative))
                action.triggered.connect(
                    lambda _checked=False, flag=negative: self.filters.add_rule(field, value, flag)
                )
        if len(selected) >= 2:
            times = [self.model.rows[item.row()].wall_ns for item in selected]
            menu.addAction(t("observation.between")).triggered.connect(
                lambda: self.filters.set_range(min(times), max(times))
            )
        if menu.actions():
            menu.exec(self.table.viewport().mapToGlobal(point))
        menu.deleteLater()

    def _choose_file(self) -> None:
        if self.busy:
            self._cancel.set()
            return
        path, _ = QFileDialog.getOpenFileName(
            self, self.ctx.t("observation.open"), "", self.ctx.t("observation.formats")
        )
        if path:
            self.open_path(Path(path))

    def _target(self, action: str) -> Path | None:
        t = self.ctx.t
        if (
            messages.ask(
                self,
                t("observation.title"),
                t("observation.sensitive"),
                [(t(action), "accept"), (t("common.cancel"), "reject")],
                default=1,
            )
            != 0
        ):
            return None
        path, _ = QFileDialog.getSaveFileName(self, t(action), "", t("observation.format"))
        if not path:
            return None
        return Path(path if path.lower().endswith(".pbtrace") else path + ".pbtrace")

    def _toggle_recording(self) -> None:
        if self.writing:
            self.stop_recording()
        elif path := self._target("observation.record"):
            self.record_to(path)

    def record_to(self, path: Path) -> None:
        files = self.ctx.trace_files
        index = self._index
        if not files or not index or not index.feed or not self.live or self.writing:
            return
        writer = files.writer(
            path, index.page.source, self.size_limit.value() * MIB, self.segments.value()
        )
        if not index.feed.record(writer):
            writer.stop()
            return
        self._path = str(path)
        self._writer = writer
        self._controls()

    def stop_recording(self) -> None:
        if self._index and self._index.feed:
            self._index.feed.stop_recording()
        self._controls()

    def _export(self) -> None:
        if path := self._target("observation.export"):
            self.export_to(path)

    def export_to(self, path: Path) -> None:
        files = self.ctx.trace_files
        if not files or not self._page or self.busy:
            return
        selection = self._page.export()
        self._job(lambda: files.export(path, selection), False)

    def open_path(self, path: Path) -> None:
        files = self.ctx.trace_files
        if not files or self.live or self.busy or self.writing:
            return
        self._cancel = Event()
        check = self._cancel.is_set
        self._input_name = path.name
        self._job(lambda: files.read(path, check), True)

    def _job(self, job: Callable[[], Trace | None], opening: bool) -> None:
        self._opening = opening
        self._message = "observation.loading" if opening else "observation.saving"
        self._task = Future()
        Thread(
            target=_execute, args=(job, self._task), name="observation-file", daemon=True
        ).start()
        self._controls()

    def _complete(self, task: Future[Trace | None]) -> None:
        self._task = None
        if self._opening and self._cancel.is_set():
            self._message = ""
            return
        try:
            trace = task.result()
        except Exception:
            self._message = (
                "observation.read_failed" if self._opening else "observation.write_failed"
            )
            return
        if trace is not None:
            self._load_trace(trace, None, self._input_name)
        else:
            self._message = "observation.saved"

    def _poll(self) -> None:
        if self._receiver and self._receiver.done.is_set():
            receiver, self._receiver = self._receiver, None
            self._stop()
            if receiver.error:
                self._message = receiver.error
        if self._task and self._task.done():
            self._complete(self._task)
        if self._closing and self.flushed():
            self.close()
            return
        self._update_page()
        self._controls()

    def _update_page(self) -> None:
        index = self._index
        if index is not None:
            page = index.page
            if page is not self._page and page.revision == self._revision:
                self._page = page
                self.model.update_page(page)
                self.filters.set_anchor(page.last_ns)
                if self.live and not self.pause.isChecked():
                    self.table.scrollToBottom()
                if not self.table.currentIndex().isValid():
                    self.inspector.display(None)
                    self.related.setEnabled(False)
            if index.feed:
                if index.feed.ended:
                    index.feed.close()
                    if not self._message:
                        self._message = "observation.ended"
                if self._writer and not self.writing:
                    index.feed.stop_recording()

    def _reset_limits(self) -> None:
        self.size_limit.setValue(monitor.SIZE.default)
        self.segments.setValue(monitor.COUNT.default)

    def _button_text(self, live: bool, writing: bool) -> None:
        t = self.ctx.t
        start = t("observation.stop") if live else t("observation.start")
        if self._workspace:
            self.start.setToolTip(start)
            start = t("observation_page.stop") if live else t("observation_page.start")
            pause = (
                t("observation_page.resume")
                if self.pause.isChecked()
                else t("observation_page.pause")
            )
            record = t("observation_page.record_stop") if writing else t("observation_page.record")
            opening = t("observation_page.open")
        else:
            pause = t("observation.resume") if self.pause.isChecked() else t("observation.pause")
            record = t("observation.record_stop") if writing else t("observation.record")
            opening = t("observation.open")
        self.start.setText(start)
        self.pause.setText(pause)
        self.record.setText(record)
        self.open_file.setText(t("common.cancel") if self.busy and self._opening else opening)
        if self._workspace:
            self._reflow()

    def _controls(self) -> None:
        live, writing = self.live, self.writing
        pending = self._page is None or self._page.revision != self._revision
        idle = not live and not self.busy and not writing
        stopping = bool(self._receiver and self._receiver.stopping)
        ready = not self._receiver or self._receiver.ready.is_set()
        self.devices.setEnabled(idle)
        self.session_label.setVisible(self._receiver is None)
        self.devices.setVisible(self._receiver is None)
        self.external.setEnabled(idle and self.ctx.external is not None)
        self.start.setEnabled(
            (live and not stopping) or (idle and self.devices.currentIndex() >= 0)
        )
        self._button_text(live, writing)
        self.open_file.setEnabled(not live and not writing and (not self.busy or self._opening))
        self.export.setEnabled(
            bool(self.model.rows) and not self.busy and not pending and self._invalid is None
        )
        self.pause.setEnabled(live)
        self.record.setEnabled(
            live
            and ready
            and not stopping
            and (not writing or bool(self._writer and self._writer.progress.state != "stopping"))
        )
        for control in (self.size_limit, self.segments, self.reset_limits):
            control.setEnabled(not writing)
        self._status(live, pending)

    def _source_status(self) -> str:
        if self._receiver is None:
            return "observation.live"
        if self._receiver.stopping:
            return "observation.writer.stopping"
        if not self._receiver.ready.is_set():
            return "observation.waiting"
        if self._receiver.request.mode == "tap" and not self._receiver.request.second:
            return "observation.one_way"
        if self._receiver.request.source.coverage == "metadata":
            return "observation.mouse"
        return "observation.ready"

    def _status(self, live: bool, pending: bool) -> None:
        t = self.ctx.t
        parts: list[str] = []
        if self._page:
            p = self._page
            parts.append(t("observation.count", shown=len(p.rows), total=p.received, lost=p.lost))
            if p.incomplete:
                parts.append(t("observation.partial"))
            if self._index and self._index.feed is None and p.filtered:
                parts.append(t("observation.filtered"))
            if p.received and not p.rows:
                parts.append(t("observation.empty"))
        if self._invalid is not None:
            parts.append(t("observation.invalid", position=self._invalid))
        elif pending and self._index:
            parts.append(t("observation.searching"))
        if self._message:
            parts.append(t(self._message))
        if live:
            parts.append(t(self._source_status()))
        status = "  ·  ".join(parts)
        if self.summary.text() != status:
            self.summary.setText(status)
            if self._workspace:
                self.summary.setVisible(bool(status))
        self._file_status()

    def _file_status(self) -> None:
        t = self.ctx.t
        text = t("observation.no_recording")
        if self._writer:
            progress = self._writer.progress
            state = progress.state
            text = t(
                "observation.progress",
                state=t(f"observation.writer.{state}"),
                count=progress.confirmed,
                part=progress.segment,
                lost=self._writer.lost,
            )
        if self.file_status.text() != text:
            self.file_status.setText(text)
        self.file_status.setToolTip(escape(text + " " + self._path))

    def retranslate(self) -> None:
        t = self.ctx.t
        self.setWindowTitle(t("observation.title"))
        self.external.setText(t("observation.external"))
        self.export.setText(t("observation.export"))
        self.related.setText(t("observation.related"))
        self.related.setEnabled(False)
        self.record.setToolTip(t("observation.sensitive"))
        self.session_label.setText(t("observation.session"))
        self.external.setToolTip(t("observation.scope"))
        self.external.setAccessibleDescription(t("observation.scope"))
        self.devices.setAccessibleName(t("observation.device"))
        self.devices.setPlaceholderText(t("observation.device"))
        if self._workspace:
            self._inspect_title.setText(t("observation_page.inspector"))
            self.external.setText(t("observation_page.source"))
            self.export.setText(t("observation_page.export"))
            self.reset_limits.setAccessibleName(t("common.reset_defaults"))
            self.reset_limits.setText("")
            self.summary.setVisible(bool(self.summary.text()))
        else:
            self.reset_limits.setText(t("common.reset_defaults"))
        self.reset_limits.setToolTip(t("observation.reset_limits_tip"))
        self.size_limit.setSuffix(t("observation.mib"))
        self.segments.setPrefix(t("observation.parts"))
        self.size_limit.setToolTip(t("observation.rotation"))
        self.segments.setToolTip(t("observation.rotation"))
        self.filters.retranslate()
        self.inspector.retranslate()
        self.model.headerDataChanged.emit(
            Qt.Orientation.Horizontal, 0, self.model.columnCount() - 1
        )
        if self.model.rows:
            self.model.dataChanged.emit(
                self.model.index(0, 0),
                self.model.index(len(self.model.rows) - 1, self.model.columnCount() - 1),
            )
        self._selection()
        self._show_source()
        self._controls()

    def shutdown(self) -> None:
        self._closing = False
        self._timer.stop()
        self._cancel.set()
        if self._index:
            self._index.close()
            self._index = None
        self._page = None
        self.model.update_page(None)
        self.inspector.display(None)
        self.hide()

    def flushed(self) -> bool:
        return (
            (self._receiver is None or (self._index is None and self._receiver.done.is_set()))
            and not self.writing
            and (self._task is None or self._task.done())
        )

    def finish_io(self) -> None:
        self._cancel.set()
        if self.live:
            self._stop()

    def report_failure(self) -> None:
        if self._task and self._task.done():
            self._complete(self._task)
        key = self._message if self._message == "observation.write_failed" else ""
        if self._writer and self._writer.progress.state in ("io_error", "limit", "overflow"):
            key = "observation.writer." + self._writer.progress.state
        if key:
            t = self.ctx.t
            messages.inform(self, t("observation.title"), t(key), t("common.close"), error=True)
        self._writer = None
        self._message = ""

    def reject(self) -> None:
        if not self._workspace:
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.finish_io()
        if not self.flushed():
            self._closing = True
            event.ignore()
            return
        self._closing = False
        self.report_failure()
        self.shutdown()
        event.accept()
