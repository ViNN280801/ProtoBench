"""Edge paths of the UDP backend: family choice, multicast options and I/O failures."""

from __future__ import annotations

import math
import socket
import struct
from typing import Any, cast

import pytest
from support import private_attribute

from protobench.domain.network import NetworkError, UdpSettings
from protobench.domain.transport import ControlKind, ControlOp
from protobench.infrastructure.transports.udp import backend as udp_module
from protobench.infrastructure.transports.udp.backend import UdpBackend


class FakeSocket:
    def __init__(self, family: int = socket.AF_INET) -> None:
        self.family = family
        self.options: list[tuple[int, int, Any]] = []
        self.binds: list[Any] = []
        self.timeouts: list[float | None] = []
        self.sent: list[tuple[bytes, Any]] = []
        self.incoming: list[BaseException | tuple[bytes, Any]] = []
        self.closed = 0
        self.send_error: BaseException | None = None
        self.send_result: int | None = None

    def setsockopt(self, level: int, option: int, value: Any) -> None:
        self.options.append((level, option, value))

    def bind(self, address: Any) -> None:
        self.binds.append(address)

    def settimeout(self, value: float | None) -> None:
        self.timeouts.append(value)

    def recvfrom(self, max_bytes: int) -> tuple[bytes, Any]:
        del max_bytes
        if self.incoming:
            effect = self.incoming.pop(0)
            if isinstance(effect, BaseException):
                raise effect
            return effect
        raise TimeoutError("empty")

    def sendto(self, data: bytes, address: Any) -> int:
        if self.send_error is not None:
            raise self.send_error
        self.sent.append((bytes(data), address))
        if self.send_result is not None:
            return self.send_result
        return len(data)

    def close(self) -> None:
        self.closed += 1


def as_sock(value: object) -> socket.socket:
    return cast("socket.socket", value)


def make_udp(
    settings: UdpSettings, fake: FakeSocket | None = None
) -> tuple[UdpBackend, FakeSocket]:
    sock = fake or FakeSocket()
    backend = UdpBackend(
        settings,
        platform="win32",
        socket_factory=lambda *_args: as_sock(sock),
    )
    return backend, sock


def test_family_and_multicast_helpers_cover_host_names() -> None:
    family = private_attribute(udp_module, "_family")
    assert family(UdpSettings(bind_host="", remote_host="", reply_to_last_sender=True)) == (
        socket.AF_INET
    )
    assert family(UdpSettings(bind_host="localhost", remote_host="localhost")) == socket.AF_INET
    assert (
        family(
            UdpSettings(
                bind_host="localhost",
                remote_host="",
                reply_to_last_sender=True,
                multicast_groups=("ff02::1",),
            )
        )
        == socket.AF_INET6
    )
    is_multicast = private_attribute(udp_module, "_remote_is_multicast")
    assert is_multicast(UdpSettings(remote_host="", reply_to_last_sender=True)) is False
    assert is_multicast(UdpSettings(remote_host="localhost")) is False
    assert is_multicast(UdpSettings(remote_host="239.255.0.1")) is True


def test_ipv4_multicast_without_an_interface_uses_the_wildcard() -> None:
    backend, fake = make_udp(
        UdpSettings(
            bind_host="127.0.0.1",
            bind_port=0,
            remote_host="127.0.0.1",
            multicast_groups=("239.255.0.1",),
            multicast_interface="",
        )
    )
    backend.open()
    joined = socket.inet_aton("239.255.0.1") + socket.inet_aton("0.0.0.0")
    assert (socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, joined) in fake.options
    assert not any(option == socket.IP_MULTICAST_IF for _l, option, _v in fake.options)
    backend.close()


def test_remote_multicast_without_groups_sets_ttl_only() -> None:
    settings = UdpSettings(
        bind_host="127.0.0.1", bind_port=0, remote_host="239.255.0.1", multicast_ttl=3
    )
    backend, fake = make_udp(settings)
    backend.open()
    assert (socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("B", 3)) in fake.options
    assert not any(option == socket.IP_ADD_MEMBERSHIP for _l, option, _v in fake.options)
    backend.close()


def test_ipv6_multicast_without_interface_and_bad_interface() -> None:
    settings = UdpSettings(
        bind_host="::",
        bind_port=0,
        remote_host="::1",
        remote_port=7000,
        multicast_groups=("ff02::1",),
        multicast_interface="",
    )
    backend, sock = make_udp(settings, FakeSocket(socket.AF_INET6))
    backend.open()
    joined = socket.inet_pton(socket.AF_INET6, "ff02::1") + struct.pack("@I", 0)
    assert (socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, joined) in sock.options
    assert not any(option == socket.IPV6_MULTICAST_IF for _l, option, _v in sock.options)
    backend.close()

    index_of = private_attribute(udp_module, "_interface_index")
    assert index_of("") == 0
    with pytest.raises(NetworkError) as found:
        index_of("eth0")
    assert found.value.message_key == "network.error.multicast_interface_family"


def test_udp_resolve_failure_and_empty_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = UdpSettings(bind_host="127.0.0.1", bind_port=0, remote_host="127.0.0.1")

    def fail(*_args: object, **_kwargs: object) -> Any:
        raise socket.gaierror("no dns")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    backend, fake = make_udp(settings)
    with pytest.raises(NetworkError) as found:
        backend.open()
    assert found.value.message_key == "network.error.resolve_failed"
    assert fake.closed == 1

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [])
    backend, _fake = make_udp(settings)
    with pytest.raises(NetworkError) as found:
        backend.open()
    assert found.value.message_key == "network.error.resolve_failed"


def test_udp_bind_conflict_is_a_translated_error() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
        busy = UdpBackend(
            UdpSettings(bind_host="127.0.0.1", bind_port=port, remote_host="127.0.0.1"),
            platform="win32",
        )
        with pytest.raises(NetworkError) as found:
            busy.open()
        assert found.value.message_key == "network.error.port_in_use"
        assert found.value.permanent


def test_udp_io_error_branches() -> None:
    settings = UdpSettings(bind_host="127.0.0.1", bind_port=0, remote_host="127.0.0.1")
    backend, fake = make_udp(settings)
    with pytest.raises(RuntimeError):
        backend.read(4, 0.1)
    with pytest.raises(RuntimeError):
        backend.write(b"x", 0.1)
    backend.open()
    with pytest.raises(NetworkError) as found:
        backend.write(b"x", 0.0)
    assert found.value.message_key == "network.error.write_timeout"

    for error in (TimeoutError("t"), BlockingIOError(), InterruptedError()):
        fake.send_error = error
        with pytest.raises(NetworkError) as found:
            backend.write(b"ab", 1.0)
        assert found.value.message_key == "network.error.write_timeout"
    fake.send_error = None

    fake.incoming.extend([ConnectionResetError("rst"), (b"late", ("127.0.0.1", 10))])
    assert backend.read(4, 0.05) is not None

    fake.incoming.append(TimeoutError("slice"))
    fake.incoming.append((b"inf", ("127.0.0.1", 11)))
    chunk = backend.read(4, math.inf)
    assert chunk is not None and chunk.data == b"inf"
    backend.control(ControlOp(ControlKind.DTR, True))
    backend.close()
    backend.close()
    assert fake.closed == 1
