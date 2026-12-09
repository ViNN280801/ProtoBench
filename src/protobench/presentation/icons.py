"""Icon lookup: one API for every icon, real SVGs drop in later (icons design S6-S8).

``icon(name)`` reads ``resources/icons/<name>.svg`` (24 grid) and ``<name>-16.svg`` (the
separate 16 px drawing, S2) when they exist, replaces ``currentColor`` with the theme token
for the state (normal = ``text``, disabled = ``disabled_text``, checked = ``accent``, S7)
and renders them with QtSvg. Until the designer's files are approved, a neutral placeholder
(a rounded square outline) stands in for every missing file. Cache per theme and name.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from protobench.application.themes import Theme

PLACEHOLDER_24 = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linejoin="round">'
    '<rect x="5" y="5" width="14" height="14" rx="2"/></svg>'
)
PLACEHOLDER_16 = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
    'stroke="currentColor" stroke-width="1.5" stroke-linejoin="round">'
    '<rect x="3.75" y="3.75" width="8.5" height="8.5" rx="1.5"/></svg>'
)
_SIZES = (16, 24, 32, 48)
_STATES: tuple[tuple[QIcon.Mode, QIcon.State, str], ...] = (
    (QIcon.Mode.Normal, QIcon.State.Off, "text"),
    (QIcon.Mode.Active, QIcon.State.Off, "text"),
    (QIcon.Mode.Selected, QIcon.State.Off, "highlighted_text"),
    (QIcon.Mode.Disabled, QIcon.State.Off, "disabled_text"),
    (QIcon.Mode.Normal, QIcon.State.On, "accent"),
)


class IconProvider:
    """Themed icons by name."""

    def __init__(self, folder: Path, theme: Theme) -> None:
        self._folder = folder
        self._theme = theme
        self._cache: dict[str, QIcon] = {}

    def set_theme(self, theme: Theme) -> None:
        """Use the colours of ``theme`` from now on."""
        if theme is not self._theme:
            self._theme = theme
            self._cache.clear()

    def has_file(self, name: str) -> bool:
        """True when the designer's SVG for ``name`` exists."""
        return (self._folder / f"{name}.svg").is_file()

    def svg_text(self, name: str, small: bool) -> str:
        """SVG source of ``name`` for 16 px (``small``) or larger sizes; placeholder if absent."""
        files = (f"{name}-16.svg", f"{name}.svg") if small else (f"{name}.svg",)
        for file_name in files:
            path = self._folder / file_name
            if path.is_file():
                return path.read_text("utf-8")
        return PLACEHOLDER_16 if small else PLACEHOLDER_24

    def icon(self, name: str) -> QIcon:
        """The themed icon ``name``."""
        cached = self._cache.get(name)
        if cached is not None:
            return cached
        result = QIcon()
        for mode, state, token in _STATES:
            color = self._theme.colors[token]
            for size in _SIZES:
                result.addPixmap(self._render(name, size, color), mode, state)
        self._cache[name] = result
        return result

    def _render(self, name: str, size: int, color: str) -> QPixmap:
        source = self.svg_text(name, size <= 16).replace("currentColor", color)
        renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        return pixmap
