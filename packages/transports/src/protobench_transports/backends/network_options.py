"""Socket options applied by the TCP and UDP backends (product sections 3.2 and 3.3).

Kept apart from the backends so a recording socket stub can assert every option.
"""

from __future__ import annotations

import errno
import socket
import struct
from typing import Any

from protobench_transports.network import NetworkError, TcpSettings

SELECT_SLICE_S = 0.05
"""Longest wait without checking the cancellation flag (bounded close, A37)."""


def apply_address_reuse(
    sock: socket.socket, *, reuse_address: bool, reuse_port: bool, platform: str
) -> None:
    """SO_REUSEADDR and, where the OS has it, SO_REUSEPORT; Windows refuses the latter."""
    if reuse_address:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if not reuse_port:
        return
    option = getattr(socket, "SO_REUSEPORT", None)
    if platform == "win32" or option is None:
        reason = (
            "network.capability.reuse_port_windows"
            if platform == "win32"
            else "network.capability.platform_unsupported"
        )
        raise NetworkError(reason, permanent=True)
    sock.setsockopt(socket.SOL_SOCKET, option, 1)


def apply_buffers(sock: socket.socket, *, recv_buffer: int, send_buffer: int) -> None:
    """SO_RCVBUF / SO_SNDBUF; zero keeps the OS default."""
    if recv_buffer:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, recv_buffer)
    if send_buffer:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, send_buffer)


def apply_tcp_connection_options(sock: socket.socket, settings: TcpSettings, platform: str) -> None:
    """TCP_NODELAY, keep-alive tuning and SO_LINGER on a connected socket."""
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1 if settings.nodelay else 0)
    if settings.keepalive:
        _apply_keepalive(sock, settings, platform)
    if settings.linger:
        linger = struct.pack("hh" if platform == "win32" else "ii", 1, settings.linger_s)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)


def _apply_keepalive(sock: socket.socket, settings: TcpSettings, platform: str) -> None:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    if platform == "win32":
        _windows_keepalive(sock, settings.keepalive_idle_s, settings.keepalive_interval_s)
        return
    _posix_option(sock, "TCP_KEEPIDLE", "TCP_KEEPALIVE", settings.keepalive_idle_s)
    _posix_option(sock, "TCP_KEEPINTVL", None, settings.keepalive_interval_s)
    _posix_option(sock, "TCP_KEEPCNT", None, settings.keepalive_count)


def _windows_keepalive(sock: socket.socket, idle_s: int, interval_s: int) -> None:
    """SIO_KEEPALIVE_VALS: Windows has no TCP_KEEPCNT, the idle and interval apply."""
    raw: Any = sock
    ioctl = getattr(raw, "ioctl", None)
    command = getattr(socket, "SIO_KEEPALIVE_VALS", None)
    if ioctl is None or command is None:
        raise NetworkError("network.capability.platform_unsupported", permanent=True)
    ioctl(command, (1, idle_s * 1000, interval_s * 1000))


def _posix_option(sock: socket.socket, primary: str, fallback: str | None, value: int) -> None:
    option = getattr(socket, primary, None)
    if option is None and fallback is not None:
        option = getattr(socket, fallback, None)
    if option is None:
        raise NetworkError("network.capability.platform_unsupported", permanent=True)
    sock.setsockopt(socket.IPPROTO_TCP, int(option), value)


def any_address(family: int) -> str:
    """The wildcard bind address text of an address family."""
    if family == socket.AF_INET6:
        return "::"
    return "0.0.0.0"


def mapped_os_error(exc: BaseException) -> NetworkError | None:
    """Map a local OS failure to its translated reason, or ``None`` for a generic detail."""
    if isinstance(exc, NetworkError):
        return exc
    if isinstance(exc, socket.gaierror):
        return NetworkError("network.error.resolve_failed")
    if isinstance(exc, TimeoutError):
        return NetworkError("network.error.connect_timeout")
    if isinstance(exc, ConnectionRefusedError):
        return NetworkError("network.error.connect_refused")
    if not isinstance(exc, OSError):
        return None
    code = exc.errno
    if code == errno.EADDRINUSE:
        return NetworkError("network.error.port_in_use", permanent=True)
    if code in (errno.EACCES, errno.EPERM):
        return NetworkError("network.error.permission_denied", permanent=True)
    if code == errno.EADDRNOTAVAIL:
        return NetworkError("network.error.address_unavailable", permanent=True)
    if code == errno.ECONNREFUSED:
        return NetworkError("network.error.connect_refused")
    if code in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return NetworkError("network.error.unreachable")
    return None


def close_quietly(sock: socket.socket | None) -> None:
    """Close a socket without letting a teardown error hide the first failure."""
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        pass
