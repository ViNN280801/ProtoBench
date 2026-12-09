"""Stateful fuzz (hypothesis rule-based machines): sessions with undo, the Qt undo history,
shortcuts with persistence, and the settings facade over a real ``QSettings`` file with
restarts through the start-up check."""

from __future__ import annotations

import re
import shutil
import tempfile

import pytest
from pathlib import Path

from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
)
from PySide6.QtWidgets import QApplication

from protobench.application.edits import Document, EditCommand
from protobench.application.sessions import MAX_SESSIONS, SessionManager, clean_name
from protobench.application.settings import app_keys
from protobench.application.settings.facade import FORMAT_KEY, Settings, SettingValueError
from protobench.application.settings.keys import SettingKey, StrCodec
from protobench.application.shortcuts import ActionSpec, ShortcutConflict, ShortcutMap
from protobench.infrastructure.profile_ini import check_settings_file
from protobench.infrastructure.settings_qt import QSettingsStore
from protobench.presentation.undo_qt import QtHistory

APP = QApplication.instance() or QApplication([])
NAMES = st.text(max_size=12)


def number_of(name: str) -> int | None:
    """n of a default name ``S<n>`` (what ``SessionManager(lambda n: f"S{n}")`` gives)."""
    return int(name[1:]) if re.fullmatch(r"S[1-9][0-9]*", name) else None


PLAIN_NAMES = NAMES.filter(lambda t: clean_name(t) != "" and number_of(clean_name(t)) is None)


def lowest_free(names: list[str]) -> str:
    """``S<n>`` with the lowest n that no name of ``names`` has."""
    n = 1
    while f"S{n}" in names:
        n += 1
    return f"S{n}"


class SessionMachine(RuleBasedStateMachine):
    """SessionManager against a list model; renames go through an undo list."""

    def __init__(self) -> None:
        super().__init__()
        self.sessions = SessionManager(lambda n: f"S{n}")
        self.model: list[str] = []
        self.current = -1
        self.done: list[tuple[int, str, str]] = []

    def default(self) -> str:
        """The lowest free default name among the open sessions."""
        return lowest_free(self.model)

    @initialize()
    def first(self) -> None:
        self.add(None)

    @precondition(lambda self: len(self.model) < MAX_SESSIONS)
    @rule(name=st.none() | NAMES)
    def add(self, name: str | None) -> None:
        self.sessions.add(name)
        clean = clean_name(name) if name is not None else ""
        self.model.append(clean or self.default())
        self.current = len(self.model) - 1
        self.done.clear()

    @rule(data=st.data())
    def close(self, data: st.DataObject) -> None:
        index = data.draw(st.integers(0, len(self.model) - 1))
        self.sessions.close(index)
        del self.model[index]
        if not self.model:
            self.model.append(self.default())
            self.current = 0
        elif index < self.current or self.current >= len(self.model):
            self.current -= 1
        self.done.clear()

    @rule(data=st.data())
    def select(self, data: st.DataObject) -> None:
        self.current = data.draw(st.integers(0, len(self.model) - 1))
        self.sessions.select(self.current)

    @rule(delta=st.sampled_from([-1, 1]))
    def step(self, delta: int) -> None:
        self.sessions.step(delta)
        self.current = (self.current + delta) % len(self.model)

    @rule(data=st.data())
    def move(self, data: st.DataObject) -> None:
        src = data.draw(st.integers(0, len(self.model) - 1))
        dst = data.draw(st.integers(0, len(self.model) - 1))
        # The session that was current stays current, wherever the list shifts it to.
        if self.current == src:
            self.current = dst
        elif src < self.current <= dst:
            self.current -= 1
        elif dst <= self.current < src:
            self.current += 1
        self.sessions.move(src, dst)
        self.model.insert(dst, self.model.pop(src))
        self.done.clear()

    @rule(name=NAMES)
    def rename(self, name: str) -> None:
        session = self.sessions.current()
        assert session is not None
        command = session.rename_command(name)
        clean = clean_name(name)
        if not clean or clean == self.model[self.current]:
            assert command is None
            return
        assert command is not None
        command.redo()
        self.done.append((self.current, self.model[self.current], clean))
        self.model[self.current] = clean
        self.commands = getattr(self, "commands", [])
        self.commands.append(command)

    @precondition(lambda self: bool(self.done))
    @rule()
    def undo_rename(self) -> None:
        index, before, _ = self.done.pop()
        self.commands.pop().undo()
        self.model[index] = before

    @invariant()
    def matches(self) -> None:
        assert list(self.sessions.names()) == self.model
        assert self.sessions.current_index == self.current
        assert 1 <= len(self.model) <= MAX_SESSIONS


