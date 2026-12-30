"""Applies a theme: ``QPalette`` + one QSS built from the tokens (product spec 14.7)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QProxyStyle,
    QRadioButton,
    QSpinBox,
    QStyle,
    QStyleOption,
    QStyleOptionButton,
    QStyleOptionComplex,
    QTabBar,
    QWidget,
)

from protobench_ui.application.themes import BaseTokens, Theme, contrast, resolve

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
    """Share the control geometry across palettes, including live theme changes."""
    c = colors
    grip = max(7, base.radius_px * 2)
    radius = base.radius_px * 2
    pill = radius + 6
    # Colours used for text on the base can lose contrast over a tinted selection.
    selected = c["accent"] if contrast(c["accent"], c["highlight_soft"]) >= 4.5 else c["text"]
    muted = c["muted_text"] if contrast(c["muted_text"], c["alt_base"]) >= 4.5 else c["text"]
    disabled = c["alt_base"] if contrast(c["disabled_text"], c["alt_base"]) >= 3 else c["base"]
    primary_end = c["tx"] if contrast(c["highlighted_text"], c["tx"]) >= 4.5 else c["highlight"]
    start, end = (c["ok_bg"], "#ebebff") if theme_id == "lagoon" else (c["alt_base"], c["base"])
    return f"""
