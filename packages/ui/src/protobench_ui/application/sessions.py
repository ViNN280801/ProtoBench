"""Sessions: the tabs of the main window (single source of truth, GUI thread only)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, replace

from protobench_ui.application.edits import Document, EditCommand

MAX_NAME = 120
MAX_SESSIONS = 64


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """What a session tab keeps across runs: custom text or an automatic number."""

    name: str
    auto_number: int | None = None


class Session:
    """One tab: an id, its document and its automatic or custom naming state."""

    def __init__(
        self,
        session_id: str,
        name: str,
        *,
        auto_number: int | None = None,
        default_name: Callable[[int], str] | None = None,
        number_for_undo: Callable[[Session, int], int] | None = None,
    ) -> None:
        if auto_number is not None and (auto_number < 1 or default_name is None):
            raise ValueError("an automatic session needs a positive number and a formatter")
        self.id = session_id
        self.document = Document(SessionInfo(name, auto_number))
        self._default_name = default_name
        self._number_for_undo = number_for_undo

    @property
    def name(self) -> str:
        """The tab name, formatted at call time when it is automatic."""
        snapshot = self.document.snapshot
        if snapshot.auto_number is None:
            return snapshot.name
        assert self._default_name is not None
        return self._default_name(snapshot.auto_number)

    @property
    def auto_number(self) -> int | None:
        """The automatic number, or ``None`` for a hand-entered name."""
        return self.document.snapshot.auto_number

    def rename_command(self, name: str) -> EditCommand[SessionInfo] | None:
        """Return the undoable rename to a custom ``name`` when anything changes."""
        clean = clean_name(name)
        snapshot = self.document.snapshot
        if not clean or (clean == self.name and snapshot.auto_number is None):
            return None
        return _SessionRenameCommand(self, replace(snapshot, name=clean, auto_number=None), clean)

    def _undo_snapshot(self, before: SessionInfo) -> SessionInfo:
        """Restore ``before``, moving an automatic name only when its number is taken."""
        if before.auto_number is None:
            return before
        number = before.auto_number
        if self._number_for_undo is not None:
            number = self._number_for_undo(self, number)
        assert self._default_name is not None
        return replace(before, name=self._default_name(number), auto_number=number)


class _SessionRenameCommand(EditCommand[SessionInfo]):
    """A rename whose undo resolves automatic-number collisions at that moment."""

    def __init__(self, session: Session, after: SessionInfo, clean: str) -> None:
        super().__init__(
            session.document,
            after,
            "undo.label.rename_session",
            {"name": clean},
        )
        self._session = session

    def _snapshot_for_undo(self) -> SessionInfo:
        return self._session._undo_snapshot(self.before)  # pyright: ignore[reportPrivateUsage]


def clean_name(name: str) -> str:
    """Strip spaces and control characters and cut the name to :data:`MAX_NAME`."""
    printable = "".join(ch if ch.isprintable() else " " for ch in name)
    return " ".join(printable.split())[:MAX_NAME]


type Listener = Callable[[], None]


class SessionManager:
    """Ordered sessions and the current one; at least one session always exists."""

    def __init__(self, default_name: Callable[[int], str]) -> None:
        self._default_name = default_name
        self._sessions: list[Session] = []
        self._current = -1
        self._ids = itertools.count(1)
        self._listeners: list[Listener] = []

    @property
    def sessions(self) -> tuple[Session, ...]:
        """Sessions in tab order."""
        return tuple(self._sessions)

    @property
    def current_index(self) -> int:
        """Index of the current session (-1 before the first one is added)."""
        return self._current

    def current(self) -> Session | None:
        """The current session."""
        return self._sessions[self._current] if self._current >= 0 else None

    def add(self, name: str | None = None) -> Session | None:
        """Add a session and make it current; an empty name gets the lowest free number."""
        if len(self._sessions) >= MAX_SESSIONS:
            return None
        clean = clean_name(name) if name is not None else ""
        automatic = None if clean else self._free_auto_number()
        return self._append(clean, automatic)

    def _append(self, name: str, automatic: int | None) -> Session:
        shown = self._default_name(automatic) if automatic is not None else name
        session = Session(
            f"s{next(self._ids)}",
            shown,
            auto_number=automatic,
            default_name=self._default_name,
            number_for_undo=self._number_for_undo,
        )
        self._sessions.append(session)
        self._current = len(self._sessions) - 1
        self._notify()
        return session

    def _used_auto_numbers(self, exclude: Session | None = None) -> set[int]:
        used: set[int] = set()
        for session in self._sessions:
            number = session.auto_number
            if session is not exclude and number is not None:
                used.add(number)
        return used

    @staticmethod
    def _lowest_free(used: set[int]) -> int:
        number = 1
        while number in used:
            number += 1
        return number

    def _free_auto_number(self) -> int:
        return self._lowest_free(self._used_auto_numbers())

    def _number_for_undo(self, session: Session, requested: int) -> int:
        used = self._used_auto_numbers(exclude=session)
        return requested if requested not in used else self._lowest_free(used)

    def close(self, index: int) -> None:
        """Close the session at ``index``; closing the last one opens a new empty one (UX6)."""
        if not 0 <= index < len(self._sessions):
            raise IndexError(index)
        del self._sessions[index]
        if not self._sessions:
            self._current = -1
            self.add()
            return
        if index < self._current or self._current >= len(self._sessions):
            self._current -= 1
        self._notify()

    def select(self, index: int) -> None:
        """Make the session at ``index`` current."""
        if not 0 <= index < len(self._sessions):
            raise IndexError(index)
        if index != self._current:
            self._current = index
            self._notify()

    def step(self, delta: int) -> None:
        """Select the next (+1) or previous (-1) session, wrapping around."""
        if self._sessions:
            self.select((self._current + delta) % len(self._sessions))

    def move(self, src: int, dst: int) -> None:
        """Move a session (tab drag); the moved session stays current if it was."""
        if not (0 <= src < len(self._sessions) and 0 <= dst < len(self._sessions)):
            raise IndexError((src, dst))
        current = self._sessions[self._current]
        session = self._sessions.pop(src)
        self._sessions.insert(dst, session)
        self._current = self._sessions.index(current)
        self._notify()

    def restore(
        self,
        names: tuple[str, ...],
        current: int,
        auto_numbers: tuple[int | None, ...] | None = None,
    ) -> None:
        """Restore names and optional automatic numbers; legacy names are custom."""
        self._sessions.clear()
        self._current = -1
        restored = names[:MAX_SESSIONS]
        numbers = (
            auto_numbers
            if auto_numbers is not None and len(auto_numbers) == len(restored)
            else (None,) * len(restored)
        )
        for name, automatic in zip(restored, numbers, strict=True):
            clean = clean_name(name)
            if automatic is not None and not 1 <= automatic <= MAX_SESSIONS + 1:
                automatic = None
            if automatic is not None:
                used = self._used_auto_numbers()
                if automatic in used:
                    automatic = self._lowest_free(used)
            elif not clean:
                automatic = self._free_auto_number()
            self._append(clean, automatic)
        if not self._sessions:
            self.add()
        self._current = current if 0 <= current < len(self._sessions) else 0
        self._notify()

    def names(self) -> tuple[str, ...]:
        """Session names in tab order, for persistence."""
        return tuple(s.name for s in self._sessions)

    def auto_numbers(self) -> tuple[int | None, ...]:
        """Automatic numbers aligned with :meth:`names`; custom entries are ``None``."""
        return tuple(s.auto_number for s in self._sessions)

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener()`` after each structural change."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _notify(self) -> None:
        for listener in tuple(self._listeners):
            listener()
