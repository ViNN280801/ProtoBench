"""SVG-only splash: approved geometry, immediate paint, animated hex row and finish."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QSize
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


def test_approved_svg_size_and_accessible_name(splash: Splash) -> None:
    assert splash.size() == QSize(640, 300)
    assert splash.size() == splash.sizeHint()
    assert splash.accessibleName() == splash._name


def test_start_shows_and_animates(splash: Splash, qtbot: QtBot) -> None:
    assert not splash.timer.isActive()
    splash.start()
    assert splash.isVisible()
    assert splash.timer.isActive()
    qtbot.waitUntil(lambda: splash.offset > 0, timeout=2000)


def test_tick_moves_the_row_and_wraps(splash: Splash) -> None:
    splash.offset = 639
    splash._tick()
    assert splash.offset == 1


def test_paint_changes_only_the_svg_hex_row(splash: Splash) -> None:
    splash.show()
    first = splash.grab()
    assert isinstance(first, QPixmap)
    assert first.size() == splash.size()
    image = first.toImage()
    assert image.pixelColor(0, 0).name() == "#262a86"
    splash._tick()
    second = splash.grab().toImage()
    assert second != image
    for y in range(250):
        for x in range(640):
            assert second.pixelColor(x, y) == image.pixelColor(x, y)


def test_splash_art_is_read_from_the_svg_resource(
    ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    original = ui_ctx.icons.splash_svg

    def source() -> str:
        calls.append(1)
        return original()

    monkeypatch.setattr(ui_ctx.icons, "splash_svg", source)
    widget = Splash("ProtoBench", "Version 1", ui_ctx.themes.theme, ui_ctx.icons)
    assert calls == [1]
    widget.finish()


def test_finish_stops_and_closes(splash: Splash) -> None:
    splash.start()
    timer = splash.timer
    splash.finish()
    assert not timer.isActive()
    assert not splash.isVisible()


def test_start_paints_before_returning(splash: Splash, monkeypatch: pytest.MonkeyPatch) -> None:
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
