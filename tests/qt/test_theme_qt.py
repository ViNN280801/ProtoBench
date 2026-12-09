"""ThemeManager, palette and stylesheet built from the theme tokens."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.application.themes import THEME_ORDER
from protobench.presentation import theme_qt
from protobench.presentation.context import UiContext
from protobench.presentation.theme_qt import build_palette, build_stylesheet

pytestmark = pytest.mark.qt


def test_palette_uses_tokens(ui_ctx: UiContext) -> None:
    colors = ui_ctx.themes.theme.colors
    palette = build_palette(colors)
    assert palette.color(QPalette.ColorRole.Window) == QColor(colors["window"])
    assert palette.color(QPalette.ColorRole.Highlight) == QColor(colors["highlight"])
    assert palette.color(QPalette.ColorRole.PlaceholderText) == QColor(colors["placeholder_text"])
    disabled = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
    assert disabled == QColor(colors["disabled_text"])
    assert palette.color(QPalette.ColorRole.ButtonText) == QColor(colors["button_text"])


def test_stylesheet_has_borders_focus_and_roles(ui_ctx: UiContext) -> None:
    colors = ui_ctx.themes.theme.colors
    sheet = build_stylesheet(colors, ui_ctx.themes.base)
    assert f"border: 1px solid {colors['ctl']}" in sheet
    assert f"{ui_ctx.themes.base.focus_px}px solid {colors['highlight']}" in sheet
    assert f'QLabel[role="muted"] {{ color: {colors["muted_text"]}; }}' in sheet
    assert 'QFrame[role="banner"]' in sheet
    assert 'QFrame[role="card"]' in sheet


@pytest.mark.parametrize("choice", ["light", "dark", "ocean", "nord"])
def test_apply_sets_application_palette_and_style(ui_ctx: UiContext, choice: str) -> None:
    ui_ctx.themes.apply(choice)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    assert ui_ctx.themes.choice == choice
    window = ui_ctx.themes.theme.colors["window"]
    assert app.palette().color(QPalette.ColorRole.Window) == QColor(window)
    assert app.styleSheet() == build_stylesheet(ui_ctx.themes.theme.colors, ui_ctx.themes.base)


def test_apply_emits_changed(ui_ctx: UiContext, qtbot: QtBot) -> None:
    with qtbot.waitSignal(ui_ctx.themes.changed, timeout=1000):
        ui_ctx.themes.apply("dark")


def test_unknown_choice_falls_back_to_system(
    ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(theme_qt, "os_prefers_dark", lambda: True)
    ui_ctx.themes.apply("no-such-theme")
    assert ui_ctx.themes.choice == "system"
    assert ui_ctx.themes.theme.id == "dark"


@pytest.mark.parametrize(("dark", "expected"), [(True, "dark"), (False, "light")])
def test_system_follows_the_os(
    ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch, dark: bool, expected: str
) -> None:
    monkeypatch.setattr(theme_qt, "os_prefers_dark", lambda: dark)
    ui_ctx.themes.apply("system")
    assert ui_ctx.themes.theme.id == expected


def test_os_scheme_change_reapplies_only_for_system(
    ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    monkeypatch.setattr(theme_qt, "os_prefers_dark", lambda: False)
    ui_ctx.themes.apply("system")
    monkeypatch.setattr(theme_qt, "os_prefers_dark", lambda: True)
    with qtbot.waitSignal(ui_ctx.themes.changed, timeout=1000):
        ui_ctx.themes._on_os_scheme(Qt.ColorScheme.Dark)
    assert ui_ctx.themes.theme.id == "dark"
    ui_ctx.themes.apply("light")
    seen: list[int] = []
    ui_ctx.themes.changed.connect(lambda: seen.append(1))
    ui_ctx.themes._on_os_scheme(Qt.ColorScheme.Dark)
    assert seen == []
    assert ui_ctx.themes.theme.id == "light"


def test_os_prefers_dark_returns_bool() -> None:
    assert isinstance(theme_qt.os_prefers_dark(), bool)


def test_every_theme_has_a_file_except_system(ui_ctx: UiContext) -> None:
    for theme_id in THEME_ORDER:
        if theme_id != "system":
            ui_ctx.themes.apply(theme_id)
            assert ui_ctx.themes.theme.id == theme_id
