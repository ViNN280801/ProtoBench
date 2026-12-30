"""Desktop routes keep the live session controllers behind a single navigation rail."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QSignalBlocker, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.device_catalog import CatalogDevice, read_catalog
from protobench_engine.transport import ChannelState
from protobench_ui.presentation.connection.profile_tools import file_task
from protobench_ui.presentation.desktop_chrome import Chrome, symbol
from protobench_ui.presentation.session_tab import SessionTab

if TYPE_CHECKING:
    from protobench_ui.presentation.connection.device_catalog import DeviceCatalog
    from protobench_ui.presentation.main_window import MainWindow
    from protobench_ui.presentation.observation import ObservationWindow
    from protobench_ui.presentation.run_history import RunHistory
    from protobench_ui.presentation.settings_window import SettingsWindow


_TOOLS = ("terminal", "protocol", "programs", "plots")
_TITLES = {"catalog": "catalog.title", "protocol": "desktop.editor", "history": "desktop.logs"}


class Desktop(Chrome):
    def __init__(self, window: MainWindow, menus: tuple[QMenu, ...]) -> None:
        super().__init__(window.ctx, window, self.navigate, window.dock_host)
        self.owner = window
        self.section = ""
        self._return_to = "home"
        self._tools: dict[SessionTab, str] = {}
        self._recent: list[str] = []
        self._library: tuple[CatalogDevice, ...] = ()
        self._catalogs: dict[SessionTab, DeviceCatalog] = {}
        self._history: RunHistory | None = None
        self._settings: SettingsWindow | None = None
        self._syncing = False
        self._connection_action = ""
        self.stack = QStackedWidget(self)
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        # A tall dock can leave less height than a full set of controls needs. Keep the
        # heading and its actions in place and let the page scroll in the remaining space.
        line = self.fontMetrics().height()
        pages = QScrollArea(self)
        pages.setFrameShape(QFrame.Shape.NoFrame)
        pages.setWidgetResizable(True)
        pages.setMinimumHeight(10 * line)
        pages.setWidget(self.stack)
        pages.viewport().setAutoFillBackground(False)
        self.stack.setAutoFillBackground(False)
        # A restored maximized window can still have a pending native layout. Keep
        # both the central widget and dock in their host and move only the tabs.
        self.content.insertWidget(1, pages, 1)
        self.workspace = window.tabs
        self.stack.addWidget(self.workspace)
        self.home = QWidget(self.stack)
        self.home_layout = QVBoxLayout(self.home)
        self.home_layout.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self.home)
        self._home_body: QWidget | None = None
        self._home_compact: bool | None = None
        self._viewport = pages.viewport()
        self._viewport.installEventFilter(self)
        self._error = False
        # Keep shortcuts, window actions and native menus reachable from a single menu.
        for menu in menus:
            self.menu.addMenu(menu)
        window.menuBar().hide()
        window.tabs.tabBar().hide()
        window.new_tab_button.hide()
        self.session_menu.aboutToShow.connect(self._sessions)
        self.tools["history"].setEnabled(False)
        self.nav["history"].setEnabled(False)
        self._commands: list[Callable[[], object] | None] = [None, None]
        self.primary.clicked.connect(partial(self._run, 0))
        self.secondary.clicked.connect(partial(self._run, 1))
        self.status = QPushButton(window)
        self.status.setObjectName("desktop_exchange")
        self.status.clicked.connect(partial(window.exchange.show_tab, 0))
        window.statusBar().addPermanentWidget(self.status)
        window.statusBar().addPermanentWidget(QLabel(self.ctx.version, window))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh)
        self.timer.start(250)
        layout = window.centralWidget().layout()
        assert layout is not None
        layout.addWidget(self)

    @property
    def tab(self) -> SessionTab:
        current = self.owner.tabs.currentWidget()
        assert isinstance(current, SessionTab)
        return current

    def start(self) -> None:
        self.restyle()
        self.retranslate()
        window = self.owner
        for name in _TOOLS:
            action = window.actions_["view_" + name]
            action.triggered.connect(partial(self.navigate, name))
        try:
            self._library = file_task(lambda: read_catalog(self.ctx.protocol_files()))
        except (OSError, ValueError):
            self._error = True
        self.select_session(self.tab)
        self._refresh()
        if self.section == "catalog":
            self._catalogs[self.tab].search.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.nav["catalog"].setFocus(Qt.FocusReason.OtherFocusReason)

    def _run(self, slot: int) -> None:
        command = self._commands[slot]
        if command is not None:
            command()

    def _sessions(self) -> None:
        menu = self.session_menu
        menu.clear()
        for index in range(self.owner.tabs.count()):
            label = self.owner.tabs.tabText(index).replace("&", "&&")
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(index == self.owner.tabs.currentIndex())
            action.triggered.connect(partial(self.owner.tabs.setCurrentIndex, index))
        menu.addSeparator()
        index = self.owner.tabs.currentIndex()
        for delta, key in ((-1, "desktop.left"), (1, "desktop.right")):
            target = index + delta
            move = menu.addAction(self.ctx.t(key))
            move.setEnabled(0 <= target < self.owner.tabs.count())
            move.triggered.connect(partial(self.owner.sessions.move, index, target))
        menu.addSeparator()
        for key in ("file_new_session", "session_rename", "file_close_session"):
            menu.addAction(self.owner.actions_[key])

    def update_session(self) -> None:
        if self.section == "home" and self._home_body is not None:
            listing = self._home_body.findChild(QListWidget, "recent_sessions")
            if listing is not None:
                names = {s.id: s.name for s in self.owner.sessions.sessions}
                for row in range(listing.count()):
                    item = listing.item(row)
                    name = names.get(item.data(Qt.ItemDataRole.UserRole))
                    if name is not None and item.text() != name:
                        item.setText(name)
                        item.setToolTip(name)
        index = self.owner.tabs.currentIndex()
        if index < 0:
            return
        title = self.owner.tabs.tabText(index)
        metrics = self.session.fontMetrics()
        text = metrics.elidedText(title, Qt.TextElideMode.ElideRight, metrics.height() * 15)
        self.session.setText(text.replace("&", "&&"))
        self.session.setToolTip(title)
        self._caption()

    def _caption(self) -> None:
        if not self.section:
            return
        t = self.ctx.t
        key = _TITLES.get(self.section, "desktop." + self.section)
        self.title.setText(t(key))
        if self.section == "catalog":
            label = t("desktop.inventory", count=len(self._library))
        else:
            label = f"{t('app.name')} / {self.session.text().replace('&&', '&')}"
        self.eyebrow.set_caption(label.upper())

    def _refresh(self) -> None:
        if not self.section or self.owner.tabs.currentIndex() < 0:
            return
        tab = self.tab
        channel = tab.panel.channel
        online = channel is not None and channel.state == ChannelState.OPEN
        label = self.ctx.t("desktop.active" if online else "desktop.offline")
        text = f"{label}   ·   {self.ctx.t('desktop.exchange')}"
        if text != self.status.text():
            self.status.setText(text)
        if self.section == "connection":
            self._connection_action = (
                "session_connect"
                if channel is None or channel.state in (ChannelState.CLOSED, ChannelState.FAILED)
                else "session_disconnect"
            )
            target = tab.panel.connect_button
            if self.primary.text() != target.text():
                self.primary.setText(target.text())
                self.primary.setAccessibleName(target.text())
            self.primary.setEnabled(target.isEnabled())
            observer = self.owner.observation
            self.secondary.setEnabled(
                self.ctx.external is not None
                and not (observer and (observer.live or observer.busy or observer.writing))
            )
        elif self.section == "catalog" and tab in self._catalogs:
            enabled = self._catalogs[tab].apply_button.isEnabled()
            self.primary.setEnabled(enabled and tab.catalog_available())
            self.primary.setToolTip("" if tab.catalog_available() else self.ctx.t("catalog.busy"))
        elif self.section == "observation" and self.owner.observation is not None:
            obs = self.owner.observation
            self.primary.setEnabled(obs.export.isEnabled())
            self.primary.setText(obs.export.text())
            self.primary.setAccessibleName(obs.export.text())
            self.secondary.setAccessibleName(obs.open_file.text())
            self.secondary.setEnabled(obs.open_file.isEnabled())
            self.secondary.setText(obs.open_file.text())
        elif self.section == "programs":
            run = tab.programs.buttons["run"]
            self.primary.setEnabled(run.isEnabled())
            self.primary.setText(run.text())
            self.primary.setToolTip(run.toolTip())
            self.primary.setAccessibleName(run.text())
        elif self.section == "protocol":
            save = self.owner.actions_["file_save"]
            self.primary.setEnabled(save.isEnabled())
            self.primary.setToolTip(save.toolTip())
        elif self.section == "history" and self._history is not None:
            self.primary.setEnabled(self._history.export_button.isEnabled())

    def select_session(self, tab: SessionTab) -> None:
        """Connect once even when a session is reordered, closed or restored."""
        if tab.session.id in self._recent:
            self._recent.remove(tab.session.id)
        self._recent.insert(0, tab.session.id)
        if tab not in self._tools:
            self._tools[tab] = "catalog" if self._library else "home"
            tab.work.currentChanged.connect(partial(self._tool_selected, tab))
            tab.panel.programs_requested.connect(partial(self.navigate, "programs"))
            tab.panel.protocol_requested.connect(partial(self.navigate, "protocol"))
            tab.panel.devices_requested.connect(self.owner.actions_["session_devices"].trigger)
            tab.terminal.exchange_requested.connect(partial(self.owner.exchange.show_tab, 0))
            tab.panel.draft_changed.connect(partial(self._invalidate, tab))
            tab.protocol.changed.connect(partial(self._reference, tab))
            tab.show_workspace(connection=False)
        self.update_session()
        self.navigate(self._tools[tab])
        self._reference(tab)

    def _reference(self, tab: SessionTab) -> None:
        ref = tab.protocol.reference_entry
        device = next((item for item in self._library if item.entry == ref), None)
        tab.panel.set_reference(
            ref, device.name if device else "", device.command_count if device else None
        )

    def _tool_selected(self, tab: SessionTab, index: int) -> None:
        if self._syncing or index not in range(len(_TOOLS)) or tab not in self._tools:
            return
        self._tools[tab] = _TOOLS[index]
        if self.owner.tabs.currentWidget() is tab:
            self.navigate(_TOOLS[index])

    def forget(self, tab: SessionTab) -> None:
        self._tools.pop(tab, None)
        if tab.session.id in self._recent:
            self._recent.remove(tab.session.id)
        self._discard_catalog(tab)

    def _invalidate(self, tab: SessionTab) -> None:
        if self.stack.currentWidget() is not self._catalogs.get(tab):
            self._discard_catalog(tab)

    def _discard_catalog(self, tab: SessionTab) -> None:
        catalog = self._catalogs.pop(tab, None)
        if catalog is not None:
            self.stack.removeWidget(catalog)
            catalog.dispose()
            catalog.deleteLater()

    def _open_catalog(self) -> None:
        from protobench_ui.presentation.connection.device_catalog import DeviceCatalog

        tab = self.tab
        if tab not in self._catalogs:
            catalog = DeviceCatalog(
                self.ctx,
                self._library,
                self.stack,
                tab.protocol.reference_entry,
                tab.panel.draft(),
                tab.bridge.last,
                embedded=True,
            )
            self._catalogs[tab] = catalog
            catalog.accepted.connect(partial(self._apply_catalog, tab, catalog))
            catalog.availability_changed.connect(self._refresh)
            self.stack.addWidget(catalog)
        self._page("catalog", self._catalogs[tab])

    def _apply_catalog(self, tab: SessionTab, catalog: DeviceCatalog) -> None:
        if tab is not self.tab or self.stack.currentWidget() is not catalog:
            return
        choice = catalog.selection
        if choice is not None and tab.apply_catalog(choice):
            self.navigate("programs" if choice.program else "connection")
            self._discard_catalog(tab)
            self._reference(tab)

    def profile_applied(self, tab: SessionTab) -> None:
        self._discard_catalog(tab)
        if tab is self.owner.tabs.currentWidget():
            self.navigate("connection")

    def _connect_current(self, tab: SessionTab) -> None:
        if tab is not self.owner.tabs.currentWidget() or self.section != "connection":
            return
        # Compare the command shown to the operator and use the direction-guarded action.
        if self.primary.text() == tab.panel.connect_button.text() and self._connection_action:
            self.owner.actions_[self._connection_action].trigger()
        self._refresh()

    def select_work(self, index: int) -> None:
        self._navigate_work(_TOOLS[index])

    def _navigate_work(self, section: str) -> None:
        tab = self.tab
        self._syncing = True
        try:
            tab.show_workspace(connection=section == "connection")
            if section in _TOOLS:
                tab.work.setCurrentIndex(_TOOLS.index(section))
        finally:
            self._syncing = False
        self._page(section, self.workspace)

    def navigate(self, section: str) -> None:
        if section == "catalog" and not self._library:
            section = "home"
        if section in _TOOLS or section == "connection":
            self._navigate_work(section)
        elif section == "catalog":
            self._open_catalog()
        elif section == "home":
            self._show_home()
        elif section == "settings":
            self.show_settings(None)
        elif section == "history":
            self.owner.run_logs.trigger()
        elif section == "observation":
            self.owner.observe_action.trigger()
        elif section in ("new", "about"):
            self.owner.actions_["file_new_session" if section == "new" else "help_about"].trigger()

    def _page(self, section: str, page: QWidget) -> None:
        if self._settings is not None and page is not self._settings:
            old, self._settings = self._settings, None
            if not old.isHidden():
                old.reject()
            self.stack.removeWidget(old)
            old.deleteLater()
        self.section = section
        if section not in ("settings", "history", "observation"):
            self._tools[self.tab] = section
        nav = self.nav["catalog" if section == "home" else section]
        nav.setChecked(True)
        nav.setFocus(Qt.FocusReason.OtherFocusReason)
        if self.rail.section_scroll.isAncestorOf(nav):
            self.rail.section_scroll.ensureWidgetVisible(nav)
        panel = self.owner.actions_["view_connection_panel"]
        with QSignalBlocker(panel):
            panel.setChecked(section == "connection")
        self.stack.setCurrentWidget(page)
        self._caption()
        self._sync_page()

    def _sync_page(self) -> None:
        # Side docks can leave a narrow viewport. Keep the translated inspector tabs
        # inside the program page and let the outer scroll area handle the overflow.
        line = self.fontMetrics().height()
        width = 38 * line
        if self.section == "programs":
            width = max(width, self.tab.programs.minimumSizeHint().width())
        self.stack.setMinimumSize(width, 0 if self.section == "home" else 21 * line)
        self._actions()
        self._refresh()

    def _action(self, slot: int, key: str, icon: str, fn: Callable[[], object]) -> None:
        button = (self.primary, self.secondary)[slot]
        button.setText(self.ctx.t(key))
        button.setAccessibleName(button.text())
        button.setEnabled(True)
        button.setToolTip("")
        button.setIcon(self.ctx.icons.icon(icon) if icon and slot else QIcon())
        self._commands[slot] = fn
        button.show()

    def _listen(self) -> None:
        kind = self.tab.panel.kind
        self.owner.observe_action.trigger()
        if self.owner.observation is not None:
            self.owner.observation.choose_interface(kind)

    def _actions(self) -> None:
        self.primary.hide()
        self.secondary.hide()
        self._commands = [None, None]
        if self.section == "catalog":
            self._action(1, "desktop.profiles", "conn-profile", self.owner.open_profiles)
            self._action(0, "desktop.apply", "", self._catalogs[self.tab].apply_embedded)
            ink = self.ctx.themes.theme.colors["highlighted_text"]
            self.primary.setIcon(QIcon(symbol("apply", ink)))
        elif self.section == "home":
            self._action(0, "desktop.new_session", "session-new", self.owner.new_session)
        elif self.section == "connection":
            self._action(1, "observation.external", "discover", self._listen)
            self._action(
                0, "action.session_connect", "connect", partial(self._connect_current, self.tab)
            )
        elif self.section == "terminal":
            self._action(1, "desktop.connection", "connect", partial(self.navigate, "connection"))
            self._action(0, "desktop.observation", "discover", self.owner.observe_action.trigger)
        elif self.section == "protocol":
            self._action(1, "desktop.library", "open", self.tab.protocol.open_reference_library)
            self._action(0, "action.file_save", "save", self.owner.actions_["file_save"].trigger)
        elif self.section == "programs":
            self._action(1, "desktop.example", "open", self.tab.programs.open_library_programs)
            self._action(0, "action.program_run", "run", self.owner.actions_["program_run"].trigger)
        elif self.section == "plots":
            self._action(1, "desktop.add_plot", "add-series", self.tab.plots.add_plot.click)
            self._action(0, "desktop.export", "export-data", self.tab.plots.export.click)
        elif self.section == "settings" and self._settings is not None:
            self._action(0, "desktop.done", "", self._settings.accept)
            self.primary.setIcon(
                QIcon(symbol("apply", self.ctx.themes.theme.colors["highlighted_text"]))
            )
        elif self.section == "observation" and self.owner.observation is not None:
            obs = self.owner.observation
            self._action(0, "desktop.export", "export-data", obs.export.click)
            self._action(1, "observation.open", "open", obs.open_file.click)
        elif self.section == "history" and self._history is not None:
            self._action(0, "desktop.export", "export-data", self._history.export_button.click)

    def show_settings(self, page: str | None) -> None:
        from protobench_ui.presentation.settings_window import SettingsWindow

        if self._settings is not None and page is None:
            return
        if self._settings is None:
            self._return_to = self._tools[self.tab]
        else:
            self._settings.accept()
        dialog = SettingsWindow(
            self.ctx, self.stack, page, embedded=True, layouts=self.owner.layouts
        )
        self._settings = dialog
        self.stack.addWidget(dialog)
        dialog.finished.connect(partial(self._done, dialog))
        self._page("settings", dialog)

    def _done(self, dialog: QDialog, _result: int) -> None:
        if self._settings is dialog:
            self._settings = None
            self.stack.removeWidget(dialog)
            dialog.deleteLater()
            self.navigate(self._return_to)

    def show_observation(self, window: ObservationWindow) -> None:
        if self.stack.indexOf(window) < 0:
            window.setParent(self.stack, Qt.WindowType.Widget)
            window.setObjectName("observation_window")
            window.prepare_workspace()
            self.stack.addWidget(window)
        self._page("observation", window)

    def install_history(self, history: RunHistory) -> None:
        self._history = history
        history.setParent(self.stack, Qt.WindowType.Widget)
        history.setObjectName("desktop_history")
        history.prepare_workspace()
        self.stack.addWidget(history)
        self.tools["history"].setEnabled(True)
        self.nav["history"].setEnabled(True)
        self.owner.run_logs.triggered.connect(self._open_history)
        history.interrupted_found.connect(self._open_history)

    def _open_history(self) -> None:
        if self._history is not None:
            self._page("history", self._history)
            self._history.show_logs()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and watched is self._viewport:
            if self.section == "home" and self._home_body is not None:
                self._fit_home()
        return super().eventFilter(watched, event)

    def _fit_home(self) -> None:
        # Measure the visible area, not the page that can extend below the dock.
        line = self.fontMetrics().height()
        compact = self._viewport.height() < 24 * line
        if compact == self._home_compact:
            return
        self._home_compact = compact
        direction = QBoxLayout.Direction
        self._open_links.setDirection(direction.LeftToRight if compact else direction.TopToBottom)
        self._home_bottom.setStretch(1, 2 if compact else 1)
        self._home_sessions.setMinimumHeight(2 * line if compact else 0)
        self._home_sessions.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Ignored if compact else QSizePolicy.Policy.Expanding,
        )
        for card in self._home_boxes:
            if compact:
                side, top = 2 * line // 3, line // 3
                card.setContentsMargins(side, top, side, top)
            else:
                card.unsetContentsMargins()
            card.setSpacing(line // 4 if compact else -1)
        for button, height in self._home_buttons:
            button.setMinimumHeight((2 if compact else height) * line)
            button.setIconSize(QSize(line, line) if compact else self.brand.iconSize())
        # Button minimums change immediately. Resize their cards in this same layout pass.
        for card in self._home_boxes:
            card.activate()
        self._cards_layout.activate()

    def _show_home(self) -> None:
        if self._home_body is not None:
            self.home_layout.removeWidget(self._home_body)
            self._home_body.hide()
            self._home_body.deleteLater()
        self._home_buttons: list[tuple[QPushButton, int]] = []
        self._home_compact = None
        self._home_body = self._home_cards()
        self._fit_home()
        self.home_layout.addWidget(self._home_body)
        self._page("home", self.home)

    def _home_cards(self) -> QWidget:
        body = QWidget(self.home)
        self._cards_layout = layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        quick = self._card(body, "desktop.new_session")
        if not self._library:
            hint = QLabel(
                self.ctx.t("catalog.read_error" if self._error else "desktop.empty"), body
            )
            hint.setWordWrap(True)
            quick.addWidget(hint)
        row = QHBoxLayout()
        quick.addLayout(row)
        for name in ("catalog" if self._library else "profiles", "connection", "simulator"):
            row.addWidget(self._shortcut(body, name, 4), 1)
        layout.addWidget(quick.parentWidget())
        bottom = QHBoxLayout()
        bottom.setSpacing(self.fontMetrics().height())
        sessions = self._card(body, "desktop.sessions")
        listing = QListWidget(body)
        listing.setObjectName("recent_sessions")
        listing.setAccessibleName(self.ctx.t("desktop.sessions"))
        listing.setTextElideMode(Qt.TextElideMode.ElideRight)
        listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        ordered = {s.id: s.name for s in self.owner.sessions.sessions}
        for sid in dict.fromkeys((*self._recent, *ordered)):
            if sid not in ordered:
                continue
            item = QListWidgetItem(self.ctx.icons.icon("ch-serial"), ordered[sid], listing)
            item.setData(Qt.ItemDataRole.UserRole, sid)
            item.setToolTip(ordered[sid])
        listing.itemClicked.connect(self._resume)
        listing.itemActivated.connect(self._resume)
        sessions.addWidget(listing, 1)
        bottom.addWidget(sessions.parentWidget(), 1)
        links = self._card(body, "desktop.open")
        self._home_boxes = (quick, sessions, links)
        self._home_bottom = bottom
        self._home_sessions = listing
        self._open_links = QVBoxLayout()
        links.addLayout(self._open_links)
        for name in ("protocol", "programs", "observation"):
            self._open_links.addWidget(self._shortcut(body, name, 2))
        links.addStretch()
        bottom.addWidget(links.parentWidget(), 1)
        layout.addLayout(bottom, 1)
        return body

    def _resume(self, item: QListWidgetItem) -> None:
        sid = item.data(Qt.ItemDataRole.UserRole)
        for index, session in enumerate(self.owner.sessions.sessions):
            if session.id == sid:
                self.owner.tabs.setCurrentIndex(index)
                if self.section == "home":
                    self.navigate("terminal")
                return

    def _card(self, body: QWidget, heading: str) -> QVBoxLayout:
        card = QFrame(body)
        card.setProperty("role", "card")
        box = QVBoxLayout(card)
        title = QLabel(self.ctx.t(heading), card)
        title.setProperty("role", "heading")
        box.addWidget(title)
        return box

    def _shortcut(self, body: QWidget, name: str, height: int) -> QPushButton:
        button = QPushButton(self.ctx.t("desktop." + name), body)
        glyph = {"profiles": "connection", "simulator": "plots"}.get(name, name)
        c = self.ctx.themes.theme.colors
        button.setIcon(QIcon(symbol(glyph, c["accent"], c["highlight_soft"])))
        self._home_buttons.append((button, height))
        button.clicked.connect(partial(self._home_action, name))
        return button

    def _home_action(self, name: str) -> None:
        if name == "profiles":
            self.owner.open_profiles()
        elif name == "simulator":
            if self.tab.open_photometer_example():
                self.navigate("programs")
        else:
            self.navigate(name)

    def restyle(self) -> None:
        super().restyle()
        if self.section:
            self._sync_page()

    def retranslate(self) -> None:
        super().retranslate()
        self.update_session()
        if self.section == "home":
            self._show_home()
        elif self.section:
            self._sync_page()
