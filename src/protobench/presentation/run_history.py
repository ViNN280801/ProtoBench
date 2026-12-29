"""Modeless run history. Disk workers never access Qt objects."""

from __future__ import annotations

import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING

from PySide6.QtCore import QDateTime, Qt, QTimer, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from protobench.application.run_journal_recovery import (
    RecoveryReport,
    RecoveryScanner,
    RunSummary,
    export_run,
)
from protobench.application.settings.app_keys import HISTORY_SPLIT
from protobench.domain.program.journal import RunStatusClass, resolve_run_dir
from protobench.domain.validation import Issue, issue
from protobench.presentation.panel_splitter import WorkspaceColumns

if TYPE_CHECKING:
    from protobench.application.run_recording import RunCoordinator
    from protobench.presentation.context import UiContext


def _scan(runs: RunCoordinator, initial: frozenset[str]) -> RecoveryReport:
    return RecoveryScanner(runs.data_root).scan(exclude_ids=lambda: initial | runs.active_ids)


def _export(runs: RunCoordinator, run: RunSummary, parent: Path) -> Issue:
    if run.run_id in runs.active_ids:
        return issue("run_history.unavailable")
    root = runs.data_root
    source = resolve_run_dir(root, run.run_id)
    if (
        source != run.folder
        or source.is_symlink()
        or source.is_junction()
        or not parent.is_dir()
        or parent.resolve().is_relative_to(root.resolve())
    ):
        return issue("run_history.export_failed")
    try:
        bundle = export_run(run, data_root=root, dest_dir=parent / run.run_id, new_dest_only=True)
    except FileExistsError:
        return issue("run_history.exists")
    if bundle.issues or bundle.dropped_samples or bundle.samples_from_journal:
        return issue("run_history.partial", folder=str(bundle.folder))
    return issue("run_history.saved", folder=str(bundle.folder))


def _work(
    results: SimpleQueue[RecoveryReport | Issue],
    operation: Callable[[], RecoveryReport | Issue],
    failure: Issue,
) -> None:
    try:
        results.put(operation())
    except Exception:
        results.put(failure)


