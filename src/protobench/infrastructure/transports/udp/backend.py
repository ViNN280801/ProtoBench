"""UDP datagram backend: bind, remote, reply-to-last-sender, broadcast, multicast, options.

One ``read`` returns one datagram; datagram boundaries are never merged. The socket stays
unconnected, so an ICMP port-unreachable reported by Windows after a send is ignored.
"""

from __future__ import annotations

import ipaddress
import math
import socket
import struct
import threading
from collections.abc import Callable
from typing import Any

from protobench.application.transport.ports import Clock
from protobench.domain.network import (
    NetworkError,
    RequestError,
    UdpSettings,
    format_peer,
    udp_settings_error,
)
from protobench.domain.network_capabilities import udp_capability_reason
from protobench.domain.transport import Chunk, ControlOp
from protobench.infrastructure.discovery.network import NetSnapshot
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.network_options import (
    SELECT_SLICE_S,
    any_address,
    apply_address_reuse,
    apply_buffers,
    close_quietly,
    mapped_os_error,
)


def _host_version(host: str) -> int | None:
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).version
    except ValueError:
        return None


def _family(settings: UdpSettings) -> int:
    """One address family per socket; mixed IPv4 and IPv6 literals are refused."""
    versions: set[int] = set()
    hosts = [settings.bind_host]
    if not settings.reply_to_last_sender:
        hosts.append(settings.remote_host)
    for host in hosts:
        version = _host_version(host) if host else None
        if version is not None:
            versions.add(version)
    for group in settings.multicast_groups:
        versions.add(ipaddress.ip_address(group).version)
    if len(versions) > 1:
        raise NetworkError("network.error.address_family_mismatch", permanent=True)
    return socket.AF_INET6 if versions == {6} else socket.AF_INET


def _remote_is_multicast(settings: UdpSettings) -> bool:
    if settings.reply_to_last_sender or not settings.remote_host:
        return False
    try:
        return ipaddress.ip_address(settings.remote_host).is_multicast
    except ValueError:
        return False


def _interface_v4(value: str) -> str:
    if not value:
        return "0.0.0.0"
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError as exc:
        raise NetworkError("network.error.multicast_interface_family", permanent=True) from exc


def _interface_index(value: str) -> int:
    if not value:
        return 0
    if value.isascii() and value.isdigit():
        return int(value)
    raise NetworkError("network.error.multicast_interface_family", permanent=True)


def _join_multicast(sock: socket.socket, settings: UdpSettings, family: int) -> None:
    """Join every group and apply TTL, loopback and outgoing interface."""
    groups = settings.multicast_groups
    interface = settings.multicast_interface
    ttl = settings.multicast_ttl
    loop = 1 if settings.multicast_loopback else 0
    if not groups and not _remote_is_multicast(settings):
        return
    if family == socket.AF_INET:
        member_interface = _interface_v4(interface)
        if interface:
            sock.setsockopt(
                socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(member_interface)
            )
        for group in groups:
            mreq = socket.inet_aton(group) + socket.inet_aton(member_interface)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", ttl))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack("B", loop))
        return
    index = _interface_index(interface)
    if interface:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, index)
    for group in groups:
        mreq = socket.inet_pton(socket.AF_INET6, group) + struct.pack("@I", index)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, mreq)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, ttl)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_LOOP, loop)


def _resolve_remote(host: str, port: int, family: int) -> Any:
    try:
        infos = socket.getaddrinfo(host, port, family, socket.SOCK_DGRAM)
    except socket.gaierror as exc:
        raise NetworkError("network.error.resolve_failed") from exc
    if not infos:
        raise NetworkError("network.error.resolve_failed")
    return infos[0][4]


def _directed_broadcast(host: str, network: Callable[[], NetSnapshot] | None) -> bool:
    """Trust only local interface broadcasts. An unknown subnet stays pinned."""
    if network is None:
        return False
    try:
        for addresses in network().addrs.values():
            for addr in addresses:
                if addr.family != socket.AF_INET:
                    continue
                if addr.broadcast:
                    if addr.broadcast == host:
                        return True
                elif addr.netmask:
                    # Some hosts expose only the mask. /31 and /32 have no broadcast.
                    subnet = ipaddress.IPv4Network((addr.address, addr.netmask), strict=False)
                    if subnet.prefixlen < 31 and str(subnet.broadcast_address) == host:
                        return True
    except (ImportError, OSError, RuntimeError, ValueError):
        return False
    return False


