"""Edge paths of the TCP backends: failures, SSL branches, server caps and targets."""

from __future__ import annotations

import errno
import select
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from support import private_attribute

from protobench.domain.network import NetworkError, TcpSettings, TlsSettings
from protobench.domain.transport import Chunk, ControlKind, ControlOp
from protobench.infrastructure.transports.tcp import backend as tcp_module
from protobench.infrastructure.transports.tcp.backend import (
    TcpClientBackend,
    TcpServerBackend,
)

ADDR = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 5000))
ADDR2 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 5001))


class EdgeSocket:
    def __init__(self, connect_code: int = 0, so_error: int = 0) -> None:
        self.options: list[tuple[int, int, Any]] = []
        self.binds: list[Any] = []
        self.blocking: list[bool] = []
        self.timeouts: list[float | None] = []
        self.connect_calls: list[Any] = []
        self.sent: list[bytes] = []
        self.shutdowns: list[int] = []
        self.closed = 0
        self.connect_code = connect_code
        self.so_error = so_error
        self.recv_effects: list[BaseException | bytes] = []
        self.send_effects: list[BaseException | int] = []
        self.bind_error: BaseException | None = None
        self.listen_error: BaseException | None = None
        self.shutdown_error = False
        self.fail_blocking_second = False
        self.setblocking_error: BaseException | None = None
        self.listening = 0
        self.accept_effects: list[BaseException | tuple[object, tuple[str, int]]] = []
        self.recv_hook: Callable[[], None] | None = None

    def setsockopt(self, level: int, option: int, value: Any) -> None:
        self.options.append((level, option, value))

    def bind(self, address: Any) -> None:
        if self.bind_error is not None:
            raise self.bind_error
        self.binds.append(address)

    def listen(self, backlog: int) -> None:
        if self.listen_error is not None:
            raise self.listen_error
        self.listening = backlog

    def setblocking(self, flag: bool) -> None:
        self.blocking.append(flag)
        if self.setblocking_error is not None:
            raise self.setblocking_error
        if self.fail_blocking_second and len(self.blocking) == 2:
            raise OSError("blocking failed")

    def connect_ex(self, address: Any) -> int:
        self.connect_calls.append(address)
        return self.connect_code

    def getsockopt(self, level: int, option: int) -> int:
        del level, option
        return self.so_error

    def settimeout(self, value: float | None) -> None:
        self.timeouts.append(value)

    def send(self, data: bytes) -> int:
        if self.send_effects:
            effect = self.send_effects.pop(0)
            if isinstance(effect, BaseException):
                raise effect
            self.sent.append(bytes(data))
            return effect
        self.sent.append(bytes(data))
        return len(data)

    def recv(self, max_bytes: int) -> bytes:
        del max_bytes
        if self.recv_hook is not None:
            self.recv_hook()
        if self.recv_effects:
            effect = self.recv_effects.pop(0)
            if isinstance(effect, BaseException):
                raise effect
            return effect
        return b""

    def accept(self) -> tuple[object, tuple[str, int]]:
        if self.accept_effects:
            effect = self.accept_effects.pop(0)
            if isinstance(effect, BaseException):
                raise effect
            return effect
        raise BlockingIOError

    def shutdown(self, how: int) -> None:
        self.shutdowns.append(how)
        if self.shutdown_error:
            raise OSError("shutdown failed")

    def close(self) -> None:
        self.closed += 1


def as_sock(value: object) -> socket.socket:
    return cast("socket.socket", value)


def client_settings(**overrides: Any) -> TcpSettings:
    return replace(TcpSettings(host="127.0.0.1", port=5000, connect_timeout_ms=300), **overrides)


def server_settings(**overrides: Any) -> TcpSettings:
    return replace(
        TcpSettings(role="server", host="127.0.0.1", port=5000, connect_timeout_ms=300), **overrides
    )


def make_client(fake: EdgeSocket, **overrides: Any) -> TcpClientBackend:
    return TcpClientBackend(
        client_settings(**overrides),
        platform="win32",
        socket_factory=lambda *_args: as_sock(fake),
    )


