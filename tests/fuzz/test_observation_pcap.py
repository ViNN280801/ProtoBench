"""Accept PCAPNG packets only if the exchange writer can emit the same bytes."""

from __future__ import annotations

from io import BytesIO

from hypothesis import example, given, strategies as st

from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind
from protobench.infrastructure import observation_pcap, pcapng


def _packet(kind: ChannelKind, raw: bytes, direction: str) -> bytes:
    return pcapng.packet(Record("s", 1, 0, 3000, kind, direction, raw, "[::1]:99", "[::2]:2"))


@given(
    st.sampled_from([ChannelKind.TCP_CLIENT, ChannelKind.UDP, ChannelKind.ETHERNET]),
    st.binary(min_size=14, max_size=400),
    st.sampled_from(["rx", "tx"]),
    st.integers(0, 500),
    st.integers(1, 255),
)
@example(ChannelKind.UDP, bytes(14), "rx", 4, 255)
def test_packet_corruption_cannot_introduce_inferred_data(
    kind: ChannelKind, raw: bytes, direction: str, pos: int, mask: int
) -> None:
    data = _packet(kind, raw, direction)
    row = observation_pcap._packet(data, kind, [])
    assert row.raw == raw and row.direction == direction
    damaged = bytearray(data)
    damaged[pos % len(data)] ^= mask
    try:
        block = observation_pcap._next_block(BytesIO(damaged))
        if block:
            parsed = observation_pcap._packet(block, kind, [])
            assert pcapng.packet(parsed) == block
    except ValueError:
        pass


@given(st.binary(max_size=512))
def test_arbitrary_short_blocks_have_bounded_reads(blob: bytes) -> None:
    stream = BytesIO(blob)
    try:
        block = observation_pcap._next_block(stream)
    except ValueError:
        assert stream.tell() <= 8
    else:
        if block:
            assert blob.startswith(block)
            assert len(block) == int.from_bytes(block[4:8], "little")
