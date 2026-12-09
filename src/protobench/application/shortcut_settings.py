"""Persistence of shortcut overrides through the settings facade."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from protobench.application.settings.app_keys import shortcut_key
from protobench.application.settings.facade import Settings
from protobench.application.shortcuts import ActionSpec, ShortcutMap


def load_shortcuts(
    settings: Settings, specs: Iterable[ActionSpec], defaults: Mapping[str, tuple[str, ...]]
) -> ShortcutMap:
    """Defaults plus the overrides stored in ``settings`` (absent key = defaults)."""
    spec_list = tuple(specs)
    overrides = {
        s.id: settings.get(shortcut_key(s.id))
        for s in spec_list
        if settings.has(shortcut_key(s.id))
    }
    return ShortcutMap(spec_list, defaults, overrides)


def save_shortcuts(settings: Settings, shortcuts: ShortcutMap) -> None:
    """Store the overrides of ``shortcuts``; actions back at their defaults lose their key."""
    overrides = shortcuts.overrides()
    for action_id in shortcuts.action_ids():
        key = shortcut_key(action_id)
        if action_id in overrides:
            settings.set(key, overrides[action_id])
        else:
            settings.reset(key)
    settings.sync()
