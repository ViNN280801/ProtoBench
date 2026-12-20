"""Hypothesis fuzz of the network settings, the stored-text facade and the PEM reader."""

from __future__ import annotations

import json
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st
from support import MemoryStore

from protobench.application.settings.facade import Settings
from protobench.application.settings.keys import SettingsRegistry
from protobench.application.transport.network_settings import (
    NETWORK_KEYS,
    TcpSettingsFacade,
    UdpSettingsFacade,
)
from protobench.domain.network import (
    TCP_ROLES,
    TCP_SEND_TARGETS,
    TLS_CA_SOURCES,
    TLS_CLIENT_AUTH,
    TLS_VERIFY_MODES,
    NetworkError,
    TcpSettings,
    TlsSettings,
    UdpSettings,
    check_peer_text,
    format_peer,
    tcp_settings_error,
    udp_settings_error,
)
from protobench.domain.network_capabilities import tcp_capability_reason, udp_capability_reason
from protobench.infrastructure.transports.tcp.tls_files import read_pem_bytes

HOSTS = st.one_of(
    st.sampled_from(
        [
            "",
            "127.0.0.1",
            "::1",
            "fe80::1%eth0",
            "localhost",
            "device.example",
            "a" * 254,
            "bad host",
            "x/y",
            "-",
            ".",
            "..",
        ]
    ),
    st.text(max_size=120),
)
TEXTS = st.text(max_size=80)
CHOICES = st.one_of(st.sampled_from(["verify", "encrypt_only", "none", ""]), st.text(max_size=16))
INTEGERS = st.integers(-50, 70_000)
FLAGS = st.booleans()


@given(
    role=st.sampled_from([*TCP_ROLES, "peer", ""]),
    host=HOSTS,
    port=INTEGERS,
    local_port=INTEGERS,
    timeout=INTEGERS,
    backlog=INTEGERS,
    max_clients=INTEGERS,
    buffer=INTEGERS,
    keepalive_idle=INTEGERS,
    keepalive_count=INTEGERS,
    linger=INTEGERS,
    nodelay=FLAGS,
    keepalive=FLAGS,
    send_target=st.sampled_from([*TCP_SEND_TARGETS, "one", ""]),
)
def test_tcp_settings_fuzz_accepts_or_refuses_and_round_trips(
    role: str,
    host: str,
    port: int,
    local_port: int,
    timeout: int,
    backlog: int,
    max_clients: int,
    buffer: int,
    keepalive_idle: int,
    keepalive_count: int,
    linger: int,
    nodelay: bool,
    keepalive: bool,
    send_target: str,
) -> None:
    try:
        settings = TcpSettings(
            role=role,
            host=host,
            port=port,
            local_port=local_port,
            connect_timeout_ms=timeout,
            backlog=backlog,
            max_clients=max_clients,
            client_buffer_bytes=buffer,
            keepalive_idle_s=keepalive_idle,
            keepalive_count=keepalive_count,
            linger_s=linger,
            nodelay=nodelay,
            keepalive=keepalive,
            send_target=send_target,
        )
    except ValueError:
        return
    assert isinstance(tcp_settings_error(settings), str)
    assert isinstance(tcp_capability_reason(settings, "win32"), str)
    store = MemoryStore()
    facade = TcpSettingsFacade(Settings(store, SettingsRegistry(NETWORK_KEYS)))
    facade.save(settings)
    assert facade.load() == settings


