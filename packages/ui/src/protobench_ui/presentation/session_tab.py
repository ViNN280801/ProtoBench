"""Content of a session tab (UX13 C): the side connection panel and its narrow icon rail
(UX17), the device frame that opens beside the panel or over the work area, and work tabs.
The "where to start" card with language and theme (UX77) sits above the terminal.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QScrollArea,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.device_catalog import CatalogChoice
from protobench_observation.exchange import Exchange
from protobench_engine.session import EventKind
from protobench_engine.transport import ChannelState, Frame
from protobench_ui.application.settings.monitor import LIMIT
from protobench_transports.devices import ChannelKind
from protobench_ui.application.protocol_editor import Checked
from protobench_ui.application.sessions import Session
from protobench_ui.application.edits import Edit
from protobench_ui.application.settings.app_keys import DETAILS_OPEN, THEME, language_key
from protobench_ui.application.themes import THEME_ORDER
from protobench_ui.application.experiment_editor import CodecPort, FilesPort
from protobench_ui.application.photometer_example import (
    EXAMPLE_ROLE_ID,
    ExampleServerPort,
    ensure_program_file,
    ensure_protocol_file,
    example_file_paths,
    photometer_connection_profile,
    photometer_program_model,
    photometer_protocol_draft,
    upsert_example_profile,
)
from protobench_core.validation import Issue, Level
from protobench_ui.presentation.areas.plots import PlotsArea
from protobench_ui.presentation.areas.programs import ProgramsArea
from protobench_ui.presentation.areas.protocol_editor import ProtocolArea
from protobench_ui.presentation.areas.terminal import TerminalArea
from protobench_ui.presentation.connection.connection_panel import ConnectionPanel
from protobench_ui.presentation.connection.device_details import DeviceDetailsFrame
from protobench_ui.presentation.connection.discovery_qt import DiscoveryBridge
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.undo_qt import QtHistory


class SessionTab(QWidget):
    """One session: its undo history and its work area."""

    def __init__(
        self,
        ctx: UiContext,
        session: Session,
        history: QtHistory,
        bridge: DiscoveryBridge | None = None,
        on_not_implemented: Callable[[], None] | None = None,
        push_window: Callable[[Edit], None] | None = None,
    ) -> None:
        super().__init__()
        self._ctx = ctx
        self.session = session
        self.history = history
        self._details_open = False
        self._example_server: ExampleServerPort | None = None
        self._example_closed = False
        self.example_status_message = ""
        self._details_overlay_mode = False
        self._workspace: bool | None = None
        self._connection_visible = True
        self._rail_mode = False
        self._connection_overlay_open = False
        self._connection_mark_name = "disconnected"
        self._full_panel_width = 0
        self._panel_percent = 25
        self.setObjectName(f"session_{session.id}")
        self.bridge = bridge or DiscoveryBridge(None, None, parent=self)
        card = QFrame(self)
        card.setProperty("role", "card")
        card.setFrameShape(QFrame.Shape.StyledPanel)
        self._title = QLabel(card)
        font = self._title.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        self._title.setFont(font)
        self._hint = QLabel(card)
        self._hint.setWordWrap(True)
        self._hint.setProperty("role", "muted")
        self._hint.setTextFormat(Qt.TextFormat.PlainText)
        self.language = QComboBox(card)
        self.language.setObjectName("start_language")
        self.theme = QComboBox(card)
        self.theme.setObjectName("start_theme")
        self._form = QFormLayout()
        self._form.addRow(QLabel(card), self.language)
        self._form.addRow(QLabel(card), self.theme)
        self.example_button = QPushButton(card)
        self.example_button.setObjectName("start_example_photometer")
        self.example_button.setProperty("role", "send")
        self._example_icon = "play" if self._ctx.icons.has_file("play") else "run"
        self._form.addRow(self.example_button)
        self.open_profile = QPushButton(card)
        self._form.addRow(self.open_profile)
        inner = QVBoxLayout(card)
        inner.addWidget(self._title)
        inner.addWidget(self._hint)
        inner.addLayout(self._form)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setObjectName("session_splitter")
        self.splitter.setChildrenCollapsible(False)
        self.panel = ConnectionPanel(
            ctx,
            self.bridge,
            on_not_implemented,
            parent=self.splitter,
            push=push_window or self.history.push,
        )
        self.open_profile.clicked.connect(self.panel.profiles_requested.emit)
        self.example_button.clicked.connect(self.open_photometer_example)
        self.destroyed.connect(self._close_example_server)
        self.details = DeviceDetailsFrame(ctx, self.hide_details, self.splitter)
        self.details.profile_names = self.panel.matching_profiles
        self.details.hide()
        self._details_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.details)
        self._details_escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._details_escape.activated.connect(self.hide_details)
        self.work = QTabWidget(self.splitter)
        self.work.setObjectName("work_tabs")
        self.work.setDocumentMode(True)
        self.catalog_button = QPushButton(self.work)
        self.catalog_button.setObjectName("open_device_catalog")
        self.catalog_button.clicked.connect(self.open_catalog)
        self.work.setCornerWidget(self.catalog_button)
        self.details_overlay = QFrame(self.work)
        self.details_overlay.setObjectName("device_details_overlay")
        self.details_overlay.setProperty("role", "card")
        self.details_overlay.setFrameShape(QFrame.Shape.StyledPanel)
        self._overlay_layout = QVBoxLayout(self.details_overlay)
        self._overlay_layout.setContentsMargins(0, 0, 0, 0)
        self.details_overlay.hide()
        self._details_layout_timer = QTimer(self)
        self._details_layout_timer.setSingleShot(True)
        self._details_layout_timer.timeout.connect(self._update_layout_modes)
        self.rail = QFrame(self)
        self.rail.hide()
        self.rail.setObjectName("connection_rail")
        self.rail.setProperty("role", "rail")
        self.rail.setFixedWidth(40)
        self.rail_button = QToolButton(self.rail)
        self.rail_button.setObjectName("connection_rail_button")
        self.rail_button.setAutoRaise(True)
        self.rail_button.setIconSize(QSize(24, 24))
        self.rail_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.rail_button.clicked.connect(self.show_connection_overlay)
        self.rail_mark = QLabel(self.rail)
        self.rail_mark.setObjectName("connection_rail_mark")
        self.rail_mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rail_layout = QVBoxLayout(self.rail)
        rail_layout.setContentsMargins(0, 4, 0, 4)
        rail_layout.addWidget(self.rail_button, 0, Qt.AlignmentFlag.AlignHCenter)
        rail_layout.addWidget(self.rail_mark, 0, Qt.AlignmentFlag.AlignHCenter)
        rail_layout.addStretch(1)
        self.panel_overlay = QFrame(self.work)
        self.panel_overlay.setObjectName("connection_panel_overlay")
        self.panel_overlay.setProperty("role", "card")
        self.panel_overlay.setFrameShape(QFrame.Shape.StyledPanel)
        self._panel_overlay_layout = QVBoxLayout(self.panel_overlay)
        self._panel_overlay_layout.setContentsMargins(0, 0, 0, 0)
        self.panel_overlay.hide()
        self._connection_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.panel_overlay)
        self._connection_escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._connection_escape.activated.connect(self.hide_connection_overlay)
        scroll = QScrollArea(self.work)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        terminal_page = QWidget()
        scroll.setWidget(terminal_page)
        self.terminal = TerminalArea(ctx, terminal_page, on_not_implemented)
        self.log = Exchange(session.id, ctx.settings.get(LIMIT))
        channel = self.panel.channel
        if channel:
            channel.delivery.observer = self.log.post
            channel.delivery.configure = self.log.configure
            self.destroyed.connect(
                channel.subscribe(frozenset({EventKind.STATE}), lambda _: self._on_kind())
            )
        self.terminal.bind(channel, self.log)
        self.card = card
        self.panel.kind_changed.connect(self._on_kind)
        self.panel.network_advanced.tls_enabled.toggled.connect(self._on_kind)
        self._on_kind()
        # No alignment flag on the card: a box layout honours the word-wrapped hint's
        # height-for-width only for items without alignment; side stretches centre it.
        card.setMaximumWidth(card.fontMetrics().averageCharWidth() * 64)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card, 3)
        row.addStretch(1)
        page_layout = QVBoxLayout(terminal_page)
        # Thin top and bottom margins: the work tabs already frame the page, and the session
        # area is short at the minimum window size beside the exchange dock.
        margins = page_layout.contentsMargins()
        page_layout.setContentsMargins(margins.left(), 2, margins.right(), 2)
        page_layout.addLayout(row)
        page_layout.addWidget(self.terminal, 1)
        self.protocol = ProtocolArea(
            ctx, self.work, history=history, push_window=push_window, last_scan=self.bridge.last
        )
        self.terminal.bind_protocol(self._terminal_protocol)
        self.programs = ProgramsArea(ctx, self.work, on_not_implemented)
        self.plots = PlotsArea(ctx, self.work, on_not_implemented)
        self.programs.recording_started.connect(self.plots.bind_recording)
        self.plots.terminal_requested.connect(lambda: self.work.setCurrentIndex(0))
        self._plot_draft = self.protocol.draft
        self.protocol.changed.connect(self._plot_protocol_changed)
        if channel:
            self.destroyed.connect(
                channel.subscribe(frozenset({EventKind.FRAME}), self._plot_frame)
            )
        for page in (scroll, self.protocol, self.programs, self.plots):
            self.work.addTab(page, "")
        self.splitter.setStretchFactor(2, 1)
        em = self.fontMetrics().averageCharWidth()
        self.panel.setMinimumWidth(em * 40)  # from the font, not pixels (quality gates 4)
        self.splitter.setSizes([em * 64, em * 70, em * 110])
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.splitter)
        self.panel.details_requested.connect(self.show_details)
        self.panel.selection_changed.connect(self._on_selection)
        self.language.activated.connect(self._on_language)
        self.theme.activated.connect(self._on_theme)
        self.splitter.installEventFilter(self)
        self.work.installEventFilter(self)
        self._unsubscribe_details = ctx.settings.subscribe(self._on_details_setting)
        self.destroyed.connect(self._unsubscribe_details)
        self.retranslate()
        self._apply_details_open(ctx.settings.get(DETAILS_OPEN))
        self._update_connection_mode()

    def _plot_protocol_changed(self) -> None:
        if self._plot_draft is not self.protocol.draft:
            self._plot_draft = self.protocol.draft
            self.plots.reset_fields()
        if self.protocol.checked is not None:
            self.plots.set_live_protocol(self._terminal_protocol())

    def _plot_frame(self, event: object) -> None:
        # The control queue delivers each decoded frame once, on the UI thread.
        if not isinstance(event, Frame) or event.received is None:
            return
        reply = event.received
        if reply.problem is not None or not reply.command_id:
            return
        fields = {item.id: item.value for item in reply.values if item.field}
        if fields:
            self.plots.receive_fields(reply.command_id, fields, event.t_ns)

    def _terminal_protocol(self) -> Checked | None:
        editor = self.protocol
        checked = editor.checked
        if editor.pending or editor.poll.isActive() or checked is None:
            return None
        if checked.source is None or checked.source() is not editor.draft:
            return None
        if any(i.level == Level.ERROR for i in checked.issues):
            return None
        return checked

    def _on_kind(self) -> None:
        kind = self.panel.kind
        self.card.setVisible(kind is None and self._workspace is None)
        channel = self.panel.channel
        # The editor previews the next open. Never reclassify an active connection.
        if channel is None or channel.state in (ChannelState.CLOSED, ChannelState.FAILED):
            self.log.configure(
                kind or ChannelKind.SERIAL,
                kind in (ChannelKind.TCP_SERVER, ChannelKind.TCP_CLIENT)
                and self.panel.network_advanced.tls_enabled.isChecked(),
            )
        self.terminal.set_server_mode(self.log.channel == ChannelKind.TCP_SERVER)

    def shutdown(self) -> None:
        self._example_closed = True
        self.programs.shutdown()
        self.plots.close_live_plot()
        self._close_example_server()
        self.protocol.shutdown()
        self.terminal.shutdown()
        self.panel.shutdown()

    def _close_example_server(self, *_args: object) -> None:
        server, self._example_server = self._example_server, None
        if server is not None:
            server.close()

    def _report_example(self, code: str, level: Level, **args: object) -> None:
        self.example_status_message = self._ctx.t(code, **args)
        pairs = tuple(sorted((k, str(v)) for k, v in args.items()))
        self.panel.status_requested.emit(Issue(code, pairs, level))

    def catalog_available(self) -> bool:
        channel = self.panel.channel
        return (
            not self._example_closed
            and not self.programs.active
            and (channel is None or channel.state in (ChannelState.CLOSED, ChannelState.FAILED))
        )

    def open_catalog(self) -> bool:
        """Stage a protocol, channel settings and an optional example. Never open a port."""
        from protobench_ui.presentation import messages
        from protobench_ui.application.device_catalog import read_catalog
        from protobench_ui.presentation.connection.device_catalog import DeviceCatalog
        from protobench_ui.presentation.connection.profile_tools import file_task

        t = self._ctx.t
        title = t("catalog.title")
        if not self.catalog_available():
            messages.inform(self, title, t("catalog.busy"), t("common.close"))
            return False
        try:
            catalog = file_task(lambda: read_catalog(self._ctx.protocol_files()))
        except (OSError, ValueError):
            messages.inform(self, title, t("catalog.read_error"), t("common.close"), error=True)
            return False
        if not catalog:
            messages.inform(self, title, t("editor.no_library"), t("common.close"))
            return False
        dialog = DeviceCatalog(
            self._ctx,
            catalog,
            self,
            self.protocol.reference_entry,
            self.panel.draft(),
            self.bridge.last,
        )
        try:
            if not dialog.exec():
                return False
            choice = dialog.selection
        finally:
            dialog.deleteLater()
        return self.apply_catalog(choice)

    def apply_catalog(self, choice: CatalogChoice | None) -> bool:
        """Validate again after browsing. Applying never starts a connection or a run."""
        from protobench_ui.presentation import messages

        t = self._ctx.t
        title = t("catalog.title")
        if choice is None or not self.catalog_available():
            return False
        if (
            self.panel.modified()
            and messages.ask(
                self,
                title,
                t("connection_profiles.discard"),
                [(t("catalog.apply"), "destructive"), (t("common.cancel"), "reject")],
                default=1,
            )
            != 0
        ):
            return False
        if not self.panel.network_advanced.confirm_profile(choice.channel.settings):
            return False
        if choice.program and not self.programs.confirm_discard_changes(self):
            return False
        if not self.catalog_available() or not self.protocol.open_reference(choice.entry):
            return False
        self.panel.apply_draft(choice.channel, None)
        if choice.program:
            self.programs.open_catalog_program(choice.program.model)
            self.work.setCurrentWidget(self.programs)
        else:
            self.work.setCurrentWidget(self.protocol)
        self.panel.status_requested.emit(Issue("catalog.ready", (), Level.WARNING))
        return True

    def open_photometer_example(self) -> bool:
        """Start or reuse the loopback simulator and load its profile, protocol and program."""
        factory = self._ctx.photometer_server_factory
        codec_factory = self._ctx.experiment_codec_factory
        exp_files = self._ctx.experiment_files
        if self._example_closed or factory is None or codec_factory is None or exp_files is None:
            self._report_example("start.example_unavailable", Level.ERROR)
            return False
        if not self.programs.confirm_discard_changes():
            return False
        if not self.protocol.confirm_replace_allowed():
            return False
        created = self._example_server is None
        try:
            server = self._example_server
            if server is None:
                made = cast("ExampleServerPort | None", factory())
                if made is None:
                    raise RuntimeError("photometer server factory returned no server")
                server = made
                self._example_server = server
                server.start()
            return self._finish_photometer_example(server, codec_factory(), exp_files)
        except Exception as exc:
            if created:
                self._close_example_server()
            reason = str(exc) or type(exc).__name__
            self._report_example("start.example_failed", Level.ERROR, reason=reason)
            return False

    def _finish_photometer_example(
        self, server: ExampleServerPort, codec: CodecPort, exp_files: FilesPort
    ) -> bool:
        port = server.port
        name = self._ctx.t("start.example_name")
        profile = photometer_connection_profile(name, port)
        protocol_path, program_path = example_file_paths(self._ctx.settings_path)
        ensure_protocol_file(
            self._ctx.protocol_files(),
            photometer_protocol_draft(name, self._ctx.version),
            protocol_path,
        )
        model = photometer_program_model(
            self._ctx.t("start.example_program_name"), self._ctx.version
        )
        ensure_program_file(codec, exp_files, model, program_path)
        if not self.protocol.open_path(protocol_path, confirm=False):
            raise RuntimeError("protocol editor refused the example file")
        self.programs.set_file_services(codec, exp_files)
        if not self.programs.open_from_path(program_path, discard=True):
            raise RuntimeError("program editor refused the example file")
        entry, all_entries = upsert_example_profile(self._ctx.connection_files, profile)
        self.panel.set_profiles(list(all_entries))
        self.panel.apply_draft(profile.channel, entry)
        channel = self.panel.channel
        ready_to_run = False
        if channel is not None:
            if channel.state in (ChannelState.CLOSED, ChannelState.FAILED):
                if self.panel.connect_button.isEnabled():
                    self.panel.connect_button.click()
            ready_to_run = channel.state in (
                ChannelState.OPEN,
                ChannelState.OPENING,
                ChannelState.RECONNECTING,
            )
            self.programs.rebind_role(EXAMPLE_ROLE_ID, channel.session_id)
        self.work.setCurrentWidget(self.programs)
        # Level has only ERROR and WARNING; show_status renders plain status-bar text for both.
        if ready_to_run:
            self._report_example("start.example_ready", Level.WARNING, port=str(port))
        else:
            self._report_example(
                "start.example_loaded_not_connected", Level.WARNING, port=str(port)
            )
        return True

    def retranslate(self) -> None:
        """Texts and combo items in the current language; selection from the settings."""
        t = self._ctx.t
        self._title.setText(t("start.title"))
        self._hint.setText(t("start.hint"))
        self.open_profile.setText(t("action.session_profiles"))
        self.example_button.setIcon(self._ctx.icons.icon(self._example_icon))
        self.example_button.setText(t("start.example_button"))
        self.example_button.setAccessibleName(t("start.example_button"))
        self.example_button.setToolTip(t("start.example_tooltip"))
        for row, key in ((0, "start.language"), (1, "start.theme")):
            label = self._form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget()
            if isinstance(label, QLabel):
                label.setText(t(key))
        for index, key in enumerate(
            ("work.terminal", "work.protocol", "work.programs", "work.plots")
        ):
            self.work.setTabText(index, t(key))
        self.work.setAccessibleName(t("work.tabs"))
        self.catalog_button.setText(t("catalog.title"))
        self.catalog_button.setIcon(self._ctx.icons.icon("conn-profile"))
        self.catalog_button.setToolTip(t("catalog.hint"))
        self.work.tabBar().setMinimumHeight(self.catalog_button.sizeHint().height())
        self.panel.retranslate()
        self.rail.setAccessibleName(t("action.view_connection_panel"))
        self.rail_button.setText(t("action.view_connection_panel"))
        self.rail_button.setToolTip(t("action.view_connection_panel"))
        self.rail_button.setAccessibleName(t("action.view_connection_panel"))
        self.rail_button.setIcon(self._ctx.icons.icon("ch-serial"))
        self.rail_mark.setAccessibleName(t("action.view_connection_panel"))
        self.panel_overlay.setAccessibleName(t("action.view_connection_panel"))
        self.set_connection_mark(self._connection_mark_name)
        self.details.retranslate()
        self.details_overlay.setAccessibleName(t("connection.details_title"))
        for area in (self.terminal, self.protocol, self.programs, self.plots):
            area.retranslate()
        self.language.setAccessibleName(t("start.language"))
        self.theme.setAccessibleName(t("start.theme"))
        self.sync_from_settings()

    def sync_from_settings(self) -> None:
        """Show the stored language and theme."""
        tr = self._ctx.translator
        self.language.blockSignals(True)
        self.language.clear()
        for lang in tr.languages():
            self.language.addItem(tr.t(f"languages.{lang}"), lang)
        self.language.setCurrentIndex(max(0, self.language.findData(tr.language)))
        self.language.blockSignals(False)
        self.theme.blockSignals(True)
        self.theme.clear()
        for theme_id in THEME_ORDER:
            self.theme.addItem(tr.t(f"theme.{theme_id}"), theme_id)
        self.theme.setCurrentIndex(max(0, self.theme.findData(self._ctx.settings.get(THEME))))
        self.theme.blockSignals(False)

    def _on_language(self, index: int) -> None:
        lang = self.language.itemData(index)
        if isinstance(lang, str):
            self._ctx.settings.set(language_key(lang), lang)

    def _on_theme(self, index: int) -> None:
        theme_id = self.theme.itemData(index)
        if isinstance(theme_id, str):
            self._ctx.settings.set(THEME, theme_id)

    def set_connection_panel_visible(self, visible: bool) -> None:
        """Apply the window action to the full panel or its narrow rail (UX17)."""
        self._connection_visible = visible
        self._update_connection_mode()

    def set_connection_mark(self, name: str) -> None:
        """Set the rail status mark; transport code can use this without touching the rail."""
        pixmap = self._ctx.icons.mark(name).pixmap(QSize(16, 16))
        self._connection_mark_name = name
        self.rail_mark.setPixmap(pixmap)

    def show_connection_overlay(self) -> None:
        """Open the full connection panel over the work area and move keyboard focus to it."""
        if not self._connection_visible:
            return
        if not self._rail_mode:
            self.panel.setFocus()
            return
        self.hide_details()
        self._connection_overlay_open = True
        if self._panel_overlay_layout.indexOf(self.panel) < 0:
            self._panel_overlay_layout.addWidget(self.panel)
        self._fit_panel_overlay()
        self.panel_overlay.show()
        self.panel_overlay.raise_()
        self.panel.show()
        self.panel.setFocus(Qt.FocusReason.OtherFocusReason)

    def hide_connection_overlay(self, restore_focus: bool = True) -> None:
        """Close the overlay, optionally returning focus to its rail button."""
        if not self._connection_overlay_open:
            return
        self._connection_overlay_open = False
        self.panel_overlay.hide()
        if self.panel.parentWidget() is self.panel_overlay:
            self._panel_overlay_layout.removeWidget(self.panel)
        self.panel.hide()
        if restore_focus and self._rail_mode:
            self.rail_button.setFocus()

    def _fit_panel_overlay(self) -> None:
        bounds = self.work.contentsRect()
        if bounds.isEmpty():
            return
        width = min(self.panel.sizeHint().width(), bounds.width())
        self.panel_overlay.setGeometry(bounds.left(), bounds.top(), width, bounds.height())

    def _update_layout_modes(self) -> None:
        self._update_connection_mode()
        if self._connection_overlay_open:
            self._fit_panel_overlay()
        self._update_details_mode()

    def set_panel_percent(self, percent: int) -> None:
        self._panel_percent = percent
        self._full_panel_width = self.width() * percent // 100
        if not self._rail_mode:
            self._set_connection_splitter_width(self._full_panel_width)

    def _set_connection_splitter_width(self, width: int) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) < 2:
            return
        adjusted = [width, *sizes[1:]]
        adjusted[-1] = max(0, sum(sizes) - width - sum(sizes[1:-1]))
        self.splitter.setSizes(adjusted)

    def show_workspace(self, *, connection: bool) -> None:
        """Use a full-width connection editor or the selected session tool."""
        if self._workspace is None:
            self.hide_connection_overlay(False)
            if self.splitter.widget(0) is self.rail:
                self.splitter.replaceWidget(0, self.panel)
                self.rail.setParent(self)
            self._rail_mode = False
            self.rail.hide()
            self.work.tabBar().hide()
            self.catalog_button.hide()
            self.card.hide()
            self.panel.set_workspace(True)
            self.terminal.set_workspace(True)
            self.protocol.show_workspace()
            self.programs.show_workspace()
            self.plots.show_workspace()
        self._workspace = connection
        self.work.setVisible(not connection)
        self._update_layout_modes()

    def _update_connection_mode(self) -> None:
        if self._workspace is not None:
            self.panel.setVisible(self._workspace)
            return
        narrow = self.width() < 1200
        if not self._connection_visible:
            self.hide_connection_overlay(False)
            self.rail.hide()
            self.panel.hide()
            return
        if narrow:
            if not self._rail_mode:
                self.hide_connection_overlay(False)
                sizes = self.splitter.sizes()
                if sizes:
                    if self.isVisible():
                        self._panel_percent = max(1, min(95, 100 * sizes[0] // max(1, sum(sizes))))
                if self.splitter.widget(0) is self.panel:
                    self.splitter.replaceWidget(0, self.rail)
                    self.panel.setParent(self.panel_overlay)
                self._set_connection_splitter_width(40)
                self._rail_mode = True
            self.rail.show()
            if not self._connection_overlay_open:
                self.panel.hide()
            return
        self.hide_connection_overlay(False)
        if self._rail_mode:
            if self.splitter.widget(0) is self.rail:
                self.splitter.replaceWidget(0, self.panel)
                self.rail.setParent(self)
            self._set_connection_splitter_width(self.width() * self._panel_percent // 100)
            self._rail_mode = False
        self.rail.hide()
        self.panel.show()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._details_layout_timer.start(0)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Resize:
            self._details_layout_timer.start(0)
        return super().eventFilter(watched, event)

    def show_details(self) -> None:
        """Open the full device frame in the space available (UX101)."""
        self.hide_connection_overlay(False)
        self.details.show_entry(self.panel.current_entry())
        self._ctx.settings.set(DETAILS_OPEN, True)
        self._apply_details_open(True, move_focus=True)

    def hide_details(self) -> None:
        """Close the full device frame and return to its opener."""
        self._ctx.settings.set(DETAILS_OPEN, False)
        self._apply_details_open(False, restore_focus=True)

    def _on_details_setting(self, name: str) -> None:
        if name == DETAILS_OPEN.name:
            self._apply_details_open(self._ctx.settings.get(DETAILS_OPEN))

    def _apply_details_open(
        self, open_details: bool, *, move_focus: bool = False, restore_focus: bool = False
    ) -> None:
        self._details_open = open_details
        if open_details:
            self.hide_connection_overlay(False)
            self.details.show_entry(self.panel.current_entry())
        self._update_details_mode()
        if open_details:
            if move_focus and self._details_overlay_mode:
                self.details.tree.setFocus()
            return
        self.details.hide()
        self.details_overlay.hide()
        self._move_details_to_splitter()
        self._details_overlay_mode = False
        if restore_focus:
            if self._rail_mode:
                self.rail_button.setFocus()
            else:
                self.panel.details_button.setFocus()

    def _update_details_mode(self) -> None:
        if self._workspace is False:
            self.details.hide()
            self.details_overlay.hide()
            return
        if not self._details_open:
            return
        overlay = self._needs_details_overlay()
        focus = QApplication.focusWidget()
        had_focus = focus is not None and self.details.isAncestorOf(focus)
        if overlay != self._details_overlay_mode:
            if overlay:
                self._move_details_to_overlay()
            else:
                self._move_details_to_splitter()
            self._details_overlay_mode = overlay
        if overlay:
            self._fit_details_overlay()
            self.details_overlay.show()
            self.details_overlay.raise_()
        else:
            self.details_overlay.hide()
        self.details.show()
        if had_focus:
            self.details.tree.setFocus()

    def _needs_details_overlay(self) -> bool:
        if self._workspace is not None:
            return False
        available = self.splitter.contentsRect().width()
        if self._rail_mode or available <= 0:
            return True
        panel_width = self.rail.width() if self._rail_mode else self.panel.sizeHint().width()
        required = (
            panel_width
            + self.details.sizeHint().width()
            + self.work.minimumSizeHint().width()
            + 2 * self.splitter.handleWidth()
        )
        return required > available

    def _move_details_to_overlay(self) -> None:
        if self.details.parentWidget() is self.details_overlay:
            return
        self.details.setParent(self.details_overlay)
        self._overlay_layout.addWidget(self.details)

    def _move_details_to_splitter(self) -> None:
        if self.details.parentWidget() is self.splitter:
            return
        self._overlay_layout.removeWidget(self.details)
        self.details.setParent(self.splitter)
        self.splitter.insertWidget(1, self.details)

    def _fit_details_overlay(self) -> None:
        bounds = self.work.contentsRect()
        margin = self.fontMetrics().averageCharWidth()
        fitted = bounds.adjusted(margin, margin, -margin, -margin)
        if fitted.width() <= 0 or fitted.height() <= 0:
            fitted = bounds
        self.details_overlay.setGeometry(fitted)

    def _on_selection(self) -> None:
        if self.details.isVisible():
            self.details.show_entry(self.panel.current_entry())
