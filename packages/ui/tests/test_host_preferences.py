"""A host may import a profile before showing its first workbench."""

import pytest
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from protobench_ui import create_context, create_window, create_workspace
from protobench_ui.application.settings import app_keys as keys


@pytest.mark.parametrize("embedded", [True, False])
def test_pending_settings_apply_before_first_view(qtbot: QtBot, embedded: bool) -> None:
    context = create_context(language="en", theme="light")
    before = context.icons.icon("session-new").pixmap(24).toImage()
    context.settings.set(keys.language_key("en"), "ru")
    context.settings.set(keys.THEME, "dark")
    host = QWidget()
    qtbot.addWidget(host)
    window = create_workspace(context, host) if embedded else create_window(context)
    try:
        assert context.translator.language == "ru"
        assert context.themes.choice == "dark"
        assert context.icons.icon("session-new").pixmap(24).toImage() != before
        assert window.actions_["file_new_session"].text() == context.t("action.file_new_session")
    finally:
        window.shutdown()
        window.deleteLater()
