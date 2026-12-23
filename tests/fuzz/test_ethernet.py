"""Hostile filter text, frame boundaries, profile values and interface metadata."""

from dataclasses import replace
from hypothesis import given, strategies as st

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.domain.ethernet import EthernetSettings, encode_frame, decode_frame, interface_error
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, Prop
from protobench.infrastructure.connection_json import encode_profile, decode_profile

PEER = "02:00:00:00:00:01"
LOCAL = "00:10:20:30:40:50"


@given(
    st.binary(max_size=2000),
    st.integers(0, 65535),
    st.integers(1, 4094),
    st.integers(0, 7),
    st.booleans(),
    st.booleans(),
)
def test_frame_roundtrip(
    payload: bytes, kind: int, vid: int, priority: int, vlan: bool, pad: bool
) -> None:
    draft = EthernetSettings(
        destination=PEER, ether_type=kind, vlan=vlan, vlan_id=vid, priority=priority, padding=pad
    )
    profile = ConnectionProfile("device", ChannelDraft(draft, device=DeviceKey("os_id", "test0")))
    assert decode_profile(encode_profile(profile, "1.0.0.0")) == (profile, False)
    tx = encode_frame(draft, LOCAL, payload)
    reply = tx[6:12] + tx[:6] + tx[12:]
    offset = 18 if vlan else 14
    assert len(tx) == max(60 if pad else 0, offset + len(payload))
    assert decode_frame(draft, reply, LOCAL) == tx[offset:]
    assert decode_frame(draft, tx, LOCAL) is None


@given(st.binary(max_size=5000), st.text(max_size=300))
def test_foreign_input(data: bytes, text: str) -> None:
    value = EthernetSettings(destination=PEER)
    info = DeviceInfo(
        ChannelKind.ETHERNET,
        (),
        "test",
        "test",
        properties=(Prop("identity", "mac", text, "fake"),),
    )
    interface_error(info, "linux")
    try:
        value = replace(value, bpf=text)
    except ValueError:
        pass
    payload = decode_frame(value, data, LOCAL)
    if payload is not None:
        assert data[6:12] == bytes.fromhex("020000000001") and payload == data[14:]
