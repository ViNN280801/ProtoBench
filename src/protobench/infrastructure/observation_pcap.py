"""Offline import of the single-interface PCAPNG segments written by ProtoBench.

Only accept the exact writer layout. TCP application chunks omit the connection
role. The transport enum uses the shared link type's representative and the
source identifies the file format so the viewer displays plain TCP.
"""

from __future__ import annotations

from collections.abc import Callable
from ipaddress import ip_address
from pathlib import Path
from struct import unpack_from
from typing import BinaryIO

from protobench.application.exchange import MIB, Record
from protobench.application.observation import Source, Trace
from protobench.domain.devices import ChannelKind
from protobench.infrastructure import pcapng
from protobench.infrastructure.observation import open_trace

MAX_RECORDS = 200_000
MAX_RETAINED = 128 * MIB
_HEADERS = {
    pcapng.header(kind): (kind, protocol)
    for kind, protocol in (
        (ChannelKind.TCP_CLIENT, "TCP"),
        (ChannelKind.ETHERNET, "Ethernet"),
        (ChannelKind.UDP, "UDP"),
    )
}
_HEADER_SIZE = len(next(iter(_HEADERS)))
_EPB = b"\x06\0\0\0"
_FIXED_BYTES = 28  # type, size, interface, timestamp, captured and original lengths
_MIN_BLOCK = _FIXED_BYTES + 24  # flags, comment header, end option and trailing size
_MAX_BLOCK = _MIN_BLOCK + pcapng.MAX_PACKET + 65536


def _next_block(stream: BinaryIO) -> bytes | None:
    """Empty bytes for clean EOF, None for an interrupted final packet."""
    prefix = stream.read(8)
    if not prefix:
        return b""
    if not _EPB.startswith(prefix[:4]):
        raise ValueError("unexpected PCAPNG block")
    if len(prefix) < 8:
        return None
    size = int.from_bytes(prefix[4:], "little")
    if not _MIN_BLOCK <= size <= _MAX_BLOCK or size % 4:
        raise ValueError("invalid block length")
    body = stream.read(size - 8)
    if len(body) != size - 8:
        return None
    return prefix + body


def _comment(block: bytes, size: int) -> tuple[str, int, str, str, bool]:
    # Padded data, eight bytes for the direction option, four for the comment header.
    offset = _FIXED_BYTES + size + (-size % 4) + 12
    length = int.from_bytes(block[offset - 2 : offset], "little")
    if offset + length > len(block) - 8:
        raise ValueError("missing packet comment")
    comment = block[offset : offset + length].decode("utf-8")
    label, _, meta = comment.partition(" session=")
    session, _, rest = meta.partition(" seq=")
    seq, direction, peer = rest.split(" ", 2)
    if (
        not session
        or len(session) > 64
        or not all(c.isascii() and (c.isalnum() or c in "_-") for c in session)
    ):
        raise ValueError("invalid session")
    if not seq.isascii() or not seq.isdigit() or len(seq) > 19 or int(seq) >= 1 << 63:
        raise ValueError("invalid sequence")
    if direction not in ("rx", "tx") or not peer.startswith("peer="):
        raise ValueError("missing packet direction or peer")
    peer = peer[5:]
    if len(peer) > 8192 or not peer.isprintable():
        raise ValueError("invalid peer")
    return session, int(seq), direction, peer, label == "reconstructed TLS plaintext"


def _udp_payload(data: bytes, direction: str) -> tuple[bytes, str]:
    # ProtoBench writes unfragmented datagrams without IP options or extensions.
    if len(data) < 28 or data[0] >> 4 not in (4, 6):
        raise ValueError("missing UDP packet header")
    ipv4 = data[0] >> 4 == 4
    ip_size, addr_size = (20, 4) if ipv4 else (40, 16)
    if len(data) < ip_size + 8:
        raise ValueError("incomplete UDP packet")
    pos = ip_size - (addr_size if direction == "rx" else 2 * addr_size)
    address = ip_address(data[pos : pos + addr_size])
    pos = ip_size + (2 if direction == "rx" else 0)
    port = int.from_bytes(data[pos : pos + 2], "big")
    local = f"{address}:{port}" if ipv4 else f"[{address}]:{port}"
    return data[ip_size + 8 :], local


def _packet(block: bytes, kind: ChannelKind, previous: list[Record]) -> Record:
    _, hi, lo, size, original = unpack_from("<IIIII", block, 8)
    wall = ((hi << 32) | lo) * 1000
    if wall >= 1 << 63 or size > pcapng.MAX_PACKET or size != original:
        raise ValueError("invalid timestamp or truncated capture")
    session, seq, direction, peer, tls = _comment(block, size)
    if previous and session != previous[0].session:
        raise ValueError("mixed capture sessions")
    raw = block[_FIXED_BYTES : _FIXED_BYTES + size]
    local = ""
    if kind == ChannelKind.UDP:
        raw, local = _udp_payload(raw, direction)
    elif kind == ChannelKind.TCP_CLIENT:
        raw = raw[12:]  # Wireshark Upper PDU header
    # PCAPNG stores no monotonic clock. Derive display intervals from UTC stamps.
    elapsed = wall - previous[0].wall_ns if previous else 0
    delta = wall - previous[-1].wall_ns if previous else 0
    row = Record(
        session,
        seq,
        wall,
        wall,
        kind,
        direction,
        raw,
        peer,
        local,
        tls=tls,
        elapsed=elapsed,
        delta=delta,
    )
    # Reject foreign encapsulation, contradictory flags, checksum/peer mismatch,
    # extra options, bad alignment and inconsistent block trailers in one check.
    if pcapng.packet(row) != block:
        raise ValueError("unsupported or damaged PCAPNG packet")
    return row


def read_pcap(path: Path, cancelled: Callable[[], bool] = lambda: False) -> Trace:
    """Import one file, keeping only complete verified packets within the viewing budget."""
    rows: list[Record] = []
    retained = 0
    with open_trace(path) as stream:
        header = stream.read(_HEADER_SIZE)
        if header not in _HEADERS:
            raise ValueError("unsupported PCAPNG interface")
        kind, protocol = _HEADERS[header]
        while True:
            if cancelled():
                raise ValueError("trace read cancelled")
            block = _next_block(stream)
            if not block:
                incomplete = block is None
                break
            row = _packet(block, kind, rows)
            retained += row.memory_cost + len(block)
            if retained > MAX_RETAINED or len(rows) >= MAX_RECORDS:
                incomplete = True
                break
            rows.append(row)
    session = rows[0].session if rows else "pcapng"
    source = Source(session, path.name, protocol=protocol, origin="pcapng")
    return Trace(source, tuple(rows), incomplete=incomplete)
