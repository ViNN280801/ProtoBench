from collections import deque
from pathlib import Path
from sys import getsizeof
import csv
import json
import pytest

from protobench.application.exchange import Exchange, Record, display_bytes
from protobench.domain.devices import ChannelKind
from protobench.domain.receive import Received
from protobench.domain.transport import Rx, Tx, Frame, TransactionDone, TxStatus, ChannelError
from protobench.domain.terminal import CommandLine
from protobench.infrastructure.capture import serialize


def test_record_memory_is_bounded_and_counts_survive_clear() -> None:
    log = Exchange("s1", limit=2, budget=1500)
    log.post(Tx(1, b"ab", 1))
    log.post(Rx(2, b"xy"))
    log.post(Frame(2, b"xy"))
    assert [r.raw for r in log.since(0).records] == [b"ab", b"xy"]
    log.post(Rx(3, b"z"))
    assert log.since(0).lost == 1
    log.post(Rx(4, b"x" * 1050))
    assert log.since(2).lost == 3
    log.post(Rx(5, b"x" * 1600))
    assert not log.since(0).records and log.since(0).lost == 5
    log.clear()
    log.post(ChannelError("channel.error.not_open"))
    log.post(TransactionDone(1, TxStatus.TIMEOUT))
    assert log.since(0).lost == 0
    assert log.stats.rx_bytes == 2653 and log.stats.errors == log.stats.timeouts == 1
    log.reset_stats()
    assert log.stats.rx_bytes == 0


def test_immediate_eviction_does_not_retain_pending_rx() -> None:
    log = Exchange("s", budget=1024)
    for i in range(10):
        log.post(Rx(i, bytes([i]) * 2048))
    log.post(Rx(10, b"x" * 2048, chunk_id=1))
    assert log.since(0).lost == 11
    assert not log._rx_pending and not log._chunk_seqs
    log.post(Rx(11, b"x"))
    log.post(Frame(12, b"x", received=Received(b"x", b"x", 12, command_id="ok")))
    (row,) = log.since(0).records
    assert row.command_id == "ok"


def test_decode_cursor_survives_a_long_pause_without_replaying_new_rows() -> None:
    log = Exchange("s")
    log.post(Rx(1, b"a"))
    log.post(Rx(2, b"b"))
    paused = log.since(0)
    log.post(Frame(3, b"a", received=Received(b"a", b"a", 3, command_id="early")))
    active = log.since(paused.last, revision=paused.revision)
    assert [r.seq for r in active.updated] == [1]

    # The second original row decodes after many newer rows have already arrived.
    for i in range(4, 5004):
        log.post(Rx(i, b"x", chunk_id=i))
        received = Received(b"x", b"x", i, command_id="new")
        log.post(Frame(i, b"x", received=received, chunk_id=i))
    log.post(Frame(5004, b"b", received=Received(b"b", b"b", 5004, command_id="late")))

    recent = log.since(active.last, revision=active.revision)
    resumed = log.since(paused.last, revision=paused.revision)
    assert [r.seq for r in recent.updated] == [2]
    assert {r.seq: r.command_id for r in resumed.updated} == {1: "early", 2: "late"}
    assert len(resumed.records) == 5000
    assert all(r.command_id == "new" for r in resumed.records)
    assert not log.since(resumed.last, revision=resumed.revision).updated
    assert not log.since(paused.last).updated
    assert all(not r.frames for r in paused.records)


def test_escapes_and_hex() -> None:
    assert CommandLine("hex", "00ff 1C").data() == b"\0\xff\x1c"
    assert CommandLine("text", r"Hi\r\n\t\\\xFF", "crlf").data() == b"Hi\r\n\t\\\xff\r\n"


