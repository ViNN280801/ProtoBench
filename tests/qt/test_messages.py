"""Message boxes: translated buttons, roles, default and escape buttons, modal answers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from shiboken6 import isValid
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from protobench.presentation import messages

pytestmark = pytest.mark.qt


def answer_later(act: Callable[[QMessageBox], None]) -> None:
    """Run ``act`` on the modal message box as soon as it is up (never blocks the test)."""
    attempts = {"left": 200}

    def poll() -> None:
        box = QApplication.activeModalWidget()
        if isinstance(box, QMessageBox):
            act(box)
        elif attempts["left"] > 0:
            attempts["left"] -= 1
            QTimer.singleShot(5, poll)

    QTimer.singleShot(0, poll)


def button_named(box: QMessageBox, text: str) -> QPushButton:
    """The push button of ``box`` with ``text``."""
    for button in box.buttons():
        if isinstance(button, QPushButton) and button.text() == text:
            return button
    raise AssertionError(text)


def test_build_box_buttons_and_default(qtbot: QtBot) -> None:
    box, made = messages.build_box(
        None,
        "title",
        "<b>text</b>",
        [("Yes", "destructive"), ("No", "reject"), ("More", "action")],
        default=1,
        details="detail lines",
    )
    qtbot.addWidget(box)
    assert [b.text() for b in made] == ["Yes", "No", "More"]
    assert box.windowTitle() == "title"
    assert box.textFormat() == Qt.TextFormat.PlainText
    assert box.text() == "<b>text</b>"
    assert box.informativeText() == "detail lines"
    assert box.defaultButton() is made[1]
    assert box.escapeButton() is made[1]
    assert box.buttonRole(made[0]) == QMessageBox.ButtonRole.DestructiveRole
    assert box.buttonRole(made[2]) == QMessageBox.ButtonRole.ActionRole
    assert box.icon() == QMessageBox.Icon.Question


def test_build_box_without_reject_has_no_escape_button(qtbot: QtBot) -> None:
    box, made = messages.build_box(None, "t", "x", [("A", "accept"), ("B", "action")])
    qtbot.addWidget(box)
    assert box.escapeButton() is None or box.escapeButton() not in made
    assert box.defaultButton() is made[0]
    assert box.informativeText() == ""


@pytest.mark.parametrize("index", [0, 1, 2])
def test_ask_returns_index_of_pressed_button(qtbot: QtBot, index: int) -> None:
    buttons = [("One", "accept"), ("Two", "action"), ("Three", "reject")]
    answer_later(lambda box: button_named(box, buttons[index][0]).click())
    assert messages.ask(None, "t", "q", buttons) == index


def test_ask_closed_without_choice_gives_minus_one(qtbot: QtBot) -> None:
    answer_later(lambda box: box.done(0))
    assert messages.ask(None, "t", "q", [("One", "accept"), ("Two", "action")]) == -1


def test_ask_escape_picks_the_reject_button(qtbot: QtBot) -> None:
    buttons = [("One", "accept"), ("Cancel", "reject")]
    answer_later(lambda box: QTest.keyClick(box, Qt.Key.Key_Escape))
    assert messages.ask(None, "t", "q", buttons, default=0) == 1


@pytest.mark.parametrize(
    ("error", "icon"),
    [(False, QMessageBox.Icon.Information), (True, QMessageBox.Icon.Warning)],
)
def test_inform_icon_and_button(qtbot: QtBot, error: bool, icon: QMessageBox.Icon) -> None:
    seen: list[tuple[QMessageBox.Icon, str, str, str]] = []

    def act(box: QMessageBox) -> None:
        seen.append((box.icon(), box.text(), box.informativeText(), box.buttons()[0].text()))
        box.buttons()[0].click()

    answer_later(act)
    messages.inform(None, "t", "body", "Close", details="why", error=error)
    assert seen == [(icon, "body", "why", "Close")]


def run_deferred_deletes() -> None:
    """Process what ``deleteLater`` queued (the test is not inside an event loop)."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


def test_ask_and_inform_delete_their_boxes(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    built: list[QMessageBox] = []
    real = messages.build_box

    def recording(*args: Any, **kwargs: Any) -> tuple[QMessageBox, list[QPushButton]]:
        box, made = real(*args, **kwargs)
        built.append(box)  # keeps the Python wrapper, so only deleteLater can free the box
        return box, made

    monkeypatch.setattr(messages, "build_box", recording)
    for _ in range(3):
        answer_later(lambda box: box.buttons()[0].click())
        assert messages.ask(parent, "t", "q", [("One", "accept")]) == 0
        answer_later(lambda box: box.buttons()[0].click())
        messages.inform(parent, "t", "body", "Close")
    assert len(built) == 6
    run_deferred_deletes()
    assert not any(isValid(box) for box in built)
    assert not parent.findChildren(QMessageBox)
