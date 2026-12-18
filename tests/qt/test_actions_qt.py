"""Actions: key normalisation, defaults, the ActionManager (labels, tooltips, shortcuts)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from protobench.application.shortcuts import ActionSpec, ShortcutMap
from protobench.presentation.actions_qt import (
    ActionManager,
    default_keys,
    native,
    normalise,
)
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def spec_of(ctx: UiContext, action_id: str) -> ActionSpec:
    """The shipped spec of ``action_id``."""
    return next(s for s in ctx.action_specs if s.id == action_id)


@pytest.fixture
def owner(qtbot: QtBot) -> QWidget:
    widget = QWidget()
    qtbot.addWidget(widget)
    return widget


@pytest.fixture
def manager(ui_ctx: UiContext, owner: QWidget) -> ActionManager:
    return ActionManager(ui_ctx.action_specs, ui_ctx.translator, ui_ctx.icons, owner)


def test_normalise_portable_text() -> None:
    assert normalise("ctrl+shift+k") == "Ctrl+Shift+K"
    assert normalise("Ctrl+T") == "Ctrl+T"
    assert normalise("not a key") == ""
    assert normalise("") == ""


def test_native_text_is_non_empty_for_a_key() -> None:
    assert native("Ctrl+T")
    assert native("") == ""


def test_default_keys_are_normalised_and_unique(ui_ctx: UiContext) -> None:
    for spec in ui_ctx.action_specs:
        keys = default_keys(spec)
        assert len(set(keys)) == len(keys)
        assert all(normalise(k) == k for k in keys)


def test_default_keys_add_own_keys_after_standard(ui_ctx: UiContext) -> None:
    spec = spec_of(ui_ctx, "file_new_session")
    keys = default_keys(spec)
    assert "Ctrl+T" in keys
    standard = [
        k.toString(QKeySequence.SequenceFormat.PortableText)
        for k in QKeySequence.keyBindings(QKeySequence.StandardKey.AddTab)
    ]
    assert list(keys[: len(standard)]) == standard[: len(keys)]


def test_default_keys_drop_empty_and_repeated() -> None:
    spec = ActionSpec("x", "file", "action.x", "", ("ctrl+a", "Ctrl+A", "nonsense"), "", "window")
    assert default_keys(spec) == ("Ctrl+A",)


@pytest.mark.parametrize(
    ("action_id", "key"),
    [
        ("file_open_protocol", "Ctrl+O"),
        ("file_save", "Ctrl+S"),
        ("file_save_as", "Ctrl+Shift+S"),
        ("session_disconnect", "Ctrl+K"),
        ("session_reconnect", "Ctrl+Shift+K"),
        ("view_connection_panel", "Ctrl+B"),
        ("view_terminal", "Alt+1"),
        ("view_protocol", "Alt+2"),
        ("view_programs", "Alt+3"),
        ("view_plots", "Alt+4"),
        ("session_clear_exchange", "Ctrl+L"),
        ("program_run", "F5"),
        ("program_pause", "F6"),
        ("program_step", "F10"),
        ("program_stop", "Shift+F5"),
    ],
)
def test_approved_shortcut_defaults(ui_ctx: UiContext, action_id: str, key: str) -> None:
    assert key in default_keys(spec_of(ui_ctx, action_id))


def test_manager_creates_one_action_per_spec(ui_ctx: UiContext, manager: ActionManager) -> None:
    assert set(manager.actions) == {s.id for s in ui_ctx.action_specs}
    for action_id, action in manager.actions.items():
        assert manager[action_id] is action
        assert action.objectName() == f"action_{action_id}"
        assert action.text() == ui_ctx.t(spec_of(ui_ctx, action_id).label_key)


def test_manager_icons_for_every_spec(ui_ctx: UiContext, manager: ActionManager) -> None:
    for action in manager.actions.values():
        assert not action.icon().isNull()


def test_manager_falls_back_to_the_action_id(ui_ctx: UiContext, owner: QWidget) -> None:
    spec = ActionSpec("save", "file", "action.file_save", "", (), "", "window")
    manager = ActionManager((spec,), ui_ctx.translator, ui_ctx.icons, owner)
    assert manager["save"].icon().cacheKey() == ui_ctx.icons.icon("save").cacheKey()


def test_manager_tooltip_shows_first_shortcut(ui_ctx: UiContext, manager: ActionManager) -> None:
    action = manager["file_new_session"]
    assert action.toolTip() == action.text()
    defaults = {s.id: default_keys(s) for s in ui_ctx.action_specs}
    manager.apply_shortcuts(ShortcutMap(ui_ctx.action_specs, defaults))
    first = action.shortcuts()[0].toString(QKeySequence.SequenceFormat.NativeText)
    assert action.toolTip() == f"{action.text()} ({first})"
    assert action.statusTip() == action.text()


def test_manager_apply_shortcuts_binds_overrides(ui_ctx: UiContext, manager: ActionManager) -> None:
    defaults = {s.id: default_keys(s) for s in ui_ctx.action_specs}
    shortcuts = ShortcutMap(ui_ctx.action_specs, defaults)
    shortcuts.assign("file_new_session", ("Ctrl+Alt+N",))
    shortcuts.assign("file_exit", ())
    manager.apply_shortcuts(shortcuts)
    bound = [
        k.toString(QKeySequence.SequenceFormat.PortableText)
        for k in manager["file_new_session"].shortcuts()
    ]
    assert bound == ["Ctrl+Alt+N"]
    assert manager["file_exit"].shortcuts() == []
    assert manager["file_exit"].toolTip() == manager["file_exit"].text()


def test_manager_retranslate_follows_language(ui_ctx: UiContext, manager: ActionManager) -> None:
    before = manager["file_exit"].text()
    ui_ctx.translator.set_language("ru")
    manager.retranslate()
    assert manager["file_exit"].text() == manager.label("file_exit")
    assert manager["file_exit"].text() == ui_ctx.t("action.file_exit")
    assert manager["file_exit"].text() != before


def test_manager_refresh_icons_after_theme_change(
    ui_ctx: UiContext, manager: ActionManager
) -> None:
    old = manager["file_exit"].icon().cacheKey()
    ui_ctx.themes.apply("dark")
    ui_ctx.icons.set_theme(ui_ctx.themes.theme)
    manager.refresh_icons()
    assert manager["file_exit"].icon().cacheKey() != old


def test_every_key_of_actions_toml_is_effective(ui_ctx: UiContext) -> None:
    """Defaults are never cut: each key the file names works (Ctrl+PgUp of session_previous
    was the fifth key on Linux and was lost)."""
    defaults = {s.id: default_keys(s) for s in ui_ctx.action_specs}
    shortcuts = ShortcutMap(ui_ctx.action_specs, defaults)
    for spec in ui_ctx.action_specs:
        for key in spec.keys:
            assert normalise(key) in shortcuts.effective(spec.id), (spec.id, key)


def test_an_imported_profile_is_normalised_and_checked(ui_ctx: UiContext, tmp_path: Path) -> None:
    from protobench.application.shortcut_settings import load_shortcuts
    from protobench.infrastructure.profile_ini import render_ini

    profile = tmp_path / "p.ini"
    profile.write_text(
        render_ini(
            {
                "keys/session_rename": '["ctrl+t"]',
                "keys/file_exit": '["ctrl+alt+shift+q"]',
                "keys/help_about": '["F12", "not a key at all"]',
            }
        ),
        encoding="utf-8",
    )
    ui_ctx.profiles.apply(ui_ctx.profiles.plan_import(profile))
    defaults = {s.id: default_keys(s) for s in ui_ctx.action_specs}
    shortcuts = load_shortcuts(ui_ctx.settings, ui_ctx.action_specs, defaults, normalise)
    # "ctrl+t" is Ctrl+T of file_new_session: no duplicate binding, the override is dropped.
    assert shortcuts.effective("session_rename") == defaults["session_rename"]
    assert shortcuts.owner("Ctrl+T") == "file_new_session"
    assert shortcuts.effective("file_exit") == ("Ctrl+Alt+Shift+Q",)
    assert shortcuts.effective("help_about") == defaults["help_about"]


@pytest.mark.parametrize("text", ["Ctrl+T, zzz", "zzz, Ctrl+T", "zzz"])
def test_a_sequence_qt_reads_only_in_part_is_not_a_key(text: str) -> None:
    assert normalise(text) == ""


def test_a_half_parsed_override_is_refused_as_a_whole(ui_ctx: UiContext) -> None:
    from protobench.application.settings.app_keys import shortcut_key
    from protobench.application.shortcut_settings import load_shortcuts

    ui_ctx.settings.set(shortcut_key("session_rename"), ("Ctrl+T, zzz",))
    ui_ctx.settings.set(shortcut_key("help_about"), ("zzz, Ctrl+T",))
    defaults = {s.id: default_keys(s) for s in ui_ctx.action_specs}
    shortcuts = load_shortcuts(ui_ctx.settings, ui_ctx.action_specs, defaults, normalise)
    assert shortcuts.effective("session_rename") == defaults["session_rename"] != ()
    assert shortcuts.effective("help_about") == defaults["help_about"]


def test_a_stored_override_longer_than_four_keys_is_kept(ui_ctx: UiContext) -> None:
    """An action with five defaults and one key of the user: six stored keys."""
    from protobench.application.settings.app_keys import shortcut_key
    from protobench.application.shortcut_settings import load_shortcuts

    defaults = {s.id: default_keys(s) for s in ui_ctx.action_specs}
    action, keys = max(defaults.items(), key=lambda item: len(item[1]))
    assert len(keys) >= 5
    ui_ctx.settings.set(shortcut_key(action), (*keys, "Ctrl+Alt+F9"))
    shortcuts = load_shortcuts(ui_ctx.settings, ui_ctx.action_specs, defaults, normalise)
    assert shortcuts.effective(action) == (*keys, "Ctrl+Alt+F9")


def bound(action: QAction) -> list[str]:
    return [k.toString(QKeySequence.SequenceFormat.PortableText) for k in action.shortcuts()]


def test_the_main_window_binds_normalised_keys(qtbot: QtBot, ui_ctx: UiContext) -> None:
    """A stored ``ctrl+t`` is Ctrl+T of another action: the window must see the clash and
    keep the defaults, so it has to normalise what it loads."""
    from protobench.application.settings import app_keys
    from protobench.application.settings.app_keys import shortcut_key
    from protobench.presentation.main_window import MainWindow

    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    ui_ctx.settings.set(shortcut_key("session_rename"), ("ctrl+t",))
    defaults = default_keys(spec_of(ui_ctx, "session_rename"))
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    assert bound(window.actions_["session_rename"]) == list(defaults)
    assert "Ctrl+T" in bound(window.actions_["file_new_session"])


def test_the_shortcut_editor_loads_normalised_keys(qtbot: QtBot, ui_ctx: UiContext) -> None:
    from protobench.application.settings.app_keys import shortcut_key
    from protobench.presentation.shortcut_editor import ShortcutEditor

    ui_ctx.settings.set(shortcut_key("session_rename"), ("ctrl+t",))
    ui_ctx.settings.set(shortcut_key("help_about"), ("ctrl+alt+shift+q",))
    editor = ShortcutEditor(ui_ctx)
    qtbot.addWidget(editor)
    defaults = default_keys(spec_of(ui_ctx, "session_rename"))
    assert editor.shortcuts.effective("session_rename") == defaults
    assert editor.shortcuts.effective("help_about") == ("Ctrl+Alt+Shift+Q",)
