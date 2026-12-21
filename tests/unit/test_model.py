"""Undo model, sessions, shortcuts and their persistence."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from support import MemoryStore

from protobench.application.edits import Document, EditCommand
from protobench.application.ports import SyncStatus
from protobench.application.sessions import MAX_NAME, MAX_SESSIONS, SessionManager, clean_name
from protobench.application.settings.facade import Settings
from protobench.application.shortcut_settings import load_shortcuts, save_shortcuts
from protobench.application.shortcuts import (
    MAX_KEYS_PER_ACTION,
    ActionsError,
    ActionSpec,
    ShortcutConflict,
    ShortcutMap,
    load_actions,
)

type MakeSettings = Callable[..., tuple[Settings, MemoryStore]]


# ----- documents and edits -----------------------------------------------------------------
def modified(doc: Document[int]) -> bool:
    """Read through a call: mypy would narrow the property between two asserts."""
    return doc.modified


def test_document_edit_undo_redo_and_saved_state() -> None:
    doc = Document(1)
    calls: list[int] = []
    unsubscribe = doc.subscribe(lambda: calls.append(doc.snapshot))
    edit = EditCommand(doc, 2, "undo.label.x", {"a": "b"})
    assert (edit.before, edit.after, edit.label_args) == (1, 2, {"a": "b"})
    assert not modified(doc)
    edit.redo()
    assert doc.snapshot == 2 and modified(doc)
    doc.mark_saved()
    assert not modified(doc)
    edit.undo()
    assert doc.snapshot == 1 and modified(doc)
    unsubscribe()
    unsubscribe()
    edit.redo()
    assert calls == [2, 2, 1]


def test_edits_merge_only_when_they_continue() -> None:
    doc = Document(0)
    other_doc = Document(0)
    first = EditCommand(doc, 1, "k", merge_key="spin")
    first.redo()
    second = EditCommand(doc, 2, "k", merge_key="spin")
    assert first.merge(second)
    assert first.after == 2
    assert not first.merge(EditCommand(doc, 3, "k", merge_key="other"))
    assert not first.merge(EditCommand(other_doc, 3, "k", merge_key="spin"))
    stale = EditCommand(doc, 5, "k", merge_key="spin")
    stale.before = 9
    assert not first.merge(stale)
    assert not EditCommand(doc, 1, "k").merge(second)

    class Foreign:
        label_key = "k"
        label_args: dict[str, str] = {}
        merge_key = "spin"

        def redo(self) -> None: ...

        def undo(self) -> None: ...

        def merge(self, other: object) -> bool:
            return False

    assert not first.merge(Foreign())  # type: ignore[arg-type]


# ----- sessions ----------------------------------------------------------------------------
def manager() -> SessionManager:
    return SessionManager(lambda n: f"Session {n}")


def test_clean_name() -> None:
    assert clean_name("  a\tb\x00c\n ") == "a b c"
    assert clean_name("x" * 500) == "x" * MAX_NAME
    assert clean_name("\x01\x02") == ""


def test_sessions_add_close_select_step_move() -> None:
    sessions = manager()
    assert sessions.current() is None and sessions.current_index == -1
    events: list[int] = []
    unsubscribe = sessions.subscribe(lambda: events.append(sessions.current_index))
    a = sessions.add()
    b = sessions.add("  named  ")
    c = sessions.add("\x01")
    assert a is not None and b is not None and c is not None
    assert sessions.names() == ("Session 1", "named", "Session 2")
    assert len({a.id, b.id, c.id}) == 3
    sessions.select(0)
    sessions.select(0)
    sessions.step(-1)
    assert sessions.current() is c
    sessions.step(1)
    assert sessions.current() is a
    sessions.move(0, 2)
    assert sessions.names() == ("named", "Session 2", "Session 1")
    assert sessions.current() is a
    sessions.close(0)
    assert sessions.current() is a
    sessions.close(1)
    assert sessions.current() is c
    sessions.close(0)
    assert len(sessions.sessions) == 1 and sessions.names() == ("Session 1",)
    with pytest.raises(IndexError):
        sessions.close(5)
    with pytest.raises(IndexError):
        sessions.select(-1)
    with pytest.raises(IndexError):
        sessions.move(0, 3)
    count = len(events)
    unsubscribe()
    unsubscribe()
    sessions.add()
    assert len(events) == count


def test_closing_the_only_session_gives_the_lowest_free_number() -> None:
    sessions = manager()
    for _ in range(5):
        sessions.add()
    for _ in range(4):
        sessions.close(0)
    assert sessions.names() == ("Session 5",)
    sessions.close(0)
    assert sessions.names() == ("Session 1",)


def test_a_new_session_fills_the_gap_below_the_open_numbers() -> None:
    sessions = manager()
    for _ in range(3):
        sessions.add()
    sessions.close(1)
    assert sessions.names() == ("Session 1", "Session 3")
    sessions.add()
    assert sessions.names() == ("Session 1", "Session 3", "Session 2")
    sessions.add()
    assert sessions.names()[-1] == "Session 4"


def test_undo_of_an_auto_rename_allocates_the_lowest_free_number_on_a_collision() -> None:
    sessions = manager()
    first = sessions.add()
    second = sessions.add()
    assert first is not None and second is not None
    command = first.rename_command("Boiler")
    assert command is not None
    command.redo()
    assert sessions.add() is not None
    assert sessions.names() == ("Boiler", "Session 2", "Session 1")

    command.undo()

    assert first.name == "Session 3"
    assert sessions.auto_numbers() == (3, 2, 1)
    command.redo()
    assert first.name == "Boiler"
    assert sessions.auto_numbers() == (None, 2, 1)


def test_restore_uses_auto_metadata_and_keeps_legacy_names_custom() -> None:
    language = {"value": "en"}

    def default_name(number: int) -> str:
        return f"{'Session' if language['value'] == 'en' else 'Sessiya'} {number}"

    sessions = SessionManager(default_name)
    sessions.restore(("Session 1", "custom", "Session 2"), 0, (1, None, 2))
    assert sessions.auto_numbers() == (1, None, 2)

    language["value"] = "ru"
    assert sessions.names() == ("Sessiya 1", "custom", "Sessiya 2")

    sessions.restore(("Session 1", "  "), 0)
    assert sessions.auto_numbers() == (None, 1)
    assert sessions.names() == ("Session 1", "Sessiya 1")
    sessions.restore((), 0)
    assert sessions.names() == ("Sessiya 1",)


def test_duplicate_restored_auto_numbers_are_made_unique() -> None:
    sessions = manager()

    sessions.restore(("Session 1", "Session 1"), 0, (1, 1))

    assert sessions.names() == ("Session 1", "Session 2")
    assert sessions.auto_numbers() == (1, 2)


def test_hand_entered_default_names_are_custom_and_do_not_reserve_numbers() -> None:
    sessions = manager()
    manual = sessions.add("Session 1")
    automatic = sessions.add()
    duplicate = sessions.add("Session 1")
    assert manual is not None and automatic is not None and duplicate is not None

    assert sessions.names() == ("Session 1", "Session 1", "Session 1")
    assert sessions.auto_numbers() == (None, 1, None)
    command = automatic.rename_command("Session 1")
    assert command is not None
    command.redo()
    assert automatic.auto_number is None
    command.undo()
    assert automatic.auto_number == 1


def test_auto_names_follow_the_language_but_custom_names_never_change() -> None:
    language = {"value": "en"}
    sessions = SessionManager(
        lambda n: f"{'Session' if language['value'] == 'en' else 'Sessiya'} {n}"
    )
    automatic = sessions.add()
    custom = sessions.add("Session 1")
    assert automatic is not None and custom is not None

    language["value"] = "ru"

    assert automatic.name == "Sessiya 1"
    assert custom.name == "Session 1"


def test_duplicate_custom_names_are_allowed() -> None:
    sessions = manager()
    sessions.add("same")
    sessions.add("same")
    assert sessions.names() == ("same", "same")
    assert sessions.auto_numbers() == (None, None)


def test_the_number_comes_from_the_translated_default_name() -> None:
    sessions = SessionManager(lambda n: f"Sessiya {n}")
    sessions.add()
    sessions.add("Session 2")  # the name of another language does not reserve a number
    sessions.add()
    assert sessions.names() == ("Sessiya 1", "Session 2", "Sessiya 2")


def test_session_limit_and_restore() -> None:
    sessions = manager()
    for _ in range(MAX_SESSIONS):
        assert sessions.add() is not None
    assert sessions.add() is None
    sessions.restore(("x", "y"), 1)
    assert sessions.names() == ("x", "y") and sessions.current_index == 1
    sessions.restore(("x",), 7)
    assert sessions.current_index == 0
    sessions.restore((), 0)
    assert len(sessions.sessions) == 1
    sessions.restore(tuple(f"n{i}" for i in range(100)), 0)
    assert len(sessions.sessions) == MAX_SESSIONS


def test_step_on_empty_manager_does_nothing() -> None:
    sessions = manager()
    sessions.step(1)
    assert sessions.current() is None


def test_rename_command() -> None:
    sessions = manager()
    session = sessions.add()
    assert session is not None
    assert session.rename_command("  ") is None
    automatic = session.rename_command(session.name)
    assert automatic is not None
    automatic.redo()
    assert sessions.auto_numbers() == (None,)
    automatic.undo()
    assert sessions.auto_numbers() == (1,)
    command = session.rename_command(" New\tname ")
    assert command is not None
    assert command.label_key == "undo.label.rename_session"
    assert command.label_args == {"name": "New name"}
    command.redo()
    assert session.name == "New name"
    command.undo()
    assert session.name == "Session 1"


# ----- shortcuts ---------------------------------------------------------------------------
def spec(action_id: str, context: str = "window") -> ActionSpec:
    return ActionSpec(action_id, "g", f"action.{action_id}", "", (), "", context)


SPECS = (spec("a"), spec("b"), spec("c"), spec("w", "widget"))
DEFAULTS = {"a": ("Ctrl+A",), "b": ("Ctrl+B", "F2"), "c": (), "w": ("Ctrl+A",)}


def test_load_actions_shipped_and_refused(action_specs: tuple[ActionSpec, ...]) -> None:
    assert len(action_specs) == 54  # 25 of M0 + 27 GUI skeleton actions + 2 capture actions
    assert len({s.id for s in action_specs}) == 54
    assert (
        ActionSpec("capture_start", "session", "monitor.start", "save-log", (), "", "window")
        in action_specs
    )
    assert (
        ActionSpec("capture_stop", "session", "monitor.stop", "stop", (), "", "window")
        in action_specs
    )
    assert all(s.context in ("window", "widget") for s in action_specs)
    for bad in (
        b"\xff",
        b"x = ",
        b"Bad = {}",
        b"a = 1",
        b'a = {group = 1, label = "l"}',
        b'a = {group = "g", label = "l", keys = "Ctrl+A"}',
        b'a = {group = "g", label = "l", keys = [1]}',
        b'a = {group = "g", label = "l", standard = 1}',
        b'a = {group = "g", label = "l", context = "app"}',
    ):
        with pytest.raises(ActionsError):
            load_actions(bad)
    parsed = load_actions(b'a = {group = "g", label = "l", keys = ["F1"], context = "widget"}')
    assert parsed == (ActionSpec("a", "g", "l", "", ("F1",), "", "widget"),)


def test_shortcut_map_basics() -> None:
    shortcuts = ShortcutMap(SPECS, DEFAULTS)
    assert shortcuts.action_ids() == ("a", "b", "c", "w")
    assert shortcuts.effective("b") == ("Ctrl+B", "F2")
    assert shortcuts.default("a") == ("Ctrl+A",)
    assert shortcuts.owner("Ctrl+A") == "a"
    assert shortcuts.owner("Ctrl+A", context="widget") == "w"
    assert shortcuts.owner("Ctrl+A", exclude="a") is None
    shortcuts.assign("c", [" F5 ", "F5", "", "F6", "F7", "F8", "F9"])
    assert shortcuts.effective("c") == ("F5", "F6", "F7", "F8", "F9")[-MAX_KEYS_PER_ACTION:]
    with pytest.raises(ShortcutConflict) as info:
        shortcuts.assign("c", ["F2"])
    assert (info.value.sequence, info.value.owner) == ("F2", "b")
    shortcuts.assign("a", ["Ctrl+A"])
    assert "a" not in shortcuts.overrides()
    shortcuts.reset_all()
    assert shortcuts.overrides() == {}


def test_the_cap_keeps_the_key_the_user_added_last() -> None:
    """Defaults of another OS stored first count as the user's keys here: the cap cuts them
    from the front and keeps the user's own key."""
    spec = ActionSpec("x", "g", "l", "", ("X",), "", "window")
    stored = ("L1", "L2", "L3", "L4", "F9")
    shortcuts = ShortcutMap((spec,), {"x": ("X",)}, {"x": stored})
    assert MAX_KEYS_PER_ACTION == 4
    assert shortcuts.effective("x") == ("L2", "L3", "L4", "F9")
    shortcuts.assign("x", ("X", "L1", "L2", "L3", "L4", "F9"))
    assert shortcuts.effective("x") == ("X", "L2", "L3", "L4", "F9")


