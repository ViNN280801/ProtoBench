"""Observe one unicast lab instrument on one local Ethernet interface.

The driver gets an exact filter before the first read. Recheck both endpoints
independently on each frame, preserving the entire frame and driver timestamp.
No packet injection, address resolution, stream reconstruction or decryption.
"""

from __future__ import annotations

import ctypes as c
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, ip_address
from itertools import count
from pathlib import Path
from threading import Event

from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind, normalise_mac
from protobench.domain.ethernet import unicast
from protobench.infrastructure.discovery.network import NetSnapshot, family_name
from protobench.infrastructure.discovery.windows_network import npcap_path

type _Snapshot = Callable[[], NetSnapshot]
type _IP = IPv4Address | IPv6Address
type _Endpoints = tuple[str, str, str]
_SNAPLEN = 14 + 40 + 65535
_GUID = re.compile(r"\{[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}")


@dataclass(frozen=True, slots=True)
class _Adapter:
    name: str
    target: str
    mac: str
    ip: _IP | None
    network: IPv4Network | None

    @property
    def key(self) -> str:
        return f"{self.target}|{self.mac}|{self.ip or ''}"


def _unicast_ip(text: str) -> _IP:
    addr = ip_address(text)
    if (
        addr.is_unspecified
        or addr.is_loopback
        or addr.is_multicast
        or addr.is_reserved
        or (isinstance(addr, IPv4Address) and addr.packed[0] == 0)
        or (isinstance(addr, IPv6Address) and (addr.scope_id or addr.ipv4_mapped))
    ):
        raise ValueError("unicast")
    return addr


def _target(snap: NetSnapshot, name: str) -> str:
    if snap.guids is not None:
        guid = snap.guids.get(name, "")
        return "\\Device\\NPF_" + guid if _GUID.fullmatch(guid) else ""
    # No pseudo-device, remote URL, or name outside the OS interface table.
    if name in {"any", "lo", "nflog", "nfqueue", "dbus-system", "dbus-session"}:
        return ""
    return name if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,14}", name) else ""


def _adapters(snapshot: _Snapshot) -> dict[str, _Adapter]:
    snap = snapshot()
    result: dict[str, _Adapter] = {}
    for name, addrs in snap.addrs.items():
        stats = snap.stats.get(name)
        target = _target(snap, name)
        if not target or not stats or not stats.isup:
            continue
        mac = next(
            (
                normalise_mac(a.address)
                for a in addrs
                if family_name(a.family, snap.link_family) == "mac"
            ),
            "",
        )
        if not unicast(mac):
            continue
        addresses: list[tuple[_IP | None, IPv4Network | None]] = []
        for a in addrs:
            if family_name(a.family, snap.link_family) not in ("ipv4", "ipv6"):
                continue
            try:
                addr = _unicast_ip(a.address.partition("%")[0])
                subnet = (
                    IPv4Network((addr, a.netmask), strict=False)
                    if isinstance(addr, IPv4Address) and a.netmask
                    else None
                )
            except ValueError:
                continue
            addresses.append((addr, subnet))
        for ip, network in addresses or [(None, None)]:
            adapter = _Adapter(name, target, mac, ip, network)
            result[adapter.key] = adapter
    return result


def interfaces(*, snapshot: _Snapshot) -> tuple[tuple[str, str], ...]:
    """Read the local address table only. MAC-only adapters support Ethernet."""
    return tuple(
        (a.key, " · ".join(filter(None, (a.name, str(a.ip or ""), a.mac))))
        for a in _adapters(snapshot).values()
    )


@dataclass(frozen=True, slots=True)
class _Rule:
    adapter: _Adapter
    kind: ChannelKind
    peer: str
    port: int

    @property
    def udp(self) -> bool:
        return self.kind == ChannelKind.UDP

    def bpf(self) -> bytes:
        mac, local = self.adapter.mac, self.adapter.ip
        if self.kind == ChannelKind.ETHERNET:
            return (
                f"ether proto 0x{self.port:04x} and "
                f"((ether src {mac} and ether dst {self.peer}) or "
                f"(ether dst {mac} and ether src {self.peer}))"
            ).encode("ascii")
        proto = "udp" if self.udp else "tcp"
        ip = (
            "ip and (ip[6:2] & 0x3fff = 0)"
            if isinstance(local, IPv4Address)
            else f"ip6 and ip6[6] = {17 if self.udp else 6}"
        )
        tx, rx = ("src", "dst") if self.kind == ChannelKind.TCP_SERVER else ("dst", "src")
        return (
            f"{ip} and not ether multicast and (ether[6] & 1 = 0) and "
            f"((ether src {mac} and src host {local} and dst host {self.peer} "
            f"and {proto} {tx} port {self.port}) or "
            f"(ether dst {mac} and dst host {local} and src host {self.peer} "
            f"and {proto} {rx} port {self.port}))"
        ).encode("ascii")

    def match(self, raw: bytes) -> _Endpoints | None:
        if len(raw) < 14:
            return None
        dst, src = raw[:6].hex(":"), raw[6:12].hex(":")
        mac = self.adapter.mac
        if not unicast(src) or not unicast(dst) or src == dst or mac not in (src, dst):
            return None
        tx = src == mac
        direction = "tx" if tx else "rx"
        ether_type = _word(raw, 12)
        if self.kind == ChannelKind.ETHERNET:
            if ether_type != self.port or (dst if tx else src) != self.peer:
                return None
            return direction, mac, self.peer
        packet = _ip_packet(raw, ether_type, self.udp)
        if packet is None:
            return None
        source, destination, offset = packet
        local, peer = (source, destination) if tx else (destination, source)
        if local != self.adapter.ip or str(peer) != self.peer:
            return None
        first, second = _word(raw, offset), _word(raw, offset + 2)
        lp, rp = (first, second) if tx else (second, first)
        if (lp if self.kind == ChannelKind.TCP_SERVER else rp) != self.port:
            return None
        return direction, _endpoint(local, lp), _endpoint(peer, rp)


