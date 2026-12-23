"""Session and worker integration for W23 matching, A19, A73 and ambient unsolicited frames."""

from collections.abc import Callable
from functools import partial
import time

import pytest

from protobench import lazy
from protobench.application.exchange import Exchange
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import Backend
from protobench.application.transport.session import ChannelSession, EventKind, Transaction
from protobench.domain.expr import Value
from protobench.domain.frame.builder import build
from protobench.domain.model.layout import Code, Const, Field
from protobench.domain.model.protocol import (
    Command,
    Match,
    Parameter,
    Protocol,
    Receive,
    Settings,
    Timing,
)
from protobench.domain.model.types import Invalid
from protobench.domain.receive import BlockValue, ResponsePlan
from protobench.domain.receive.settings import Compiler
from protobench.domain.resolve.resolver import resolve
from protobench.domain.transport import (
    Chunk,
    LateResponse,
    SendRequest,
    TxStatus,
)
from protobench.infrastructure.receive_regex import compile_pattern
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_session import FakeClock, make_session
from unit.test_channel_worker import FakeBackend

pytestmark = pytest.mark.unit


def compiler() -> Compiler:
    return partial(compile_pattern, load=lazy.load)


def measure_plan(settings: Settings) -> ResponsePlan:
    command = Command(
        "measure",
        None,
        response=(
            Const("head", b"\x99"),
            Field("m", "u8"),
            Field("raw", "i16", byte_order="little", scale=0.5, unit="mAU"),
        ),
        direction="unsolicited",
        match=Match("fixed", offset=0, expected=b"\x99"),
    )
    resolved = resolve(Protocol((), (command,), settings), "measure")
    return ResponsePlan.for_command(resolved, compiler=compiler(), message=True)


def request_protocol(receive: Receive | None = None) -> Protocol:
    settings = Settings(
        receive=receive or Receive("fixed", size=4),
        timing=Timing(response_timeout_ms=300, retries=0),
    )
    read_a = Command(
        "read_a",
        b"\x11",
        params=(Parameter("chan", "u8", default=1),),
        response=(
            Const("pre", b"\x11"),
            Field("chan_echo", "u8"),
            Field("val", "u16", byte_order="little", scale=0.1, unit="V"),
        ),
        match=Match("param", offset=1, param="chan"),
    )
    other = Command(
        "other",
        b"\x22",
        response=(Const("pre", b"\x22"), Field("x", "u16")),
        match=Match("echo"),
    )
    return Protocol((Code("cmd_code"),), (read_a, other), settings)


def status_of(tx: Transaction) -> TxStatus:
    return tx.status


def response_of(tx: Transaction) -> bytes | None:
    return tx.response


def make_real_session(
    backend_factory: Callable[[], Backend],
    clock: FakeClock,
) -> tuple[ChannelSession, list[ChannelWorker]]:
    workers: list[ChannelWorker] = []

    def factory(delivery: SessionDelivery) -> ChannelWorker:
        worker = ChannelWorker(backend_factory, delivery, clock, read_quantum_s=0.005)
        workers.append(worker)
        return worker

    session = ChannelSession("s1", factory, clock)
    return session, workers


def field_values(values: tuple[BlockValue, ...]) -> dict[str, Value]:
    return {v.id: v.value for v in values if v.field}


def open_session(session: ChannelSession, backend: FakeBackend) -> None:
    session.open()
    deadline = time.perf_counter() + 2
    while session.state.value != "open" and time.perf_counter() < deadline:
        session.drain_control()
        time.sleep(0.002)
    session.drain_control()
    assert session.state.value == "open" and backend.opened.is_set()


