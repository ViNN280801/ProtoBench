"""Applies a theme: ``QPalette`` + one QSS built from the tokens (product spec 14.7)."""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QProxyStyle,
    QSpinBox,
    QStyle,
    QStyleOption,
    QStyleOptionComplex,
    QWidget,
)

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


def build_stylesheet(colors: Mapping[str, str], base: BaseTokens, *, theme_id: str = "") -> str:
    """One QSS: input borders at 3:1 (``ctl``) and a visible focus ring."""
    c = colors
    extra = _lagoon_stylesheet(c, base) if theme_id == "lagoon" else ""
    controls = "" if extra else "QComboBox, QSpinBox, QDoubleSpinBox, "
    focus = "" if extra else "QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, "
    return (
        f"QLineEdit, QPlainTextEdit, QTextEdit, {controls}"
        "QKeySequenceEdit, QListWidget, QTreeWidget, QTableWidget {"
        f" border: 1px solid {c['ctl']}; border-radius: {base.radius_px}px; }}\n"
        f"QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, {focus}"
        "QListWidget:focus, QTreeWidget:focus, "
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
        f"QToolButton:checked {{ background: {c['highlight_soft']}; }}\n" + extra
    )


def _lagoon_stylesheet(c: Mapping[str, str], base: BaseTokens) -> str:
    """Soft panels, compact controls and a distinct primary action."""
    radius = base.radius_px * 2
    pill = radius + base.radius_px
    return f"""
QMainWindow, QDialog {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0.4,
        stop:0 {c["ok_bg"]}, stop:0.56 {c["window"]}, stop:1 #ebebff);
}}
QFrame[role="card"], QFrame[role="rail"] {{
    background: {c["base"]};
    border: 1px solid {c["border"]};
    border-radius: {2 * radius}px;
}}
QPushButton {{
    background: {c["button"]};
    color: {c["button_text"]};
    border: 1px solid {c["border"]};
    border-radius: {pill}px;
    padding: 5px 11px;
}}
QPushButton:focus {{
    outline: none;
    border: {base.focus_px}px solid {c["highlight"]};
    padding: 4px 10px;
}}
QPushButton#open_device_catalog {{
    padding: 2px 10px;
}}
QPushButton#open_device_catalog:focus {{
    padding: 1px 9px;
}}
QPushButton:enabled:hover, QToolButton:enabled:hover {{
    border-color: {c["highlight"]};
    background: {c["alt_base"]};
}}
QPushButton:enabled:pressed, QPushButton:enabled:checked, QToolButton:checked {{
    color: {c["accent"]};
    background: {c["highlight_soft"]};
    border-color: {c["accent"]};
}}
QPushButton[role="send"]:enabled, QPushButton:default:enabled {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0.5,
        stop:0 {c["accent"]}, stop:1 {c["tx"]});
    color: {c["highlighted_text"]};
    border: 1px solid transparent;
    padding: 5px 13px;
    border-radius: {pill}px;
}}
QPushButton[role="send"]:enabled:focus, QPushButton:default:enabled:focus {{
    outline: none;
    border: {base.focus_px}px solid {c["window_text"]};
    padding: 4px 12px;
}}
QPushButton[role="send"]:enabled:hover, QPushButton:default:enabled:hover {{
    background: {c["accent"]};
}}
QPushButton:disabled {{
    background: {c["alt_base"]};
    color: {c["disabled_text"]};
}}
QLineEdit {{
    background: {c["base"]};
    border-radius: {radius}px;
    padding: 4px 7px;
}}
QComboBox QAbstractItemView {{
    border: 1px solid {c["ctl"]};
    selection-background-color: {c["highlight"]};
    selection-color: {c["highlighted_text"]};
    background: {c["base"]};
}}
QComboBox QLineEdit, QAbstractSpinBox QLineEdit {{
    background: transparent;
    border: none;
    padding: 0;
}}
QTableView, QListWidget, QTreeWidget, QPlainTextEdit, QTextEdit {{
    background: {c["base"]};
    alternate-background-color: {c["alt_base"]};
    gridline-color: {c["grid"]};
    border: 1px solid {c["border"]};
    border-radius: {radius}px;
}}
QTableView:focus, QListWidget:focus, QTreeWidget:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
}}
QHeaderView::section {{
    background: {c["alt_base"]};
    color: {c["muted_text"]};
    padding: 4px;
    border: none;
    border-bottom: 1px solid {c["border"]};
}}
QTabBar::tab {{
    background: transparent;
    color: {c["muted_text"]};
    padding: 5px 10px;
    border-radius: {pill}px;
}}
QTabBar::tab:selected, QTabBar::tab:hover {{
    background: {c["highlight_soft"]};
    color: {c["accent"]};
}}
QTabBar#searchModes {{
    background: {c["base"]};
    border-radius: {pill}px;
}}
QTabBar#searchModes::tab:selected {{
    background: {c["accent"]};
    color: {c["highlighted_text"]};
}}
QTabBar::tab:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: {5 - base.focus_px}px {10 - base.focus_px}px;
}}
"""


_CC = QStyle.ComplexControl
_SC = QStyle.SubControl
_CT = QStyle.ContentsType
_STEP_WIDTH = 24


def _steppers(widget: QWidget | None) -> bool:
    return (
        isinstance(widget, (QSpinBox, QDoubleSpinBox))
        and widget.buttonSymbols() != QAbstractSpinBox.ButtonSymbols.NoButtons
    )


