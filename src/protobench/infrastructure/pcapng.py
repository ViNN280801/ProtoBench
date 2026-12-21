"""Little-endian pcapng with one interface per section and microsecond UTC stamps.

TCP chunks use Wireshark Upper PDU (tag 12, dissector "data"). UDP is explicitly
synthetic IP without Ethernet or fragmentation. Never manufacture a serial packet.
"""

from __future__ import annotations
from ipaddress import ip_address
from struct import pack

from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind

LINKS = {
    ChannelKind.TCP_CLIENT: 252,
    ChannelKind.TCP_SERVER: 252,
    ChannelKind.UDP: 101,
    ChannelKind.ETHERNET: 1,
}
MAX_PACKET = 262144


def _pad(data: bytes) -> bytes:
    return data + bytes(-len(data) % 4)


def _option(key: int, data: bytes) -> bytes:
    return pack("<HH", key, len(data)) + _pad(data)


def _block(key: int, body: bytes) -> bytes:
    size = 12 + len(body)
    return pack("<II", key, size) + body + pack("<I", size)


def header(kind: ChannelKind) -> bytes:
    if kind not in LINKS:
        raise ValueError("unsupported channel")
    return _block(0x0A0D0D0A, pack("<IHHq", 0x1A2B3C4D, 1, 0, -1)) + _block(
        1, pack("<HHI", LINKS[kind], 0, MAX_PACKET) + _option(9, b"\x06") + bytes(4)
    )


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    total = sum((data[i] << 8) + data[i + 1] for i in range(0, len(data), 2))
    while total > 65535:
        total = (total & 65535) + (total >> 16)
    return (~total) & 65535


def _endpoint(text: str) -> tuple[bytes, int]:
    host, _, port = text.rpartition(":")
    addr = ip_address(host.strip("[]"))
    if addr.is_unspecified or not 0 <= int(port) <= 65535:
        raise ValueError("unresolved endpoint")
    return addr.packed, int(port)


def udp(r: Record) -> bytes:
    src, sport = _endpoint(r.local)
    dst, dport = _endpoint(r.peer)
    if r.direction == "rx":
        src, dst, sport, dport = dst, src, dport, sport
    n = len(r.raw) + 8
    if len(src) != len(dst) or n > (65515 if len(src) == 4 else 65535):
        raise ValueError("invalid datagram")
    if len(src) == 4:
        ip = pack("!BBHHHBBH", 0x45, 0, n + 20, 0, 0, 64, 17, 0) + src + dst
        ip = ip[:10] + pack("!H", _checksum(ip)) + ip[12:]
        pseudo = src + dst + pack("!HH", 17, n)
    else:
        ip = pack("!IHBB", 6 << 28, n, 17, 64) + src + dst
        pseudo = src + dst + pack("!II", n, 17)
    ports = pack("!HHH", sport, dport, n)
    checksum = _checksum(pseudo + ports + bytes(2) + r.raw) or 65535
    return ip + ports + pack("!H", checksum) + r.raw


def packet(r: Record) -> bytes:
    if r.event:
        return b""
    if r.channel == ChannelKind.UDP:
        data = udp(r)
        label = "synthetic UDP"
    elif r.channel == ChannelKind.ETHERNET and len(r.raw) >= 14:
        data = r.raw
        label = "Ethernet"
    elif r.channel in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER):
        data = pack("!HH4sI", 12, 4, b"data", 0) + r.raw
        label = "reconstructed TLS plaintext" if r.tls else "TCP application chunk"
    else:
        raise ValueError("missing frame or unsupported channel")
    if len(data) > MAX_PACKET:
        raise ValueError("packet too large")
    us = r.wall_ns // 1000
    comment = f"{label} session={r.session} seq={r.seq} {r.direction} peer={r.peer}"
    options = (
        _option(2, pack("<I", 1 if r.direction == "rx" else 2))
        + _option(1, comment.encode())
        + bytes(4)
    )
    return _block(
        6, pack("<IIIII", 0, us >> 32, us & 0xFFFFFFFF, len(data), len(data)) + _pad(data) + options
    )