class RunHistory(QDialog):
    """Offer interrupted runs after startup. Completed runs are also available on request."""

    interrupted_found = Signal()

    def __init__(
        self,
        ctx: UiContext,
        runs: RunCoordinator,
        notify: Callable[[Issue], None],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._runs = runs
        self._notify = notify
        self._entries: list[RunSummary] = []
        self._notice: Issue | None = None
        self._results: SimpleQueue[RecoveryReport | Issue] = SimpleQueue()
        self._table: QTableWidget | None = None
        self._summary: QLabel | None = None
        self._closed = False
        self._auto_show = False
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._deliver)

        layout = QVBoxLayout(self)
        self._prompt = QLabel(self)
        layout.addWidget(self._prompt)
        self.selector = QComboBox(self)
        self.selector.setMinimumContentsLength(48)
        self.selector.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._prompt.setBuddy(self.selector)
        layout.addWidget(self.selector)
        self._details = QLabel(self)
        self.status = QLabel(self)
        for label in (self._details, self.status):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(label)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.refresh_button = QPushButton(self)
        self.export_button = QPushButton(self)
        self._close = QPushButton(self)
        buttons.addWidget(self.refresh_button)
        buttons.addStretch()
        buttons.addWidget(self.export_button)
        buttons.addWidget(self._close)
        self.selector.currentIndexChanged.connect(self._update_selection)
        self.refresh_button.clicked.connect(self._refresh)
        self.export_button.clicked.connect(self._choose_destination)
        self._close.clicked.connect(self.close)
        self.retranslate()

    @property
    def busy(self) -> bool:
        return self._poll.isActive()

    def prepare_workspace(self) -> None:
        """Share selection and export state with the modeless log viewer."""
        layout = self.layout()
        assert isinstance(layout, QVBoxLayout)
        layout.setContentsMargins(0, 0, 0, 0)
        self.selector.hide()
        self._close.hide()
        self.export_button.hide()
        content = WorkspaceColumns(self, self._ctx, HISTORY_SPLIT, (27, 17))
        content.setObjectName("history_splitter")
        listing = QFrame(self)
        listing.setProperty("role", "card")
        box = QVBoxLayout(listing)
        actions = QHBoxLayout()
        self._prompt.setProperty("role", "heading")
        actions.addWidget(self._prompt)
        actions.addStretch()
        actions.addWidget(self.refresh_button)
        box.addLayout(actions)
        self._table = table = QTableWidget(0, 4, listing)
        table.setObjectName("history_records")
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.verticalHeader().hide()
        table.setShowGrid(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.currentCellChanged.connect(self._selected)
        self._prompt.setBuddy(table)
        box.addWidget(table, 1)
        box.addWidget(self.status)
        content.addWidget(listing)
        details = QFrame(self)
        details.setProperty("role", "card")
        info = QVBoxLayout(details)
        self._summary = QLabel(details)
        self._summary.setTextFormat(Qt.TextFormat.PlainText)
        self._summary.setProperty("role", "heading")
        self._summary.setWordWrap(True)
        info.addWidget(self._summary)
        info.addWidget(self._details)
        info.addStretch()
        content.addWidget(details)
        layout.insertWidget(0, content, 1)
        self.retranslate()

    def _selected(self, row: int, _col: int, _old_row: int, _old_col: int) -> None:
        if row >= 0 and not self.busy:
            self.selector.setCurrentIndex(row)

    def _fill_table(self) -> None:
        if self._table is None:
            return
        table = self._table
        t = self._ctx.t
        with QSignalBlocker(table):
            table.setAccessibleName(self._prompt.text())
            table.setHorizontalHeaderLabels(
                [t(f"desktop.{name}") for name in ("run", "started", "records", "state")]
            )
            table.setRowCount(len(self._entries))
            for row, run in enumerate(self._entries):
                date = QDateTime.fromMSecsSinceEpoch(run.started_wall_ns // 1_000_000)
                state = t(
                    "run_history.interrupted"
                    if run.status is RunStatusClass.INTERRUPTED
                    else "run_history.completed"
                )
                for column, value in enumerate(
                    (
                        run.run_id,
                        date.toString(Qt.DateFormat.ISODate),
                        str(run.records_count),
                        state,
                    )
                ):
                    table.setItem(row, column, QTableWidgetItem(value))
            table.selectRow(self.selector.currentIndex())

    def reject(self) -> None:
        if self.isWindow():
            super().reject()

    def scan_on_startup(self) -> None:
        self._auto_show = True
        self._refresh()

    def show_logs(self) -> None:
        if self._closed:
            return
        self._auto_show = False
        if self.isWindow():
            self.show()
            self.raise_()
            self.activateWindow()
        else:
            self._close.hide()
        self._refresh()

    def shutdown(self) -> None:
        self._closed = True
        self._poll.stop()
        self.hide()

    def retranslate(self) -> None:
        t = self._ctx.t
        self.setWindowTitle(t("run_history.title"))
        self._prompt.setText(t("run_history.select"))
        self.selector.setAccessibleName(self._prompt.text())
        self.refresh_button.setText(t("run_history.refresh"))
        self.export_button.setText(t("run_history.export"))
        self._close.setText(t("common.close"))
        self._populate(self.selector.currentIndex())

    def _populate(self, index: int) -> None:
        t = self._ctx.t
        self.selector.blockSignals(True)
        self.selector.clear()
        for run in self._entries:
            caption = (
                t("run_history.interrupted")
                if run.status is RunStatusClass.INTERRUPTED
                else t("run_history.completed")
            )
            self.selector.addItem(f"{caption} - {run.run_id}")
        self.selector.setCurrentIndex(max(index, 0))
        self.selector.blockSignals(False)
        self._fill_table()
        self._update_selection()

    def _update_selection(self) -> None:
        index = self.selector.currentIndex()
        self.selector.setEnabled(not self.busy and index >= 0)
        self.refresh_button.setEnabled(not self.busy)
        self.export_button.setEnabled(not self.busy and index >= 0)
        self.selector.setToolTip(self.selector.currentText())
        self._details.clear()
        if self._table is not None and self._summary is not None:
            self._table.setEnabled(not self.busy)
            self._summary.setText(self.selector.currentText() or self._ctx.t("run_history.empty"))
        if index >= 0:
            run = self._entries[index]
            started = QDateTime.fromMSecsSinceEpoch(run.started_wall_ns // 1_000_000)
            self._details.setText(
                self._ctx.t(
                    "run_history.details",
                    started=started.toString(Qt.DateFormat.ISODate),
                    count=run.records_count,
                )
            )
        self.status.setText(self._ctx.issue_text(self._notice) if self._notice else "")
        # Qt can shrink wrapped labels to one line at the dialog's minimum size.
        width = self.selector.minimumSizeHint().width()
        for label in (self._details, self.status):
            label.setMinimumHeight(max(0, label.heightForWidth(width)))

    def _submit(
        self,
        operation: Callable[[], RecoveryReport | Issue],
        progress: Issue,
        failure: Issue,
    ) -> None:
        self._notice = progress
        self._poll.start(25)
        self._update_selection()
        try:
            threading.Thread(
                target=_work, args=(self._results, operation, failure), daemon=True
            ).start()
        except RuntimeError:
            self._results.put(failure)

    def _refresh(self) -> None:
        if not self.busy and not self._closed:
            self._submit(
                partial(_scan, self._runs, self._runs.active_ids),
                issue("run_history.scanning"),
                issue("run_history.scan_failed"),
            )

    def _choose_destination(self) -> None:
        index = self.selector.currentIndex()
        if self.busy or self._closed or index < 0:
            return
        run = self._entries[index]
        if run.run_id in self._runs.active_ids:
            self._notice = issue("run_history.unavailable")
            self._update_selection()
            return
        folder = QFileDialog.getExistingDirectory(self, self._ctx.t("run_history.open_folder"))
        if folder and not self._closed:
            self._submit(
                partial(_export, self._runs, run, Path(folder)),
                issue("run_history.exporting"),
                issue("run_history.export_failed"),
            )

    def _deliver(self) -> None:
        try:
            result = self._results.get_nowait()
        except Empty:
            return
        self._poll.stop()
        if isinstance(result, RecoveryReport):
            self._display_report(result)
        else:
            self._notice = result
            self._update_selection()
            if not self.isVisible():
                self._notify(result)
        self._auto_show = False

    def _display_report(self, report: RecoveryReport) -> None:
        active = self._runs.active_ids
        inactive = [r for r in reversed(report.runs) if r.run_id not in active]
        interrupted = [r for r in inactive if r.status is RunStatusClass.INTERRUPTED]
        self._entries = interrupted + [r for r in inactive if r.status is RunStatusClass.CLEAN]
        self._notice = None
        if report.issues or len(inactive) != len(self._entries):
            self._notice = issue("run_history.skipped")
            if not self.isVisible():
                self._notify(self._notice)
        elif interrupted:
            self._notice = issue("run_history.found", count=len(interrupted))
        elif not self._entries:
            self._notice = issue("run_history.empty")
        self._populate(0)
        if interrupted and self._auto_show:
            if self.isWindow():
                self.show()
            else:
                self.interrupted_found.emit()