@example(
    bind_host="127.0.0.1",
    bind_port=0,
    remote_host="\x1b",
    remote_port=1,
    reply=False,
    broadcast=False,
    groups=(),
    interface="",
    ttl=1,
    max_datagram=64,
)
@given(
    bind_host=HOSTS,
    bind_port=INTEGERS,
    remote_host=HOSTS,
    remote_port=INTEGERS,
    reply=FLAGS,
    broadcast=FLAGS,
    groups=st.lists(
        st.sampled_from(["239.255.0.1", "ff02::1", "192.0.2.1", "bad", "", "224.0.0.1"]),
        max_size=4,
    ),
    interface=st.one_of(st.sampled_from(["", "127.0.0.1", "3", "eth0"]), st.text(max_size=20)),
    ttl=INTEGERS,
    max_datagram=INTEGERS,
)
def test_udp_settings_fuzz_accepts_or_refuses_and_round_trips(
    bind_host: str,
    bind_port: int,
    remote_host: str,
    remote_port: int,
    reply: bool,
    broadcast: bool,
    groups: list[str],
    interface: str,
    ttl: int,
    max_datagram: int,
) -> None:
    try:
        settings = UdpSettings(
            bind_host=bind_host,
            bind_port=bind_port,
            remote_host=remote_host,
            remote_port=remote_port,
            reply_to_last_sender=reply,
            broadcast=broadcast,
            multicast_groups=tuple(groups),
            multicast_interface=interface,
            multicast_ttl=ttl,
            max_datagram=max_datagram,
        )
    except ValueError:
        return
    assert isinstance(udp_settings_error(settings), str)
    assert isinstance(udp_capability_reason(settings, "linux"), str)
    store = MemoryStore()
    facade = UdpSettingsFacade(Settings(store, SettingsRegistry(NETWORK_KEYS)))
    facade.save(settings)
    assert facade.load() == settings


@given(
    verify=CHOICES,
    ca_source=CHOICES,
    client_auth=CHOICES,
    ca_path=st.one_of(st.sampled_from(["", "ca.pem", "a" * 4097, "bad\x00path"]), TEXTS),
    server_name=HOSTS,
    enabled=FLAGS,
    present=FLAGS,
)
def test_tls_settings_fuzz_never_raises_outside_value_error(
    verify: str,
    ca_source: str,
    client_auth: str,
    ca_path: str,
    server_name: str,
    enabled: bool,
    present: bool,
) -> None:
    try:
        tls = TlsSettings(
            enabled=enabled,
            verify=verify,
            ca_source=ca_source,
            client_auth=client_auth,
            ca_path=ca_path,
            server_name=server_name,
            present_client_cert=present,
        )
    except ValueError:
        return
    assert tls.verify in TLS_VERIFY_MODES
    assert tls.ca_source in TLS_CA_SOURCES
    assert tls.client_auth in TLS_CLIENT_AUTH


@given(
    values=st.dictionaries(
        st.sampled_from([key.name for key in NETWORK_KEYS]),
        st.text(max_size=100),
        max_size=8,
    )
)
def test_stored_hostile_texts_fall_back_to_valid_settings(values: dict[str, str]) -> None:
    settings = Settings(MemoryStore(dict(values)), SettingsRegistry(NETWORK_KEYS))
    tcp = TcpSettingsFacade(settings).load()
    udp = UdpSettingsFacade(settings).load()
    assert tcp.role in TCP_ROLES
    assert udp.bind_port >= 0
    assert isinstance(tcp_settings_error(tcp), str)


@given(data=st.binary(max_size=600))
def test_pem_reader_accepts_or_refuses_with_a_network_error(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "blob.pem"
    path.write_bytes(data)
    try:
        result = read_pem_bytes(str(path), limit=256)
    except NetworkError as exc:
        assert exc.message_key.startswith("network.error.")
        assert exc.permanent
    else:
        assert result == data[:256]


@given(address=st.ip_addresses(), port=st.integers(0, 65535))
def test_formatted_peer_always_passes_peer_validation(address: object, port: int) -> None:
    text = format_peer(str(address), port)
    check_peer_text(text)


@given(text=st.text(max_size=200))
def test_peer_validation_accepts_or_refuses_any_text(text: str) -> None:
    try:
        check_peer_text(text)
    except ValueError:
        assert not text or len(text) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in text)


@given(groups=st.lists(st.one_of(st.text(max_size=65), st.ip_addresses().map(str)), max_size=12))
@example(groups=["127.0.0.1"])
@example(groups=["239.0.0.1", "239.0.0.1"])
def test_saved_multicast_list_never_invalidates_other_udp_settings(groups: list[str]) -> None:
    store = MemoryStore({"udp/multicast_groups": json.dumps(groups), "udp/bind_port": "5001"})
    actual = UdpSettingsFacade(Settings(store, SettingsRegistry(NETWORK_KEYS))).load()
    try:
        expected = UdpSettings(multicast_groups=tuple(groups), bind_port=5001)
    except ValueError:
        expected = UdpSettings(bind_port=5001)
    assert actual == expected
