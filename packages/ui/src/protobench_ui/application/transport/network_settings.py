"""Persistence of every TCP, UDP and TLS setting through the application's settings facade."""

from __future__ import annotations

from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.keys import (
    AnyKey,
    BoolCodec,
    ChoiceCodec,
    IntCodec,
    SettingKey,
    StrCodec,
    StrListCodec,
)
from protobench_transports.network import (
    DEFAULT_BACKLOG,
    DEFAULT_CLIENT_BUFFER,
    DEFAULT_CONNECT_TIMEOUT_MS,
    DEFAULT_KEEPALIVE_COUNT,
    DEFAULT_KEEPALIVE_IDLE_S,
    DEFAULT_KEEPALIVE_INTERVAL_S,
    DEFAULT_MAX_CLIENTS,
    DEFAULT_MAX_DATAGRAM,
    DEFAULT_MULTICAST_TTL,
    DEFAULT_TCP_PORT,
    MAX_BACKLOG,
    MAX_BUFFER,
    MAX_CLIENTS,
    MAX_DATAGRAM,
    MAX_HOST_LENGTH,
    MAX_KEEPALIVE_COUNT,
    MAX_KEEPALIVE_S,
    MAX_LINGER_S,
    MAX_MULTICAST_GROUPS,
    MAX_MULTICAST_TTL,
    MAX_PATH_LENGTH,
    MAX_PORT,
    MAX_TIMEOUT_MS,
    TCP_ROLES,
    TCP_SEND_TARGETS,
    TLS_CA_SOURCES,
    TLS_CLIENT_AUTH as TLS_CLIENT_AUTH_CHOICES,
    TLS_VERIFY_MODES,
    TcpSettings,
    TlsSettings,
    UdpSettings,
    check_host,
    check_multicast_interface,
    check_multicast_groups,
    check_path,
)


def _int(name: str, default: int, minimum: int, maximum: int) -> SettingKey[int]:
    return SettingKey(name, default, IntCodec(minimum, maximum), in_profile=False)


def _bool(name: str, default: bool) -> SettingKey[bool]:
    return SettingKey(name, default, BoolCodec(), in_profile=False)


def _choice(name: str, default: str, choices: tuple[str, ...]) -> SettingKey[str]:
    return SettingKey(name, default, ChoiceCodec(choices), in_profile=False)


def _host(name: str, default: str) -> SettingKey[str]:
    """A host setting that falls back to its default when the stored text is not a host."""

    def valid(value: str) -> bool:
        try:
            check_host(value, allow_empty=True)
        except ValueError:
            return False
        return True

    return SettingKey(name, default, StrCodec(MAX_HOST_LENGTH), validator=valid, in_profile=False)


def _path(name: str, default: str) -> SettingKey[str]:
    """A file-path setting that falls back to its default when the stored text is not a path."""

    def valid(value: str) -> bool:
        try:
            check_path(value, allow_empty=True)
        except ValueError:
            return False
        return True

    return SettingKey(name, default, StrCodec(MAX_PATH_LENGTH), validator=valid, in_profile=False)


def _multicast_interface(name: str, default: str) -> SettingKey[str]:
    def valid(value: str) -> bool:
        try:
            check_multicast_interface(value)
        except ValueError:
            return False
        return True

    return SettingKey(name, default, StrCodec(MAX_HOST_LENGTH), validator=valid, in_profile=False)


def _valid_multicast_groups(value: tuple[str, ...]) -> bool:
    try:
        check_multicast_groups(value)
    except ValueError:
        return False
    return True


