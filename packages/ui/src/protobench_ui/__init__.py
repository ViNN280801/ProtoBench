"""Qt workbench components. Importing this package alone does not load Qt."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.hosting import (
        MainWindow,
        MemorySettingsStore,
        UiContext,
        create_context,
        create_window,
        create_workspace,
    )

__all__ = [
    "MainWindow",
    "MemorySettingsStore",
    "UiContext",
    "create_context",
    "create_window",
    "create_workspace",
]


def __getattr__(name: str) -> object:
    if name not in __all__:
        raise AttributeError(name)
    from protobench_ui import hosting

    return getattr(hosting, name)