class DefaultNamesMachine(RuleBasedStateMachine):
    """Every new default-named session gets the lowest number not used by an open session with
    a default name; no two open sessions share a default name; renamed ones reserve nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.sessions = SessionManager(lambda n: f"S{n}")
        self.sessions.add()

    def default_numbers(self) -> list[int]:
        found = (number_of(name) for name in self.sessions.names())
        return [n for n in found if n is not None]

    @precondition(lambda self: len(self.sessions.sessions) < MAX_SESSIONS)
    @rule()
    def open_default(self) -> None:
        used = set(self.default_numbers())
        expected = min(n for n in range(1, MAX_SESSIONS + 2) if n not in used)
        session = self.sessions.add()
        assert session is not None and session.name == f"S{expected}"

    @precondition(lambda self: len(self.sessions.sessions) < MAX_SESSIONS)
    @rule(name=PLAIN_NAMES)
    def open_named(self, name: str) -> None:
        session = self.sessions.add(name)
        assert session is not None and session.name == clean_name(name)

    @rule(data=st.data())
    def close(self, data: st.DataObject) -> None:
        count = len(self.sessions.sessions)
        index = data.draw(st.integers(0, count - 1))
        used = set(self.default_numbers())
        closed = number_of(self.sessions.sessions[index].name)
        self.sessions.close(index)
        if count == 1:  # UX6: the only tab closed, a new empty one has the lowest number
            assert self.sessions.names() == ("S1",)
        else:
            assert len(self.sessions.sessions) == count - 1
            assert set(self.default_numbers()) == used - {closed}

    @rule(name=PLAIN_NAMES)
    def rename(self, name: str) -> None:
        session = self.sessions.current()
        assert session is not None
        command = session.rename_command(name)
        if command is not None:
            command.redo()

    @rule(data=st.data())
    def select(self, data: st.DataObject) -> None:
        self.sessions.select(data.draw(st.integers(0, len(self.sessions.sessions) - 1)))

    @invariant()
    def no_default_name_twice(self) -> None:
        numbers = self.default_numbers()
        assert len(numbers) == len(set(numbers))
        assert 1 <= len(self.sessions.sessions) <= MAX_SESSIONS


class UndoMachine(RuleBasedStateMachine):
    """QtHistory over a QUndoStack against a list of states, merge keys and an index.

    Qt merges a pushed command into the command below the index (also after an undo) when
    both have the same id; the edit accepts when it continues that command."""

    def __init__(self) -> None:
        super().__init__()
        self.doc = Document(0)
        self.history = QtHistory(lambda key, args: key)
        self.states = [0]
        self.merge_keys: list[str | None] = [None]
        self.index = 0

    @rule(value=st.integers(-50, 50), merge=st.sampled_from([None, "spin", "drag"]))
    def push(self, value: int, merge: str | None) -> None:
        if value == self.doc.snapshot:
            return
        self.history.push(EditCommand(self.doc, value, "k", merge_key=merge))
        del self.states[self.index + 1 :]
        del self.merge_keys[self.index + 1 :]
        if merge is not None and self.index > 0 and self.merge_keys[self.index] == merge:
            self.states[self.index] = value
        else:
            self.states.append(value)
            self.merge_keys.append(merge)
            self.index += 1

    @rule()
    def undo(self) -> None:
        if self.index > 0:
            self.index -= 1
        self.history.stack.undo()

    @rule()
    def redo(self) -> None:
        if self.index < len(self.states) - 1:
            self.index += 1
        self.history.stack.redo()

    @invariant()
    def matches(self) -> None:
        assert self.doc.snapshot == self.states[self.index]
        assert self.history.can_undo() == (self.index > 0)
        assert self.history.stack.index() == self.index


KEYS = st.sampled_from(["Ctrl+A", "Ctrl+B", "F1", "F2", "F3", "Ctrl+Shift+Z"])
SPECS = tuple(
    ActionSpec(i, "g", f"action.{i}", "", (), "", "widget" if i == "w" else "window")
    for i in ("a", "b", "c", "d", "w")
)
DEFAULTS = {"a": ("Ctrl+A",), "b": ("Ctrl+B", "F1"), "c": (), "d": ("F2",), "w": ("Ctrl+A",)}
ACTIONS = st.sampled_from([s.id for s in SPECS])


class ShortcutMachine(RuleBasedStateMachine):
    """ShortcutMap keeps one owner per sequence and context; a reload gives the same map."""

    def __init__(self) -> None:
        super().__init__()
        self.map = ShortcutMap(SPECS, DEFAULTS)

    @rule(action=ACTIONS, keys=st.lists(KEYS, max_size=3))
    def assign(self, action: str, keys: list[str]) -> None:
        before = self.map.overrides()
        try:
            self.map.assign(action, keys)
        except ShortcutConflict as exc:
            assert exc.owner != action
            assert self.map.overrides() == before

    @rule(action=ACTIONS, key=KEYS)
    def reassign(self, action: str, key: str) -> None:
        self.map.reassign(action, key)
        assert key in self.map.effective(action)

    @rule(action=ACTIONS)
    def reset(self, action: str) -> None:
        self.map.reset(action)
        assert self.map.effective(action) == DEFAULTS[action]

    @rule()
    def reset_all(self) -> None:
        self.map.reset_all()

    @invariant()
    def one_owner_per_sequence(self) -> None:
        for context in ("window", "widget"):
            seen: dict[str, str] = {}
            for spec in SPECS:
                if spec.context != context:
                    continue
                for seq in self.map.effective(spec.id):
                    assert seq not in seen, (seq, seen[seq], spec.id)
                    seen[seq] = spec.id

    @invariant()
    def reload_is_identical(self) -> None:
        again = ShortcutMap(SPECS, DEFAULTS, self.map.overrides())
        assert again.overrides() == self.map.overrides()


BOM = "\ufeff"
NOTE = SettingKey("ui/note", "", StrCodec(max_length=64))
TEXTS = st.text(
    st.characters(exclude_categories=("Cs", "Cc"), exclude_characters="\x7f")
    | st.sampled_from(["\t", "\n", "\r", '"', "\\", ";", ",", "=", "[", "@", " ", "\ufeff"]),
    max_size=24,
).filter(lambda t: not t.startswith("@"))


class SettingsMachine(RuleBasedStateMachine):
    """The facade over a real QSettings file; a restart runs the A59 start-up check first."""

    def __init__(self) -> None:
        super().__init__()
        self.folder = Path(tempfile.mkdtemp(prefix="protobench-fuzz-"))
        self.path = self.folder / "s.ini"
        self.model: dict[str, object] = {}
        self.open()

    def open(self) -> None:
        registry = app_keys.build_registry("en", ["a"])
        registry.register(NOTE)
        self.known = registry.names() | {FORMAT_KEY.name}
        self.settings = Settings(QSettingsStore(self.path), registry)

    @rule(text=TEXTS)
    def set_note(self, text: str) -> None:
        if BOM in text:  # QSettings drops a leading U+FEFF of a value: never stored
            with pytest.raises(SettingValueError):
                self.settings.set(NOTE, text)
            return
        self.settings.set(NOTE, text)
        self.model[NOTE.name] = text

    @rule(
        names=st.lists(
            st.text(st.characters(exclude_categories=("Cs", "Cc")), max_size=10), max_size=4
        )
    )
    def set_sessions(self, names: list[str]) -> None:
        if any(BOM in n for n in names):
            with pytest.raises(SettingValueError):
                self.settings.set(app_keys.SESSION_NAMES, tuple(names))
            return
        self.settings.set(app_keys.SESSION_NAMES, tuple(names))
        self.model[app_keys.SESSION_NAMES.name] = tuple(names)

    @rule(theme=st.sampled_from(["system", "dark", "nord"]), data=st.binary(max_size=40))
    def set_more(self, theme: str, data: bytes) -> None:
        self.settings.set(app_keys.THEME, theme)
        self.settings.set(app_keys.MAIN_GEOMETRY, data)
        self.model[app_keys.THEME.name] = theme
        self.model[app_keys.MAIN_GEOMETRY.name] = data

    @rule(key=st.sampled_from([NOTE, app_keys.THEME, app_keys.SESSION_NAMES]))
    def reset(self, key: SettingKey[object]) -> None:
        self.settings.reset(key)  # type: ignore[arg-type]
        self.model.pop(key.name, None)

    @rule()
    def restart(self) -> None:
        self.settings.sync()
        del self.settings
        check = check_settings_file(self.path, self.known)
        assert check.dropped == () and check.format_error is None, check
        self.open()

    @invariant()
    def matches(self) -> None:
        get, model = self.settings.get, self.model
        assert get(NOTE) == model.get(NOTE.name, NOTE.default)
        assert get(app_keys.THEME) == model.get(app_keys.THEME.name, app_keys.THEME.default)
        names = app_keys.SESSION_NAMES
        assert get(names) == model.get(names.name, names.default)
        geometry = app_keys.MAIN_GEOMETRY
        assert get(geometry) == model.get(geometry.name, geometry.default)

    def teardown(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


TestSessions = SessionMachine.TestCase
TestDefaultNames = DefaultNamesMachine.TestCase
TestUndo = UndoMachine.TestCase
TestShortcuts = ShortcutMachine.TestCase
TestSettings = SettingsMachine.TestCase
