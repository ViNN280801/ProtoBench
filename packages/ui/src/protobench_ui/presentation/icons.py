"""Approved SVG icons tinted from theme and state tokens (icons design S2, S6-S8, T8)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from protobench_ui.application.themes import Theme

Kind = Literal["actions", "marks", "app", "devices"]
DISABLED_MIX = 0.45
MARK_TONES = {
    "connected": "ok",
    "connecting": "accent",
    "disconnected": "muted_text",
    "error": "danger",
    "warning": "warn",
    "timeout": "warn",
    "tx": "accent",
    "rx": "rx",
    "running": "accent",
    "paused": "warn",
    "idle": "muted_text",
    "finished": "ok",
    "valid": "ok",
    "overridden": "prefix",
    "inherited": "muted_text",
}
_SIZES = (16, 24, 32, 48)
_APP_SIZES = (16, 24, 32, 48, 64, 128, 256)
_STATES = tuple(
    (mode, state)
    for mode in (QIcon.Mode.Normal, QIcon.Mode.Active, QIcon.Mode.Selected, QIcon.Mode.Disabled)
    for state in (QIcon.State.Off, QIcon.State.On)
)
_NAME_RE = re.compile(r"[a-z0-9_-]+")


class IconError(ValueError):
    """A missing, invalid or unknown shipped icon resource."""


def mix_colors(text: str, base: str, amount: float = DISABLED_MIX) -> str:
    """Mix two #rrggbb colours, keeping the approved 45 % disabled icon blend."""
    left = [int(text[index : index + 2], 16) for index in (1, 3, 5)]
    right = [int(base[index : index + 2], 16) for index in (1, 3, 5)]
    return "#" + "".join(
        f"{round(a * amount + b * (1 - amount)):02x}" for a, b in zip(left, right, strict=True)
    )


class IconProvider:
    """Strict action, status and application icons with a per-theme render cache."""

    def __init__(self, folder: Path, theme: Theme) -> None:
        self._folder = folder
        self._theme = theme
        self._cache: dict[tuple[Kind, str, str], QIcon] = {}
        self._sources: dict[tuple[Kind, str, bool], str] = {}

    def set_theme(self, theme: Theme) -> None:
        """Use the colours of ``theme`` for newly requested icons."""
        if theme is not self._theme:
            self._theme = theme
            self._cache.clear()

    def _path(self, kind: Kind, name: str, size: int) -> Path:
        if not _NAME_RE.fullmatch(name):
            raise IconError(f"invalid icon name: {name!r}")
        if kind == "devices":
            return self._folder / kind / "24" / f"{name}.svg"
        if kind == "app":
            master = 16 if size <= 16 else 32 if size <= 32 else 64 if size <= 64 else 256
            return self._folder / "app" / f"{name}-{master}.svg"
        master = 16 if size <= 16 else 24
        return self._folder / kind / str(master) / f"{name}.svg"

    def has_file(self, name: str, kind: Kind = "actions") -> bool:
        """Whether the 24 px master (or the app 256 px master) exists."""
        try:
            return self._path(kind, name, 256 if kind == "app" else 24).is_file()
        except IconError:
            return False

    def svg_text(self, name: str, small: bool, kind: Kind = "actions") -> str:
        """Read the independent 16 px drawing or the 24 px action/mark master."""
        size = 16 if small else 24
        path = self._path(kind, name, size)
        try:
            return path.read_text("utf-8")
        except OSError as exc:
            raise IconError(f"missing icon: {kind}/{size}/{name}.svg") from exc

    def splash_svg(self) -> str:
        """The sole source of the splash artwork."""
        try:
            return (self._folder / "app" / "splash.svg").read_text("utf-8")
        except OSError as exc:
            raise IconError("missing icon: app/splash.svg") from exc

    def icon(self, name: str) -> QIcon:
        """An action icon; ``app`` remains an alias of :meth:`app_icon`."""
        return self.app_icon() if name == "app" else self._icon("actions", name)

    def mark(self, name: str) -> QIcon:
        """A one-colour status mark with its evenodd cut-outs preserved."""
        if name not in MARK_TONES:
            raise IconError(f"unknown status mark: {name!r}")
        return self._icon("marks", name)

    def device_icon(self, name: str) -> QIcon:
        """A full-colour device class symbol from its 24 px master."""
        return self._icon("devices", name)

    def app_icon(self) -> QIcon:
        """The application icon from its own 16, 32, 64 and 256 px masters."""
        return self._icon("app", "app")

    def _icon(self, kind: Kind, name: str) -> QIcon:
        theme_id = "" if kind == "app" else self._theme.id
        key = (kind, name, theme_id)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        result = QIcon()
        sizes = _APP_SIZES if kind == "app" else _SIZES
        rendered: dict[tuple[int, str], QPixmap] = {}
        states = ((QIcon.Mode.Normal, QIcon.State.Off),) if kind == "app" else _STATES
        for mode, state in states:
            color = self._color(kind, name, mode, state)
            for size in sizes:
                pixmap_key = (size, color)
                if pixmap_key not in rendered:
                    rendered[pixmap_key] = self._render(kind, name, size, color)
                result.addPixmap(rendered[pixmap_key], mode, state)
        if result.isNull():
            raise IconError(f"invalid icon: {kind}/{name}")
        self._cache[key] = result
        return result

    def _color(self, kind: Kind, name: str, mode: QIcon.Mode, state: QIcon.State) -> str:
        if kind in ("app", "devices"):
            return ""
        if kind == "marks":
            return self._theme.colors[MARK_TONES[name]]
        if mode == QIcon.Mode.Disabled:
            return mix_colors(self._theme.colors["text"], self._theme.colors["base"])
        if mode == QIcon.Mode.Selected:
            return self._theme.colors["highlighted_text"]
        if state == QIcon.State.On:
            return self._theme.colors["accent"]
        return self._theme.colors["text"]

    def _render(self, kind: Kind, name: str, size: int, color: str) -> QPixmap:
        # Keep only untinted masters across theme changes, scoped to this resource folder.
        small = size <= 16 and kind != "devices"
        key = (kind, name, small)
        if key not in self._sources:
            self._sources[key] = self.svg_text(name, small, kind)
        source = self._sources[key].replace("currentColor", color)
        renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
        if not renderer.isValid():
            raise IconError(f"invalid SVG: {kind}/{name} at {size}px")
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        return pixmap
