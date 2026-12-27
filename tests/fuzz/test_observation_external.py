"""Malformed input must never silently cross the chosen device boundary."""

from io import BytesIO
from ipaddress import IPv4Address
from struct import pack
from threading import Event

from hypothesis import given, strategies as st

from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind
from protobench.infrastructure import observation_network as network
from protobench.infrastructure.observation_usb import decode
from protobench.infrastructure.observation_windows import addresses, command


@given(st.binary(max_size=700), st.integers(0, 255), st.booleans())
def test_usb_isolated_payload(payload: bytes, device: int, private: bool) -> None:
    pcap = pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 249)
    packet = pack("<HQIHBHHBBI", 27, 19, 0, 0, 0, 4, device, 2, 3, len(payload)) + payload
    stream = BytesIO(pcap + pack("<IIII", 1, 23, len(packet), len(packet)) + packet)
    rows: list[Record] = []
    try:
        decode(stream, 4, 2, ChannelKind.USB, rows.append, Event(), metadata_only=private)
    except (ValueError, EOFError):
        pass
    assert rows[0].event == "observation.ready"
    if device != 2:
        assert len(rows) == 1
    else:
        assert len(rows) == 2
        assert rows[1].raw == (b"" if private else payload)


@given(st.binary(max_size=1024), st.integers(0, 2**32 - 1))
def test_usb_no_unbounded_read_or_report_retention(blob: bytes, size: int) -> None:
    prefix = pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 249)
    rows: list[Record] = []
    try:
        decode(
            BytesIO(prefix + pack("<IIII", 1, 0, size, size) + blob),
            4,
            2,
            ChannelKind.HID,
            rows.append,
            Event(),
            metadata_only=True,
        )
    except (ValueError, EOFError):
        pass
    assert all(not row.raw for row in rows)


@given(st.text(max_size=100), st.integers(-10, 160))
def test_hub_values_cannot_enable_wildcard_selection(name: str, number: int) -> None:
    line = f"value {{arg=4}}{{value={number}}}{{display=[{number}] {name}}}{{enabled=true}}"
    for value in addresses(line):
        assert 1 <= value <= 127
        flags = command(r"\\.\USBPcap1", value)
        assert flags[-2:] == ["--devices", str(value)]
        assert "-A" not in flags


@given(
    st.binary(max_size=512),
    st.booleans(),
    st.sampled_from((ChannelKind.TCP_CLIENT, ChannelKind.UDP)),
)
def test_unrelated_ethernet_frames_do_not_match(data: bytes, ipv6: bool, kind: ChannelKind) -> None:
    adapter = network._Adapter("lab", "lab", "02:00:00:00:00:11", IPv4Address("192.0.2.1"), None)
    rule = network._select(adapter, kind, "192.0.2.2", 8888)
    header = bytes.fromhex("020000000011020000000022") + (b"\x86\xdd" if ipv6 else b"\x08\x00")
    assert rule.match(header + data) is None or (
        not ipv6 and data[12:20] == bytes.fromhex("c0000202c0000201")
    )
