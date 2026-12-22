"""TCP client and server backends: option propagation, loopback exchange, caps and targets."""

from __future__ import annotations

import errno
import socket
import struct
import sys
import time
from dataclasses import replace
from typing import Any, cast

import pytest

from protobench.domain.network import NetworkError, TcpSettings, format_peer, tcp_settings_error
from protobench.domain.transport import Chunk
from protobench.infrastructure.transports.network_options import (
    apply_address_reuse,
    apply_buffers,
    apply_tcp_connection_options,
)
from protobench.infrastructure.transports.tcp.backend import (
    TcpClientBackend,
    TcpServerBackend,
)


class RecordingSocket:
    """Records socket option calls; only what the option helpers touch."""

    def __init__(self) -> None:
        self.options: list[tuple[int, int, Any]] = []
        self.ioctls: list[tuple[int, Any]] = []

    def setsockopt(self, level: int, option: int, value: Any) -> None:
        self.options.append((level, option, value))

    def ioctl(self, command: int, option: Any) -> bytes:
        self.ioctls.append((command, option))
        return b""


class FakeSocket(RecordingSocket):
    """A recording socket for the client backend: connect succeeds at once, I/O is scripted."""

    def __init__(self, *args: object) -> None:
        del args
        super().__init__()
        self.binds: list[tuple[str, int]] = []
        self.connect_calls: list[Any] = []
        self.timeouts: list[float | None] = []
        self.blocking: list[bool] = []
        self.sent: list[bytes] = []
        self.shutdowns: list[int] = []
        self.closed = 0
        self.incoming: list[bytes] = []
        self.send_block = False
        self.connect_code = 0

    def setblocking(self, flag: bool) -> None:
        self.blocking.append(flag)

    def bind(self, address: tuple[str, int]) -> None:
        self.binds.append(address)

    def connect_ex(self, address: Any) -> int:
        self.connect_calls.append(address)
        return self.connect_code

    def getsockopt(self, level: int, option: int) -> int:
        del level, option
        return 0

    def settimeout(self, value: float | None) -> None:
        self.timeouts.append(value)

    def send(self, data: bytes) -> int:
        if self.send_block:
            raise TimeoutError("timed out")
        self.sent.append(bytes(data))
        return len(data)

    def recv(self, max_bytes: int) -> bytes:
        del max_bytes
        return self.incoming.pop(0)

    def shutdown(self, how: int) -> None:
        self.shutdowns.append(how)

    def close(self) -> None:
        self.closed += 1


def as_socket(value: object) -> socket.socket:
    """The option helpers take a real socket; the recording stubs only mimic its calls."""
    return cast("socket.socket", value)


@pytest.fixture
def keepalive_command(monkeypatch: pytest.MonkeyPatch) -> int:
    # Only simulated Windows sockets need a sentinel on non-Windows hosts.
    if sys.platform != "win32" and not hasattr(socket, "SIO_KEEPALIVE_VALS"):
        monkeypatch.setattr(socket, "SIO_KEEPALIVE_VALS", 12345, raising=False)
    command = getattr(socket, "SIO_KEEPALIVE_VALS", None)
    assert isinstance(command, int)
    return command


def reuse_port_option() -> int:
    option = getattr(socket, "SO_REUSEPORT", None)
    assert isinstance(option, int)
    return option


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def server_settings(port: int, **overrides: Any) -> TcpSettings:
    base = TcpSettings(role="server", host="127.0.0.1", port=port, connect_timeout_ms=1000)
    return replace(base, **overrides)


def client_settings(port: int, **overrides: Any) -> TcpSettings:
    base = TcpSettings(host="127.0.0.1", port=port, connect_timeout_ms=1000)
    return replace(base, **overrides)


def wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate(), "condition not reached in time"


