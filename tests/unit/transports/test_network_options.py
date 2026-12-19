"""Socket option helpers and OS error mapping on recording sockets."""

from __future__ import annotations

import errno
import socket
import struct
from typing import Any, cast

import pytest

from protobench.domain.network import NetworkError, TcpSettings
from protobench.infrastructure.transports.network_options import (
    any_address,
    apply_address_reuse,
    apply_tcp_connection_options,
    apply_buffers,
    close_quietly,
    mapped_os_error,
)


class Recorder:
    def __init__(self) -> None:
        self.options: list[tuple[int, int, Any]] = []
        self.ioctls: list[tuple[int, Any]] = []

    def setsockopt(self, level: int, option: int, value: Any) -> None:
        self.options.append((level, option, value))

    def ioctl(self, command: int, option: Any) -> bytes:
        self.ioctls.append((command, option))
        return b""


class NoIoctl:
    """A socket stub without the Windows ioctl call."""

    def __init__(self) -> None:
        self.options: list[tuple[int, int, Any]] = []

    def setsockopt(self, level: int, option: int, value: Any) -> None:
        self.options.append((level, option, value))


def as_sock(value: object) -> socket.socket:
    return cast("socket.socket", value)


@pytest.mark.parametrize(
    ("error", "key", "permanent"),
    [
        (NetworkError("network.error.cancelled"), "network.error.cancelled", False),
        (socket.gaierror("dns"), "network.error.resolve_failed", False),
        (TimeoutError("late"), "network.error.connect_timeout", False),
        (ConnectionRefusedError("no"), "network.error.connect_refused", False),
        (OSError(errno.EADDRINUSE, "busy"), "network.error.port_in_use", True),
        (OSError(errno.EACCES, "denied"), "network.error.permission_denied", True),
        (OSError(errno.EPERM, "denied"), "network.error.permission_denied", True),
        (
            OSError(errno.EADDRNOTAVAIL, "gone"),
            "network.error.address_unavailable",
            True,
        ),
        (OSError(errno.ECONNREFUSED, "no"), "network.error.connect_refused", False),
        (OSError(errno.ENETUNREACH, "no"), "network.error.unreachable", False),
        (OSError(errno.EHOSTUNREACH, "no"), "network.error.unreachable", False),
    ],
)
def test_os_errors_map_to_translated_keys(error: BaseException, key: str, permanent: bool) -> None:
    mapped = mapped_os_error(error)
    assert mapped is not None
    assert mapped.message_key == key
    assert mapped.permanent is permanent


def test_unknown_errors_are_left_for_the_generic_detail() -> None:
    assert mapped_os_error(OSError(errno.EIO, "io")) is None
    assert mapped_os_error(ValueError("not an os error")) is None


def test_close_quietly_ignores_teardown_errors() -> None:
    close_quietly(None)

    class Angry:
        def close(self) -> None:
            raise OSError("already closed")

    close_quietly(cast("socket.socket", Angry()))


def test_reuse_port_without_os_support_names_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(socket, "SO_REUSEPORT", raising=False)
    fake = Recorder()
    with pytest.raises(NetworkError) as found:
        apply_address_reuse(
            as_sock(fake),
            reuse_address=False,
            reuse_port=True,
            platform="linux",
        )
    assert found.value.message_key == "network.capability.platform_unsupported"
    assert found.value.permanent


def test_reuse_with_both_flags_off_touches_nothing() -> None:
    fake = Recorder()
    apply_address_reuse(as_sock(fake), reuse_address=False, reuse_port=False, platform="win32")
    assert fake.options == []


def test_posix_keepalive_uses_the_kept_fallback_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(socket, "TCP_KEEPIDLE", raising=False)
    monkeypatch.setattr(socket, "TCP_KEEPALIVE", 0x10, raising=False)
    monkeypatch.setattr(socket, "TCP_KEEPINTVL", 0x11, raising=False)
    monkeypatch.setattr(socket, "TCP_KEEPCNT", 0x12, raising=False)
    fake = Recorder()
    settings = TcpSettings(keepalive=True, keepalive_idle_s=7, keepalive_interval_s=3)
    apply_tcp_connection_options(as_sock(fake), settings, "darwin")
    assert (socket.IPPROTO_TCP, 0x10, 7) in fake.options
    assert (socket.IPPROTO_TCP, 0x11, 3) in fake.options
    assert (socket.IPPROTO_TCP, 0x12, 3) in fake.options


def test_posix_keepalive_without_options_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TCP_KEEPIDLE", "TCP_KEEPALIVE", "TCP_KEEPINTVL", "TCP_KEEPCNT"):
        monkeypatch.delattr(socket, name, raising=False)
    fake = Recorder()
    with pytest.raises(NetworkError) as found:
        apply_tcp_connection_options(as_sock(fake), TcpSettings(keepalive=True), "linux")
    assert found.value.message_key == "network.capability.platform_unsupported"


def test_windows_keepalive_needs_the_ioctl(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = NoIoctl()
    with pytest.raises(NetworkError) as found:
        apply_tcp_connection_options(as_sock(fake), TcpSettings(keepalive=True), "win32")
    assert found.value.message_key == "network.capability.platform_unsupported"
    monkeypatch.delattr(socket, "SIO_KEEPALIVE_VALS", raising=False)
    with pytest.raises(NetworkError) as found:
        apply_tcp_connection_options(as_sock(Recorder()), TcpSettings(keepalive=True), "win32")
    assert found.value.message_key == "network.capability.platform_unsupported"


def test_linger_uses_the_platform_packing() -> None:
    fake = Recorder()
    settings = TcpSettings(linger=True, linger_s=2, nodelay=True)
    apply_tcp_connection_options(as_sock(fake), settings, "linux")
    assert (socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 2)) in fake.options


def test_any_address_per_family() -> None:
    assert any_address(socket.AF_INET) == "0.0.0.0"
    assert any_address(socket.AF_INET6) == "::"


def test_buffers_skip_zero_values() -> None:
    fake = Recorder()
    apply_buffers(as_sock(fake), recv_buffer=0, send_buffer=0)
    assert fake.options == []
