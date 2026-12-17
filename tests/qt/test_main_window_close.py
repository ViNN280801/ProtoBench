"""Final settings flush at close and during the start-up check."""

from __future__ import annotations

import dataclasses

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys
from protobench.domain.validation import Issue, issue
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


def test_dirty_aliases_flush_after_discovery_stops_and_late_results_are_ignored(
    qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.devices.aliases import Fingerprint
    from protobench.application.devices.ports import ResultListener
    from protobench.domain.devices import ChannelKind, DeviceKey, ScanResult

    class Discovery:
        def __init__(self) -> None:
            self.listener: ResultListener | None = None

        def set_listener(self, listener: ResultListener | None) -> None:
            self.listener = listener

        def set_active(self, kinds: object) -> None:
            pass

        def refresh(self) -> None:
            pass

        def stop(self, timeout: float = 2.0) -> bool:
            del timeout
            events.append("stop")
            return True

    assert ui_ctx.discovery is not None
    assert ui_ctx.discovery.stop(1.0)
    discovery = Discovery()
    events: list[str] = []
    book = ui_ctx.aliases
    assert book is not None
    key = DeviceKey("path", "/dev/dirty")
    book.rename(ChannelKind.SERIAL, key, "Dirty", Fingerprint(), 1)
    book.observe(ChannelKind.SERIAL, (key,), 10)
    original_flush = book.flush
    original_sync = ui_ctx.settings.sync

    def flush() -> None:
        events.append("flush")
        original_flush()

    def sync() -> Issue | None:
        events.append("sync")
        return original_sync()

    monkeypatch.setattr(book, "flush", flush)
    monkeypatch.setattr(ui_ctx.settings, "sync", sync)
    notifications: list[int] = []
    book.subscribe(lambda: notifications.append(1))
    win = make_window(qtbot, dataclasses.replace(ui_ctx, discovery=discovery))

    win.shutdown()
    before = book.registry
    notifications.clear()
    win.bridge._arrived.emit(ScanResult(ChannelKind.SERIAL, (), (), 99))

    assert events[:3] == ["stop", "flush", "sync"]
    assert notifications == []
    assert book.registry is before
    assert book.registry.get(ChannelKind.SERIAL, key).last_seen == 10  # type: ignore[union-attr]