@pytest.mark.parametrize(
    "mode,text",
    [
        ("hex", "a"),
        ("hex", "0 z"),
        ("text", "\\"),
        ("text", r"\x3"),
        ("text", r"\x+1"),
        ("text", r"\q"),
    ],
)
def test_errors(mode: str, text: str) -> None:
    with pytest.raises(ValueError):
        CommandLine(mode, text).data()


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r", "\n", "  ="])
def test_export(prefix: str) -> None:
    payload = (prefix + "1+2").encode()
    record = Record("s1", 1, 0, 0, ChannelKind.SERIAL, "rx", payload, peer=prefix + "evil")
    cells = next(csv.reader([serialize(record, "csv").decode()]))
    assert "'" + prefix + "evil" in cells
    assert bytes.fromhex(json.loads(serialize(record, "jsonl"))["hex"]) == payload
    assert serialize(record, "bin") == payload
    assert payload.hex(" ").upper() == display_bytes(payload, "hex")


@pytest.mark.parametrize(
    ("mode", "shown"),
    [
        ("hex", "41 FF"),
        ("ascii", "A."),
        ("mixed", "41 FF  |A.|"),
        ("decimal", "65 255"),
        ("binary", "01000001 11111111"),
    ],
)
def test_views_and_timestamps(mode: str, shown: str) -> None:
    log = Exchange("s1")
    log.post(Rx(501, b""))
    log.post(Tx(1234501, b"A\xff", 3))
    log.resize(1)
    (r,) = log.since(1).records
    assert r.stamp("delta", 6) == "0.001234"
    assert r.stamp("relative", 0) == "0"
    assert display_bytes(r.raw, mode) == shown
    assert shown.encode() in serialize(r, "txt", mode)
    assert not log.since(2).records


def test_manual_gate_and_completion() -> None:
    from unit.test_channel_lease import make_session
    from protobench.application.transport.session import SessionStateError

    session, worker = make_session()
    session.set_experiment_running(True)
    with pytest.raises(SessionStateError):
        session.send_manual(b"no")
    session.set_experiment_running(False)
    lease = session.acquire("program")
    with pytest.raises(SessionStateError):
        session.send_manual(b"no")
    lease.release()
    tx = session.send_manual(b"ok")
    assert session.manual_allowed is False
    assert worker.delivery
    worker.delivery.put(TransactionDone(tx.tx_id, TxStatus.SENT))
    session.drain_control()
    assert tx.lease.released and not worker.cancelled
    assert bool(session.manual_allowed)
    session.close()
    with pytest.raises(SessionStateError):
        session.send_manual(b"no")
    assert bool(session.manual_allowed)


@pytest.mark.parametrize("fail", [False, True])
def test_partial_write(tmp_path: Path, fail: bool) -> None:
    from unit.test_channel_worker import FakeBackend, make_worker, wait_for
    from protobench.application.exchange import Capture
    from protobench.domain.transport import SendRequest
    from protobench.infrastructure.capture import Writer

    class Split(FakeBackend):
        def write(self, data: bytes, timeout_s: float) -> int:
            if self.writes and fail:
                raise OSError("disconnected")
            return super().write(data[:2], timeout_s)

    backend = Split()
    worker, delivery, events = make_worker(backend)
    log = Exchange("partial")
    writer = Writer(Capture(str(tmp_path), "partial", "bin"))
    log.set_sink("bin", writer)
    delivery.observer = log.post
    worker.start()
    try:
        wait_for(delivery, events, backend.opened.is_set)
        worker.submit(SendRequest(42, b"ABCD"))
        wait_for(delivery, events, lambda: any(isinstance(e, TransactionDone) for e in events))
    finally:
        worker.close()
        worker.join(1)
        writer.stop()
    assert writer.wait(2)
    expected = b"AB" if fail else b"ABCD"
    assert b"".join(backend.writes) == expected
    assert log.stats.tx_bytes == len(expected) and log.stats.tx_frames == 1
    assert [(r.raw, r.tx_ref) for r in log.since(0).records if r.direction == "tx"] == [
        (expected, 42)
    ]
    assert log.stats.errors == int(fail)
    assert next(tmp_path.glob("*.bin")).read_bytes() == expected