def _select(adapter: _Adapter, kind: ChannelKind, peer: str, port: int) -> _Rule:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("port")
    if kind == ChannelKind.ETHERNET:
        mac = normalise_mac(peer)
        if not unicast(mac) or mac == adapter.mac or port < 0x600:
            raise ValueError("ethernet")
        return _Rule(adapter, kind, mac, port)
    if kind not in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER, ChannelKind.UDP):
        raise ValueError("channel")
    ip = _unicast_ip(peer)
    if not adapter.ip or ip.version != adapter.ip.version or ip == adapter.ip:
        raise ValueError("peer")
    subnet = adapter.network
    if (
        subnet
        and subnet.prefixlen < 31
        and ip in (subnet.network_address, subnet.broadcast_address)
    ):
        raise ValueError("broadcast")
    return _Rule(adapter, kind, str(ip), port)


def _endpoint(address: _IP, port: int) -> str:
    return f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"


def _word(raw: bytes, start: int) -> int:
    return int.from_bytes(raw[start : start + 2], "big")


def _ip_packet(raw: bytes, ether_type: int, udp: bool) -> tuple[_IP, _IP, int] | None:
    # Only direct TCP/UDP. Fragments and extension headers cannot establish a port.
    proto = 17 if udp else 6
    if ether_type == 0x0800 and len(raw) >= 34:
        if not 0x45 <= raw[14] <= 0x4F or raw[23] != proto or _word(raw, 20) & 0x3FFF:
            return None
        start, end = 14 + 4 * (raw[14] & 15), 14 + _word(raw, 16)
        src, dst = raw[26:30], raw[30:34]
    elif ether_type == 0x86DD and len(raw) >= 54:
        if raw[14] >> 4 != 6 or raw[20] != proto:
            return None
        start, end = 54, 54 + _word(raw, 18)
        src, dst = raw[22:38], raw[38:54]
    else:
        return None
    if end > len(raw) or end - start < (8 if udp else 20):
        return None
    if udp:
        if _word(raw, start + 4) != end - start:
            return None
    elif not 20 <= (raw[start + 12] >> 4) * 4 <= end - start:
        return None
    return ip_address(src), ip_address(dst), start


class _Header(c.Structure):
    _fields_ = [
        ("seconds", c.c_long),
        ("micros", c.c_long),
        ("captured", c.c_uint32),
        ("original", c.c_uint32),
    ]


class _Program(c.Structure):
    _fields_ = [("length", c.c_uint), ("instructions", c.c_void_p)]


_PTR, _INT, _TEXT = c.c_void_p, c.c_int, c.c_char_p
_SIGNATURES = {
    "pcap_create": (_PTR, [_TEXT, _TEXT]),
    "pcap_set_snaplen": (_INT, [_PTR, _INT]),
    "pcap_set_promisc": (_INT, [_PTR, _INT]),
    "pcap_set_timeout": (_INT, [_PTR, _INT]),
    "pcap_activate": (_INT, [_PTR]),
    "pcap_datalink": (_INT, [_PTR]),
    "pcap_setnonblock": (_INT, [_PTR, _INT, _TEXT]),
    "pcap_compile": (_INT, [_PTR, _PTR, _TEXT, _INT, c.c_uint32]),
    "pcap_setfilter": (_INT, [_PTR, _PTR]),
    "pcap_freecode": (None, [_PTR]),
    "pcap_next_ex": (_INT, [_PTR, c.POINTER(_PTR), c.POINTER(_PTR)]),
    "pcap_stats": (_INT, [_PTR, _PTR]),
    "pcap_close": (None, [_PTR]),
}


def _load(platform: str = sys.platform) -> c.CDLL:
    if platform == "win32":
        return c.CDLL(str(npcap_path()), winmode=0x900)
    if platform == "linux":
        multiarch: str = getattr(sys.implementation, "_multiarch", "")
        for directory in (f"/usr/lib/{multiarch}", "/usr/lib64", "/usr/lib", "/lib64", "/lib"):
            for soname in ("libpcap.so.0.8", "libpcap.so.1", "libpcap.so"):
                path = Path(directory, soname)
                if path.is_file():
                    return c.CDLL(str(path))
    raise FileNotFoundError("pcap")


