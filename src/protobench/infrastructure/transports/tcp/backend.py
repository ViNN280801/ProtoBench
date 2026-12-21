"""TCP client and server backends over the standard library socket module.

A client owns one connection; a server accepts several, keeps the product caps (maximum
clients, per-client receive buffer) and addresses writes to every client or one peer.
Only ``cancel`` runs outside the worker thread: it flags and, for a client, shuts the
socket down to wake a blocked ``recv`` (architecture 6.2).
"""

from __future__ import annotations

import errno
import math
import os
import select
import socket
import ssl
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from protobench.application.transport.ports import Clock
from protobench.domain.network import (
    NetworkError,
    RequestError,
    TcpSettings,
    TlsNegotiated,
    check_peer_text,
    format_peer,
    tcp_settings_error,
)
from protobench.domain.network_capabilities import tcp_capability_reason
from protobench.domain.transport import Chunk, ControlOp
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.network_options import (
    SELECT_SLICE_S,
    any_address,
    apply_address_reuse,
    apply_buffers,
    apply_tcp_connection_options,
    close_quietly,
    mapped_os_error,
)
from protobench.infrastructure.transports.tcp.tls import (
    client_handshake,
    negotiated,
    new_client_context,
    new_server_context,
)

_CONNECT_PENDING = frozenset({errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY})


class _PeerClosed(ConnectionError):
    message_key = "network.error.peer_closed"


