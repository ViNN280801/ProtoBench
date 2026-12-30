"""Documents and edit commands: the undo model (architecture section 8, A48).

A document holds an immutable snapshot. Every change is an :class:`EditCommand` with the
snapshot before and after; the presentation wraps it in a ``QUndoCommand`` and pushes it on
the session's stack. Only this module replaces a document's snapshot (a test guards it).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, cast

type Listener = Callable[[], None]


class Document[T]:
    """An immutable snapshot with change listeners and a saved state."""

    def __init__(self, snapshot: T) -> None:
        self._snapshot = snapshot
        self._saved = snapshot
        self._listeners: list[Listener] = []

    @property
    def snapshot(self) -> T:
        """The current state."""
        return self._snapshot

    @property
    def modified(self) -> bool:
        """True when the state differs from the last saved one (not from the undo index)."""
        return self._snapshot != self._saved

    def mark_saved(self) -> None:
        """Take the current state as saved."""
        self._saved = self._snapshot
        self._notify()

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener()`` after each change; return the unsubscribe function."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _replace(self, snapshot: T) -> None:
        self._snapshot = snapshot
        self._notify()

    def _notify(self) -> None:
        for listener in tuple(self._listeners):
            listener()


class EditCommand[T]:
    """One undoable change of one document."""

    def __init__(
        self,
        document: Document[T],
        after: T,
        label_key: str,
        label_args: dict[str, str] | None = None,
        merge_key: str | None = None,
    ) -> None:
        self.document = document
        self.before = document.snapshot
        self.after = after
        self.label_key = label_key
        self.label_args = dict(label_args or {})
        self.merge_key = merge_key

    def redo(self) -> None:
        """Apply the change (also on the first push)."""
        self.document._replace(self.after)  # pyright: ignore[reportPrivateUsage]

    def undo(self) -> None:
        """Revert the change."""
        self.document._replace(self._snapshot_for_undo())  # pyright: ignore[reportPrivateUsage]

    def _snapshot_for_undo(self) -> T:
        """The snapshot to restore; commands with contextual undo can refine it."""
        return self.before

    def merge(self, other: Edit) -> bool:
        """Absorb ``other`` (a later edit of the same kind): consecutive spin clicks merge."""
        if (
            self.merge_key is None
            or not isinstance(other, EditCommand)
            or other.merge_key != self.merge_key
        ):
            return False
        later = cast("EditCommand[T]", other)
        if later.document is not self.document or later.before != self.after:
            return False
        self.after = later.after
        return True


class Edit(Protocol):
    """What a history needs from a command."""

    label_key: str
    label_args: dict[str, str]
    merge_key: str | None

    def redo(self) -> None:
        """Apply the change."""
        ...

    def undo(self) -> None:
        """Revert the change."""
        ...

    def merge(self, other: Edit) -> bool:
        """Absorb ``other`` when it continues this change."""
        ...


class HistoryPort(Protocol):
    """One undo history (a ``QUndoStack`` in production)."""

    def push(self, command: Edit) -> None:
        """Run ``command.redo()`` and record it."""
        ...

    def can_undo(self) -> bool:
        """True when there is a step to undo."""
        ...