def _library() -> c.CDLL:
    try:
        api = _load()
        for name, (result, args) in _SIGNATURES.items():
            func = getattr(api, name)
            func.argtypes = args
            func.restype = result
        return api
    except (OSError, AttributeError) as exc:
        raise FileNotFoundError("pcap") from exc


def _activate(api: c.CDLL, handle: int, rule: _Rule) -> None:
    if (
        api.pcap_set_snaplen(handle, _SNAPLEN)
        or api.pcap_set_promisc(handle, 0)
        or api.pcap_set_timeout(handle, 10)
    ):
        raise OSError("pcap configuration")
    status = api.pcap_activate(handle)
    if status in (-8, -11):  # PCAP_ERROR_PERM_DENIED / PCAP_ERROR_PROMISC_PERM_DENIED
        raise PermissionError("pcap")
    if status < 0 or api.pcap_datalink(handle) != 1:
        raise OSError("pcap Ethernet")
    if api.pcap_setnonblock(handle, 1, c.create_string_buffer(256)):
        raise OSError("pcap nonblocking")
    program = _Program()
    if api.pcap_compile(handle, c.byref(program), rule.bpf(), 1, 0xFFFFFFFF):
        raise OSError("pcap compile")
    try:
        if api.pcap_setfilter(handle, c.byref(program)):
            raise OSError("pcap filter")
    finally:
        api.pcap_freecode(c.byref(program))


def _read(api: c.CDLL, handle: int) -> tuple[bytes, int] | None:
    header, body = c.c_void_p(), c.c_void_p()
    status = api.pcap_next_ex(handle, c.byref(header), c.byref(body))
    if status == 0:
        return None
    if status != 1 or not header.value or not body.value:
        raise OSError("pcap read")
    h = _Header.from_address(header.value)
    if not 0 < h.captured <= _SNAPLEN or h.captured != h.original:
        return b"", 0
    return c.string_at(body, h.captured), h.seconds * 1_000_000_000 + h.micros * 1000


def _drops(api: c.CDLL, handle: int) -> int:
    # Npcap appends three more unsigned counters after the common pcap_stat prefix.
    stats = (c.c_uint32 * 6)()
    if api.pcap_stats(handle, stats):
        raise OSError("pcap statistics")
    return stats[1] + stats[2]


def _stream(
    api: c.CDLL,
    handle: int,
    rule: _Rule,
    emit: Callable[[Record], None],
    stopped: Event,
    snapshot: _Snapshot,
) -> None:
    seq = count(1)

    def event(name: str, loss: int = 0) -> None:
        emit(
            Record(
                "",
                next(seq),
                time.monotonic_ns(),
                time.time_ns(),
                rule.kind,
                "event",
                event=name,
                args=(("count", str(loss)),) if loss else (),
                error=bool(loss),
            )
        )

    event("observation.ready")
    last = lost = 0
    check = time.monotonic() + 1
    while not stopped.is_set():
        if time.monotonic() >= check:
            if _adapters(snapshot).get(rule.adapter.key) != rule.adapter:
                raise OSError("interface changed")
            current = _drops(api, handle)
            lost += (current - last) & 0xFFFFFFFF
            if lost:
                event("observation.lost", lost)
            last, lost, check = current, 0, time.monotonic() + 1
        packet = _read(api, handle)
        if packet is None:
            stopped.wait(0.005)
            continue
        raw, wall = packet
        if not raw:
            lost += 1
            continue
        endpoints = rule.match(raw)
        if endpoints is not None:
            direction, local, peer = endpoints
            emit(
                Record(
                    "",
                    next(seq),
                    time.monotonic_ns(),
                    wall,
                    rule.kind,
                    direction,
                    raw=raw,
                    local=local,
                    peer=peer,
                )
            )
    lost += (_drops(api, handle) - last) & 0xFFFFFFFF
    if lost:
        event("observation.lost", lost)


def run(
    kind: ChannelKind,
    interface: str,
    peer: str,
    port: int,
    emit: Callable[[Record], None],
    stopped: Event,
    *,
    snapshot: _Snapshot,
) -> None:
    """Run on a worker. The interface ID must still match the current local snapshot."""
    if stopped.is_set():
        return
    adapter = _adapters(snapshot).get(interface)
    if adapter is None:
        raise ValueError("interface")
    rule = _select(adapter, kind, peer, port)
    api = _library()
    handle = api.pcap_create(adapter.target.encode("ascii"), c.create_string_buffer(256))
    if not handle:
        raise OSError("pcap create")
    try:
        _activate(api, handle, rule)
        if not stopped.is_set():
            _stream(api, handle, rule, emit, stopped, snapshot)
    finally:
        api.pcap_close(handle)
