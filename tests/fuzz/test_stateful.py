"""Stateful fuzz (hypothesis rule-based machines): sessions with undo, the Qt undo history,
shortcuts with persistence, and the settings facade over a real ``QSettings`` file with
restarts through the start-up check."""

from __future__ import annotations

import shutil
import tempfile
from unittest.mock import patch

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

from protobench.application.devices import aliases as alias_module
from protobench.application.devices.aliases import (
    DEVICE_KEYS,
    AliasBook,
    AliasEdit,
    AliasError,
    Fingerprint,
)
from protobench.application.edits import Document, Edit, EditCommand
from protobench.application.sessions import MAX_SESSIONS, SessionManager, clean_name
from protobench.application.settings import app_keys
from protobench.application.settings.facade import FORMAT_KEY, Settings, SettingValueError
from protobench.application.settings.keys import SettingKey, SettingsRegistry, StrCodec
from protobench.application.settings.memory_store import MemorySettingsStore
from protobench.application.shortcuts import ActionSpec, ShortcutConflict, ShortcutMap
from protobench.infrastructure.profile_ini import check_settings_file
from protobench.domain.devices import ChannelKind, DeviceKey
from protobench.infrastructure.settings_qt import QSettingsStore
from protobench.presentation.undo_qt import QtHistory

APP = QApplication.instance() or QApplication([])
NAMES = st.text(max_size=12)


PLAIN_NAMES = NAMES.filter(lambda t: clean_name(t) != "" and not clean_name(t).startswith("S"))
CUSTOM_NAMES = NAMES.filter(lambda t: clean_name(t) != "")


def lowest_free_number(numbers: list[int | None]) -> int:
    """The lowest positive integer absent from the automatic name states."""
    used = {number for number in numbers if number is not None}
    return next(number for number in range(1, MAX_SESSIONS + 2) if number not in used)


class SessionMachine(RuleBasedStateMachine):
    """SessionManager against parallel display-name and automatic-number models."""

    def __init__(self) -> None:
        super().__init__()
        self.sessions = SessionManager(lambda n: f"S{n}")
        self.model: list[str] = []
        self.automatic: list[int | None] = []
        self.current = -1
        self.done: list[tuple[int, str, int | None, str]] = []
        self.commands: list[Edit] = []

    def clear_history(self) -> None:
        self.done.clear()
        self.commands.clear()

    @initialize()
    def first(self) -> None:
        self.add(None)

    @precondition(lambda self: len(self.model) < MAX_SESSIONS)
    @rule(name=st.none() | PLAIN_NAMES)
    def add(self, name: str | None) -> None:
        self.sessions.add(name)
        clean = clean_name(name) if name is not None else ""
        if clean:
            self.model.append(clean)
            self.automatic.append(None)
        else:
            number = lowest_free_number(self.automatic)
            self.model.append(f"S{number}")
            self.automatic.append(number)
        self.current = len(self.model) - 1
        self.clear_history()

    @rule(data=st.data())
    def close(self, data: st.DataObject) -> None:
        index = data.draw(st.integers(0, len(self.model) - 1))
        self.sessions.close(index)
        del self.model[index]
        del self.automatic[index]
        if not self.model:
            self.model.append("S1")
            self.automatic.append(1)
            self.current = 0
        elif index < self.current or self.current >= len(self.model):
            self.current -= 1
        self.clear_history()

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
        if self.current == src:
            self.current = dst
        elif src < self.current <= dst:
            self.current -= 1
        elif dst <= self.current < src:
            self.current += 1
        self.sessions.move(src, dst)
        self.model.insert(dst, self.model.pop(src))
        self.automatic.insert(dst, self.automatic.pop(src))
        self.clear_history()

    @rule(name=PLAIN_NAMES)
    def rename(self, name: str) -> None:
        session = self.sessions.current()
        assert session is not None
        command = session.rename_command(name)
        clean = clean_name(name)
        before = self.automatic[self.current]
        if not clean or (clean == self.model[self.current] and before is None):
            assert command is None
            return
        assert command is not None
        command.redo()
        self.done.append((self.current, self.model[self.current], before, clean))
        self.commands.append(command)
        self.model[self.current] = clean
        self.automatic[self.current] = None

    @precondition(lambda self: bool(self.done))
    @rule()
    def undo_rename(self) -> None:
        index, before, automatic, _ = self.done.pop()
        others = self.automatic[:index] + self.automatic[index + 1 :]
        restored = automatic
        if automatic is not None and automatic in others:
            restored = lowest_free_number(others)
        self.commands.pop().undo()
        self.model[index] = before if restored == automatic else f"S{restored}"
        self.automatic[index] = restored

    @invariant()
    def matches(self) -> None:
        assert list(self.sessions.names()) == self.model
        assert list(self.sessions.auto_numbers()) == self.automatic
        assert self.sessions.current_index == self.current
        assert 1 <= len(self.model) <= MAX_SESSIONS


