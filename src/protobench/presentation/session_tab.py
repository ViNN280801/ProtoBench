"""Content of a session tab. M0: the "where to start" card with language and theme (UX77)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from protobench.application.sessions import Session
from protobench.application.settings.app_keys import THEME, language_key
from protobench.application.themes import THEME_ORDER
from protobench.presentation.context import UiContext
from protobench.presentation.undo_qt import QtHistory


class SessionTab(QWidget):
    """One session: its undo history and its work area."""

    def __init__(self, ctx: UiContext, session: Session, history: QtHistory) -> None:
        super().__init__()
        self._ctx = ctx
        self.session = session
        self.history = history
        self.setObjectName(f"session_{session.id}")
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
        # No alignment flag on the card: a box layout honours the word-wrapped hint's
        # height-for-width only for items without alignment; side stretches centre it.
        card.setMaximumWidth(card.fontMetrics().averageCharWidth() * 64)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(card, 3)
        row.addStretch(1)
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(2)
        self.language.activated.connect(self._on_language)
        self.theme.activated.connect(self._on_theme)
        self.retranslate()

    def retranslate(self) -> None:
        """Texts and combo items in the current language; selection from the settings."""
        t = self._ctx.t
        self._title.setText(t("start.title"))
        self._hint.setText(t("start.hint"))
        for row, key in ((0, "start.language"), (1, "start.theme")):
            label = self._form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget()
            if isinstance(label, QLabel):
                label.setText(t(key))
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
