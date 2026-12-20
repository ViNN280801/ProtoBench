"""Worker behaviour with network backends: peers, targets, translated errors and reconnects."""

from __future__ import annotations

import queue
import socket
import time
from collections.abc import Callable

import pytest

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.network import NetworkError, TcpSettings, TlsNegotiated
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Chunk,
    ControlOp,
    ErrorKey,
    Frame,
    LateResponse,
    PeersChanged,
    Rx,
    SendRequest,
    StateChanged,
    TlsNegotiatedChanged,
    TransactionDone,
    TxStatus,
)
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend, TcpServerBackend
from protobench.infrastructure.transports.worker import ChannelWorker, ReconnectPolicy


class PeerBackend:
    """A fake backend that also implements the TCP-server peer port."""

    def __init__(self) -> None:
        self.incoming: queue.Queue[Chunk | None] = queue.Queue()
        self.targets: list[str | None] = []
        self.writes: list[bytes] = []
        self.peers_value: tuple[str, ...] = ()
        self.opened = False
        self.closed = False

    def open(self) -> None:
        self.opened = True

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        del max_bytes
        try:
            return self.incoming.get(timeout=timeout_s)
        except queue.Empty:
            return None

    def write(self, data: bytes, timeout_s: float) -> int:
        del timeout_s
        self.writes.append(bytes(data))
        return len(data)

    def control(self, op: ControlOp) -> None:
        del op

    def cancel(self) -> None:
        self.incoming.put(None)

    def close(self) -> None:
        self.closed = True

    def set_target(self, peer: str | None) -> None:
        self.targets.append(peer)

    def peers(self) -> tuple[str, ...]:
        return self.peers_value


def drain(delivery: SessionDelivery, events: list[object]) -> None:
    events.extend(delivery.drain_control())
    events.extend(delivery.drain_bulk(0, force=True))


def wait_for(
    delivery: SessionDelivery, events: list[object], predicate: Callable[[], bool]
) -> None:
    deadline = time.perf_counter() + 2.0
    while time.perf_counter() < deadline:
        drain(delivery, events)
        if predicate():
            return
        time.sleep(0.001)
    drain(delivery, events)
    assert predicate(), events


def make_worker(
    factory: Callable[[], object],
) -> tuple[ChannelWorker, SessionDelivery, list[object]]:
    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        factory,  # type: ignore[arg-type]
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
    )
    return worker, delivery, events


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_worker_reports_peers_and_passes_chunk_peer_to_events() -> None:
    backend = PeerBackend()
    worker, delivery, events = make_worker(lambda: backend)
    worker.start()
    wait_for(delivery, events, lambda: backend.opened)
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.OPEN for e in events),
    )
    backend.peers_value = ("127.0.0.1:4000",)
    backend.incoming.put(Chunk(b"hello", True, "127.0.0.1:4000"))
    wait_for(delivery, events, lambda: any(isinstance(e, PeersChanged) for e in events))
    wait_for(delivery, events, lambda: any(isinstance(e, Frame) for e in events))
    peers_event = next(e for e in events if isinstance(e, PeersChanged))
    rx = next(e for e in events if isinstance(e, Rx))
    frame = next(e for e in events if isinstance(e, Frame))
    assert peers_event.peers == ("127.0.0.1:4000",)
    assert rx.peer == frame.peer == "127.0.0.1:4000"
    assert frame.data == b"hello"

    worker.submit(SendRequest(1, b"request"))
    wait_for(delivery, events, lambda: backend.writes == [b"request"])
    worker.submit(SendRequest(2, b"targeted", target="127.0.0.1:4000"))
    wait_for(delivery, events, lambda: len(backend.writes) == 2)
    assert backend.targets == [None, "127.0.0.1:4000"]
    worker.close()
    worker.join(1.0)
    assert backend.closed


def test_worker_maps_exception_message_keys_to_translated_errors() -> None:
    calls = 0

    def factory() -> object:
        nonlocal calls
        calls += 1
        raise NetworkError("network.error.tls_password_required", permanent=True)

    worker, delivery, events = make_worker(factory)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.FAILED for e in events),
    )
    error = next(e for e in events if isinstance(e, ChannelError))
    assert error.code == "network.error.tls_password_required"
    assert error.args == ()
    assert calls == 1
    worker.join(1.0)


def test_worker_never_reconnects_a_permanent_error() -> None:
    calls = 0

    def factory() -> object:
        nonlocal calls
        calls += 1
        raise NetworkError("network.error.tls_verify_failed", permanent=True)

    worker, delivery, events = make_worker(factory)
    worker.set_reconnect_enabled(True)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.FAILED for e in events),
    )
    time.sleep(0.05)
    drain(delivery, events)
    assert calls == 1
    assert not any(
        isinstance(e, StateChanged) and e.state is ChannelState.RECONNECTING for e in events
    )
    worker.join(1.0)


