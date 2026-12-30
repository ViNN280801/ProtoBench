"""Inline catalog controls. Selection stays in the catalog's native list and pickers."""

from __future__ import annotations

from functools import partial
from typing import Final

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QSizePolicy,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench_ui.application.device_catalog import CatalogDevice
from protobench_transports.devices import ChannelKind
from protobench_ui.presentation.context import UiContext

# Class slugs are optional. A device without a recognized class always remains in All.
DEVICE_CLASSES: Final = (
    "refractometer",
    "spectrophotometer",
    "fluorimeter",
    "spectrofluorimeter",
    "capillary_electrophoresis",
    "autosampler",
    "pump",
    "column_thermostat",
    "degasser",
)


def device_order(device: CatalogDevice) -> tuple[int, bool, int]:
    """Order classes by group and keep serial detectors together."""
    slug = device.entry.device_class
    group = _group(slug)
    detector = group == 1
    serial = any(d.kind == ChannelKind.SERIAL for _, d in device.channels)
    index = DEVICE_CLASSES.index(slug) if slug in DEVICE_CLASSES else len(DEVICE_CLASSES)
    return group or 4, detector and not serial, index


def _group(slug: str) -> int:
    if slug in ("refractometer", "spectrophotometer", "fluorimeter"):
        return 1
    if slug in ("spectrofluorimeter", "capillary_electrophoresis"):
        return 2
    if slug in ("autosampler", "pump", "column_thermostat", "degasser"):
        return 3
    return 0


def channel_labels(device: CatalogDevice, ctx: UiContext) -> str:
    names = (ctx.t(f"workspace.{d.kind.value}") for _, d in device.channels)
    return " / ".join(dict.fromkeys(names))