def test_client_resolve_errors_and_address_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> Any:
        raise socket.gaierror("no dns")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(NetworkError) as found:
        make_client(EdgeSocket()).open()
    assert found.value.message_key == "network.error.resolve_failed"

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [])
    with pytest.raises(NetworkError) as found:
        make_client(EdgeSocket()).open()
    assert found.value.message_key == "network.error.resolve_failed"

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [ADDR, ADDR2])
    first = EdgeSocket(connect_code=errno.ECONNREFUSED)
    second = EdgeSocket(connect_code=0)
    socks = iter([first, second])
    backend = TcpClientBackend(
        client_settings(),
        platform="win32",
        socket_factory=lambda *_args: as_sock(next(socks)),
    )
    backend.open()
    assert first.closed == 1 and second.closed == 0
    assert backend.read(4, 0.0) is None

    first = EdgeSocket(connect_code=errno.ECONNREFUSED)
    second = EdgeSocket(connect_code=errno.ECONNREFUSED)
    socks = iter([first, second])
    failing = TcpClientBackend(
        client_settings(),
        platform="win32",
        socket_factory=lambda *_args: as_sock(next(socks)),
    )
    with pytest.raises(NetworkError) as found:
        failing.open()
    assert found.value.message_key == "network.error.connect_refused"
    assert first.closed == 1 and second.closed == 1


def test_client_pending_connect_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [ADDR])
    monkeypatch.setattr(select, "select", lambda *_args: ([], [], []))
    fake = EdgeSocket(connect_code=errno.EWOULDBLOCK)
    started = time.perf_counter()
    with pytest.raises(NetworkError) as found:
        make_client(fake, connect_timeout_ms=100).open()
    assert found.value.message_key == "network.error.connect_timeout"
    assert time.perf_counter() - started < 1.0
    assert fake.closed == 1

    fake = EdgeSocket(connect_code=errno.EWOULDBLOCK)
    backend = make_client(fake, connect_timeout_ms=1000)
    calls: list[int] = []

    def cancel_then_wait(*_args: object) -> tuple[list[object], list[object], list[object]]:
        calls.append(1)
        backend.cancel()
        return ([], [], [])

    monkeypatch.setattr(select, "select", cancel_then_wait)
    with pytest.raises(NetworkError) as found:
        backend.open()
    assert found.value.message_key == "network.error.cancelled"
    assert calls == [1]

    fake = EdgeSocket(connect_code=errno.EWOULDBLOCK, so_error=errno.EACCES)
    monkeypatch.setattr(select, "select", lambda *_args: ([], [], [fake]))
    with pytest.raises(NetworkError) as found:
        make_client(fake).open()
    assert found.value.message_key == "network.error.permission_denied"

    fake = EdgeSocket(connect_code=errno.EWOULDBLOCK, so_error=0)
    monkeypatch.setattr(select, "select", lambda *_args: ([], [fake], []))
    backend = make_client(fake)
    backend.open()
    assert fake.blocking[-1] is True

    fake = EdgeSocket(connect_code=errno.EISCONN)
    connected = make_client(fake)
    connected.open()
    assert fake.connect_calls


def test_client_read_ssl_and_cancel_branches() -> None:
    fake = EdgeSocket()
    backend = make_client(fake)
    backend.open()
    for effect in (TimeoutError("t"), BlockingIOError(), InterruptedError()):
        fake.recv_effects.append(effect)
        assert backend.read(4, 1.0) is None
    fake.recv_effects.append(ssl.SSLZeroReturnError("zero"))
    with pytest.raises(ConnectionError):
        backend.read(4, 1.0)
    fake.recv_effects.append(ssl.SSLEOFError("eof"))
    with pytest.raises(ConnectionError):
        backend.read(4, 1.0)
    fake.recv_effects.append(ssl.SSLError("other"))
    with pytest.raises(ssl.SSLError):
        backend.read(4, 1.0)
    fake.recv_effects.append(b"")
    with pytest.raises(ConnectionError):
        backend.read(4, 1.0)

    for ssl_effect in (ssl.SSLZeroReturnError("zero"), ssl.SSLEOFError("eof"), b""):
        fake.recv_hook = backend.cancel
        fake.recv_effects.append(ssl_effect)
        assert backend.read(4, 1.0) is None
        fake.recv_hook = None
        backend._cancel.clear()  # pyright: ignore[reportPrivateUsage]
    fake.shutdown_error = True
    backend.cancel()
    backend._cancel.clear()  # pyright: ignore[reportPrivateUsage]
    backend.close()
    assert backend.tls_info() is None


