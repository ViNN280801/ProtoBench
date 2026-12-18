"""Plots area: toolbar, empty state, collapsed settings panel (UX65-UX69, UX78)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from protobench.presentation.context import UiContext


class PlotsArea(QWidget):
    """Stacked plots with a shared X axis; here only the empty state."""

    def __init__(
        self,
        ctx: UiContext,
        parent: QWidget | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._on_not_implemented = on_not_implemented
        self.setObjectName("plots_area")
        self.add_plot = QToolButton(self)
        self.add_plot.setObjectName("plots_add")
        self.export = QToolButton(self)
        self.export.setObjectName("plots_export")
        self.export.setEnabled(False)
        self.cursor_toggle = QToolButton(self)
        self.cursor_toggle.setObjectName("plots_cursor")
        self.cursor_toggle.setCheckable(True)
        self.cursor_toggle.setEnabled(False)
        self.settings_toggle = QToolButton(self)
        self.settings_toggle.setObjectName("plots_settings_toggle")
        self.settings_toggle.setCheckable(True)
        for button in (self.add_plot, self.export, self.cursor_toggle, self.settings_toggle):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.add_plot.clicked.connect(self._not_implemented)
        bar = QHBoxLayout()
        bar.addWidget(self.add_plot)
        bar.addWidget(self.export)
        bar.addWidget(self.cursor_toggle)
        bar.addStretch(1)
        bar.addWidget(self.settings_toggle)

        self.card = QFrame(self)
        self.card.setObjectName("plots_empty")
        self.card.setProperty("role", "card")
        self.card.setFrameShape(QFrame.Shape.StyledPanel)
        self._title = QLabel(self.card)
        font = self._title.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        self._title.setFont(font)
        self._hint = QLabel(self.card)
        self._hint.setWordWrap(True)
        self._hint.setProperty("role", "muted")
        self._hint.setTextFormat(Qt.TextFormat.PlainText)
        self.action = QPushButton(self.card)
        self.action.setObjectName("plots_empty_action")
        self.action.clicked.connect(self._not_implemented)
        inner = QVBoxLayout(self.card)
        inner.addWidget(self._title)
        inner.addWidget(self._hint)
        inner.addWidget(self.action, 0, Qt.AlignmentFlag.AlignLeft)
        canvas = QVBoxLayout()
        canvas.addStretch(1)
        canvas.addWidget(self.card, 0, Qt.AlignmentFlag.AlignHCenter)
        canvas.addStretch(2)

        self.settings_panel = QFrame(self)
        self.settings_panel.setObjectName("plots_settings")
        self.settings_panel.setFrameShape(QFrame.Shape.StyledPanel)
        self.settings_panel.setVisible(False)
        self._settings_hint = QLabel(self.settings_panel)
        self._settings_hint.setWordWrap(True)
        self._settings_hint.setProperty("role", "muted")
        panel_layout = QVBoxLayout(self.settings_panel)
        panel_layout.addWidget(self._settings_hint)
        panel_layout.addStretch(1)
        self.settings_toggle.toggled.connect(self.settings_panel.setVisible)

        body = QHBoxLayout()
        body.addLayout(canvas, 1)
        body.addWidget(self.settings_panel)
        layout = QVBoxLayout(self)
        layout.addLayout(bar)
        layout.addLayout(body, 1)
        self.retranslate()

    def _not_implemented(self) -> None:
        if self._on_not_implemented is not None:
            self._on_not_implemented()

    def retranslate(self) -> None:
        """Every text in the current language."""
        t = self._ctx.t
        icons = self._ctx.icons
        self.add_plot.setText(t("plots.add"))
        self.add_plot.setIcon(icons.icon("add-series"))
        self.add_plot.setToolTip(t("plots.add_tip"))
        self.export.setText(t("plots.export"))
        self.export.setIcon(icons.icon("export-data"))
        self.export.setToolTip(t("plots.no_plots_reason"))
        self.cursor_toggle.setText(t("plots.cursor"))
        self.cursor_toggle.setIcon(icons.icon("cursor"))
        self.cursor_toggle.setToolTip(t("plots.no_plots_reason"))
        self.settings_toggle.setText(t("plots.settings"))
        self.settings_toggle.setToolTip(t("plots.settings_tip"))
        self._title.setText(t("plots.empty.title"))
        self._hint.setText(t("plots.empty.hint"))
        self.action.setText(t("plots.empty.action"))
        self._settings_hint.setText(t("plots.settings_hint"))
        self.settings_panel.setAccessibleName(t("plots.settings"))
