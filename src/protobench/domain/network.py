"""TCP, UDP and TLS channel settings from product sections 3.2 and 3.3 and the W6 answers.

Every value object is Qt-free and frozen. ``__post_init__`` refuses malformed values, while
the ``*_error`` functions return the translation key of a combination that cannot be used
yet (for example an empty client host), so a form can show the reason beside its field.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

TCP_ROLES = ("client", "server")
TCP_SEND_TARGETS = ("all", "selected")
TLS_VERIFY_MODES = ("verify", "encrypt_only")
TLS_CA_SOURCES = ("system", "custom")
TLS_CLIENT_AUTH = ("none", "request", "require")

DEFAULT_TCP_PORT = 5000
DEFAULT_CONNECT_TIMEOUT_MS = 5000
DEFAULT_BACKLOG = 16
DEFAULT_MAX_CLIENTS = 16
DEFAULT_CLIENT_BUFFER = 1 << 20
DEFAULT_KEEPALIVE_IDLE_S = 60
DEFAULT_KEEPALIVE_INTERVAL_S = 10
DEFAULT_KEEPALIVE_COUNT = 3
DEFAULT_MULTICAST_TTL = 1
DEFAULT_MAX_DATAGRAM = 65507
MIN_PORT = 1
MAX_PORT = 65535
MAX_HOST_LENGTH = 253
MAX_PATH_LENGTH = 4096
MAX_TIMEOUT_MS = 600_000
MAX_BACKLOG = 1024
MAX_CLIENTS = 1024
MAX_BUFFER = 16 * 1024 * 1024
MAX_DATAGRAM = 65507
MAX_MULTICAST_GROUPS = 16
MAX_MULTICAST_TTL = 255
MAX_KEEPALIVE_S = 86400
MAX_KEEPALIVE_COUNT = 255
MAX_LINGER_S = 3600
MAX_PEER_LENGTH = 128

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_HOST_FORBIDDEN = re.compile(r"[\s/\\@?#\[\]{}|<>\"']")
_DIGITS = re.compile(r"[0-9]{1,10}")
_BOM = "\ufeff"


class NetworkError(ValueError):
    """A refused network configuration or a mapped failure with a translation key.

    ``permanent`` tells the worker that reconnecting cannot help until settings change
    (local configuration, credentials, certificate verification).
    """

    def __init__(self, message_key: str, *, permanent: bool = False) -> None:
        super().__init__(message_key)
        self.message_key = message_key
        self.permanent = permanent


class RequestError(NetworkError):
    """A single send was refused. The transport remains usable."""


def check_host(value: str, *, allow_empty: bool) -> None:
    """Refuse a host name or IP literal with control characters, spaces or URL separators."""
    if not isinstance(value, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("host must be a string")
    if len(value) > MAX_HOST_LENGTH:
        raise ValueError("host is too long")
    if not value:
        if not allow_empty:
            raise ValueError("host is required")
        return
    if (
        _HOST_FORBIDDEN.search(value)
        or _CONTROL.search(value)
        or _BOM in value
        or value.startswith("@")
        or not value.strip(".")
    ):
        raise ValueError("invalid host")


def check_path(value: str, *, allow_empty: bool) -> None:
    """Refuse a certificate or key path with control characters or an excessive length."""
    if not isinstance(value, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("path must be a string")
    if len(value) > MAX_PATH_LENGTH:
        raise ValueError("path is too long")
    if not value:
        if not allow_empty:
            raise ValueError("path is required")
        return
    if _CONTROL.search(value) or _BOM in value or value.startswith("@"):
        raise ValueError("invalid path")


def check_peer_text(peer: str) -> None:
    """Refuse a peer identifier that is too long or holds a control character."""
    if not isinstance(peer, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("peer must be a string")
    if not peer or len(peer) > MAX_PEER_LENGTH or _CONTROL.search(peer):
        raise ValueError("invalid peer")


def format_peer(host: str, port: int) -> str:
    """The stable peer identifier of a connection: ``host:port``, IPv6 in brackets."""
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def check_multicast_groups(value: tuple[str, ...]) -> None:
    if not isinstance(value, tuple):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("multicast groups must be a tuple")
    if len(value) > MAX_MULTICAST_GROUPS:
        raise ValueError("too many multicast groups")
    seen: set[str] = set()
    for group in value:
        if not isinstance(group, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("multicast group must be a string")
        try:
            address = ipaddress.ip_address(group)
        except ValueError as exc:
            raise ValueError("invalid multicast group") from exc
        if not address.is_multicast or group in seen:
            raise ValueError("invalid multicast group")
        seen.add(group)


def check_multicast_interface(value: str) -> None:
    """Refuse a multicast interface that is neither an IPv4 address nor an interface index."""
    if not isinstance(value, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("multicast interface must be a string")
    if not value:
        return
    if len(value) > MAX_HOST_LENGTH:
        raise ValueError("multicast interface is too long")
    try:
        ipaddress.IPv4Address(value)
        return
    except ValueError:
        pass
    if _DIGITS.fullmatch(value) and int(value) <= 0xFFFFFFFF:
        return
    raise ValueError("invalid multicast interface")


def _range(value: int, minimum: int, maximum: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError(f"invalid {name}")


def _flag(value: bool, name: str) -> None:
    if not isinstance(value, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError(f"{name} must be bool")


@dataclass(frozen=True, slots=True)
class TlsSettings:
    """TLS policy for a TCP connection (W6 answers 1-9); passwords are never part of it."""

    enabled: bool = False
    verify: str = "verify"
    ca_source: str = "system"
    ca_path: str = ""
    server_name: str = ""
    cert_path: str = ""
    key_path: str = ""
    present_client_cert: bool = False
    client_auth: str = "none"

    def __post_init__(self) -> None:
        _flag(self.enabled, "TLS enabled")
        _flag(self.present_client_cert, "client certificate presentation")
        if self.verify not in TLS_VERIFY_MODES:
            raise ValueError("invalid TLS verification mode")
        if self.ca_source not in TLS_CA_SOURCES:
            raise ValueError("invalid TLS CA source")
        if self.client_auth not in TLS_CLIENT_AUTH:
            raise ValueError("invalid TLS client authorization")
        check_path(self.ca_path, allow_empty=True)
        check_path(self.cert_path, allow_empty=True)
        check_path(self.key_path, allow_empty=True)
        check_host(self.server_name, allow_empty=True)


@dataclass(frozen=True, slots=True)
class TcpSettings:
    """All TCP channel settings; ``host`` is the remote host for a client and the bind host
    for a server (empty means every local address)."""

    role: str = "client"
    host: str = "127.0.0.1"
    port: int = DEFAULT_TCP_PORT
    local_host: str = ""
    local_port: int = 0
    connect_timeout_ms: int = DEFAULT_CONNECT_TIMEOUT_MS
    auto_reconnect: bool = False
    backlog: int = DEFAULT_BACKLOG
    max_clients: int = DEFAULT_MAX_CLIENTS
    client_buffer_bytes: int = DEFAULT_CLIENT_BUFFER
    send_target: str = "all"
    nodelay: bool = True
    keepalive: bool = False
    keepalive_idle_s: int = DEFAULT_KEEPALIVE_IDLE_S
    keepalive_interval_s: int = DEFAULT_KEEPALIVE_INTERVAL_S
    keepalive_count: int = DEFAULT_KEEPALIVE_COUNT
    recv_buffer: int = 0
    send_buffer: int = 0
    reuse_address: bool = False
    linger: bool = False
    linger_s: int = 0
    tls: TlsSettings = TlsSettings()

    def __post_init__(self) -> None:
        if self.role not in TCP_ROLES:
            raise ValueError("invalid TCP role")
        if self.send_target not in TCP_SEND_TARGETS:
            raise ValueError("invalid send target")
        check_host(self.host, allow_empty=True)
        check_host(self.local_host, allow_empty=True)
        _range(self.port, MIN_PORT, MAX_PORT, "port")
        _range(self.local_port, 0, MAX_PORT, "local port")
        _range(self.connect_timeout_ms, 100, MAX_TIMEOUT_MS, "connect timeout")
        _range(self.backlog, 1, MAX_BACKLOG, "backlog")
        _range(self.max_clients, 1, MAX_CLIENTS, "maximum clients")
        _range(self.client_buffer_bytes, 1024, MAX_BUFFER, "client buffer")
        _range(self.keepalive_idle_s, 1, MAX_KEEPALIVE_S, "keepalive idle")
        _range(self.keepalive_interval_s, 1, MAX_KEEPALIVE_S, "keepalive interval")
        _range(self.keepalive_count, 1, MAX_KEEPALIVE_COUNT, "keepalive count")
        _range(self.recv_buffer, 0, MAX_BUFFER, "receive buffer")
        _range(self.send_buffer, 0, MAX_BUFFER, "send buffer")
        _range(self.linger_s, 0, MAX_LINGER_S, "linger")
        for flag, name in (
            (self.auto_reconnect, "auto reconnect"),
            (self.nodelay, "TCP_NODELAY"),
            (self.keepalive, "keep-alive"),
            (self.reuse_address, "address reuse"),
            (self.linger, "linger"),
        ):
            _flag(flag, name)
        if not isinstance(self.tls, TlsSettings):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("TLS settings must be a TlsSettings value")


@dataclass(frozen=True, slots=True)
class UdpSettings:
    """All UDP channel settings: local bind, remote target, broadcast, multicast, options."""

    bind_host: str = "127.0.0.1"
    bind_port: int = DEFAULT_TCP_PORT
    remote_host: str = "127.0.0.1"
    remote_port: int = DEFAULT_TCP_PORT
    reply_to_last_sender: bool = False
    broadcast: bool = False
    multicast_groups: tuple[str, ...] = ()
    multicast_interface: str = ""
    multicast_ttl: int = DEFAULT_MULTICAST_TTL
    multicast_loopback: bool = True
    reuse_address: bool = False
    reuse_port: bool = False
    recv_buffer: int = 0
    send_buffer: int = 0
    max_datagram: int = DEFAULT_MAX_DATAGRAM

    def __post_init__(self) -> None:
        check_host(self.bind_host, allow_empty=True)
        check_host(self.remote_host, allow_empty=True)
        _range(self.bind_port, 0, MAX_PORT, "bind port")
        _range(self.remote_port, MIN_PORT, MAX_PORT, "remote port")
        _range(self.multicast_ttl, 0, MAX_MULTICAST_TTL, "multicast TTL")
        _range(self.recv_buffer, 0, MAX_BUFFER, "receive buffer")
        _range(self.send_buffer, 0, MAX_BUFFER, "send buffer")
        _range(self.max_datagram, 1, MAX_DATAGRAM, "maximum datagram")
        check_multicast_groups(self.multicast_groups)
        check_multicast_interface(self.multicast_interface)
        for flag, name in (
            (self.reply_to_last_sender, "reply to the last sender"),
            (self.broadcast, "broadcast"),
            (self.multicast_loopback, "multicast loopback"),
            (self.reuse_address, "address reuse"),
            (self.reuse_port, "port reuse"),
        ):
            _flag(flag, name)


@dataclass(frozen=True, slots=True)
class TlsNegotiated:
    """What a finished TLS handshake negotiated, for display (W6 answer 5)."""

    version: str
    cipher: str

    def __post_init__(self) -> None:
        for value, name in ((self.version, "version"), (self.cipher, "cipher")):
            if not isinstance(value, str) or not value or len(value) > 128:  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ValueError(f"invalid TLS {name}")


def tls_identity(tls: TlsSettings, host: str) -> str:
    """The SNI and certificate identity: the override when set, otherwise the connection host."""
    return tls.server_name or host


def tls_settings_error(tls: TlsSettings, role: str) -> str:
    """The first reason a TLS configuration cannot be used, or an empty string."""
    if not tls.enabled:
        return ""
    if role == "server":
        if not tls.cert_path:
            return "network.error.tls_cert_required"
        if tls.client_auth != "none" and tls.ca_source == "custom" and not tls.ca_path:
            return "network.error.tls_ca_path_required"
        return ""
    if tls.verify == "verify" and tls.ca_source == "custom" and not tls.ca_path:
        return "network.error.tls_ca_path_required"
    if tls.present_client_cert and not tls.cert_path:
        return "network.error.tls_client_cert_required"
    return ""


def tcp_settings_error(settings: TcpSettings) -> str:
    """The first reason the TCP settings cannot connect or listen, or an empty string."""
    if settings.role == "client" and not settings.host:
        return "network.error.host_required"
    return tls_settings_error(settings.tls, settings.role)


def udp_settings_error(settings: UdpSettings) -> str:
    """The first reason the UDP settings cannot open, or an empty string."""
    if not settings.reply_to_last_sender and not settings.remote_host:
        return "network.error.remote_required"
    return ""