def test_client_write_ssl_and_size_branches() -> None:
    fake = EdgeSocket()
    backend = make_client(fake)
    backend.open()
    for effect in (TimeoutError("t"), BlockingIOError(), InterruptedError()):
        fake.send_effects.append(effect)
        with pytest.raises(NetworkError) as found:
            backend.write(b"ab", 1.0)
        assert found.value.message_key == "network.error.write_timeout"
    fake.send_effects.append(ssl.SSLZeroReturnError("zero"))
    with pytest.raises(ConnectionError):
        backend.write(b"ab", 1.0)
    fake.send_effects.append(ssl.SSLEOFError("eof"))
    with pytest.raises(ConnectionError):
        backend.write(b"ab", 1.0)
    fake.send_effects.append(ssl.SSLError("other"))
    with pytest.raises(ssl.SSLError):
        backend.write(b"ab", 1.0)
    fake.send_effects.append(0)
    with pytest.raises(ConnectionError):
        backend.write(b"ab", 1.0)
    fake.send_effects.append(5)
    with pytest.raises(ConnectionError):
        backend.write(b"ab", 1.0)
    fake.send_effects.append(1)
    assert backend.write(b"ab", 1.0) == 1
    backend.control(ControlOp(ControlKind.DTR, True))
    backend.close()
    assert fake.closed == 1
    idle = TcpClientBackend(client_settings(), platform="win32")
    idle.cancel()


def make_server(fakes: list[EdgeSocket], **overrides: Any) -> TcpServerBackend:
    socks = iter(fakes)
    return TcpServerBackend(
        server_settings(**overrides),
        platform="win32",
        socket_factory=lambda *_args: as_sock(next(socks)),
    )


def attach_client(
    server: TcpServerBackend,
    sock: EdgeSocket,
    peer: str = "127.0.0.1:1",
    pending: bytes = b"",
) -> Any:
    clients: dict[str, Any] = private_attribute(server, "_clients")
    order: list[str] = private_attribute(server, "_order")
    client = private_attribute(tcp_module, "_Client")(as_sock(sock), peer)
    client.pending.extend(pending)
    clients[peer] = client
    order.append(peer)
    return client


def test_server_listen_addresses_and_open_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    listen = private_attribute(tcp_module, "_listen_addresses")
    assert listen("", 5000) == [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("0.0.0.0", 5000))]

    def fail(*_args: object, **_kwargs: object) -> Any:
        raise socket.gaierror("no dns")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(NetworkError) as found:
        listen("device.example", 5000)
    assert found.value.message_key == "network.error.resolve_failed"
    assert found.value.permanent

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [])
    with pytest.raises(NetworkError) as found:
        listen("device.example", 5000)
    assert found.value.message_key == "network.error.resolve_failed"

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [ADDR])
    in_use = EdgeSocket()
    in_use.bind_error = OSError(errno.EADDRINUSE, "busy")
    with pytest.raises(NetworkError) as found:
        make_server([in_use]).open()
    assert found.value.message_key == "network.error.port_in_use"
    assert in_use.closed == 1

    generic = EdgeSocket()
    generic.bind_error = OSError(errno.EIO, "io")
    with pytest.raises(OSError):
        make_server([generic]).open()
    assert generic.closed == 1

    denied = EdgeSocket()
    denied.listen_error = OSError(errno.EACCES, "denied")
    with pytest.raises(NetworkError) as found:
        make_server([denied]).open()
    assert found.value.message_key == "network.error.permission_denied"

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [ADDR, ADDR2])
    bad = EdgeSocket()
    bad.bind_error = OSError(errno.EIO, "io")
    good = EdgeSocket()
    server = make_server([bad, good])
    server.open()
    assert bad.closed == 1 and good.listening == 16
    assert good.blocking == [False]
    server.close()

    with pytest.raises(NetworkError) as found:
        make_server([], keepalive=True, keepalive_count=5).open()
    assert found.value.message_key == "network.capability.keepalive_count_windows"