def test_interleaved_mismatches_never_complete_wrong_transaction_and_decode_unsolicited() -> None:
    backend = FakeBackend()
    clock = FakeClock()
    session, workers = make_real_session(lambda: backend, clock)
    log = Exchange("s1")
    session.delivery.observer = log.post
    protocol = request_protocol()
    ambient = ResponsePlan.for_ambient(protocol.settings, (measure_plan(protocol.settings),))
    session.set_inbound(ambient)
    open_session(session, backend)
    try:
        lease = session.acquire("test")
        tx = session.send_command(lease, protocol, "read_a", {"chan": 0x21}, compiler=compiler())
        deadline = time.perf_counter() + 2
        while not backend.writes and time.perf_counter() < deadline:
            time.sleep(0.002)
        assert backend.writes, "request was not written"

        expected_reply = b"\x11\x21\x2c\x01"
        mismatched_chan = b"\x11\x22\x0a\x00"
        unsolicited_wire = b"\x99\x05\x64\x00"
        backend.incoming.put(Chunk(unsolicited_wire + mismatched_chan))
        time.sleep(0.03)
        session.drain_control()
        session.drain_bulk(time.monotonic_ns(), force=True)
        assert status_of(tx) is TxStatus.SENT
        assert response_of(tx) is None

        backend.incoming.put(Chunk(expected_reply))
        deadline = time.perf_counter() + 2
        while status_of(tx) is not TxStatus.ANSWERED and time.perf_counter() < deadline:
            session.drain_control()
            time.sleep(0.002)
        session.drain_control()
        session.drain_bulk(time.monotonic_ns(), force=True)
        assert status_of(tx) is TxStatus.ANSWERED and response_of(tx) == expected_reply
        assert tx.command_id == "read_a"
        assert field_values(tx.decoded)["val"] == pytest.approx(30.0)

        rx_records = [r for r in log.since(0).records if r.direction == "rx"]
        assert len(rx_records) == 3
        unsolicited_records = [r for r in rx_records if r.tx_ref is None]
        assert len(unsolicited_records) == 2
        matched_records = [r for r in rx_records if r.tx_ref == tx.tx_id]
        assert len(matched_records) == 1 and matched_records[0].command_id == "read_a"
        decoded_u = [r for r in unsolicited_records if r.command_id == "measure"]
        assert len(decoded_u) == 1
        assert field_values(decoded_u[0].decoded)["raw"] == pytest.approx(50.0)
        assert all(r.unsolicited for r in unsolicited_records)
        assert not matched_records[0].unsolicited
    finally:
        session.close()
        assert workers[0].join(2)


def test_fixed_regex_and_next_match_modes_in_worker() -> None:
    backend = FakeBackend()
    clock = FakeClock()
    session, workers = make_real_session(lambda: backend, clock)
    settings = Settings(receive=Receive("fixed", size=4), timing=Timing(1000, 0))
    fixed_cmd = Command(
        "fixed_cmd",
        b"\x10",
        response=(Field("body", "bytes", size=4),),
        match=Match("fixed", offset=0, expected=b"\xaa"),
    )
    nxt_cmd = Command(
        "next_cmd",
        b"\x11",
        response=(Field("body", "bytes", size=4),),
        match=Match("next"),
    )
    rx_cmd = Command(
        "rx_cmd",
        b"\x12",
        response=(Field("body", "bytes", size=4),),
        match=Match("regex", pattern=r"OK[0-9]{2}", timeout_ms=50),
    )
    u = measure_plan(settings)
    proto = Protocol((Code("cmd"),), (fixed_cmd, nxt_cmd, rx_cmd), settings)
    ambient = ResponsePlan.for_ambient(settings, (u,))
    session.set_inbound(ambient)
    open_session(session, backend)
    try:
        lease = session.acquire("test")

        def exchange(cmd_id: str, frames: tuple[bytes, ...], expected: bytes) -> None:
            before = len(backend.writes)
            tx = session.send_command(lease, proto, cmd_id, compiler=compiler())
            deadline = time.perf_counter() + 2
            while len(backend.writes) <= before and time.perf_counter() < deadline:
                time.sleep(0.002)
            assert len(backend.writes) > before, cmd_id
            for frame in frames:
                backend.incoming.put(Chunk(frame))
            deadline = time.perf_counter() + 2
            while (
                status_of(tx)
                in (
                    TxStatus.QUEUED,
                    TxStatus.SENT,
                )
                and time.perf_counter() < deadline
            ):
                session.drain_control()
                time.sleep(0.002)
            assert status_of(tx) is TxStatus.ANSWERED and response_of(tx) == expected

        exchange("fixed_cmd", (b"\xbb\xaa\x00\x00", b"\xaa\xbb\x00\x00"), b"\xaa\xbb\x00\x00")
        exchange("rx_cmd", (b"NO42", b"OK42"), b"OK42")
        exchange(
            "next_cmd",
            (b"\x99\x05\x64\x00", b"\x51\x00\x00\x00"),
            b"\x51\x00\x00\x00",
        )
    finally:
        session.close()
        assert workers[0].join(2)


