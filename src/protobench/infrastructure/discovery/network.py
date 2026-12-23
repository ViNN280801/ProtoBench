"""Network interfaces (raw Ethernet, A82, A85) and local bind addresses (TCP server, UDP).

psutil gives names, addresses, MTU, state, speed and duplex on all three OS; on Linux sysfs
adds the interface index, hardware type, carrier, driver and how the MAC was assigned. No
socket is opened and nothing is sent (no network scanning, A81). The raw-frame privilege is
read from the process capabilities on Linux (``CapEff`` bit 13, ``CAP_NET_RAW``); other systems
do not emit that privilege fact because it is not checked here.
"""

from __future__ import annotations

import socket
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

from protobench.domain.devices import (
    ChannelKind,
    DeviceInfo,
    ScanResult,
    endpoint_key,
    network_keys,
    normalise_mac,
)
from protobench.infrastructure.discovery.common import PropList, timed_scan
from protobench.infrastructure.discovery.sysfs import Sysfs, parse_hex, parse_int

SOURCE = "psutil"
WARNING_NO_RAW = "devices.warning.no_raw_privilege"
CAP_NET_RAW = 13
ARPHRD = {1: "ethernet", 772: "loopback", 65534: "tunnel", 768: "tunnel", 776: "tunnel", 512: "ppp"}
ASSIGN = {0: "permanent", 1: "random", 2: "stolen", 3: "set"}


class AddrInfo(Protocol):
    """psutil ``snicaddr`` (a named tuple: read-only fields)."""

    @property
    def family(self) -> int: ...
    @property
    def address(self) -> str: ...
    @property
    def netmask(self) -> str | None: ...
    @property
    def broadcast(self) -> str | None: ...


class StatsInfo(Protocol):
    """psutil ``snicstats`` (7.x has ``flags``)."""

    @property
    def isup(self) -> bool: ...
    @property
    def duplex(self) -> int: ...
    @property
    def speed(self) -> int: ...
    @property
    def mtu(self) -> int: ...


@dataclass(frozen=True, slots=True)
class NetSnapshot:
    """One read of the interface tables."""

    addrs: Mapping[str, Sequence[AddrInfo]]
    stats: Mapping[str, StatsInfo]
    link_family: int | None = None
    guids: Mapping[str, str] | None = None
    npcap: bool | None = None


def psutil_snapshot(
    load: Callable[[], ModuleType], *, windows: bool = False
) -> Callable[[], NetSnapshot]:
    """The snapshot function over psutil, imported by ``load`` on the first scan."""

    def snapshot() -> NetSnapshot:
        psutil = load()
        addrs: Mapping[str, Sequence[AddrInfo]] = psutil.net_if_addrs()
        stats: Mapping[str, StatsInfo] = psutil.net_if_stats()
        if windows:
            from protobench.infrastructure.discovery.windows_network import adapter_guid, npcap_path

            guids: dict[str, str] = {}
            installed = False
            try:
                installed = npcap_path().is_file()
                for name in set(addrs) | set(stats):
                    guids[name] = adapter_guid(name)
            except (OSError, AttributeError):
                pass
            return NetSnapshot(addrs, stats, psutil.AF_LINK, guids, installed)
        return NetSnapshot(addrs, stats, psutil.AF_LINK)

    return snapshot


def _link_families() -> frozenset[int]:
    families = {getattr(socket, "AF_PACKET", -1), getattr(socket, "AF_LINK", -1), -1}
    return frozenset(f for f in families if f != -1)


def family_name(family: int, link_family: int | None = None) -> str:
    """``ipv4``, ``ipv6``, ``mac`` or an empty string."""
    if family == socket.AF_INET:
        return "ipv4"
    if family == socket.AF_INET6:
        return "ipv6"
    if family == link_family or (link_family is None and family in _link_families()):
        return "mac"
    return ""


def has_raw_capability(status_text: str) -> bool:
    """True when ``/proc/self/status`` text grants ``CAP_NET_RAW`` (effective set)."""
    for line in status_text.splitlines():
        if line.startswith("CapEff:"):
            value = parse_hex(line.split(":", 1)[1].strip()[-8:])
            return value is not None and bool(value >> CAP_NET_RAW & 1)
    return False


def _duplex(value: object) -> str:
    number = int(value) if isinstance(value, int) else 0
    return {2: "full", 1: "half"}.get(number, "")


class _Base:
    def __init__(
        self,
        snapshot: Callable[[], NetSnapshot],
        sysfs: Sysfs | None = None,
        platform: str = sys.platform,
    ) -> None:
        self._snapshot = snapshot
        self._sysfs = sysfs or Sysfs()
        self._linux = platform.startswith("linux")


