"""Applies a theme: ``QPalette`` + one QSS built from the tokens (product spec 14.7)."""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

from protobench.application.themes import BaseTokens, Theme, resolve

_ROLES: tuple[tuple[QPalette.ColorRole, str], ...] = (
    (QPalette.ColorRole.Window, "window"),
    (QPalette.ColorRole.WindowText, "window_text"),
    (QPalette.ColorRole.Base, "base"),
    (QPalette.ColorRole.AlternateBase, "alt_base"),
    (QPalette.ColorRole.Text, "text"),
    (QPalette.ColorRole.Button, "button"),
    (QPalette.ColorRole.ButtonText, "button_text"),
    (QPalette.ColorRole.Highlight, "highlight"),
    (QPalette.ColorRole.HighlightedText, "highlighted_text"),
    (QPalette.ColorRole.ToolTipBase, "base"),
    (QPalette.ColorRole.ToolTipText, "text"),
    (QPalette.ColorRole.PlaceholderText, "placeholder_text"),
    (QPalette.ColorRole.Link, "accent"),
    (QPalette.ColorRole.BrightText, "danger"),
)
_DISABLED = (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText)


def build_palette(colors: Mapping[str, str]) -> QPalette:
    """``QPalette`` of a theme; disabled text uses ``disabled_text`` (UX95)."""
    palette = QPalette()
    for role, token in _ROLES:
        palette.setColor(role, QColor(colors[token]))
    for role in _DISABLED:
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors["disabled_text"]))
    return palette


def build_stylesheet(colors: Mapping[str, str], base: BaseTokens) -> str:
    """One QSS: input borders at 3:1 (``ctl``) and a visible focus ring."""
    c = colors
    return (
        "QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, "
        "QKeySequenceEdit, QListWidget, QTreeWidget, QTableWidget {"
        f" border: 1px solid {c['ctl']}; border-radius: {base.radius_px}px; }}\n"
        "QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, "
        "QSpinBox:focus, QDoubleSpinBox:focus, QListWidget:focus, QTreeWidget:focus, "
        "QTableWidget:focus {"
        f" border: {base.focus_px}px solid {c['highlight']}; }}\n"
        f"QPushButton:focus, QToolButton:focus, QCheckBox:focus, QRadioButton:focus {{"
        f" outline: {base.focus_px}px solid {c['highlight']}; }}\n"
        f'QLineEdit[invalid="true"] {{ border: 2px solid {c["danger"]}; }}\n'
        f'QPushButton[role="send"]:enabled {{ background: {c["highlight"]};'
        f"color: {c['highlighted_text']}; padding:3px 12px; border-radius:{base.radius_px}px; }}\n"
        f'QLabel[role="muted"] {{ color: {c["muted_text"]}; }}\n'
        f'QLabel[role="danger"] {{ color: {c["danger"]}; }}\n'
        f'QFrame[role="banner"] {{ background: {c["danger_bg"]}; border: 1px solid {c["danger"]};'
        f" border-radius: {base.radius_px}px; }}\n"
        f'QFrame[role="card"] {{ background: {c["base"]}; border: 1px solid {c["border"]};'
        f" border-radius: {base.radius_px}px; }}\n"
        f'QFrame[role="rail"] {{ background: {c["base"]};'
        f" border-right: 1px solid {c['border']}; }}\n"
        f"QToolButton:checked {{ background: {c['highlight_soft']}; }}\n"
    )


def os_prefers_dark() -> bool:
    """True when the OS colour scheme is dark (Qt 6.5+ style hints)."""
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


class ThemeManager(QObject):
    """Holds the themes, applies the chosen one and follows the OS for ``system``."""

    changed = Signal()

    def __init__(self, themes: Mapping[str, Theme], base: BaseTokens) -> None:
        super().__init__()
        self._themes = dict(themes)
        self._base = base
        self._choice = "system"
        self._theme = self._themes["light"]
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._on_os_scheme)

    @property
    def choice(self) -> str:
        """The chosen theme id (may be ``system``)."""
        return self._choice

    @property
    def theme(self) -> Theme:
        """The concrete theme in use."""
        return self._theme

    @property
    def base(self) -> BaseTokens:
        """Shared tokens."""
        return self._base

    def apply(self, choice: str) -> None:
        """Apply ``choice`` to the application and emit :attr:`changed`."""
        concrete = resolve(choice, os_prefers_dark())
        if concrete not in self._themes:
            choice, concrete = "system", resolve("system", os_prefers_dark())
        self._choice = choice
        self._theme = self._themes[concrete]
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyle("Fusion")
            app.setPalette(build_palette(self._theme.colors))
            app.setStyleSheet(build_stylesheet(self._theme.colors, self._base))
        self.changed.emit()

    def _on_os_scheme(self, _scheme: Qt.ColorScheme) -> None:
        if self._choice == "system":
            self.apply("system")
