"""Network interfaces, local addresses, saved endpoints and the discovery thread."""

from __future__ import annotations

from types import ModuleType

import socket
import threading
import time
from typing import NamedTuple

import pytest
from support import linux_sysfs_tree

from protobench.application.devices.aliases import AliasRegistry, Fingerprint
from protobench.application.devices.endpoints import EndpointDiscovery, parse_endpoint
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult, endpoint_key
from protobench.infrastructure.discovery.common import ERROR_SCAN
from protobench.infrastructure.discovery.factory import build_discoveries
from protobench.infrastructure.discovery.network import (
    WARNING_NO_RAW,
    LocalAddressDiscovery,
    NetSnapshot,
    NetworkDiscovery,
    psutil_snapshot,
    family_name,
    has_raw_capability,
)
from protobench.infrastructure.discovery.poller import DiscoveryPoller

from .conftest import Tree

pytestmark = pytest.mark.unit


class Addr(NamedTuple):
    family: int
    address: str
    netmask: str | None
    broadcast: str | None
    ptp: str | None


class Stats(NamedTuple):
    isup: bool
    duplex: int
    speed: int
    mtu: int
    flags: str


LINK = getattr(socket, "AF_PACKET", getattr(socket, "AF_LINK", 17))


def snapshot() -> NetSnapshot:
    """psutil 7.2.2 output as measured on the development PC (addresses changed)."""
    return NetSnapshot(
        addrs={
            "lo": [
                Addr(socket.AF_INET, "127.0.0.1", "255.0.0.0", None, None),
                Addr(LINK, "00:00:00:00:00:00", None, None, None),
            ],
            "eth0": [
                Addr(socket.AF_INET, "192.0.2.15", "255.255.255.0", "192.0.2.255", None),
                Addr(socket.AF_INET6, "fe80::1%eth0", "ffff:ffff:ffff:ffff::", None, None),
                Addr(LINK, "10:ff:e0:f4:63:be", None, "ff:ff:ff:ff:ff:ff", None),
            ],
            "docker0": [Addr(LINK, "82:ad:4e:5d:ed:e6", None, None, None)],
        },
        stats={
            "lo": Stats(True, 0, 0, 65536, "up,loopback,running"),
            "eth0": Stats(True, 2, 100, 1500, "up,broadcast,running,multicast"),
            "docker0": Stats(False, 0, 0, 1500, "up,broadcast,multicast"),
            "tun2": Stats(True, 1, 10, 1500, "up,pointopoint"),
        },
    )


def linux_tree(tree: Tree, cap_eff: str) -> None:
    tree.write("/proc/self/status", f"Name:\tpython\nCapEff:\t{cap_eff}\n")
    tree.attrs(
        "/sys/devices/pci/eth0",
        type="1",
        ifindex="2",
        operstate="up",
        carrier="1",
        addr_assign_type="0",
    )
    tree.link("/sys/class/net/eth0", "/sys/devices/pci/eth0")
    tree.attrs("/sys/devices/pci/eth0/device")
    tree.link("/sys/devices/pci/eth0/device/driver", "/sys/bus/pci/drivers/r8169")
    tree.attrs("/sys/class/net/lo", type="772", operstate="unknown", address="00:00:00:00:00:00")
    tree.attrs(
        "/sys/class/net/docker0/bridge",
    )
    tree.attrs("/sys/class/net/docker0", type="1", addr_assign_type="3", carrier="x")
    tree.attrs("/sys/class/net/tun2", type="65534", address="02:00:00:00:00:01")


