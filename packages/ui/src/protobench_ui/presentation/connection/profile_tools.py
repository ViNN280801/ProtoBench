"""Shared profile file actions and the reconnect policy editor."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import cast
from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import QEventLoop, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QFileDialog, QGridLayout, QLabel, QSpinBox, QWidget

from protobench_ui.application.connection_profiles import MAX_DELAY, Retry, ImportIssue
from protobench_ui.application.devices.aliases import AliasBook, AliasRecord, AliasRegistry
from protobench_ui.application.edits import Edit
from protobench_ui.presentation import messages
from protobench_ui.presentation.context import UiContext


def file_task[T](job: Callable[[], T]) -> T:
    """Keep paints, discovery and channel pumps live while serializing modal file actions."""
    future: Future[T] = Future()

    def run() -> None:
        try:
            future.set_result(job())
        except BaseException as exc:
            future.set_exception(exc)

    loop = QEventLoop()
    timer = QTimer()

    def poll() -> None:
        if future.done():
            loop.quit()

    timer.timeout.connect(poll)
    QThreadPool.globalInstance().start(run)
    timer.start(5)
    loop.exec(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
    timer.stop()
    return future.result()


def choose_json(parent: QWidget, ctx: UiContext, title: str, save: bool = False) -> Path | None:
    picker = QFileDialog.getSaveFileName if save else QFileDialog.getOpenFileName
    filters = ctx.t("connection_profiles.save_filter" if save else "connection_profiles.filter")
    path, _ = picker(parent, ctx.t(title), "", filters)
    if not path:
        return None
    return Path(path)


def import_error(ctx: UiContext, error: ImportIssue) -> str:
    if error.writer:
        return ctx.t(
            "connection_profiles.future", version=error.writer, path=error.path, line=error.line
        )
    return ctx.t("connection_profiles.position", path=error.path, line=error.line)


def extension_paths(text: str, prefix: str = "$") -> list[str]:
    if not text:
        return []
    return [f"{prefix}.{key}" for key in cast(dict[str, object], json.loads(text))]


def import_names(
    parent: QWidget,
    ctx: UiContext,
    book: AliasBook,
    registry: AliasRegistry,
    push: Callable[[Edit], None] | None,
) -> None:
    t = ctx.t

    def replace_name(old: AliasRecord, new: AliasRecord) -> bool:
        return (
            messages.ask(
                parent,
                t("connection_profiles.import_names"),
                t(
                    "connection_profiles.conflict",
                    device=old.key.value,
                    old=old.alias,
                    new=new.alias,
                ),
                [
                    (t("connection_profiles.keep"), "reject"),
                    (t("connection_profiles.replace"), "accept"),
                ],
            )
            == 1
        )

    command = book.import_command(registry, replace_name)
    if command is not None:
        if push is None:
            command.redo()
        else:
            push(command)


class RetryEditor(QWidget):
    changed = Signal()

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.enabled = QCheckBox(self)
        self.enabled.setObjectName("auto_retry")
        self.initial = QSpinBox(self)
        self.maximum = QSpinBox(self)
        self.initial_label = QLabel(self)
        self.maximum_label = QLabel(self)
        self._form = QGridLayout(self)
        self._form.setContentsMargins(0, 0, 0, 0)
        self._form.addWidget(self.enabled, 0, 0, 1, 2)
        for label, editor in (
            (self.initial_label, self.initial),
            (self.maximum_label, self.maximum),
        ):
            editor.setRange(1, MAX_DELAY)
            label.setBuddy(editor)
        self.set_workspace(False)
        self.initial.valueChanged.connect(self.maximum.setMinimum)
        self.load(Retry())
        self.enabled.toggled.connect(self._toggle)
        self.initial.valueChanged.connect(lambda: self.changed.emit())
        self.maximum.valueChanged.connect(lambda: self.changed.emit())
        self.retranslate()

    def set_workspace(self, wide: bool) -> None:
        self.initial_label.setWordWrap(wide)
        self.maximum_label.setWordWrap(wide)
        grid = self._form
        grid.addWidget(self.initial_label, 1, 0)
        grid.addWidget(self.initial, 2, 0)
        grid.addWidget(self.maximum_label, 1 if wide else 3, 1 if wide else 0)
        grid.addWidget(self.maximum, 2 if wide else 4, 1 if wide else 0)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, int(wide))

    def _toggle(self) -> None:
        self._reveal()
        self.changed.emit()

    def _reveal(self) -> None:
        for widget in (self.initial, self.maximum, self.initial_label, self.maximum_label):
            widget.setVisible(self.enabled.isChecked())

    def load(self, value: Retry) -> None:
        self.blockSignals(True)
        self.initial.setValue(value.initial_ms)
        self.maximum.setValue(value.maximum_ms)
        self.enabled.setChecked(value.enabled)
        self._reveal()
        self.blockSignals(False)

    def value(self) -> Retry:
        return Retry(self.enabled.isChecked(), self.initial.value(), self.maximum.value())

    def retranslate(self) -> None:
        t = self.ctx.t
        self.enabled.setText(t("connection.network.auto_reconnect"))
        self.initial_label.setText(t("connection_profiles.initial"))
        self.maximum_label.setText(t("connection_profiles.maximum"))
        for editor in (self.enabled, self.initial, self.maximum):
            editor.setToolTip(t("connection_profiles.delays"))