def test_metadata_memory_budget() -> None:
    import tracemalloc
    from protobench.application.exchange import MIB

    log = Exchange("bounded", limit=2_000_000, budget=MIB)
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        for i in range(6000):
            log.post(Rx(i, b"x", f"127.0.0.1:{1234 + i % 2}"))
        used = tracemalloc.get_traced_memory()[0] - before
        assert 0 < used < MIB
        assert log.since(0).lost
        for i in range(600):
            log.post(
                ChannelError(
                    "channel.error.write_failed", (("detail", chr(0x410) * 3000 + str(i)),)
                )
            )
        assert tracemalloc.get_traced_memory()[0] - before < MIB
        assert 0 < len(log.since(0).records) < 200
    finally:
        if not tracing:
            tracemalloc.stop()
    log.post(Rx(9, b"x" * MIB))
    assert not log.since(0).records


@pytest.mark.parametrize("mode", ["selected", "mixed", "all", "single", "zero"])
def test_real_server_reports_actual_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    import socket
    from unit.test_channel_worker_network import free_port, make_worker, wait_for
    from protobench.application.exchange import Capture
    from protobench.domain.network import TcpSettings
    from protobench.domain.transport import ChannelState, PeersChanged, StateChanged, SendRequest
    from protobench.infrastructure.capture import Writer
    from protobench.infrastructure.transports.tcp.backend import TcpServerBackend

    port = free_port()
    server = TcpServerBackend(
        TcpSettings(role="server", host="127.0.0.1", port=port, max_clients=2), platform="win32"
    )
    worker, delivery, events = make_worker(lambda: server)
    log = Exchange("server")
    log.configure(ChannelKind.TCP_SERVER, False)
    writer = Writer(Capture(str(tmp_path), "server", "jsonl"))
    log.set_sink("jsonl", writer)
    delivery.observer = log.post
    worker.start()
    try:
        wait_for(
            delivery,
            events,
            lambda: any(
                isinstance(e, StateChanged) and e.state == ChannelState.OPEN for e in events
            ),
        )
        with (
            socket.create_connection(("127.0.0.1", port), 2) as a,
            socket.create_connection(("127.0.0.1", port), 2) as b,
        ):
            wait_for(
                delivery,
                events,
                lambda: any(isinstance(e, PeersChanged) and len(e.peers) == 2 for e in events),
            )
            first, second = (f"127.0.0.1:{sock.getsockname()[1]}" for sock in (a, b))
            split_port = (b if mode == "mixed" else a).getsockname()[1]
            original = socket.socket.send

            def split(sock: socket.socket, data: memoryview, flags: int = 0) -> int:
                if sock.getsockname()[1] == port and mode == "zero":
                    raise ConnectionResetError("connection lost")
                if sock.getsockname()[1] == port and sock.getpeername()[1] == split_port:
                    if bytes(data) == b"CD" and mode in ("selected", "mixed"):
                        raise OSError("disconnected after AB")
                    data = data[:2]
                return original(sock, data, flags)

            monkeypatch.setattr(socket.socket, "send", split)
            worker.submit(
                SendRequest(7, b"ABCD", target=first if mode in ("selected", "single") else None)
            )
            wait_for(delivery, events, lambda: any(isinstance(e, TransactionDone) for e in events))
            expected: dict[str, bytes] = {}
            if mode != "zero":
                expected[first] = b"AB" if mode == "selected" else b"ABCD"
                if mode in ("mixed", "all"):
                    expected[second] = b"AB" if mode == "mixed" else b"ABCD"
            for addr, client in ((first, a), (second, b)):
                if addr in expected:
                    with client.makefile("rb") as stream:
                        assert stream.read(len(expected[addr])) == expected[addr]
    finally:
        worker.close()
        assert worker.join(1)
        writer.stop()
    assert writer.wait(2)
    (done,) = [e for e in events if isinstance(e, TransactionDone)]
    assert done.status == (TxStatus.ERROR if mode in ("selected", "zero") else TxStatus.SENT)
    assert log.stats.errors == int(mode in ("selected", "zero"))
    rows = [r for r in log.since(0).records if r.direction == "tx"]
    assert {r.peer: r.raw for r in rows} == expected and all(r.tx_ref == 7 for r in rows)
    assert log.stats.tx_bytes == sum(map(len, expected.values()))
    assert log.stats.tx_frames == len(expected) == len(rows)
    saved = [json.loads(line) for line in next(tmp_path.glob("*.jsonl")).read_bytes().splitlines()]
    assert [(r["peer"], r["hex"], r["tx_ref"]) for r in saved if r["direction"] == "tx"] == [
        (r.peer, r.raw.hex(), 7) for r in rows
    ]