def test_worker_reconnects_after_a_transient_error() -> None:
    backend = PeerBackend()
    calls = 0

    def factory() -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise NetworkError("network.error.connect_refused")
        return backend

    worker, delivery, events = make_worker(factory)
    worker.set_reconnect_enabled(True)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.OPEN for e in events),
    )
    assert any(isinstance(e, StateChanged) and e.state is ChannelState.RECONNECTING for e in events)
    assert calls == 2
    worker.close()
    worker.join(1.0)


def test_tcp_server_worker_close_is_bounded_with_a_silent_client() -> None:
    port = free_port()
    settings = TcpSettings(role="server", host="127.0.0.1", port=port, connect_timeout_ms=500)
    backend = TcpServerBackend(settings, platform="win32")
    worker, delivery, events = make_worker(lambda: backend)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.OPEN for e in events),
    )
    silent = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    try:
        wait_for(delivery, events, lambda: bool(backend.peers()))
        started = time.perf_counter()
        worker.close()
        assert worker.join(1.0)
        assert time.perf_counter() - started < 1.0
        wait_for(
            delivery,
            events,
            lambda: any(
                isinstance(e, StateChanged) and e.state is ChannelState.CLOSED for e in events
            ),
        )
    finally:
        silent.close()


def test_tcp_client_worker_round_trip_with_a_raw_server() -> None:
    port = free_port()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", port))
    listener.listen(1)
    backend = TcpClientBackend(
        TcpSettings(host="127.0.0.1", port=port, connect_timeout_ms=1000), platform="win32"
    )
    worker, delivery, events = make_worker(lambda: backend)
    worker.start()
    conn: socket.socket | None = None
    try:
        wait_for(
            delivery,
            events,
            lambda: any(
                isinstance(e, StateChanged) and e.state is ChannelState.OPEN for e in events
            ),
        )
        conn, _address = listener.accept()
        conn.settimeout(2.0)
        worker.submit(SendRequest(1, b"ping", expect_response=True, timeout_ms=1000))
        assert conn.recv(16) == b"ping"
        conn.sendall(b"pong")
        wait_for(
            delivery,
            events,
            lambda: any(
                isinstance(e, TransactionDone) and e.status is TxStatus.ANSWERED for e in events
            ),
        )
        done = next(e for e in events if isinstance(e, TransactionDone))
        assert done.response == b"pong"
        conn.close()
        conn = None
        wait_for(
            delivery,
            events,
            lambda: any(
                isinstance(e, StateChanged) and e.state is ChannelState.FAILED for e in events
            ),
        )
        assert ChannelError("network.error.peer_closed") in events
    finally:
        if conn is not None:
            conn.close()
        listener.close()
        worker.close()
        worker.join(1.0)


class TlsPeerBackend(PeerBackend):
    """A fake backend that also implements the TLS negotiation port."""

    def __init__(self) -> None:
        super().__init__()
        self.info: TlsNegotiated | None = None

    def tls_info(self) -> TlsNegotiated | None:
        return self.info


def test_worker_reports_negotiated_tls_values() -> None:
    backend = TlsPeerBackend()
    worker, delivery, events = make_worker(lambda: backend)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.OPEN for e in events),
    )
    assert not any(isinstance(e, TlsNegotiatedChanged) for e in events)
    backend.info = TlsNegotiated(version="TLSv1.3", cipher="TLS_AES_256_GCM_SHA384")
    wait_for(delivery, events, lambda: any(isinstance(e, TlsNegotiatedChanged) for e in events))
    event = next(e for e in events if isinstance(e, TlsNegotiatedChanged))
    assert event.negotiated == backend.info
    count = sum(isinstance(e, TlsNegotiatedChanged) for e in events)
    assert count == 1
    worker.close()
    worker.join(1.0)


def test_reconnect_policy_validation_and_delay_cap() -> None:
    with pytest.raises(ValueError):
        ReconnectPolicy(initial_delay_ns=0)
    with pytest.raises(ValueError):
        ReconnectPolicy(initial_delay_ns=2000, max_delay_ns=1000)
    policy = ReconnectPolicy(initial_delay_ns=5, max_delay_ns=20)
    assert policy.delay_ns(1) == 5
    assert policy.delay_ns(2) == 10
    assert policy.delay_ns(100) == 20
    with pytest.raises(ValueError):
        policy.delay_ns(0)


