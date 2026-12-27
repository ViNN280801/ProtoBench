"""Avoid unnecessary global style work while keeping live controls in sync."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLineEdit
from pytestqt.qtbot import QtBot

from protobench.presentation import theme_qt
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


class TrackedEditor(QLineEdit):
    style_changes = 0

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.StyleChange:
            self.style_changes += 1
        super().changeEvent(event)


def test_equivalent_theme_keeps_widget_style(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(theme_qt, "os_prefers_dark", lambda: False)
    editor = TrackedEditor()
    qtbot.addWidget(editor)
    editor.show()
    before = editor.style_changes
    ui_ctx.themes.apply("system")
    assert ui_ctx.themes.choice == "system"
    assert ui_ctx.themes.theme.id == "light"
    assert editor.style_changes == before


def test_theme_roundtrip_preserves_editor_state(qtbot: QtBot, ui_ctx: UiContext) -> None:
    editor = TrackedEditor()
    qtbot.addWidget(editor)
    editor.setText("abcdef")
    editor.setSelection(2, 3)
    editor.show()
    for choice in ("lagoon", "dark", "light"):
        before = editor.style_changes
        ui_ctx.themes.apply(choice)
        QApplication.processEvents()
        colors = ui_ctx.themes.theme.colors
        assert editor.style_changes > before
        assert editor.selectedText() == "cde"
        assert editor.palette().color(QPalette.ColorRole.Base) == QColor(colors["base"])
        assert editor.palette().color(QPalette.ColorRole.Text) == QColor(colors["text"])
