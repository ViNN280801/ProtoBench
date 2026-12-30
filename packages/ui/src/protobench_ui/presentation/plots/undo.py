"""Undo command for committed plot settings edits (UX67, PS 14.2)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtGui import QUndoCommand

from protobench_ui.domain.plot_settings import PlotSettings


class PlotSettingsCommand(QUndoCommand):
    """Applies before/after snapshots; continuous spin edits merge by ``command_id``."""

    def __init__(
        self,
        label: str,
        before: PlotSettings,
        after: PlotSettings,
        apply: Callable[[PlotSettings], None],
        command_id: int = -1,
    ) -> None:
        super().__init__(label)
        self._before = before
        self._after = after
        self._apply = apply
        self._command_id = command_id if command_id >= 0 else -1

    def id(self) -> int:
        return self._command_id

    def mergeWith(self, other: QUndoCommand) -> bool:  # noqa: N802 - Qt override
        if self._command_id < 0 or not isinstance(other, PlotSettingsCommand):
            return False
        if other._command_id != self._command_id:
            return False
        self._after = other._after
        self._apply = other._apply
        return True

    def undo(self) -> None:
        self._apply(self._before)

    def redo(self) -> None:
        self._apply(self._after)