@pytest.mark.parametrize("mode", ["timeout", "retry", "unsolicited"])
def test_fragment_owner(mode: str) -> None:
    from unit.test_channel_worker_network import PeerBackend, make_worker, wait_for
    from protobench.domain.transport import Chunk, SendRequest

    class Parts(PeerBackend):
        def write(self, data: bytes, timeout_s: float) -> int:
            if data == b"first" and not self.writes:
                self.incoming.put(Chunk(b"old", False, "A"))
            return super().write(data, timeout_s)

    backend = Parts()
    backend.peers_value = ("A", "B")
    worker, delivery, events = make_worker(lambda: backend)
    log = Exchange("fragment")
    delivery.observer = log.post
    worker.start()
    try:
        if mode == "unsolicited":
            backend.incoming.put(Chunk(b"old", False, "A"))
            backend.incoming.put(Chunk(b"sync", True, "B"))
            wait_for(delivery, events, lambda: any(isinstance(e, Frame) for e in events))
        else:
            worker.submit(
                SendRequest(
                    1,
                    b"first",
                    target="A",
                    expect_response=True,
                    timeout_ms=300,
                    retries=int(mode == "retry"),
                )
            )
        if mode != "retry":
            worker.submit(
                SendRequest(2, b"second", target="A", expect_response=True, timeout_ms=1000)
            )
        wait_for(
            delivery, events, lambda: len(backend.writes) == (1 if mode == "unsolicited" else 2)
        )
        backend.incoming.put(Chunk(b"end", True, "A"))
        backend.incoming.put(Chunk(b"fresh", True, "A"))
        wait_for(
            delivery,
            events,
            lambda: any(isinstance(e, TransactionDone) and e.response == b"fresh" for e in events),
        )
        owner = 1 if mode == "retry" else 2
        assert [
            (e.tx_id, e.response)
            for e in events
            if isinstance(e, TransactionDone) and e.status == TxStatus.ANSWERED
        ] == [(owner, b"fresh")]
        assert [
            e.tx_id
            for e in events
            if isinstance(e, TransactionDone) and e.status == TxStatus.TIMEOUT
        ] == ([1] if mode == "timeout" else [])
        wanted = [(b"oldend", None), (b"fresh", owner)]
        assert [
            (e.data, e.matched_tx_id) for e in events if isinstance(e, Rx) and e.peer == "A"
        ] == wanted
        assert [
            (e.data, e.matched_tx_id) for e in events if isinstance(e, Frame) and e.peer == "A"
        ] == wanted
        assert [
            (r.raw, r.tx_ref) for r in log.since(0).records if r.direction == "rx" and r.peer == "A"
        ] == wanted
    finally:
        worker.close()
        assert worker.join(1)