class NetworkDiscovery(_Base):
    """Lists network interfaces for raw Ethernet with everything psutil and sysfs know."""

    @property
    def kind(self) -> ChannelKind:
        return ChannelKind.ETHERNET

    def scan(self) -> ScanResult:
        return timed_scan(self.kind, self._scan)

    def _scan(self) -> tuple[list[DeviceInfo], list[str]]:
        snap = self._snapshot()
        raw_ok: bool | None = None
        if self._linux:
            status = self._sysfs.lines(self._sysfs.path("/proc/self/status"))
            raw_ok = has_raw_capability("\n".join(status))
        names = sorted(set(snap.addrs) | set(snap.stats))
        return [self.describe(name, snap, raw_ok) for name in names], []

    def describe(self, name: str, snap: NetSnapshot, raw_ok: bool | None) -> DeviceInfo:
        """One interface as a record."""
        props = PropList(SOURCE)
        props.add("identity", "if_name", name)
        mac = ""
        addresses: list[str] = []
        for addr in snap.addrs.get(name, ()):
            fam = family_name(addr.family, snap.link_family)
            if fam == "mac":
                mac = normalise_mac(addr.address)
                props.add("identity", "mac", mac)
            elif fam:
                mask = f"/{addr.netmask}" if addr.netmask else ""
                props.add("addresses", fam, f"{addr.address}{mask}")
                if addr.broadcast:
                    props.add("addresses", "broadcast", addr.broadcast)
                addresses.append(addr.address)
        stats: Any = snap.stats.get(name)
        if stats is not None:
            props.add("state", "is_up", bool(stats.isup))
            props.add("state", "mtu", str(stats.mtu) if stats.mtu else "")
            props.add("state", "speed_mbit", str(stats.speed) if stats.speed else "")
            props.add("state", "duplex", _duplex(stats.duplex), enum=True)
            props.add("state", "flags", getattr(stats, "flags", ""))
        hw_type = ""
        if self._linux:
            hw_type = self._linux_props(props, name)
        if not mac and self._linux:
            mac = normalise_mac(
                self._sysfs.text(self._sysfs.path(f"/sys/class/net/{name}/address"))
            )
            props.add("identity", "mac", mac, source="sysfs")
        if hw_type == "loopback":
            mac = ""
        props.add("privilege", "raw_frames", raw_ok)
        identity = target = name
        warnings = (WARNING_NO_RAW,) if raw_ok is False else ()
        if snap.guids is not None:
            identity = snap.guids.get(name, "")
            target = "\\Device\\NPF_" + identity if identity else ""
            props.add("identity", "adapter_guid", identity, source="IP Helper")
            props.add("identity", "npcap_device", target, source="Npcap")
            if snap.npcap is False:
                warnings = ("devices.warning.no_npcap",)
        return DeviceInfo(
            kind=ChannelKind.ETHERNET,
            keys=network_keys(mac, identity),
            system_name=name,
            open_target=target,
            description=", ".join(addresses[:2]),
            properties=props.items(),
            warnings=warnings,
        )

    def _linux_props(self, props: PropList, name: str) -> str:
        fs = self._sysfs
        folder = fs.path(f"/sys/class/net/{name}")
        type_number = parse_int(fs.text(folder / "type"))
        hw_type = ARPHRD.get(type_number or -1, "")
        if (folder / "wireless").exists() or (folder / "phy80211").exists():
            hw_type = "wifi"
        elif (folder / "bridge").exists():
            hw_type = "bridge"
        elif hw_type == "ethernet" and not (folder / "device").exists():
            hw_type = "virtual"
        props.add("identity", "if_index", fs.text(folder / "ifindex"), source="sysfs")
        props.add("identity", "hw_type", hw_type, source="sysfs", enum=bool(hw_type))
        assign = parse_int(fs.text(folder / "addr_assign_type"))
        if assign is not None and assign in ASSIGN:
            props.add("identity", "mac_assign", ASSIGN[assign], source="sysfs", enum=True)
        props.add("state", "operstate", fs.text(folder / "operstate"), source="sysfs", enum=True)
        carrier = fs.text(folder / "carrier")
        if carrier in ("0", "1"):
            props.add("state", "carrier", carrier == "1", source="sysfs")
        props.add("system", "driver", fs.link_name(folder / "device" / "driver"), source="sysfs")
        props.add("system", "sysfs_path", str(fs.resolve(folder) or Path(folder)), source="sysfs")
        return hw_type


class LocalAddressDiscovery(_Base):
    """Local addresses to bind a TCP server or a UDP socket to (UX105: no scanning)."""

    def __init__(
        self,
        kind: ChannelKind,
        snapshot: Callable[[], NetSnapshot],
        sysfs: Sysfs | None = None,
        platform: str = sys.platform,
    ) -> None:
        super().__init__(snapshot, sysfs, platform)
        self._kind = kind

    @property
    def kind(self) -> ChannelKind:
        return self._kind

    def scan(self) -> ScanResult:
        return timed_scan(self.kind, self._scan)

    def _scan(self) -> tuple[list[DeviceInfo], list[str]]:
        snap = self._snapshot()
        devices = [self._any("0.0.0.0", "ipv4"), self._any("::", "ipv6")]
        for name in sorted(snap.addrs):
            for addr in snap.addrs[name]:
                fam = family_name(addr.family, snap.link_family)
                if fam in ("ipv4", "ipv6"):
                    devices.append(self._address(name, fam, addr))
        return devices, []

    def _any(self, address: str, fam: str) -> DeviceInfo:
        props = PropList(SOURCE)
        props.add("addresses", fam, address)
        props.add("identity", "if_name", "any", enum=True)
        return DeviceInfo(
            kind=self._kind,
            keys=(endpoint_key(address, None),),
            system_name=address,
            open_target=address,
            description="",
            properties=props.items(),
        )

    def _address(self, name: str, fam: str, addr: AddrInfo) -> DeviceInfo:
        props = PropList(SOURCE)
        props.add("addresses", fam, addr.address)
        props.add("addresses", "netmask", addr.netmask)
        props.add("addresses", "broadcast", addr.broadcast)
        props.add("identity", "if_name", name)
        address = addr.address.split("%", 1)[0] if fam == "ipv6" else addr.address
        return DeviceInfo(
            kind=self._kind,
            keys=(endpoint_key(address, None),),
            system_name=address,
            open_target=address,
            description=name,
            properties=props.items(),
        )
