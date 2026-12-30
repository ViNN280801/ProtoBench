"""Hosted widgets keep the workbench palette while the host keeps its own."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

from protobench_ui import create_context, create_window, create_workspace
from protobench_ui.application.settings import app_keys as keys
from protobench_ui.application.themes import THEME_ORDER


@pytest.mark.parametrize("embedded", [True, False])
def test_hosted_palette_reaches_title_and_fields(qapp: QApplication, embedded: bool) -> None:
    host = QWidget()
    layout = QVBoxLayout(host)
    sibling = QLineEdit(host)
    layout.addWidget(sibling)
    # Qt applies the host stylesheet to child widgets on their first polish.
    host.ensurePolished()
    original = (qapp.palette(), host.palette(), sibling.palette())
    context = create_context(theme="light")
    if embedded:
        window = create_workspace(context, host)
        layout.addWidget(window)
        top = host
    else:
        window = create_window(context)
        top = window
    top.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    top.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    try:
        top.show()
        window.actions_["view_protocol"].trigger()
        assert window.desktop is not None
        heading = window.desktop.title
        field = window.tab_for(window.sessions.sessions[0]).protocol.filter
        role = QPalette.ColorRole
        for name in THEME_ORDER:
            context.settings.set(keys.THEME, name)
            qapp.processEvents()
            colors = context.themes.theme.colors
            assert heading.palette().color(role.WindowText).name() == colors["window_text"]
            assert field.palette().color(role.Text).name() == colors["text"]
            assert field.palette().color(role.PlaceholderText).name() == colors["placeholder_text"]
            assert field.palette().color(role.Highlight).name() == colors["highlight"]
            assert field.palette().color(role.HighlightedText).name() == colors["highlighted_text"]
            field.setEnabled(False)
            assert field.palette().color(role.Text).name() == colors["disabled_text"]
            field.setEnabled(True)
            assert (qapp.palette(), host.palette(), sibling.palette()) == original
    finally:
        window.shutdown()
        window.deleteLater()
        host.deleteLater()