@pytest.mark.parametrize("fragment", [False, True])
def test_read_on_deadline_cannot_answer_retry(fragment: bool) -> None:
    from unit.test_channel_worker_network import PeerBackend, wait_for
    from protobench.application.transport.delivery import SessionDelivery
    from protobench.domain.transport import Chunk, SendRequest
    from protobench.infrastructure.transports.worker import ChannelWorker

    class Clock:
        value = 0

        def monotonic_ns(self) -> int:
            return self.value

    clock = Clock()

    class Edge(PeerBackend):
        def write(self, data: bytes, timeout_s: float) -> int:
            if not self.writes:
                if fragment:
                    self.incoming.put(Chunk(b"old", False, "A"))
                self.incoming.put(Chunk(b"end", True, "A"))
            else:
                self.incoming.put(Chunk(b"new", True, "A"))
            return super().write(data, timeout_s)

        def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
            chunk = super().read(max_bytes, timeout_s)
            if chunk and chunk.frame_complete:
                clock.value += 10_000_000 if chunk.data == b"end" else 1
            return chunk

    backend = Edge()
    backend.peers_value = ("A",)
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    events: list[object] = []
    worker.start()
    try:
        worker.submit(
            SendRequest(1, b"query", target="A", expect_response=True, timeout_ms=10, retries=1)
        )
        wait_for(
            delivery,
            events,
            lambda: any(isinstance(e, TransactionDone) and e.response == b"new" for e in events),
        )
        expected = [(b"oldend" if fragment else b"end", None, 10_000_000), (b"new", 1, 10_000_001)]
        assert [(e.data, e.matched_tx_id, e.t_ns) for e in events if isinstance(e, Rx)] == expected
        assert [
            (e.data, e.matched_tx_id, e.t_ns) for e in events if isinstance(e, Frame)
        ] == expected
        (done,) = [e for e in events if isinstance(e, TransactionDone)]
        assert done.status == TxStatus.ANSWERED and done.response == b"new"
        assert done.received_at_ns == 10_000_001
    finally:
        worker.close()
        assert worker.join(1)


def test_chunk_index_drops_evicted_ids_without_a_fixed_history_window() -> None:
    log = Exchange("s", limit=4)
    for seq in range(1, 400):
        log.post(Rx(seq, b"x", chunk_id=seq))
    assert set(log._chunk_seqs) == {396, 397, 398, 399}
    log.resize(1)
    assert set(log._chunk_seqs) == {399}
    log.clear()
    assert not log._chunk_seqs


def test_legacy_pending_queues_stay_smaller_than_the_budget_for_distinct_replies() -> None:
    budget = 65536
    log = Exchange("s", budget=budget)
    for seq in range(1000):
        log.post(Rx(seq, seq.to_bytes(4, "big")))
    pending = log._rx_pending
    assert len(pending) == len(log.since(0).records) > 0
    # Count only the extra table, keys and queues. Records own the payloads.
    extra = getsizeof(pending) + sum(getsizeof(k) for k in pending)
    extra += sum(getsizeof(v) for v in pending.values() if isinstance(v, (deque, tuple)))
    assert extra < budget


def test_legacy_duplicates_shrink_after_eviction_and_decode_in_fifo_order() -> None:
    log = Exchange("s", limit=3)
    for seq in range(1, 4):
        log.post(Rx(seq, b"x", peer="p", matched_tx_id=9))
    log.post(Rx(4, b"x", peer="other", matched_tx_id=9))
    for command in ("second", "third"):
        answer = Received(b"x", b"x", 5, command_id=command)
        log.post(Frame(5, b"x", 9, "p", answer))
        assert all(not isinstance(entry, deque) for entry in log._rx_pending.values())
    assert [r.command_id for r in log.since(0).records] == ["second", "third", None]
    log.post(Frame(6, b"x", 9, "other", Received(b"x", b"x", 6, command_id="fourth")))
    assert not log._rx_pending
    assert log.since(0).records[-1].command_id == "fourth"


@pytest.mark.parametrize("evict", [True, False])
def test_legacy_fifo_does_not_pin_the_first_payload_after_removal(evict: bool) -> None:
    log = Exchange("s")
    for seq in range(1, 6):
        log.post(Rx(seq, bytes(bytearray(b"same"))))
    original = log.since(0).records
    for i, row in enumerate(original):
        (key,) = log._rx_pending
        assert key[0] is row.raw
        if evict and i < 4:
            log.resize(4 - i)
        else:
            answer = Received(b"same", b"same", i, command_id=str(i))
            log.post(Frame(i, b"same", received=answer))
            assert log.enrich(row).command_id == str(i)
    assert not log._rx_pending
