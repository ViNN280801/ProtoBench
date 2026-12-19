"""TCP, UDP and TLS settings: domain validation, error keys, capabilities and the facade."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import pytest
from support import MemoryStore

from protobench.application.settings.facade import Settings
from protobench.application.settings.keys import SettingsRegistry
from protobench.application.transport.network_settings import (
    NETWORK_KEYS,
    TCP_KEYS,
    UDP_KEYS,
    TcpSettingsFacade,
    UdpSettingsFacade,
)
from protobench.domain.network import (
    TcpSettings,
    TlsNegotiated,
    TlsSettings,
    UdpSettings,
    check_peer_text,
    format_peer,
    tcp_settings_error,
    tls_identity,
    tls_settings_error,
    udp_settings_error,
)
from protobench.domain.network_capabilities import (
    network_capabilities_for,
    tcp_capability_reason,
    udp_capability_reason,
)


def make_settings(values: dict[str, str] | None = None) -> tuple[Settings, MemoryStore]:
    store = MemoryStore(values)
    return Settings(store, SettingsRegistry(NETWORK_KEYS)), store


def test_defaults_cover_the_whole_product_network_model() -> None:
    settings, _store = make_settings()
    tcp = TcpSettingsFacade(settings).load()
    udp = UdpSettingsFacade(settings).load()
    assert tcp == TcpSettings()
    assert udp == UdpSettings()
    assert len(TCP_KEYS) == 30 and len(UDP_KEYS) == 15
    assert len(NETWORK_KEYS) == 45
    assert all(not key.in_profile for key in NETWORK_KEYS)
    assert tcp_settings_error(tcp) == "" and udp_settings_error(udp) == ""
    assert tcp.role == "client" and tcp.host == "127.0.0.1" and tcp.port == 5000
    assert tcp.tls == TlsSettings() and not tcp.tls.enabled
    assert tcp.send_target == "all" and tcp.max_clients == 16
    assert tcp.client_buffer_bytes == 1 << 20
    assert not tcp.auto_reconnect and not tcp.keepalive and tcp.nodelay
    assert udp.remote_host == "127.0.0.1" and udp.bind_port == 5000


def test_every_setting_round_trips_through_the_facade() -> None:
    settings, _store = make_settings()
    tcp_expected = TcpSettings(
        role="server",
        host="::1",
        port=6001,
        local_host="127.0.0.2",
        local_port=6002,
        connect_timeout_ms=1234,
        auto_reconnect=True,
        backlog=64,
        max_clients=32,
        client_buffer_bytes=65536,
        send_target="selected",
        nodelay=False,
        keepalive=True,
        keepalive_idle_s=11,
        keepalive_interval_s=12,
        keepalive_count=13,
        recv_buffer=4096,
        send_buffer=8192,
        reuse_address=True,
        linger=True,
        linger_s=7,
        tls=TlsSettings(
            enabled=True,
            verify="encrypt_only",
            ca_source="custom",
            ca_path="C:/tls/ca.pem",
            server_name="device.example",
            cert_path="C:/tls/server.pem",
            key_path="C:/tls/server.key",
            present_client_cert=True,
            client_auth="require",
        ),
    )
    TcpSettingsFacade(settings).save(tcp_expected)
    assert TcpSettingsFacade(settings).load() == tcp_expected
    for key in TCP_KEYS:
        assert settings.has(key), key.name

    udp_expected = UdpSettings(
        bind_host="::",
        bind_port=0,
        remote_host="ff02::1",
        remote_port=7001,
        reply_to_last_sender=True,
        broadcast=True,
        multicast_groups=("239.255.0.1", "239.255.0.2"),
        multicast_interface="127.0.0.1",
        multicast_ttl=4,
        multicast_loopback=False,
        reuse_address=True,
        reuse_port=True,
        recv_buffer=4096,
        send_buffer=8192,
        max_datagram=1400,
    )
    UdpSettingsFacade(settings).save(udp_expected)
    assert UdpSettingsFacade(settings).load() == udp_expected
    for key in UDP_KEYS:
        assert settings.has(key), key.name


def test_invalid_and_old_values_fall_back_per_key() -> None:
    settings, _store = make_settings(
        {
            "tcp/port": "not-a-port",
            "tcp/role": "peer",
            "tcp/connect_timeout_ms": "-5",
            "tcp/keepalive": "maybe",
            "tcp/tls/verify": "whatever",
            "udp/bind_port": "70000",
            "udp/multicast_groups": "not json",
            "udp/broadcast": "1",
            "tcp/host": "bad host",
            "tcp/local_host": "x/y",
            "tcp/tls/ca_path": "bad\u0000path",
            "tcp/tls/server_name": "bad name",
            "udp/bind_host": "bad host",
            "udp/multicast_interface": "eth0",
        }
    )
    tcp = TcpSettingsFacade(settings).load()
    udp = UdpSettingsFacade(settings).load()
    assert tcp.port == TcpSettings().port
    assert tcp.role == "client"
    assert tcp.connect_timeout_ms == TcpSettings().connect_timeout_ms
    assert tcp.keepalive is False
    assert tcp.tls.verify == "verify"
    assert tcp.host == "127.0.0.1" and tcp.local_host == ""
    assert tcp.tls.ca_path == "" and tcp.tls.server_name == ""
    assert udp.bind_port == UdpSettings().bind_port
    assert udp.multicast_groups == ()
    assert udp.broadcast is False
    assert udp.bind_host == "127.0.0.1" and udp.multicast_interface == ""


def test_network_keys_keep_the_setting_name_grammar() -> None:
    names = [key.name for key in NETWORK_KEYS]
    assert len(names) == len(set(names))
    assert all(name.split("/")[0] != "general" for name in names)
    assert "tcp/tls/enabled" in names and "udp/max_datagram" in names


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("role", "peer"),
        ("send_target", "one"),
        ("host", "bad host"),
        ("host", "bad/host"),
        ("host", "h" * 254),
        ("local_host", "a\tb"),
        ("port", 0),
        ("port", 65536),
        ("port", True),
        ("local_port", 65536),
        ("connect_timeout_ms", 99),
        ("connect_timeout_ms", 600_001),
        ("backlog", 0),
        ("backlog", 1025),
        ("max_clients", 0),
        ("max_clients", 1025),
        ("client_buffer_bytes", 1023),
        ("client_buffer_bytes", (16 << 20) + 1),
        ("keepalive_idle_s", 0),
        ("keepalive_interval_s", 0),
        ("keepalive_count", 256),
        ("recv_buffer", -1),
        ("send_buffer", (16 << 20) + 1),
        ("linger_s", 3601),
        ("nodelay", 1),
        ("keepalive", 0),
        ("reuse_address", "yes"),
        ("linger", None),
        ("auto_reconnect", 1),
        ("tls", None),
    ],
)
def test_tcp_domain_rejects_invalid_values(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        replace(TcpSettings(), **cast(Any, {field: value}))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("bind_host", "bad host"),
        ("bind_port", 65536),
        ("bind_port", -1),
        ("remote_port", 0),
        ("remote_port", 65536),
        ("multicast_groups", ["239.255.0.1"]),
        ("multicast_groups", ("192.0.2.1",)),
        ("multicast_groups", ("239.255.0.1", "239.255.0.1")),
        ("multicast_groups", ("239.255.0.1",) * 17),
        ("multicast_groups", ("not-an-address",)),
        ("multicast_groups", (239,)),
        ("multicast_interface", "eth0"),
        ("multicast_interface", "300.1.1.1"),
        ("multicast_interface", "99999999999"),
        ("multicast_interface", "i" * 254),
        ("multicast_ttl", 256),
        ("multicast_ttl", -1),
        ("recv_buffer", -1),
        ("send_buffer", (16 << 20) + 1),
        ("max_datagram", 0),
        ("max_datagram", 65508),
        ("broadcast", 1),
        ("reply_to_last_sender", "no"),
        ("multicast_loopback", None),
        ("reuse_address", 0),
        ("reuse_port", 1),
    ],
)
def test_udp_domain_rejects_invalid_values(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        replace(UdpSettings(), **cast(Any, {field: value}))


def test_hosts_accept_ipv4_ipv6_names_idn_and_zones() -> None:
    idn_host = "\u043f\u0440\u0438\u0431\u043e\u0440.\u0440\u0444"
    for host in ("127.0.0.1", "::1", "fe80::1%eth0", "device.example", idn_host, "a_b.c"):
        assert TcpSettings(host=host).host == host
    assert TcpSettings(role="server", host="").host == ""


def test_tls_validation_refuses_bad_values() -> None:
    for field, value in (
        ("verify", "none"),
        ("ca_source", "store"),
        ("client_auth", "always"),
        ("enabled", 1),
        ("present_client_cert", "no"),
        ("ca_path", "bad\x00path"),
        ("cert_path", "c" * 4097),
        ("key_path", "a\nb"),
        ("server_name", "bad name"),
    ):
        with pytest.raises(ValueError):
            replace(TlsSettings(), **cast(Any, {field: value}))


def test_tls_settings_error_follows_the_w6_contract() -> None:
    assert tls_settings_error(TlsSettings(), "client") == ""
    assert tls_settings_error(TlsSettings(), "server") == ""
    enabled = TlsSettings(enabled=True)
    assert tls_settings_error(enabled, "client") == ""
    assert tls_settings_error(enabled, "server") == "network.error.tls_cert_required"
    custom = TlsSettings(enabled=True, ca_source="custom")
    assert tls_settings_error(custom, "client") == "network.error.tls_ca_path_required"
    encrypt_only = TlsSettings(enabled=True, verify="encrypt_only", ca_source="custom")
    assert tls_settings_error(encrypt_only, "client") == ""
    client_cert = TlsSettings(enabled=True, present_client_cert=True)
    assert tls_settings_error(client_cert, "client") == "network.error.tls_client_cert_required"
    server_cert = TlsSettings(enabled=True, cert_path="server.pem")
    assert tls_settings_error(server_cert, "server") == ""
    requiring = replace(server_cert, client_auth="require", ca_source="custom")
    assert tls_settings_error(requiring, "server") == "network.error.tls_ca_path_required"
    assert tls_settings_error(replace(requiring, ca_path="ca.pem"), "server") == ""
    requesting = replace(server_cert, client_auth="request")
    assert tls_settings_error(requesting, "server") == ""


def test_tcp_and_udp_settings_error_return_reason_keys() -> None:
    assert tcp_settings_error(TcpSettings(host="")) == "network.error.host_required"
    assert tcp_settings_error(TcpSettings(role="server", host="")) == ""
    tls_broken = TcpSettings(tls=TlsSettings(enabled=True, ca_source="custom"))
    assert tcp_settings_error(tls_broken) == "network.error.tls_ca_path_required"
    assert udp_settings_error(UdpSettings(remote_host="")) == "network.error.remote_required"
    assert udp_settings_error(UdpSettings(remote_host="", reply_to_last_sender=True)) == ""


def test_tls_identity_prefers_the_server_name_override() -> None:
    assert tls_identity(TlsSettings(), "device.example") == "device.example"
    override = TlsSettings(server_name="other.example")
    assert tls_identity(override, "192.0.2.10") == "other.example"


def test_tls_negotiated_rejects_empty_or_huge_strings() -> None:
    negotiated = TlsNegotiated(version="TLSv1.3", cipher="TLS_AES_256_GCM_SHA384")
    assert negotiated.version == "TLSv1.3"
    for args in (("", "cipher"), ("TLSv1.3", ""), ("v" * 129, "cipher"), (3, "cipher")):
        with pytest.raises(ValueError):
            TlsNegotiated(*cast(Any, args))


def test_peer_format_and_validation() -> None:
    assert format_peer("127.0.0.1", 5000) == "127.0.0.1:5000"
    assert format_peer("::1", 5000) == "[::1]:5000"
    assert format_peer("fe80::1%eth0", 5000) == "[fe80::1%eth0]:5000"
    check_peer_text("127.0.0.1:5000")
    for bad in ("", "a\nb", "x" * 129):
        with pytest.raises(ValueError):
            check_peer_text(bad)


def test_capability_matrix_per_operating_system() -> None:
    linux = network_capabilities_for("linux")
    mac = network_capabilities_for("darwin")
    windows = network_capabilities_for("win32")
    unknown = network_capabilities_for("plan9")
    assert linux.keepalive_tuning.supported and linux.keepalive_count.supported
    assert linux.reuse_port.supported and linux.multicast.supported
    assert mac.reuse_port.supported and mac.keepalive_count.supported
    assert windows.keepalive_tuning.supported and not windows.keepalive_count.supported
    assert windows.keepalive_count.reason_key == "network.capability.keepalive_count_windows"
    assert not windows.reuse_port.supported
    assert windows.reuse_port.reason_key == "network.capability.reuse_port_windows"
    assert not unknown.keepalive_tuning.supported
    assert unknown.keepalive_tuning.reason_key == "network.capability.platform_unsupported"
    assert not unknown.multicast.supported


def test_capability_reasons_block_only_unsupported_non_default_choices() -> None:
    assert tcp_capability_reason(TcpSettings(), "win32") == ""
    keepalive = TcpSettings(keepalive=True)
    assert tcp_capability_reason(keepalive, "win32") == ""
    assert tcp_capability_reason(keepalive, "linux") == ""
    tuned = replace(keepalive, keepalive_count=5)
    assert tcp_capability_reason(tuned, "win32") == ("network.capability.keepalive_count_windows")
    assert tcp_capability_reason(tuned, "linux") == ""
    assert tcp_capability_reason(replace(TcpSettings(), keepalive_count=5), "win32") == ""
    assert udp_capability_reason(UdpSettings(), "win32") == ""
    assert udp_capability_reason(UdpSettings(reuse_port=True), "win32") == (
        "network.capability.reuse_port_windows"
    )
    assert udp_capability_reason(UdpSettings(reuse_port=True), "linux") == ""
    groups = UdpSettings(multicast_groups=("239.255.0.1",))
    assert udp_capability_reason(groups, "plan9") == ("network.capability.platform_unsupported")
    assert udp_capability_reason(groups, "linux") == ""
