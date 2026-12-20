"""Real local W7 and W8 channels. Only the in-process mirror advances virtual time."""

from __future__ import annotations

import os
import socket
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, closing

import pytest

from protobench import lazy
from protobench.application.transport.ports import Backend
from protobench.domain.network import TcpSettings, UdpSettings
from protobench.domain.serial import SerialSettings
from protobench.domain.transport import Chunk
from protobench.domain.simulator import (
    CableUnplugged,
    CorruptedCrc,
    Device,
    Disconnecting,
    Echo,
    Faults,
    Flood,
    Fragmented,
    FrozenDevice,
    Garbage,
    Intermittent,
    Malicious,
    Oversized,
    PartialThenFrozen,
    Perfect,
    Register,
    Repeating,
    Scheduler,
    Silent,
    SlowTrickle,
    WorksThenDisconnects,
    ZeroRead,
)
from protobench.infrastructure.simulator_net import tcp_server, udp_server, pty_pair
from protobench.infrastructure.transports.loopback import LoopbackBackend
from protobench.infrastructure.transports.serial.backend import PySerialBackend
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.udp.backend import UdpBackend

pytestmark = pytest.mark.integration


def datagram(port: int) -> UdpBackend:
    return UdpBackend(UdpSettings(bind_port=0, remote_port=port), platform=sys.platform)


def stream(port: int) -> TcpClientBackend:
    return TcpClientBackend(TcpSettings(port=port), platform=sys.platform)


@pytest.mark.parametrize(
    ("factory", "expected"),
    [
        (lambda: Perfect((b"ok",)), b"ok"),
        (Echo, b"q"),
        (Silent, None),
        (FrozenDevice, None),
        (lambda: PartialThenFrozen(b"h"), b"h"),
        (lambda: SlowTrickle((b"abc",)), b"a"),
        (lambda: Fragmented((b"abc",)), b"ab"),
        (lambda: Flood(limit=3), b"\x00\x01\x02"),
        (lambda: Repeating(b"xyz"), b"xyz"),
        (lambda: Garbage(b"noise"), b"noise"),
        (lambda: CorruptedCrc((b"abc",)), b"abd"),
        (lambda: Oversized(2), b"\x00\x01"),
        (lambda: Malicious(limit=3), b"\xc0" * 3),
        (lambda: Intermittent((b"ok",), every=1, outage_ns=5), b"ok"),
        (lambda: Disconnecting((b"abc",), after_bytes=1), b"a"),
        (lambda: WorksThenDisconnects((b"ok",)), b"ok"),
        (ZeroRead, b""),
    ],
    ids=[
        "perfect",
        "echo",
        "silent",
        "frozen",
        "partial",
        "trickle",
        "fragmented",
        "flood",
        "repeating",
        "garbage",
        "crc",
        "oversized",
        "malicious",
        "intermittent",
        "disconnecting",
        "works",
        "zero",
    ],
)
def test_udp_wire_matches_the_virtual_device(
    factory: Callable[[], Device], expected: bytes | None
) -> None:
    with closing(LoopbackBackend(factory(), Scheduler())) as virtual:
        virtual.open()
        virtual.write(b"q", 0)
        reply = virtual.read(32, 1)
        assert (reply.data if reply else None) == expected

    with udp_server(factory()) as server, closing(datagram(server.port)) as client:
        client.open()
        assert client.write(b"q", 1) == 1
        assert server.poll(1)
        if isinstance(server.device, (ZeroRead, SlowTrickle)):
            assert server.poll(1)
        reply = client.read(64, 1 if expected is not None else 0)
        assert (reply.data if reply else None) == expected


def test_cable_unplugged_closes_real_tcp_connection() -> None:
    with tcp_server(CableUnplugged()) as server, closing(stream(server.port)) as client:
        client.open()
        with pytest.raises(ConnectionError):
            server.poll(1)
        with pytest.raises(ConnectionError):
            client.read(8, 1)