class CatalogFilters(QWidget):
    """Class shortcuts mirror a single accessible combo. Hide them when space runs out."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget,
        search: QLineEdit,
        category: QComboBox,
        devices: tuple[CatalogDevice, ...],
    ) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.search = search
        self.category = category
        self.icons: dict[str, QToolButton] = {}
        self.strip = QFrame(self)
        self.strip.setProperty("role", "card")
        self.strip.setObjectName("catalog_filters")
        buttons = QHBoxLayout(self.strip)
        line = self.fontMetrics().lineSpacing()
        buttons.setContentsMargins(4, 2, 4, 2)
        buttons.setSpacing(2)
        for slug in DEVICE_CLASSES:
            if not any(d.entry.device_class == slug for d in devices):
                continue
            button = QToolButton(self.strip)
            button.setObjectName(f"class_{slug}")
            button.setProperty("role", "classFilter")
            button.setAutoRaise(True)
            button.setCheckable(True)
            button.setIcon(ctx.icons.device_icon(slug))
            button.setIconSize(QSize(line, line) * 1.4)
            button.clicked.connect(partial(self._toggle, slug))
            buttons.addWidget(button)
            self.icons[slug] = button
        self._search_action = self.search.addAction(
            ctx.icons.icon("search"), QLineEdit.ActionPosition.LeadingPosition
        )
        self.category.setMinimumContentsLength(6)
        self.category.setIconSize(QSize(line, line))
        self.search.setMinimumHeight(5 * line // 2)
        self.category.setMinimumHeight(5 * line // 2)
        self.groups = QTabBar(self)
        self.groups.setObjectName("searchModes")
        self.groups.setExpanding(True)
        self.groups.setDrawBase(False)
        for _ in range(4):
            self.groups.addTab("")
        self.groups.currentChanged.connect(self._group_changed)
        self.category.currentIndexChanged.connect(self._sync)
        top = QHBoxLayout()
        top.setSpacing(7)
        top.addWidget(search, 1)
        top.addWidget(self.strip)
        top.addWidget(category)
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(top)
        layout.addWidget(self.groups)
        self.strip.hide()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def refresh_icons(self) -> None:
        self._search_action.setIcon(self.ctx.icons.icon("search"))
        self.category.setItemIcon(0, self.ctx.icons.icon("filter"))

    def retranslate(self) -> None:
        t = self.ctx.t
        self.search.setPlaceholderText(t("catalog_page.search"))
        self.category.setItemText(0, t("catalog_page.classes"))
        self.refresh_icons()
        for slug, button in self.icons.items():
            title = t(f"catalog.class.{slug}")
            button.setAccessibleName(title)
            button.setToolTip(title)
        labels = (
            t("catalog_page.all"),
            t("catalog_page.detectors"),
            t("catalog_page.analyzers"),
            t("catalog_page.modules"),
        )
        for i, title in enumerate(labels):
            self.groups.setTabText(i, title)
        self._sync()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        needed = self.strip.sizeHint().width() + self.category.sizeHint().width()
        self.strip.setVisible(
            bool(self.icons) and self.width() >= needed + 11 * self.fontMetrics().height()
        )

    def _toggle(self, slug: str) -> None:
        self.category.setCurrentIndex(
            0 if self.category.currentData() == slug else self.category.findData(slug)
        )

    def _sync(self) -> None:
        slug = self.category.currentData()
        for key, button in self.icons.items():
            button.setChecked(slug == key)
        self.category.setToolTip(self.category.currentText())
        if slug and not self.matches(slug):
            self.groups.setCurrentIndex(0)

    def _group_changed(self, index: int) -> None:
        if index and self.category.currentData() and not self.matches(self.category.currentData()):
            self.category.setCurrentIndex(0)

    def matches(self, slug: str) -> bool:
        return self.groups.currentIndex() in (0, _group(slug))

    def group_title(self, slug: str) -> str:
        group = _group(slug)
        return self.groups.tabText(group) if group else self.ctx.t("catalog.other")


class DeviceBanner(QFrame):
    """Keep the selected instrument and its text on the same softly tinted surface."""

    def __init__(self, ctx: UiContext, parent: QWidget) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.footer = QWidget(self)

    def paintEvent(self, event: QPaintEvent) -> None:
        colors = self._ctx.themes.theme.colors
        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0, QColor(colors["base"]))
        gradient.setColorAt(0.65, QColor(colors["alt_base"]))
        gradient.setColorAt(1, QColor(colors["highlight_soft"]))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        radius = self.fontMetrics().height()
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(self.rect()), radius, radius)
        painter.setClipPath(outline)
        painter.drawPath(outline)
        top = self.footer.y()
        side = self.width() // 2
        circle = QRect(side, top - side // 2, side, side)
        halo = QColor(colors["base"])
        halo.setAlpha(110)
        painter.setBrush(halo)
        painter.drawEllipse(circle.adjusted(-radius, -radius, radius, radius))
        painter.setBrush(QColor(colors["highlight_soft"]))
        painter.drawEllipse(circle)
        painter.fillRect(0, top, self.width(), self.height() - top, QColor(colors["base"]))
        painter.setPen(QColor(colors["border"]))
        painter.drawLine(0, top, self.width(), top)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        painter.end()


class ExampleButton(QToolButton):
    """A keyboard-accessible selection row. Clicking again removes the example."""

    def __init__(self, ctx: UiContext, parent: QWidget, name: str, model: str, index: int) -> None:
        super().__init__(parent)
        self.setObjectName(f"catalog_example_{index}")
        self.setAccessibleName(name)
        self.setCheckable(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.ctx, self.name = ctx, name
        # The selected instrument is already named above this list.
        tail = name.removeprefix(model).lstrip()
        self._title = (
            tail[1:].strip()
            if name.startswith(model) and tail.startswith(("-", "\u2013", "\u2014", ":"))
            else name
        ) or name

    def sizeHint(self) -> QSize:
        line = self.fontMetrics().height()
        return QSize(15 * line, 5 * line // 2)

    def minimumSizeHint(self) -> QSize:
        return QSize(1, self.sizeHint().height())

    def paintEvent(self, event: QPaintEvent) -> None:
        colors = self.ctx.themes.theme.colors
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self.isChecked()
        line = self.fontMetrics().height()
        fill = "highlight_soft" if active else "alt_base" if self.underMouse() else "base"
        p.setBrush(QColor(colors[fill]))
        p.setPen(QColor(colors["highlight" if self.hasFocus() else fill]))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), line * 0.6, line * 0.6)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(colors["base" if active else "highlight_soft"]))
        side = line * 3 // 2
        badge = QRect(line // 3, (self.height() - side) // 2, side, side)
        p.drawEllipse(badge)
        inset = (side - line) // 2
        self.ctx.icons.icon("validate" if active else "run").paint(
            p, badge.adjusted(inset, inset, -inset, -inset)
        )
        rect = self.rect().adjusted(badge.right() + line // 2, 0, -line // 2, 0)
        font = self.font()
        font.setBold(active)
        p.setFont(font)
        p.setPen(QColor(colors["accent" if active else "text"]))
        p.drawText(
            rect,
            int(Qt.AlignmentFlag.AlignVCenter),
            p.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, rect.width()),
        )
        p.end()