QMainWindow, QDialog {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {start}, stop:0.5 {c["window"]}, stop:1 {end});
}}
QMainWindow#desktop_workspace {{ background: transparent; }}
QMainWindow::separator {{
    height: {grip}px;
    width: {grip}px;
    background: {c["border"]};
}}
QMainWindow::separator:hover {{ background: {c["highlight"]}; }}
QLabel[role="muted"] {{ color: {c["muted_text"]}; }}
QLabel[role="danger"] {{ color: {c["danger"]}; }}
QFrame[role="banner"] {{
    background: {c["danger_bg"]};
    border: 1px solid {c["danger"]};
    border-radius: {base.radius_px}px;
}}
QFrame[role="cleanupSuccess"] {{
    background: {c["ok_bg"]};
    border: 1px solid {c["ok"]};
    border-radius: {base.radius_px}px;
}}
QFrame[role="card"], QFrame[role="rail"] {{
    background: {c["base"]};
    border: 1px solid {c["border"]};
    border-radius: {2 * radius + 2}px;
}}
QLabel[role="heading"] {{
    font-weight: bold;
    color: {c["window_text"]};
}}
QLabel[role="chip"], QLabel[role="eyebrow"] {{
    font-weight: bold;
    color: {c["accent"]};
}}
QLabel[role="chip"] {{
    color: {selected};
    background: {c["highlight_soft"]};
    padding: 2px 8px;
    border-radius: {radius + 2}px;
}}
QFrame[role="segmented"], QTabBar#searchModes {{
    border-radius: {pill}px;
    border: 1px solid {c["border"]};
    background: {c["alt_base"]};
}}
QCheckBox, QRadioButton {{
    border: {base.focus_px}px solid transparent;
    border-radius: {radius}px;
    padding: 0 2px;
}}
QCheckBox:focus, QRadioButton:focus {{
    border-color: {c["highlight"]};
}}
QToolButton {{
    background: {c["button"]};
    color: {c["button_text"]};
    border: 1px solid {c["border"]};
    border-radius: {radius + 3}px;
    padding: 3px;
}}
QToolButton[role="icon"] {{
    background: {c["button"]};
    border: 1px solid {c["border"]};
    border-radius: {radius + 3}px;
    padding: 5px;
}}
QToolButton[role="pill"] {{
    background: {c["button"]};
    color: {c["button_text"]};
    border: 1px solid {c["border"]};
    border-radius: {radius + 5}px;
    padding: 4px 9px;
}}
QToolButton:focus, QToolButton[objectName^="programs_"]:focus,
QToolButton[objectName^="protocol_"]:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: 2px;
}}
QToolButton[role="icon"]:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: 4px;
}}
QToolButton[role="pill"]:focus {{
    border: {base.focus_px}px solid {c["accent"]};
    padding: 3px 8px;
}}
QToolButton[role="pill"]:enabled:hover {{
    color: {c["accent"]};
    border-color: {c["ctl"]};
    background: {c["alt_base"]};
}}
QToolButton[role="pill"]:enabled:pressed, QToolButton[role="pill"]:enabled:checked {{
    color: {selected};
    border-color: {c["accent"]};
    background: {c["highlight_soft"]};
}}
QToolButton:disabled, QToolButton[role="pill"]:disabled {{
    color: {c["disabled_text"]};
    background: {disabled};
}}
QToolButton[objectName^="programs_"], QToolButton[objectName^="protocol_"] {{
    background: {c["button"]};
    border: 1px solid {c["border"]};
    border-radius: {radius + 3}px;
    padding: 3px;
}}
QToolButton[objectName^="programs_"]:enabled:hover,
QToolButton[objectName^="protocol_"]:enabled:hover {{
    background: {c["highlight_soft"]};
    border-color: {c["accent"]};
}}
QToolButton#programs_emergency_stop:enabled {{
    border-color: {c["danger"]};
    color: {c["danger"]};
}}
QMenu {{
    background: {c["base"]};
    border: 1px solid {c["border"]};
    padding: 4px;
}}
QMenu::item {{
    padding: 5px 22px;
    border-radius: {radius}px;
}}
QMenu::item:selected {{
    background: {c["highlight_soft"]};
    color: {selected};
}}
QToolTip {{
    color: {c["text"]};
    background: {c["base"]};
    padding: 4px;
    border: 1px solid {c["ctl"]};
}}
QStatusBar {{ color: {c["muted_text"]}; }}
QStatusBar::item {{ border: none; }}
QFrame#catalog_filters {{
    border: 1px solid {c["border"]};
    border-radius: {radius + 3}px;
}}
QFrame#exchange_strip {{
    background: {c["base"]};
    border: 1px solid {c["border"]};
    border-radius: {pill}px;
}}
QToolButton#catalog_parameters, QPushButton#catalog_channel_defaults,
QFrame#exchange_strip QToolButton, QTabWidget#exchange_tabs QToolButton,
QFrame#exchange_header QToolButton, QToolButton#exchange_detail_copy {{
    color: {c["text"]};
    background: transparent;
    border: 1px solid transparent;
    border-radius: {radius + 2}px;
    padding: 3px 5px;
}}
QTabWidget#exchange_tabs QToolButton {{
    background: {c["alt_base"]};
    border-color: {c["border"]};
}}
QFrame#exchange_strip QToolButton#exchange_tab_0 {{
    background: {c["highlight_soft"]};
    color: {selected};
    font-weight: bold;
    padding: 3px 9px;
}}
QToolButton#catalog_parameters:hover, QPushButton#catalog_channel_defaults:hover,
QFrame#exchange_header QToolButton:hover, QToolButton#exchange_detail_copy:hover,
QFrame#exchange_strip QToolButton:hover, QTabWidget#exchange_tabs QToolButton:hover,
QToolButton#catalog_parameters:checked, QFrame#exchange_strip QToolButton:checked,
QTabWidget#exchange_tabs QToolButton:checked {{
    color: {selected};
    background: {c["highlight_soft"]};
    border-color: {c["accent"]};
}}
QToolButton#catalog_parameters:focus, QPushButton#catalog_channel_defaults:focus,
QFrame#exchange_header QToolButton:focus, QToolButton#exchange_detail_copy:focus,
QFrame#exchange_strip QToolButton:focus, QTabWidget#exchange_tabs QToolButton:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: 2px 4px;
}}
QFrame#exchange_strip QToolButton#exchange_tab_0:focus {{
    padding: 2px 8px;
}}
QTabWidget#exchange_tabs QToolButton:disabled {{
    color: {c["disabled_text"]};
}}
QLabel#exchange_latest {{
    color: {c["muted_text"]};
}}
QFrame#exchange_header {{
    background: {c["base"]};
    border-bottom: 1px solid {c["border"]};
    border-top-left-radius: {pill}px;
    border-top-right-radius: {pill}px;
}}
QTabWidget#exchange_tabs::pane {{
    border: none;
    background: {c["base"]};
    border-bottom-left-radius: {pill}px;
    border-bottom-right-radius: {pill}px;
}}
QTabBar#exchange_sections::tab {{
    padding: 5px 10px;
    border-radius: {radius + 2}px;
    color: {c["text"]};
}}
QTabBar#exchange_sections::tab:selected, QTabBar#exchange_sections::tab:hover {{
    color: {selected};
    background: {c["highlight_soft"]};
}}
QTabBar#exchange_sections::tab:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: {5 - base.focus_px}px {10 - base.focus_px}px;
}}
QFrame#exchange_detail {{
    background: {c["alt_base"]};
    border: 1px solid {c["border"]};
    border-radius: {radius}px;
}}
QFrame#exchange_detail QScrollArea {{
    background: transparent;
    border: none;
}}
QTabWidget#exchange_tabs QTableView::item {{
    padding: 1px 4px;
    border-bottom: 1px solid {c["border"]};
}}
QPushButton#desktop_exchange {{
    background: {c["base"]};
    color: {c["muted_text"]};
    border: 1px solid {c["border"]};
    border-radius: {radius}px;
    padding: 3px 10px;
}}
QPushButton#desktop_exchange:hover, QPushButton#desktop_exchange:focus {{
    color: {c["accent"]};
    border-color: {c["accent"]};
}}
QPushButton#desktop_exchange:focus {{
    border-width: {base.focus_px}px;
    padding: 2px 9px;
}}
QDialog#inline_catalog, QDialog#inline_settings,
QScrollArea#catalog_scroll, QScrollArea#catalog_scroll > QWidget > QWidget#catalog_contents,
QListWidget#catalog_devices, QListWidget#settings_theme_list, QListWidget#settings_nav {{
    background: transparent;
    border: none;
}}
QToolButton[role="classFilter"] {{
    padding: 1px;
    border: 1px solid transparent;
    background: transparent;
    border-radius: {radius + 2}px;
}}
QToolButton[role="classFilter"]:enabled:checked {{
    border: 1px solid {c["highlight"]};
    background: {c["highlight_soft"]};
}}
QToolButton[role="classFilter"]:enabled:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: 0;
}}
QPushButton {{
    background: {c["button"]};
    color: {c["button_text"]};
    border: 1px solid {c["border"]};
    border-radius: {radius + 4}px;
    padding: 5px 11px;
}}
QPushButton:focus {{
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
QPushButton:enabled:pressed, QPushButton:enabled:checked,
QToolButton:enabled:pressed, QToolButton:enabled:checked {{
    color: {selected};
    background: {c["highlight_soft"]};
    border-color: {c["accent"]};
}}
QPushButton[role="send"] {{ font-weight: bold; }}
QPushButton[role="send"]:enabled, QPushButton:default:enabled {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0.5,
        stop:0 {c["highlight"]}, stop:1 {primary_end});
    color: {c["highlighted_text"]};
    border: 1px solid transparent;
    padding: 5px 11px;
    border-radius: {radius + 4}px;
}}
QPushButton[role="send"]:enabled:focus, QPushButton:default:enabled:focus {{
    border: {base.focus_px}px solid {c["window_text"]};
    padding: 4px 10px;
}}
QPushButton[role="send"]:enabled:hover, QPushButton:default:enabled:hover {{
    background: {c["highlight"]};
}}
QPushButton:disabled {{
    background: {disabled};
    color: {c["disabled_text"]};
}}
QPushButton[role="segment"] {{
    padding: 3px 9px;
    border: 1px solid transparent;
    color: {c["muted_text"]};
    background: transparent;
    border-radius: {radius + 1}px;
}}
QPushButton[role="segment"]:enabled:checked {{
    color: {c["highlighted_text"]};
    background: {c["highlight"]};
}}
QPushButton[role="segment"]:focus {{
    border: {base.focus_px}px solid {c["window_text"]};
    padding: 2px 8px;
}}
QLineEdit, QKeySequenceEdit {{
    background: {c["base"]};
    border: 1px solid {c["ctl"]};
    border-radius: {radius + 3}px;
    padding: 4px 7px;
}}
QLineEdit:focus, QLineEdit[invalid="true"] {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: 3px 6px;
}}
QLineEdit:disabled {{
    background: {disabled};
    color: {c["disabled_text"]};
}}
QLineEdit:hover:enabled {{ border-color: {c["highlight"]}; }}
QLineEdit[invalid="true"]:enabled {{ border-color: {c["danger"]}; }}
QComboBox {{ combobox-popup: 0; }}
QComboBox QAbstractItemView {{
    border: 1px solid {c["ctl"]};
    selection-background-color: {c["highlight"]};
    selection-color: {c["highlighted_text"]};
    background: {c["base"]};
}}
QComboBox QLineEdit, QAbstractSpinBox QLineEdit,
QComboBox QLineEdit:focus, QAbstractSpinBox QLineEdit:focus,
QComboBox QLineEdit:disabled, QAbstractSpinBox QLineEdit:disabled {{
    background: transparent;
    border: none;
    padding: 0;
}}
QTableView, QListView, QTreeView, QPlainTextEdit, QTextEdit {{
    background: {c["base"]};
    alternate-background-color: {c["alt_base"]};
    gridline-color: {c["grid"]};
    border: 1px solid {c["border"]};
    border-radius: {radius}px;
}}
QTableView:focus, QListView:focus, QTreeView:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
}}
QTableView, QTreeView, QListView {{
    selection-background-color: {c["highlight_soft"]};
    selection-color: {c["text"]};
}}
QListWidget#catalog_devices:focus, QListWidget#settings_nav:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
}}
QListWidget#settings_nav::item {{
    background: transparent;
    color: {c["muted_text"]};
    border-radius: {pill}px;
    padding: 6px 11px;
}}
QListWidget#settings_nav::item:selected, QListWidget#settings_nav::item:hover {{
    color: {selected};
    background: {c["highlight_soft"]};
}}
QHeaderView::section {{
    background: {c["alt_base"]};
    color: {muted};
    padding: 4px 2px;
    border: none;
    border-bottom: 1px solid {c["border"]};
}}
QTabWidget::pane, QTabBar::base {{
    border: none;
}}
QTabWidget#protocol_props QScrollArea > QWidget > QWidget,
QScrollArea#programs_right_scroll > QWidget > QWidget,
QScrollArea#protocol_blocks_scroll > QWidget > QWidget {{
    background: {c["base"]};
}}
QScrollArea#protocol_blocks_scroll QGroupBox {{
    margin-top: 1ex;
    border: 1px solid {c["border"]};
    border-radius: {radius}px;
}}
QScrollArea#protocol_blocks_scroll QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 8px;
    padding: 0 6px;
    background: {c["base"]};
    color: {c["muted_text"]};
}}
QTabWidget#protocol_props QScrollArea, QScrollArea#programs_right_scroll {{
    border: none;
    background: {c["base"]};
    border-radius: {2 * radius}px;
}}
QTabBar::tab {{
    background: transparent;
    color: {c["muted_text"]};
    padding: 5px 10px;
    border-radius: {radius + 3}px;
}}
QTabBar::tab:selected, QTabBar::tab:hover {{
    background: {c["highlight_soft"]};
    color: {selected};
}}
QTabBar#searchModes::tab {{
    margin: 3px;
    padding: 5px 7px;
    border-radius: {radius + 3}px;
}}
QTabBar#searchModes::tab:focus {{
    padding: {5 - base.focus_px}px {7 - base.focus_px}px;
    border: {base.focus_px}px solid {c["window_text"]};
}}
QTabBar#searchModes::tab:selected {{
    background: {c["highlight"]};
    color: {c["highlighted_text"]};
}}
QTabBar::tab:focus {{
    border: {base.focus_px}px solid {c["highlight"]};
    padding: {5 - base.focus_px}px {10 - base.focus_px}px;
}}
QTabBar::tab:disabled, QTabBar#exchange_sections::tab:disabled, QTabBar#searchModes::tab:disabled {{
    color: {c["disabled_text"]};
    background: {disabled};
}}
QScrollBar:vertical, QScrollBar:horizontal {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{ width: 14px; }}
QScrollBar:horizontal {{ height: 14px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background: {c["ctl"]};
    border-radius: 3px;
}}
QScrollBar::handle:vertical {{ margin: 0 4px; min-height: 24px; }}
QScrollBar::handle:horizontal {{ margin: 4px 0; min-width: 24px; }}
QScrollBar::handle:hover {{ background: {c["accent"]}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""


_CC = QStyle.ComplexControl
_SC = QStyle.SubControl
_CT = QStyle.ContentsType
_STEP_WIDTH = 24


def _steppers(widget: QSpinBox | QDoubleSpinBox) -> bool:
    return widget.buttonSymbols() != QAbstractSpinBox.ButtonSymbols.NoButtons


class _ControlStyle(QProxyStyle):
    """Paint native controls using the same rectangles Qt uses for input and editing."""

    def __init__(self, theme: Theme) -> None:
        super().__init__("Fusion")
        self.set_theme(theme)

    def set_theme(self, theme: Theme) -> None:
        self._colors = theme.colors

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
        elif kind == _CT.CT_SpinBox and isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            result += QSize(2 * _STEP_WIDTH - 12 if _steppers(widget) else 10, 7)
        return result

    def subControlRect(
        self,
        control: QStyle.ComplexControl,
        option: QStyleOptionComplex,
        part: QStyle.SubControl,
        /,
        widget: QWidget | None = None,
    ) -> QRect:
        if control == _CC.CC_SpinBox and isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            bounds = widget.rect()
            if not _steppers(widget):
                if part == _SC.SC_SpinBoxEditField:
                    return bounds.adjusted(7, 2, -7, -2)
                return self.baseStyle().subControlRect(control, option, part, widget)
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

    def drawPrimitive(
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption,
        painter: QPainter,
        /,
        widget: QWidget | None = None,
    ) -> None:
        pe = QStyle.PrimitiveElement
        if element == pe.PE_FrameTabBarBase and isinstance(widget, QTabBar):
            return
        if element == pe.PE_FrameFocusRect:
            # Fusion otherwise draws a second frame across the label inside the QSS border.
            if isinstance(widget, (QAbstractButton, QComboBox, QAbstractSpinBox, QTabBar)):
                return
            if isinstance(widget, QAbstractItemView):
                self._mark_current(widget, painter)
                return
        if (
            element in (pe.PE_IndicatorCheckBox, pe.PE_IndicatorRadioButton)
            and isinstance(widget, (QCheckBox, QRadioButton))
            and isinstance(option, QStyleOptionButton)
        ):
            # Keep the concrete option: Fusion needs it to paint the check mark.
            indicator: Any = QStyleOptionButton(option)
            indicator.state &= ~QStyle.StateFlag.State_HasFocus
            option = indicator
        super().drawPrimitive(element, option, painter, widget)

    def _mark_current(self, view: QAbstractItemView, painter: QPainter) -> None:
        # A row or a group can stay selected as the keyboard cursor moves independently.
        current = view.currentIndex()
        if not current.isValid():
            return
        if (
            view.selectionMode() == QAbstractItemView.SelectionMode.SingleSelection
            and view.selectionBehavior() == QAbstractItemView.SelectionBehavior.SelectItems
            and view.selectionModel().isSelected(current)
        ):
            return
        rect = view.visualRect(current)
        rect.setTop(rect.bottom() - 1)
        painter.fillRect(rect, QColor(self._colors["accent"]))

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
        elif control == _CC.CC_SpinBox and isinstance(widget, (QSpinBox, QDoubleSpinBox)):
            parts = (_SC.SC_SpinBoxDown, _SC.SC_SpinBoxUp) if _steppers(widget) else ()
        else:
            super().drawComplexControl(control, option, painter, widget)
            return
        c = self._colors
        focus = widget.hasFocus()
        hover = widget.isEnabled() and widget.underMouse()
        edge = c["highlight"] if focus or hover else c["ctl"]
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(edge), 2 if focus else 1))
        painter.setBrush(QColor(c["base"]))
        inset = 1.0 if focus else 0.5
        painter.drawRoundedRect(
            QRectF(widget.rect()).adjusted(inset, inset, -inset, -inset), 11, 11
        )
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
    # Reuse the proxy after detaching the sheet to avoid an extra global style pass.
    style = app.style()
    if isinstance(style, _ControlStyle):
        style.set_theme(theme)
    else:
        app.setStyle(_ControlStyle(theme))