class _CancelFlag:
    """Thread-safe cancellation flag set by the GUI thread and read by the worker."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def set(self) -> None:
        self._event.set()

    def clear(self) -> None:
        self._event.clear()

    def is_set(self) -> bool:
        return self._event.is_set()


def _mapped(exc: OSError | NetworkError) -> OSError | NetworkError:
    return mapped_os_error(exc) or exc


def _connect_with_deadline(
    sock: socket.socket,
    address: Any,
    deadline_ns: int,
    clock: Clock,
    cancel: _CancelFlag,
) -> None:
    """Non-blocking connect that wakes on cancel and respects one deadline."""
    sock.setblocking(False)
    code = sock.connect_ex(address)
    if code in (0, errno.EISCONN):
        return
    if code not in _CONNECT_PENDING:
        raise OSError(code, os.strerror(code))
    while True:
        if cancel.is_set():
            raise NetworkError("network.error.cancelled")
        remaining_ns = deadline_ns - clock.monotonic_ns()
        if remaining_ns <= 0:
            raise NetworkError("network.error.connect_timeout")
        wait_s = min(SELECT_SLICE_S, remaining_ns / 1_000_000_000)
        _readable, writable, exceptional = select.select([], [sock], [sock], wait_s)
        if not writable and not exceptional:
            continue
        error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        if error:
            raise OSError(error, os.strerror(error))
        return


class TcpClientBackend:
    """One TCP client connection with optional TLS; implements the Backend port."""

    def __init__(
        self,
        settings: TcpSettings,
        *,
        platform: str,
        clock: Clock | None = None,
        password: Callable[[], str | None] | None = None,
        socket_factory: Callable[..., socket.socket] = socket.socket,
    ) -> None:
        if settings.role != "client":
            raise ValueError("a TCP client backend needs client settings")
        self._settings = settings
        self._platform = platform
        self._clock = clock or PerfCounterClock()
        self._password = password
        self._socket_factory = socket_factory
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()
        self._cancel = _CancelFlag()
        self._tls: TlsNegotiated | None = None

    def open(self) -> None:
        settings = self._settings
        self._cancel.clear()
        self._tls = None
        reason = tcp_settings_error(settings)
        if reason:
            raise NetworkError(reason, permanent=True)
        capability = tcp_capability_reason(settings, self._platform)
        if capability:
            raise NetworkError(capability, permanent=True)
        context = self._tls_context()
        deadline_ns = self._clock.monotonic_ns() + settings.connect_timeout_ms * 1_000_000
        try:
            addresses = socket.getaddrinfo(
                settings.host, settings.port, socket.AF_UNSPEC, socket.SOCK_STREAM
            )
        except socket.gaierror as exc:
            raise NetworkError("network.error.resolve_failed") from exc
        last_error: OSError | NetworkError | None = None
        for family, socktype, protocol, _canonical, sockaddr in addresses:
            sock = self._socket_factory(family, socktype, protocol)
            try:
                self._prepare(sock, family)
                _connect_with_deadline(sock, sockaddr, deadline_ns, self._clock, self._cancel)
            except (OSError, NetworkError) as exc:
                close_quietly(sock)
                if isinstance(exc, NetworkError) and (
                    exc.permanent or exc.message_key == "network.error.cancelled"
                ):
                    raise
                last_error = exc
                continue
            try:
                sock.setblocking(True)
                apply_tcp_connection_options(sock, settings, self._platform)
                if context is not None:
                    sock = self._wrap_tls(sock, context, deadline_ns)
            except (OSError, NetworkError) as exc:
                close_quietly(sock)
                mapped = _mapped(exc)
                raise mapped from exc
            with self._lock:
                self._sock = sock
            return
        if last_error is None:
            raise NetworkError("network.error.resolve_failed")
        mapped = _mapped(last_error)
        raise mapped from last_error

    def _prepare(self, sock: socket.socket, family: int) -> None:
        settings = self._settings
        apply_buffers(sock, recv_buffer=settings.recv_buffer, send_buffer=settings.send_buffer)
        if settings.reuse_address:
            apply_address_reuse(sock, reuse_address=True, reuse_port=False, platform=self._platform)
        if settings.local_host or settings.local_port:
            sock.bind((settings.local_host or any_address(family), settings.local_port))

    def _tls_context(self) -> ssl.SSLContext | None:
        """Build the client context first so local CA or key errors block Connect."""
        tls = self._settings.tls
        if not tls.enabled:
            return None
        password = self._password() if self._password is not None else None
        return new_client_context(tls, password=password)

    def _wrap_tls(
        self, sock: socket.socket, context: ssl.SSLContext, deadline_ns: int
    ) -> ssl.SSLSocket:
        wrapped = client_handshake(
            sock,
            context,
            self._settings.host,
            self._settings.tls,
            deadline_ns,
            self._clock,
            self._cancel.is_set,
        )
        self._tls = negotiated(wrapped)
        return wrapped

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        sock = self._require_sock()
        if timeout_s <= 0 or self._cancel.is_set():
            return None
        sock.settimeout(None if math.isinf(timeout_s) else timeout_s)
        try:
            data = sock.recv(max_bytes)
        except (TimeoutError, BlockingIOError, InterruptedError):
            return None
        except ssl.SSLZeroReturnError as exc:
            if self._cancel.is_set():
                return None
            raise _PeerClosed() from exc
        except ssl.SSLError as exc:
            if isinstance(exc, ssl.SSLEOFError):
                if self._cancel.is_set():
                    return None
                raise _PeerClosed() from exc
            raise
        if not data:
            if self._cancel.is_set():
                return None
            raise _PeerClosed()
        return Chunk(data)

    def endpoints(self) -> tuple[str, str]:
        sock = self._require_sock()
        try:
            local = sock.getsockname()
            remote = sock.getpeername()
        except (AttributeError, OSError):
            return "", ""
        return format_peer(str(local[0]), int(local[1])), format_peer(
            str(remote[0]), int(remote[1])
        )

    def write(self, data: bytes, timeout_s: float) -> int:
        sock = self._require_sock()
        if timeout_s <= 0:
            raise NetworkError("network.error.write_timeout")
        sock.settimeout(None if math.isinf(timeout_s) else timeout_s)
        try:
            sent = sock.send(data)
        except (TimeoutError, BlockingIOError, InterruptedError) as exc:
            raise NetworkError("network.error.write_timeout") from exc
        except ssl.SSLError as exc:
            if isinstance(exc, ssl.SSLZeroReturnError | ssl.SSLEOFError):
                raise _PeerClosed() from exc
            raise
        if sent <= 0 or sent > len(data):
            raise _PeerClosed()
        return sent

    def control(self, op: ControlOp) -> None:
        del op

    def cancel(self) -> None:
        self._cancel.set()
        with self._lock:
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            sock, self._sock = self._sock, None
        close_quietly(sock)

    def tls_info(self) -> TlsNegotiated | None:
        return self._tls

    def _require_sock(self) -> socket.socket:
        with self._lock:
            if self._sock is None:
                raise RuntimeError("TCP connection is not open")
            return self._sock


def _listen_addresses(host: str, port: int) -> list[tuple[Any, ...]]:
    """Bind candidates for a server; an empty host is the IPv4 wildcard only."""
    if not host:
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("0.0.0.0", port))]
    try:
        infos = socket.getaddrinfo(
            host, port, socket.AF_UNSPEC, socket.SOCK_STREAM, 0, socket.AI_PASSIVE
        )
    except socket.gaierror as exc:
        raise NetworkError("network.error.resolve_failed", permanent=True) from exc
    if not infos:
        raise NetworkError("network.error.resolve_failed", permanent=True)
    return list(infos)


@dataclass
class _Client:
    sock: socket.socket
    peer: str
    pending: bytearray = field(default_factory=bytearray)


@dataclass
class _Handshake:
    sock: ssl.SSLSocket
    peer: str
    deadline_ns: int
    wants_write: bool = False


class TcpServerBackend:
    """A listening TCP server with bounded clients, per-client buffers and peer targeting."""

    def __init__(
        self,
        settings: TcpSettings,
        *,
        platform: str,
        clock: Clock | None = None,
        password: Callable[[], str | None] | None = None,
        socket_factory: Callable[..., socket.socket] = socket.socket,
    ) -> None:
        if settings.role != "server":
            raise ValueError("a TCP server backend needs server settings")
        self._settings = settings
        self._platform = platform
        self._clock = clock or PerfCounterClock()
        self._password = password
        self._socket_factory = socket_factory
        self._listener: socket.socket | None = None
        self._context: ssl.SSLContext | None = None
        self._clients: dict[str, _Client] = {}
        self._handshaking: dict[str, _Handshake] = {}
        self._order: list[str] = []
        self._target: str | None = None
        self._cancel = _CancelFlag()
        self._tls: TlsNegotiated | None = None
        self._rejected = 0
        self._setup_failures = 0
        self._handshake_failures = 0

    def open(self) -> None:
        settings = self._settings
        self._cancel.clear()
        self._tls = None
        self._clients.clear()
        self._handshaking.clear()
        self._order.clear()
        self._target = None
        reason = tcp_settings_error(settings)
        if reason:
            raise NetworkError(reason, permanent=True)
        capability = tcp_capability_reason(settings, self._platform)
        if capability:
            raise NetworkError(capability, permanent=True)
        self._context = None
        if settings.tls.enabled:
            password = self._password() if self._password is not None else None
            self._context = new_server_context(settings.tls, password=password)
        last_error: OSError | NetworkError | None = None
        for family, socktype, protocol, _canonical, sockaddr in _listen_addresses(
            settings.host, settings.port
        ):
            listener = self._socket_factory(family, socktype, protocol)
            try:
                apply_address_reuse(
                    listener,
                    reuse_address=settings.reuse_address,
                    reuse_port=False,
                    platform=self._platform,
                )
                apply_buffers(
                    listener, recv_buffer=settings.recv_buffer, send_buffer=settings.send_buffer
                )
                listener.bind(sockaddr)
                listener.listen(settings.backlog)
                listener.setblocking(False)
            except OSError as exc:
                close_quietly(listener)
                last_error = exc
                mapped = mapped_os_error(exc)
                if mapped is not None and mapped.permanent:
                    raise mapped from exc
                continue
            self._listener = listener
            return
        if last_error is None:
            raise NetworkError("network.error.resolve_failed", permanent=True)
        failure = _mapped(last_error)
        raise failure from last_error

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        listener = self._require_listener()
        wait_ns = 0 if timeout_s <= 0 else round(min(timeout_s, 1e6) * 1_000_000_000)
        deadline_ns = self._clock.monotonic_ns() + wait_ns
        while True:
            self._accept_pending(listener)
            self._expire_handshakes()
            chunk = self._serve_pending(max_bytes)
            if chunk is not None:
                return chunk
            if self._cancel.is_set():
                return None
            remaining_ns = deadline_ns - self._clock.monotonic_ns()
            if remaining_ns <= 0:
                return None
            chunk = self._read_ready(listener, max_bytes, remaining_ns)
            if chunk is not None:
                return chunk

    def _read_ready(
        self, listener: socket.socket, max_bytes: int, remaining_ns: int
    ) -> Chunk | None:
        sockets = [
            listener,
            *(client.sock for client in self._clients.values()),
            *(entry.sock for entry in self._handshaking.values()),
        ]
        writable_watch = [entry.sock for entry in self._handshaking.values() if entry.wants_write]
        wait_s = min(SELECT_SLICE_S, max(0.0, remaining_ns / 1_000_000_000))
        try:
            readable, writable, _exceptional = select.select(sockets, writable_watch, [], wait_s)
        except (OSError, ValueError):
            return None
        for sock in dict.fromkeys((*readable, *writable)):
            if sock is listener:
                self._accept_pending(listener)
                continue
            handshake_peer = self._handshake_peer_of(sock)
            if handshake_peer is not None:
                self._advance_handshake(handshake_peer)
                continue
            chunk = self._read_client(sock, max_bytes)
            if chunk is not None:
                return chunk
        return None

    def _accept_pending(self, listener: socket.socket) -> None:
        settings = self._settings
        while True:
            try:
                conn, address = listener.accept()
            except (BlockingIOError, InterruptedError, OSError):
                return
            peer = format_peer(str(address[0]), int(address[1]))
            busy = peer in self._clients or peer in self._handshaking
            if busy or len(self._clients) + len(self._handshaking) >= settings.max_clients:
                self._rejected += 1
                close_quietly(conn)
                continue
            if self._context is not None:
                started = self._start_handshake(conn)
                if started is not None:
                    wrapped, deadline_ns = started
                    self._handshaking[peer] = _Handshake(wrapped, peer, deadline_ns)
                continue
            admitted = self._admit_plain(conn)
            if admitted is None:
                continue
            self._clients[peer] = _Client(admitted, peer)
            self._order.append(peer)

    def _prepare_client(self, conn: socket.socket) -> bool:
        """Apply TCP options before admission or TLS negotiation."""
        try:
            conn.setblocking(True)
            apply_tcp_connection_options(conn, self._settings, self._platform)
        except (OSError, NetworkError):
            close_quietly(conn)
            self._setup_failures += 1
            return False
        return True

    def _admit_plain(self, conn: socket.socket) -> socket.socket | None:
        if not self._prepare_client(conn):
            return None
        try:
            conn.setblocking(False)
        except OSError:
            close_quietly(conn)
            self._setup_failures += 1
            return None
        return conn

    def _start_handshake(self, conn: socket.socket) -> tuple[ssl.SSLSocket, int] | None:
        context = self._context
        if context is None:
            close_quietly(conn)
            return None
        if not self._prepare_client(conn):
            return None
        wrapped: ssl.SSLSocket | None = None
        try:
            wrapped = context.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
            wrapped.setblocking(False)
        except (ssl.SSLError, ValueError, OSError):
            close_quietly(wrapped if wrapped is not None else conn)
            self._handshake_failures += 1
            return None
        deadline_ns = self._clock.monotonic_ns() + self._settings.connect_timeout_ms * 1_000_000
        return wrapped, deadline_ns

    def _advance_handshake(self, peer: str) -> None:
        entry = self._handshaking.get(peer)
        if entry is None:
            return
        try:
            entry.sock.do_handshake()
        except ssl.SSLWantReadError:
            entry.wants_write = False
            return
        except ssl.SSLWantWriteError:
            entry.wants_write = True
            return
        except (ssl.SSLError, OSError):
            self._fail_handshake(peer, entry)
            return
        self._handshaking.pop(peer, None)
        if self._cancel.is_set() or self._clock.monotonic_ns() > entry.deadline_ns:
            self._handshake_failures += 1
            close_quietly(entry.sock)
            return
        self._tls = negotiated(entry.sock)
        self._clients[peer] = _Client(entry.sock, peer)
        self._order.append(peer)

    def _fail_handshake(self, peer: str, entry: _Handshake) -> None:
        self._handshaking.pop(peer, None)
        self._handshake_failures += 1
        close_quietly(entry.sock)

    def _handshake_peer_of(self, sock: socket.socket) -> str | None:
        for peer, entry in self._handshaking.items():
            if entry.sock is sock:
                return peer
        return None

    def _expire_handshakes(self) -> None:
        now = self._clock.monotonic_ns()
        expired = [peer for peer, entry in self._handshaking.items() if now >= entry.deadline_ns]
        for peer in expired:
            entry = self._handshaking.pop(peer)
            self._handshake_failures += 1
            close_quietly(entry.sock)

    def _read_client(self, sock: socket.socket, max_bytes: int) -> Chunk | None:
        peer = self._peer_of(sock)
        if peer is None:
            return None
        client = self._clients[peer]
        room = self._settings.client_buffer_bytes - len(client.pending)
        if room <= 0:
            return None
        try:
            data = sock.recv(room)
        except (BlockingIOError, InterruptedError):
            return None
        except ssl.SSLWantReadError:
            return None
        except ssl.SSLError as exc:
            if isinstance(exc, ssl.SSLWantWriteError):
                return None
            self._drop(peer)
            return None
        except OSError:
            self._drop(peer)
            return None
        if not data:
            self._drop(peer)
            return None
        client.pending.extend(data)
        return self._take(client, max_bytes)

    def _serve_pending(self, max_bytes: int) -> Chunk | None:
        if not self._order:
            return None
        self._order.append(self._order.pop(0))
        for peer in list(self._order):
            client = self._clients.get(peer)
            if client is None:
                continue
            if client.pending:
                return self._take(client, max_bytes)
            # Decrypted bytes can be ready even when select sees no socket activity.
            if isinstance(client.sock, ssl.SSLSocket) and client.sock.pending():
                return self._read_client(client.sock, max_bytes)
        return None

    @staticmethod
    def _take(client: _Client, max_bytes: int) -> Chunk:
        take = min(max_bytes, len(client.pending))
        data = bytes(client.pending[:take])
        del client.pending[:take]
        return Chunk(data, True, client.peer)

    def _drop(self, peer: str) -> None:
        client = self._clients.pop(peer, None)
        if peer in self._order:
            self._order.remove(peer)
        if client is not None:
            close_quietly(client.sock)

    def _peer_of(self, sock: socket.socket) -> str | None:
        for peer in self._order:
            client = self._clients.get(peer)
            if client is not None and client.sock is sock:
                return peer
        return None

    def peers(self) -> tuple[str, ...]:
        return tuple(sorted(self._clients))

    def set_target(self, peer: str | None) -> None:
        if peer is not None:
            check_peer_text(peer)
        self._target = peer

    def write(self, data: bytes, timeout_s: float) -> int:
        return self.write_to_peers(data, timeout_s, lambda _peer, _accepted: None)

    def write_to_peers(
        self, data: bytes, timeout_s: float, report: Callable[[str, int], None]
    ) -> int:
        targets = self._targets()
        if not targets:
            raise RequestError("network.error.no_clients")
        if timeout_s <= 0:
            raise RequestError("network.error.write_timeout")
        deadline_ns = (
            None
            if math.isinf(timeout_s)
            else self._clock.monotonic_ns() + round(timeout_s * 1_000_000_000)
        )
        delivered = 0
        for client in targets:
            if self._send_all(client, data, deadline_ns, report):
                delivered += 1
        if delivered == 0:
            raise RequestError("network.error.send_failed")
        return len(data)

    def _targets(self) -> list[_Client]:
        if self._target is None:
            if self._settings.send_target == "selected":
                raise RequestError("network.error.peer_required")
            return [self._clients[peer] for peer in self._order if peer in self._clients]
        client = self._clients.get(self._target)
        if client is None:
            raise RequestError("network.error.peer_not_connected")
        return [client]

    def _send_all(
        self,
        client: _Client,
        data: bytes,
        deadline_ns: int | None,
        report: Callable[[str, int], None],
    ) -> bool:
        view = memoryview(data)
        offset = 0
        try:
            while offset < len(data):
                try:
                    sent = client.sock.send(view[offset:])
                except (BlockingIOError, InterruptedError, ssl.SSLWantWriteError):
                    if not self._wait_socket(client.sock, False, deadline_ns):
                        # A partial frame or pending TLS write cannot be safely resumed.
                        self._drop(client.peer)
                        raise RequestError("network.error.write_timeout") from None
                    continue
                except ssl.SSLWantReadError:
                    if not self._wait_socket(client.sock, True, deadline_ns):
                        # A partial frame or pending TLS write cannot be safely resumed.
                        self._drop(client.peer)
                        raise RequestError("network.error.write_timeout") from None
                    continue
                except (OSError, ssl.SSLError):
                    self._drop(client.peer)
                    return False
                if sent <= 0 or sent > len(data) - offset:
                    self._drop(client.peer)
                    return False
                offset += sent
            return True
        finally:
            if offset:
                report(client.peer, offset)

    def _wait_socket(self, sock: socket.socket, readable: bool, deadline_ns: int | None) -> bool:
        while True:
            if self._cancel.is_set():
                return False
            if deadline_ns is None:
                wait_s = SELECT_SLICE_S
            else:
                remaining_ns = deadline_ns - self._clock.monotonic_ns()
                if remaining_ns <= 0:
                    return False
                wait_s = min(SELECT_SLICE_S, remaining_ns / 1_000_000_000)
            reads = [sock] if readable else []
            writes = [] if readable else [sock]
            try:
                ready_read, ready_write, _exceptional = select.select(reads, writes, [], wait_s)
            except (OSError, ValueError):
                return False
            if ready_read or ready_write:
                return True

    def control(self, op: ControlOp) -> None:
        del op

    def cancel(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        self._cancel.set()
        listener, self._listener = self._listener, None
        clients, self._clients = self._clients, {}
        handshaking, self._handshaking = self._handshaking, {}
        self._order.clear()
        close_quietly(listener)
        for client in clients.values():
            close_quietly(client.sock)
        for entry in handshaking.values():
            close_quietly(entry.sock)

    def tls_info(self) -> TlsNegotiated | None:
        return self._tls

    @property
    def rejected_clients(self) -> int:
        return self._rejected

    @property
    def setup_failures(self) -> int:
        return self._setup_failures

    @property
    def handshake_failures(self) -> int:
        return self._handshake_failures

    def _require_listener(self) -> socket.socket:
        if self._listener is None:
            raise RuntimeError("TCP server is not listening")
        return self._listener
