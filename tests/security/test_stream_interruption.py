"""A failed stream prefix must never become part of another command."""

from __future__ import annotations

import socket
from threading import Event
from unittest.mock import MagicMock

import pytest

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.network import TcpSettings
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    ErrorKey,
    SendRequest,
    StateChanged,
    TransactionDone,
    TransactionSent,
    Tx,
    TxStatus,
)
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.worker import ChannelWorker


@pytest.mark.parametrize("prefix", [b"", b"SET"])
@pytest.mark.parametrize("stop", [TxStatus.TIMEOUT, TxStatus.CANCELLED])
def test_interrupted_tcp_frame(
    monkeypatch: pytest.MonkeyPatch, prefix: bytes, stop: TxStatus
) -> None:
    address = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 80))
    monkeypatch.setattr(socket, "getaddrinfo", MagicMock(return_value=[address]))
    sock = MagicMock()
    sock.connect_ex.return_value = 0
    sock.recv.side_effect = TimeoutError
    sock.getsockname.side_effect = OSError
    clock = MagicMock()
    clock.monotonic_ns.return_value = 0
    backend = TcpClientBackend(
        TcpSettings(role="client"), platform="linux", clock=clock, socket_factory=lambda *_: sock
    )
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    worker.set_reconnect_enabled(True)
    ready, release, finished = Event(), Event(), Event()
    wire: list[bytes] = []

    def pause() -> None:
        ready.set()
        assert release.wait(3)

    def send(data: bytes) -> int:
        if prefix and not wire:
            data = data[: len(prefix)]
            pause()
        wire.append(data)
        return len(data)

    def observe(event: object) -> None:
        if isinstance(event, TransactionSent) and event.tx_id == 1 and not prefix:
            pause()
        if isinstance(event, TransactionDone) and event.tx_id == 3:
            finished.set()

    sock.send.side_effect = send
    delivery.observer = observe
    worker.submit(SendRequest(1, b"SET OFF\n", expect_response=True, timeout_ms=150, retries=1))
    worker.submit(SendRequest(2, b"ON\n"))
    worker.start()
    try:
        assert ready.wait(2)
        # A submit during send still lives in the command queue at failure.
        worker.submit(SendRequest(3, b"NEXT\n"))
        if stop == TxStatus.CANCELLED:
            worker.cancel(1)
        else:
            clock.monotonic_ns.return_value = 150_000_000
        release.set()
        assert finished.wait(2)
        if prefix:
            assert worker.join(1)
    finally:
        release.set()
        worker.close()
        assert worker.join(1)

    control = delivery.drain_control()
    tx = [e for e in delivery.drain_bulk(0, force=True) if isinstance(e, Tx)]
    done = [e for e in control if isinstance(e, TransactionDone)]
    tail = TxStatus.ERROR if prefix else TxStatus.SENT
    assert [(e.tx_id, e.status) for e in done] == [(1, stop), (2, tail), (3, tail)]
    assert done[0].error == (ErrorKey.TIMEOUT if stop == TxStatus.TIMEOUT else ErrorKey.CANCELLED)
    assert wire == ([prefix] if prefix else [b"ON\n", b"NEXT\n"])
    assert [(e.tx_id, e.data) for e in tx] == (
        [(1, prefix)] if prefix else [(2, b"ON\n"), (3, b"NEXT\n")]
    )
    if prefix:
        assert all(e.error == ErrorKey.DISCONNECTED for e in done[1:])
        assert ChannelError("channel.error.interrupted_frame") in control
        assert StateChanged(ChannelState.FAILED) in control
    else:
        assert not any(isinstance(e, ChannelError) for e in control)
    assert StateChanged(ChannelState.RECONNECTING) not in control
    sock.close.assert_called_once()