class DefaultNamesMachine(RuleBasedStateMachine):
    """Automatic names are unique; custom names are independent and undo/redo is safe."""

    def __init__(self) -> None:
        super().__init__()
        self.sessions = SessionManager(lambda n: f"S{n}")
        self.sessions.add()
        self.model = ["S1"]
        self.automatic: list[int | None] = [1]
        self.done: list[tuple[int, str, int | None, str, Edit]] = []
        self.redone: list[tuple[int, str, int | None, str, Edit]] = []

    def clear_history(self) -> None:
        self.done.clear()
        self.redone.clear()

    @precondition(lambda self: len(self.sessions.sessions) < MAX_SESSIONS)
    @rule()
    def open_default(self) -> None:
        expected = lowest_free_number(self.automatic)
        session = self.sessions.add()
        assert session is not None
        self.model.append(f"S{expected}")
        self.automatic.append(expected)
        self.clear_history()

    @precondition(lambda self: len(self.sessions.sessions) < MAX_SESSIONS)
    @rule(name=CUSTOM_NAMES)
    def open_named(self, name: str) -> None:
        session = self.sessions.add(name)
        assert session is not None
        self.model.append(clean_name(name))
        self.automatic.append(None)
        self.clear_history()

    @rule(data=st.data())
    def close(self, data: st.DataObject) -> None:
        count = len(self.sessions.sessions)
        index = data.draw(st.integers(0, count - 1))
        self.sessions.close(index)
        del self.model[index]
        del self.automatic[index]
        if count == 1:
            self.model.append("S1")
            self.automatic.append(1)
        self.clear_history()

    @rule(name=NAMES)
    def rename(self, name: str) -> None:
        index = self.sessions.current_index
        session = self.sessions.current()
        assert session is not None
        command = session.rename_command(name)
        clean = clean_name(name)
        before = self.automatic[index]
        if not clean or (clean == self.model[index] and before is None):
            assert command is None
            return
        assert command is not None
        command.redo()
        record = (index, self.model[index], before, clean, command)
        self.done.append(record)
        self.redone.clear()
        self.model[index] = clean
        self.automatic[index] = None

    @precondition(lambda self: bool(self.done))
    @rule()
    def undo_rename(self) -> None:
        index, before, automatic, _, command = self.done.pop()
        others = self.automatic[:index] + self.automatic[index + 1 :]
        restored = automatic
        if automatic is not None and automatic in others:
            restored = lowest_free_number(others)
        command.undo()
        self.redone.append((index, before, automatic, self.model[index], command))
        self.model[index] = before if restored == automatic else f"S{restored}"
        self.automatic[index] = restored

    @precondition(lambda self: bool(self.redone))
    @rule()
    def redo_rename(self) -> None:
        index, before, automatic, after, command = self.redone.pop()
        command.redo()
        self.done.append((index, before, automatic, after, command))
        self.model[index] = after
        self.automatic[index] = None

    @rule(data=st.data())
    def select(self, data: st.DataObject) -> None:
        self.sessions.select(data.draw(st.integers(0, len(self.sessions.sessions) - 1)))

    @invariant()
    def names_and_numbers_match(self) -> None:
        assert list(self.sessions.names()) == self.model
        assert list(self.sessions.auto_numbers()) == self.automatic
        used = [number for number in self.automatic if number is not None]
        assert len(used) == len(set(used))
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


class AliasMachine(RuleBasedStateMachine):
    """Alias undo/redo keeps unique names and the record cap under arbitrary histories."""

    def __init__(self) -> None:
        super().__init__()
        self._cap = patch.object(alias_module, "MAX_RECORDS", 4)
        self._cap.start()
        self.settings = Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS))
        self.book = AliasBook(self.settings)
        self.keys = [DeviceKey("path", f"/dev/{i}") for i in range(6)]
        self.model: dict[DeviceKey, str] = {}
        self.states: list[dict[DeviceKey, str]] = [{}]
        self.history: list[AliasEdit] = []
        self.index = 0
        self.now = 0

    @rule(key=st.integers(0, 5), alias=st.sampled_from(["a", "A", "b", ""]))
    def rename(self, key: int, alias: str) -> None:
        before = dict(self.model)
        device = self.keys[key]
        self.now += 1
        try:
            command = self.book.rename_command(
                ChannelKind.SERIAL, device, alias, Fingerprint(), self.now
            )
            if command is None:
                assert self.model == before
                return
            command.redo()
        except AliasError:
            assert self.model == before
            return
        del self.history[self.index :]
        del self.states[self.index + 1 :]
        self.history.append(command)
        self.index += 1
        if alias:
            self.model[device] = alias
        else:
            self.model.pop(device, None)
        self.states.append(dict(self.model))

    @precondition(lambda self: self.index > 0)
    @rule()
    def undo(self) -> None:
        before = dict(self.model)
        try:
            self.history[self.index - 1].undo()
        except AliasError:
            assert self.model == before
            return
        self.index -= 1
        self.model = dict(self.states[self.index])
        assert self.model == self.states[self.index]

    @precondition(lambda self: self.index < len(self.history))
    @rule()
    def redo(self) -> None:
        before = dict(self.model)
        try:
            self.history[self.index].redo()
        except AliasError:
            assert self.model == before
            return
        self.index += 1
        self.model = dict(self.states[self.index])
        assert self.model == self.states[self.index]

    @invariant()
    def valid_registry(self) -> None:
        records = self.book.registry.records(ChannelKind.SERIAL)
        assert len(records) <= 4
        names = [record.alias.casefold() for record in records]
        assert len(names) == len(set(names))
        assert {record.key: record.alias for record in records} == self.model

    def teardown(self) -> None:
        self._cap.stop()


TestSessions = SessionMachine.TestCase
TestDefaultNames = DefaultNamesMachine.TestCase
TestUndo = UndoMachine.TestCase
TestShortcuts = ShortcutMachine.TestCase
TestSettings = SettingsMachine.TestCase
TestAliases = AliasMachine.TestCase