TCP_ROLE = _choice("tcp/role", "client", TCP_ROLES)
TCP_HOST = _host("tcp/host", "127.0.0.1")
TCP_PORT = _int("tcp/port", DEFAULT_TCP_PORT, 1, MAX_PORT)
TCP_LOCAL_HOST = _host("tcp/local_host", "")
TCP_LOCAL_PORT = _int("tcp/local_port", 0, 0, MAX_PORT)
TCP_CONNECT_TIMEOUT = _int(
    "tcp/connect_timeout_ms", DEFAULT_CONNECT_TIMEOUT_MS, 100, MAX_TIMEOUT_MS
)
TCP_AUTO_RECONNECT = _bool("tcp/auto_reconnect", False)
TCP_BACKLOG = _int("tcp/backlog", DEFAULT_BACKLOG, 1, MAX_BACKLOG)
TCP_MAX_CLIENTS = _int("tcp/max_clients", DEFAULT_MAX_CLIENTS, 1, MAX_CLIENTS)
TCP_CLIENT_BUFFER = _int("tcp/client_buffer_bytes", DEFAULT_CLIENT_BUFFER, 1024, MAX_BUFFER)
TCP_SEND_TARGET = _choice("tcp/send_target", "all", TCP_SEND_TARGETS)
TCP_NODELAY = _bool("tcp/nodelay", True)
TCP_KEEPALIVE = _bool("tcp/keepalive", False)
TCP_KEEPALIVE_IDLE = _int("tcp/keepalive_idle_s", DEFAULT_KEEPALIVE_IDLE_S, 1, MAX_KEEPALIVE_S)
TCP_KEEPALIVE_INTERVAL = _int(
    "tcp/keepalive_interval_s", DEFAULT_KEEPALIVE_INTERVAL_S, 1, MAX_KEEPALIVE_S
)
TCP_KEEPALIVE_COUNT = _int("tcp/keepalive_count", DEFAULT_KEEPALIVE_COUNT, 1, MAX_KEEPALIVE_COUNT)
TCP_RECV_BUFFER = _int("tcp/recv_buffer", 0, 0, MAX_BUFFER)
TCP_SEND_BUFFER = _int("tcp/send_buffer", 0, 0, MAX_BUFFER)
TCP_REUSE_ADDRESS = _bool("tcp/reuse_address", False)
TCP_LINGER = _bool("tcp/linger", False)
TCP_LINGER_S = _int("tcp/linger_s", 0, 0, MAX_LINGER_S)

TLS_ENABLED = _bool("tcp/tls/enabled", False)
TLS_VERIFY = _choice("tcp/tls/verify", "verify", TLS_VERIFY_MODES)
TLS_CA_SOURCE = _choice("tcp/tls/ca_source", "system", TLS_CA_SOURCES)
TLS_CA_PATH = _path("tcp/tls/ca_path", "")
TLS_SERVER_NAME = _host("tcp/tls/server_name", "")
TLS_CERT_PATH = _path("tcp/tls/cert_path", "")
TLS_KEY_PATH = _path("tcp/tls/key_path", "")
TLS_PRESENT_CLIENT_CERT = _bool("tcp/tls/present_client_cert", False)
TLS_CLIENT_AUTH = _choice("tcp/tls/client_auth", "none", TLS_CLIENT_AUTH_CHOICES)

UDP_BIND_HOST = _host("udp/bind_host", "127.0.0.1")
UDP_BIND_PORT = _int("udp/bind_port", DEFAULT_TCP_PORT, 0, MAX_PORT)
UDP_REMOTE_HOST = _host("udp/remote_host", "127.0.0.1")
UDP_REMOTE_PORT = _int("udp/remote_port", DEFAULT_TCP_PORT, 1, MAX_PORT)
UDP_REPLY_TO_LAST = _bool("udp/reply_to_last_sender", False)
UDP_BROADCAST = _bool("udp/broadcast", False)
UDP_MULTICAST_GROUPS = SettingKey(
    "udp/multicast_groups",
    (),
    StrListCodec(max_items=MAX_MULTICAST_GROUPS, max_item_length=64),
    validator=_valid_multicast_groups,
    in_profile=False,
)
UDP_MULTICAST_INTERFACE = _multicast_interface("udp/multicast_interface", "")
UDP_MULTICAST_TTL = _int("udp/multicast_ttl", DEFAULT_MULTICAST_TTL, 0, MAX_MULTICAST_TTL)
UDP_MULTICAST_LOOPBACK = _bool("udp/multicast_loopback", True)
UDP_REUSE_ADDRESS = _bool("udp/reuse_address", False)
UDP_REUSE_PORT = _bool("udp/reuse_port", False)
UDP_RECV_BUFFER = _int("udp/recv_buffer", 0, 0, MAX_BUFFER)
UDP_SEND_BUFFER = _int("udp/send_buffer", 0, 0, MAX_BUFFER)
UDP_MAX_DATAGRAM = _int("udp/max_datagram", DEFAULT_MAX_DATAGRAM, 1, MAX_DATAGRAM)

