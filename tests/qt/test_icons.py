"""IconProvider: SVG lookup, placeholder, theme colours per state, cache."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon

from protobench.application.themes import Theme
from protobench.presentation.context import UiContext
from protobench.presentation.icons import PLACEHOLDER_16, PLACEHOLDER_24, IconProvider

pytestmark = pytest.mark.qt

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
    '<rect width="24" height="24" fill="currentColor"/></svg>'
)


def themes_of(ui_ctx: UiContext) -> tuple[Theme, Theme]:
    """The light and the dark theme."""
    ui_ctx.themes.apply("light")
    light = ui_ctx.themes.theme
    ui_ctx.themes.apply("dark")
    dark = ui_ctx.themes.theme
    return light, dark


def pixel(icon: QIcon, mode: QIcon.Mode, state: QIcon.State, size: int = 24) -> QColor:
    """Colour of the centre pixel of the rendered icon."""
    image = icon.pixmap(QSize(size, size), mode, state).toImage()
    return image.pixelColor(size // 2, size // 2)


def test_svg_text_placeholder_when_no_file(ui_ctx: UiContext, tmp_path: Path) -> None:
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    assert not provider.has_file("missing")
    assert provider.svg_text("missing", small=False) == PLACEHOLDER_24
    assert provider.svg_text("missing", small=True) == PLACEHOLDER_16


def test_svg_text_prefers_small_drawing(ui_ctx: UiContext, tmp_path: Path) -> None:
    (tmp_path / "x.svg").write_text("big", "utf-8")
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    assert provider.has_file("x")
    assert provider.svg_text("x", small=False) == "big"
    assert provider.svg_text("x", small=True) == "big"
    (tmp_path / "x-16.svg").write_text("small", "utf-8")
    assert provider.svg_text("x", small=True) == "small"
    assert provider.svg_text("x", small=False) == "big"


def test_small_only_file_is_not_used_for_large(ui_ctx: UiContext, tmp_path: Path) -> None:
    (tmp_path / "y-16.svg").write_text("small", "utf-8")
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    assert not provider.has_file("y")
    assert provider.svg_text("y", small=False) == PLACEHOLDER_24


def test_icon_colours_follow_state_tokens(ui_ctx: UiContext, tmp_path: Path) -> None:
    (tmp_path / "solid.svg").write_text(SVG, "utf-8")
    light, _dark = themes_of(ui_ctx)
    icon = IconProvider(tmp_path, light).icon("solid")
    colors = light.colors
    assert pixel(icon, QIcon.Mode.Normal, QIcon.State.Off).name() == colors["text"].lower()
    assert pixel(icon, QIcon.Mode.Disabled, QIcon.State.Off).name() == (
        colors["disabled_text"].lower()
    )
    assert pixel(icon, QIcon.Mode.Normal, QIcon.State.On).name() == colors["accent"].lower()
    assert pixel(icon, QIcon.Mode.Selected, QIcon.State.Off).name() == (
        colors["highlighted_text"].lower()
    )


def test_placeholder_is_drawn_when_file_missing(ui_ctx: UiContext, tmp_path: Path) -> None:
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    icon = provider.icon("nothing")
    assert not icon.isNull()
    image = icon.pixmap(QSize(24, 24)).toImage()
    opaque = [(x, y) for x in range(24) for y in range(24) if image.pixelColor(x, y).alpha() > 200]
    assert opaque
    assert image.pixelColor(12, 12).alpha() == 0


def test_icon_is_cached_and_set_theme_clears(ui_ctx: UiContext, tmp_path: Path) -> None:
    (tmp_path / "solid.svg").write_text(SVG, "utf-8")
    light, dark = themes_of(ui_ctx)
    provider = IconProvider(tmp_path, light)
    first = provider.icon("solid")
    assert provider.icon("solid") is first
    provider.set_theme(light)
    assert provider.icon("solid") is first
    provider.set_theme(dark)
    fresh = provider.icon("solid")
    assert fresh is not first
    assert pixel(fresh, QIcon.Mode.Normal, QIcon.State.Off).name() == dark.colors["text"].lower()


def test_context_icons_provide_every_action_icon(ui_ctx: UiContext) -> None:
    for spec in ui_ctx.action_specs:
        if spec.icon:
            assert not ui_ctx.icons.icon(spec.icon).isNull()
