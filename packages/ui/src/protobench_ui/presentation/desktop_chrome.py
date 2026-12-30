"""The application bar and the persistent section rail."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QByteArray, QEvent, QObject, QSize, Qt
from PySide6.QtGui import QIcon, QMouseEvent, QPainter, QPixmap, QResizeEvent
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.settings.app_keys import NAV_WIDTH
from protobench_ui.application.themes import contrast
from protobench_ui.presentation.areas.exchange_dock import ExchangeWindow
from protobench_ui.presentation.areas.workspace_cards import CardCaption
from protobench_ui.presentation.context import UiContext
from protobench_ui.presentation.panel_splitter import PanelSplitter


# Stroke geometry uses a common 24-unit view box. The backplates are theme tokens.
_SYMBOLS = {
    "catalog": "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    "connection": "M9 15l6-6 M8 10l-3 3a4.25 4.25 0 0 0 6 6l3-3 M10 8l3-3a4.25 4.25 0 0 1 6 6l-3 3",
    "terminal": "M2 4h20v16H2z M6 9l3 3-3 3 M12 15h5",
    "protocol": "M7 6l-5 6 5 6 M17 6l5 6-5 6 M14 3l-4 18",
    "programs": "M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5",
    "plots": "M3 3v18h18 M6 15l5-7 4 5 6-9",
    "observation": "M2 12Q12-3 22 12Q12 27 2 12z M9 12a3 3 0 1 1 6 0a3 3 0 1 1-6 0",
    "history": "M2 12a10 10 0 1 1 20 0a10 10 0 1 1-20 0 M12 6v6l5 3",
    "settings": "M10 2h4l1 3 2 1 3-.5 2 4-2 2v2l2 2-2 4-3-.5-2 1-1 3h-4l-1-3-2-1-3 .5"
    "-2-4 2-2v-2l-2-2 2-4 3 .5 2-1z M9 12a3 3 0 1 1 6 0a3 3 0 1 1-6 0",
    "new": "M12 4v16 M4 12h16",
    "menu": "M3 6h18 M3 12h18 M3 18h18",
    "about": "M2 12a10 10 0 1 1 20 0a10 10 0 1 1-20 0 M12 7v.5 M12 11v6",
    "apply": "M3 12l6 6L21 6",
}
SECTIONS = tuple(_SYMBOLS)[:9]


def symbol(name: str, ink: str, fill: str = "none") -> QPixmap:
    """Rasterise at double density so text and icon edges stay equally sharp."""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
        f'<rect width="40" height="40" rx="13" fill="{fill}"/>'
        f'<path transform="translate(8 8)" d="{_SYMBOLS[name]}" fill="none" '
        f'stroke="{ink}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>'
        "</svg>"
    )
    pix = QPixmap(80, 80)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2)
    return pix


def _button(parent: QWidget, name: str, action: Callable[[], object]) -> QToolButton:
    button = QToolButton(parent)
    button.setObjectName("desktop_" + name)
    button.setProperty("role", "icon")
    button.clicked.connect(action)
    return button


def _popup(button: QToolButton, menu: QMenu) -> None:
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    button.setMenu(menu)


def _caption(button: QToolButton, label: str) -> None:
    button.setToolTip(label)
    button.setAccessibleName(label)


class SectionButton(QPushButton):
    """A second click must not activate a different command after a page change."""

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.setDown(False)
        event.accept()


class _Rail(QFrame):
    """When names no longer fit, keep the icon, tooltip and accessible name together."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.buttons: dict[str, QPushButton] = {}
        self.full_width = 0
        self.section_scroll = QScrollArea(self)
        self.section_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.section_scroll.setWidgetResizable(True)
        self.section_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sections = QWidget()
        self.top = QVBoxLayout(sections)
        self.top.setContentsMargins(0, 0, 0, 0)
        self.section_scroll.setWidget(sections)
        self.section_scroll.viewport().setAutoFillBackground(False)
        sections.setAutoFillBackground(False)
        self.section_scroll.viewport().installEventFilter(self)
        self.column = QVBoxLayout(self)
        self.column.addWidget(self.section_scroll, 1)

    def set_labels(self, ctx: UiContext) -> None:
        for key, button in self.buttons.items():
            label = ctx.t("desktop." + key)
            button.setText(label)
            button.setAccessibleName(label)
            button.setToolTip(label)
        margin = self.column.contentsMargins()
        self.label_width = max(button.sizeHint().width() for button in self.buttons.values())
        self.full_width = self.label_width + margin.left() + margin.right() + 2 * self.frameWidth()
        self._fit_labels()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and self.full_width:
            self._fit_labels()
        return super().eventFilter(watched, event)

    def _fit_labels(self) -> None:
        fits = self.section_scroll.viewport().width() >= self.label_width
        for button in self.buttons.values():
            label = button.accessibleName() if fits else ""
            if label != button.text():
                button.setText(label)


