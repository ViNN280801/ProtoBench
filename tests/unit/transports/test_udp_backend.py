"""UDP backend: every option, datagram boundaries, loopback exchange and error mapping."""

from __future__ import annotations

import socket
import struct
from typing import Any

import pytest

from protobench.domain.network import NetworkError, UdpSettings, format_peer
from protobench.domain.transport import Chunk
from protobench.infrastructure.transports.udp.backend import UdpBackend


class FakeDatagramSocket:
    """Records option, bind and sendto calls; recvfrom returns scripted datagrams."""

    def __init__(self, family: int, socktype: int) -> None:
        self.family = family
        self.socktype = socktype
        self.options: list[tuple[int, int, Any]] = []
        self.binds: list[tuple[str, int]] = []
        self.timeouts: list[float | None] = []
        self.sent: list[tuple[bytes, Any]] = []
        self.incoming: list[tuple[bytes, Any]] = []
        self.closed = 0
        self.send_result: int | None = None

    def setsockopt(self, level: int, option: int, value: Any) -> None:
        self.options.append((level, option, value))

    def bind(self, address: tuple[str, int]) -> None:
        self.binds.append(address)

    def settimeout(self, value: float | None) -> None:
        self.timeouts.append(value)

    def recvfrom(self, max_bytes: int) -> tuple[bytes, Any]:
        del max_bytes
        if not self.incoming:
            raise TimeoutError("timed out")
        return self.incoming.pop(0)

    def sendto(self, data: bytes, address: Any) -> int:
        self.sent.append((bytes(data), address))
        return len(data) if self.send_result is None else self.send_result

    def close(self) -> None:
        self.closed += 1


def free_udp_port(family: int = socket.AF_INET, host: str = "127.0.0.1") -> int:
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


def make_udp(
    settings: UdpSettings, platform: str = "win32"
) -> tuple[UdpBackend, FakeDatagramSocket]:
    fake = FakeDatagramSocket(socket.AF_INET, socket.SOCK_DGRAM)
    backend = UdpBackend(
        settings,
        platform=platform,
        socket_factory=lambda *_args: fake,  # type: ignore[arg-type]
    )
    return backend, fake


