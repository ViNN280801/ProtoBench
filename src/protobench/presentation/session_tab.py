"""Content of a session tab (UX13 C): the side connection panel, the full device frame that
opens beside it or over the work area when space is narrow, and the work area with tabs. The
"where to start" card with language and theme (UX77) sits above the terminal.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from protobench.application.sessions import Session
from protobench.application.settings.app_keys import DETAILS_OPEN, THEME, language_key
from protobench.application.themes import THEME_ORDER
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.areas.terminal import TerminalArea
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.connection.device_details import DeviceDetailsFrame
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.context import UiContext
from protobench.presentation.undo_qt import QtHistory


class SessionTab(QWidget):
    """One session: its undo history and its work area."""

    def __init__(
        self,
        ctx: UiContext,
        session: Session,
        history: QtHistory,
        bridge: DiscoveryBridge | None = None,
        on_not_implemented: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._ctx = ctx
        self.session = session
        self.history = history
        self._details_open = False
        self._details_overlay_mode = False
        self.setObjectName(f"session_{session.id}")
        self.bridge = bridge or DiscoveryBridge(None, None, parent=self)
        card = QFrame(self)
        card.setProperty("role", "card")
        card.setFrameShape(QFrame.Shape.StyledPanel)
        self._title = QLabel(card)
        font = self._title.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        self._title.setFont(font)
        self._hint = QLabel(card)
        self._hint.setWordWrap(True)
        self._hint.setProperty("role", "muted")
        self._hint.setTextFormat(Qt.TextFormat.PlainText)
        self.language = QComboBox(card)
        self.language.setObjectName("start_language")
        self.theme = QComboBox(card)
        self.theme.setObjectName("start_theme")
        self._form = QFormLayout()
        self._form.addRow(QLabel(card), self.language)
        self._form.addRow(QLabel(card), self.theme)
        inner = QVBoxLayout(card)
        inner.addWidget(self._title)
        inner.addWidget(self._hint)
        inner.addLayout(self._form)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setObjectName("session_splitter")
        self.splitter.setChildrenCollapsible(False)
        self.panel = ConnectionPanel(
            ctx, self.bridge, on_not_implemented, parent=self.splitter, push=self.history.push
        )
        self.details = DeviceDetailsFrame(ctx, self.hide_details, self.splitter)
        self.details.hide()
        self._details_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.details)
        self._details_escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._details_escape.activated.connect(self.hide_details)
        self.work = QTabWidget(self.splitter)
        self.work.setObjectName("work_tabs")
        self.work.setDocumentMode(True)
        self.details_overlay = QFrame(self.work)
        self.details_overlay.setObjectName("device_details_overlay")
        self.details_overlay.setProperty("role", "card")
        self.details_overlay.setFrameShape(QFrame.Shape.StyledPanel)
        self._overlay_layout = QVBoxLayout(self.details_overlay)
        self._overlay_layout.setContentsMargins(0, 0, 0, 0)
        self.details_overlay.hide()
        self._details_layout_timer = QTimer(self)
        self._details_layout_timer.setSingleShot(True)
        self._details_layout_timer.timeout.connect(self._update_details_mode)
        terminal_page = QWidget(self.work)
        self.terminal = TerminalArea(ctx, terminal_page, on_not_implemented)
        # No alignment flag on the card: a box layout honours the word-wrapped hint's
        # height-for-width only for items without alignment; side stretches centre it.
        card.setMaximumWidth(card.fontMetrics().averageCharWidth() * 64)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card, 3)
        row.addStretch(1)
        page_layout = QVBoxLayout(terminal_page)
        # Thin top and bottom margins: the work tabs already frame the page, and the session
        # area is short at the minimum window size beside the exchange dock.
        margins = page_layout.contentsMargins()
        page_layout.setContentsMargins(margins.left(), 2, margins.right(), 2)
        page_layout.addLayout(row)
        page_layout.addWidget(self.terminal, 1)
        self.protocol = ProtocolArea(ctx, self.work, on_not_implemented)
        self.programs = ProgramsArea(ctx, self.work, on_not_implemented)
        self.plots = PlotsArea(ctx, self.work, on_not_implemented)
        for page in (terminal_page, self.protocol, self.programs, self.plots):
            self.work.addTab(page, "")
        self.splitter.setStretchFactor(2, 1)
        em = self.fontMetrics().averageCharWidth()
        self.panel.setMinimumWidth(em * 30)  # from the font, not pixels (quality gates 4)
        self.splitter.setSizes([em * 40, em * 70, em * 110])
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.splitter)
        self.panel.details_requested.connect(self.show_details)
        self.panel.selection_changed.connect(self._on_selection)
        self.language.activated.connect(self._on_language)
        self.theme.activated.connect(self._on_theme)
        self.splitter.installEventFilter(self)
        self.work.installEventFilter(self)
        self._unsubscribe_details = ctx.settings.subscribe(self._on_details_setting)
        self.destroyed.connect(self._unsubscribe_details)
        self.retranslate()
        self._apply_details_open(ctx.settings.get(DETAILS_OPEN))

    def retranslate(self) -> None:
        """Texts and combo items in the current language; selection from the settings."""
        t = self._ctx.t
        self._title.setText(t("start.title"))
        self._hint.setText(t("start.hint"))
        for row, key in ((0, "start.language"), (1, "start.theme")):
            label = self._form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget()
            if isinstance(label, QLabel):
                label.setText(t(key))
        for index, key in enumerate(
            ("work.terminal", "work.protocol", "work.programs", "work.plots")
        ):
            self.work.setTabText(index, t(key))
        self.work.setAccessibleName(t("work.tabs"))
        self.panel.retranslate()
        self.details.retranslate()
        self.details_overlay.setAccessibleName(t("connection.details_title"))
        for area in (self.terminal, self.protocol, self.programs, self.plots):
            area.retranslate()
        self.language.setAccessibleName(t("start.language"))
        self.theme.setAccessibleName(t("start.theme"))
        self.sync_from_settings()

    def sync_from_settings(self) -> None:
        """Show the stored language and theme."""
        tr = self._ctx.translator
        self.language.blockSignals(True)
        self.language.clear()
        for lang in tr.languages():
            self.language.addItem(tr.t(f"languages.{lang}"), lang)
        self.language.setCurrentIndex(max(0, self.language.findData(tr.language)))
        self.language.blockSignals(False)
        self.theme.blockSignals(True)
        self.theme.clear()
        for theme_id in THEME_ORDER:
            self.theme.addItem(tr.t(f"theme.{theme_id}"), theme_id)
        self.theme.setCurrentIndex(max(0, self.theme.findData(self._ctx.settings.get(THEME))))
        self.theme.blockSignals(False)

    def _on_language(self, index: int) -> None:
        lang = self.language.itemData(index)
        if isinstance(lang, str):
            self._ctx.settings.set(language_key(lang), lang)

    def _on_theme(self, index: int) -> None:
        theme_id = self.theme.itemData(index)
        if isinstance(theme_id, str):
            self._ctx.settings.set(THEME, theme_id)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._details_layout_timer.start(0)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if event.type() == QEvent.Type.Resize:
            self._details_layout_timer.start(0)
        return super().eventFilter(watched, event)

    def show_details(self) -> None:
        """Open the full device frame in the space available (UX101)."""
        self.details.show_entry(self.panel.current_entry())
        self._ctx.settings.set(DETAILS_OPEN, True)
        self._apply_details_open(True, move_focus=True)

    def hide_details(self) -> None:
        """Close the full device frame and return to its opener."""
        self._ctx.settings.set(DETAILS_OPEN, False)
        self._apply_details_open(False, restore_focus=True)

    def _on_details_setting(self, name: str) -> None:
        if name == DETAILS_OPEN.name:
            self._apply_details_open(self._ctx.settings.get(DETAILS_OPEN))

    def _apply_details_open(
        self, open_details: bool, *, move_focus: bool = False, restore_focus: bool = False
    ) -> None:
        self._details_open = open_details
        if open_details:
            self.details.show_entry(self.panel.current_entry())
        self._update_details_mode()
        if open_details:
            if move_focus and self._details_overlay_mode:
                self.details.tree.setFocus()
            return
        self.details.hide()
        self.details_overlay.hide()
        self._move_details_to_splitter()
        self._details_overlay_mode = False
        if restore_focus:
            self.panel.details_button.setFocus()

    def _update_details_mode(self) -> None:
        if not self._details_open:
            return
        overlay = self._needs_details_overlay()
        focus = QApplication.focusWidget()
        had_focus = focus is not None and self.details.isAncestorOf(focus)
        if overlay != self._details_overlay_mode:
            if overlay:
                self._move_details_to_overlay()
            else:
                self._move_details_to_splitter()
            self._details_overlay_mode = overlay
        if overlay:
            self._fit_details_overlay()
            self.details_overlay.show()
            self.details_overlay.raise_()
        else:
            self.details_overlay.hide()
        self.details.show()
        if had_focus:
            self.details.tree.setFocus()

    def _needs_details_overlay(self) -> bool:
        available = self.splitter.contentsRect().width()
        if available <= 0:
            return False
        required = (
            self.panel.sizeHint().width()
            + self.details.sizeHint().width()
            + self.work.minimumSizeHint().width()
            + 2 * self.splitter.handleWidth()
        )
        return required > available

    def _move_details_to_overlay(self) -> None:
        if self.details.parentWidget() is self.details_overlay:
            return
        self.details.setParent(self.details_overlay)
        self._overlay_layout.addWidget(self.details)

    def _move_details_to_splitter(self) -> None:
        if self.details.parentWidget() is self.splitter:
            return
        self._overlay_layout.removeWidget(self.details)
        self.details.setParent(self.splitter)
        self.splitter.insertWidget(1, self.details)

    def _fit_details_overlay(self) -> None:
        bounds = self.work.contentsRect()
        margin = self.fontMetrics().averageCharWidth()
        fitted = bounds.adjusted(margin, margin, -margin, -margin)
        if fitted.width() <= 0 or fitted.height() <= 0:
            fitted = bounds
        self.details_overlay.setGeometry(fitted)

    def _on_selection(self) -> None:
        if self.details.isVisible():
            self.details.show_entry(self.panel.current_entry())
