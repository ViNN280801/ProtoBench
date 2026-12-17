"""Saved manual devices, endpoint history and stable local-interface identities."""

from __future__ import annotations

import pytest

from protobench.application.devices.aliases import DEVICE_KEYS
from protobench.application.devices.endpoints import (
    DeviceHistory,
    merge_history,
    merge_interface_identities,
)
from protobench.application.settings.facade import Settings
from protobench.application.settings.keys import SettingsRegistry
from protobench.application.settings.memory_store import MemorySettingsStore
from protobench.domain.devices import (
    ChannelKind,
    DeviceInfo,
    DeviceKey,
    Prop,
    ScanResult,
    endpoint_key,
    network_keys,
)

pytestmark = pytest.mark.unit


def settings() -> Settings:
    return Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS))


def test_history_is_canonical_per_kind_and_survives_a_reload() -> None:
    facade = settings()
    history = DeviceHistory(facade)
    first = endpoint_key("Example.ORG", 502)
    second = endpoint_key("::1", 80)
    history.add(ChannelKind.TCP_CLIENT, first)
    history.add(ChannelKind.UDP, endpoint_key("192.0.2.8", 23))
    history.add(ChannelKind.TCP_CLIENT, second)
    history.add(ChannelKind.TCP_CLIENT, first)

    assert history.keys(ChannelKind.TCP_CLIENT) == (first, second)
    assert history.keys(ChannelKind.UDP) == (endpoint_key("192.0.2.8", 23),)
    assert DeviceHistory(facade).keys(ChannelKind.TCP_CLIENT) == (first, second)


def test_history_merge_adds_manual_paths_and_formats_ipv6_endpoints() -> None:
    existing = DeviceInfo(
        ChannelKind.TCP_CLIENT,
        (endpoint_key("192.0.2.7", 502),),
        "192.0.2.7:502",
        "192.0.2.7:502",
        properties=(Prop("identity", "list_source", "alias", "protobench", True),),
    )
    result = merge_history(
        ScanResult(ChannelKind.TCP_CLIENT, (existing,)),
        (existing.keys[0], endpoint_key("::1", 80)),
    )

    assert [device.system_name for device in result.devices] == [
        "192.0.2.7:502",
        "[::1]:80",
    ]
    assert result.devices[1].prop("list_source") == "history"

    serial = merge_history(
        ScanResult(ChannelKind.SERIAL),
        (DeviceKey("path", "socket://192.0.2.9:4001"),),
    )
    assert serial.devices[0].open_target == "socket://192.0.2.9:4001"
    assert serial.devices[0].prop("list_source") == "history"


def test_local_addresses_merge_into_interfaces_with_mac_identity() -> None:
    def address(name: str, system: str, fam: str) -> DeviceInfo:
        return DeviceInfo(
            ChannelKind.TCP_SERVER,
            (endpoint_key(system, None),),
            system,
            system,
            description=name,
            properties=(
                Prop("identity", "if_name", name, "psutil"),
                Prop("addresses", fam, system, "psutil"),
            ),
        )

    wildcard = DeviceInfo(
        ChannelKind.TCP_SERVER,
        (endpoint_key("0.0.0.0", None),),
        "0.0.0.0",
        "0.0.0.0",
        properties=(Prop("identity", "if_name", "any", "psutil", True),),
    )
    ethernet = DeviceInfo(
        ChannelKind.ETHERNET,
        network_keys("10:ff:e0:f4:63:be", "eth0"),
        "eth0",
        "eth0",
        properties=(Prop("identity", "mac", "10:ff:e0:f4:63:be", "psutil"),),
    )

    merged = merge_interface_identities(
        ScanResult(
            ChannelKind.TCP_SERVER,
            (
                wildcard,
                address("eth0", "192.0.2.15", "ipv4"),
                address("eth0", "fe80::1", "ipv6"),
            ),
        ),
        ScanResult(ChannelKind.ETHERNET, (ethernet,)),
    )

    assert [device.system_name for device in merged.devices] == ["0.0.0.0", "eth0"]
    local = merged.devices[1]
    assert local.keys == ethernet.keys
    assert local.open_target == "192.0.2.15"
    assert local.prop("mac") == "10:ff:e0:f4:63:be"
    assert local.prop("ipv4") == "192.0.2.15" and local.prop("ipv6") == "fe80::1"

    fallback = merge_interface_identities(
        ScanResult(ChannelKind.TCP_SERVER, (address("eth0", "192.0.2.15", "ipv4"),)),
        None,
    )
    assert fallback.devices[0].keys == (DeviceKey("os_id", "eth0"),)