def test_server_admit_failures_and_helpers() -> None:
    server = make_server([])
    with pytest.raises(RuntimeError):
        server.read(4, 0.0)

    class BadOptions(EdgeSocket):
        def setsockopt(self, level: int, option: int, value: Any) -> None:
            raise OSError("denied")

    bad = BadOptions()
    assert private_attribute(server, "_admit_plain")(as_sock(bad)) is None
    assert server.handshake_failures == 0 and bad.closed == 1
    assert server.setup_failures == 1

    blocked = EdgeSocket()
    blocked.fail_blocking_second = True
    assert private_attribute(server, "_admit_plain")(as_sock(blocked)) is None
    assert blocked.closed == 1
    assert server.setup_failures == 2 and server.handshake_failures == 0

    unknown = EdgeSocket()
    assert private_attribute(server, "_peer_of")(as_sock(unknown)) is None
    assert private_attribute(server, "_read_client")(as_sock(unknown), 4) is None

    private_attribute(server, "_drop")("missing")
    attach_client(server, EdgeSocket(), peer="orphan")
    order: list[str] = private_attribute(server, "_order")
    order.remove("orphan")
    private_attribute(server, "_drop")("orphan")
    assert server.peers() == ()
    server.control(ControlOp(ControlKind.DTR, True))
    server.cancel()
    server.close()
    assert server.tls_info() is None


def test_server_read_client_branches_and_pending_rotation() -> None:
    server = make_server([], client_buffer_bytes=1024)
    sock = EdgeSocket()
    attach_client(server, sock, peer="127.0.0.1:9", pending=b"1" * 1024)
    read_client = private_attribute(server, "_read_client")
    assert read_client(as_sock(sock), 4) is None  # buffer room is zero

    for effect, expect_dropped in (
        (BlockingIOError(), False),
        (InterruptedError(), False),
        (ssl.SSLWantReadError("want"), False),
        (ssl.SSLWantWriteError("want"), False),
    ):
        fresh = make_server([], client_buffer_bytes=1024)
        probe = EdgeSocket()
        attach_client(fresh, probe, peer="127.0.0.1:9")
        probe.recv_effects.append(effect)
        assert private_attribute(fresh, "_read_client")(as_sock(probe), 4) is None
        assert fresh.peers() == (() if expect_dropped else ("127.0.0.1:9",))

    for bad_effect in (ssl.SSLError("other"), OSError("io"), b""):
        fresh = make_server([], client_buffer_bytes=1024)
        probe = EdgeSocket()
        attach_client(fresh, probe, peer="127.0.0.1:9")
        probe.recv_effects.append(bad_effect)
        assert private_attribute(fresh, "_read_client")(as_sock(probe), 4) is None
        assert fresh.peers() == ()
        assert probe.closed == 1

    fresh = make_server([], client_buffer_bytes=1024)
    first = EdgeSocket()
    second = EdgeSocket()
    attach_client(fresh, first, peer="127.0.0.1:1")
    attach_client(fresh, second, peer="127.0.0.1:2", pending=b"ab")
    first.recv_effects.append(b"xyz")
    chunk = private_attribute(fresh, "_read_client")(as_sock(first), 2)
    assert chunk == Chunk(b"xy", True, "127.0.0.1:1")
    assert private_attribute(fresh, "_serve_pending")(1) == Chunk(b"a", True, "127.0.0.1:2")
    assert private_attribute(fresh, "_serve_pending")(4) == Chunk(b"z", True, "127.0.0.1:1")
    assert private_attribute(fresh, "_serve_pending")(4) == Chunk(b"b", True, "127.0.0.1:2")
    assert private_attribute(fresh, "_serve_pending")(4) is None