TCP_KEYS: tuple[AnyKey, ...] = (
    TCP_ROLE,
    TCP_HOST,
    TCP_PORT,
    TCP_LOCAL_HOST,
    TCP_LOCAL_PORT,
    TCP_CONNECT_TIMEOUT,
    TCP_AUTO_RECONNECT,
    TCP_BACKLOG,
    TCP_MAX_CLIENTS,
    TCP_CLIENT_BUFFER,
    TCP_SEND_TARGET,
    TCP_NODELAY,
    TCP_KEEPALIVE,
    TCP_KEEPALIVE_IDLE,
    TCP_KEEPALIVE_INTERVAL,
    TCP_KEEPALIVE_COUNT,
    TCP_RECV_BUFFER,
    TCP_SEND_BUFFER,
    TCP_REUSE_ADDRESS,
    TCP_LINGER,
    TCP_LINGER_S,
    TLS_ENABLED,
    TLS_VERIFY,
    TLS_CA_SOURCE,
    TLS_CA_PATH,
    TLS_SERVER_NAME,
    TLS_CERT_PATH,
    TLS_KEY_PATH,
    TLS_PRESENT_CLIENT_CERT,
    TLS_CLIENT_AUTH,
)

UDP_KEYS: tuple[AnyKey, ...] = (
    UDP_BIND_HOST,
    UDP_BIND_PORT,
    UDP_REMOTE_HOST,
    UDP_REMOTE_PORT,
    UDP_REPLY_TO_LAST,
    UDP_BROADCAST,
    UDP_MULTICAST_GROUPS,
    UDP_MULTICAST_INTERFACE,
    UDP_MULTICAST_TTL,
    UDP_MULTICAST_LOOPBACK,
    UDP_REUSE_ADDRESS,
    UDP_REUSE_PORT,
    UDP_RECV_BUFFER,
    UDP_SEND_BUFFER,
    UDP_MAX_DATAGRAM,
)

NETWORK_KEYS: tuple[AnyKey, ...] = (*TCP_KEYS, *UDP_KEYS)


