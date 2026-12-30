"""Programs area: run bar, step tree-table, properties, prompts, Hold and cleanup."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import os
import shiboken6
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtCore import QModelIndex, QObject, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QKeySequence,
    QShortcut,
    QStandardItem,
    QStandardItemModel,
    QUndoStack,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QTableView,
    QTabWidget,
    QTreeView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.presentation.areas.workspace_cards import CardCaption, WorkspaceCard
from protobench_ui.application.experiment_editor import (
    CodecPort,
    EditMode,
    ExperimentEditor,
    FilesPort,
    ProgramCodecPort,
    SaveResult,
)
from protobench_ui.application.experiment_editor_run import ProgramRunController
from protobench_ui.application.experiment_open_index import (
    MAX_JSON_BYTES,
    json_step_limit_issue,
    yaml_step_limit_issue,
)
from protobench_engine.program_ports import Clock, SessionHandle, Timer
from protobench_frames.expr import Value
from protobench_engine.programs import ChannelSessionHandle, PerfCounterClock
from protobench_ui.application.settings.app_keys import (
    PROGRAM_FOLLOW,
    PROGRAM_LAST_PATH,
    PROGRAM_SPLIT,
)
from protobench_storage.formats.document import FormatError
from protobench_storage.experiment import (
    ExperimentDocument,
    FaultAction,
    LoopStep,
    OnError,
    PromptMode,
    StepKind,
)
from protobench_storage.experiment_preflight import (
    check_compatibility,
    command_response_fields,
)
from protobench_frames.model.protocol import Protocol
from protobench_engine.runner import (
    DryRunDriver,
    DryRunResult,
    HoldChoice,
    RunOutcome,
    RunState,
    RunnerPreflightError,
    pin_from_snapshot,
)
from protobench_core.validation import Issue, Level, issue
from protobench_ui.presentation import messages
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import PanelSplitter
from protobench_ui.presentation.program_tab.branches import BranchTools
from protobench_ui.presentation.program_tab.builder import NewProgramDialog, ProgramSource
from protobench_ui.presentation.program_tab.definitions import DefinitionPanel
from protobench_ui.presentation.program_tab.form import ProgramPage
from protobench_ui.presentation.program_tab.labels import (
    KIND_KEYS,
    RUN_STATE_KEYS,
    TFunc,
    format_hms,
)
from protobench_ui.presentation.program_tab.panels import (
    BindingPanel,
    CleanupPanel,
    HoldPanel,
    SessionChoice,
)
from protobench_ui.presentation.program_tab.properties import (
    CommandIds,
    CommandNames,
    StepPropertiesPanel,
)
from protobench_ui.presentation.program_tab.qt_timer import QtTimer
from protobench_ui.presentation.program_tab.rules import RulePanel
from protobench_ui.presentation.program_tab.step_model import (
    STEP_COLUMNS,
    STEP_FIXED_ROLE,
    StepTreeModel,
)
from protobench_ui.presentation.undo_qt import QtHistory

if TYPE_CHECKING:
    from protobench_engine.run_recording import RunCoordinator, RunRecordingJob


@dataclass(frozen=True, slots=True)
class _PendingStart:
    job: RunRecordingJob
    document: ExperimentDocument
    bindings: dict[str, str]
    handles: dict[str, SessionHandle]
    snapshots: dict[str, object]

    def matches(self, sid: str, current: SessionHandle | None) -> bool:
        if current is None:
            return False
        original = self.handles[sid]
        same = current is original or (
            isinstance(original, ChannelSessionHandle) and original.same_channel(current)
        )
        return same and current.protocol() == self.snapshots[sid]


VARIABLE_COLUMNS = ("name", "value", "unit", "updated")
RUN_BUTTONS = (("run", "run"), ("pause", "pause"), ("stop", "stop"), ("step", "step"))
_ADD_KIND_ORDER: tuple[StepKind, ...] = (
    StepKind.SEND,
    StepKind.WAIT,
    StepKind.LOOP,
    StepKind.IF,
    StepKind.SET,
    StepKind.RECORD,
    StepKind.PROMPT,
    StepKind.LOG,
    StepKind.PARALLEL,
    StepKind.SETTLE,
    StepKind.WAIT_FRAME,
)


def _early_step_limit_issue(path: Path) -> Issue | None:
    suffix = path.suffix.lower()
    if suffix not in (".json", ".yaml", ".yml"):
        return None
    fd = -1
    try:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JSON_BYTES:
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(MAX_JSON_BYTES + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    if suffix == ".json":
        return json_step_limit_issue(data)
    return yaml_step_limit_issue(data)


class _AreaShutdownGuard(QObject):
    """Long-lived QObject receiver context for area ``destroyed`` cleanup."""

    def __init__(self, callback: Callable[[], None]) -> None:
        super().__init__(None)
        self._callback: Callable[[], None] | None = callback

    def disarm(self) -> None:
        self._callback = None

    def run(self, *_args: object) -> None:
        cb = self._callback
        self._callback = None
        if cb is not None:
            cb()


class _CloseCleanup(QObject):
    """Releases run handles and closes the timer port on a QtTimer-owned context."""

    def __init__(
        self,
        timer_parent: QObject,
        controller: ProgramRunController,
        qt_timer: QtTimer,
        delay_ms: int = 800,
    ) -> None:
        super().__init__(timer_parent)
        self._controller: ProgramRunController | None = controller
        self._qt_timer: QtTimer | None = qt_timer
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.run)
        self._timer.start(delay_ms)

    def run(self) -> None:
        self._timer.stop()
        if self._controller is not None:
            self._controller.force_release_handles()
            self._controller = None
        if self._qt_timer is not None and shiboken6.isValid(self._qt_timer):
            self._qt_timer.close()
        self._qt_timer = None
        self.deleteLater()


class ProgramsArea(QWidget):
    """Experiment editor and run view hosted in a session or experiment tab."""

    tab_status_changed = Signal()
    editor_changed = Signal()
    binding_rebound = Signal(str, str)
    library_run_copy_opened = Signal(object)
    recording_started = Signal(object, object)

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
        *,
        editor: ExperimentEditor | None = None,
        controller: ProgramRunController | None = None,
        codec: CodecPort | None = None,
        files: FilesPort | None = None,
        handles: Mapping[str, SessionHandle] | None = None,
        bindings: Mapping[str, str] | None = None,
        session_choices: Sequence[SessionChoice] | Callable[[], Sequence[SessionChoice]] = (),
        command_names: CommandNames | None = None,
        command_ids: CommandIds | None = None,
        clock: Clock | None = None,
        timer: Timer | None = None,
        undo_group: Any = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("programs_area")
        self._codec = codec
        self._files = files
        self.library_run_guard: Callable[[], bool] | None = None
        self._clock: Clock = clock or PerfCounterClock()
        self._qt_timer: QtTimer | None = timer if isinstance(timer, QtTimer) else None
        if timer is None:
            qt_timer = QtTimer(None, self._clock)
            self._qt_timer = qt_timer
            timer_port: Timer = qt_timer
        else:
            timer_port = timer

        self.history = QtHistory(self._undo_label, self)
        if editor is None:
            self._editor = ExperimentEditor(codec=codec, files=files, history=self.history)
        else:
            self._editor = editor
            editor.set_history(self.history)
            if codec is not None or files is not None:
                self._editor.attach_services(codec, files)

        self._handles: dict[str, SessionHandle] = dict(handles or {})
        self._dry_handles: dict[str, SessionHandle] = {}
        self._bindings: dict[str, str] = dict(bindings or {})
        self._dry_bindings: dict[str, str] = {}
        self._roles = self._editor.model.roles
        self._initial_draft = editor is None
        self._program_source: ProgramSource | None = None
        self._session_choices = session_choices
        self._command_names = command_names
        self._command_ids = command_ids

        self._selected_step_id: str | None = None
        self._selected_fixed = False
        self._last_state = RunState.IDLE
        self._hold_since_ns: int | None = None
        self._prompt_attention = False
        self._selected_prompt_id: int | None = None
        self._ran_once = False
        self._status_pair: tuple[str, dict[str, object]] | None = None
        self._problem_info: tuple[Any, ...] | None = None
        self._last_dry_result: DryRunResult | None = None
        self._dry_run_completed = False
        self._close_cleanup: _CloseCleanup | None = None
        self._abandon_box: Any = None
        self._shut_down = False
        self._closing = False
        self._pending: _PendingStart | None = None
        self._recording: RunRecordingJob | None = None
        self._connected_stacks: list[QUndoStack] = []
        self._unsub_doc: Callable[[], None] | None = None
        self._unsub_lang: Callable[[], None] | None = None

        self.controller = controller or ProgramRunController(
            self._clock,
            timer_port,
            on_change=self._on_run_change,
            on_prompt=self._on_new_prompt,
        )
        self.controller.set_callbacks(self._on_run_change, self._on_new_prompt)

        self._build_run_bar()
        self._build_prompt()
        self._build_banners()
        self._build_center()
        self._build_layout()

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(250)
        self._ui_timer.timeout.connect(self._on_ui_tick)

        self._unsub_doc = self._editor.document.subscribe(self._on_doc_changed)
        self._unsub_lang = ctx.translator.subscribe(lambda _lang: self.retranslate())
        self._shutdown_guard = _AreaShutdownGuard(self.shutdown)
        self.destroyed.connect(self._shutdown_guard.run)

        self._attach_undo_shortcuts()
        self._connect_history_signals()
        self.hold_panel.retry_button.clicked.connect(self._on_hold_retry)
        self.hold_panel.skip_button.clicked.connect(self._on_hold_skip)
        self.hold_panel.stop_button.clicked.connect(self._on_hold_stop)
        self.hold_panel.reconnect_button.clicked.connect(self._on_hold_reconnect)
        self.hold_panel.rebind_button.clicked.connect(self._on_hold_rebind)
        self.steps_model.set_document(self._editor.model)
        self._select_first_step_if_none()
        self.retranslate()
        self._restore_settings()
        self._refresh_all()

    def _undo_label(self, key: str, args: dict[str, str]) -> str:
        return self._ctx.t(key, **args)

    def _find_ancestor_undo_group(self) -> Any:
        from PySide6.QtGui import QUndoGroup

        widget = self.parentWidget()
        while widget is not None:
            candidate = getattr(widget, "undo_group", None)
            if isinstance(candidate, QUndoGroup):
                return candidate
            widget = widget.parentWidget()
        return None

    def _build_run_bar(self) -> None:
        self.buttons: dict[str, QToolButton] = {}
        row1 = QHBoxLayout()
        for name, _icon in RUN_BUTTONS:
            run_button = QToolButton(self)
            run_button.setObjectName(f"programs_{name}")
            run_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            run_button.setEnabled(False)
            self.buttons[name] = run_button
            row1.addWidget(run_button)
        self.buttons["run"].clicked.connect(self._on_run_button)
        self.buttons["pause"].clicked.connect(self._on_pause_button)
        self.buttons["stop"].clicked.connect(self._on_stop_button)
        self.buttons["step"].clicked.connect(self._on_step_button)

        self.emergency_button = QToolButton(self)
        self.emergency_button.setObjectName("programs_emergency_stop")
        self.emergency_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.emergency_button.clicked.connect(self._on_emergency_button)
        row1.addWidget(self.emergency_button)
        self.abandon_button = QToolButton(self)
        self.abandon_button.setObjectName("programs_abandon_cleanup")
        self.abandon_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.abandon_button.setEnabled(False)
        self.abandon_button.clicked.connect(self._on_abandon_button)
        row1.addWidget(self.abandon_button)
        row1.addStretch(1)

        row2 = QHBoxLayout()
        self._state = QLabel(self)
        self._state.setWordWrap(True)
        self._state.setProperty("role", "muted")
        row2.addWidget(self._state, 1)
        self.dry_run = QCheckBox(self)
        self.dry_run.setObjectName("programs_dry_run")
        self.dry_run.toggled.connect(self._on_dry_toggled)
        self.follow = QCheckBox(self)
        self.follow.setObjectName("programs_follow")
        self.follow.setChecked(True)
        self.follow.toggled.connect(self._on_follow_toggled)
        row2.addWidget(self.dry_run)
        row2.addWidget(self.follow)
        self._run_bar1 = row1
        self._run_bar2 = row2

    def _build_prompt(self) -> None:
        self.prompt = QFrame(self)
        self.prompt.setObjectName("programs_prompt")
        self.prompt.setProperty("role", "banner")
        self.prompt.setFrameShape(QFrame.Shape.StyledPanel)
        self._prompt_title = QLabel(self.prompt)
        self._prompt_title.setWordWrap(True)
        self._prompt_title.setTextFormat(Qt.TextFormat.PlainText)
        font = self._prompt_title.font()
        font.setBold(True)
        self._prompt_title.setFont(font)
        self.prompt_text = QLabel(self.prompt)
        self.prompt_text.setWordWrap(True)
        self.prompt_text.setTextFormat(Qt.TextFormat.PlainText)
        self.prompt_meta = QLabel(self.prompt)
        self.prompt_meta.setWordWrap(True)
        self.prompt_meta.setTextFormat(Qt.TextFormat.PlainText)
        self.prompt_input = QLineEdit(self.prompt)
        self.prompt_input.setObjectName("programs_prompt_input")
        self.prompt_input.returnPressed.connect(self._on_prompt_continue)
        self.prompt_continue = QPushButton(self.prompt)
        self.prompt_continue.setObjectName("programs_prompt_continue")
        self.prompt_no = QPushButton(self.prompt)
        self.prompt_no.setObjectName("programs_prompt_no")
        self.prompt_stop = QPushButton(self.prompt)
        self.prompt_stop.setObjectName("programs_prompt_stop")
        self.prompt_continue.clicked.connect(self._on_prompt_continue)
        self.prompt_no.clicked.connect(self._on_prompt_no)
        self.prompt_stop.clicked.connect(self._on_prompt_stop)

        from PySide6.QtWidgets import QComboBox

        self.prompt_selector = QComboBox(self.prompt)
        self.prompt_selector.setObjectName("programs_prompt_selector")
        self.prompt_selector.currentIndexChanged.connect(self._on_prompt_selected)

        buttons = QHBoxLayout()
        buttons.addWidget(self.prompt_continue)
        buttons.addWidget(self.prompt_no)
        buttons.addWidget(self.prompt_stop)
        texts = QVBoxLayout()
        texts.addWidget(self._prompt_title)
        texts.addWidget(self.prompt_selector)
        texts.addWidget(self.prompt_text)
        texts.addWidget(self.prompt_meta)
        texts.addWidget(self.prompt_input)
        prompt_layout = QHBoxLayout(self.prompt)
        prompt_layout.addLayout(texts, 1)
        prompt_layout.addLayout(buttons)
        self.prompt.setVisible(False)

    def _build_banners(self) -> None:
        self.run_banner = QFrame(self)
        self.run_banner.setObjectName("programs_run_banner")
        self.run_banner.setProperty("role", "banner")
        rb_layout = QVBoxLayout(self.run_banner)
        self._run_banner_title = QLabel(self.run_banner)
        self._run_banner_title.setWordWrap(True)
        font = self._run_banner_title.font()
        font.setBold(True)
        self._run_banner_title.setFont(font)
        self._run_banner_hint = QLabel(self.run_banner)
        self._run_banner_hint.setWordWrap(True)
        rb_layout.addWidget(self._run_banner_title)
        rb_layout.addWidget(self._run_banner_hint)
        self.run_banner.setVisible(False)

        self.hold_panel = HoldPanel(self)
        self.cleanup_panel = CleanupPanel(self)
        self.cleanup_panel.ack_button.clicked.connect(self._sync_banners_visibility)

        self.problem_banner = QFrame(self)
        self.problem_banner.setObjectName("programs_problem_banner")
        self.problem_banner.setProperty("role", "banner")
        problem_layout = QHBoxLayout(self.problem_banner)
        self.problem_label = QLabel(self.problem_banner)
        self.problem_label.setTextFormat(Qt.TextFormat.PlainText)
        self.problem_label.setWordWrap(True)
        self.problem_dismiss = QToolButton(self.problem_banner)
        self.problem_dismiss.setObjectName("programs_problem_dismiss")
        self.problem_dismiss.clicked.connect(self._clear_problem)
        problem_layout.addWidget(self.problem_label, 1)
        problem_layout.addWidget(self.problem_dismiss)
        self.problem_banner.setVisible(False)

    def _build_center(self) -> None:
        self.add_step = QToolButton(self)
        self.add_step.setObjectName("programs_add_step")
        self.add_step.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_step.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.add_menu = QMenu(self.add_step)
        self.add_menu.setObjectName("programs_add_step_menu")
        self.add_kind_actions: dict[StepKind, QAction] = {}
        for kind in _ADD_KIND_ORDER:
            action = self.add_menu.addAction("")
            action.setObjectName(f"programs_add_kind_{kind.value}")
            action.triggered.connect(lambda checked=False, k=kind: self.add_step_of_kind(k))
            self.add_kind_actions[kind] = action
        self.add_step.setMenu(self.add_menu)
        self.add_step.clicked.connect(self._on_add_clicked)

        self.remove_step = QToolButton(self)
        self.remove_step.setObjectName("programs_remove_step")
        self.remove_step.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.remove_step.clicked.connect(self.remove_selected_step)
        self.move_up = QToolButton(self)
        self.move_up.setObjectName("programs_move_up")
        self.move_up.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.move_up.clicked.connect(lambda: self.move_selected_step(-1))
        self.move_down = QToolButton(self)
        self.move_down.setObjectName("programs_move_down")
        self.move_down.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.move_down.clicked.connect(lambda: self.move_selected_step(1))

        self.undo_button = QToolButton(self)
        self.undo_button.setObjectName("programs_undo")
        self.undo_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.undo_button.clicked.connect(self.undo_edit)
        self.redo_button = QToolButton(self)
        self.redo_button.setObjectName("programs_redo")
        self.redo_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.redo_button.clicked.connect(self.redo_edit)
        self.new_button = QToolButton(self)
        self.new_button.setObjectName("programs_new")
        self.new_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.new_button.clicked.connect(self.new_dialog)
        self.open_button = QToolButton(self)
        self.open_button.setObjectName("programs_open")
        self.open_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.open_button.clicked.connect(self.open_dialog)
        self.save_button = QToolButton(self)
        self.save_button.setObjectName("programs_save")
        self.save_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.save_button.clicked.connect(self.save_dialog)
        self.save_as_button = QToolButton(self)
        self.save_as_button.setObjectName("programs_save_as")
        self.save_as_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.save_as_button.clicked.connect(self.save_as_dialog)
        self.library_programs_button = QPushButton(self)
        self.library_programs_button.setObjectName("library_programs_button")
        self.library_programs_button.clicked.connect(self.open_library_programs)

        tools1 = QHBoxLayout()
        tools1.setSpacing(2)
        for b in (
            self.add_step,
            self.remove_step,
            self.move_up,
            self.move_down,
            self.undo_button,
            self.redo_button,
        ):
            tools1.addWidget(b)
        tools1.addStretch(1)
        tools2 = QHBoxLayout()
        tools2.setSpacing(2)
        for b in (self.new_button, self.open_button, self.save_button):
            tools2.addWidget(b)
        tools2.addWidget(self.save_as_button)
        tools2.addWidget(self.library_programs_button)
        tools2.addStretch(1)

        self.steps_model = StepTreeModel(self)
        self.steps = QTreeView(self)
        self.steps.setObjectName("programs_steps")
        self.steps.setModel(self.steps_model)
        self.steps.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.steps.setRootIsDecorated(True)
        self.steps.header().setStretchLastSection(False)
        em = self.fontMetrics().averageCharWidth()
        self.steps.header().resizeSection(0, em * 8)
        self.steps.header().resizeSection(1, em * 20)
        self.steps.header().resizeSection(3, em * 16)
        self.steps.header().resizeSection(4, em * 12)
        self.steps.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.steps.setMinimumHeight(self.fontMetrics().height() * 5)
        self.steps.selectionModel().currentChanged.connect(self._on_tree_current_changed)

        self._empty = QLabel(self)
        self._empty.setWordWrap(True)
        self._empty.setProperty("role", "muted")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_add = QPushButton(self)
        self.empty_add.setObjectName("programs_empty_add")
        self.empty_add.clicked.connect(self._on_add_clicked)

        left = WorkspaceCard(self)
        self._steps_card = left
        self._steps_heading = CardCaption(left)
        self._steps_heading.hide()
        tools1.insertWidget(0, self._steps_heading, 1)
        left_layout = left.body
        left_layout.setSpacing(3)
        left_layout.addLayout(tools1)
        left_layout.addLayout(tools2)
        left_layout.addWidget(self.steps, 1)
        empty_row = QHBoxLayout()
        empty_row.addStretch()
        empty_row.addWidget(self._empty)
        empty_row.addWidget(self.empty_add)
        empty_row.addStretch()
        left_layout.addLayout(empty_row)

        self.properties_panel = StepPropertiesPanel(self)
        self.properties_panel.command_labels = self._command_labels
        self.properties_panel.bind(
            self._editor,
            self._on_properties_changed,
            command_names=self._command_names,
            command_ids=self._command_ids,
        )
        self._vars_title = QLabel(self)
        self._vars_title.setFont(self._prompt_title.font())
        self.vars_model = QStandardItemModel(0, len(VARIABLE_COLUMNS), self)
        self.variables = QTableView(self)
        self.variables.setObjectName("programs_variables")
        self.variables.setModel(self.vars_model)
        self.variables.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.variables.verticalHeader().hide()
        self.variables.horizontalHeader().setStretchLastSection(True)

        self.binding_panel = BindingPanel(self._on_binding_panel_changed, self)
        self._vars_title.setWordWrap(True)
        em_h = self.fontMetrics().height()
        for table in (self.variables, self.binding_panel.table):
            table.setMinimumHeight(em_h * 5)
            table.setSizeAdjustPolicy(
                QAbstractScrollArea.SizeAdjustPolicy.AdjustToContentsOnFirstShow
            )

        props = ProgramPage(self)
        props.setObjectName("programs_right_scroll")
        self.branch_tools = BranchTools(
            self._ctx,
            self.steps_model,
            _ADD_KIND_ORDER,
            self._insert_step,
            self._select_step,
            props,
        )
        props.body.addWidget(self.branch_tools)
        props.body.addWidget(self.properties_panel)
        props.body.addWidget(self._vars_title)
        props.body.addWidget(self.variables, 1)
        props.body.addWidget(self.binding_panel, 1)
        self.property_tabs = QTabWidget(self)
        self.property_tabs.addTab(props, "")
        self.monitors = RulePanel(self, self._ctx, self._editor, monitor=True)
        self.guards = RulePanel(self, self._ctx, self._editor, monitor=False)
        self.property_tabs.addTab(self.monitors, "")
        self.property_tabs.addTab(self.guards, "")
        self.definitions = DefinitionPanel(
            self, self._ctx, self._editor, self._protocol_ids, self._response_fields
        )
        self.property_tabs.addTab(self.definitions, "")
        self.property_tabs.setUsesScrollButtons(True)

        self.splitter = PanelSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setObjectName("programs_splitter")
        self.splitter.addWidget(left)
        self._inspector = WorkspaceCard()
        self._inspector.body.addWidget(self.property_tabs)
        self.splitter.addWidget(self._inspector)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)

        self.status_note = QLabel(self)
        self.status_note.setTextFormat(Qt.TextFormat.PlainText)
        self.status_note.setWordWrap(True)
        self.status_note.setProperty("role", "muted")
        self.status_note.hide()
        self._warning_note_active: bool = False

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)
        layout.addLayout(self._run_bar1)
        layout.addLayout(self._run_bar2)
        banners_host = QWidget(self)
        from PySide6.QtWidgets import QLayout, QSizePolicy

        banners_host.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        banners_layout = QVBoxLayout(banners_host)
        banners_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        banners_layout.setContentsMargins(0, 0, 0, 0)
        banners_layout.addWidget(self.run_banner)
        banners_layout.addWidget(self.prompt)
        banners_layout.addWidget(self.hold_panel)
        banners_layout.addWidget(self.cleanup_panel)
        banners_layout.addWidget(self.problem_banner)
        banners_scroll = QScrollArea(self)
        banners_scroll.setObjectName("programs_banners_scroll")
        banners_scroll.setWidgetResizable(True)
        banners_scroll.setFrameShape(QFrame.Shape.NoFrame)
        banners_scroll.setWidget(banners_host)
        banners_scroll.setSizePolicy(
            banners_scroll.sizePolicy().Policy.Preferred,
            banners_scroll.sizePolicy().Policy.Maximum,
        )
        em = self.fontMetrics().height()
        banners_scroll.setMaximumHeight(em * 10)
        self.banners_scroll = banners_scroll
        banners_scroll.setVisible(False)
        layout.addWidget(banners_scroll)
        layout.addWidget(self.splitter, 1)
        layout.addWidget(self.status_note)

    def show_workspace(self) -> None:
        """Keep the command header and the active step inspector visually separate."""
        self._steps_card.expand()
        self._inspector.expand()
        self._steps_heading.show()
        self._set_step_heading()
        self.buttons["run"].hide()
        self.library_programs_button.hide()
        for file_button in (self.new_button, self.save_button):
            file_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for button in (
            self.add_step,
            self.buttons["pause"],
            self.buttons["stop"],
            self.buttons["step"],
        ):
            button.setProperty("role", "pill")

    def _attach_undo_shortcuts(self) -> None:
        undo_sc = QShortcut(QKeySequence.StandardKey.Undo, self)
        undo_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        undo_sc.activated.connect(self.undo_edit)
        redo_sc = QShortcut(QKeySequence.StandardKey.Redo, self)
        redo_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        redo_sc.activated.connect(self.redo_edit)
        del_sc = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.steps)
        del_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        del_sc.activated.connect(self.remove_selected_step)

    @property
    def undo_stack(self) -> QUndoStack:
        return self.history.stack

    def adopt_history(self, history: QtHistory) -> None:
        try:
            stack_parent = cast("QObject | None", history.stack.parent())
        except RuntimeError:
            return
        if stack_parent is not None and stack_parent is not self:
            return
        if self.history is not history:
            old_stack = self.history.stack
            self._disconnect_stack_signals()
            self.history = history
            self._editor.set_history(history)
            if shiboken6.isValid(old_stack):
                old_stack.setParent(None)
                old_stack.deleteLater()
        self._connect_history_signals()
        self._refresh_all()

    def _connect_history_signals(self) -> None:
        self._disconnect_stack_signals()
        stack = self.history.stack
        if not shiboken6.isValid(stack):
            return
        stack.canUndoChanged.connect(self._on_stack_changed)
        stack.canRedoChanged.connect(self._on_stack_changed)
        stack.indexChanged.connect(self._on_stack_index_changed)
        self._connected_stacks.append(stack)

    def _disconnect_stack_signals(self) -> None:
        for stack in self._connected_stacks:
            if shiboken6.isValid(stack):
                try:
                    stack.canUndoChanged.disconnect(self._on_stack_changed)
                    stack.canRedoChanged.disconnect(self._on_stack_changed)
                    stack.indexChanged.disconnect(self._on_stack_index_changed)
                except (RuntimeError, TypeError):
                    pass
        self._connected_stacks.clear()

    def set_file_services(self, codec: CodecPort | None, files: FilesPort | None) -> None:
        self._codec = codec
        self._files = files
        self._editor.attach_services(codec, files)

    def _on_stack_changed(self, _can: bool) -> None:
        if not self._shut_down:
            try:
                self._update_buttons()
            except RuntimeError:
                pass

    def _on_stack_index_changed(self, _index: int) -> None:
        if not self._shut_down:
            try:
                self._update_buttons()
            except RuntimeError:
                pass

    def _on_hold_retry(self) -> None:
        self.controller.hold_decision(HoldChoice.RETRY)
        self._refresh_all()

    def _on_hold_skip(self) -> None:
        self.controller.hold_decision(HoldChoice.SKIP)
        self._refresh_all()

    def _on_hold_stop(self) -> None:
        self.controller.hold_decision(HoldChoice.STOP)
        self._refresh_all()

    def _hold_role_for_action(self) -> str:
        held = getattr(self.controller, "held_role_id", "") or ""
        if held:
            return str(held)
        roles = self._editor.model.roles
        return roles[0].id if roles else ""

    def _on_hold_reconnect(self) -> None:
        rec = getattr(self.controller, "reconnect_role", None)
        if callable(rec):
            rec(self._hold_role_for_action())
        self._refresh_all()

    def _on_hold_rebind(self) -> None:
        sid = self.hold_panel.rebind_combo.currentData()
        if isinstance(sid, str) and sid:
            self.rebind_in_hold(self._hold_role_for_action(), sid, retry=True)

    def _handle_for_session_id(self, session_id: str) -> SessionHandle | None:
        direct = self._handles.get(session_id)
        if direct is not None:
            return direct
        for h in self._handles.values():
            if getattr(h, "session_id", "") == session_id:
                return h
        return None

    def rebind_in_hold(self, role_id: str, session_id: str, *, retry: bool = True) -> bool:
        if self._shut_down:
            return False
        handle = self._handle_for_session_id(session_id)
        if handle is None:
            self.hold_panel.set_rebind_feedback(
                "programs.hold.rebind_feedback_err",
                role=role_id,
                reason=self._ctx.t("programs.bind.compat.missing"),
            )
            return False
        # The service checks the replacement's command and field definitions before retry.
        if errors := self._protocol_errors({role_id: session_id}, only_role=role_id):
            self.hold_panel.set_rebind_feedback(
                "programs.hold.rebind_feedback_err",
                role=role_id,
                reason=self._ctx.issue_text(errors[0]),
            )
            return False
        ok = self.controller.rebind_role(role_id, session_id, handle, retry=retry)
        if ok:
            bindings = getattr(self.controller, "bindings", None)
            self._bindings = (
                dict(cast("Mapping[str, str]", bindings))
                if isinstance(bindings, Mapping)
                else {**self._bindings, role_id: session_id}
            )
            self.hold_panel.set_rebind_feedback(
                "programs.hold.rebind_feedback_ok", role=role_id, session=session_id
            )
            self.binding_rebound.emit(role_id, session_id)
        else:
            issues = getattr(self.controller, "last_rebind_issues", ())
            reason = (
                self._ctx.issue_text(issues[0])
                if issues
                else self._ctx.t("programs.bind.compat.missing")
            )
            self.hold_panel.set_rebind_feedback(
                "programs.hold.rebind_feedback_err", role=role_id, reason=reason
            )
        self._refresh_all()
        return ok

    def _on_abandon_button(self) -> None:
        self.request_abandon_cleanup()

    def request_abandon_cleanup(self) -> Any:
        if self._shut_down or self.controller.state is not RunState.STOPPING:
            return None
        if self._abandon_box is not None and shiboken6.isValid(self._abandon_box):
            self._abandon_box.close()
            self._abandon_box.deleteLater()
        t = self._ctx.t
        box, buttons = messages.build_box(
            self,
            t("programs.cleanup.abandon_title"),
            t("programs.cleanup.abandon_text"),
            [
                (t("programs.cleanup.abandon_confirm"), "destructive"),
                (t("common.cancel"), "reject"),
            ],
            default=1,
        )
        box.setObjectName("programs_abandon_confirm_box")
        box.setWindowModality(Qt.WindowModality.NonModal)
        buttons[0].setObjectName("programs_abandon_confirm_yes")
        buttons[1].setObjectName("programs_abandon_confirm_no")
        buttons[0].setAccessibleName(t("programs.cleanup.abandon_confirm"))
        buttons[1].setAccessibleName(t("common.cancel"))
        self._abandon_box = box
        buttons[0].clicked.connect(lambda: self._finish_abandon_box(box, True))
        buttons[1].clicked.connect(lambda: self._finish_abandon_box(box, False))
        box.show()
        return box

    def _finish_abandon_box(self, box: Any, confirmed: bool) -> None:
        if self._abandon_box is box:
            self._abandon_box = None
        if shiboken6.isValid(box):
            box.close()
            box.deleteLater()
        if confirmed and not self._shut_down:
            self.controller.abandon_cleanup()
            self._refresh_all()

    @property
    def editor(self) -> ExperimentEditor:
        return self._editor

    def set_handles(
        self, handles: Mapping[str, SessionHandle], bindings: Mapping[str, str] | None = None
    ) -> None:
        self._handles = dict(handles)
        if bindings is not None:
            self._bindings = dict(bindings)
        self._cancel_if_stale()
        self._refresh_binding_panel()
        self._update_buttons()

    def set_dry_run_handles(
        self, handles: Mapping[str, SessionHandle], bindings: Mapping[str, str] | None = None
    ) -> None:
        self._dry_handles = dict(handles)
        if bindings is not None:
            self._dry_bindings = dict(bindings)

    def set_session_choices(self, choices: Sequence[SessionChoice]) -> None:
        self._session_choices = tuple(choices)
        self._cancel_if_stale()
        self._refresh_binding_panel()

    def set_bindings(self, bindings: Mapping[str, str]) -> None:
        self._bindings = dict(bindings)
        self._cancel_if_stale()
        self._refresh_binding_panel()
        self._update_buttons()

    def set_program_source(self, source: ProgramSource) -> None:
        self._program_source = source
        field = QApplication.focusWidget()
        if self._selected_step_id and (not field or not self.properties_panel.isAncestorOf(field)):
            self.properties_panel.refresh()

    def offline_protocol(self, role_id: str) -> Protocol | None:
        source = self._program_source
        role = self._editor.model.role(role_id)
        if source and source.protocol_id and role and role.protocol.id == source.protocol_id:
            return source.protocol
        return None

    def _command_labels(self, role_id: str, requests_only: bool) -> Mapping[str, str] | None:
        source = self._program_source
        if source is None or self.offline_protocol(role_id) is None:
            return None
        handle = self._handles.get(self._bindings.get(role_id, ""))
        if handle is not None and handle.protocol() is not source.protocol:
            return None
        return source.labels(requests_only=requests_only)

    def set_command_callbacks(
        self, command_names: CommandNames | None, command_ids: CommandIds | None
    ) -> None:
        self._command_names = command_names
        self._command_ids = command_ids
        self._refresh_rules()
        self.properties_panel.bind(
            self._editor,
            self._on_properties_changed,
            command_names=command_names,
            command_ids=command_ids,
        )

    def _choices(self) -> tuple[SessionChoice, ...]:
        return (
            tuple(self._session_choices())
            if callable(self._session_choices)
            else tuple(self._session_choices)
        )

    def _protocol_errors(
        self,
        bindings: Mapping[str, str],
        *,
        only_role: str | None = None,
        check_content: bool = False,
    ) -> tuple[Issue, ...]:
        choices = {choice.session_id: choice for choice in self._choices()}
        # Standalone callers can supply handles without a session catalog.
        if not choices:
            return ()
        protocols: dict[str, Protocol] = {}
        for role in self._editor.model.roles:
            if only_role is not None and role.id != only_role:
                continue
            sid = bindings.get(role.id, "")
            if not sid:
                return (issue("experiment.unbound_role", role=role.id),)
            handle = self._handle_for_session_id(sid)
            if handle is None:
                return (issue("experiment.session_closed", role=role.id, session=sid),)
            if not isinstance(handle, ChannelSessionHandle):
                continue
            choice = choices.get(sid)
            if choice is None or not choice.protocol_id:
                return (issue("experiment.compat_missing_protocol", role=role.id),)
            if not choice.matches(role.protocol.id):
                return (
                    issue(
                        "experiment.compat_id",
                        role=role.id,
                        expected=role.protocol.id,
                        actual=choice.protocol_id,
                    ),
                )
            if check_content:
                snapshot = handle.protocol()
                if isinstance(snapshot, Protocol):
                    protocols[role.id] = snapshot
        if not protocols:
            return ()
        return tuple(
            problem
            for problem in check_compatibility(self._editor.model, protocols)
            if problem.level is Level.ERROR
        )

    def _protocol_ids(self) -> tuple[str, ...]:
        ids = [c.protocol_id for c in self._choices() if c.protocol_id]
        if self._program_source and self._program_source.protocol_id:
            ids.insert(0, self._program_source.protocol_id)
        return tuple(dict.fromkeys(ids))

    def _response_fields(self, role: str, command_id: str) -> tuple[str, ...]:
        handle = self._handles.get(self._bindings.get(role, ""))
        protocol = handle.protocol() if handle else self.offline_protocol(role)
        if isinstance(protocol, Protocol):
            for command in protocol.commands:
                if command.id == command_id:
                    return tuple(sorted(command_response_fields(command)))
        return ()

    def _sync_role_bindings(self) -> None:
        roles = self._editor.model.roles
        if roles is self._roles:
            return
        previous = {role.id: role.protocol.id for role in self._roles}
        current = {role.id: role.protocol.id for role in roles}
        self._roles = roles
        removed = previous.keys() - current.keys()
        added = current.keys() - previous.keys()
        for bindings in (self._bindings, self._dry_bindings):
            if len(removed) == len(added) == 1:
                old, new = next(iter(removed)), next(iter(added))
                if old in bindings and previous[old] == current[new]:
                    bindings[new] = bindings[old]
            for old in removed:
                bindings.pop(old, None)
            for name in current.keys() & previous.keys():
                if previous[name] != current[name] and (
                    bindings is self._bindings or name in bindings
                ):
                    bindings[name] = ""
        # A new role has no chosen session until the user binds it explicitly.
        for name in added:
            self._bindings.setdefault(name, "")

    def bindings(self) -> dict[str, str]:
        return dict(self._bindings)

    def preflight_issues(self) -> tuple[Issue, ...]:
        return self._editor.preflight_issues(bindings=self._bindings)

    def rebind_role(self, role_id: str, session_id: str) -> bool:
        if self.active or self._closing:
            return False
        self._bindings[role_id] = session_id
        self.properties_panel.refresh()
        self._refresh_binding_panel()
        self.binding_rebound.emit(role_id, session_id)
        return True

    def _on_binding_panel_changed(self, role_id: str, session_id: str) -> None:
        self.rebind_role(role_id, session_id)

    def add_step_of_kind(self, kind: StepKind) -> str | None:
        if kind not in _ADD_KIND_ORDER or self._shut_down:
            return None
        source = self._program_source
        if (
            self._initial_draft
            and source
            and source.protocol_id
            # A matching role may already be bound or explicitly disconnected.
            and not any(role.protocol.id == source.protocol_id for role in self._editor.model.roles)
            and self._editor.can_edit_structure()
            and not self._editor.document.modified
            and not self._editor.path
            and not self._editor.can_redo()
        ):
            blank = source.document(self._ctx.t("program_builder.new"))
            self._replace_with_new(ExperimentEditor(blank))
        return self._insert_step(kind, None, "steps")

    def _insert_step(self, kind: StepKind, parent_id: str | None, slot: str) -> str | None:
        if self._shut_down or self._closing or not self._editor.can_edit_structure():
            return None
        role_id = self._editor.model.roles[0].id if self._editor.model.roles else None
        sid = self._editor.add_step(kind, parent_id=parent_id, slot=slot, role_id=role_id)
        if sid is None:
            self._show_problem_key("program_builder.limit")
            return None
        self.property_tabs.setCurrentIndex(0)
        self._select_step(sid)
        self.steps.scrollTo(self.steps.currentIndex())
        return sid

    def remove_selected_step(self) -> bool:
        if self._selected_step_id is None or self._selected_fixed:
            return False
        return self._editor.remove_step(self._selected_step_id)

    def move_selected_step(self, direction: int) -> bool:
        if self._selected_step_id is None or self._selected_fixed:
            return False
        return self._editor.move_step(self._selected_step_id, direction)

    def undo_edit(self) -> bool:
        if self._editor.mode is EditMode.LOCKED:
            return False
        ok = self._editor.undo()
        if ok:
            self._refresh_all()
        return ok

    def redo_edit(self) -> bool:
        if self._editor.mode is EditMode.LOCKED:
            return False
        ok = self._editor.redo()
        if ok:
            self._refresh_all()
        return ok

    @property
    def active(self) -> bool:
        if self._shut_down:
            return False
        return (
            self._pending is not None
            or self._recording is not None
            or self.controller.state not in (RunState.IDLE, RunState.FINISHED)
        )

    def start_run(self) -> bool:
        if self._shut_down or self._closing or self._pending is not None:
            return False
        self._finish_step_edit()
        state = self.controller.state
        if state is RunState.PAUSED:
            if not self.controller.update_pending_params(self._editor.model):
                self._show_preflight_issues(self.controller.service.preflight_issues)
                self._refresh_all()
                return False
            ok = self.controller.resume()
            self._clear_problem()
            self._refresh_all()
            self.tab_status_changed.emit()
            return ok
        if self.active:
            return False
        self.cleanup_panel.acknowledge()
        self._clear_problem()
        if self.dry_run.isChecked():
            if self._dry_handles:
                handles = self._dry_handles
                bindings = self._dry_bindings or self._bindings
                ok = self.controller.start(self._editor.model, bindings, handles, dry_run=True)
                if not ok:
                    self._show_preflight_issues(self.controller.preflight_issues)
                    self._refresh_all()
                    return False
                self._last_dry_result = None
                self._dry_run_completed = True
                return self._after_run_started()
            return self._start_virtual_dry_run()
        self._last_dry_result = None
        self._dry_run_completed = False
        handles = self._handles
        if not handles:
            self._show_problem_key("programs.no_handles_reason")
            return False
        if errors := self._protocol_errors(self._bindings, check_content=True):
            self._show_preflight_issues(errors)
            return False
        if self._ctx.runs is not None:
            return self._prepare_recording(self._ctx.runs)
        ok = self.controller.start(self._editor.model, self._bindings, handles, dry_run=False)
        if not ok:
            self._show_preflight_issues(self.controller.preflight_issues)
            self._refresh_all()
            return False
        return self._after_run_started()

    def _prepare_recording(self, runs: RunCoordinator) -> bool:
        document = self._editor.model
        bindings = dict(self._bindings)
        handles = {
            sid: handle
            for rid, sid in bindings.items()
            if (handle := self._handles.get(sid) or self._handles.get(rid)) is not None
        }
        snapshots = {sid: h.protocol() for sid, h in handles.items()}
        pins = {sid: pin_from_snapshot(obj) for sid, obj in snapshots.items()}
        problems = self._editor.preflight_issues(bindings, pins)
        if problems:
            self._show_preflight_issues(problems)
            return False
        try:
            job = runs.prepare(document, bindings, handles, clock=self._clock)
        except (OSError, RuntimeError, ValueError) as exc:
            code = exc.errno if isinstance(exc, OSError) else 0
            self._recording_failed(issue("journal.error.writer_failed", errno=code or 0))
            return False
        self._pending = _PendingStart(job, document, bindings, handles, snapshots)
        self._set_status("programs.recording.preparing")
        self._ui_timer.start(50)
        self._refresh_all()
        self.tab_status_changed.emit()
        return True

    def _cancel_if_stale(self) -> None:
        pending = self._pending
        if pending is None:
            return
        if (
            self._editor.model is not pending.document
            or self._bindings != pending.bindings
            or bool(self._protocol_errors(self._bindings))
            or any(
                not pending.matches(sid, self._handles.get(sid) or self._handles.get(role))
                for role, sid in pending.bindings.items()
                if sid in pending.handles
            )
        ):
            self._cancel_start()
            self._show_problem_key("programs.recording.stale")

    def _cancel_start(self) -> None:
        pending, self._pending = self._pending, None
        if pending is None:
            return
        pending.job.cancel()
        self._ui_timer.stop()
        self._set_status("programs.recording.cancelled")
        self._refresh_all()
        self.tab_status_changed.emit()

    def _poll_start(self) -> None:
        self._cancel_if_stale()
        pending = self._pending
        if pending is None or not pending.job.ready:
            return
        self._pending = None
        self._ui_timer.stop()
        job = pending.job
        problem = job.problem
        if problem is not None:
            job.cancel()
            self._recording_failed(problem)
        elif self.controller.start(
            pending.document, pending.bindings, pending.handles, recording=job
        ):
            self._recording = job
            self._status_pair = None
            self.recording_started.emit(pending.document, job)
            self._after_run_started()
            self._poll_recording()
            return
        else:
            self._status_pair = None
            self._show_preflight_issues(self.controller.preflight_issues)
        self._refresh_all()
        self.tab_status_changed.emit()

    def _recording_failed(self, problem: Issue) -> None:
        self._status_pair = None
        self._render_status()
        self._problem_info = ("recording", problem)
        self._render_problem()
        self.problem_banner.setVisible(True)
        self._sync_banners_visibility()

    def _poll_recording(self) -> None:
        job = self._recording
        if job is None:
            return
        finished = job.finished
        problem = job.problem
        if problem is not None and self._problem_info != ("recording", problem):
            self._recording_failed(problem)
        if self.controller.state is not RunState.FINISHED:
            return
        if not finished:
            if problem is None:
                self._set_status("programs.recording.finishing")
            return
        self._recording = None
        self._ui_timer.stop()
        if problem is None:
            self._set_status("programs.recording.saved", run_id=job.run_id)
        self._refresh_all()
        self.tab_status_changed.emit()

    def _after_run_started(self) -> bool:
        self._ran_once = True
        self._prompt_attention = False
        self._hold_since_ns = None
        self._ui_timer.start(250)
        self._refresh_all()
        self.tab_status_changed.emit()
        return True

    def _start_virtual_dry_run(self) -> bool:
        model = self._editor.model
        static_errors = [i for i in self._editor.static_issues() if i.level is Level.ERROR]
        if static_errors:
            self._show_preflight_issues(static_errors)
            self._refresh_all()
            return False
        bmap = {role.id: (self._bindings.get(role.id) or role.id) for role in model.roles}
        try:
            result = DryRunDriver.run_document(model, bindings=bmap)
        except RunnerPreflightError as exc:
            self._show_preflight_issues(tuple(exc.issues))
            self._refresh_all()
            return False
        except RuntimeError as exc:
            self._show_problem_key("programs.dry_failed", reason=str(exc))
            return False
        self._last_dry_result = result
        self._dry_run_completed = True
        self._ran_once = True
        self.cleanup_panel.show_verdicts(result.verdicts)
        outcome_key = {
            RunOutcome.COMPLETED: "programs.outcome.completed",
            RunOutcome.STOPPED: "programs.outcome.stopped",
            RunOutcome.FAILED: "programs.outcome.failed",
        }[result.outcome]
        self._set_status("programs.dry.done", outcome=self._ctx.t(outcome_key))
        self._refresh_all()
        self.tab_status_changed.emit()
        return True

    def _show_preflight_issues(self, issues: Sequence[Issue]) -> None:
        errors = [i for i in issues if i.level is Level.ERROR] or list(issues)
        if not errors:
            return
        self._problem_info = ("issues", tuple(errors), len(errors))
        self._render_problem()
        self.problem_banner.setVisible(True)
        self._sync_banners_visibility()
        self.steps_model.set_step_issues(self._issues_by_step(errors))

    def _issues_by_step(self, issues: Sequence[Issue]) -> dict[str, str]:
        out: dict[str, str] = {}
        ids = {s.id for s in self._editor.model.all_steps()}
        for item in issues:
            text = self._ctx.issue_text(item)
            found = next(
                (sid for sid in ids if sid and (sid in item.path or sid in str(item.args))), None
            )
            if found is not None:
                out[found] = out.get(found, "") or text
        return out

    def _show_problem(self, text: str) -> None:
        self._problem_info = ("raw", text)
        self._render_problem()
        self.problem_banner.setVisible(True)
        self._sync_banners_visibility()

    def _show_problem_key(self, key: str, **args: object) -> None:
        self._problem_info = ("key", key, dict(args))
        self._render_problem()
        self.problem_banner.setVisible(True)
        self._sync_banners_visibility()

    def _render_problem(self) -> None:
        if self._problem_info is None:
            self.problem_label.setText("")
            return
        kind = self._problem_info[0]
        if kind == "key":
            self.problem_label.setText(self._ctx.t(self._problem_info[1], **self._problem_info[2]))
        elif kind == "recording":
            reason = self._ctx.issue_text(self._problem_info[1])
            if self._problem_info[1].code == "journal.error.incomplete_series":
                self.problem_label.setText(reason)
                return
            self.problem_label.setText(self._ctx.t("programs.recording.failed", reason=reason))
        elif kind == "issues":
            _tag, issues, count = self._problem_info
            head = self._ctx.t("programs.plural.preflight_errors", count=count)
            lines = [self._ctx.issue_text(i) for i in issues]
            self.problem_label.setText("\n".join([head, *lines]))
        else:
            self.problem_label.setText(str(self._problem_info[1]))

    def _clear_problem(self) -> None:
        self._problem_info = None
        self.problem_label.setText("")
        self.problem_banner.setVisible(False)
        self.steps_model.set_step_issues({})
        self._sync_banners_visibility()

    def _refresh_run_warnings(self) -> None:
        ws = self.controller.warnings
        if not ws:
            if self._warning_note_active:
                self._warning_note_active = False
                self._render_status()
            return
        lines: list[str] = []
        for w in ws[-5:]:
            text = self._ctx.issue_text(w)
            extra = str(dict(w.args).get("message", ""))
            if extra and extra not in text:
                text = f"{text} - {extra}"
            lines.append(text)
        self._warning_note_active = True
        self.status_note.show()
        self.status_note.setText("\n".join(lines))

    def _set_status(self, key: str, **args: object) -> None:
        self._warning_note_active = False
        self._status_pair = (key, dict(args))
        self._render_status()

    def _render_status(self) -> None:
        self.status_note.setVisible(self._status_pair is not None)
        if self._status_pair is None:
            self.status_note.setText("")
        else:
            key, args = self._status_pair
            self.status_note.setText(self._ctx.t(key, **args))

    def _finish_step_edit(self) -> None:
        field = QApplication.focusWidget()
        if field is not None and self.properties_panel.isAncestorOf(field):
            field.clearFocus()

    def save_to_path(self, path: Path | None = None) -> SaveResult:
        self._finish_step_edit()
        self._editor.attach_services(self._codec, self._files)
        target = path
        if target is None and self._editor.path is None:
            chosen = self._ask_save_path()
            if chosen is None:
                return SaveResult(ok=False, needs_path=True)
            target = chosen
        res = self._editor.save(target)
        if res.ok and res.path is not None:
            self._ctx.settings.set(PROGRAM_LAST_PATH, str(res.path.parent))
            self._set_status("programs.file.saved", path=str(res.path))
            self._clear_problem()
        elif res.needs_services:
            self._show_problem(self._ctx.t("programs.file.no_services"))
        else:
            detail = self._save_error_text(res)
            self._show_problem(self._ctx.t("programs.file.error", reason=detail))
            self.steps_model.set_step_issues(self._issues_by_step(res.issues))
        self._refresh_all()
        return res

    def _save_error_text(self, res: SaveResult) -> str:
        parts: list[str] = []
        if res.issues:
            parts.append(self._ctx.t("programs.plural.preflight_errors", count=len(res.issues)))
            parts.extend(self._ctx.issue_text(i) for i in res.issues[:5])
        if res.error is not None:
            parts.append(self._ctx.issue_text(res.error))
        return "; ".join(parts)

    def confirm_discard_changes(self, parent: QWidget | None = None) -> bool:
        self._finish_step_edit()
        if not self._editor.document.modified:
            return True
        t = self._ctx.t
        choice = messages.ask(
            parent if parent is not None else self,
            t("editor.unsaved"),
            self._editor.model.name,
            [
                (t("editor.discard"), "destructive"),
                (t("common.cancel"), "reject"),
                (t("action.file_save"), "accept"),
            ],
            default=1,
        )
        if choice == 0:
            return True
        if choice == 2:
            return self.save_dialog()
        return False

    def new_dialog(self) -> bool:
        if self.active or self._closing or self._shut_down or not self._editor.can_edit_structure():
            return False
        source = self._program_source
        if source is None:
            role = next(iter(self._roles), None)
            pid = role.protocol.id if role else ""
            source = ProgramSource(pid, role.title if role else "", Protocol((), ()))
        previous = self._editor
        dialog = NewProgramDialog(self._ctx, source, self)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            editor = dialog.new_editor()
        finally:
            dialog.deleteLater()
        if self._editor is not previous or self.active or not self.confirm_discard_changes():
            return False
        if self._closing or self._shut_down or self.active or self._editor is not previous:
            return False
        self._replace_with_new(editor)
        self._set_status("program_builder.created", name=editor.model.name)
        return True

    def _replace_with_new(self, editor: ExperimentEditor) -> None:
        self._bindings.clear()
        self._dry_bindings.clear()
        self.property_tabs.setCurrentIndex(0)
        self._install_editor(editor)
        self._clear_problem()
        self.editor_changed.emit()

    def open_from_path(self, path: Path, *, discard: bool = False) -> bool:
        if self.active or self._closing:
            return False
        if self._codec is None or self._files is None:
            self._show_problem_key("programs.file.no_services")
            return False
        if not discard and not self.confirm_discard_changes():
            return False
        try:
            early_issue = _early_step_limit_issue(path)
            if early_issue is not None:
                raise FormatError(early_issue)
            new_editor = ExperimentEditor.open_file(
                path, codec=self._codec, files=self._files, history=self.history
            )
        except FormatError as exc:
            detail = self._ctx.issue_text(exc.problem)
            self._show_problem(self._ctx.t("programs.file.error", reason=detail))
            return False
        self._install_editor(new_editor)
        self._ctx.settings.set(PROGRAM_LAST_PATH, str(path.parent))
        self._set_status("programs.file.opened", name=new_editor.model.name)
        self._clear_problem()
        self.editor_changed.emit()
        return True

    def open_catalog_program(self, model: ExperimentDocument) -> None:
        """Install a verified example after the session has confirmed replacement."""
        self._bindings.clear()
        self._dry_bindings.clear()
        self._install_editor(ExperimentEditor(model, codec=self._codec, files=self._files))
        self._set_status("programs.file.opened", name=model.name)
        self._clear_problem()
        self.editor_changed.emit()

    def _install_editor(self, editor: ExperimentEditor) -> None:
        self.controller.clear_result()
        self._ran_once = False
        self._last_state = self.controller.state
        if not self.cleanup_panel.failed:
            self.cleanup_panel.acknowledge()
            self._sync_banners_visibility()
        self._last_dry_result = None
        self._dry_run_completed = False
        if self._unsub_doc is not None:
            self._unsub_doc()
        self.undo_stack.clear()
        editor.set_history(self.history)
        self._editor = editor
        self._initial_draft = False
        self._roles = editor.model.roles
        for bindings in (self._bindings, self._dry_bindings):
            for key in bindings.keys() - {r.id for r in self._roles}:
                bindings.pop(key)
        self._selected_step_id = None
        self._selected_fixed = False
        self._unsub_doc = editor.document.subscribe(self._on_doc_changed)
        editor.attach_services(self._codec, self._files)
        self.properties_panel.bind(
            editor,
            self._on_properties_changed,
            command_names=self._command_names,
            command_ids=self._command_ids,
        )
        self.steps_model.set_document(editor.model)
        self._select_first_step_if_none()
        self._refresh_all()

    def _default_open_dir(self) -> str:
        stored = self._ctx.settings.get(PROGRAM_LAST_PATH)
        if stored:
            return stored
        return str(self._editor.path.parent) if self._editor.path is not None else ""

    def _ask_open_path(self) -> Path | None:
        chosen, _filter = QFileDialog.getOpenFileName(
            self,
            self._ctx.t("programs.open_title"),
            self._default_open_dir(),
            self._ctx.t("programs.file_filter"),
        )
        return Path(chosen) if chosen else None

    def _ask_save_path(self) -> Path | None:
        base = self._default_open_dir()
        label = self._editor.model.name.strip()[:48]
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in label).strip("_")
        filename = f"program_{slug}.json" if slug else "program.json"
        suggested = str(Path(base) / filename)
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            self._ctx.t("programs.save_title"),
            suggested,
            self._ctx.t("programs.file_filter"),
        )
        return Path(chosen) if chosen else None

    def open_dialog(self) -> bool:
        path = self._ask_open_path()
        return self.open_from_path(path) if path is not None else False

    def save_dialog(self) -> bool:
        return self.save_to_path().ok

    def save_as_dialog(self) -> bool:
        chosen = self._ask_save_path()
        return self.save_to_path(chosen).ok if chosen is not None else False

    def open_library_programs(self) -> bool:
        from protobench_ui.presentation.protocol.library_browser import (
            browse_program_library,
            choose_program_save_path,
            confirm_overwrite,
            discard_materialized_program,
            materialize_program_copy,
            save_program_copies,
        )

        ctx = self._ctx
        t = ctx.t
        try:
            choice = browse_program_library(ctx, self, ctx.protocol_files())
            if choice is None:
                return False
            entry, action = choice
            # Both actions must be able to open the copy using this editor's services.
            codec = self._codec
            if self._files is None or not isinstance(codec, ProgramCodecPort):
                messages.inform(
                    self,
                    t("library.programs_title"),
                    t("programs.file.no_services"),
                    t("common.close"),
                    error=True,
                )
                return False
            if action == "open":
                if not self.confirm_discard_changes():
                    return False
                if self.library_run_guard is not None and not self.library_run_guard():
                    return False
                materialized = materialize_program_copy(ctx, codec, entry)
                if not self.open_from_path(materialized.program_path, discard=True):
                    discard_materialized_program(materialized)
                    return False
                self.library_run_copy_opened.emit(materialized)
                return True
            target = choose_program_save_path(ctx, self, entry, self._default_open_dir())
            if target is None:
                return False
            if target.exists() and not confirm_overwrite(ctx, self, target):
                return False
            if not self.confirm_discard_changes():
                return False
            program_path, _proto_paths = save_program_copies(ctx, codec, entry, target)
            return self.open_from_path(program_path, discard=True)
        except FormatError as exc:
            messages.inform(
                self,
                t("library.programs_title"),
                ctx.issue_text(exc.problem),
                t("common.close"),
                error=True,
            )
        except (OSError, ValueError):
            messages.inform(
                self,
                t("library.programs_title"),
                t("library.copy_error"),
                t("common.close"),
                error=True,
            )
        return False

    def tab_suffix(self) -> str:
        t = self._ctx.t
        parts: list[str] = []
        if self.controller.prompts or self._prompt_attention:
            parts.append(t("programs.tab.prompt_suffix"))
        is_dry = self.controller.dry_run or self._dry_run_completed
        if self.active:
            parts.append(t("programs.tab.run_suffix"))
            if is_dry and self._pending is None:
                parts.append(t("programs.tab.dry_suffix"))
        elif is_dry and self._last_dry_result is not None and self.dry_run.isChecked():
            parts.append(t("programs.tab.dry_suffix"))
        return "".join(parts)

    def request_shutdown(self) -> None:
        """Allow cleanup timers to run while the window drains all sessions."""
        if self._closing or self._shut_down:
            return
        self._closing = True
        self._cancel_start()
        self.controller.close()

    def shutdown(self) -> None:
        if self._shut_down:
            return
        self._shut_down = True
        self._recording = None
        if self._pending is not None:
            self._pending.job.cancel()
            self._pending = None
        self._shutdown_guard.disarm()
        self._disconnect_stack_signals()
        if shiboken6.isValid(self._ui_timer):
            self._ui_timer.stop()
        if self._abandon_box is not None and shiboken6.isValid(self._abandon_box):
            self._abandon_box.close()
            self._abandon_box.deleteLater()
        self._abandon_box = None
        if self._unsub_doc is not None:
            self._unsub_doc()
            self._unsub_doc = None
        if self._unsub_lang is not None:
            self._unsub_lang()
            self._unsub_lang = None
        self.controller.set_callbacks(None, None)
        self.controller.close()
        if self._qt_timer is None:
            self.controller.force_release_handles()
            return
        if not shiboken6.isValid(self._qt_timer):
            self.controller.force_release_handles()
            return
        if self._closing or self.controller.state in (RunState.IDLE, RunState.FINISHED):
            self.controller.force_release_handles()
            self._qt_timer.close()
            return
        self._close_cleanup = _CloseCleanup(self._qt_timer, self.controller, self._qt_timer)

    def _on_destroyed(self, *_args: object) -> None:
        self.shutdown()

    def _on_dry_toggled(self, _checked: bool) -> None:
        if not self.dry_run.isChecked():
            self._dry_run_completed = False
            self._last_dry_result = None
        self._update_buttons()
        self.tab_status_changed.emit()

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    # --- internal slots -----------------------------------------------------

    def _on_run_button(self) -> None:
        self.start_run()

    def _on_pause_button(self) -> None:
        self.controller.pause()
        self._refresh_all()

    def _on_stop_button(self) -> None:
        if self._pending is not None:
            self._cancel_start()
            return
        self.controller.stop(emergency=False)
        self._refresh_all()

    def _on_emergency_button(self) -> None:
        if self._pending is not None:
            self._cancel_start()
            return
        self.controller.stop(emergency=True)
        self._refresh_all()

    def _on_step_button(self) -> None:
        self.controller.step_once()
        self._refresh_all()

    def _on_add_clicked(self) -> None:
        self.add_step_of_kind(StepKind.SEND)

    def _on_follow_toggled(self, on: bool) -> None:
        self._ctx.settings.set(PROGRAM_FOLLOW, on)

    def _on_ui_tick(self) -> None:
        if self._shut_down:
            return
        if self._pending is not None:
            self._poll_start()
            return
        self._poll_recording()
        self.controller.refresh()
        self._refresh_run_ui()
        self._refresh_hold()
        self._refresh_vars_table()

    def _on_run_change(self) -> None:
        if self._shut_down:
            return
        state = self.controller.state
        if state is RunState.HOLD and self._hold_since_ns is None:
            self._hold_since_ns = self._clock.monotonic_ns()
        elif state is not RunState.HOLD:
            self._hold_since_ns = None
        if (
            state is RunState.FINISHED
            and self._last_state is not RunState.FINISHED
            and self._ran_once
        ):
            verdicts = (
                self.controller.done.verdicts if self.controller.done else self.controller.verdicts
            )
            self.cleanup_panel.show_verdicts(
                verdicts, getattr(self.controller, "unconfirmed", None)
            )
        elif state is RunState.STOPPING and self._ran_once:
            stage, total = getattr(self.controller, "cleanup_stage_info", (0, 0))
            self.cleanup_panel.show_progress(stage, total, self.controller.verdicts)
        changed = state is not self._last_state
        self._last_state = state
        if not self.active:
            self._ui_timer.stop()
        elif self._recording is not None and state is RunState.FINISHED:
            self._ui_timer.start(50)
        self._refresh_run_warnings()
        self._refresh_run_ui()
        self._refresh_hold()
        self._refresh_prompt()
        self._update_step_progress()
        self._refresh_vars_table()
        self._refresh_binding_states()
        if changed:
            self.tab_status_changed.emit()

    def _on_new_prompt(self, prompt_id: int) -> None:
        self._prompt_attention = True
        self._selected_prompt_id = prompt_id
        QApplication.alert(self.window())
        self._refresh_prompt()
        self.tab_status_changed.emit()

    def _on_prompt_selected(self, index: int) -> None:
        pid = self.prompt_selector.itemData(index)
        if isinstance(pid, int):
            self._selected_prompt_id = pid
            self._refresh_prompt()

    def _selected_prompt(self) -> Any:
        prompts = self.controller.prompts
        if not prompts:
            return None
        for req in prompts:
            if req.prompt_id == self._selected_prompt_id:
                return req
        return prompts[0]

    def _on_prompt_continue(self) -> None:
        req = self._selected_prompt()
        if req is None:
            return
        if req.mode is PromptMode.INPUT:
            value: Any = self._coerce_prompt_input(req.variable, self.prompt_input.text())
        else:
            value = True
        self.controller.answer_prompt(req.prompt_id, value)
        self._prompt_attention = bool(self.controller.prompts)
        self._refresh_prompt()
        self.tab_status_changed.emit()

    def _coerce_prompt_input(self, variable: str, text: str) -> Any:
        from protobench_storage.experiment import VariableType

        spec = next((v for v in self._editor.model.variables if v.id == variable), None)
        stripped = text.strip()
        if spec is not None and spec.type is VariableType.INT:
            try:
                return int(stripped)
            except ValueError:
                return text
        if spec is not None and spec.type is VariableType.FLOAT:
            try:
                return float(stripped)
            except ValueError:
                return text
        if spec is not None and spec.type is VariableType.BOOL:
            if stripped.lower() in ("true", "1"):
                return True
            if stripped.lower() in ("false", "0"):
                return False
        return text

    def _on_prompt_no(self) -> None:
        req = self._selected_prompt()
        if req is not None:
            self.controller.answer_prompt(req.prompt_id, False)
            self._prompt_attention = bool(self.controller.prompts)
            self._refresh_prompt()
            self.tab_status_changed.emit()

    def _on_prompt_stop(self) -> None:
        self.controller.stop(emergency=False)
        self._refresh_all()

    def _on_tree_current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        sid = self.steps_model.step_id_at(current)
        fixed = bool(current.data(STEP_FIXED_ROLE)) if current.isValid() else False
        self._selected_step_id = sid or None
        self._selected_fixed = fixed
        self.branch_tools.sync(current)
        branch = fixed and not self.branch_tools.isHidden()
        self.properties_panel.show_step(self._selected_step_id, fixed=fixed, branch=branch)
        self._update_buttons()
        self._update_empty_visibility()

    def _on_doc_changed(self) -> None:
        if self._shut_down:
            return
        self._sync_role_bindings()
        self.steps_model.set_document(self._editor.model)
        if (
            self._selected_step_id is not None
            and self._editor.find_step(self._selected_step_id) is not None
        ):
            self._select_step(self._selected_step_id)
        else:
            self.properties_panel.show_step(None)
        self._refresh_all()

    def _on_properties_changed(self) -> None:
        if self._shut_down:
            return
        self.steps_model.set_document(self._editor.model)
        if self._selected_step_id is not None:
            self._select_step(self._selected_step_id)
        self._refresh_all()

    # --- view refresh helpers -----------------------------------------------

    def _select_step(self, step_id: str, *, scroll: bool = True) -> None:
        index = self.steps_model.index_of_step(step_id, 0)
        if index.isValid():
            parent = index.parent()
            while parent.isValid():
                self.steps.expand(parent)
                parent = parent.parent()
            self.steps.selectionModel().setCurrentIndex(
                index, self.steps.selectionModel().SelectionFlag.ClearAndSelect
            )
            self.steps.setCurrentIndex(index)
            self._selected_step_id = step_id
            self._selected_fixed = bool(index.data(STEP_FIXED_ROLE))
            self.properties_panel.show_step(step_id, fixed=self._selected_fixed)
            if scroll and self.follow.isChecked():
                self.steps.scrollTo(index)
        self._update_buttons()

    def _select_first_step_if_none(self) -> None:
        if self._selected_step_id and self._editor.find_step(self._selected_step_id) is not None:
            self._select_step(self._selected_step_id)
            return
        for role in self._editor.model.program:
            # Scrolling a hidden tree to its first row forces layout of the whole model.
            self._select_step(role.id, scroll=self.steps.isVisible())
            return
        self._selected_step_id = None
        self.properties_panel.show_step(None)

    def _set_step_heading(self) -> None:
        suffix = " *" if self._editor.document.modified else ""
        self._steps_heading.set_caption(self._editor.model.name + suffix)

    def _refresh_all(self) -> None:
        if not self._steps_heading.isHidden():
            self._set_step_heading()
        self.branch_tools.sync(self.steps.currentIndex())
        self._sync_edit_mode()
        self._refresh_rules()
        self._refresh_run_ui()
        self._refresh_prompt()
        self._refresh_hold()
        self._refresh_binding_panel()
        self._refresh_vars_table()
        self._update_buttons()
        self._update_step_progress()
        self._update_empty_visibility()
        self._render_status()

    def _refresh_rules(self) -> None:
        t = self._ctx.t
        self.monitors.command_names = self._command_names
        self.monitors.command_ids = self._command_ids
        self.definitions.command_ids = self._command_ids
        self.definitions.refresh(self._editor)
        self.property_tabs.setTabText(3, t("programs.definitions.title"))
        self.property_tabs.setTabText(0, t("programs.props.title"))
        for index, panel, key in (
            (1, self.monitors, "programs.rules.monitors"),
            (2, self.guards, "programs.rules.guards"),
        ):
            panel.refresh(self._editor)
            title = t(key, total=len(panel.items))
            panel.rules.setAccessibleName(title)
            self.property_tabs.setTabText(index, title)
        self.property_tabs.setMinimumWidth(self.property_tabs.tabBar().sizeHint().width() + 4)

    def _sync_edit_mode(self) -> None:
        state = self.controller.state
        locked = state in (RunState.RUNNING, RunState.HOLD, RunState.STOPPING)
        if self._pending is not None or locked:
            self._editor.set_edit_mode(EditMode.LOCKED)
        elif state is RunState.PAUSED:
            self._editor.set_edit_mode(EditMode.PARAMS_ONLY)
        else:
            self._editor.set_edit_mode(EditMode.FREE)

    def _update_step_progress(self) -> None:
        loops: dict[str, tuple[int, int | None]] = {}
        for step in self._editor.model.all_steps():
            if isinstance(step, LoopStep):
                loops[step.id] = self.controller.loop_iterations(step.id)
        self.steps_model.set_run_progress(
            self.controller.current_step_id,
            self.controller.done_step_ids,
            loops,
            cleanup_active=self.controller.state is RunState.STOPPING,
        )

    def _refresh_run_ui(self) -> None:
        self._sync_edit_mode()
        self._update_buttons()
        t = self._ctx.t
        state = self.controller.state
        state_text = t(RUN_STATE_KEYS[state])
        if self._last_dry_result is not None and state in (RunState.IDLE, RunState.FINISHED):
            dry_outcome = {
                RunOutcome.COMPLETED: "programs.outcome.completed",
                RunOutcome.STOPPED: "programs.outcome.stopped",
                RunOutcome.FAILED: "programs.outcome.failed",
            }[self._last_dry_result.outcome]
            state_text = t(dry_outcome)
        if state is RunState.FINISHED and self.controller.done is not None:
            outcome_map = {
                RunOutcome.COMPLETED: "programs.outcome.completed",
                RunOutcome.STOPPED: "programs.outcome.stopped",
                RunOutcome.FAILED: "programs.outcome.failed",
            }
            state_text = t(outcome_map[self.controller.done.outcome])
        if state in (RunState.RUNNING, RunState.PAUSED, RunState.HOLD, RunState.STOPPING):
            elapsed = format_hms(self.controller.elapsed_ns / 1_000_000_000)
            state_text = f"{state_text} - {t('programs.time.elapsed', value=elapsed)}"
            remaining = self.controller.remaining_ns
            if remaining is not None:
                rem_s = format_hms(remaining / 1_000_000_000)
                state_text += f" - {t('programs.time.remaining', value=rem_s)}"
        self._state.setText(state_text)
        run = self.buttons["run"]
        label = self._expected_run_label()
        hint = label if self._editor.model.program else t("programs.no_steps_reason")
        if run.text() != label or run.toolTip() != hint:
            self._retranslate_run_bar(t)
        self.run_banner.setVisible(state is RunState.RUNNING)
        self._sync_banners_visibility()

    def _expected_run_label(self) -> str:
        return (
            self._ctx.t("programs.resume")
            if self.controller.state is RunState.PAUSED
            else self._ctx.t("programs.run")
        )

    def _update_buttons(self) -> None:
        if (
            self._shut_down
            or not shiboken6.isValid(self.undo_button)
            or not shiboken6.isValid(self.history.stack)
        ):
            return
        self.steps_model.emit_error_flags_changed()
        state = self.controller.state
        has_steps = bool(self._editor.model.program)
        run_b = self.buttons["run"]
        run_b.setEnabled(
            not self._closing and (state is RunState.PAUSED or (not self.active and has_steps))
        )
        self.dry_run.setEnabled(not self.active)
        self.buttons["pause"].setEnabled(state is RunState.RUNNING)
        self.buttons["step"].setEnabled(state is RunState.PAUSED)
        self.buttons["stop"].setEnabled(
            self._pending is not None or state in (RunState.RUNNING, RunState.PAUSED, RunState.HOLD)
        )
        self.abandon_button.setEnabled(state is RunState.STOPPING)
        self.emergency_button.setEnabled(
            self._pending is not None
            or state in (RunState.RUNNING, RunState.PAUSED, RunState.HOLD, RunState.STOPPING)
        )
        free = self._editor.can_edit_structure()
        has_sel = self._selected_step_id is not None and not self._selected_fixed
        self.monitors.sync()
        self.guards.sync()
        self.definitions.sync()
        self.add_step.setEnabled(free)
        self.branch_tools.setEnabled(free and not self._closing)
        self.empty_add.setEnabled(free)
        self.remove_step.setEnabled(free and has_sel)
        self.move_up.setEnabled(free and has_sel)
        self.move_down.setEnabled(free and has_sel)
        self.undo_button.setEnabled(self._editor.can_undo())
        self.redo_button.setEnabled(self._editor.can_redo())
        self.new_button.setEnabled(free and not self.active and not self._closing)
        self.open_button.setEnabled(not self.active)
        self.save_button.setEnabled(free)
        self.save_as_button.setEnabled(free)

    def _sync_banners_visibility(self) -> None:
        show = any(
            not w.isHidden()
            for w in (
                self.run_banner,
                self.prompt,
                self.hold_panel,
                self.cleanup_panel,
                self.problem_banner,
            )
        )
        self.banners_scroll.setVisible(show)

    def _update_empty_visibility(self) -> None:
        empty = not self._editor.model.program
        self._empty.setVisible(empty)
        self.empty_add.setVisible(empty)
        if self.follow.isChecked() and self.controller.current_step_id:
            idx = self.steps_model.index_of_step(self.controller.current_step_id)
            if idx.isValid():
                self.steps.scrollTo(idx)

    def _refresh_prompt(self) -> None:
        prompts = self.controller.prompts
        if not prompts:
            self.prompt.setVisible(False)
            self.prompt_selector.clear()
            self.prompt_text.setText("")
            self.prompt_meta.setText("")
            self.prompt_input.clear()
            self.prompt_selector.setVisible(False)
            self.prompt_input.setVisible(False)
            self.prompt_no.setVisible(False)
            self._sync_banners_visibility()
            return
        ids = {r.prompt_id for r in prompts}
        if self._selected_prompt_id not in ids:
            self._selected_prompt_id = prompts[0].prompt_id
        self.prompt_selector.blockSignals(True)
        current_idx = 0
        existing = [self.prompt_selector.itemData(i) for i in range(self.prompt_selector.count())]
        wanted = [r.prompt_id for r in prompts]
        if existing != wanted:
            self.prompt_selector.clear()
            t = self._ctx.t
            for req in prompts:
                self.prompt_selector.addItem(
                    t("programs.prompt.context", step=req.step_id), req.prompt_id
                )
        for i, r in enumerate(prompts):
            if r.prompt_id == self._selected_prompt_id:
                current_idx = i
                break
        self.prompt_selector.setCurrentIndex(current_idx)
        self.prompt_selector.blockSignals(False)
        self.prompt_selector.setVisible(len(prompts) > 1)

        req = self._selected_prompt()
        assert req is not None
        t = self._ctx.t
        self.prompt_text.setText(req.message)
        meta = t("programs.prompt.context", step=req.step_id)
        if req.timeout_ms is not None:
            meta += " - " + t(
                "programs.prompt.timeout_left", seconds=format(req.timeout_ms / 1000, "g")
            )
        self.prompt_meta.setText(meta)
        self.prompt_input.setVisible(req.mode is PromptMode.INPUT)
        self.prompt_no.setVisible(req.mode is PromptMode.CONFIRM)
        self.prompt.setVisible(True)
        self._sync_banners_visibility()

    def _refresh_hold(self) -> None:
        if self.controller.state is not RunState.HOLD:
            self.hold_panel.setVisible(False)
            self._sync_banners_visibility()
            return
        err = self.controller.last_error
        reason = (
            self._ctx.issue_text(err) if err is not None else self._ctx.t("programs.state.hold")
        )
        held_role = getattr(self.controller, "held_role_id", "") or ""
        role = (
            held_role
            or next(iter(self.controller.in_flight), "")
            or (self._editor.model.roles[0].id if self._editor.model.roles else "")
        )
        step_label = getattr(self.controller, "held_step_id", "") or self.controller.current_step_id
        self.hold_panel.set_rebind_choices(self._choices())
        rem_s: float | None = None
        policy = self._editor.model.fault_policy
        if (
            policy.on_hold_timeout is FaultAction.STOP
            and policy.hold_timeout_ms > 0
            and self._hold_since_ns is not None
        ):
            elapsed_s = (self._clock.monotonic_ns() - self._hold_since_ns) / 1_000_000_000
            rem_s = max(0.0, policy.hold_timeout_ms / 1000.0 - elapsed_s)
        self.hold_panel.update_hold(role, step_label, reason, rem_s)
        self._sync_banners_visibility()

    def _refresh_binding_panel(self) -> None:
        role_states = {r.id: self.controller.role_state(r.id) for r in self._editor.model.roles}
        locked = self.active
        self.binding_panel.set_state(
            self._editor.model,
            self._bindings,
            self._choices(),
            role_states,
            locked=locked,
        )

    def _refresh_binding_states(self) -> None:
        role_states = {r.id: self.controller.role_state(r.id) for r in self._editor.model.roles}
        self.binding_panel.update_states(role_states, self.active)

    def _refresh_vars_table(self) -> None:
        live: Mapping[str, Value] = (
            self.controller.variables if self.controller.state is not RunState.IDLE else {}
        )
        names = [v.id for v in self._editor.model.variables]
        for extra in sorted(live.keys() - set(names)):
            names.append(extra)
        self._vars_title.setVisible(bool(names))
        self.variables.setVisible(bool(names))
        by_id = {v.id: v for v in self._editor.model.variables}
        self.vars_model.removeRows(0, self.vars_model.rowCount())
        stamp = format_hms(self._clock.monotonic_ns() / 1_000_000_000) if live else ""
        for name in names:
            var = by_id.get(name)
            unit = var.unit if var is not None else ""
            raw_value = live.get(name, var.initial if var is not None else None)
            value_text = "" if raw_value is None else str(raw_value)
            row = [
                QStandardItem(name),
                QStandardItem(value_text),
                QStandardItem(unit),
                QStandardItem(stamp),
            ]
            for item in row:
                item.setEditable(False)
            self.vars_model.appendRow(row)

    def _restore_settings(self) -> None:
        self.follow.blockSignals(True)
        self.follow.setChecked(self._ctx.settings.get(PROGRAM_FOLLOW))
        self.follow.blockSignals(False)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        self.splitter.reset_requested.connect(self._reset_split)

    def _reset_split(self) -> None:
        self._ctx.settings.reset(PROGRAM_SPLIT)
        self._apply_split()

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        sizes = self.splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        pct = max(15, min(85, int(round(sizes[0] * 100 / total))))
        self._ctx.settings.set(PROGRAM_SPLIT, pct)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self, self._apply_split)

    def _apply_split(self) -> None:
        # Wait until both pages have their final size hints before restoring the ratio.
        self.splitter.set_percent(self._ctx.settings.get(PROGRAM_SPLIT))

    def _t(self) -> TFunc:
        return self._ctx.t

    # --- retranslation ------------------------------------------------------

    def retranslate(self) -> None:
        t = self._ctx.t
        self._retranslate_run_bar(t)
        self._retranslate_prompt(t)
        self._retranslate_tools(t)
        self.properties_panel.retranslate(t)
        self.monitors.retranslate()
        self.guards.retranslate()
        self.definitions.retranslate()
        self.binding_panel.retranslate(t)
        self.hold_panel.retranslate(t)
        self.cleanup_panel.retranslate(t)
        self._run_banner_title.setText(t("programs.banner.running_title"))
        self._run_banner_hint.setText(t("programs.banner.running_hint"))
        self._retranslate_problem_close()
        self._render_problem()
        self.steps_model.set_translator(
            t,
            self._editor.model.fault_policy.on_step_error.value,
            [t(f"programs.column.{c}") for c in STEP_COLUMNS],
            can_edit_error=self._can_edit_step_error,
            on_edit_error=self._on_model_edit_error,
        )
        self.vars_model.setHorizontalHeaderLabels(
            [t(f"programs.variable.{c}") for c in VARIABLE_COLUMNS]
        )
        self._vars_title.setText(t("programs.variables"))
        self._refresh_all()

    def _can_edit_step_error(self, step_id: str) -> bool:
        return self._editor.can_edit_structure() and self.steps_model.has_program_step(step_id)

    def _on_model_edit_error(self, step_id: str, policy: OnError) -> bool:
        ok = self._editor.set_on_error(step_id, policy)
        if ok:
            self._refresh_all()
        return ok

    def _retranslate_problem_close(self) -> None:
        t = self._ctx.t
        self.problem_dismiss.setToolTip(t("programs.problem.close"))
        self.problem_dismiss.setAccessibleName(t("programs.problem.close"))
        self.problem_dismiss.setText(t("programs.problem.close"))

    def _retranslate_run_bar(self, t: TFunc) -> None:
        icons = self._ctx.icons
        for name, icon in RUN_BUTTONS:
            button = self.buttons[name]
            label = (
                t("programs.resume")
                if name == "run" and self.controller.state is RunState.PAUSED
                else t(f"programs.{name}")
            )
            button.setText(label)
            button.setIcon(icons.icon(icon))
            button.setToolTip(
                t("programs.no_steps_reason") if not self._editor.model.program else label
            )
            button.setAccessibleName(label)
        self.emergency_button.setText(t("programs.emergency"))
        self.emergency_button.setIcon(icons.icon("stop"))
        self.emergency_button.setToolTip(t("programs.emergency"))
        self.emergency_button.setAccessibleName(t("programs.emergency"))
        self.abandon_button.setText(t("programs.cleanup.abandon"))
        self.abandon_button.setIcon(icons.icon("stop"))
        self.abandon_button.setToolTip(t("programs.cleanup.abandon"))
        self.abandon_button.setAccessibleName(t("programs.cleanup.abandon"))
        self.dry_run.setText(t("programs.dry_run"))
        self.dry_run.setToolTip(t("programs.dry_run"))
        self.dry_run.setAccessibleName(t("programs.dry_run"))
        self.follow.setText(t("programs.follow"))
        self.follow.setToolTip(t("programs.follow"))
        self.follow.setAccessibleName(t("programs.follow"))

    def _retranslate_prompt(self, t: TFunc) -> None:
        self._prompt_title.setText(t("programs.prompt.title"))
        self.prompt_continue.setText(t("programs.prompt.continue"))
        self.prompt_stop.setText(t("programs.prompt.stop"))
        self.prompt_no.setText(t("programs.prompt.no"))
        for b in (self.prompt_continue, self.prompt_stop, self.prompt_no):
            b.setAccessibleName(b.text())
            b.setToolTip(b.text())
        self.prompt_input.setPlaceholderText(t("programs.prompt.input_label"))
        self.prompt_input.setAccessibleName(t("programs.prompt.input_label"))
        self.prompt_input.setToolTip(t("programs.prompt.input_label"))
        self.prompt_selector.setToolTip(
            t("programs.prompt.multiple", count=len(self.controller.prompts))
        )
        self.prompt_selector.setAccessibleName(t("programs.prompt.title"))

    def _retranslate_tools(self, t: TFunc) -> None:
        icons = self._ctx.icons
        specs = (
            (self.add_step, "add-step", t("programs.add_step")),
            (self.remove_step, "delete", t("programs.remove_step")),
            (self.move_up, "move-up", t("programs.move_up")),
            (self.move_down, "move-down", t("programs.move_down")),
            (self.undo_button, "undo", t("programs.undo_action")),
            (self.redo_button, "redo", t("programs.redo_action")),
            (self.new_button, "session-new", t("program_builder.new")),
            (self.open_button, "open", t("programs.open_file")),
            (self.save_button, "save", t("programs.save_file")),
            (self.save_as_button, "save-as", t("programs.save_as")),
            (self.library_programs_button, "import-protocol", t("library.programs_button")),
        )
        for button, icon_name, label in specs:
            button.setText(label)
            button.setIcon(icons.icon(icon_name))
            button.setToolTip(label)
            button.setAccessibleName(label)
        self.add_step.setToolTip(t("program_builder.root_hint"))
        self.branch_tools.retranslate()
        for kind, action in self.add_kind_actions.items():
            action.setText(t(KIND_KEYS[kind]))
        self.steps.setAccessibleName(t("programs.steps"))
        self._empty.setText(t("programs.empty"))
        self.empty_add.setText(t("programs.add_step"))
        self.empty_add.setAccessibleName(t("programs.add_step"))
        self.variables.setAccessibleName(t("programs.variables"))