def test_tcp_stream_disconnect_after_partial_bytes() -> None:
    with (
        tcp_server(Disconnecting((b"12345",), after_bytes=2)) as server,
        closing(stream(server.port)) as client,
    ):
        client.open()
        assert server.poll(1)
        reply = client.read(5, 1)
        assert reply and reply.data == b"12"
        with pytest.raises(ConnectionError):
            server.poll(1)
        with pytest.raises(ConnectionError):
            client.read(1, 1)


@pytest.mark.parametrize(
    "host", ["", "localhost", "0.0.0.0", "::1", "127.0.0.2", "127.1", "127.0.0.1\x00"]
)
@pytest.mark.parametrize("factory", [tcp_server, udp_server])
def test_simulator_binds_only_literal_loopback(
    host: str, factory: Callable[..., AbstractContextManager[object]]
) -> None:
    with pytest.raises(ValueError), factory(Echo(), host=host):
        pytest.fail("unsafe bind")


def test_udp_second_sender_cannot_capture_the_first_peers_data() -> None:
    with (
        udp_server(Echo()) as server,
        closing(datagram(server.port)) as client,
        closing(datagram(server.port)) as other,
    ):
        client.open()
        other.open()
        client.write(b"", 1)
        assert server.poll(1)
        reply = client.read(10, 1)
        assert reply and reply.data == b""
        other.write(b"two", 1)
        client.write(b"one", 1)
        server.poll(1)
        server.poll(0)
        assert other.read(8, 0) is None
        reply = client.read(8, 1)
        assert reply and reply.data == b"one"


def test_tcp_peer_close_and_idle_listener() -> None:
    with tcp_server(Echo()) as server:
        assert not server.poll(0)
        with socket.create_connection(("127.0.0.1", server.port), timeout=1) as sock:
            sock.sendall(b"x")
            assert server.poll(1)
            assert sock.recv(1) == b"x"
        with pytest.raises(ConnectionError):
            server.poll(1)


def serial_port(path: str) -> Backend:
    return PySerialBackend(
        SerialSettings(port=path, exclusive="://" in path), lazy.serial, platform=sys.platform
    )


@pytest.mark.parametrize("serial", [True, False])
def test_tcp_socket_serial_and_native_client(serial: bool) -> None:
    with tcp_server(Echo()) as server:
        client = serial_port(f"socket://127.0.0.1:{server.port}") if serial else stream(server.port)
        with closing(client):
            client.open()
            assert client.write(b"\x00\xdb", 1) == 2
            assert server.poll(1)
            reply = client.read(2, 1)
            assert reply and reply.data == b"\x00\xdb"


def test_loop_serial_matches_in_process_echo() -> None:
    with (
        closing(serial_port("loop://")) as serial,
        closing(LoopbackBackend(Echo(), Scheduler())) as virtual,
    ):
        serial.open()
        virtual.open()
        data = b"\x16\x5b"
        assert serial.write(data, 1) == virtual.write(data, 0) == len(data)
        assert serial.read(2, 1) == virtual.read(2, 0)


def test_pty_pair_and_wrong_platform() -> None:
    if os.name != "posix":
        with pytest.raises(NotImplementedError), pty_pair(Echo()):
            pytest.fail("PTY is POSIX-only")
        return
    with pty_pair(Echo()) as server, closing(serial_port(server.path)) as client:
        client.open()
        client.write(b"\x00\xff", 1)
        assert server.poll(1)
        reply = client.read(2, 1)
        assert reply and reply.data == b"\x00\xff"

    with (
        pty_pair(Intermittent((b"a", b"b"), every=1, outage_ns=1)) as endpoint,
        closing(serial_port(endpoint.path)) as port,
    ):
        port.open()
        assert endpoint.poll(1)
        assert port.read(1, 1) == Chunk(b"a")
        with pytest.raises(ConnectionError):
            endpoint.poll(0)
        assert endpoint.poll(1)
        assert port.read(1, 1) == Chunk(b"b")

    with (
        pty_pair(Register(read=b"?", write=b"=", tick_ns=10**15)) as terminal,
        closing(serial_port(terminal.path)) as register,
    ):
        register.open()
        for part in (b"=", b"A?"):
            register.write(part, 1)
            assert terminal.poll(1)
        assert register.read(1, 1) == Chunk(b"A")