def test_server_write_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    server = make_server([])
    sock = EdgeSocket()
    attach_client(server, sock, peer="127.0.0.1:1")
    with pytest.raises(NetworkError) as found:
        server.write(b"x", 0.0)
    assert found.value.message_key == "network.error.write_timeout"

    for effect in (OSError("gone"), 0, 9):
        fresh = make_server([])
        probe = EdgeSocket()
        attach_client(fresh, probe, peer="127.0.0.1:1")
        probe.send_effects.append(effect)
        with pytest.raises(NetworkError) as found:
            fresh.write(b"ab", 1.0)
        assert found.value.message_key == "network.error.send_failed"
        assert fresh.peers() == ()

    fresh = make_server([])
    probe = EdgeSocket()
    attach_client(fresh, probe, peer="127.0.0.1:1")
    probe.send_effects.extend([1, 1])
    assert fresh.write(b"ab", 1.0) == 2
    assert probe.sent == [b"ab", b"b"]

    for wait_effect in (BlockingIOError(), ssl.SSLWantWriteError("want")):
        fresh = make_server([])
        probe = EdgeSocket()
        attach_client(fresh, probe, peer="127.0.0.1:1")
        probe.send_effects.extend([wait_effect, 2])
        monkeypatch.setattr(select, "select", lambda *_a: ([], [sock], []))
        assert fresh.write(b"ab", 1.0) == 2

    fresh = make_server([])
    probe = EdgeSocket()
    attach_client(fresh, probe, peer="127.0.0.1:1")
    probe.send_effects.extend([ssl.SSLWantReadError("want"), 2])
    monkeypatch.setattr(select, "select", lambda *_a: ([sock], [], []))
    assert fresh.write(b"ab", 1.0) == 2

    fresh = make_server([])
    probe = EdgeSocket()
    attach_client(fresh, probe, peer="127.0.0.1:1")
    probe.send_effects.extend([1, BlockingIOError()])
    attach_client(fresh, EdgeSocket(), peer="127.0.0.1:2")
    fresh.set_target("127.0.0.1:1")
    monkeypatch.setattr(select, "select", lambda *_a: ([], [], []))
    with pytest.raises(NetworkError) as found:
        fresh.write(b"ab", 0.02)
    assert found.value.message_key == "network.error.write_timeout"
    assert fresh.peers() == ("127.0.0.1:2",)

    fresh = make_server([])
    probe = EdgeSocket()
    attach_client(fresh, probe, peer="127.0.0.1:1")
    probe.send_effects.append(BlockingIOError())

    def cancel_then_wait(*_args: object) -> tuple[list[object], list[object], list[object]]:
        fresh.cancel()
        return ([], [], [])

    monkeypatch.setattr(select, "select", cancel_then_wait)
    with pytest.raises(NetworkError) as found:
        fresh.write(b"ab", 1.0)
    assert found.value.message_key == "network.error.write_timeout"

    fresh = make_server([])
    probe = EdgeSocket()
    attach_client(fresh, probe, peer="127.0.0.1:1")
    probe.send_effects.append(BlockingIOError())

    def failing_select(*_args: object) -> Any:
        raise OSError("bad descriptor")

    monkeypatch.setattr(select, "select", failing_select)
    with pytest.raises(NetworkError) as found:
        fresh.write(b"ab", 1.0)
    assert found.value.message_key == "network.error.write_timeout"

    fresh = make_server([])
    probe = EdgeSocket()
    attach_client(fresh, probe, peer="127.0.0.1:1")
    wait_socket = private_attribute(fresh, "_wait_socket")
    assert wait_socket(as_sock(probe), False, 0) is False
    monkeypatch.setattr(select, "select", lambda *_a: ([], [probe], []))
    assert wait_socket(as_sock(probe), False, None) is True
    monkeypatch.setattr(select, "select", lambda *_a: ([probe], [], []))
    assert wait_socket(as_sock(probe), True, None) is True
    fresh.cancel()
    assert wait_socket(as_sock(probe), False, None) is False