def test_reassign_and_reset() -> None:
    shortcuts = ShortcutMap(SPECS, DEFAULTS)
    assert shortcuts.reassign("c", "F2") == "b"
    assert shortcuts.effective("b") == ("Ctrl+B",)
    assert shortcuts.effective("c") == ("F2",)
    assert shortcuts.reassign("c", "F3") is None
    shortcuts.reset("b")
    assert shortcuts.effective("b") == ("Ctrl+B", "F2")
    assert shortcuts.effective("c") == ("F3",)
    shortcuts.reset("c")
    assert shortcuts.overrides() == {}


def test_overrides_are_loaded_together() -> None:
    # A stored "reassign": F2 moved from b to c; c comes after b in file order and before
    # it would be checked against b's defaults.
    shortcuts = ShortcutMap(SPECS, DEFAULTS, {"c": ("F2",), "b": ("Ctrl+B",)})
    assert shortcuts.effective("c") == ("F2",)
    assert shortcuts.effective("b") == ("Ctrl+B",)


def test_conflicting_overrides_are_dropped_until_none_is_left() -> None:
    shortcuts = ShortcutMap(SPECS, DEFAULTS, {"a": ("F2",), "c": ("Ctrl+A",), "zz": ("X",)})
    # a clashes with b's default F2 and is dropped; then a's default Ctrl+A is back and c
    # clashes with it.
    assert shortcuts.overrides() == {}
    for seq in ("Ctrl+A", "Ctrl+B", "F2"):
        holders = [i for i in ("a", "b", "c") if seq in shortcuts.effective(i)]
        assert len(holders) <= 1