def test_await_none_completes_on_write_and_idle_ambient_decodes_split_unsolicited() -> None:
    backend = FakeBackend()
    clock = FakeClock()
    session, workers = make_real_session(lambda: backend, clock)
    log = Exchange("s1")
    session.delivery.observer = log.post
    settings = Settings(receive=Receive("fixed", size=4), timing=Timing(500, 0))
    fire = Command("fire", b"\x10", await_mode="none", response=None, match=Match("next"))
    u = measure_plan(settings)
    proto = Protocol((Code("cmd"),), (fire,), settings)
    ambient = ResponsePlan.for_ambient(settings, (u,))
    session.set_inbound(ambient)
    open_session(session, backend)
    try:
        lease = session.acquire("test")
        tx = session.send_command(lease, proto, "fire", compiler=compiler())
        deadline = time.perf_counter() + 2
        while status_of(tx) is TxStatus.QUEUED and time.perf_counter() < deadline:
            session.drain_control()
            time.sleep(0.002)
        assert status_of(tx) is TxStatus.SENT

        wire = b"\x99\x07\x0a\x00"
        backend.incoming.put(Chunk(wire[:3]))
        backend.incoming.put(Chunk(wire[3:]))
        deadline = time.perf_counter() + 2
        while time.perf_counter() < deadline:
            session.drain_control()
            session.drain_bulk(time.monotonic_ns(), force=True)
            if any(r.command_id == "measure" for r in log.since(0).records):
                break
            time.sleep(0.002)
        u_rows = [r for r in log.since(0).records if r.command_id == "measure"]
        assert len(u_rows) == 1
        assert u_rows[0].tx_ref is None and u_rows[0].unsolicited
        assert field_values(u_rows[0].decoded)["m"] == 7
        assert field_values(u_rows[0].decoded)["raw"] == 5.0

        with pytest.raises(Invalid):
            session.send_command(lease, proto, "measure", compiler=compiler())
    finally:
        session.close()
        assert workers[0].join(2)


def test_a73_late_reply_after_cancel_is_late_response_and_holds_next_send() -> None:
    backend = FakeBackend()
    clock = FakeClock()
    clock.now = 1_000_000_000
    session, workers = make_real_session(lambda: backend, clock)
    open_session(session, backend)
    try:
        lease = session.acquire("test")
        proto = request_protocol(Receive("fixed", size=4))
        t1 = session.send_command(lease, proto, "read_a", {"chan": 1}, compiler=compiler())
        deadline = time.perf_counter() + 2
        while not backend.writes and time.perf_counter() < deadline:
            time.sleep(0.002)
        t1.cancel()
        deadline = time.perf_counter() + 2
        while status_of(t1) is not TxStatus.CANCELLED and time.perf_counter() < deadline:
            session.drain_control()
            time.sleep(0.002)
        assert status_of(t1) is TxStatus.CANCELLED

        t2 = session.send_command(lease, proto, "read_a", {"chan": 2}, compiler=compiler())
        session.drain_control()
        raw_late: list[LateResponse] = []
        unsub = session.subscribe(
            frozenset({EventKind.LATE_RESPONSE}),
            lambda e: raw_late.append(e) if isinstance(e, LateResponse) else None,
        )
        backend.incoming.put(Chunk(b"\x11\x01\x2c\x01"))
        deadline = time.perf_counter() + 1.0
        while not raw_late and time.perf_counter() < deadline:
            session.drain_control()
            time.sleep(0.002)
        unsub()
        assert len(raw_late) == 1 and raw_late[0].tx_id == t1.tx_id
        assert status_of(t2) is TxStatus.QUEUED
        expected_first = build(resolve(proto, "read_a"), {"chan": 1}).wire
        assert backend.writes == [expected_first]

        clock.now += 400_000_000  # past t1's 300 ms original deadline
        deadline = time.perf_counter() + 2
        while len(backend.writes) < 2 and time.perf_counter() < deadline:
            session.drain_control()
            time.sleep(0.002)
        assert len(backend.writes) == 2
        backend.incoming.put(Chunk(b"\x11\x02\x2c\x01"))
        deadline = time.perf_counter() + 2
        while status_of(t2) is not TxStatus.ANSWERED and time.perf_counter() < deadline:
            session.drain_control()
            time.sleep(0.002)
        assert status_of(t2) is TxStatus.ANSWERED
    finally:
        session.close()
        assert workers[0].join(2)


def test_session_set_inbound_ignores_fake_worker_without_hook() -> None:
    session, _worker, _clock = make_session()
    session.open()
    session.drain_control()
    session.set_inbound(None)
    session.close()


def test_send_request_receive_type_accepts_response_plan() -> None:
    plan = measure_plan(Settings(receive=Receive("fixed", size=4)))
    req = SendRequest(1, b"x", expect_response=True, timeout_ms=100, receive=plan)
    assert req.receive is plan