def test_server_incremental_handshake_edges() -> None:
    fixtures = Path(__file__).resolve().parents[2] / "data" / "tls"
    tls = TlsSettings(
        enabled=True,
        cert_path=str(fixtures / "server-chain.pem"),
        key_path=str(fixtures / "server.key"),
    )
    server = make_server([EdgeSocket()], tls=tls)
    server.open()

    class BadOptions(EdgeSocket):
        def setsockopt(self, level: int, option: int, value: Any) -> None:
            raise OSError("denied")

    bad = BadOptions()
    assert private_attribute(server, "_start_handshake")(as_sock(bad)) is None
    assert server.handshake_failures == 0 and bad.closed == 1
    assert server.setup_failures == 1

    plain = make_server([])
    conn = EdgeSocket()
    assert private_attribute(plain, "_start_handshake")(as_sock(conn)) is None
    assert conn.closed == 1

    advance = private_attribute(server, "_advance_handshake")
    advance("missing")

    class FakeTlsSock:
        def __init__(
            self,
            effect: BaseException | None = None,
            *,
            version: str | None = "TLSv1.3",
            cipher: tuple[str, str, int] | None = ("C", "TLSv1.3", 128),
        ) -> None:
            self.effect = effect
            self.closed = 0
            self._version = version
            self._cipher = cipher

        def do_handshake(self) -> None:
            if self.effect is not None:
                raise self.effect

        def version(self) -> str | None:
            return self._version

        def cipher(self) -> tuple[str, str, int] | None:
            return self._cipher

        def close(self) -> None:
            self.closed += 1

    handshake_type: Any = private_attribute(tcp_module, "_Handshake")
    handshaking: dict[str, Any] = private_attribute(server, "_handshaking")
    clock = private_attribute(server, "_clock")
    future = clock.monotonic_ns() + 5_000_000_000
    past = clock.monotonic_ns() - 1

    handshaking["p1"] = handshake_type(FakeTlsSock(ssl.SSLWantReadError("r")), "p1", future)
    advance("p1")
    assert handshaking["p1"].wants_write is False
    assert private_attribute(server, "_handshake_peer_of")(handshaking["p1"].sock) == "p1"

    handshaking["p2"] = handshake_type(FakeTlsSock(ssl.SSLWantWriteError("w")), "p2", future)
    advance("p2")
    assert handshaking["p2"].wants_write is True

    failing = FakeTlsSock(ssl.SSLError("bad"))
    handshaking["p3"] = handshake_type(failing, "p3", future)
    advance("p3")
    assert "p3" not in handshaking and failing.closed == 1
    assert server.handshake_failures == 1

    expired = FakeTlsSock()
    handshaking["p4"] = handshake_type(expired, "p4", past)
    advance("p4")
    assert "p4" not in handshaking and expired.closed == 1

    value = FakeTlsSock()
    handshaking["p5"] = handshake_type(value, "p5", future)
    advance("p5")
    assert "p5" not in handshaking
    assert "p5" in server.peers()
    assert server.tls_info() is not None

    stale = FakeTlsSock()
    handshaking["p6"] = handshake_type(stale, "p6", past)
    private_attribute(server, "_expire_handshakes")()
    assert "p6" not in handshaking and stale.closed == 1
    assert server.handshake_failures == 3

    lingering = FakeTlsSock()
    handshaking["p7"] = handshake_type(lingering, "p7", future)
    server.close()
    assert lingering.closed == 1


def test_server_read_loop_with_fake_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    listener = EdgeSocket()
    accepted = EdgeSocket()
    server = make_server([listener])
    server.open()
    monkeypatch.setattr(select, "select", lambda *_a: ([listener], [], []))
    assert server.read(4, 0.05) is None

    def failing_select(*_args: object) -> Any:
        raise OSError("bad descriptor")

    monkeypatch.setattr(select, "select", failing_select)
    assert server.read(4, 0.02) is None

    accepted.recv_effects.append(b"hi")
    listener.accept_effects.append((as_sock(accepted), ("127.0.0.1", 1234)))
    calls: list[int] = []

    def one_ready(*_args: object) -> tuple[list[object], list[object], list[object]]:
        calls.append(1)
        return ([as_sock(accepted)], [], [])

    monkeypatch.setattr(select, "select", one_ready)
    chunk = server.read(4, 0.5)
    assert chunk == Chunk(b"hi", True, "127.0.0.1:1234")
    assert server.peers() == ("127.0.0.1:1234",)
    server.close()