def test_shortcut_persistence(
    make_settings: MakeSettings, action_specs: tuple[ActionSpec, ...]
) -> None:
    settings, store = make_settings()
    ids = [s.id for s in action_specs]
    defaults: dict[str, tuple[str, ...]] = {i: () for i in ids}
    defaults[ids[0]] = ("Ctrl+N",)
    shortcuts = load_shortcuts(settings, action_specs, defaults, str.strip)
    shortcuts.reassign(ids[1], "Ctrl+N")
    save_shortcuts(settings, shortcuts)
    assert store.values[f"keys/{ids[1]}"] == '["Ctrl+N"]'
    assert store.values[f"keys/{ids[0]}"] == "[]"
    again = load_shortcuts(settings, action_specs, defaults, str.strip)
    assert again.overrides() == shortcuts.overrides()
    again.reset_all()
    save_shortcuts(settings, again)
    assert not any(n.startswith("keys/") for n in store.values)


def test_shortcut_save_returns_the_sync_issue_and_recovers(
    make_settings: MakeSettings, action_specs: tuple[ActionSpec, ...]
) -> None:
    settings, store = make_settings()
    ids = [s.id for s in action_specs]
    shortcuts = ShortcutMap(action_specs, {action_id: () for action_id in ids})
    shortcuts.assign(ids[0], ("Ctrl+Alt+Shift+R",))
    store.sync_status = SyncStatus.ACCESS_ERROR

    found = save_shortcuts(settings, shortcuts)

    assert found is not None and found.code == "settings.save_failed"
    store.sync_status = SyncStatus.OK
    assert save_shortcuts(settings, shortcuts) is None