def test_server_survives_peer_disconnect_without_crossing_sessions() -> None:
    with tcp_server(Echo()) as server:
        for data in (b"x", b"y"):
            with closing(stream(server.port)) as client:
                client.open()
                client.write(data, 1)
                assert server.poll(1)
                reply = client.read(1, 1)
                assert reply and reply.data == data
            with pytest.raises(ConnectionError):
                server.poll(1)
        with pytest.raises(ValueError):
            server.poll(-1)
    with pytest.raises(ConnectionError):
        server.poll(0)


def test_udp_does_not_consume_a_queued_packet_from_another_sender() -> None:
    with (
        udp_server(Echo()) as server,
        closing(datagram(server.port)) as first,
        closing(datagram(server.port)) as second,
    ):
        first.open()
        second.open()
        first.write(b"1", 1)
        second.write(b"2", 1)
        server.poll(1)
        server.poll(0)
        reply = first.read(1, 1)
        assert reply and reply.data == b"1"
        assert first.read(1, 0) is None


@pytest.mark.parametrize("udp", [False, True])
def test_continuous_output_still_consumes_peer_input(udp: bool) -> None:
    factory = udp_server if udp else tcp_server
    backend = datagram if udp else stream
    device = Repeating(b"x")
    with factory(device) as server, closing(backend(server.port)) as client:
        client.open()
        for command in (b"1", b"2"):
            client.write(command, 1)
            for _ in range(4):
                assert server.poll(1)
                response = client.read(1, 1)
                assert response and response.data == b"x"
                if device.consumed_count == int(command):
                    break
            assert device.consumed_count == int(command)


@pytest.mark.parametrize("udp", [True, False])
def test_script_resumes_on_same_endpoint_after_outage(udp: bool) -> None:
    device = Intermittent((b"a", b"b"), every=1, outage_ns=1)
    factory = udp_server if udp else tcp_server
    backend = datagram if udp else stream
    with factory(device) as server, closing(backend(server.port)) as client:
        client.open()
        if udp:
            client.write(b"q", 1)
        assert server.poll(1)
        first = client.read(1, 1)
        assert first and first.data == b"a"
        with pytest.raises(ConnectionError):
            server.poll(0)
        if not udp:
            client.close()
            client.open()
        assert server.poll(0.2)
        second = client.read(1, 1)
        assert second and second.data == b"b"


