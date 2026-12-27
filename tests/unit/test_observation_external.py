"""An external monitor is scoped to one explicitly selected device."""

from dataclasses import replace
from threading import Event
from collections.abc import Callable

import pytest

from protobench.application.exchange import Record
from protobench.application.observation import LiveFeed, Source
from protobench.application.observation_external import External, Request, Receiver
from protobench.domain.devices import ChannelKind

DEVICE = Source("one", "Bench", address="1:3")
REQUEST = Request("usb", DEVICE)


def test_external_reader_reports_denied_access_without_retry() -> None:
    def denied(config: Request, emit: Callable[[Record], None], stopped: Event) -> None:
        raise PermissionError

    stream = Receiver(External(lambda _: (DEVICE,), denied), REQUEST)
    feed = LiveFeed(stream)
    assert stream.done.wait(2)
    assert stream.error == "observation.denied"
    assert not feed.drain()
    feed.close()


def test_unplugged_or_replaced_device_never_starts() -> None:
    def forbidden(config: Request, emit: Callable[[Record], None], stopped: Event) -> None:
        pytest.fail("source changed")

    stream = Receiver(External(lambda _: (replace(DEVICE, serial="new"),), forbidden), REQUEST)
    feed = LiveFeed(stream)
    assert stream.done.wait(2) and stream.error == "observation.changed"
    feed.close()


def test_external_reader_orders_rows_and_stops_on_detach() -> None:
    def run(config: Request, emit: Callable[[Record], None], stopped: Event) -> None:
        emit(Record("", 1, 10, 10, ChannelKind.USB, "event", event="observation.ready"))
        emit(Record("", 2, 20, 20, ChannelKind.USB, "rx", b"x"))
        started.set()
        stopped.wait(2)

    started = Event()
    stream = Receiver(External(lambda _: (DEVICE,), run), REQUEST)
    feed = LiveFeed(stream)
    assert started.wait(2)
    feed.close()
    assert stream.done.wait(2) and not stream.error
    assert [r.session for r in feed.drain()] == ["one", "one"]
