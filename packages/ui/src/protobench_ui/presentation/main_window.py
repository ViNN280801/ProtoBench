"""The main window: menus, session tabs, status bar (UX1-UX12)."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any, cast

import shiboken6
from PySide6.QtCore import QEvent, QEventLoop, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QKeySequence,
    QPaintEvent,
    QUndoGroup,
    QUndoStack,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDialog,
    QInputDialog,
    QMainWindow,
    QMenu,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.presentation.areas.exchange_dock import ExchangeWindow
from protobench_ui.presentation.connection.discovery_qt import DiscoveryBridge

from protobench_engine.programs import ChannelSessionHandle
from protobench_ui.application.protocol_editor import Draft
from protobench_storage.formats.descriptors import ID
from protobench_engine.session import EventKind
from protobench_storage.formats.document import FormatError
from protobench_storage.formats.project import Projection
from protobench_storage.experiment import ExperimentDocument
from protobench_frames.model.protocol import Protocol as ProtocolModel
from protobench_engine.transport import ChannelState
from protobench_ui.presentation.areas.programs import ProgramsArea
from protobench_ui.presentation.program_tab.builder import ProgramSource
from protobench_ui.presentation.program_tab.panels import SessionChoice
from protobench_ui.presentation.program_tab.properties import CommandIds, CommandNames
from protobench_ui.application.devices.aliases import AliasEdit as DeviceAliasEdit
from protobench_ui.application.devices.aliases import AliasError, AliasImport
from protobench_ui.application.edits import Edit
from protobench_ui.application.connection_profiles import ProfileEntry, ProfileConflict
from protobench_ui.presentation.connection.profile_tools import file_task
from protobench_ui.application.sessions import MAX_SESSIONS, Session, SessionManager
from protobench_ui.application.settings import app_keys as keys
from protobench_ui.application.settings import monitor
from protobench_ui.application.shortcut_settings import load_shortcuts
from protobench_ui.application.shortcuts import ShortcutMap
from protobench_ui.application.themes import THEME_ORDER
from protobench_core.validation import Issue, Level, issue
from protobench_ui.presentation import messages
from protobench_ui.presentation.actions_qt import ActionManager, normalise, shortcut_defaults
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_layouts import PanelLayouts
from protobench_ui.presentation.protocol.library_browser import MaterializedProgram
from protobench_ui.presentation.session_tab import SessionTab
from protobench_ui.presentation.settings_window import PathLabel
from protobench_ui.presentation.theme_progress import apply_theme
from protobench_ui.presentation.undo_qt import QtHistory, UndoCommandAdapter
from protobench_ui.presentation.window_input import WindowInputFilter

if TYPE_CHECKING:
    from protobench_ui.presentation.desktop import Desktop
    from protobench_ui.presentation.observation import ObservationWindow
    from protobench_ui.presentation.run_history import RunHistory
    from protobench_ui.presentation.settings_window import ProfileActions

_log = logging.getLogger(__name__)
MIN_SIZE = QSize(960, 600)  # UX16


def _drain_until(done: Callable[[], bool], timeout_ms: int) -> None:
    """Keep processing controller timers under a single deadline for all tabs."""
    if done():
        return
    loop = QEventLoop()
    poll = QTimer(loop)
    poll.timeout.connect(lambda: loop.quit() if done() else None)
    poll.start(10)
    QTimer.singleShot(timeout_ms, loop, loop.quit)
    loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    poll.stop()


def _action_shortcuts(actions: ActionManager, action_id: str) -> list[QKeySequence]:
    try:
        return list(actions[action_id].shortcuts())
    except (KeyError, RuntimeError):
        return []


_MENUS = ("file", "edit", "view", "session", "settings", "help")  # UX1, working menus only
_PROTOCOL_ACTIONS = (
    "file_open_protocol",
    "file_save",
    "file_save_as",
    "file_import_protocol",
    "file_export_protocol",
)
_SESSION_ACTIONS = (
    "session_connect",
    "session_disconnect",
    "program_run",
    "program_pause",
    "program_stop",
    "program_step",
)


def _auto_numbers(names: tuple[str, ...], stored: tuple[str, ...]) -> tuple[int | None, ...]:
    """Decode automatic-number metadata; invalid or legacy metadata means custom names."""
    if len(stored) != len(names):
        return (None,) * len(names)
    numbers: list[int | None] = []
    for text in stored:
        if not text:
            numbers.append(None)
        elif text.isascii() and text.isdigit() and not text.startswith("0"):
            number = int(text)
            if not 1 <= number <= MAX_SESSIONS + 1:
                return (None,) * len(names)
            numbers.append(number)
        else:
            return (None,) * len(names)
    return tuple(numbers)


class MainWindow(QMainWindow):
    """Single main window; owns the session tabs and their undo stacks."""

    first_painted = Signal()

    def __init__(
        self, ctx: UiContext, parent: QWidget | None = None, *, hosted: bool = False
    ) -> None:
        super().__init__(parent)
        if parent is not None:
            self.setWindowFlags(Qt.WindowType.Widget)
        self.ctx = ctx
        self._hosted = hosted or parent is not None
        self.desktop: Desktop | None = None
        self.setObjectName("main_window")
        self.setMinimumSize(MIN_SIZE)
        self._painted = False
        self._closing_confirmed = False
        self._capture_close_failed = False
        self._final_save_failed = False
        self._status: Issue = issue("status.ready")
        self._unsubscribe: list[Callable[[], None]] = []
        self.undo_group = QUndoGroup(self)
        self.window_history = QtHistory(lambda key, args: self.ctx.t(key, **args), self)
        self._profile_entries: list[ProfileEntry] = []
        self._restoring = True
        self.actions_ = ActionManager(ctx.action_specs, ctx.translator, ctx.icons, self)
        self.shortcuts = self._load_shortcuts()
        self.actions_.apply_shortcuts(self.shortcuts)
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("session_tabs")
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setUsesScrollButtons(True)
        self.new_tab_button = QToolButton(self.tabs)
        self.new_tab_button.setObjectName("new_session_button")
        self.new_tab_button.setDefaultAction(self.actions_["file_new_session"])
        self.new_tab_button.setAutoRaise(True)
        self.tabs.setCornerWidget(self.new_tab_button, Qt.Corner.TopRightCorner)
        workspace = QWidget(self)
        stack = QVBoxLayout(workspace)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        self.setCentralWidget(workspace)
        self.dock_host = ExchangeWindow(ctx, workspace)
        stack.addWidget(self.dock_host)
        self.dock_host.content.addWidget(self.tabs, 1)
        self.exchange = self.dock_host.exchange
        self.bridge = DiscoveryBridge(ctx.discovery, ctx.aliases, parent=self)
        self.statusBar().setObjectName("status_bar")
        self.sessions = SessionManager(lambda n: ctx.t("session.default_name", number=n))
        self._tab_of: dict[str, SessionTab] = {}
        self._library_role_targets: dict[str, tuple[ExperimentDocument, dict[str, str]]] = {}
        self._program_unsubs: dict[str, list[Callable[[], None]]] = {}
        self._program_channels: dict[str, Any] = {}
        self._program_drafts: dict[str, Draft] = {}
        self._program_sources: dict[str, ProgramSource] = {}
        self.capture_status = PathLabel("", self)
        self.statusBar().addPermanentWidget(self.capture_status, 1)
        self.capture_status.hide()
        self.rates = PathLabel("", self)
        self.statusBar().addPermanentWidget(self.rates)
        # Status messages must not hide the buttons for reopening the dock.
        self.dock_host.content.addWidget(self.exchange.strip)
        self.exchange.strip.hide()
        self._rate_timer = QTimer(self)
        self._rate_timer.timeout.connect(self._rates)
        self._rate_timer.start(500)
        self._menus: dict[str, QMenu] = {}
        self._theme_group = QActionGroup(self)
        self._language_group = QActionGroup(self)
        self._run_history: RunHistory | None = None
        self.run_logs = QAction(self)
        self.observation: ObservationWindow | None = None
        self.observe_action = QAction(self)
        self.observe_action.setObjectName("observe_session")
        self.observe_action.triggered.connect(self._show_observation)
        self.run_logs.setEnabled(False)
        self._build_menus()
        self._connect()
        self._undo_filter = WindowInputFilter(
            partial(_action_shortcuts, self.actions_, "edit_undo"),
            partial(_action_shortcuts, self.actions_, "edit_redo"),
        )
        self._undo_filter.setParent(self)
        if self._hosted:
            self._undo_filter.local_style = ctx.themes.style_workspace(self)
        if parent is not None:
            for action in self.actions_.actions.values():
                action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.actions_["view_full_screen"].setEnabled(False)
            self.actions_["file_exit"].setEnabled(False)
            parent.destroyed.connect(self.shutdown)
        self._restore()
        self.first_painted.connect(self._schedule_protocols)
        if ctx.runs is not None:
            self.first_painted.connect(self._start_run_history, Qt.ConnectionType.QueuedConnection)
        self.layouts.restore()
        settings = ctx.settings
        first_layout = (
            not settings.has(monitor.COLLAPSED)
            and not settings.get(keys.MAIN_STATE)
            and not settings.get(monitor.LAST_LAYOUT)
        )
        if first_layout or settings.get(monitor.COLLAPSED):
            self.exchange.collapse_panel()
            self._on_exchange_visible(False)
        self.retranslate()
        # Avoid a Python callback for every construction event during session restore.
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._undo_filter)

    # ----- construction -------------------------------------------------------------------
    def use_desktop(self) -> None:
        """Install the application navigation around the session workspace."""
        from protobench_ui.presentation.desktop import Desktop

        if self.desktop is None:
            self.desktop = Desktop(self, tuple(self._menus.values()))
            self.desktop.start()

    def _load_shortcuts(self) -> ShortcutMap:
        defaults = shortcut_defaults(self.ctx.action_specs)
        return load_shortcuts(self.ctx.settings, self.ctx.action_specs, defaults, normalise)

    def _start_run_history(self) -> None:
        if self._closing_confirmed or self.ctx.runs is None or self._run_history is not None:
            return
        from protobench_ui.presentation.run_history import RunHistory

        self._run_history = RunHistory(self.ctx, self.ctx.runs, self.show_status, self)
        if self.desktop is not None:
            self.desktop.install_history(self._run_history)
        else:
            self.run_logs.triggered.connect(self._run_history.show_logs)
        self.run_logs.setEnabled(True)
        self._run_history.scan_on_startup()

    def _occupied_inputs(self) -> set[str]:
        from protobench_ui.presentation.observation import source_for

        # A saved draft does not reserve its port. Opening and retrying sessions do.
        return {
            source_for(tab, self.ctx).address
            for tab in self._tab_of.values()
            if (channel := tab.panel.channel) is not None
            and channel.state not in (ChannelState.CLOSED, ChannelState.FAILED)
        }

    def _show_observation(self) -> None:
        from protobench_ui.presentation.observation import ObservationWindow, source_for

        if self.observation is None:
            self.observation = ObservationWindow(
                self.ctx,
                lambda: [(source_for(tab, self.ctx), tab.log) for tab in self._tab_of.values()],
                self.sessions.sessions[self.sessions.current_index].id,
                self,
                occupied=self._occupied_inputs,
            )
        self.observation.refresh(self.sessions.sessions[self.sessions.current_index].id)
        if self.desktop is not None:
            self.desktop.show_observation(self.observation)
            return
        self.observation.show()
        self.observation.raise_()
        self.observation.activateWindow()

    def _build_menus(self) -> None:
        bar = self.menuBar()
        for name in _MENUS:
            menu = QMenu(bar)
            menu.setObjectName(f"menu_{name}")
            self._menus[name] = menu
            bar.addMenu(menu)
        a = self.actions_
        m = self._menus
        m["file"].addActions([a["file_new_session"], a["file_close_session"]])
        m["file"].addSeparator()
        m["file"].addActions([a[key] for key in _PROTOCOL_ACTIONS])
        m["file"].addSeparator()
        m["file"].addAction(a["session_profiles"])
        if self.ctx.runs is not None:
            m["file"].addAction(self.run_logs)
        m["file"].addSeparator()
        m["file"].addAction(a["file_exit"])
        m["edit"].addActions([a["edit_undo"], a["edit_redo"]])
        self._theme_menu = QMenu(m["view"])
        self._language_menu = QMenu(m["view"])
        m["view"].addActions(
            [
                a["view_connection_panel"],
                a["view_terminal"],
                a["view_protocol"],
                a["view_programs"],
                a["view_plots"],
            ]
        )
        m["view"].addSeparator()
        m["view"].addActions([a["view_exchange"], a["view_events"], a["view_problems"]])
        m["view"].addAction(self.observe_action)
        m["view"].addSeparator()
        self.layouts = PanelLayouts(self, m["view"])
        m["view"].addMenu(self._theme_menu)
        m["view"].addMenu(self._language_menu)
        m["view"].addSeparator()
        m["view"].addAction(a["view_full_screen"])
        for theme_id in THEME_ORDER:
            action = QAction(self._theme_group)
            action.setCheckable(True)
            action.setData(theme_id)
            self._theme_menu.addAction(action)
        for lang in self.ctx.translator.languages():
            action = QAction(self._language_group)
            action.setCheckable(True)
            action.setData(lang)
            self._language_menu.addAction(action)
        m["session"].addActions([a["session_rename"], a["session_next"], a["session_previous"]])
        go_menu = QMenu(m["session"])
        go_menu.setObjectName("menu_session_go")
        self._go_menu = go_menu
        go_menu.addActions([a[f"session_go_{i}"] for i in range(1, 10)])
        m["session"].addMenu(go_menu)
        m["session"].addSeparator()
        m["session"].addAction(a["session_reconnect"])
        m["session"].addActions([a["session_devices"], a["session_clear_exchange"]])
        m["session"].addActions([a["capture_start"], a["capture_stop"]])
        a["view_exchange"].setCheckable(True)
        a["view_exchange"].setChecked(True)
        a["view_connection_panel"].setCheckable(True)
        a["view_connection_panel"].setChecked(True)
        m["settings"].addActions([a["settings_open"], a["settings_keys"]])
        m["settings"].addSeparator()
        m["settings"].addActions(
            [
                a["settings_export_profile"],
                a["settings_import_profile"],
                a["settings_reset_profile"],
            ]
        )
        m["help"].addActions([a["help_licences"], a["help_about"]])
        a["view_full_screen"].setCheckable(True)

    def _connect(self) -> None:
        a = self.actions_
        a["file_new_session"].triggered.connect(self.new_session)
        a["file_close_session"].triggered.connect(self.close_current_session)
        a["file_exit"].triggered.connect(self.close)
        a["edit_undo"].triggered.connect(self._undo)
        a["edit_redo"].triggered.connect(self._redo)
        a["view_full_screen"].toggled.connect(self._toggle_full_screen)
        for index, action_id in enumerate(
            ("view_terminal", "view_protocol", "view_programs", "view_plots")
        ):
            a[action_id].triggered.connect(self._work_area_selector(index))
        a["view_events"].triggered.connect(lambda: self.exchange.show_tab(1))
        a["view_problems"].triggered.connect(lambda: self.exchange.show_tab(2))
        a["session_clear_exchange"].triggered.connect(self.exchange.clear_log)
        a["session_rename"].triggered.connect(self.rename_current_session)
        a["session_next"].triggered.connect(lambda: self.sessions.step(1))
        a["session_previous"].triggered.connect(lambda: self.sessions.step(-1))
        for i in range(1, 10):
            a[f"session_go_{i}"].triggered.connect(self._goer(i))
        a["settings_open"].triggered.connect(lambda: self.open_settings())
        a["settings_keys"].triggered.connect(lambda: self.open_settings("keys"))
        a["settings_export_profile"].triggered.connect(
            lambda: self._profile_page().export_profile()
        )
        a["settings_import_profile"].triggered.connect(
            lambda: self._profile_page().import_profile()
        )
        a["settings_reset_profile"].triggered.connect(lambda: self._profile_page().reset_profile())
        a["help_licences"].triggered.connect(self.open_licences)
        a["help_about"].triggered.connect(self.show_about)
        for key in _PROTOCOL_ACTIONS:
            a[key].triggered.connect(
                lambda checked=False, action=key: self._protocol_action(action)
            )
        for action_id in _SESSION_ACTIONS:
            a[action_id].triggered.connect(partial(self._trigger_session_action, action_id))
        a["view_exchange"].toggled.connect(self._toggle_dock)
        a["capture_start"].triggered.connect(lambda: self.exchange.capture.start())
        a["capture_stop"].triggered.connect(self.exchange.capture.stop)
        self.exchange.visibilityChanged.connect(self._on_exchange_visible)
        a["view_connection_panel"].toggled.connect(self._show_connection_panels)
        a["session_profiles"].triggered.connect(self.open_profiles)
        a["session_reconnect"].triggered.connect(self._reconnect)
        a["session_devices"].triggered.connect(self.open_devices)
        self._theme_group.triggered.connect(self._on_theme_action)
        self._language_group.triggered.connect(self._on_language_action)
        self.tabs.tabCloseRequested.connect(self.close_session)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.tabBar().tabMoved.connect(self._on_tab_moved)
        self.undo_group.canUndoChanged.connect(self._on_undo_signal)
        self.undo_group.canRedoChanged.connect(self._on_undo_signal)
        self.undo_group.undoTextChanged.connect(self._on_undo_signal)
        self.undo_group.redoTextChanged.connect(self._on_undo_signal)
        self.sessions.subscribe(self._sync_tabs)
        self._unsubscribe.append(self.ctx.settings.subscribe(self._on_setting))
        self._unsubscribe.append(self.ctx.translator.subscribe(lambda _: self.retranslate()))
        self.ctx.themes.changed.connect(self._on_theme_changed)

    # ----- sessions ------------------------------------------------------------------------
    def new_session(self) -> Session | None:
        """Open a new empty session tab (Ctrl+T)."""
        return self.sessions.add()

    def close_current_session(self) -> None:
        """Close the current tab (Ctrl+W); the last one is replaced by an empty one (UX6)."""
        self.close_session(self.sessions.current_index)

    def handle_forwarded_launch(self, request: dict[str, Any]) -> None:
        """A second launch activates this window and opens a session in it.

        Existing tabs and their unsaved edits stay untouched; new sessions keep their
        channels closed. Never raises back into the IPC callback.
        """
        if self._closing_confirmed:
            return
        try:
            self._activate_from_launch()
            if request.get("type") == "open_session":
                raw_files = request.get("files")
                files = (
                    [item for item in cast("list[object]", raw_files) if isinstance(item, str)]
                    if isinstance(raw_files, list)
                    else []
                )
                self._open_forwarded_sessions(files)
            self.flush_settings()
        except Exception:
            _log.warning("forwarded launch handling failed", exc_info=True)

    def _activate_from_launch(self) -> None:
        if self.isMinimized():
            self.showNormal()
        elif not self.isVisible():
            self.show()
        self.raise_()
        self.activateWindow()

    def _open_forwarded_sessions(self, files: list[str]) -> None:
        targets: list[str | None] = list(files) if files else [None]
        for target in targets:
            session = self.new_session()
            if session is None:
                self.show_status(issue("single_instance.session_limit", maximum=MAX_SESSIONS))
                return
            if target is not None and not self._open_forwarded_file(session, target):
                self.sessions.close(self.sessions.sessions.index(session))

    def _open_forwarded_file(self, session: Session, target: str) -> bool:
        try:
            tab = self.tab_for(session)
            if not tab.protocol.open_path(Path(target), confirm=False):
                return False
            tab.work.setCurrentWidget(tab.protocol)
            if self.desktop is not None:
                self.desktop.navigate("protocol")
            return True
        except FormatError as exc:
            self.show_status(exc.problem)
        except (OSError, ValueError, RuntimeError):
            self.show_status(issue("formats.io"))
        return False

    def _session_button(self, key: str) -> QAbstractButton | None:
        tab = self.tabs.currentWidget()
        if self._closing_confirmed or not isinstance(tab, SessionTab):
            return None
        if key.startswith("program_"):
            return tab.programs.buttons[key.removeprefix("program_")]
        channel = tab.panel.channel
        if channel is None:
            return None
        # The panel uses one toggle button. Never let a stale shortcut reverse direction.
        if key == "session_connect":
            allowed = channel.state in (ChannelState.CLOSED, ChannelState.FAILED)
        else:
            allowed = channel.state in (
                ChannelState.OPENING,
                ChannelState.OPEN,
                ChannelState.RECONNECTING,
            )
        return tab.panel.connect_button if allowed else None

    def _sync_session_actions(self) -> None:
        for key in _SESSION_ACTIONS:
            button = self._session_button(key)
            self.actions_[key].setEnabled(button is not None and button.isEnabled())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.EnabledChange and isinstance(watched, QAbstractButton):
            self._sync_session_actions()
        if event.type() in (QEvent.Type.EnabledChange, QEvent.Type.Show, QEvent.Type.Hide):
            tab = self.tabs.currentWidget()
            if (
                not self._closing_confirmed
                and isinstance(tab, SessionTab)
                and watched in (tab.programs.save_button, tab.programs.save_as_button)
            ):
                self._sync_file_actions(tab)
        return super().eventFilter(watched, event)

    def _trigger_session_action(self, key: str) -> None:
        button = self._session_button(key)
        tab = self.tabs.currentWidget()
        if button is None or not button.isEnabled() or not isinstance(tab, SessionTab):
            return
        if key.startswith("program_"):
            if self.desktop is not None:
                self.desktop.navigate("programs")
            else:
                tab.work.setCurrentWidget(tab.programs)
        button.click()

    def _sync_file_actions(self, tab: SessionTab) -> None:
        for key in ("file_save", "file_save_as", "file_export_protocol"):
            button = tab.protocol.save
            if tab.programs.save_button.isVisible() and key != "file_export_protocol":
                button = (
                    tab.programs.save_button if key == "file_save" else tab.programs.save_as_button
                )
            self.actions_[key].setEnabled(button.isEnabled())
            self.actions_[key].setToolTip(button.toolTip())

    def _protocol_action(self, key: str) -> None:
        tab = self.tabs.currentWidget()
        if isinstance(tab, SessionTab):
            if tab.programs.isVisible() and key in ("file_save", "file_save_as"):
                button = (
                    tab.programs.save_button if key == "file_save" else tab.programs.save_as_button
                )
                button.click()
                return
            if self.desktop is not None:
                self.desktop.navigate("protocol")
            else:
                tab.work.setCurrentWidget(tab.protocol)
            tab.protocol.file_action(key)

    def _protocol_changed(self, tab: SessionTab) -> None:
        if tab.session not in self.sessions.sessions or self._restoring:
            return
        self._update_tab_title(tab.session)
        self._persist_protocol(tab)
        if self._program_drafts.get(tab.session.id) is not tab.protocol.draft:
            channel = tab.panel.channel
            if channel is not None and channel.state is ChannelState.OPEN:
                self._sync_program_sessions()
            else:
                self._update_program_source(tab)
        if tab is self.tabs.currentWidget():
            self._sync_file_actions(tab)

    def _persist_protocol(self, tab: SessionTab) -> None:
        path = tab.protocol.session_path
        index = self.sessions.sessions.index(tab.session)
        self.ctx.settings.set(keys.PROTOCOL_DRAFTS[index], tab.protocol.recovery)
        self.ctx.settings.set(keys.PROTOCOL_CLEANUP[index], tab.protocol.cleanup)
        key = keys.PROTOCOL_PATHS[index]
        try:
            self.ctx.settings.set(key, str(path) if path else "")
        except ValueError:
            self.ctx.settings.reset(key)

    def _discard(self, tabs: list[SessionTab], *, exiting: bool = False) -> bool:
        if not all(tab.protocol.prepare_close() for tab in tabs):
            return False
        restore = exiting and self.ctx.settings.get(keys.RESTORE_SESSIONS)
        if not restore and any(tab.protocol.pending and tab.protocol.unresolved for tab in tabs):
            self.show_status(Issue("editor.loading"))
            return False
        dirty = [tab for tab in tabs if tab.protocol.dirty]
        if dirty:
            names = "\n".join(f"{tab.session.name} · {tab.protocol.draft.name}" for tab in dirty)
            keep = restore and not any(tab.protocol.unresolved for tab in dirty)
            if restore and not keep:
                names += "\n\n" + self.ctx.t("editor.recovery_keep")
            choice = dirty[0].protocol.workspace.unsaved(names, keep=keep)
            if choice == 3 and keep:
                return self._keep_drafts(dirty)
            if choice == 2:
                if not all(tab.protocol.save_now() for tab in dirty):
                    return False
            elif choice == 0:
                if not all(
                    tab.protocol.unresolved or tab.protocol.discard_recovery() for tab in dirty
                ):
                    return False
            else:
                return False
        for tab in tabs:
            if not tab.programs.confirm_discard_changes(self):
                return False
        # Saving or discarding the placeholder cannot decide the fate of a
        # separate local draft. On normal exit leave it queued for the next run.
        return restore or all(
            tab.protocol.discard_recovery(tab.session.name)
            for tab in tabs
            if tab.protocol.unresolved
        )

    def _keep_drafts(self, tabs: list[SessionTab]) -> bool:
        staged: list[tuple[SessionTab, str, str]] = []
        saved = False
        try:
            for tab in tabs:
                staged.append((tab, tab.protocol.recovery, tab.protocol.keep_draft()))
            # Commit both associations together. Only after sync succeeds
            # may the previous snapshot be removed.
            for tab, previous, token in staged:
                tab.protocol.recovery = token
                tab.protocol.cleanup = previous
            self._persist_sessions()
            saved = self.flush_settings()
        except (OSError, ValueError, RecursionError, MemoryError):
            saved = False
        if not saved:
            for tab, previous, token in staged:
                tab.protocol.recovery = previous
                tab.protocol.cleanup = token
                self._persist_protocol(tab)
        cleaned = True
        for tab, _, _ in staged:
            if not tab.protocol.retry_cleanup():
                cleaned = False
        if not saved:
            t = self.ctx.t
            messages.inform(
                self, t("editor.unsaved"), t("settings.save_failed"), t("common.close"), error=True
            )
        return saved and cleaned

    def close_session(self, index: int) -> None:
        """Close the session after identifying unsaved data (UX7)."""
        if 0 <= index < len(self.sessions.sessions):
            if self._discard([self.tab_for(self.sessions.sessions[index])]):
                self.sessions.close(index)

    def go_to_session(self, number: int) -> None:
        """Ctrl+1..Ctrl+8 select a tab by number, Ctrl+9 the last one."""
        count = len(self.sessions.sessions)
        index = count - 1 if number == 9 else number - 1
        if 0 <= index < count:
            self.sessions.select(index)

    def rename_current_session(self) -> None:
        """Ask for a new name of the current session; the rename is undoable."""
        session = self.sessions.current()
        if session is None:
            return
        dialog = QInputDialog(self)
        dialog.setWindowTitle(self.ctx.t("session.rename_title"))
        dialog.setLabelText(self.ctx.t("session.rename_label"))
        dialog.setTextValue(session.name)
        dialog.setOkButtonText(self.ctx.t("common.ok"))
        dialog.setCancelButtonText(self.ctx.t("common.cancel"))
        accepted = dialog.exec()
        name = dialog.textValue()
        dialog.deleteLater()
        if accepted:
            self.rename_session(session, name)

    def rename_session(self, session: Session, name: str) -> None:
        """Push the undoable rename of ``session``."""
        command = session.rename_command(name)
        if command is not None:
            self._tab_of[session.id].history.push(command)
            self._refresh_undo()

    def tab_for(self, session: Session) -> SessionTab:
        """The tab widget of ``session``."""
        return self._tab_of[session.id]

    def _sync_tabs(self) -> None:
        sessions = self.sessions.sessions
        ids = [s.id for s in sessions]
        # Removing the current tab emits currentChanged and would replace the names
        # used for final capture reports before the writer has been closed.
        self.tabs.blockSignals(True)
        for sid in [sid for sid in self._tab_of if sid not in ids]:
            tab = self._tab_of.pop(sid)
            self._library_role_targets.pop(sid, None)
            self._program_channels.pop(sid, None)
            self._program_drafts.pop(sid, None)
            self._program_sources.pop(sid, None)
            for unsub in self._program_unsubs.pop(sid, []):
                try:
                    unsub()
                except Exception:
                    pass
            if self.desktop is not None:
                self.desktop.forget(tab)
            tab.programs.shutdown()
            tab.shutdown()
            self.undo_group.removeStack(tab.history.stack)
            tab.history.stack.deleteLater()
            self.tabs.removeTab(self.tabs.indexOf(tab))
            tab.deleteLater()
        self.exchange.capture.close_sessions(set(ids))
        for index, session in enumerate(sessions):
            tab = self._tab_of.get(session.id) or self._make_tab(session)
            current = self.tabs.indexOf(tab)
            if current != index:
                if current >= 0:
                    self.tabs.removeTab(current)
                self.tabs.insertTab(index, tab, session.name)
            self._update_tab_title(session)
        self.tabs.setCurrentIndex(self.sessions.current_index)
        self.tabs.blockSignals(False)
        self._refresh_observation()
        self._sync_program_sessions()
        self._on_tab_changed(self.sessions.current_index)
        self._persist_sessions()

    def _make_tab(self, session: Session) -> SessionTab:
        history = QtHistory(lambda key, args: self.ctx.t(key, **args), self)
        tab = SessionTab(
            self.ctx, session, history, self.bridge, self.not_implemented, self.push_window
        )
        tab.programs.save_button.installEventFilter(self)
        tab.programs.save_as_button.installEventFilter(self)
        for button in (tab.panel.connect_button, *tab.programs.buttons.values()):
            button.installEventFilter(self)
        tab.protocol.changed.connect(lambda: self._protocol_changed(tab))
        tab.protocol.profile_created.connect(self._load_profiles)
        tab.panel.profiles_requested.connect(self.open_profiles)
        tab.panel.set_profiles(self._profile_entries)
        tab.panel.draft_changed.connect(lambda: self._persist_draft(session))
        tab.set_connection_panel_visible(self.actions_["view_connection_panel"].isChecked())
        tab.panel.status_requested.connect(self.show_status)
        self._tab_of[session.id] = tab
        self.undo_group.addStack(history.stack)
        if self.ctx.experiment_files is not None and self.ctx.experiment_codec_factory is not None:
            tab.programs.set_file_services(
                self.ctx.experiment_codec_factory(), self.ctx.experiment_files
            )
        tab.programs.tab_status_changed.connect(lambda: self._update_tab_title(session))
        tab.programs.editor_changed.connect(self._sync_program_sessions)
        tab.programs.library_run_guard = tab.protocol.confirm_replace_allowed
        tab.programs.library_run_copy_opened.connect(partial(self._on_library_run_copy, origin=tab))
        tab.programs.binding_rebound.connect(
            partial(self._on_library_role_manual_rebind, origin_sid=session.id)
        )
        self._program_unsubs.setdefault(session.id, [])
        session.document.subscribe(lambda: self._on_session_changed(session))
        return tab

    def _on_program_channel_event(self, *_args: object) -> None:
        self._sync_session_actions()
        self._sync_program_sessions()

    def _track_program_channel(self, session_key: str, channel: Any) -> None:
        if self._program_channels.get(session_key) is channel:
            return
        for unsub in self._program_unsubs.pop(session_key, []):
            try:
                unsub()
            except Exception:
                pass
        self._program_channels[session_key] = channel
        self._program_unsubs[session_key] = [
            channel.subscribe(frozenset({EventKind.STATE}), self._on_program_channel_event)
        ]

    def _update_program_source(self, tab: SessionTab) -> ProgramSource:
        draft = tab.protocol.draft
        sid = tab.session.id
        if self._program_drafts.get(sid) is draft:
            return self._program_sources[sid]
        protocol, pid = self._program_protocol(draft)
        names: dict[str, str] = {}
        if pid:
            names = {str(c["id"]): str(c.get("name") or "") for c in draft.items("commands")}
        source = ProgramSource(pid, draft.name if pid else "", protocol, names)
        self._program_sources[sid] = source
        self._program_drafts[sid] = draft
        tab.programs.set_program_source(source)
        return source

    def _sync_program_sessions(self) -> None:
        if self._closing_confirmed:
            return
        handles: dict[str, ChannelSessionHandle] = {}
        choices: dict[str, SessionChoice] = {}
        own_handle: dict[str, str] = {}
        for session in self.sessions.sessions:
            tab = self._tab_of.get(session.id)
            channel = getattr(tab.panel, "channel", None) if tab is not None else None
            if tab is None:
                continue
            source = self._update_program_source(tab)
            if channel is None:
                continue
            self._track_program_channel(session.id, channel)
            if channel.state is not ChannelState.OPEN:
                continue
            proto, protocol_id = source.protocol, source.protocol_id
            handle = ChannelSessionHandle(channel, f"program:{session.id}", proto)
            handles[handle.session_id] = handle
            own_handle[session.id] = handle.session_id
            kind = getattr(tab.panel, "kind", None)
            kind_text = str(getattr(kind, "value", kind or ""))
            choices[handle.session_id] = SessionChoice(
                handle.session_id, session.name, protocol_id, kind_text
            )
        for sid, session_tab in self._tab_of.items():
            area = session_tab.programs
            bindings = self._program_bindings_for(area, sid, choices, own_handle)
            area.set_handles(handles, self._pending_library_bindings(area, bindings))
            area.set_session_choices(tuple(choices.values()))
            names_cb, ids_cb = self._command_providers(area, handles)
            area.set_command_callbacks(names_cb, ids_cb)
        self._apply_library_role_targets(handles, own_handle)

    def _pending_library_bindings(
        self, area: ProgramsArea, bindings: dict[str, str]
    ) -> dict[str, str]:
        for origin_sid, (model, targets) in self._library_role_targets.items():
            session_tab = self._tab_of.get(origin_sid)
            if (
                session_tab is not None
                and session_tab.programs is area
                and area.editor.model is model
            ):
                for role_id in targets:
                    bindings[role_id] = ""
        return bindings

    def _on_library_run_copy(
        self, materialized: MaterializedProgram, *, origin: SessionTab
    ) -> None:
        if self._closing_confirmed or origin.session.id not in self._tab_of:
            return
        model = origin.programs.editor.model
        by_id = {item.protocol_id: item for item in materialized.protocols}
        ordered_pids = list(
            dict.fromkeys(role.protocol.id for role in model.roles if role.protocol.id in by_id)
        )
        targets: dict[str, str] = {}
        channels_ready = True
        all_loaded = True
        for index, pid in enumerate(ordered_pids):
            target_tab = origin if index == 0 else self._new_library_protocol_tab()
            if target_tab is None or not target_tab.protocol.open_path(
                by_id[pid].path, confirm=False
            ):
                all_loaded = False
                channels_ready = False
                continue
            for role in model.roles:
                if role.protocol.id == pid:
                    targets[role.id] = target_tab.session.id
            target_tab.work.setCurrentWidget(
                origin.programs if target_tab is origin else target_tab.protocol
            )
            if not self._ensure_library_channel_connecting(target_tab):
                channels_ready = False
        self._library_role_targets[origin.session.id] = (model, dict(targets))
        self._sync_program_sessions()
        origin.work.setCurrentWidget(origin.programs)
        for index, session in enumerate(self.sessions.sessions):
            if session.id == origin.session.id and self.sessions.current_index != index:
                self.sessions.select(index)
                break
        all_bound = len(targets) == sum(1 for role in model.roles if role.protocol.id in by_id)
        code = (
            "library.program_run_ready"
            if all_loaded and all_bound and channels_ready
            else "library.program_run_pending"
        )
        pairs = (("path", str(materialized.program_path)),)
        origin.panel.status_requested.emit(Issue(code, pairs, Level.WARNING))

    def _new_library_protocol_tab(self) -> SessionTab | None:
        session = self.new_session()
        return self.tab_for(session) if session is not None else None

    @staticmethod
    def _ensure_library_channel_connecting(tab: SessionTab) -> bool:
        channel = tab.panel.channel
        if channel is None:
            return False
        if channel.state in (ChannelState.CLOSED, ChannelState.FAILED):
            if tab.panel.connect_button.isEnabled():
                tab.panel.connect_button.click()
        return channel.state in (
            ChannelState.OPEN,
            ChannelState.OPENING,
            ChannelState.RECONNECTING,
        )

    def _on_library_role_manual_rebind(
        self, role_id: str, _session_id: str, *, origin_sid: str
    ) -> None:
        entry = self._library_role_targets.get(origin_sid)
        if entry is None:
            return
        targets = entry[1]
        targets.pop(role_id, None)
        if not targets:
            self._library_role_targets.pop(origin_sid, None)

    def _apply_library_role_targets(
        self,
        handles: dict[str, ChannelSessionHandle],
        own_handle: dict[str, str],
    ) -> None:
        for origin_sid, (model, targets) in tuple(self._library_role_targets.items()):
            session_tab = self._tab_of.get(origin_sid)
            if session_tab is None or session_tab.programs.editor.model is not model:
                self._library_role_targets.pop(origin_sid, None)
                continue
            area = session_tab.programs
            current = area.bindings()
            for role_id, target_session_id in tuple(targets.items()):
                target_sid = own_handle.get(target_session_id, "")
                if not target_sid or target_sid not in handles:
                    continue
                targets.pop(role_id, None)
                if current.get(role_id) != target_sid:
                    area.rebind_role(role_id, target_sid)
            if not targets:
                self._library_role_targets.pop(origin_sid, None)

    @staticmethod
    def _program_protocol(draft: Draft) -> tuple[ProtocolModel, str]:
        tree = draft.tree()
        try:
            protocol_id = tree["protocol"]["id"]
            if isinstance(protocol_id, str) and re.fullmatch(ID, protocol_id):
                return Projection().project(tree), protocol_id
        except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError):
            pass
        return ProtocolModel((), ()), ""

    @staticmethod
    def _program_bindings_for(
        area: ProgramsArea,
        session_id: str,
        choices: dict[str, SessionChoice],
        own_handle: dict[str, str],
    ) -> dict[str, str]:
        bindings = dict(area.bindings())
        for role in area.editor.model.roles:
            current = bindings.get(role.id, "")
            if current and current in choices:
                continue
            if role.id in bindings and not current:
                continue
            own = choices.get(own_handle.get(session_id, ""))
            if own and own.matches(role.protocol.id):
                bindings[role.id] = own.session_id
            else:
                bindings.pop(role.id, None)
        return bindings

    @staticmethod
    def _command_providers(
        area: ProgramsArea, handles: dict[str, ChannelSessionHandle]
    ) -> tuple[CommandNames, CommandIds]:
        def proto_for(role_id: str) -> Any:
            handle = handles.get(area.bindings().get(role_id, ""))
            return handle.protocol() if handle is not None else area.offline_protocol(role_id)

        def command_names(role_id: str, command_id: str) -> tuple[str, ...]:
            proto = proto_for(role_id)
            for command in getattr(proto, "commands", ()):
                if command.id == command_id:
                    return tuple(p.id for p in command.params)
            return ()

        def command_ids(role_id: str) -> tuple[str, ...]:
            proto = proto_for(role_id)
            return tuple(c.id for c in getattr(proto, "commands", ()))

        return command_names, command_ids

    def _on_session_changed(self, session: Session) -> None:
        if session.id in self._tab_of:
            self._refresh_observation()
            self._update_tab_title(session)
            self._sync_dock()
            self._persist_sessions()

    def _update_tab_title(self, session: Session) -> None:
        index = self.tabs.indexOf(self._tab_of[session.id])
        mark = " •" if self._tab_of[session.id].protocol.dirty else ""
        self.tabs.setTabText(
            index, session.name + mark + self._tab_of[session.id].programs.tab_suffix()
        )
        self.tabs.setTabToolTip(index, session.name)
        if self.desktop is not None:
            self.desktop.update_session()

    def _on_tab_changed(self, index: int) -> None:
        self._sync_session_actions()
        if 0 <= index < len(self.sessions.sessions):
            if index != self.sessions.current_index:
                self.sessions.select(index)
                return
            tab = self._tab_of[self.sessions.sessions[index].id]
            self.undo_group.setActiveStack(tab.history.stack)
            self._protocol_changed(tab)
            if self.desktop is not None:
                self.desktop.select_session(tab)
            self._sync_dock()
            self._refresh_undo()
            self._persist_sessions()

    def _toggle_dock(self, on: bool) -> None:
        if on:
            self.exchange.restore_panel()
        else:
            self.exchange.hide()

    def _rates(self) -> None:
        controls = self.exchange.capture
        if controls.has_status:
            status = controls.status
            # A visible label can still be clipped by the side dock's scroll area.
            in_view = status.visibleRegion().boundingRect().contains(status.contentsRect())
            self.capture_status.setVisible(not in_view)
            label = status.text()
            self.capture_status.setText(label)
            self.capture_status.setToolTip(label)
            self.capture_status.setAccessibleName(label)
        else:
            self.capture_status.hide()
        tab = self.tabs.currentWidget()
        if isinstance(tab, SessionTab):
            terminal = tab.terminal
            text = self.ctx.t(
                "monitor.rates", tx=f"{terminal.tx_rate:.1f}", rx=f"{terminal.rx_rate:.1f}"
            )
            self.rates.setText(text)
            self.rates.setToolTip(text)
            self.rates.setMinimumWidth(self.rates.fontMetrics().horizontalAdvance(text) + 4)

    def _sync_dock(self) -> None:
        tab = self.tabs.currentWidget()
        if isinstance(tab, SessionTab):
            self.exchange.bind(
                {sid: t.log for sid, t in self._tab_of.items()},
                {sid: t.session.name for sid, t in self._tab_of.items()},
                tab.session.id,
            )

    def _on_tab_moved(self, src: int, dst: int) -> None:
        self.sessions.move(src, dst)

    def _persist_sessions(self) -> None:
        settings = self.ctx.settings
        settings.set(keys.SESSION_NAMES, self.sessions.names())
        settings.set(
            keys.SESSION_AUTO_NUMBERS,
            tuple("" if number is None else str(number) for number in self.sessions.auto_numbers()),
        )
        settings.set(keys.SESSION_CURRENT, max(0, self.sessions.current_index))

        if not self._restoring:
            for session in self.sessions.sessions:
                self._persist_draft(session)
                self._persist_protocol(self.tab_for(session))
            for key in keys.PROTOCOL_DRAFTS[len(self.sessions.sessions) :]:
                settings.reset(key)
            for key in keys.PROTOCOL_CLEANUP[len(self.sessions.sessions) :]:
                settings.reset(key)
            for key in keys.PROTOCOL_PATHS[len(self.sessions.sessions) :]:
                settings.reset(key)
            for stale in keys.SESSION_DRAFTS[len(self.sessions.sessions) :]:
                settings.reset(stale)

    def _refresh_observation(self) -> None:
        if self.observation and (self.observation.isVisible() or self.observation.live):
            self.observation.refresh()

    def _persist_draft(self, session: Session) -> None:
        if (
            self._restoring
            or session.id not in self._tab_of
            or session not in self.sessions.sessions
        ):
            return
        self._refresh_observation()
        order = self.sessions.sessions
        panel = self._tab_of[session.id].panel
        settings = self.ctx.settings
        ids = tuple(
            entry.path.name if (entry := self._tab_of[s.id].panel.saved) else "" for s in order
        )
        settings.set(keys.SESSION_PROFILES, ids)
        key = keys.SESSION_DRAFTS[order.index(session)]
        draft = panel.draft()
        if draft:
            settings.set(key, self.ctx.connection_files.encode_draft(draft))
        else:
            settings.reset(key)

    def _restore_drafts(self, ids: tuple[str, ...], texts: tuple[str, ...]) -> None:
        for index, session in enumerate(self.sessions.sessions):
            if index >= len(texts):
                break
            saved = next(
                (
                    e
                    for e in self._profile_entries
                    if index < len(ids) and e.path.name == ids[index]
                ),
                None,
            )
            try:
                if texts[index]:
                    draft = self.ctx.connection_files.decode_draft(texts[index])
                elif saved:
                    draft = saved.profile.channel
                else:
                    continue
                self._tab_of[session.id].panel.apply_draft(draft, saved)
            except ValueError:
                self.show_status(issue("connection_profiles.invalid"))

    def _load_profiles(self) -> None:
        try:
            self._profile_entries, errors = file_task(self.ctx.connection_files.list_profiles)
        except (OSError, ValueError):
            errors = 1
        if errors:
            self.show_status(issue("connection_profiles.invalid"))
        for tab in self._tab_of.values():
            tab.panel.set_profiles(self._profile_entries)

    # ----- settings, language, theme --------------------------------------------------------
    def _set_language(self, lang: str) -> None:
        self.ctx.settings.set(keys.language_key(lang), lang)

    def _on_setting(self, name: str) -> None:
        if name == "ui/language":
            key = self.ctx.settings.registry.get(name)
            if key is not None:
                lang = self.ctx.settings.text_of(key)
                if lang in self.ctx.translator.languages():
                    self.ctx.translator.set_language(lang)
        elif name == keys.THEME.name:
            apply_theme(self, self.ctx, self._undo_filter, self.ctx.settings.get(keys.THEME))
        elif name.startswith(keys.KEYS_GROUP + "/"):
            self.shortcuts = self._load_shortcuts()
            self.actions_.apply_shortcuts(self.shortcuts)

    def _on_theme_changed(self) -> None:
        if self._hosted:
            self.ctx.themes.style_workspace(self, self._undo_filter.local_style)
        self.ctx.icons.set_theme(self.ctx.themes.theme)
        self.actions_.refresh_icons()
        if self.observation is not None:
            self.observation.refresh_icons()
        self.exchange.retranslate()
        for tab in self._tab_of.values():
            tab.retranslate()
        self._check_current(self._theme_group, self.ctx.themes.choice)
        if self.desktop is not None:
            self.desktop.restyle()

    def retranslate(self) -> None:
        """Every text of the window in the current language."""
        t = self.ctx.t
        self.setWindowTitle(t("app.name"))
        self.run_logs.setText(t("run_history.action"))
        self.observe_action.setText(t("observation.action"))
        if self.observation is not None:
            self.observation.retranslate()
        if self._run_history is not None:
            self._run_history.retranslate()
        for name, menu in self._menus.items():
            menu.setTitle(t(f"menu.{name}"))
        self._theme_menu.setTitle(t("menu.theme"))
        self._language_menu.setTitle(t("menu.language"))
        self.window_history.retranslate()
        self._go_menu.setTitle(t("menu.session_go"))
        for action in self._theme_group.actions():
            action.setText(t(f"theme.{action.data()}"))
        for action in self._language_group.actions():
            action.setText(t(f"languages.{action.data()}"))
        self.actions_.retranslate()
        self.layouts.retranslate()
        self.tabs.setAccessibleName(t("session.tabs"))
        self.new_tab_button.setAccessibleName(self.actions_.label("file_new_session"))
        self.exchange.retranslate()
        for session in self.sessions.sessions:
            self._update_tab_title(session)
        for tab in self._tab_of.values():
            tab.history.retranslate()
            tab.retranslate()
        self._persist_sessions()
        self._check_current(self._theme_group, self.ctx.themes.choice)
        self._check_current(self._language_group, self.ctx.translator.language)
        self._refresh_undo()
        self._sync_dock()
        if self.desktop is not None:
            self.desktop.retranslate()
        self.statusBar().showMessage(self.ctx.issue_text(self._status))

    @staticmethod
    def _check_current(group: QActionGroup, value: str) -> None:
        for action in group.actions():
            action.setChecked(action.data() == value)

    def _goer(self, number: int) -> Callable[[], None]:
        def go() -> None:
            self.go_to_session(number)

        return go

    def _on_theme_action(self, action: QAction) -> None:
        self.ctx.settings.set(keys.THEME, str(action.data()))
        self.flush_settings()

    def _on_language_action(self, action: QAction) -> None:
        self._set_language(str(action.data()))
        self.flush_settings()

    def _work_area_selector(self, index: int) -> Callable[[], None]:
        def select() -> None:
            tab = self.tabs.currentWidget()
            if isinstance(tab, SessionTab):
                tab.work.setCurrentIndex(index)

        return select

    def push_window(self, command: Edit) -> None:
        self.window_history.push(command)
        self._refresh_undo()

    def _history(self, redo: bool) -> QUndoStack:
        """Compare the current session with the window, never with an inactive tab."""
        window = self.window_history.stack
        session = self.undo_group.activeStack()
        if session and QtHistory.transition(session, redo) > QtHistory.transition(window, redo):
            return session
        return window

    def _undo(self) -> None:
        self._undo_or_redo(False)

    def _redo(self) -> None:
        self._undo_or_redo(True)

    def _focused_programs_area(self) -> ProgramsArea | None:
        widget = QApplication.focusWidget()
        while widget is not None:
            if isinstance(widget, ProgramsArea):
                # A host can put multiple workbenches in the same top-level window.
                tab = self.tabs.currentWidget()
                return widget if isinstance(tab, SessionTab) and widget is tab.programs else None
            widget = widget.parentWidget()
        return None

    def _undo_or_redo(self, redo: bool, *, window_only: bool = False) -> None:
        if not window_only:
            area = self._focused_programs_area()
            if area is not None:
                if redo:
                    area.redo_edit()
                else:
                    area.undo_edit()
                return
        aliases = self.ctx.aliases
        before = aliases.registry if aliases is not None else None
        try:
            history = self.window_history.stack if window_only else self._history(redo)
            self._prepare_history(history, redo)
            if redo:
                history.redo()
            else:
                history.undo()
            self._refresh_undo()
        except AliasError as exc:
            self.show_status(issue(exc.message_id))
            return
        except ProfileConflict:
            self.show_status(issue("connection_profiles.write_conflict"))
            return
        except (ValueError, OSError):
            self.show_status(issue("connection_profiles.failed"))
            return
        if aliases is not None and aliases.registry is not before:
            self.flush_settings()

    def _prepare_history(self, stack: QUndoStack, redo: bool) -> None:
        index = stack.index() if redo else stack.index() - 1
        if not 0 <= index < stack.count():
            return
        command = stack.command(index)
        from protobench_ui.presentation.areas.profiles_window import ProfileEdit

        if isinstance(command, UndoCommandAdapter):
            if isinstance(command.edit, (DeviceAliasEdit, AliasImport)):
                command.edit.validate(redo)
            elif isinstance(command.edit, ProfileEdit):
                command.edit.prepare(redo)
                self._load_profiles()

    def _on_undo_signal(self, _value: object) -> None:
        self._refresh_undo()

    def _refresh_undo(self) -> None:
        t = self.ctx.t
        undo, redo = self.actions_["edit_undo"], self.actions_["edit_redo"]
        past, future = self._history(False), self._history(True)
        area = self._focused_programs_area()
        if area is not None:
            undo.setEnabled(area.editor.can_undo())
            redo.setEnabled(area.editor.can_redo())
            return
        undo.setEnabled(past.canUndo())
        redo.setEnabled(future.canRedo())
        undo_text = past.undoText()
        redo_text = future.redoText()
        undo.setText(
            t("action.edit_undo_named", label=undo_text) if undo_text else t("action.edit_undo")
        )
        redo.setText(
            t("action.edit_redo_named", label=redo_text) if redo_text else t("action.edit_redo")
        )

    def _toggle_full_screen(self, on: bool) -> None:
        if on:
            self.showFullScreen()
        else:
            self.showNormal()

    def not_implemented(self) -> None:
        """Neutral status message of a mock-up action (GUI skeleton)."""
        self.show_status(issue("common.not_implemented"))

    def _on_exchange_visible(self, visible: bool) -> None:
        action = self.actions_["view_exchange"]
        if action.isChecked() != visible and not self.isMinimized():
            action.blockSignals(True)
            action.setChecked(visible)
            action.blockSignals(False)

    def _show_connection_panels(self, on: bool) -> None:
        if self.desktop is not None:
            self.desktop.navigate("connection" if on else "terminal")
            return
        for tab in self._tab_of.values():
            tab.set_connection_panel_visible(on)

    # ----- windows --------------------------------------------------------------------------
    def _reconnect(self) -> None:
        tab = self.tabs.currentWidget()
        if isinstance(tab, SessionTab):
            tab.panel.reconnect()

    def _dialog_history(self, dialog: QDialog, refresh: Callable[[], None] | None = None) -> None:
        """Use the user's own undo and redo keys even inside a modal window editor."""

        def step(redo: bool) -> None:
            self._undo_or_redo(redo, window_only=True)
            if refresh:
                refresh()

        for name in ("edit_undo", "edit_redo"):
            action = QAction(dialog)
            action.setObjectName("window_" + name)
            action.setText(self.actions_[name].text())
            action.setShortcuts(self.actions_[name].shortcuts())
            action.triggered.connect(lambda checked=False, redo=name == "edit_redo": step(redo))
            dialog.addAction(action)

    def open_profiles(self) -> None:
        """File, Connection profiles: the profile manager."""
        from protobench_ui.presentation.areas.profiles_window import ProfilesWindow

        tab = self.tabs.currentWidget()
        if isinstance(tab, SessionTab):
            dialog = ProfilesWindow(self.ctx, self, panel=tab.panel, push=self.push_window)
            self._dialog_history(dialog, dialog.history_changed)
            accepted = dialog.exec()
            dialog.deleteLater()
            self._load_profiles()
            if accepted and self.desktop is not None:
                self.desktop.profile_applied(tab)

    def open_devices(self) -> None:
        """Session, Devices: every alias of this PC (UX108)."""
        from protobench_ui.presentation.connection.devices_window import DevicesWindow

        dialog = DevicesWindow(self.ctx, self.ctx.aliases, self, push=self.push_window)
        self._dialog_history(dialog)
        dialog.status_requested.connect(self.show_status)
        dialog.exec()
        dialog.deleteLater()

    def open_settings(self, page: str | None = None) -> None:
        """Open the settings window (Ctrl+,), optionally on ``page``."""
        from protobench_ui.presentation.settings_window import SettingsWindow

        if self.desktop is not None:
            self.desktop.show_settings(page)
            return
        dialog = SettingsWindow(self.ctx, self, page)
        dialog.exec()
        dialog.deleteLater()

    def _profile_page(self) -> ProfileActions:
        from protobench_ui.presentation.settings_window import ProfileActions

        return ProfileActions(self.ctx, self)

    def open_licences(self) -> None:
        """Open Help, Licences."""
        from protobench_ui.presentation.licences_window import LicencesWindow

        dialog = LicencesWindow(self.ctx, self)
        dialog.exec()
        dialog.deleteLater()

    def show_about(self) -> None:
        """Help, About: name, version, licence."""
        t = self.ctx.t
        messages.inform(
            self, t("about.title"), t("about.text", version=self.ctx.version), t("common.close")
        )

    # ----- persistence and life cycle --------------------------------------------------------
    def _restore(self) -> None:
        settings = self.ctx.settings
        if self.isWindow():
            geometry = settings.get(keys.MAIN_GEOMETRY)
            if not geometry or not self.restoreGeometry(geometry):
                self.resize(1280, 800)
        state = settings.get(keys.MAIN_STATE)
        if state:
            self.dock_host.restoreState(state)
        names = settings.get(keys.SESSION_NAMES) if settings.get(keys.RESTORE_SESSIONS) else ()
        automatic = _auto_numbers(names, settings.get(keys.SESSION_AUTO_NUMBERS))
        ids = settings.get(keys.SESSION_PROFILES)
        drafts = tuple(settings.get(k) for k in keys.SESSION_DRAFTS[: len(names)])
        self._load_profiles()
        self.sessions.restore(names, settings.get(keys.SESSION_CURRENT), automatic)
        self._restore_drafts(ids, drafts)
        tokens = [settings.get(k) for k in keys.PROTOCOL_DRAFTS[: len(names)]]
        active = {token.partition(".")[0] for token in tokens}
        for index, session in enumerate(self.sessions.sessions[: len(names)]):
            path = settings.get(keys.PROTOCOL_PATHS[index])
            token = tokens[index]
            cleanup = settings.get(keys.PROTOCOL_CLEANUP[index])
            if cleanup.partition(".")[0] not in active:
                self.tab_for(session).protocol.cleanup = cleanup
            if not (
                path
                and Path(path).is_absolute()
                and not path.replace("\\", "/").startswith("//")
                and "\x00" not in path
            ):
                path = ""
            if path or token:
                self.tab_for(session).protocol.queue_restore(Path(path) if path else None, token)
        self._restoring = False
        if self.ctx.startup_issues:
            self.show_status(self.ctx.startup_issues[-1])

    def _schedule_protocols(self) -> None:
        # All observers of the first paint must run before a YAML import.
        for tab in self._tab_of.values():
            if tab.protocol.pending:
                QTimer.singleShot(0, tab.protocol, tab.protocol.start_restore)

    def show_status(self, found: Issue) -> None:
        """Show ``found`` in the status bar; it stays (and follows the language) until the
        next status."""
        self._status = found
        self.statusBar().showMessage(self.ctx.issue_text(found))

    def save_window_state(self) -> None:
        """Store geometry, state and sessions."""
        settings = self.ctx.settings
        self.layouts.persist()
        if self.isWindow():
            settings.set(keys.MAIN_GEOMETRY, bytes(self.saveGeometry().data()))
        settings.set(keys.MAIN_STATE, bytes(self.dock_host.saveState().data()))
        self._persist_sessions()
        self._final_save_failed = not self.flush_settings()

    def flush_settings(self) -> bool:
        """Write the settings file now; when that fails, say so in the status bar."""
        found = self.ctx.settings.sync()
        if found is not None:
            self.show_status(found)
        return found is None

    def confirm_exit(self) -> bool:
        """Ask before quitting when the user wants it (UX8: default is Cancel)."""
        if not self.ctx.settings.get(keys.CONFIRM_EXIT):
            return True
        t = self.ctx.t
        answer = messages.ask(
            self,
            t("exit.title"),
            t("exit.text"),
            [(t("exit.quit"), "destructive"), (t("common.cancel"), "reject")],
            default=1,
        )
        return answer == 0

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        if not self._closing_confirmed and (
            not self.confirm_exit() or not self._discard(list(self._tab_of.values()), exiting=True)
        ):
            event.ignore()
            return
        if self.observation is not None:
            self.observation.finish_io()
            _drain_until(self.observation.flushed, 1500)
            if not self.observation.flushed():
                event.ignore()
                return
            self.observation.report_failure()
        self.shutdown()
        if self._capture_close_failed:
            t = self.ctx.t
            messages.inform(
                self,
                t("monitor.capture"),
                self.exchange.capture.summary,
                t("common.close"),
                details=self.exchange.capture.details,
                error=True,
            )
        if self._final_save_failed:
            t = self.ctx.t
            messages.inform(
                self,
                t("settings.title"),
                t("settings.save_failed"),
                t("common.close"),
                error=True,
            )
        event.accept()

    def _stop_auxiliary_windows(self) -> None:
        if self.observation is not None:
            self.observation.shutdown()
            _drain_until(self.observation.flushed, 1500)
        if self._run_history is not None:
            self._run_history.shutdown()

    def shutdown(self) -> None:
        """Save the window state and detach from the application and the services, without
        asking (the close event calls it after the confirmation; ``--check-start`` directly).
        Safe to call twice."""
        if self._closing_confirmed:
            return
        self._closing_confirmed = True
        self._sync_session_actions()
        # The bridge joins discovery and flushes aliases before the final settings sync.
        self._rate_timer.stop()
        if self.desktop is not None:
            self.desktop.timer.stop()
        self._stop_auxiliary_windows()
        tabs = tuple(self._tab_of.values())
        for tab in tabs:
            tab.programs.request_shutdown()
        _drain_until(lambda: not any(tab.programs.active for tab in tabs), 800)
        for tab in tabs:
            tab.programs.shutdown()
        runs = self.ctx.runs
        if runs is not None:
            runs.shutdown()
            _drain_until(lambda: runs.wait(0.0), 250)
        for tab in tabs:
            tab.shutdown()
        self._capture_close_failed = not self.exchange.capture.close_sessions(set())
        self.bridge.stop()
        self.save_window_state()
        app = QApplication.instance()
        if app is not None and shiboken6.isValid(self._undo_filter):
            app.removeEventFilter(self._undo_filter)
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe.clear()
        for unsubs in self._program_unsubs.values():
            for unsub in unsubs:
                try:
                    unsub()
                except Exception:
                    pass
        self._program_unsubs.clear()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        super().paintEvent(event)
        if not self._painted:
            self._painted = True
            QTimer.singleShot(0, self, self.first_painted.emit)

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.DeferredDelete and self._hosted:
            # deleteLater bypasses closeEvent. Widgets are still usable here.
            self.shutdown()
        elif event.type() == QEvent.Type.WindowStateChange:
            self.actions_["view_full_screen"].setChecked(self.isFullScreen())
        return super().event(event)