@linux_sysfs_tree
def test_interfaces_on_linux(tree: Tree) -> None:
    linux_tree(tree, "0000000000000000")
    result = NetworkDiscovery(snapshot, tree.sysfs, "linux").scan()
    names = [d.system_name for d in result.devices]
    assert names == ["docker0", "eth0", "lo", "tun2"]
    docker, eth, lo, tun = result.devices
    assert [(k.tier, k.value) for k in eth.keys] == [
        ("mac", "10:ff:e0:f4:63:be"),
        ("os_id", "eth0"),
    ]
    assert [k.tier for k in docker.keys] == ["os_id"]
    assert [k.tier for k in lo.keys] == ["os_id"]
    assert [k.tier for k in tun.keys] == ["os_id"]  # locally administered sysfs MAC
    props = {p.key: p.value for p in eth.properties}
    assert props["ipv4"] == "192.0.2.15/255.255.255.0" and props["ipv6"].startswith("fe80::1")
    assert props["duplex"] == "full" and props["speed_mbit"] == "100" and props["driver"] == "r8169"
    assert props["hw_type"] == "ethernet" and props["mac_assign"] == "permanent"
    assert props["carrier"] == "yes" and props["raw_frames"] == "no"
    assert eth.description == "192.0.2.15, fe80::1%eth0"
    assert eth.warnings == (WARNING_NO_RAW,)
    assert {p.key: p.value for p in docker.properties}["hw_type"] == "bridge"
    assert {p.key: p.value for p in lo.properties}["hw_type"] == "loopback"
    assert {p.key: p.value for p in tun.properties}["duplex"] == "half"


@linux_sysfs_tree
def test_raw_privilege_from_capabilities(tree: Tree) -> None:
    linux_tree(tree, "0000000000002000")
    result = NetworkDiscovery(snapshot, tree.sysfs, "linux").scan()
    assert all(d.warnings == () for d in result.devices)


def test_raw_capability_parser_is_portable() -> None:
    assert has_raw_capability("CapEff:\t000001ffffffffff\n")
    assert not has_raw_capability("CapEff:\tzz\n") and not has_raw_capability("")


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_interfaces_outside_linux_have_no_sysfs_facts_or_raw_privilege_claim(
    platform: str,
) -> None:
    result = NetworkDiscovery(snapshot, platform=platform).scan()
    assert all(p.source == "psutil" for d in result.devices for p in d.properties)
    assert all("raw_frames" not in {p.key for p in d.properties} for d in result.devices)
    assert all(d.warnings == () for d in result.devices)


def test_family_names() -> None:
    assert family_name(socket.AF_INET) == "ipv4"
    assert family_name(socket.AF_INET6) == "ipv6"
    assert family_name(LINK) == "mac"
    assert family_name(-5) == ""


def test_local_addresses() -> None:
    result = LocalAddressDiscovery(ChannelKind.TCP_SERVER, snapshot, platform="win32").scan()
    assert result.kind is ChannelKind.TCP_SERVER
    names = [(d.system_name, d.description) for d in result.devices]
    assert names == [
        ("0.0.0.0", ""),
        ("::", ""),
        ("192.0.2.15", "eth0"),
        ("fe80::1", "eth0"),
        ("127.0.0.1", "lo"),
    ]
    assert result.devices[0].keys == (endpoint_key("0.0.0.0", None),)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("example.org:502", ("example.org", 502)),
        ("[::1]:80", ("::1", 80)),
        ("10.0.0.1:0", None),
        ("host:70000", None),
        ("host", None),
        ("", None),
        (" a b:1", None),
    ],
)
def test_parse_endpoint(text: str, expected: tuple[str, int] | None) -> None:
    assert parse_endpoint(text) == expected


def test_saved_endpoints() -> None:
    saved = endpoint_key("192.0.2.7", 502)
    reg = AliasRegistry().with_alias(ChannelKind.TCP_CLIENT, saved, "PLC", Fingerprint(), 1)
    reg = reg.with_alias(ChannelKind.TCP_CLIENT, DeviceKey("path", "x"), "odd", Fingerprint(), 1)
    history = [endpoint_key("192.0.2.8", 23), saved, DeviceKey("path", "y")]
    result = EndpointDiscovery(
        ChannelKind.TCP_CLIENT, lambda: reg, lambda: history, lambda: 5
    ).scan()
    assert [d.system_name for d in result.devices] == ["192.0.2.7:502", "192.0.2.8:23"]
    assert [d.prop("list_source") for d in result.devices] == ["alias", "history"]
    assert result.t_ns == 5