def test_early_socket_wakeup_waits_until_zero_read_is_due(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from protobench.infrastructure import simulator_net as net

    clock = Scheduler()
    monkeypatch.setattr(net, "PerfCounterClock", lambda: clock)
    with udp_server(ZeroRead()) as server, closing(datagram(server.port)) as client:
        client.open()
        client.write(b"x", 1)
        assert server.poll(1)
        waits: list[float] = []

        def wait(
            readers: list[object], writers: list[object], errors: list[object], timeout: float
        ) -> tuple[list[object], list[object], list[object]]:
            if readers and timeout > 0:
                waits.append(timeout)
                clock.advance_to(999_999 if len(waits) == 1 else 1_000_000)
            return [], writers, []

        monkeypatch.setattr(net, "select", SimpleNamespace(select=wait))
        assert server.poll(1)
        assert clock.monotonic_ns() == 1_000_000 and len(waits) == 2
        reply = client.read(1, 1)
        assert reply and reply.data == b""


@pytest.mark.parametrize("parts", [(b"=A?",), (b"=A", b"?"), (b"=", b"A", b"?")])
def test_tcp_register_commands_ignore_segment_boundaries(parts: tuple[bytes, ...]) -> None:
    device = Register(read=b"?", write=b"=", tick_ns=10**15)
    with tcp_server(device) as server, closing(stream(server.port)) as client:
        client.open()
        for part in parts:
            client.write(part, 1)
            assert server.poll(1)
        assert device.consumed_count == 2
        response = client.read(1, 1)
        assert response and response.data == b"A"


def test_tcp_does_not_transfer_parser_prefix_to_a_new_peer() -> None:
    device = Register(read=b"GET", write=b"SET", tick_ns=10**15)
    with tcp_server(device) as server:
        with closing(stream(server.port)) as client:
            client.open()
            client.write(b"SE", 1)
            assert server.poll(1)
        with pytest.raises(ConnectionError):
            server.poll(0.1)
        with closing(stream(server.port)) as other:
            other.open()
            other.write(b"TxGET", 1)
            assert server.poll(1)
            response = other.read(1, 0.1)
            assert response and response.data == b"\x00"


def test_unsent_echo_is_never_replayed_to_next_tcp_client() -> None:
    device = Echo()
    with tcp_server(device, faults=Faults(late_ns=10**15)) as server:
        with closing(stream(server.port)) as first:
            first.open()
            first.write(b"old", 1)
            assert server.poll(1)
        with pytest.raises(ConnectionError):
            server.poll(1)
        with closing(stream(server.port)) as second:
            second.open()
            second.write(b"new", 1)
            assert server.poll(1)
            assert device.produce(3, 2 * 10**15) == Chunk(b"new")
            assert device.produce(3, 2 * 10**15) is None


@pytest.mark.parametrize("partial", [True, False])
def test_backpressure_preserves_final_response_before_disconnect(
    monkeypatch: pytest.MonkeyPatch, partial: bool
) -> None:
    source = WorksThenDisconnects((b"ok",))
    with tcp_server(source) as server, closing(stream(server.port)) as client:
        client.open()
        send = socket.socket.send

        def congested(sock: socket.socket, data: bytes) -> int:
            if not partial:
                raise BlockingIOError
            return send(sock, data[:1])

        with monkeypatch.context() as patched:
            patched.setattr(socket.socket, "send", congested)
            assert server.poll(1) == partial
        assert source.frames_sent == 1
        assert client.write(b"next", 1) == 4
        assert server.poll(1)
        reply = client.read(2, 1)
        assert reply is not None
        data = reply.data
        if len(data) < 2:
            rest = client.read(1, 1)
            assert rest is not None
            data += rest.data
        assert data == b"ok"
        with pytest.raises(ConnectionError):
            server.poll(1)


@pytest.mark.parametrize("jump_ns", [None, 12, 25])
@pytest.mark.parametrize("udp", [False, True])
def test_planned_outage_discards_blocked_reply_even_without_write_readiness(
    monkeypatch: pytest.MonkeyPatch, jump_ns: int | None, udp: bool
) -> None:
    import select
    from types import SimpleNamespace
    from protobench.infrastructure import simulator_net as net
    from protobench.domain.simulator.device import Outage

    clock = Scheduler()
    origin = 1234
    clock.advance_to(origin)
    monkeypatch.setattr(net, "PerfCounterClock", lambda: clock)
    factory = udp_server if udp else tcp_server
    backend = datagram if udp else stream
    with (
        factory(Echo(), faults=Faults(up_ns=10, down_ns=10)) as server,
        closing(backend(server.port)) as client,
    ):
        client.open()
        client.write(b"x", 1)
        waits: list[int] = []

        def blocked(
            readers: list[socket.socket],
            writers: list[socket.socket],
            errors: list[socket.socket],
            timeout: float,
        ) -> tuple[list[socket.socket], list[socket.socket], list[socket.socket]]:
            if not writers:
                # Allow real loopback delivery without advancing the controlled clock.
                return select.select(readers, writers, errors, 1 if timeout else 0)
            duration = round(timeout * 1_000_000_000)
            waits.append(duration)
            clock.advance_to(clock.monotonic_ns() + duration)
            return [], [], []

        with monkeypatch.context() as patch:
            patch.setattr(net, "select", SimpleNamespace(select=blocked))
            assert server.poll(4e-9)
            assert waits == [4]
            if jump_ns is not None:
                clock.advance_to(origin + jump_ns)
            with pytest.raises(Outage):
                server.poll(0 if jump_ns is not None else 1)
            if jump_ns is None:
                assert waits == [4, 6]
                assert clock.monotonic_ns() == origin + 10
        clock.advance_to(origin + 25)
        if not udp:
            with pytest.raises(ConnectionError):
                client.read(1, 1)
            client.close()
            client.open()
        client.write(b"y", 1)
        assert server.poll(1)
        reply = client.read(1, 1)
        assert reply and reply.data == b"y"