class UdpBackend:
    """One UDP endpoint; implements the Backend port with datagram boundaries kept."""

    def __init__(
        self,
        settings: UdpSettings,
        *,
        platform: str,
        clock: Clock | None = None,
        socket_factory: Callable[..., socket.socket] = socket.socket,
        network: Callable[[], NetSnapshot] | None = None,
    ) -> None:
        self._settings = settings
        self._network = network
        self._platform = platform
        self._clock = clock or PerfCounterClock()
        self._socket_factory = socket_factory
        self._sock: socket.socket | None = None
        self._remote: Any = None
        self._last_sender: Any = None
        self._cancel = threading.Event()

    def open(self) -> None:
        settings = self._settings
        self._cancel.clear()
        reason = udp_settings_error(settings)
        if reason:
            raise NetworkError(reason, permanent=True)
        capability = udp_capability_reason(settings, self._platform)
        if capability:
            raise NetworkError(capability, permanent=True)
        family = _family(settings)
        sock = self._socket_factory(family, socket.SOCK_DGRAM)
        try:
            apply_address_reuse(
                sock,
                reuse_address=settings.reuse_address,
                reuse_port=settings.reuse_port,
                platform=self._platform,
            )
            apply_buffers(sock, recv_buffer=settings.recv_buffer, send_buffer=settings.send_buffer)
            if settings.broadcast and family == socket.AF_INET:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind((settings.bind_host or any_address(family), settings.bind_port))
            _join_multicast(sock, settings, family)
            self._remote = None
            if not settings.reply_to_last_sender:
                self._remote = _resolve_remote(settings.remote_host, settings.remote_port, family)
        except (OSError, NetworkError) as exc:
            close_quietly(sock)
            mapped = mapped_os_error(exc) or exc
            raise mapped from exc
        self._sock = sock
        self._last_sender = None

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        sock = self._require_sock()
        if timeout_s <= 0:
            sock.settimeout(0.0)
            return self._receive_once(sock, max_bytes)
        deadline_ns = (
            None
            if math.isinf(timeout_s)
            else self._clock.monotonic_ns() + round(timeout_s * 1_000_000_000)
        )
        while True:
            if self._cancel.is_set():
                return None
            remaining_ns = None if deadline_ns is None else deadline_ns - self._clock.monotonic_ns()
            if remaining_ns is not None and remaining_ns <= 0:
                return None
            wait_s = (
                SELECT_SLICE_S
                if remaining_ns is None
                else min(SELECT_SLICE_S, remaining_ns / 1_000_000_000)
            )
            sock.settimeout(max(0.001, wait_s))
            chunk = self._receive_once(sock, max_bytes)
            if chunk is not None:
                return chunk

    def _receive_once(self, sock: socket.socket, max_bytes: int) -> Chunk | None:
        try:
            data, address = sock.recvfrom(max_bytes)
        except (TimeoutError, BlockingIOError, InterruptedError, ConnectionResetError):
            return None
        self._last_sender = address
        return Chunk(data, True, format_peer(str(address[0]), int(address[1])))

    def reply_peer(self) -> str | None:
        settings = self._settings
        target = self._last_sender if settings.reply_to_last_sender else self._remote
        if not target:
            return None
        if not settings.reply_to_last_sender:
            host = str(target[0])
            if ipaddress.ip_address(host).is_multicast or host == "255.255.255.255":
                return None
            if settings.broadcast and _directed_broadcast(host, self._network):
                return None
        return format_peer(str(target[0]), int(target[1]))

    def endpoints(self) -> tuple[str, str]:
        """Bound address (possibly wildcard) and last resolved send target."""
        sock = self._require_sock()
        target = self._last_sender if self._settings.reply_to_last_sender else self._remote
        try:
            local = sock.getsockname()
        except (AttributeError, OSError):
            return "", ""
        peer = format_peer(str(target[0]), int(target[1])) if target else ""
        return format_peer(str(local[0]), int(local[1])), peer

    @property
    def datagram(self) -> bool:
        return True

    def write(self, data: bytes, timeout_s: float) -> int:
        sock = self._require_sock()
        settings = self._settings
        if len(data) > settings.max_datagram:
            raise RequestError("network.error.datagram_too_large")
        target = self._last_sender if settings.reply_to_last_sender else self._remote
        if target is None:
            raise RequestError("network.error.no_sender")
        if timeout_s <= 0:
            raise RequestError("network.error.write_timeout")
        sock.settimeout(None if math.isinf(timeout_s) else timeout_s)
        try:
            sent = sock.sendto(data, target)
        except (TimeoutError, BlockingIOError, InterruptedError) as exc:
            raise RequestError("network.error.write_timeout") from exc
        if sent != len(data):
            raise OSError("UDP datagram was not sent whole")
        return sent

    def control(self, op: ControlOp) -> None:
        del op

    def cancel(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        sock, self._sock = self._sock, None
        close_quietly(sock)

    def _require_sock(self) -> socket.socket:
        if self._sock is None:
            raise RuntimeError("UDP socket is not open")
        return self._sock