def none() -> ModuleType:
    return ModuleType("none")


def test_factory_builds_every_type(tree: Tree) -> None:
    linux = build_discoveries(AliasRegistry, none, none, none, none, "linux", tree.sysfs)
    assert set(linux) == set(ChannelKind)
    assert type(linux[ChannelKind.USB]).__name__ == "LinuxUsbDiscovery"
    assert type(linux[ChannelKind.HID]).__name__ == "LinuxHidDiscovery"
    win = build_discoveries(AliasRegistry, none, none, none, none, "win32")
    assert type(win[ChannelKind.HID]).__name__ == "HidapiDiscovery"
    assert all(k == d.kind for k, d in linux.items())


class FakeDiscovery:
    def __init__(
        self, kind: ChannelKind, *, fail: bool = False, block: threading.Event | None = None
    ):
        self.kind = kind
        self.calls = 0
        self.fail = fail
        self.block = block

    def scan(self) -> ScanResult:
        self.calls += 1
        if self.block is not None:
            self.block.wait(5)
        if self.fail:
            raise RuntimeError("boom")
        return ScanResult(self.kind, (), (), self.calls)


class RacyWake(threading.Event):
    """Inject the panel-show call at the empty-poll wake clear."""

    def __init__(self, poller: DiscoveryPoller, kind: ChannelKind) -> None:
        super().__init__()
        self._poller = poller
        self._kind = kind
        self._armed = False
        self.setter: threading.Thread | None = None

    def arm(self) -> None:
        self._armed = True

    def clear(self) -> None:
        if self._armed:
            self._armed = False
            if self._poller._lock.locked():
                self.setter = threading.Thread(
                    target=self._poller.set_active,
                    args=(frozenset({self._kind}),),
                    daemon=True,
                )
                self.setter.start()
            else:
                self._poller.set_active(frozenset({self._kind}))
        super().clear()


class IdleWait(Exception):
    pass