def test_worker_close_is_idempotent_and_refuses_late_submits() -> None:
    class CancelAngry(PeerBackend):
        def cancel(self) -> None:
            raise RuntimeError("cancel failed")

    backend = CancelAngry()
    worker, delivery, events = make_worker(lambda: backend)
    assert worker.daemon and not worker.is_alive()
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.OPEN for e in events),
    )
    worker.close()
    worker.close()
    worker.submit(SendRequest(7, b"late"))
    assert worker.join(1.0)
    assert not worker.is_alive()
    wait_for(delivery, events, lambda: bool(backend.closed))
    late = [
        e
        for e in events
        if isinstance(e, TransactionDone) and e.tx_id == 7  # noqa: PLR2004
    ]
    assert late and late[0].status is TxStatus.ERROR
    assert late[0].error is ErrorKey.DISCONNECTED


def test_worker_never_reconnects_after_a_permanent_read_error() -> None:
    class PermanentRead(PeerBackend):
        def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
            del max_bytes, timeout_s
            raise NetworkError("network.error.tls_verify_failed", permanent=True)

    created = 0

    def factory() -> PeerBackend:
        nonlocal created
        created += 1
        return PermanentRead()

    worker, delivery, events = make_worker(factory)
    worker.set_reconnect_enabled(True)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.FAILED for e in events),
    )
    time.sleep(0.05)
    drain(delivery, events)
    assert created == 1
    assert not any(
        isinstance(e, StateChanged) and e.state is ChannelState.RECONNECTING for e in events
    )
    worker.join(1.0)


def test_worker_cancels_a_queued_future_request() -> None:
    backend = PeerBackend()
    worker, delivery, events = make_worker(lambda: backend)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(e, StateChanged) and e.state is ChannelState.OPEN for e in events),
    )
    future = PerfCounterClock().monotonic_ns() + 5_000_000_000
    worker.submit(SendRequest(5, b"later", at_ns=future))
    time.sleep(0.01)
    worker.cancel(5)
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(e, TransactionDone)
            and e.tx_id == 5  # noqa: PLR2004
            and e.status is TxStatus.CANCELLED
            for e in events
        ),
    )
    assert backend.writes == []
    worker.close()
    worker.join(1.0)


@pytest.mark.parametrize("cancel", [False, True])
def test_targeted_matcher_keeps_other_peers_separate(*, cancel: bool) -> None:
    backend = PeerBackend()
    worker, delivery, events = make_worker(lambda: backend)
    worker.start()
    try:
        worker.submit(SendRequest(1, b"?", target="A", expect_response=True, timeout_ms=2000))
        wait_for(delivery, events, lambda: backend.writes == [b"?"])
        if cancel:
            worker.cancel(1)
            wait_for(delivery, events, lambda: any(isinstance(e, TransactionDone) for e in events))
        backend.incoming.put(Chunk(b"answer ", False, "A"))
        backend.incoming.put(Chunk(b"status B", True, "B"))
        backend.incoming.put(Chunk(b"A", True, "A"))
        wait_for(delivery, events, lambda: sum(isinstance(e, Frame) for e in events) == 2)
        assert [(e.data, e.peer, e.matched_tx_id) for e in events if isinstance(e, Frame)] == [
            (b"status B", "B", None),
            (b"answer A", "A", 1),
        ]
        assert [(e.data, e.peer) for e in events if isinstance(e, Rx)] == [
            (b"status B", "B"),
            (b"answer A", "A"),
        ]
        done = [e for e in events if isinstance(e, TransactionDone)]
        assert len(done) == 1
        if cancel:
            assert done[0].status is TxStatus.CANCELLED
            assert [e.data for e in events if isinstance(e, LateResponse)] == [b"answer A"]
        else:
            assert done[0].status is TxStatus.ANSWERED and done[0].response == b"answer A"
    finally:
        worker.close()
        assert worker.join(1.0)


def test_plain_option_failure_never_reports_a_tls_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.infrastructure.transports.tcp import backend as tcp

    calls = 0

    def reject_first(_sock: socket.socket, _settings: TcpSettings, _platform: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("TCP option rejected")

    monkeypatch.setattr(tcp, "apply_tcp_connection_options", reject_first)
    address = ("127.0.0.1", free_port())
    server = TcpServerBackend(
        TcpSettings(role="server", host=address[0], port=address[1]), platform="win32"
    )
    worker, delivery, events = make_worker(lambda: server)
    worker.start()
    try:
        wait_for(delivery, events, lambda: StateChanged(ChannelState.OPEN) in events)
        with socket.create_connection(address, timeout=2):
            wait_for(delivery, events, lambda: calls == 1)
        with socket.create_connection(address, timeout=2) as good:
            good.sendall(b"alive")
            wait_for(delivery, events, lambda: any(isinstance(e, Frame) for e in events))
        assert ChannelError("network.error.tls_handshake_failed") not in events
        assert ChannelError("network.error.tcp_setup_failed") in events
        assert server.handshake_failures == 0 and server.setup_failures == 1
    finally:
        worker.close()
        assert worker.join(1)
