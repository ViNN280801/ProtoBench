"""Sessions: the tabs of the main window (single source of truth, GUI thread only)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, replace

from protobench.application.edits import Document, EditCommand

MAX_NAME = 120
MAX_SESSIONS = 64


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """What a session tab shows and keeps across runs (M0: the name)."""

    name: str


class Session:
    """One tab: an id and its document."""

    def __init__(self, session_id: str, name: str) -> None:
        self.id = session_id
        self.document = Document(SessionInfo(name))

    @property
    def name(self) -> str:
        """The tab name."""
        return self.document.snapshot.name

    def rename_command(self, name: str) -> EditCommand[SessionInfo] | None:
        """Return the undoable rename to ``name``, or ``None`` when nothing changes."""
        clean = clean_name(name)
        if not clean or clean == self.name:
            return None
        return EditCommand(
            self.document,
            replace(self.document.snapshot, name=clean),
            "undo.label.rename_session",
            {"name": clean},
        )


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
        """Add a session after the last one and make it current; ``None`` at the limit. Without
        a name it gets the lowest free default name ("Session 1", "Session 2", ...)."""
        if len(self._sessions) >= MAX_SESSIONS:
            return None
        clean = clean_name(name) if name is not None else ""
        session = Session(f"s{next(self._ids)}", clean or self._free_default_name())
        self._sessions.append(session)
        self._current = len(self._sessions) - 1
        self._notify()
        return session

    def _free_default_name(self) -> str:
        """The default name with the lowest number no open session carries as its name (a
        renamed session does not reserve its number; a rename to a default name does)."""
        taken = {s.name for s in self._sessions}
        number = 1
        while self._default_name(number) in taken:
            number += 1
        return self._default_name(number)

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

    def restore(self, names: tuple[str, ...], current: int) -> None:
        """Replace all sessions by ``names`` (start-up, UX9); at least one session results."""
        self._sessions.clear()
        self._current = -1
        for name in names[:MAX_SESSIONS]:
            self.add(name)
        if not self._sessions:
            self.add()
        self._current = current if 0 <= current < len(self._sessions) else 0
        self._notify()

    def names(self) -> tuple[str, ...]:
        """Session names in tab order, for persistence."""
        return tuple(s.name for s in self._sessions)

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
