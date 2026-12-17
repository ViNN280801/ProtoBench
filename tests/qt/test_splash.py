"""Splash: size, animation timer, paint and finish."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from protobench.presentation.context import UiContext
from protobench.presentation.splash import Splash

pytestmark = pytest.mark.qt


@pytest.fixture
def splash(ui_ctx: UiContext) -> Iterator[Splash]:
    widget = Splash(
        ui_ctx.t("app.name"),
        ui_ctx.t("splash.version", version=ui_ctx.version),
        ui_ctx.themes.theme,
        ui_ctx.icons,
    )
    yield widget
    if isValid(widget):
        widget.finish()


def test_fixed_size_from_font(splash: Splash) -> None:
    metrics = splash.fontMetrics()
    assert splash.size() == splash.sizeHint()
    assert splash.width() == metrics.horizontalAdvance("M") * 34
    assert splash.height() == metrics.height() * 14
    assert splash.accessibleName() == splash._name


def test_start_shows_and_animates(splash: Splash, qtbot: QtBot) -> None:
    assert not splash.timer.isActive()
    splash.start()
    assert splash.isVisible()
    assert splash.timer.isActive()
    qtbot.waitUntil(lambda: splash.offset > 0, timeout=2000)


def test_tick_wraps_around(splash: Splash) -> None:
    from protobench.presentation import splash as module

    splash.offset = len(module._HEX) - 1
    splash._tick()
    assert splash.offset == 0


def test_paint_draws_the_text_row(splash: Splash) -> None:
    splash.show()
    first = splash.grab()
    assert isinstance(first, QPixmap)
    assert first.size() == splash.size()
    image = first.toImage()
    background = image.pixelColor(2, 2)
    assert background.name() == splash._colors["window"].lower()
    splash._tick()
    second = splash.grab().toImage()
    assert second != first.toImage()


def test_finish_stops_and_closes(splash: Splash) -> None:
    splash.start()
    timer = splash.timer
    splash.finish()
    assert not timer.isActive()
    assert not splash.isVisible()


def test_start_paints_before_returning(splash: Splash, monkeypatch: pytest.MonkeyPatch) -> None:
    """The main window is built right after start() without an event loop: start() paints
    at once instead of waiting for an expose event (UX74; offscreen paints on show anyway,
    xcb and Windows do not)."""
    repainted: list[int] = []
    processed: list[int] = []
    original = Splash.repaint
    original_process_events = QApplication.processEvents

    def counting(self: Splash) -> None:
        repainted.append(1)
        original(self)

    def processing(*_args: object) -> None:
        processed.append(1)
        original_process_events()

    monkeypatch.setattr(Splash, "repaint", counting)
    monkeypatch.setattr(QApplication, "processEvents", processing)
    splash.start()
    assert processed
    assert repainted
