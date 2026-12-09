"""Actions: key normalisation, defaults, the ActionManager (labels, tooltips, shortcuts)."""

from __future__ import annotations

import pytest
from PySide6.QtGui import QKeySequence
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


def test_manager_creates_one_action_per_spec(ui_ctx: UiContext, manager: ActionManager) -> None:
    assert set(manager.actions) == {s.id for s in ui_ctx.action_specs}
    for action_id, action in manager.actions.items():
        assert manager[action_id] is action
        assert action.objectName() == f"action_{action_id}"
        assert action.text() == ui_ctx.t(spec_of(ui_ctx, action_id).label_key)


def test_manager_icons_only_for_specs_with_an_icon(
    ui_ctx: UiContext, manager: ActionManager
) -> None:
    for action_id, action in manager.actions.items():
        has_icon = bool(spec_of(ui_ctx, action_id).icon)
        assert action.icon().isNull() is not has_icon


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
