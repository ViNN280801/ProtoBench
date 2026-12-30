"""The "Devices" window (Session menu, UX108): every alias of this PC.

Type, alias, the key it was made with, the system name at naming time and the last-seen
time; an alias can be renamed in place or forgotten. Renames go through the alias book,
like the in-place rename of the connection panel.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.devices.aliases import AliasBook, AliasError, AliasRecord
from protobench_ui.application.edits import Edit
from protobench_ui.application.connection_profiles import ImportIssue, ProfileConflict
from protobench_core.validation import Issue, issue
from protobench_ui.presentation.connection.profile_tools import import_error, extension_paths
from protobench_ui.presentation.connection.device_text import seen_text
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.connection.profile_tools import choose_json, import_names, file_task

_COLUMNS = ("kind", "alias", "identified_by", "system_name", "last_seen")


class DevicesWindow(QDialog):
    """Lists and edits the alias registry."""

    status_requested = Signal(object)

    def __init__(
        self,
        ctx: UiContext,
        book: AliasBook | None,
        parent: QWidget | None = None,
        clock: Callable[[], float] = time.time,
        push: Callable[[Edit], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._book = book
        self._push = push
        self._clock = clock
        self._records: tuple[AliasRecord, ...] = ()
        self._filling = False
        self.setObjectName("devices_window")
        self.table = QTableWidget(0, len(_COLUMNS), self)
        self.table.setObjectName("devices_table")
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.empty = QLabel(self)
        self.empty.setProperty("role", "muted")
        self.empty.setWordWrap(True)
        self._notice: Issue | ImportIssue | None = None
        self._paths: list[str] = []
        self.error = QLabel(self)
        self.error.setProperty("role", "danger")
        self.error.hide()
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.import_button = QPushButton(self)
        self.export_button = QPushButton(self)
        self.import_button.clicked.connect(self._import)
        self.export_button.clicked.connect(self._export)
        self.forget_button = QPushButton(self)
        self.forget_button.setObjectName("devices_forget")
        self.close_button = QPushButton(self)
        buttons = QHBoxLayout()
        buttons.addWidget(self.forget_button)
        buttons.addWidget(self.import_button)
        buttons.addWidget(self.export_button)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.empty)
        layout.addWidget(self.error)
        layout.addLayout(buttons)
        self.forget_button.clicked.connect(self.forget_selected)
        self.close_button.clicked.connect(self.accept)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        if book is not None:
            unsubscribe = book.subscribe(self.fill)

            def drop(_code: int) -> None:
                unsubscribe()

            self.finished.connect(drop)
            self.destroyed.connect(unsubscribe)
        unsubscribe_language = ctx.translator.subscribe(lambda lang: self.retranslate())
        self.finished.connect(unsubscribe_language)
        self.destroyed.connect(unsubscribe_language)
        self.retranslate()

    def retranslate(self) -> None:
        """Texts in the current language."""
        t = self._ctx.t
        self.setWindowTitle(t("devices.window.title"))
        self.table.setHorizontalHeaderLabels([t(f"devices.window.column.{c}") for c in _COLUMNS])
        self.table.setAccessibleName(t("devices.window.title"))
        self.empty.setText(t("devices.window.empty"))
        self.import_button.setText(t("connection_profiles.import_names"))
        self.export_button.setText(t("connection_profiles.export_names"))
        self.forget_button.setText(t("connection.forget"))
        self.close_button.setText(t("common.close"))
        self._tell(self._notice, self._paths)
        self.fill()

    def _tell(self, problem: Issue | ImportIssue | None, paths: list[str] | None = None) -> None:
        self._notice = problem
        self._paths = paths or []
        text = ""
        if isinstance(problem, ImportIssue):
            text = import_error(self._ctx, problem)
        elif problem:
            text = self._ctx.issue_text(problem)
        if paths:
            text += " " + self._ctx.t("connection_profiles.extra", paths=", ".join(paths)[:220])
        self.error.setText(text.strip())
        self.error.setToolTip("\n".join(self._paths))
        self.error.setVisible(bool(text))

    def fill(self) -> None:
        """Rows from the registry."""
        t = self._ctx.t
        self._records = self._book.registry.records() if self._book is not None else ()
        self._filling = True
        self.table.setRowCount(len(self._records))
        for row, record in enumerate(self._records):
            texts = (
                t(f"connection.kind.{record.kind.value}"),
                record.alias,
                t(f"device.tier.{record.key.tier}", value=record.key.value),
                record.fingerprint.system_name,
                seen_text(self._ctx, record.last_seen),
            )
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                if column != 1:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, column, item)
        self._filling = False
        self.empty.setVisible(not self._records)
        if not self.isVisible() or self.table.rowCount() == 1:
            header = self.table.horizontalHeader()
            limit = self.table.fontMetrics().averageCharWidth() * 33
            for i in range(self.table.columnCount()):
                minimum = header.sectionSizeHint(i)
                desired = max(
                    minimum,
                    min(
                        limit,
                        self.table.sizeHintForColumn(i)
                        + self.table.fontMetrics().averageCharWidth(),
                    ),
                )
                self.table.setColumnWidth(i, desired)
        self._sync_buttons()

    def forget_selected(self) -> None:
        """Forget the selected alias."""
        row = self.table.currentRow()
        if self._book is not None and 0 <= row < len(self._records):
            record = self._records[row]
            try:
                if self._push is None:
                    self._book.forget(record.kind, record.key)
                else:
                    command = self._book.forget_command(record.kind, record.key)
                    if command is not None:
                        command.validate(True)
                        self._push(command)
            except AliasError as exc:
                self._tell(issue(exc.message_id))
                return
            self._save()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or self._book is None or item.column() != 1:
            return
        record = self._records[item.row()]
        try:
            if self._push is None:
                self._book.rename(
                    record.kind, record.key, item.text(), record.fingerprint, int(self._clock())
                )
            else:
                command = self._book.rename_command(
                    record.kind, record.key, item.text(), record.fingerprint, int(self._clock())
                )
                if command is not None:
                    command.validate(True)
                    self._push(command)
        except AliasError as exc:
            self._tell(issue(exc.message_id))
            self.fill()
            return
        self._save()

    def _save(self) -> None:
        found = self._ctx.settings.sync()
        self._tell(found)
        if found:
            self.status_requested.emit(found)

    def _import(self) -> None:
        if not self._book:
            return
        path = choose_json(self, self._ctx, "connection_profiles.import_names")
        if not path:
            return
        try:
            registry, migrated = file_task(lambda: self._ctx.connection_files.read_aliases(path))
            import_names(self, self._ctx, self._book, registry, self._push)
            self._save()
            paths = extension_paths(registry.extras)
            for i, record in enumerate(registry.records()):
                paths.extend(extension_paths(record.extras, f"$.aliases[{i}]"))
            if (paths or migrated) and self.error.isHidden():
                self._tell(issue("connection_profiles.migrated_names") if migrated else None, paths)
        except ImportIssue as problem:
            self._tell(problem)
        except AliasError as exc:
            self._tell(issue(exc.message_id))
        except (OSError, ValueError):
            self._tell(issue("connection_profiles.invalid"))

    def _export(self) -> None:
        if self._book and (
            path := choose_json(self, self._ctx, "connection_profiles.export_names", True)
        ):
            registry = self._book.registry
            try:
                file_task(lambda: self._ctx.connection_files.export_aliases(path, registry))
                self._tell(None)
            except ProfileConflict:
                self._tell(issue("connection_profiles.write_conflict"))
            except (OSError, ValueError):
                self._tell(issue("connection_profiles.failed"))

    def _sync_buttons(self) -> None:
        self.import_button.setEnabled(self._book is not None)
        self.export_button.setEnabled(bool(self._records))
        self.forget_button.setEnabled(self.table.currentRow() >= 0 and bool(self._records))