class _Navigation(PanelSplitter):
    """Store the rail width in tenths of a text line so that it scales with the UI."""

    def __init__(self, parent: QWidget, ctx: UiContext, rail: _Rail, workspace: QWidget) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setObjectName("navigation_splitter")
        self._settings = ctx.settings
        self._width = self._settings.get(NAV_WIDTH)
        self._rail = rail
        self.addWidget(rail)
        self.addWidget(workspace)
        self.setStretchFactor(1, 1)
        self.splitterMoved.connect(self._remember)
        self.reset_requested.connect(self._reset)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.fit_rail()

    def fit_rail(self) -> None:
        line = self.fontMetrics().height()
        gutter = self._rail.section_scroll.verticalScrollBar().sizeHint().width()
        minimum = 4 * line + gutter
        maximum = max(minimum, min(self.width() // 4, 20 * line))
        self._rail.setMinimumWidth(minimum)
        self._rail.setMaximumWidth(maximum)
        width = (
            round(line * self._width / 10)
            if self._width
            else max(11 * line, self._rail.full_width + gutter)
        )
        self.setSizes([min(maximum, max(minimum, width)), max(1, self.width() - width)])

    def _remember(self) -> None:
        self._width = min(200, round(self.sizes()[0] * 10 / self.fontMetrics().height()))
        self._settings.set(NAV_WIDTH, self._width)

    def _reset(self) -> None:
        self._settings.reset(NAV_WIDTH)
        self._width = NAV_WIDTH.default
        self.fit_rail()


class Chrome(QWidget):
    """A single navigation surface shared by every session."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget,
        go: Callable[[str], None],
        dock_host: ExchangeWindow | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.bar = QHBoxLayout()
        self.brand = QToolButton(self)
        self.brand.setObjectName("desktop_brand")
        self.brand.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.brand.clicked.connect(partial(go, "home"))
        self.bar.addWidget(self.brand)
        self.session = QToolButton(self)
        self.session.setObjectName("desktop_session")
        self.session.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.session_menu = QMenu(self.session)
        _popup(self.session, self.session_menu)
        self.bar.addWidget(self.session)
        self.bar.addStretch()
        self.tools: dict[str, QToolButton] = {}
        for name in ("new", "history", "settings", "about"):
            button = _button(self, name, partial(go, name))
            self.tools[name] = button
            self.bar.addWidget(button)
        self.menu_button = QToolButton(self)
        self.menu_button.setObjectName("desktop_menu")
        self.menu_button.setProperty("role", "icon")
        self.menu = QMenu(self.menu_button)
        _popup(self.menu_button, self.menu)
        self.bar.addWidget(self.menu_button)

        self.rail = _Rail(self)
        self.rail.setObjectName("desktop_rail")
        self.rail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        rail = self.rail.column
        self.nav = self.rail.buttons
        self.group = QButtonGroup(self.rail)
        for key in SECTIONS:
            item = QPushButton(self.rail)
            item.setObjectName("nav_" + key)
            item.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            item.setCheckable(True)
            item.clicked.connect(partial(go, key))
            self.group.addButton(item)
            self.nav[key] = item
            if key in ("history", "settings"):
                rail.addWidget(item)
            else:
                self.rail.top.addWidget(item)
        self.rail.top.addStretch()

        heading = QHBoxLayout()
        captions = QVBoxLayout()
        captions.setSpacing(0)
        self.eyebrow = CardCaption(self, role="category")
        self.eyebrow.setObjectName("section_category")
        self.title = QLabel(self)
        self.title.setObjectName("section_title")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        captions.addWidget(self.eyebrow)
        captions.addWidget(self.title)
        heading.addLayout(captions, 1)
        self.secondary = SectionButton(self)
        self.secondary.setObjectName("section_secondary")
        self.primary = SectionButton(self)
        self.primary.setObjectName("section_primary")
        self.primary.setProperty("role", "send")
        heading.addWidget(self.secondary)
        heading.addWidget(self.primary)

        workspace = dock_host or QWidget(self)
        self.content = dock_host.content if dock_host else QVBoxLayout(workspace)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.insertLayout(0, heading)
        self.content.setSpacing(self.fontMetrics().height() * 2 // 3)
        self.nav_splitter = _Navigation(self, ctx, self.rail, workspace)
        layout = QVBoxLayout(self)
        layout.addLayout(self.bar)
        layout.addWidget(self.nav_splitter, 1)
        unit = self.fontMetrics().height()
        layout.setContentsMargins(unit, unit // 2, unit, unit // 3)
        layout.setSpacing(unit)
        self.nav_splitter.setHandleWidth(unit)
        rail.setContentsMargins(*([unit // 2] * 4))
        rail.setSpacing(unit // 3)
        self.rail.top.setSpacing(rail.spacing())
        self.bar.setSpacing(unit // 2)

    def retranslate(self) -> None:
        t = self.ctx.t
        self.brand.setText(t("app.name"))
        self.brand.setToolTip(t("desktop.home"))
        _caption(self.menu_button, t("desktop.menu"))
        _caption(self.session, t("desktop.sessions"))
        self.rail.set_labels(self.ctx)
        self.nav_splitter.fit_rail()
        for key, tool in self.tools.items():
            label = {"new": "desktop.new_session", "about": "action.help_about"}.get(
                key, "desktop." + key
            )
            _caption(tool, t(label))

    def restyle(self) -> None:
        theme = self.ctx.themes.theme
        c = theme.colors
        em = self.fontMetrics().height()
        logo = em * 2
        self.brand.setIconSize(QSize(logo, logo))
        self.brand.setIcon(self.ctx.icons.app_icon())
        self.session.setIcon(self.ctx.icons.icon("ch-serial"))
        for key, tool in {**self.tools, "menu": self.menu_button}.items():
            tool.setIconSize(QSize(em + em // 3, em + em // 3))
            tool.setIcon(QIcon(symbol(key, c["window_text"])))
        for i, (key, button) in enumerate(self.nav.items()):
            ink = ("accent", "warn", "selection")[i % 3]
            fill = ("ok_bg", "warn_bg", "alt_base")[i % 3]
            icon = QIcon(symbol(key, c[ink], c[fill]))
            icon.addPixmap(
                symbol(key, c["highlighted_text"], c["highlight"]),
                QIcon.Mode.Normal,
                QIcon.State.On,
            )
            button.setIcon(icon)
            button.setIconSize(QSize(em * 5 // 3, em * 5 // 3))
        active = c["accent"]
        if contrast(active, c["highlight_soft"]) < 4.5:
            active = c["text"]
        self.setStyleSheet(f"""
        QFrame#desktop_rail {{
            background: {c["base"]}; border: 1px solid {c["base"]}; border-radius: {em}px;
        }}
        QFrame#desktop_rail QPushButton {{
            background: transparent; color: {c["muted_text"]}; text-align: left;
            padding: {em // 3}px {em // 2}px; font-weight: 600;
            border-radius: {em * 2 // 3}px; border: 1px solid transparent;
        }}
        QFrame#desktop_rail QPushButton:hover {{ background: {c["alt_base"]}; }}
        QFrame#desktop_rail QPushButton:checked {{
            background: {c["highlight_soft"]}; color: {active};
        }}
        QFrame#desktop_rail QPushButton:focus {{
            outline: none; border: 2px solid {c["accent"]};
            padding: {em // 3 - 1}px {em // 2 - 1}px;
        }}
        QLabel#section_title {{font-size: {em * 3 // 2}px; font-weight: bold;}}
        QLabel#section_category {{
            font-size: {max(10, em * 2 // 3)}px; font-weight: bold; color: {c["accent"]};
        }}
        QToolButton#desktop_brand, QToolButton#desktop_session {{
            background: transparent; border: 1px solid transparent; padding: 2px;
            color: {c["muted_text"]};
        }}
        QToolButton#desktop_brand {{
            font-size: {em * 6 // 5}px; color: {c["window_text"]}; font-weight: bold;
        }}
        QToolButton#desktop_brand:focus, QToolButton#desktop_session:focus {{
            outline: none; border: 2px solid {c["accent"]}; padding: 1px;
        }}
        QToolButton#desktop_menu::menu-indicator {{image: none; width: 0;}}
        QTabWidget#session_tabs::pane, QTabWidget#work_tabs::pane {{
            border: none; background: transparent;
        }}
        QDialog#observation_window, QDialog#inline_catalog, QDialog#inline_settings,
        QDialog#desktop_history {{background: transparent;}}
        """)
