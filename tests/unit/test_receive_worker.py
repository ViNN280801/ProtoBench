"""Receive plans travel on the existing worker queue. One parser per attempt."""

from dataclasses import replace

import pytest
from unit.test_channel_session import FakeClock, make_session
from unit.test_channel_worker import FakeBackend, drain, make_worker, wait_for

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.model.layout import Code, Const
from protobench.domain.model.protocol import Receive, Settings, Timing
from protobench.domain.receive import ReceivePlan
from protobench.domain.transport import (
    ChannelError,
    Chunk,
    Frame,
    LateResponse,
    Rx,
    SendRequest,
    TransactionDone,
    TxStatus,
)
from protobench.infrastructure.transports.worker import ChannelWorker

pytestmark = pytest.mark.unit

PLAN = ReceivePlan(
    Settings(
        receive=Receive("terminator", terminator=b"!"),
        timing=Timing(response_timeout_ms=200, retries=2),
    ),
    (Code("cmd"), Const("end", b"!")),
    b"a",
    "echo",
)
REQUEST = SendRequest(1, b"query", expect_response=True, timeout_ms=500, receive=PLAN)


def test_session_supplies_resolved_plan_and_timing() -> None:
    session, worker, _ = make_session()
    session.open()
    session.drain_control()
    session.send_raw(session.acquire("program"), b"request", receive=PLAN)
    (request,) = worker.requests
    assert request.expect_response and request.receive is PLAN
    assert request.timeout_ms == 200 and request.retries == 2
    with pytest.raises(ValueError):
        SendRequest(1, b"bad", receive=PLAN)


def test_stream_wrong_code_invalid_split_and_multiple_per_read() -> None:
    backend = FakeBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    try:
        wait_for(delivery, events, backend.opened.is_set)
        worker.submit(REQUEST)
        wait_for(delivery, events, lambda: bool(backend.writes))
        backend.incoming.put(Chunk(b"b!err!a"))
        backend.incoming.put(Chunk(b"!a!"))
        wait_for(delivery, events, lambda: len([e for e in events if isinstance(e, Frame)]) == 4)
        rx = [e for e in events if isinstance(e, Rx)]
        assert [(e.data, e.matched_tx_id) for e in rx] == [
            (b"b!", None),
            (b"err!", None),
            (b"a!", 1),
            (b"a!", None),
        ]
        (done,) = [e for e in events if isinstance(e, TransactionDone)]
        assert done.response == b"a!" and done.received_at_ns == rx[2].t_ns
        assert [e.code for e in events if isinstance(e, ChannelError)] == ["receive.error.length"]
        frame = next(e for e in events if isinstance(e, Frame) and e.matched_tx_id)
        assert frame.received and frame.received.blocks[0].value == b"a"
    finally:
        worker.close()
        assert worker.join(1)


def test_cancelled_protocol_holds_queue_until_deadline_even_after_late_reply() -> None:
    clock = FakeClock()
    delivery = SessionDelivery(lambda _: None)
    events: list[object] = []
    backend = FakeBackend()
    worker = ChannelWorker(lambda: backend, delivery, clock, read_quantum_s=0.005)
    worker.start()
    try:
        wait_for(delivery, events, backend.opened.is_set)
        worker.submit(REQUEST)
        worker.submit(replace(REQUEST, tx_id=2))
        wait_for(delivery, events, lambda: bool(backend.writes))
        worker.cancel(1)
        wait_for(delivery, events, lambda: any(isinstance(e, TransactionDone) for e in events))
        backend.incoming.put(Chunk(b"x!a!a!"))
        wait_for(delivery, events, lambda: sum(isinstance(e, LateResponse) for e in events) == 2)
        assert backend.writes == [b"query"]
        clock.now = 500_000_000
        wait_for(delivery, events, lambda: len(backend.writes) == 2)
        backend.incoming.put(Chunk(b"a!"))
        wait_for(delivery, events, lambda: sum(isinstance(e, TransactionDone) for e in events) == 2)
        assert [e.status for e in events if isinstance(e, TransactionDone)] == [
            TxStatus.CANCELLED,
            TxStatus.ANSWERED,
        ]
    finally:
        worker.close()
        assert worker.join(1)