class TcpSettingsFacade:
    """Typed mapping between :class:`TcpSettings` (with its TLS part) and the facade keys."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def load(self) -> TcpSettings:
        get = self._settings.get
        return TcpSettings(
            role=get(TCP_ROLE),
            host=get(TCP_HOST),
            port=get(TCP_PORT),
            local_host=get(TCP_LOCAL_HOST),
            local_port=get(TCP_LOCAL_PORT),
            connect_timeout_ms=get(TCP_CONNECT_TIMEOUT),
            auto_reconnect=get(TCP_AUTO_RECONNECT),
            backlog=get(TCP_BACKLOG),
            max_clients=get(TCP_MAX_CLIENTS),
            client_buffer_bytes=get(TCP_CLIENT_BUFFER),
            send_target=get(TCP_SEND_TARGET),
            nodelay=get(TCP_NODELAY),
            keepalive=get(TCP_KEEPALIVE),
            keepalive_idle_s=get(TCP_KEEPALIVE_IDLE),
            keepalive_interval_s=get(TCP_KEEPALIVE_INTERVAL),
            keepalive_count=get(TCP_KEEPALIVE_COUNT),
            recv_buffer=get(TCP_RECV_BUFFER),
            send_buffer=get(TCP_SEND_BUFFER),
            reuse_address=get(TCP_REUSE_ADDRESS),
            linger=get(TCP_LINGER),
            linger_s=get(TCP_LINGER_S),
            tls=TlsSettings(
                enabled=get(TLS_ENABLED),
                verify=get(TLS_VERIFY),
                ca_source=get(TLS_CA_SOURCE),
                ca_path=get(TLS_CA_PATH),
                server_name=get(TLS_SERVER_NAME),
                cert_path=get(TLS_CERT_PATH),
                key_path=get(TLS_KEY_PATH),
                present_client_cert=get(TLS_PRESENT_CLIENT_CERT),
                client_auth=get(TLS_CLIENT_AUTH),
            ),
        )

    def save(self, value: TcpSettings) -> None:
        set_ = self._settings.set
        set_(TCP_ROLE, value.role)
        set_(TCP_HOST, value.host)
        set_(TCP_PORT, value.port)
        set_(TCP_LOCAL_HOST, value.local_host)
        set_(TCP_LOCAL_PORT, value.local_port)
        set_(TCP_CONNECT_TIMEOUT, value.connect_timeout_ms)
        set_(TCP_AUTO_RECONNECT, value.auto_reconnect)
        set_(TCP_BACKLOG, value.backlog)
        set_(TCP_MAX_CLIENTS, value.max_clients)
        set_(TCP_CLIENT_BUFFER, value.client_buffer_bytes)
        set_(TCP_SEND_TARGET, value.send_target)
        set_(TCP_NODELAY, value.nodelay)
        set_(TCP_KEEPALIVE, value.keepalive)
        set_(TCP_KEEPALIVE_IDLE, value.keepalive_idle_s)
        set_(TCP_KEEPALIVE_INTERVAL, value.keepalive_interval_s)
        set_(TCP_KEEPALIVE_COUNT, value.keepalive_count)
        set_(TCP_RECV_BUFFER, value.recv_buffer)
        set_(TCP_SEND_BUFFER, value.send_buffer)
        set_(TCP_REUSE_ADDRESS, value.reuse_address)
        set_(TCP_LINGER, value.linger)
        set_(TCP_LINGER_S, value.linger_s)
        tls = value.tls
        set_(TLS_ENABLED, tls.enabled)
        set_(TLS_VERIFY, tls.verify)
        set_(TLS_CA_SOURCE, tls.ca_source)
        set_(TLS_CA_PATH, tls.ca_path)
        set_(TLS_SERVER_NAME, tls.server_name)
        set_(TLS_CERT_PATH, tls.cert_path)
        set_(TLS_KEY_PATH, tls.key_path)
        set_(TLS_PRESENT_CLIENT_CERT, tls.present_client_cert)
        set_(TLS_CLIENT_AUTH, tls.client_auth)


class UdpSettingsFacade:
    """Typed mapping between :class:`UdpSettings` and the facade keys."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def load(self) -> UdpSettings:
        get = self._settings.get
        return UdpSettings(
            bind_host=get(UDP_BIND_HOST),
            bind_port=get(UDP_BIND_PORT),
            remote_host=get(UDP_REMOTE_HOST),
            remote_port=get(UDP_REMOTE_PORT),
            reply_to_last_sender=get(UDP_REPLY_TO_LAST),
            broadcast=get(UDP_BROADCAST),
            multicast_groups=get(UDP_MULTICAST_GROUPS),
            multicast_interface=get(UDP_MULTICAST_INTERFACE),
            multicast_ttl=get(UDP_MULTICAST_TTL),
            multicast_loopback=get(UDP_MULTICAST_LOOPBACK),
            reuse_address=get(UDP_REUSE_ADDRESS),
            reuse_port=get(UDP_REUSE_PORT),
            recv_buffer=get(UDP_RECV_BUFFER),
            send_buffer=get(UDP_SEND_BUFFER),
            max_datagram=get(UDP_MAX_DATAGRAM),
        )

    def save(self, value: UdpSettings) -> None:
        set_ = self._settings.set
        set_(UDP_BIND_HOST, value.bind_host)
        set_(UDP_BIND_PORT, value.bind_port)
        set_(UDP_REMOTE_HOST, value.remote_host)
        set_(UDP_REMOTE_PORT, value.remote_port)
        set_(UDP_REPLY_TO_LAST, value.reply_to_last_sender)
        set_(UDP_BROADCAST, value.broadcast)
        set_(UDP_MULTICAST_GROUPS, value.multicast_groups)
        set_(UDP_MULTICAST_INTERFACE, value.multicast_interface)
        set_(UDP_MULTICAST_TTL, value.multicast_ttl)
        set_(UDP_MULTICAST_LOOPBACK, value.multicast_loopback)
        set_(UDP_REUSE_ADDRESS, value.reuse_address)
        set_(UDP_REUSE_PORT, value.reuse_port)
        set_(UDP_RECV_BUFFER, value.recv_buffer)
        set_(UDP_SEND_BUFFER, value.send_buffer)
        set_(UDP_MAX_DATAGRAM, value.max_datagram)
