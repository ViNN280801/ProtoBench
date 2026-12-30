"""Persistence of shortcut overrides through the settings facade."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from protobench_ui.application.settings.app_keys import shortcut_key
from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.shortcuts import ActionSpec, ShortcutMap
from protobench_core.validation import Issue


type Normaliser = Callable[[str], str]
"""Key sequence text to its portable form; empty when the text is not a key sequence."""


def load_shortcuts(
    settings: Settings,
    specs: Iterable[ActionSpec],
    defaults: Mapping[str, tuple[str, ...]],
    normalise: Normaliser,
) -> ShortcutMap:
    """Defaults plus the overrides stored in ``settings`` (absent key = defaults).

    Stored and imported text is passed through ``normalise`` so that ``ctrl+t`` and
    ``Ctrl+T`` are one key for the conflict check; an override with a sequence that cannot
    be parsed is refused as a whole (the action keeps its defaults).
    """
    spec_list = tuple(specs)
    overrides: dict[str, tuple[str, ...]] = {}
    for spec in spec_list:
        key = shortcut_key(spec.id)
        if not settings.has(key):
            continue
        stored = settings.get(key)
        clean = tuple(normalise(seq) for seq in stored)
        if all(clean):
            overrides[spec.id] = clean
    return ShortcutMap(spec_list, defaults, overrides)


def save_shortcuts(settings: Settings, shortcuts: ShortcutMap) -> Issue | None:
    """Store the overrides and return the sync issue; default actions lose their key."""
    overrides = shortcuts.overrides()
    for action_id in shortcuts.action_ids():
        key = shortcut_key(action_id)
        if action_id in overrides:
            settings.set(key, overrides[action_id])
        else:
            settings.reset(key)
    return settings.sync()