def test_timeout_flushes_pending_before_retry_and_old_read_is_never_matched() -> None:
    clock = FakeClock()
    backend = FakeBackend()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    worker._send_attempt(backend, REQUEST, 1, 1)
    old = worker._active
    worker._receive(Chunk(b"a"), 0, old)
    clock.now = 500_000_000
    worker._expire_active(backend)
    worker._receive(Chunk(b"a!"), clock.now, old)
    worker._receive(Chunk(b"!a!"), clock.now + 1, worker._active)
    events: list[object] = []
    drain(delivery, events)
    assert [e.matched_tx_id for e in events if isinstance(e, Rx)] == [None, None, None, 1]
    assert [e.code for e in events if isinstance(e, ChannelError)] == [
        "receive.error.incomplete",
        "receive.error.length",
    ]
    (done,) = [e for e in events if isinstance(e, TransactionDone)]
    assert done.response == b"a!" and done.received_at_ns == clock.now + 1


def test_close_reconnect_drops_partial_and_idle_has_own_timer() -> None:
    clock = FakeClock()
    backend = FakeBackend()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    worker._send_attempt(backend, REQUEST, 0, 1)
    worker._receive(Chunk(b"a"), 0, worker._active)
    worker._close_backend(backend)
    from protobench.domain.transport import ErrorKey

    worker._fail_all(ErrorKey.DISCONNECTED)
    idle = ReceivePlan(Settings(receive=Receive("idle", gap_ms=1)))
    worker._send_attempt(backend, replace(REQUEST, receive=idle, tx_id=2), 0, 1)
    worker._receive(Chunk(b"!"), 0, worker._active)
    assert worker._read_timeout_s() == 0.001
    clock.now = 501_000_000
    worker._expire_active(backend)
    events: list[object] = []
    drain(delivery, events)
    assert [e.data for e in events if isinstance(e, Rx)] == [b"a", b"!"]
    first, last = [e for e in events if isinstance(e, TransactionDone)]
    assert first.status is TxStatus.ERROR
    assert last.response == b"!" and last.received_at_ns == 1_000_000


def test_broadcast_only_answers_from_connected_recipients_without_peer_mixing() -> None:
    from unit.test_channel_worker_network import PeerBackend

    backend = PeerBackend()
    backend.peers_value = ("a", "b", "c")
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    worker._send_attempt(backend, REQUEST, 0, 1)
    worker._receive(Chunk(b"a", peer="a"), 1, worker._active)
    worker._receive(Chunk(b"a", peer="b"), 2, worker._active)
    backend.peers_value = ("b", "c", "d")
    worker._poll_peers(backend)
    backend.peers_value = ("a", "b", "c", "d")
    worker._poll_peers(backend)
    for peer in ("a", "d"):
        worker._receive(Chunk(b"a!", peer=peer), 3, worker._active)
    worker._receive(Chunk(b"!", peer="b"), 4, worker._active)
    events: list[object] = []
    drain(delivery, events)
    assert [e.peer for e in events if isinstance(e, Frame) and e.matched_tx_id] == ["b"]
    assert [e.code for e in events if isinstance(e, ChannelError)] == ["receive.error.incomplete"]
    (done,) = [e for e in events if isinstance(e, TransactionDone)]
    assert done.received_at_ns == 4 and done.response == b"a!"


def test_partial_backend_messages_keep_attempt_token_during_retry() -> None:
    from unit.test_channel_worker_network import PeerBackend

    clock = FakeClock()
    backend = PeerBackend()
    backend.peers_value = ("a", "b")
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    worker._send_attempt(backend, replace(REQUEST, target="a"), 1, 1)
    worker._receive(Chunk(b"a!", peer="b"), 1, worker._active)
    worker._receive(Chunk(b"a", False, "a"), 2, worker._active)
    clock.now = 500_000_000
    worker._expire_active(backend)
    worker._receive(Chunk(b"a!", peer="a"), clock.now, worker._active)
    worker._receive(Chunk(b"a", False, "a"), clock.now + 1, worker._active)
    worker._receive(Chunk(b"!", True, "a"), clock.now + 2, worker._active)
    events: list[object] = []
    drain(delivery, events)
    assert [e.matched_tx_id for e in events if isinstance(e, Frame)] == [None, None, None, 1]
    assert backend.targets == ["a", "a"]


@pytest.mark.parametrize("last_sender", [True, False])
def test_udp_default_message_boundary_and_send_time_target(last_sender: bool) -> None:
    from unit.transports.test_udp_backend import make_udp

    from protobench.domain.network import UdpSettings

    backend, sock = make_udp(
        UdpSettings(
            bind_host="127.0.0.1",
            bind_port=0,
            remote_host="" if last_sender else "127.0.0.1",
            remote_port=7000,
            reply_to_last_sender=last_sender,
        )
    )
    backend.open()
    sock.incoming.append((b"initial", ("127.0.0.1", 7000)))
    backend.read(65536, 0)
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    worker._send_attempt(backend, replace(REQUEST, receive=ReceivePlan(Settings())), 0, 1)
    for port in (7001, 7000):
        sock.incoming.append((b"reply", ("127.0.0.1", port)))
        chunk = backend.read(65536, 0)
        assert chunk
        worker._receive(chunk, port, worker._active)
    events: list[object] = []
    drain(delivery, events)
    assert [e.matched_tx_id for e in events if isinstance(e, Frame)] == [None, 1]
    backend.close()