def test_udp_settings_reach_the_socket_and_join_multicast() -> None:
    settings = UdpSettings(
        bind_host="127.0.0.1",
        bind_port=0,
        remote_host="127.0.0.1",
        remote_port=7000,
        broadcast=True,
        multicast_groups=("239.255.0.1",),
        multicast_interface="127.0.0.1",
        multicast_ttl=4,
        multicast_loopback=True,
        reuse_address=True,
        recv_buffer=4096,
        send_buffer=8192,
        max_datagram=1200,
    )
    backend, fake = make_udp(settings)
    backend.open()
    assert (socket.SOL_SOCKET, socket.SO_RCVBUF, 4096) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_SNDBUF, 8192) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) in fake.options
    assert (socket.SOL_SOCKET, socket.SO_BROADCAST, 1) in fake.options
    assert fake.binds == [("127.0.0.1", 0)]
    assert (
        socket.IPPROTO_IP,
        socket.IP_MULTICAST_IF,
        socket.inet_aton("127.0.0.1"),
    ) in fake.options
    joined = socket.inet_aton("239.255.0.1") + socket.inet_aton("127.0.0.1")
    assert (socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, joined) in fake.options
    assert (socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", 4)) in fake.options
    assert (socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, struct.pack("B", 1)) in fake.options

    assert backend.write(b"hello", 1.0) == 5
    assert fake.sent == [(b"hello", ("127.0.0.1", 7000))]
    fake.incoming.append((b"reply", ("127.0.0.1", 50001)))
    assert backend.read(64, 0.05) == Chunk(b"reply", True, "127.0.0.1:50001")
    assert backend.read(64, 0.0) is None
    backend.close()
    assert fake.closed == 1


def test_udp_ipv6_multicast_options_reach_the_socket() -> None:
    settings = UdpSettings(
        bind_host="::",
        bind_port=0,
        remote_host="::1",
        remote_port=7000,
        multicast_groups=("ff02::1",),
        multicast_interface="3",
        multicast_ttl=7,
        multicast_loopback=False,
    )
    fake = FakeDatagramSocket(socket.AF_INET6, socket.SOCK_DGRAM)
    backend = UdpBackend(
        settings,
        platform="linux",
        socket_factory=lambda *_args: fake,  # type: ignore[arg-type]
    )
    backend.open()
    assert fake.family == socket.AF_INET6
    assert fake.binds == [("::", 0)]
    joined = socket.inet_pton(socket.AF_INET6, "ff02::1") + struct.pack("@I", 3)
    assert (socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, joined) in fake.options
    assert (socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, 3) in fake.options
    assert (socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 7) in fake.options
    assert (socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_LOOP, 0) in fake.options
    backend.close()


def test_udp_reply_to_last_sender_uses_the_received_address() -> None:
    settings = UdpSettings(
        bind_host="127.0.0.1", bind_port=0, remote_host="", reply_to_last_sender=True
    )
    backend, fake = make_udp(settings)
    backend.open()
    with pytest.raises(NetworkError) as found:
        backend.write(b"first", 1.0)
    assert found.value.message_key == "network.error.no_sender"
    fake.incoming.append((b"question", ("127.0.0.1", 51000)))
    chunk = backend.read(64, 0.05)
    assert chunk is not None and chunk.peer == "127.0.0.1:51000"
    assert backend.write(b"answer", 1.0) == 6
    assert fake.sent == [(b"answer", ("127.0.0.1", 51000))]
    backend.close()


def test_udp_oversized_and_partial_sends_are_reported() -> None:
    settings = UdpSettings(
        bind_host="127.0.0.1", bind_port=0, remote_host="127.0.0.1", max_datagram=8
    )
    backend, fake = make_udp(settings)
    backend.open()
    assert backend.write(b"12345678", 1.0) == 8
    with pytest.raises(NetworkError) as found:
        backend.write(b"123456789", 1.0)
    assert found.value.message_key == "network.error.datagram_too_large"
    assert len(fake.sent) == 1
    backend.close()
    fake.send_result = 3
    second = UdpBackend(
        settings,
        platform="win32",
        socket_factory=lambda *_args: fake,  # type: ignore[arg-type]
    )
    second.open()
    with pytest.raises(OSError):
        second.write(b"12345678", 1.0)
    second.close()
    assert fake.closed == 2


@pytest.mark.parametrize(
    ("settings", "key"),
    [
        (
            UdpSettings(remote_host="", reply_to_last_sender=False),
            "network.error.remote_required",
        ),
        (UdpSettings(reuse_port=True), "network.capability.reuse_port_windows"),
        (
            UdpSettings(bind_host="127.0.0.1", remote_host="::1"),
            "network.error.address_family_mismatch",
        ),
        (
            UdpSettings(
                bind_host="127.0.0.1",
                remote_host="127.0.0.1",
                multicast_groups=("239.255.0.1",),
                multicast_interface="5",
            ),
            "network.error.multicast_interface_family",
        ),
    ],
)
def test_udp_refuses_invalid_configurations(settings: UdpSettings, key: str) -> None:
    backend, fake = make_udp(settings)
    with pytest.raises(NetworkError) as found:
        backend.open()
    assert found.value.message_key == key
    assert found.value.permanent
    assert fake.closed <= 1


def test_udp_loopback_exchange_keeps_datagram_boundaries() -> None:
    port_a = free_udp_port()
    port_b = free_udp_port()
    backend_a = UdpBackend(
        UdpSettings(
            bind_host="127.0.0.1", bind_port=port_a, remote_host="127.0.0.1", remote_port=port_b
        ),
        platform="win32",
    )
    backend_b = UdpBackend(
        UdpSettings(
            bind_host="127.0.0.1", bind_port=port_b, remote_host="127.0.0.1", remote_port=port_a
        ),
        platform="win32",
    )
    backend_a.open()
    backend_b.open()
    try:
        assert backend_a.write(b"one", 1.0) == 3
        assert backend_a.write(b"two", 1.0) == 3
        expected_peer = format_peer("127.0.0.1", port_a)
        assert backend_b.read(64, 1.0) == Chunk(b"one", True, expected_peer)
        assert backend_b.read(64, 1.0) == Chunk(b"two", True, expected_peer)
        assert backend_b.read(64, 0.05) is None
        assert backend_b.write(b"", 1.0) == 0
        empty = backend_a.read(64, 1.0)
        assert empty == Chunk(b"", True, format_peer("127.0.0.1", port_b))
    finally:
        backend_a.close()
        backend_b.close()


def test_udp_cancel_makes_read_return_promptly() -> None:
    port = free_udp_port()
    backend = UdpBackend(
        UdpSettings(bind_host="127.0.0.1", bind_port=port, remote_host="127.0.0.1"),
        platform="win32",
    )
    backend.open()
    try:
        backend.cancel()
        assert backend.read(16, 2.0) is None
    finally:
        backend.close()


def test_udp_read_with_zero_timeout_polls_once() -> None:
    backend, fake = make_udp(
        UdpSettings(bind_host="127.0.0.1", bind_port=0, remote_host="127.0.0.1")
    )
    backend.open()
    assert backend.read(16, 0.0) is None
    assert fake.timeouts[-1] == 0.0
    fake.incoming.append((b"x", ("127.0.0.1", 1)))
    assert backend.read(16, 0.0) == Chunk(b"x", True, "127.0.0.1:1")
    backend.close()


def _ipv6_udp_available() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            probe.bind(("::1", 0))
        return True
    except OSError:
        return False


@pytest.mark.skipif(not _ipv6_udp_available(), reason="IPv6 UDP loopback is unavailable here")
def test_udp_ipv6_loopback_exchange() -> None:
    port_a = free_udp_port(socket.AF_INET6, "::1")
    port_b = free_udp_port(socket.AF_INET6, "::1")
    backend_a = UdpBackend(
        UdpSettings(bind_host="::1", bind_port=port_a, remote_host="::1", remote_port=port_b),
        platform="win32",
    )
    backend_b = UdpBackend(
        UdpSettings(bind_host="::1", bind_port=port_b, remote_host="::1", remote_port=port_a),
        platform="win32",
    )
    backend_a.open()
    backend_b.open()
    try:
        assert backend_a.write(b"v6", 1.0) == 2
        chunk = backend_b.read(16, 1.0)
        assert chunk == Chunk(b"v6", True, format_peer("::1", port_a))
    finally:
        backend_a.close()
        backend_b.close()
