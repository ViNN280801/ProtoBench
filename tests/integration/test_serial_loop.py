"""Real pyserial loopback through the generic worker, on every OS including Windows."""

from __future__ import annotations

import sys
import threading
import time

from protobench import lazy
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.serial import SerialSettings
from protobench.domain.transport import SendRequest, TransactionDone, TxStatus
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.serial.backend import PySerialBackend
from protobench.infrastructure.transports.worker import ChannelWorker


def test_loop_url_echoes_through_worker_on_windows_and_posix() -> None:
    settings = SerialSettings(port="loop://", baudrate=123456)
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        lambda: PySerialBackend(settings, lazy.serial, platform=sys.platform),
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
    )
    events: list[object] = []
    worker.start()
    worker.submit(SendRequest(1, b"\x16\x5b", expect_response=True, timeout_ms=500))
    deadline = time.perf_counter() + 2.0
    while time.perf_counter() < deadline:
        events.extend(delivery.drain_control())
        events.extend(delivery.drain_bulk(0, force=True))
        if any(isinstance(event, TransactionDone) for event in events):
            break
        time.sleep(0.001)
    worker.close()
    assert worker.join(2.0)

    done = next(event for event in events if isinstance(event, TransactionDone))
    assert done.status is TxStatus.ANSWERED
    assert done.response == b"\x16\x5b"
    assert done.received_at_ns is not None


def test_loop_cancel_read_wakes_a_blocked_call() -> None:
    backend = PySerialBackend(SerialSettings(port="loop://"), lazy.serial, platform=sys.platform)
    backend.open()
    finished = threading.Event()
    result: list[object] = []

    def blocking_read() -> None:
        result.append(backend.read(1, 30.0))
        finished.set()

    thread = threading.Thread(target=blocking_read, daemon=True)
    thread.start()
    time.sleep(0.01)
    backend.cancel()
    assert finished.wait(1.0)
    thread.join(1.0)
    backend.close()
    assert result == [None]


def test_loop_cancel_with_full_buffer_preserves_the_queued_bytes() -> None:
    backend = PySerialBackend(SerialSettings(port="loop://"), lazy.serial, platform=sys.platform)
    backend.open()
    try:
        # pyserial 3.5 queues one entry per byte and has 4096 slots.
        payload = bytes(range(256)) * 16
        assert backend.write(payload, timeout_s=2) == len(payload)
        backend.cancel()
        chunk = backend.read(len(payload), timeout_s=1)
        assert chunk is not None and chunk.data == payload
    finally:
        backend.close()
