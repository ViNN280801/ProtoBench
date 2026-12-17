"""Final settings flush at close and during the start-up check."""

from __future__ import annotations

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys
from protobench.domain.validation import issue
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow

pytestmark = pytest.mark.qt


class Informs:
    """Immediate replacement for the modal information box."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str, bool]] = []

    def inform(
        self,
        _parent: object,
        title: str,
        text: str,
        ok: str,
        details: str = "",
        error: bool = False,
    ) -> None:
        self.calls.append((title, text, ok, details, error))


def make_window(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    return win


def test_failed_final_flush_is_reported_and_close_finishes(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    win = make_window(qtbot, ui_ctx)
    informs = Informs()
    monkeypatch.setattr(messages, "inform", informs.inform)
    monkeypatch.setattr(ui_ctx.settings, "sync", lambda: issue("settings.save_failed"))

    assert win.close()

    assert not win.isVisible()
    assert informs.calls == [
        (
            ui_ctx.t("settings.title"),
            ui_ctx.t("settings.save_failed"),
            ui_ctx.t("common.close"),
            "",
            True,
        )
    ]


def test_start_check_shutdown_does_not_open_a_message(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    win = make_window(qtbot, ui_ctx)
    informs = Informs()
    monkeypatch.setattr(messages, "inform", informs.inform)
    monkeypatch.setattr(ui_ctx.settings, "sync", lambda: issue("settings.save_failed"))

    win.shutdown()

    assert informs.calls == []


def test_successful_final_flush_does_not_open_a_message(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    win = make_window(qtbot, ui_ctx)
    informs = Informs()
    monkeypatch.setattr(messages, "inform", informs.inform)

    assert win.close()

    assert informs.calls == []
