"""Offline reading of single-interface captures from the existing exchange writer."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import struct

import pytest
from support import needs_symlinks

from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind
from protobench.infrastructure import pcapng
from protobench.infrastructure.observation import export_trace, read_trace
from protobench.infrastructure.observation_pcap import read_pcap
from protobench_observation import observation_pcap

BASE = Record(
    "s1",
    3,
    11,
    1_720_000_123_456_789_123,
    ChannelKind.UDP,
    "rx",
    b"\x00\xff\x00",
    "127.0.0.1:42",
    "127.0.0.2:3500",
)


def _capture(record: Record) -> bytes:
    return pcapng.header(record.channel) + pcapng.packet(record)


@pytest.mark.parametrize(
    ("record", "protocol"),
    [
        (BASE, "UDP"),
        (replace(BASE, peer="[2001:db8::1]:1", local="[2001:db8::2]:2", raw=b""), "UDP"),
        (replace(BASE, channel=ChannelKind.ETHERNET, raw=bytes(range(14))), "Ethernet"),
        (replace(BASE, channel=ChannelKind.TCP_CLIENT, raw=b"", peer=""), "TCP"),
        (replace(BASE, channel=ChannelKind.TCP_SERVER, tls=True), "TCP"),
    ],
)
def test_packet_round_trip_and_archive(tmp_path: Path, record: Record, protocol: str) -> None:
    path = tmp_path / "dump.pcapng"
    second = replace(record, seq=6, wall_ns=record.wall_ns + 2_300, direction="tx")
    blob = _capture(record) + pcapng.packet(second)
    path.write_bytes(blob)
    trace = read_pcap(path, lambda: False)
    assert trace.source.origin == "pcapng"
    assert trace.source.protocol == protocol and trace.source.session == record.session
    assert trace.source.name == path.name
    assert not trace.incomplete and trace.lost == 0
    first, last = trace.records
    assert first.wall_ns == record.wall_ns // 1000 * 1000
    assert last.delta == last.elapsed == 2000
    assert last.raw == first.raw == record.raw
    assert last.tls == first.tls == record.tls
    assert last.local == (record.local if protocol == "UDP" else "")
    assert first.peer == last.peer == record.peer
    assert first.direction == "rx" and last.direction == "tx"
    assert (first.seq, last.seq) == (3, 6)
    assert _capture(first) + pcapng.packet(last) == path.read_bytes() == blob
    saved = tmp_path / "converted.pbtrace"
    export_trace(saved, trace)
    assert read_trace(saved) == trace


def test_incomplete_packet_leaves_only_a_checked_prefix(tmp_path: Path) -> None:
    path = tmp_path / "dump.pcapng"
    path.write_bytes(pcapng.header(ChannelKind.UDP))
    assert read_pcap(path, lambda: False).records == ()
    for n in (1, 7, 8, 25, -1):
        path.write_bytes(_capture(BASE) + pcapng.packet(BASE)[:n])
        result = read_pcap(path, lambda: False)
        assert result.incomplete
        assert [item.raw for item in result.records] == [BASE.raw]


def test_preserves_identical_packets_at_the_snapshot_limit(tmp_path: Path) -> None:
    record = replace(BASE, channel=ChannelKind.TCP_CLIENT, raw=b"x" * (pcapng.MAX_PACKET - 12))
    path = tmp_path / "full.pcapng"
    path.write_bytes(_capture(record) + pcapng.packet(record))
    trace = read_pcap(path)
    assert not trace.incomplete
    assert [row.raw for row in trace.records] == [record.raw, record.raw]


def _patch(offset: int, number: int) -> bytes:
    data = bytearray(pcapng.packet(BASE))
    struct.pack_into("<I", data, offset, number)
    return pcapng.header(BASE.channel) + data


@pytest.mark.parametrize(
    "blob",
    [
        b"",
        b"bad header" * 8,
        _patch(0, 1),  # unexpected block type
        _patch(4, 0xFFFFFFFC),
        _patch(4, 53),
        _patch(4, 12),
        _patch(8, 2),
        _patch(12, 0xFFFFFFFF),
        _patch(20, 3),
        _patch(24, 100),  # partial packet
        _patch(28, 0),  # unknown IP version
        _patch(28, 0x60),  # IPv6 packet shorter than its header
        _patch(48, 0),  # wrong UDP port/checksum
        _patch(64, 0),  # missing direction
        _patch(68, 0xFFFF0001),  # comment length outside the block
        _patch(-4, 8),
        _capture(BASE).replace(b" rx ", b" tx "),
        _capture(BASE).replace(b"seq=3", b"seq=x"),
        _capture(BASE).replace(b" rx ", b" xx "),
        _capture(BASE).replace(b"session=s1", b"session=\xff1"),
        _capture(BASE).replace(b"session=s1", b"session=\x001"),
        _capture(BASE).replace(b"peer=", b"host="),
        _capture(BASE) + pcapng.packet(replace(BASE, session="s2")),
        _capture(BASE) + b"junk",
        _capture(replace(BASE, channel=ChannelKind.TCP_CLIENT)).replace(b"data", b"test"),
        _capture(replace(BASE, seq=2**63)),
        pytest.param(
            _capture(replace(BASE, channel=ChannelKind.TCP_CLIENT, peer="p" * 8193)),
            id="oversized-peer",
        ),
    ],
)
def test_invalid_or_foreign_layout_is_refused(tmp_path: Path, blob: bytes) -> None:
    path = tmp_path / "dump.pcapng"
    path.write_bytes(blob)
    with pytest.raises(ValueError):
        read_pcap(path, lambda: False)


def test_cancel_and_bound_untrusted_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "dump.pcapng"
    path.write_bytes(_capture(BASE) + pcapng.packet(replace(BASE, seq=4)))
    with pytest.raises(ValueError):
        read_pcap(tmp_path, lambda: False)
    with pytest.raises(ValueError, match="cancel"):
        read_pcap(path, lambda: True)
    monkeypatch.setattr(observation_pcap, "MAX_RECORDS", 1)
    trace = read_pcap(path, lambda: False)
    assert trace.incomplete and len(trace.records) == 1
    monkeypatch.setattr(observation_pcap, "MAX_RETAINED", 1)
    trace = read_pcap(path, lambda: False)
    assert trace.incomplete and not trace.records


@needs_symlinks
def test_capture_symlinks_are_not_followed(tmp_path: Path) -> None:
    path = tmp_path / "dump.pcapng"
    path.write_bytes(_capture(BASE))
    link = tmp_path / "alias.pcapng"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        read_pcap(link, lambda: False)