class _ControlStyle(QProxyStyle):
    """Paint native controls using the same rectangles Qt uses for input and editing."""

    def __init__(self, colors: Mapping[str, str]) -> None:
        super().__init__("Fusion")
        self._colors = colors

    def sizeFromContents(
        self,
        kind: QStyle.ContentsType,
        option: QStyleOption,
        size: QSize,
        /,
        widget: QWidget | None = None,
    ) -> QSize:
        result = self.baseStyle().sizeFromContents(kind, option, size, widget)
        if kind == _CT.CT_ComboBox and isinstance(widget, QComboBox):
            result += QSize(10, 5)
        elif kind == _CT.CT_SpinBox and _steppers(widget):
            result += QSize(2 * _STEP_WIDTH - 12, 7)
        return result

    def subControlRect(
        self,
        control: QStyle.ComplexControl,
        option: QStyleOptionComplex,
        part: QStyle.SubControl,
        /,
        widget: QWidget | None = None,
    ) -> QRect:
        if control == _CC.CC_SpinBox and _steppers(widget) and widget is not None:
            bounds = widget.rect()
            if part == _SC.SC_SpinBoxEditField:
                return bounds.adjusted(_STEP_WIDTH, 2, -_STEP_WIDTH, -2)
            if part in (_SC.SC_SpinBoxUp, _SC.SC_SpinBoxDown):
                x = bounds.width() - _STEP_WIDTH if part == _SC.SC_SpinBoxUp else 0
                button = QRect(x, 0, _STEP_WIDTH, bounds.height())
                return self.visualRect(widget.layoutDirection(), bounds, button)
        if control == _CC.CC_ComboBox and isinstance(widget, QComboBox):
            bounds = widget.rect()
            if part == _SC.SC_ComboBoxEditField:
                field = bounds.adjusted(7, 2, -_STEP_WIDTH, -2)
                return self.visualRect(widget.layoutDirection(), bounds, field)
            if part == _SC.SC_ComboBoxArrow:
                arrow = bounds.adjusted(bounds.width() - _STEP_WIDTH, 0, 0, 0)
                return self.visualRect(widget.layoutDirection(), bounds, arrow)
        return self.baseStyle().subControlRect(control, option, part, widget)

    def drawComplexControl(
        self,
        control: QStyle.ComplexControl,
        option: QStyleOptionComplex,
        painter: QPainter,
        /,
        widget: QWidget | None = None,
    ) -> None:
        parts: tuple[QStyle.SubControl, ...]
        if control == _CC.CC_ComboBox and isinstance(widget, QComboBox):
            parts = (_SC.SC_ComboBoxArrow,)
        elif control == _CC.CC_SpinBox and _steppers(widget) and widget is not None:
            parts = (_SC.SC_SpinBoxDown, _SC.SC_SpinBoxUp)
        else:
            super().drawComplexControl(control, option, painter, widget)
            return
        c = self._colors
        focus = widget.hasFocus()
        edge = c["highlight"] if focus or widget.underMouse() else c["ctl"]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(edge), 2 if focus else 1))
        painter.setBrush(QColor(c["base"] if widget.isEnabled() else c["alt_base"]))
        inset = 1.0 if focus else 0.5
        painter.drawRoundedRect(QRectF(widget.rect()).adjusted(inset, inset, -inset, -inset), 8, 8)
        for part in parts:
            rect = self.subControlRect(control, option, part, widget)
            self._indicator(painter, widget, part, rect)
        painter.restore()

    def _indicator(
        self, painter: QPainter, widget: QWidget, part: QStyle.SubControl, rect: QRect
    ) -> None:
        enabled = widget.isEnabled()
        if isinstance(widget, (QSpinBox, QDoubleSpinBox)) and not widget.wrapping():
            if part == _SC.SC_SpinBoxUp:
                enabled = enabled and widget.value() < widget.maximum()
            else:
                enabled = enabled and widget.value() > widget.minimum()
        ink = self._colors["accent" if enabled else "disabled_text"]
        pen = QPen(QColor(ink), 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        center = QRectF(rect).center()
        if isinstance(widget, QComboBox):
            tip = center + QPointF(0, 2)
            painter.drawLine(center + QPointF(-4, -2), tip)
            painter.drawLine(tip, center + QPointF(4, -2))
        else:
            painter.drawLine(center + QPointF(-4, 0), center + QPointF(4, 0))
            if part == _SC.SC_SpinBoxUp:
                painter.drawLine(center + QPointF(0, -4), center + QPointF(0, 4))


def _install_style(app: QApplication, theme: Theme) -> None:
    if theme.id == "lagoon":
        if not isinstance(app.style(), _ControlStyle):
            app.setStyle(_ControlStyle(theme.colors))
    elif isinstance(app.style(), _ControlStyle) or app.style().name().casefold() != "fusion":
        app.setStyle("Fusion")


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
            sheet = build_stylesheet(self._theme.colors, self._base, theme_id=self._theme.id)
            current = app.styleSheet()
            if current != sheet:
                # Replacing a live sheet repeatedly polishes nested descendants.
                # Detach it first so Qt can switch styles in two flat passes.
                if current:
                    app.setStyleSheet("")
                _install_style(app, self._theme)
            app.setPalette(build_palette(self._theme.colors))
            if current != sheet:
                app.setStyleSheet(sheet)
        self.changed.emit()

    def _on_os_scheme(self, _scheme: Qt.ColorScheme) -> None:
        if self._choice == "system":
            self.apply("system")
