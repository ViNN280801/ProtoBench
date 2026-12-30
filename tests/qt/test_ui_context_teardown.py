"""A validation started in one UI test must finish before the next window is built."""

from collections.abc import Iterator
from threading import Event

import pytest
from PySide6.QtCore import QThreadPool
from pytestqt.qtbot import QtBot

from protobench.application.protocol_editor import ProtocolFiles
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.context import UiContext


@pytest.fixture(autouse=True)
def teardown_probe(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Event, Event, Event]]:
    # Run the assertions after ui_ctx teardown, within the same test and xdist worker.
    release, finished, deleted = Event(), Event(), Event()
    wait = QThreadPool.waitForDone

    def drain(pool: QThreadPool, timeout: int) -> bool:
        release.set()
        return wait(pool, timeout)

    monkeypatch.setattr(QThreadPool, "waitForDone", drain)
    yield release, finished, deleted
    try:
        assert finished.is_set(), "protocol validation outlived its UI context"
        assert deleted.is_set(), "the closed editor still awaits deferred deletion"
    finally:
        if not release.is_set():
            release.set()
            wait(QThreadPool.globalInstance(), 5000)


def test_shutdown_with_validation_in_flight(
    teardown_probe: tuple[Event, Event, Event], qtbot: QtBot, ui_ctx: UiContext
) -> None:
    release, finished, deleted = teardown_probe
    started = Event()
    factory = ui_ctx.protocol_files

    def delayed_files() -> ProtocolFiles:
        started.set()
        if not release.wait(10):
            raise TimeoutError("missing teardown barrier")
        return factory()

    ui_ctx.protocol_files = delayed_files
    editor = ProtocolArea(ui_ctx)
    editor.destroyed.connect(deleted.set)
    qtbot.addWidget(editor)
    qtbot.waitUntil(started.is_set)
    pending = editor._checking
    assert pending is not None and not pending.done()
    pending.add_done_callback(lambda _: finished.set())
    editor.shutdown()
