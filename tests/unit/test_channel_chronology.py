"""Order at the worker, Exchange and streaming capture boundary. All drivers are fakes."""

from __future__ import annotations

from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from protobench.application import exchange
from protobench.application.exchange import Exchange, Record
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import WorkerBinding
from protobench.application.transport.session import ChannelSession
from protobench.domain.devices import ChannelKind, ScanResult
from protobench.domain.model.protocol import Receive, Settings
from protobench.domain.receive import ReceivePlan
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Chunk,
    SendRequest,
    SessionEvent,
    StateChanged,
    TransactionDone,
    TxStatus,
)
from protobench.infrastructure.pcapng import packet
from protobench.infrastructure.transports.ethernet import EthernetBackend, EthernetError
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_worker import FakeBackend
from unit.test_ethernet_backend import IFACE, KIND, RX, TX, VALUE

IDLE = ReceivePlan(Settings(receive=Receive("idle", gap_ms=5)))
MISSING = "ethernet.error.missing"
STEP = 10_000


class Capture:
    """A shared advancing clock exposes accidental observation-time stamps."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0
        self.log = Exchange("test")
        self.log.configure(KIND, False)
        self.sink = Mock()
        self.log.set_sink("pcapng", self.sink)
        self.done: list[TransactionDone] = []
        self.opened, self.reopened = Event(), Event()
        monkeypatch.setattr(
            exchange,
            "time",
            SimpleNamespace(monotonic_ns=self.monotonic_ns, time_ns=lambda: self.now),
        )

    def monotonic_ns(self) -> int:
        self.now += STEP
        return self.now

    def post(self, event: SessionEvent) -> None:
        self.log.post(event)
        if isinstance(event, TransactionDone):
            self.done.append(event)
        if isinstance(event, StateChanged) and event.state == ChannelState.OPEN:
            (self.reopened if self.opened.is_set() else self.opened).set()

    def check(self, raw: list[bytes], status: TxStatus) -> tuple[Record, ...]:
        rows = self.log.since(0).records
        assert [call.args[0] for call in self.sink.offer.call_args_list] == list(rows)
        traffic = [row for row in rows if not row.event]
        assert [r.raw for r in traffic] == raw
        assert [r.tx_ref for r in traffic] == [1, *([None] * (len(raw) - 1))]
        if self.log.channel == KIND:
            for r in traffic:
                assert packet(r)[28 : 28 + len(r.raw)] == r.raw
        (result,) = self.done
        assert result.status == status and result.sent_at_ns == traffic[0].mono_ns
        assert all(row.delta >= 0 for row in rows)
        return rows


def _adapter(driver: Mock) -> EthernetBackend:
    return EthernetBackend(
        VALUE,
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "linux",
        Mock(return_value=driver),
    )


def _run(worker: ChannelWorker, retries: int) -> None:
    worker.submit(
        SendRequest(1, b"test", expect_response=True, timeout_ms=50, retries=retries, receive=IDLE)
    )
    worker.start()
    try:
        assert worker.join(2)
    finally:
        worker.close()
        assert worker.join(2)


@pytest.mark.parametrize("headers", [0, 2])
@pytest.mark.parametrize("delay_ms", [1, 6, 55])
def test_read_failure_follows_pending_packets(
    monkeypatch: pytest.MonkeyPatch, headers: int, delay_ms: int
) -> None:
    capture = Capture(monkeypatch)
    driver = Mock()
    frames = [RX, *([RX[:14]] * headers)]
    incoming = iter(frames)
    arrivals: list[int] = []

    def receive(timeout: float) -> bytes:
        frame = next(incoming, None)
        if frame is None:
            capture.now += delay_ms * 1_000_000
            raise OSError
        capture.now += 1_000_000
        arrivals.append(capture.now + STEP)
        return frame

    driver.send.return_value = len(TX)
    driver.receive.side_effect = receive
    delivery = SessionDelivery(lambda _: None)
    delivery.observer = capture.post
    _run(ChannelWorker(lambda: _adapter(driver), delivery, capture), retries=1)

    rows = capture.check([TX, *frames], TxStatus.ERROR)
    assert [r.mono_ns for r in rows if r.direction == "rx"] == arrivals
    assert [r.event for r in rows if r.error] == ["receive.error.incomplete", "ethernet.error.read"]
    driver.send.assert_called_once()
    driver.close.assert_called_once()


def test_incomplete_stream_uses_deadline_before_late_read(monkeypatch: pytest.MonkeyPatch) -> None:
    capture = Capture(monkeypatch)
    capture.log.configure(ChannelKind.TCP_CLIENT, False)
    delivery = SessionDelivery(lambda _: None)
    arrivals = iter([(47_000_000, b"x"), (52_000_000, b"late")])

    class Stream(FakeBackend):
        def read(self, max_bytes: int, timeout_s: float) -> Chunk:
            capture.now, data = next(arrivals)
            return Chunk(data)

    def observe(event: SessionEvent) -> None:
        capture.post(event)
        if isinstance(event, TransactionDone):
            worker.close()

    delivery.observer = observe
    worker = ChannelWorker(Stream, delivery, capture)
    _run(worker, retries=0)

    rows = capture.check([b"test", b"x", b"late"], TxStatus.TIMEOUT)
    tx, partial, problem, late = [r for r in rows if r.raw or r.event == "receive.error.incomplete"]
    assert partial.mono_ns == problem.mono_ns == tx.mono_ns + 50_000_000
    assert late.mono_ns == 52_000_000 + STEP


class BlockedDriver:
    def __init__(self, capture: Capture, phase: str) -> None:
        self.capture = capture
        self.phase = phase
        self.submitted, self.blocked, self.release = Event(), Event(), Event()
        self.closing, self.allow_close, self.shutdown = Event(), Event(), Event()
        self.incoming = iter([RX, RX[:14]])
        self.arrivals: list[int] = []
        self.sends = self.closes = 0

    def pause(self) -> None:
        self.blocked.set()
        assert self.release.wait(3)

    def send(self, frame: bytes, timeout: float) -> int:
        self.sends += 1
        if self.phase == "write":
            self.pause()
        return len(frame)

    def receive(self, timeout: float) -> bytes | None:
        if self.capture.reopened.is_set():
            self.shutdown.wait(timeout)
            return None
        if not self.sends:
            assert self.submitted.wait(3)
            return None
        frame = next(self.incoming, None)
        if frame is None:
            self.pause()
            if self.phase == "same_error":
                raise EthernetError(MISSING)
            if self.phase in ("read_error", "teardown"):
                raise OSError
            return None
        self.capture.now += 1_000_000
        self.arrivals.append(self.capture.now + STEP)
        return frame

    def close(self) -> None:
        self.closes += 1
        self.closing.set()
        assert self.allow_close.wait(3)


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("phase", ["write", "idle", "read_error", "same_error", "teardown"])
def test_device_loss_waits_for_earlier_io(
    monkeypatch: pytest.MonkeyPatch, phase: str, retry: bool
) -> None:
    capture = Capture(monkeypatch)
    driver = BlockedDriver(capture, phase)
    cancelled = Event()

    class Adapter(EthernetBackend):
        def cancel(self) -> None:
            super().cancel()
            cancelled.set()

    def factory() -> Adapter:
        return Adapter(
            VALUE,
            IFACE,
            IFACE.keys[0],
            lambda: ScanResult(KIND, (IFACE,)),
            "linux",
            Mock(return_value=driver),
        )

    session = ChannelSession("fake", lambda _: WorkerBinding(worker, auto_reconnect=retry), capture)
    worker = ChannelWorker(factory, session.delivery, capture)
    session.delivery.observer = capture.post
    session.open()
    try:
        assert capture.opened.wait(2)
        session.drain_control()
        session.send_raw(session.acquire("test"), b"test", receive=IDLE)
        driver.submitted.set()
        assert driver.blocked.wait(2)
        if phase == "teardown":
            driver.release.set()
            assert driver.closing.wait(2)
        capture.now += 1_000_000
        session.device_lost(MISSING)
        session.device_lost(MISSING)
        assert session.state == (ChannelState.RECONNECTING if retry else ChannelState.CLOSING)
        assert cancelled.is_set()
        if phase != "teardown":
            assert all(r.event != MISSING for r in capture.log.since(0).records)
        driver.release.set()
        assert driver.closing.wait(2)
        assert [r.event for r in capture.log.since(0).records].count(MISSING) == 1
        driver.allow_close.set()
        if retry:
            assert capture.reopened.wait(2)
            session.drain_control()
            session.close()
            driver.shutdown.set()
        assert worker.join(2)
    finally:
        driver.submitted.set()
        driver.release.set()
        driver.allow_close.set()
        driver.shutdown.set()
        session.close()
        assert worker.join(2)
    session.drain_control()

    raw = [TX] if phase == "write" else [TX, RX, RX[:14]]
    rows = capture.check(raw, TxStatus.ERROR if retry else TxStatus.CANCELLED)
    assert [r.mono_ns for r in rows if r.direction == "rx"] == driver.arrivals
    (loss,) = [r.seq for r in rows if r.event == MISSING]
    assert max(r.seq for r in rows if r.raw) < loss
    assert loss < min(
        r.seq for r in rows if r.event in ("channel.state.reconnecting", "channel.state.closed")
    )
    assert driver.sends == 1
    assert driver.closes == 1 + int(retry)


def test_loss_already_reported_or_closed_cannot_leak_to_reopened_device() -> None:
    delivery = SessionDelivery(lambda _: None)
    delivery.put(StateChanged(ChannelState.OPEN))
    delivery.put(ChannelError(MISSING))
    delivery.device_lost(MISSING)
    delivery.finish_io()
    delivery.put(StateChanged(ChannelState.CLOSED))
    delivery.device_lost(MISSING)
    delivery.put(StateChanged(ChannelState.OPEN))
    delivery.finish_io()
    assert delivery.drain_control() == (
        StateChanged(ChannelState.OPEN),
        ChannelError(MISSING),
        StateChanged(ChannelState.CLOSED),
        StateChanged(ChannelState.OPEN),
    )


@pytest.mark.parametrize("incoming", [True, False])
def test_usb_loss_during_control_transfer(monkeypatch: pytest.MonkeyPatch, incoming: bool) -> None:
    from dataclasses import replace
    from unit.test_usb_transports import SETTINGS, generic

    capture = Capture(monkeypatch)
    capture.log.configure(ChannelKind.USB, False)
    entered, release = Event(), Event()
    settings = replace(
        SETTINGS, transfer="control", request_type=128 if incoming else 0, length=4, detach=False
    )
    backend, dev, usb = generic(settings)

    def blocked(*args: object, **kwargs: object) -> bytes | int:
        entered.set()
        assert release.wait(3)
        return b"data" if incoming else 2

    dev.ctrl_transfer.side_effect = blocked
    session = ChannelSession("usb", lambda _: worker, capture)
    worker = ChannelWorker(lambda: backend, session.delivery, capture)
    session.delivery.observer = capture.post
    session.open()
    try:
        assert capture.opened.wait(2)
        session.drain_control()
        session.send_manual(b"" if incoming else b"data")
        assert entered.wait(2)
        session.device_lost("usb.error.missing")
        assert backend.cancelled.is_set()
        assert all(r.event != "usb.error.missing" for r in capture.log.since(0).records)
    finally:
        release.set()
        session.close()
        assert worker.join(2)
    session.drain_control()
    assert session.state == ChannelState.CLOSED
    rows = capture.log.since(0).records
    assert [call.args[0] for call in capture.sink.offer.call_args_list] == list(rows)
    assert [r.raw for r in rows if not r.event] == ([b"", b"data"] if incoming else [b"da"])
    (loss,) = [r.seq for r in rows if r.event == "usb.error.missing"]
    (closed,) = [r.seq for r in rows if r.event == "channel.state.closed"]
    assert max(r.seq for r in rows if not r.event) < loss < closed
    assert [done.status for done in capture.done] == [TxStatus.SENT if incoming else TxStatus.ERROR]
    dev.ctrl_transfer.assert_called_once()
    usb.util.dispose_resources.assert_called_once_with(dev)
