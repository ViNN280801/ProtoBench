"""Ethernet channel snapshots and wire records. No live drivers."""

from dataclasses import replace

import pytest
from support import MemoryStore

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.application.settings.facade import Settings
from protobench.application.settings.keys import SettingsRegistry
from protobench.application.transport.ethernet_settings import EthernetSettingsFacade, ETHERNET_KEYS
from protobench.domain.devices import ChannelKind, DeviceKey
from protobench.domain.ethernet import EthernetSettings, decode_frame, encode_frame
from protobench.infrastructure.connection_json import encode_profile, decode_profile

PEER = "02:00:00:00:00:01"
LOCAL = "00:10:20:30:40:50"
VALUE = EthernetSettings(
    destination=PEER,
    source=LOCAL,
    ether_type=0x0800,
    vlan=True,
    vlan_id=4094,
    priority=7,
    filter_type=False,
    receive_source=PEER,
    promiscuous=True,
    padding=False,
    bpf="ether proto 0x8100",
)


def test_profile_and_facade() -> None:
    draft = ChannelDraft(VALUE, device=DeviceKey("mac", LOCAL))
    profile = ConnectionProfile("Bench", draft)
    assert draft.kind is ChannelKind.ETHERNET
    assert decode_profile(encode_profile(profile, "1.0.0.0")) == (profile, False)
    assert replace(draft, device=None).error()
    with pytest.raises(ValueError):
        replace(draft, device=DeviceKey("endpoint", "foo")).check_identity()
    with pytest.raises(ValueError):
        replace(draft, device=DeviceKey("mac", PEER)).check_identity()
    registry = SettingsRegistry(ETHERNET_KEYS)
    store = MemoryStore()
    EthernetSettingsFacade(Settings(store, registry)).save(VALUE)
    assert EthernetSettingsFacade(Settings(store, registry)).load() == VALUE
    bad = MemoryStore({key.name: "broken" for key in ETHERNET_KEYS})
    assert EthernetSettingsFacade(Settings(bad, registry)).load() == EthernetSettings()


def test_tagged_wire() -> None:
    frame = encode_frame(VALUE, PEER, b"data")
    assert frame == bytes.fromhex("020000000001 001020304050 8100 effe 0800") + b"data"
    response = frame[6:12] + frame[:6] + frame[12:]
    assert decode_frame(VALUE, response) == b"data"
    assert decode_frame(VALUE, frame) is None
    assert decode_frame(replace(VALUE, vlan_id=1), response) is None
    assert decode_frame(replace(VALUE, ether_type=0, filter_type=True), response) is None


def test_default_wire() -> None:
    value = EthernetSettings(destination=PEER)
    tx = encode_frame(value, LOCAL, b"")
    assert tx == bytes.fromhex("020000000001 001020304050 88b5") + bytes(46)
    reply = tx[6:12] + tx[:6] + tx[12:]
    for i in range(14):
        assert decode_frame(value, reply[:i], LOCAL) is None
    assert decode_frame(value, reply, LOCAL) == bytes(46)
    assert decode_frame(replace(value, bpf="ether proto 0x0800"), reply, LOCAL) is None
    assert EthernetSettings().error()


@pytest.mark.parametrize(
    "bpf",
    [
        "ether proto 0xfffff",
        "ether proto -1",
        "ether src 01",
        "host device",
        "ether[2] = 256",
        "ether[0] = 1 or ether[2] = 0",
        "ether[0] = 0\x00",
    ],
)
def test_bpf_rejects_invalid_terms(bpf: str) -> None:
    with pytest.raises(ValueError, match="ethernet.error.bpf"):
        EthernetSettings(bpf=bpf)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("source", 1),
        ("destination", "00:00:00:00:00:00"),
        ("receive_source", "ff:ff:ff:ff:ff:ff"),
        ("source", "01:00:00:00:00:01"),
        ("destination", ""),
        ("priority", True),
        ("ether_type", -1),
        ("vlan_id", 4095),
        ("filter_type", 1),
        ("bpf", " " * 257),
    ],
)
def test_import_rejects_invalid_values(field: str, bad: object) -> None:
    from protobench.infrastructure.connection_json import draft_tree, decode_draft

    draft = ChannelDraft(VALUE, device=DeviceKey("os_id", "test0"))
    tree = draft_tree(draft)
    from dataclasses import asdict

    tree["settings"] = {**asdict(VALUE), field: bad}
    with pytest.raises(ValueError):
        ConnectionProfile("test", decode_draft(tree))


def test_peer_limit_and_bpf() -> None:
    value = EthernetSettings(destination="FF:FF:FF:FF:FF:FF")
    assert value.error()
    value = replace(
        value,
        receive_source=PEER,
        bpf=f"ether src {PEER} and ether dst {LOCAL} and ether[12:2] = 0x88b5 and ether[0]=0",
    )
    frame = bytes.fromhex("001020304050 020000000001 88b5") + b"abc"
    assert decode_frame(value, frame, LOCAL) == b"abc"
    assert decode_frame(value, frame[:6] + bytes(6) + frame[12:], LOCAL) is None
    assert decode_frame(value, frame[:12] + bytes(2), LOCAL) is None
    assert decode_frame(replace(value, vlan=True), frame, LOCAL) is None


def test_direct_invalid_settings_and_interface() -> None:
    from typing import Any
    from protobench.domain.devices import DeviceInfo
    from protobench.domain.ethernet import interface_error

    invalid: dict[str, Any] = {"source": 2, "vlan": 0, "ether_type": 65536, "bpf": "x" * 257}
    for name, value in invalid.items():
        data: dict[str, Any] = {name: value}
        with pytest.raises(ValueError):
            EthernetSettings(**data)
    assert (
        interface_error(DeviceInfo(ChannelKind.ETHERNET, (), "", ""), "darwin")
        == "ethernet.error.interface"
    )


@pytest.mark.parametrize("width", [1, 2, 4])
def test_bpf_wire_bound(width: int) -> None:
    from protobench.domain.ethernet import MAX_FRAME

    EthernetSettings(bpf=f"ether[{MAX_FRAME - width}:{width}] = 0")
    with pytest.raises(ValueError, match="ethernet.error.bpf"):
        EthernetSettings(bpf=f"ether[{MAX_FRAME - width + 1}:{width}] = 0")


@pytest.mark.parametrize("kind", [0x8100, 0x88A8])
def test_literal_ether_type(kind: int) -> None:
    frame = bytes.fromhex("001020304050 020000000001") + kind.to_bytes(2) + b"data"
    value = EthernetSettings(destination=PEER, source=LOCAL, ether_type=kind)
    assert decode_frame(value, frame) == b"data"
    assert decode_frame(replace(value, filter_type=False, ether_type=0x88B5), frame) is None