def test_buffers_and_address_reuse_reach_the_socket() -> None:
    fake = RecordingSocket()
    apply_buffers(as_socket(fake), recv_buffer=4096, send_buffer=8192)
    assert fake.options == [
        (socket.SOL_SOCKET, socket.SO_RCVBUF, 4096),
        (socket.SOL_SOCKET, socket.SO_SNDBUF, 8192),
    ]
    empty = RecordingSocket()
    apply_buffers(as_socket(empty), recv_buffer=0, send_buffer=0)
    assert empty.options == []
    apply_address_reuse(
        as_socket(fake),
        reuse_address=True,
        reuse_port=False,
        platform="win32",
    )
    assert fake.options[-1] == (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    with pytest.raises(NetworkError) as found:
        apply_address_reuse(
            as_socket(fake),
            reuse_address=False,
            reuse_port=True,
            platform="win32",
        )
    assert found.value.message_key == "network.capability.reuse_port_windows"
    assert found.value.permanent


@pytest.mark.skipif(
    not hasattr(socket, "SO_REUSEPORT"), reason="SO_REUSEPORT exists on Linux and macOS only"
)
def test_reuse_port_reaches_the_socket_where_the_os_has_it() -> None:
    fake = RecordingSocket()
    apply_address_reuse(
        as_socket(fake),
        reuse_address=False,
        reuse_port=True,
        platform="linux",
    )
    assert fake.options == [(socket.SOL_SOCKET, reuse_port_option(), 1)]


def test_windows_tcp_options_reach_the_socket(keepalive_command: int) -> None:
    fake = RecordingSocket()
    settings = TcpSettings(
        keepalive=True,
        keepalive_idle_s=7,
        keepalive_interval_s=3,
        keepalive_count=2,
        nodelay=False,
        linger=True,
        linger_s=5,
    )
    apply_tcp_connection_options(as_socket(fake), settings, "win32")
    assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 0) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 5)) in fake.options
    assert fake.ioctls == [(keepalive_command, (1, 7000, 3000))]


def test_disabled_options_leave_the_socket_defaults() -> None:
    fake = RecordingSocket()
    apply_tcp_connection_options(as_socket(fake), TcpSettings(nodelay=True), "win32")
    assert fake.options == [(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)]
    assert fake.ioctls == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX keep-alive options only")
def test_posix_tcp_options_reach_the_socket() -> None:
    fake = RecordingSocket()
    settings = TcpSettings(
        keepalive=True,
        keepalive_idle_s=7,
        keepalive_interval_s=3,
        keepalive_count=2,
        linger=True,
        linger_s=5,
    )
    apply_tcp_connection_options(as_socket(fake), settings, "linux")
    assert (socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 7) in fake.options
    assert (socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 3) in fake.options
    assert (socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 2) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 5)) in fake.options


def test_client_backend_applies_every_setting_to_its_socket(keepalive_command: int) -> None:
    fake = FakeSocket()
    settings = client_settings(
        5001,
        nodelay=False,
        keepalive=True,
        keepalive_idle_s=7,
        keepalive_interval_s=3,
        linger=True,
        linger_s=5,
        recv_buffer=4096,
        send_buffer=8192,
        reuse_address=True,
        local_host="127.0.0.1",
        local_port=0,
        connect_timeout_ms=500,
    )
    backend = TcpClientBackend(
        settings,
        platform="win32",
        socket_factory=lambda *_args: as_socket(fake),
    )
    backend.open()
    assert (socket.SOL_SOCKET, socket.SO_RCVBUF, 4096) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_SNDBUF, 8192) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) in fake.options
    assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 0) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 5)) in fake.options
    assert fake.ioctls == [(keepalive_command, (1, 7000, 3000))]
    assert fake.binds == [("127.0.0.1", 0)]
    assert len(fake.connect_calls) == 1
    assert fake.blocking == [False, True]

    assert backend.write(b"hello", 1.0) == 5
    assert fake.sent == [b"hello"]
    fake.incoming.extend([b"abc", b""])
    assert backend.read(64, 1.0) == Chunk(b"abc")
    with pytest.raises(ConnectionError):
        backend.read(64, 1.0)
    assert backend.read(64, 0.0) is None
    backend.cancel()
    assert fake.shutdowns == [socket.SHUT_RDWR]
    assert backend.read(64, 1.0) is None
    backend.close()
    assert fake.closed == 1


def test_client_write_timeout_is_a_translated_network_error() -> None:
    fake = FakeSocket()
    backend = TcpClientBackend(
        client_settings(5002),
        platform="win32",
        socket_factory=lambda *_args: as_socket(fake),
    )
    backend.open()
    fake.send_block = True
    for timeout_s in (1.0, 0.0):
        with pytest.raises(NetworkError) as found:
            backend.write(b"data", timeout_s)
        assert found.value.message_key == "network.error.write_timeout"
    backend.close()
    with pytest.raises(RuntimeError):
        backend.write(b"x", 1.0)