def test_udp_retry_never_redirects_to_unrelated_last_sender() -> None:
    from unit.transports.test_udp_backend import make_udp

    from protobench.domain.network import UdpSettings

    backend, sock = make_udp(UdpSettings(remote_host="", reply_to_last_sender=True))
    backend.open()
    sock.incoming.append((b"initial", ("127.0.0.1", 7000)))
    backend.read(65536, 0)
    delivery = SessionDelivery(lambda _: None)
    clock = FakeClock()
    worker = ChannelWorker(lambda: backend, delivery, clock)
    worker._send_attempt(backend, REQUEST, 1, 1)
    sock.incoming.append((b"unrelated", ("127.0.0.1", 7001)))
    chunk = backend.read(65536, 0)
    assert chunk
    worker._receive(chunk, 123, worker._active)
    clock.now = 500_000_000
    worker._expire_active(backend)
    assert sock.sent == [(b"query", ("127.0.0.1", 7000))]
    assert any(
        isinstance(e, TransactionDone) and e.status is TxStatus.TIMEOUT
        for e in delivery.drain_control()
    )
    backend.close()


@pytest.mark.parametrize("broadcast", [False, True])
@pytest.mark.parametrize("first", [b"", b"b!", b"bad!", b"a"])
def test_group_udp_nonmatching_datagram_keeps_other_responders_eligible(
    broadcast: bool, first: bytes
) -> None:
    from unit.transports.test_udp_backend import make_udp

    from protobench.domain.network import UdpSettings

    backend, sock = make_udp(
        UdpSettings(
            remote_host="255.255.255.255" if broadcast else "239.255.1.1",
            remote_port=7000,
            broadcast=broadcast,
        )
    )
    backend.open()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    worker._send_attempt(backend, REQUEST, 0, 1)
    for port, data in ((7001, first), (7002, b"a!")):
        sock.incoming.append((data, ("127.0.0.1", port)))
        chunk = backend.read(65536, 0)
        assert chunk
        worker._receive(chunk, port, worker._active)
    backend.close()
    events = delivery.drain_control()
    assert [e.peer for e in events if isinstance(e, Frame) and e.matched_tx_id] == [
        "127.0.0.1:7002"
    ]
    assert [e.response for e in events if isinstance(e, TransactionDone)] == [b"a!"]


class _GroupBackend(FakeBackend):
    datagram = True


def test_group_udp_reassembles_only_fragments_from_one_sender() -> None:
    backend = _GroupBackend()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    worker._send_attempt(backend, REQUEST, 0, 1)
    chunks = (
        ("one", b"a"),
        ("two", b"!"),
        ("two", b"b"),
        ("three", b"a"),
        ("two", b"!"),
        ("three", b"!"),
    )
    for t, (peer, data) in enumerate(chunks):
        worker._receive(Chunk(data, peer=peer), t, worker._active)
    events = delivery.drain_control()
    assert [e.peer for e in events if isinstance(e, Frame) and e.matched_tx_id] == ["three"]
    assert [e.received_at_ns for e in events if isinstance(e, TransactionDone)] == [5]


def test_group_udp_idle_poll_releases_only_finished_responders() -> None:
    clock = FakeClock()
    backend = _GroupBackend()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    plan = replace(PLAN, settings=Settings(receive=Receive("idle", gap_ms=1)))
    worker._send_attempt(backend, replace(REQUEST, receive=plan), 0, 1)
    worker._receive(Chunk(b"b!", peer="one"), 0, worker._active)
    worker._receive(Chunk(b"a!", peer="two"), 100, worker._active)
    clock.now = 1_000_000
    worker._expire_active(backend)
    assert worker._active and set(worker._active.inputs) == {"two"}
    clock.now += 100
    worker._expire_active(backend)
    assert [
        e.peer for e in delivery.drain_control() if isinstance(e, Frame) and e.matched_tx_id
    ] == ["two"]