def os_prefers_dark() -> bool:
    """True when the OS colour scheme is dark (Qt 6.5+ style hints)."""
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def _workspace_defaults(colors: Mapping[str, str]) -> str:
    # Styled descendants can fall back to the host palette. Supply defaults
    # below the specificity of the workbench's semantic colour rules.
    return f"""
* {{
    color: {colors["window_text"]};
    selection-background-color: {colors["highlight"]};
    selection-color: {colors["highlighted_text"]};
}}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QAbstractSpinBox, QAbstractItemView {{
    color: {colors["text"]};
    placeholder-text-color: {colors["placeholder_text"]};
}}
*:disabled {{ color: {colors["disabled_text"]}; }}
"""


class ThemeManager(QObject):
    """Holds the themes, applies the chosen one and follows the OS for ``system``."""

    changed = Signal()

    def __init__(
        self, themes: Mapping[str, Theme], base: BaseTokens, *, application_wide: bool = True
    ) -> None:
        super().__init__()
        self._application_wide = application_wide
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

    def preview(self, choice: str) -> Theme:
        """Resolve the colors of a swatch without changing the active theme."""
        return self._themes[resolve(choice, os_prefers_dark())]

    def style_workspace(self, root: QWidget, style: QStyle | None = None) -> QStyle:
        """Apply this theme to a single workbench without replacing the host's style."""
        self._application_wide = False
        if isinstance(style, _ControlStyle):
            style.set_theme(self._theme)
        else:
            # Widgets borrow their style. Python may release the context before Qt
            # destroys the window. Keep the proxy alive until its children are gone.
            style = _ControlStyle(self._theme)
            style.setParent(QApplication.instance())
            root.destroyed.connect(style.deleteLater)
        colors = self._theme.colors
        root.setPalette(build_palette(colors))
        sheet = _workspace_defaults(colors) + build_stylesheet(
            colors, self._base, theme_id=self._theme.id
        )
        if root.styleSheet() != sheet:
            root.setStyleSheet(sheet)
        return style

    def prepare_workspace(self, choice: str) -> None:
        """Read hosted preferences before widgets subscribe to live changes."""
        self._application_wide = False
        self._select(choice)

    def _select(self, choice: str) -> None:
        concrete = resolve(choice, os_prefers_dark())
        if concrete not in self._themes:
            choice, concrete = "system", resolve("system", os_prefers_dark())
        self._choice = choice
        self._theme = self._themes[concrete]

    def apply(self, choice: str) -> None:
        """Select the theme and notify windows, styling the application only if it owns it."""
        self._select(choice)
        app = QApplication.instance()
        if self._application_wide and isinstance(app, QApplication):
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