def test_backends_refuse_invalid_settings_before_any_socket() -> None:
    calls = 0

    def factory(*_args: object) -> socket.socket:
        nonlocal calls
        calls += 1
        return as_socket(FakeSocket())

    with pytest.raises(NetworkError) as found:
        TcpClientBackend(
            client_settings(5000, host=""), platform="win32", socket_factory=factory
        ).open()
    assert found.value.message_key == tcp_settings_error(TcpSettings(host=""))
    assert found.value.permanent
    with pytest.raises(NetworkError) as found:
        TcpClientBackend(
            client_settings(5000, keepalive=True, keepalive_count=5),
            platform="win32",
            socket_factory=factory,
        ).open()
    assert found.value.message_key == "network.capability.keepalive_count_windows"
    assert calls == 0
    with pytest.raises(ValueError):
        TcpClientBackend(server_settings(5000), platform="win32")
    with pytest.raises(ValueError):
        TcpServerBackend(client_settings(5000), platform="win32")


def pump(server: TcpServerBackend, predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return
        server.read(4096, 0.05)
    assert predicate(), "server condition not reached in time"


def _no_data(sock: socket.socket, wait: float = 0.15) -> bool:
    sock.settimeout(wait)
    try:
        return not sock.recv(16)
    except TimeoutError:
        return True
    except OSError:
        return False


def test_client_and_server_exchange_on_loopback() -> None:
    port = free_port()
    server = TcpServerBackend(server_settings(port, max_clients=4), platform="win32")
    server.open()
    client = TcpClientBackend(client_settings(port), platform="win32")
    try:
        client.open()
        assert client.write(b"hello", 1.0) == 5
        chunk = server.read(4096, 1.0)
        assert chunk is not None and chunk.data == b"hello" and chunk.frame_complete
        peer = chunk.peer
        assert peer.startswith("127.0.0.1:")
        assert server.peers() == (peer,)
        assert server.write(b"reply", 1.0) == 5
        assert client.read(4096, 1.0) == Chunk(b"reply")
        assert server.read(16, 0.05) is None
        assert client.read(16, 0.05) is None
        assert server.tls_info() is None and client.tls_info() is None
        client.close()
        pump(server, lambda: server.peers() == ())
    finally:
        server.close()


def test_client_refused_connection_maps_to_a_translated_error() -> None:
    fake = FakeSocket()
    fake.connect_code = errno.ECONNREFUSED
    backend = TcpClientBackend(
        client_settings(5000),
        platform="win32",
        socket_factory=lambda *_args: as_socket(fake),
    )
    with pytest.raises(NetworkError) as found:
        backend.open()
    assert found.value.message_key == "network.error.connect_refused"
    assert not found.value.permanent
    assert fake.closed == 1


def test_client_dead_remote_failure_is_translated_and_bounded() -> None:
    port = free_port()
    backend = TcpClientBackend(client_settings(port, connect_timeout_ms=150), platform="win32")
    started = time.perf_counter()
    with pytest.raises(NetworkError) as found:
        backend.open()
    assert time.perf_counter() - started < 2.0
    assert found.value.message_key in {
        "network.error.connect_refused",
        "network.error.connect_timeout",
    }
    assert not found.value.permanent


def test_client_cancel_stops_reads_and_close_is_quiet() -> None:
    port = free_port()
    server = TcpServerBackend(server_settings(port), platform="win32")
    server.open()
    client = TcpClientBackend(client_settings(port), platform="win32")
    client.open()
    try:
        pump(server, lambda: len(server.peers()) == 1)
        client.cancel()
        assert client.read(16, 1.0) is None
        client.cancel()
    finally:
        client.close()
        server.close()


def test_server_cancel_makes_read_return_promptly() -> None:
    port = free_port()
    server = TcpServerBackend(server_settings(port), platform="win32")
    server.open()
    try:
        server.cancel()
        started = time.perf_counter()
        assert server.read(16, 2.0) is None
        assert time.perf_counter() - started < 0.5
    finally:
        server.close()


def test_server_max_clients_cap_holds_under_a_client_flood() -> None:
    port = free_port()
    server = TcpServerBackend(server_settings(port, max_clients=1), platform="win32")
    server.open()
    first = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    second = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    try:
        pump(server, lambda: len(server.peers()) == 1 and server.rejected_clients == 1)
        first.sendall(b"one")
        chunk = server.read(16, 1.0)
        assert chunk is not None and chunk.data == b"one"
        second.settimeout(1.0)
        try:
            assert second.recv(16) == b""
        except ConnectionResetError:
            pass
        server.set_target(server.peers()[0])
        assert server.write(b"still", 1.0) == 5
        first.settimeout(1.0)
        assert first.recv(16) == b"still"
    finally:
        first.close()
        second.close()
        server.close()


def test_server_per_client_buffer_cap_never_reads_past_the_limit() -> None:
    port = free_port()
    server = TcpServerBackend(server_settings(port, client_buffer_bytes=1024), platform="win32")
    server.open()
    client = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    payload = bytes(range(256)) * 16
    try:
        client.sendall(payload)
        chunk = server.read(65536, 1.0)
        assert chunk is not None and 1 <= len(chunk.data) <= 1024
        peer = chunk.peer
        received = bytearray(chunk.data)
        deadline = time.perf_counter() + 2.0
        while len(received) < len(payload) and time.perf_counter() < deadline:
            more = server.read(65536, 0.05)
            if more is not None:
                assert more.peer == peer and len(more.data) <= 1024
                received.extend(more.data)
                assert len(server._clients[peer].pending) <= 1024  # pyright: ignore[reportPrivateUsage]
        assert bytes(received) == payload
    finally:
        client.close()
        server.close()


def test_server_writes_to_all_clients_or_one_selected_peer() -> None:
    port = free_port()
    server = TcpServerBackend(server_settings(port, max_clients=4), platform="win32")
    server.open()
    first = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    second = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    try:
        pump(server, lambda: len(server.peers()) == 2)
        peer_first = format_peer("127.0.0.1", first.getsockname()[1])
        peer_second = format_peer("127.0.0.1", second.getsockname()[1])
        assert set(server.peers()) == {peer_first, peer_second}
        assert server.write(b"all", 1.0) == 3
        first.settimeout(1.0)
        second.settimeout(1.0)
        assert first.recv(16) == b"all"
        assert second.recv(16) == b"all"
        server.set_target(peer_first)
        assert server.write(b"one", 1.0) == 3
        first.settimeout(1.0)
        assert first.recv(16) == b"one"
        assert _no_data(second)
        server.set_target("127.0.0.1:1")
        with pytest.raises(NetworkError) as found:
            server.write(b"x", 1.0)
        assert found.value.message_key == "network.error.peer_not_connected"
        server.set_target(None)
        second.close()
        pump(server, lambda: len(server.peers()) == 1)
        assert server.write(b"broadcast", 1.0) == 9
        first.settimeout(1.0)
        assert first.recv(16) == b"broadcast"
        assert server.peers() == (peer_first,)
    finally:
        first.close()
        second.close()
        server.close()


def test_server_without_clients_refuses_a_write() -> None:
    port = free_port()
    server = TcpServerBackend(server_settings(port), platform="win32")
    server.open()
    try:
        with pytest.raises(NetworkError) as found:
            server.write(b"nobody", 1.0)
        assert found.value.message_key == "network.error.no_clients"
    finally:
        server.close()


def _ipv6_loopback_available() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
        return True
    except OSError:
        return False


def _free_port6() -> int:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
        probe.bind(("::1", 0))
        return int(probe.getsockname()[1])


@pytest.mark.skipif(not _ipv6_loopback_available(), reason="IPv6 loopback is unavailable here")
def test_ipv6_loopback_exchange() -> None:
    port = _free_port6()
    server = TcpServerBackend(server_settings(port, host="::1"), platform="win32")
    server.open()
    client = TcpClientBackend(client_settings(port, host="::1"), platform="win32")
    try:
        client.open()
        assert client.write(b"v6", 1.0) == 2
        chunk = server.read(16, 1.0)
        assert chunk is not None and chunk.data == b"v6"
        assert chunk.peer.startswith("[::1]:")
        assert server.write(b"ok", 1.0) == 2
        assert client.read(16, 1.0) == Chunk(b"ok")
    finally:
        client.close()
        server.close()
