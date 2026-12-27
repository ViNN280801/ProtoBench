"""Cards with the same content in a narrow inspector and a full-page workspace."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget


class WorkspaceCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(0, 0, 0, 0)

    def expand(self) -> None:
        self.setProperty("role", "card")
        inset = self.fontMetrics().height() // 2
        self.body.setContentsMargins(inset, inset, inset, inset)
        if self.testAttribute(Qt.WidgetAttribute.WA_WState_Polished):
            self.style().unpolish(self)
            self.style().polish(self)


class CardCaption(QLabel):
    """Keep long user-editable names from widening a splitter or metric strip."""

    def __init__(self, parent: QWidget, *, role: str = "heading") -> None:
        super().__init__(parent)
        self._caption = ""
        self.setProperty("role", role)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_caption(self, caption: str) -> None:
        if caption == self._caption:
            return
        self._caption = caption
        self.setAccessibleName(caption)
        self._fit()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        text = self.fontMetrics().elidedText(
            self._caption.replace("\n", " "),
            Qt.TextElideMode.ElideRight,
            self.contentsRect().width(),
        )
        self.setText(text)