def test_group_udp_full_reply_eligible_before_first_dropped_partial() -> None:
    from protobench.infrastructure.transports.worker import MAX_GROUP_INPUTS

    backend = _GroupBackend()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    worker._send_attempt(backend, REQUEST, 0, 1)
    for i in range(MAX_GROUP_INPUTS):
        worker._receive(Chunk(b"a", peer=str(i)), i, worker._active)
    assert worker._active and len(worker._active.inputs) == MAX_GROUP_INPUTS
    worker._receive(Chunk(b"a!", peer="fresh"), 10000, worker._active)
    events = delivery.drain_control()
    assert [e.peer for e in events if isinstance(e, Frame) and e.matched_tx_id] == ["fresh"]
    assert sum(isinstance(e, ChannelError) for e in events) == MAX_GROUP_INPUTS


def test_group_udp_cannot_match_a_tail_after_dropping_a_partial() -> None:
    from protobench.infrastructure.transports.worker import MAX_GROUP_INPUTS

    backend = _GroupBackend()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, FakeClock())
    worker._send_attempt(backend, REQUEST, 0, 1)
    for i in range(MAX_GROUP_INPUTS + 1):
        worker._receive(Chunk(b"a", peer=str(i)), i, worker._active)
    # The first excess responder's complete frame would be aa!, not a!.
    worker._receive(Chunk(b"a!", peer=str(MAX_GROUP_INPUTS)), 1000, worker._active)
    assert worker._active and len(worker._active.inputs) == MAX_GROUP_INPUTS
    worker._receive(Chunk(b"b!", peer="0"), 1001, worker._active)
    worker._receive(Chunk(b"a!", peer="fresh"), 1002, worker._active)
    worker._receive(Chunk(b"!", peer="1"), 1003, worker._active)
    events = delivery.drain_control()
    assert [e.peer for e in events if isinstance(e, Frame) and e.matched_tx_id] == ["1"]
    assert [e.received_at_ns for e in events if isinstance(e, TransactionDone)] == [1003]
    assert any(isinstance(e, ChannelError) and e.code == "receive.error.incomplete" for e in events)


def test_group_udp_retry_starts_with_fresh_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.infrastructure.transports import worker as transport

    monkeypatch.setattr(transport, "MAX_GROUP_INPUTS", 1)
    backend = _GroupBackend()
    delivery = SessionDelivery(lambda _: None)
    clock = FakeClock()
    worker = ChannelWorker(lambda: backend, delivery, clock)
    worker._send_attempt(backend, REQUEST, 1, 1)
    worker._receive(Chunk(b"a", peer="one"), 1, worker._active)
    worker._receive(Chunk(b"a", peer="two"), 2, worker._active)
    worker._receive(Chunk(b"a!", peer="two"), 3, worker._active)
    clock.now = 500_000_000
    worker._expire_active(backend)
    worker._receive(Chunk(b"a!", peer="three"), clock.now + 1, worker._active)
    assert backend.writes == [b"query", b"query"]
    (done,) = [e for e in delivery.drain_control() if isinstance(e, TransactionDone)]
    assert done.status is TxStatus.ANSWERED and done.received_at_ns == clock.now + 1


@pytest.mark.parametrize("host", ["127.0.0.1", "192.0.2.255"])
def test_udp_broadcast_permission_alone_does_not_open_unicast_reply(host: str) -> None:
    from unit.transports.test_udp_backend import make_udp

    from protobench.domain.network import UdpSettings

    backend, _ = make_udp(UdpSettings(remote_host=host, remote_port=7000, broadcast=True))
    backend.open()
    assert backend.reply_peer() == host + ":7000"
    backend.close()


@pytest.mark.parametrize("mask,broadcast", [("255.255.255.192", None), (None, "192.0.2.63")])
def test_udp_directed_broadcast_requires_known_interface(
    mask: str | None, broadcast: str | None
) -> None:
    import socket
    from typing import NamedTuple

    from unit.transports.test_udp_edges import FakeSocket, as_sock

    from protobench.domain.network import UdpSettings
    from protobench.infrastructure.discovery.network import NetSnapshot
    from protobench.infrastructure.transports.udp.backend import UdpBackend

    class Address(NamedTuple):
        family: int
        address: str
        netmask: str | None
        broadcast: str | None

    addr = Address(family=socket.AF_INET, address="192.0.2.1", netmask=mask, broadcast=broadcast)
    backend = UdpBackend(
        UdpSettings(remote_host="192.0.2.63", remote_port=7000, bind_port=0, broadcast=True),
        platform="linux",
        network=lambda: NetSnapshot({"eth": [addr]}, {}),
        socket_factory=lambda *_: as_sock(FakeSocket()),
    )
    backend.open()
    try:
        assert backend.reply_peer() is None
    finally:
        backend.close()
