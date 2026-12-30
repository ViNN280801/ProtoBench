"""A host may reuse its context after destroying a workbench on the settings page."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from protobench_ui import create_context, create_window
from protobench_ui.application.settings import app_keys as keys
from protobench_ui.presentation.settings_window import SettingsWindow


@pytest.mark.parametrize("change", ["theme", "language", "shortcut"])
def test_reuse_context_after_deleting_inline_settings(qapp: QApplication, change: str) -> None:
    ctx = create_context(language="en", theme="light")
    geometry = ctx.settings.get(keys.SETTINGS_GEOMETRY)
    window = create_window(ctx)
    window.open_settings("keys")
    panel = window.findChild(SettingsWindow, "inline_settings")
    assert panel is not None
    window.shutdown()
    window.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert ctx.settings.get(keys.SETTINGS_GEOMETRY) == geometry
    if change == "theme":
        ctx.settings.set(keys.THEME, "dark")
    elif change == "language":
        ctx.translator.set_language("ru")
    else:
        ctx.settings.set(keys.shortcut_key("file_new_session"), ("Ctrl+Alt+T",))
    reopened = create_window(ctx)
    try:
        reopened.open_settings("keys")
        assert reopened.findChild(SettingsWindow, "inline_settings") is not None
    finally:
        reopened.shutdown()
        reopened.deleteLater()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