def test_reassign_to_a_full_action_drops_its_oldest_key() -> None:
    shortcuts = ShortcutMap(SPECS, DEFAULTS)
    shortcuts.assign("c", ["F5", "F6", "F7", "F8"])
    assert shortcuts.reassign("c", "F2") == "b"
    assert shortcuts.effective("c") == ("F6", "F7", "F8", "F2")
    assert shortcuts.effective("b") == ("Ctrl+B",)
    assert shortcuts.reassign("c", "F7") is None
    assert shortcuts.effective("c") == ("F6", "F8", "F2", "F7")


def test_defaults_are_never_cut_to_the_cap() -> None:
    many = ("F1", "F2", "F3", "F4", "F5", "F6")
    spec = ActionSpec("m", "g", "l", "", many, "", "window")
    shortcuts = ShortcutMap((spec,), {"m": many})
    assert shortcuts.default("m") == many
    assert shortcuts.effective("m") == many


def test_the_cap_counts_only_keys_the_user_adds() -> None:
    many = ("F1", "F2", "F3", "F4", "F5")
    spec = ActionSpec("m", "g", "l", "", many, "", "window")
    shortcuts = ShortcutMap((spec,), {"m": many})
    for key in ("A", "B", "C", "D", "E"):
        shortcuts.reassign("m", key)
    assert shortcuts.effective("m") == (*many, "B", "C", "D", "E")
    shortcuts.assign("m", (*many, "P", "Q", "R", "S", "T"))
    assert shortcuts.effective("m") == (*many, "Q", "R", "S", "T")
    stored = ShortcutMap((spec,), {"m": many}, {"m": ("F1", "X1", "X2", "X3", "X4", "X5")})
    assert stored.effective("m") == ("F1", "X2", "X3", "X4", "X5")


def test_stored_overrides_are_normalised_and_unparsable_ones_refused(
    make_settings: Callable[..., tuple[Settings, MemoryStore]],
    action_specs: tuple[ActionSpec, ...],
) -> None:
    def normalise(text: str) -> str:
        return {"ctrl+t": "Ctrl+T", "ctrl+alt+q": "Ctrl+Alt+Q"}.get(text, "")

    defaults = {s.id: s.keys for s in action_specs}
    settings, _ = make_settings(
        {
            "keys/session_rename": '["ctrl+t"]',
            "keys/file_exit": '["ctrl+alt+q"]',
            "keys/help_about": '["ctrl+alt+q", "not a key at all"]',
        }
    )
    shortcuts = load_shortcuts(settings, action_specs, defaults, normalise)
    # "ctrl+t" is Ctrl+T, which file_new_session holds: the override is dropped.
    assert shortcuts.effective("session_rename") == defaults["session_rename"]
    assert shortcuts.effective("file_exit") == ("Ctrl+Alt+Q",)
    assert shortcuts.effective("help_about") == defaults["help_about"]
