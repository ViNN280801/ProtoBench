"""Message boxes with translated buttons (Qt's own button texts depend on its .qm files)."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QPushButton, QWidget

ROLES = {
    "accept": QMessageBox.ButtonRole.AcceptRole,
    "destructive": QMessageBox.ButtonRole.DestructiveRole,
    "reject": QMessageBox.ButtonRole.RejectRole,
    "action": QMessageBox.ButtonRole.ActionRole,
}


def build_box(
    parent: QWidget | None,
    title: str,
    text: str,
    buttons: Sequence[tuple[str, str]],
    default: int = 0,
    icon: QMessageBox.Icon = QMessageBox.Icon.Question,
    details: str = "",
) -> tuple[QMessageBox, list[QPushButton]]:
    """A message box and its buttons; ``buttons`` are (text, role name)."""
    box = QMessageBox(icon, title, text, QMessageBox.StandardButton.NoButton, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    if details:
        box.setInformativeText(details)
    made = [box.addButton(label, ROLES[role]) for label, role in buttons]
    box.setDefaultButton(made[default])
    escape = next((b for b, (_, role) in zip(made, buttons, strict=True) if role == "reject"), None)
    if escape is not None:
        box.setEscapeButton(escape)
    return box, made


def ask(
    parent: QWidget | None,
    title: str,
    text: str,
    buttons: Sequence[tuple[str, str]],
    default: int = 0,
    details: str = "",
) -> int:
    """Show a modal question; return the index of the pressed button (-1 if none)."""
    box, made = build_box(parent, title, text, buttons, default, details=details)
    box.exec()
    clicked = box.clickedButton()
    answer = next((i for i, button in enumerate(made) if button is clicked), -1)
    box.deleteLater()
    return answer


def inform(
    parent: QWidget | None, title: str, text: str, ok: str, details: str = "", error: bool = False
) -> None:
    """Show a modal message with one button."""
    icon = QMessageBox.Icon.Warning if error else QMessageBox.Icon.Information
    box = build_box(parent, title, text, [(ok, "accept")], icon=icon, details=details)[0]
    box.exec()
    box.deleteLater()
