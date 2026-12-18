"""A real local socket URL endpoint, bound only to loopback."""

from __future__ import annotations

import socket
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


def test_socket_url_echoes_from_a_loopback_server() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    server_done = threading.Event()
    release_server = threading.Event()

    def echo_once() -> None:
        connection, _address = listener.accept()
        with connection:
            data = connection.recv(64)
            connection.sendall(data)
            release_server.wait(1.0)
        listener.close()
        server_done.set()

    threading.Thread(target=echo_once, daemon=True).start()
    settings = SerialSettings(port=f"socket://127.0.0.1:{port}")
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        lambda: PySerialBackend(settings, lazy.serial, platform=sys.platform),
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
    )
    events: list[object] = []
    worker.start()
    worker.submit(SendRequest(1, b"socket-echo", expect_response=True, timeout_ms=500))
    deadline = time.perf_counter() + 2.0
    while time.perf_counter() < deadline:
        events.extend(delivery.drain_control())
        events.extend(delivery.drain_bulk(0, force=True))
        if any(isinstance(event, TransactionDone) for event in events):
            break
        time.sleep(0.001)
    release_server.set()
    worker.close()
    assert worker.join(2.0)
    assert server_done.wait(1.0)

    done = next(event for event in events if isinstance(event, TransactionDone))
    assert done.status is TxStatus.ANSWERED and done.response == b"socket-echo", events
