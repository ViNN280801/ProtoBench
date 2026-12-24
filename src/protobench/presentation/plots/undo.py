"""Undo command for committed plot settings edits (UX67, PS 14.2)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtGui import QUndoCommand

from protobench.domain.plot_settings import PlotSettings


class PlotSettingsCommand(QUndoCommand):
    """Applies before/after snapshots through a single callback without re-pushing."""

    def __init__(
        self,
        label: str,
        before: PlotSettings,
        after: PlotSettings,
        apply: Callable[[PlotSettings], None],
    ) -> None:
        super().__init__(label)
        self._before = before
        self._after = after
        self._apply = apply

    def undo(self) -> None:
        self._apply(self._before)

    def redo(self) -> None:
        self._apply(self._after)