class IdleWake:
    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    def clear(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> bool:
        self.timeouts.append(timeout)
        raise IdleWait


def alive(poller: DiscoveryPoller) -> bool:
    return poller.running


def wait_for(cond: object, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():  # type: ignore[operator]
            return True
        time.sleep(0.005)
    return False


def test_panel_show_during_empty_clear_is_not_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    serial = FakeDiscovery(ChannelKind.SERIAL)
    poller = DiscoveryPoller({serial.kind: serial}, interval=60)
    wake = RacyWake(poller, serial.kind)
    monkeypatch.setattr(poller, "_wake", wake)
    poller.set_active(frozenset({serial.kind}))
    assert wait_for(lambda: serial.calls == 1)

    wake.arm()
    poller.set_active(frozenset())
    try:
        assert wait_for(lambda: serial.calls == 2, timeout=1.0), "the panel-show wake was lost"
    finally:
        poller.refresh()
        assert poller.stop(1.0)
        if wake.setter is not None:
            wake.setter.join(1.0)


def test_idle_poller_waits_without_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    serial = FakeDiscovery(ChannelKind.SERIAL)
    poller = DiscoveryPoller({serial.kind: serial})
    wake = IdleWake()
    monkeypatch.setattr(poller, "_wake", wake)

    with pytest.raises(IdleWait):
        poller._run()

    assert wake.timeouts == [None]


def test_poller_scans_active_types_and_refreshes() -> None:
    serial, usb = FakeDiscovery(ChannelKind.SERIAL), FakeDiscovery(ChannelKind.USB)
    poller = DiscoveryPoller({serial.kind: serial, usb.kind: usb}, interval=60)
    got: list[ScanResult] = []
    poller.set_listener(got.append)
    assert not alive(poller) and poller.kinds == {serial.kind, usb.kind}
    poller.set_active(frozenset({ChannelKind.SERIAL, ChannelKind.HID}))
    assert wait_for(lambda: len(got) == 1)
    assert alive(poller) and got[0].kind is ChannelKind.SERIAL
    poller.refresh()
    assert wait_for(lambda: len(got) == 2)
    poller.set_active(frozenset({ChannelKind.USB}))
    assert wait_for(lambda: any(r.kind is ChannelKind.USB for r in got))
    poller.set_active(frozenset())
    count = poller.scans
    poller.refresh()
    time.sleep(0.05)
    assert poller.scans in (count, count + 1)
    assert poller.stop(1.0)
    poller.set_active(frozenset({ChannelKind.SERIAL}))  # ignored after stop
    assert not alive(poller)


def test_poller_interval() -> None:
    serial = FakeDiscovery(ChannelKind.SERIAL)
    poller = DiscoveryPoller({serial.kind: serial}, interval=0.01)
    poller.set_active(frozenset({serial.kind}))
    assert wait_for(lambda: serial.calls >= 3)
    assert poller.stop(1.0)


def test_poller_survives_failures() -> None:
    bad = FakeDiscovery(ChannelKind.SERIAL, fail=True)
    poller = DiscoveryPoller({bad.kind: bad}, interval=0.01, clock=lambda: 7)
    got: list[ScanResult] = []

    def listener(result: ScanResult) -> None:
        got.append(result)
        raise ValueError("listener bug")

    poller.set_listener(listener)
    poller.set_active(frozenset({bad.kind}))
    assert wait_for(lambda: len(got) >= 2)
    assert got[0].errors == (ERROR_SCAN,) and got[0].details == ("RuntimeError",)
    assert poller.stop(1.0)


def test_stop_is_bounded_with_a_hanging_scan() -> None:
    release = threading.Event()
    stuck = FakeDiscovery(ChannelKind.SERIAL, block=release)
    poller = DiscoveryPoller({stuck.kind: stuck})
    got: list[ScanResult] = []
    poller.set_listener(got.append)
    poller.set_active(frozenset({stuck.kind}))
    assert wait_for(lambda: stuck.calls == 1)
    started = time.monotonic()
    assert not poller.stop(0.05)
    assert time.monotonic() - started < 1.0
    release.set()
    assert wait_for(lambda: not alive(poller))
    assert got == []  # no result is delivered after stop


def test_stop_without_start() -> None:
    assert DiscoveryPoller({}).stop()


def test_psutil_snapshot_uses_the_loader() -> None:
    fake = ModuleType("psutil")
    fake.AF_LINK = 17  # type: ignore[attr-defined]
    fake.net_if_addrs = lambda: {"lo": []}  # type: ignore[attr-defined]
    fake.net_if_stats = lambda: {}  # type: ignore[attr-defined]
    snap = psutil_snapshot(lambda: fake)()
    assert dict(snap.addrs) == {"lo": []} and dict(snap.stats) == {}
    assert snap.link_family == 17


def test_windows_psutil_link_family_keeps_mac_identity_across_rename() -> None:
    def scan(name: str) -> DeviceInfo:
        fake = ModuleType("psutil")
        fake.AF_LINK = -1  # type: ignore[attr-defined]
        fake.net_if_addrs = lambda: {  # type: ignore[attr-defined]
            name: [Addr(-1, "10-FF-E0-F4-63-BE", None, None, None)]
        }
        fake.net_if_stats = lambda: {name: Stats(True, 2, 100, 1500, "up")}  # type: ignore[attr-defined]
        snap = psutil_snapshot(lambda: fake)()
        return NetworkDiscovery(lambda: snap, platform="win32").scan().devices[0]

    first = scan("Ethernet")
    renamed = scan("Renamed by user")

    mac_key = DeviceKey("mac", "10:ff:e0:f4:63:be")
    assert first.keys[0] == renamed.keys[0] == mac_key
    assert first.keys[1] != renamed.keys[1]
    assert {p.key: p.value for p in first.properties}["mac"] == mac_key.value
