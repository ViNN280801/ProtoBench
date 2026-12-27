"""Synthetic Ethernet frames and a fake pcap ABI. No interface or driver is opened."""

from __future__ import annotations

import ctypes as c
import socket
from dataclasses import replace
from ipaddress import ip_address
from pathlib import Path
from struct import pack
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind as Kind
from protobench.infrastructure import observation_network as network
from protobench.infrastructure.discovery.network import NetSnapshot

LOCAL, PEER = "02:00:00:00:00:11", "02:00:00:00:00:22"
HOST, DEVICE = "192.0.2.9", "192.0.2.12"
HOST6, DEVICE6 = "2001:db8::3", "2001:db8::4"
GUID = "{00000000-0000-0000-0000-000000000001}"
DATA = b"\x17\x03\x03\x00\x04\x00\x01\xab\xff"


def snapshot(up: bool = True) -> NetSnapshot:
    def address(family: int, addr: str, mask: str = "") -> Any:
        return SimpleNamespace(family=family, address=addr, netmask=mask, broadcast=None)

    return NetSnapshot(
        {
            "lab0": (
                address(987, LOCAL),
                address(socket.AF_INET, HOST, "255.255.255.0"),
                address(socket.AF_INET6, HOST6),
            )
        },
        {"lab0": Mock(isup=up)},
        987,
        {"lab0": GUID},
        True,
    )


def choice(local: str = HOST) -> str:
    return next(key for key, label in network.interfaces(snapshot=snapshot) if local in label)


def frame(kind: Kind, tx: bool, *, ipv6: bool = False, port: int = 4123) -> bytes:
    macs = (LOCAL, PEER) if tx else (PEER, LOCAL)
    header = bytes.fromhex((macs[1] + macs[0]).replace(":", ""))
    if kind == Kind.ETHERNET:
        return header + b"\x88\xb5" + DATA
    local, remote = (HOST6, DEVICE6) if ipv6 else (HOST, DEVICE)
    ips = (local, remote) if tx else (remote, local)
    addresses = b"".join(ip_address(ip).packed for ip in ips)
    ports = (port, 9000) if tx == (kind == Kind.TCP_SERVER) else (9000, port)
    if kind == Kind.UDP:
        proto = 17
        body = pack("!4H", *ports, 8 + len(DATA), 0) + DATA
    else:
        proto = 6
        body = pack("!2H8xB7x", *ports, 0x50) + DATA
    if ipv6:
        header += pack("!HIHBB", 0x86DD, 6 << 28, len(body), proto, 64)
    else:
        header += pack("!HBBHHHBBH", 0x0800, 0x45, 0, 20 + len(body), 0, 0, 64, proto, 0)
    return header + addresses + body


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Mock:
    driver = Mock()
    for name in (
        "set_promisc",
        "set_snaplen",
        "set_timeout",
        "activate",
        "setnonblock",
        "compile",
        "setfilter",
        "stats",
    ):
        getattr(driver, "pcap_" + name).return_value = 0
    driver.pcap_create.return_value = 9
    driver.pcap_datalink.return_value = 1
    driver.pcap_next_ex.return_value = -1
    monkeypatch.setattr(network, "_library", lambda: driver)
    return driver


def capture(
    api: Mock, kind: Kind, frames: list[bytes], *, ipv6: bool = False, short: bool = False
) -> list[Record]:
    records: list[Record] = []
    stop = Event()
    data = c.create_string_buffer(1000)
    head = network._Header()

    def receive(_handle: int, header: Any, body: Any) -> int:
        assert api.pcap_setfilter.called and records[0].event == "observation.ready"
        if not frames:
            stop.set()
            return 0
        raw = frames.pop(0)
        data.raw = raw
        head.seconds, head.micros = 50, 22
        head.captured, head.original = len(raw), len(raw) + int(short)
        header._obj.value = c.addressof(head)
        body._obj.value = c.addressof(data)
        return 1

    api.pcap_next_ex.side_effect = receive
    peer, port = (PEER, 0x88B5) if kind == Kind.ETHERNET else (DEVICE6 if ipv6 else DEVICE, 4123)
    network.run(
        kind, choice(HOST6 if ipv6 else HOST), peer, port, records.append, stop, snapshot=snapshot
    )
    return records


def test_selection_only_lists_active_local_addresses(api: Mock) -> None:
    assert len(network.interfaces(snapshot=snapshot)) == 2
    assert LOCAL in network.interfaces(snapshot=snapshot)[0][1]
    assert network.interfaces(snapshot=lambda: snapshot(False)) == ()
    assert not api.mock_calls


def test_no_bad_mac_or_bad_local_address_choices(api: Mock) -> None:
    snap = snapshot()
    mac, *ips = snap.addrs["lab0"]
    assert not network.interfaces(snapshot=lambda: replace(snap, addrs={"lab0": ips}))
    invalid = Mock(family=socket.AF_INET, address="127.0.0.1")
    mac_only = replace(snap, addrs={"lab0": (mac, invalid)})
    ((_, label),) = network.interfaces(snapshot=lambda: mac_only)
    assert "127.0.0.1" not in label
    assert not api.mock_calls


@pytest.mark.parametrize("kind", [Kind.TCP_CLIENT, Kind.TCP_SERVER, Kind.UDP, Kind.ETHERNET])
@pytest.mark.parametrize("ipv6", [False, True])
def test_filtered_bidirectional_frames(api: Mock, kind: Kind, ipv6: bool) -> None:
    tx, rx = (frame(kind, flag, ipv6=ipv6) for flag in (True, False))
    wrong = frame(kind, True, ipv6=ipv6, port=4124)
    if kind == Kind.ETHERNET:
        wrong = tx[:12] + b"\x88\xb6" + tx[14:]
    records = capture(api, kind, [tx, wrong, b"\xff" + tx[1:], rx, b"tiny"], ipv6=ipv6)
    assert [(r.seq, r.direction, r.raw) for r in records] == [
        (1, "event", b""),
        (2, "tx", tx),
        (3, "rx", rx),
    ]
    assert records[1].wall_ns == 50_000_022_000
    assert records[1].local == records[2].local and records[1].peer == records[2].peer
    api.pcap_set_promisc.assert_called_once_with(9, 0)
    api.pcap_setnonblock.assert_called_once()
    bpf = api.pcap_compile.call_args.args[2].decode()
    assert f"ether src {LOCAL}" in bpf and f"ether dst {LOCAL}" in bpf
    if kind == Kind.ETHERNET:
        assert PEER in bpf and "0x88b5" in bpf
    else:
        protocol = "udp" if kind == Kind.UDP else "tcp"
        assert f"{protocol} dst port 4123" in bpf and f"{protocol} src port 4123" in bpf
        assert (DEVICE6 if ipv6 else DEVICE) in bpf
    api.pcap_freecode.assert_called_once()
    api.pcap_close.assert_called_once_with(9)


@pytest.mark.parametrize(
    ("kind", "peer", "port"),
    [
        (Kind.TCP_SERVER, "any", 4),
        (Kind.TCP_SERVER, DEVICE + " or tcp", 4),
        (Kind.UDP, "0.0.0.0", 4),
        (Kind.UDP, "192.0.2.255", 4),
        (Kind.UDP, "224.0.0.1", 4),
        (Kind.TCP_CLIENT, "127.0.0.1", 4),
        (Kind.UDP, DEVICE6, 4),
        (Kind.UDP, DEVICE, 0),
        (Kind.UDP, HOST, 4),
        (Kind.TCP_CLIENT, DEVICE, 65536),
        (Kind.ETHERNET, PEER, 10),
        (Kind.ETHERNET, "ff:ff:ff:ff:ff:ff", 0x88B5),
        (Kind.ETHERNET, LOCAL, 0x88B5),
        (Kind.SERIAL, DEVICE, 4),
    ],
)
def test_invalid_selection_never_opens(api: Mock, kind: Kind, peer: str, port: int) -> None:
    with pytest.raises(ValueError):
        network.run(kind, choice(), peer, port, Mock(), Event(), snapshot=snapshot)
    assert not api.mock_calls


@pytest.mark.parametrize("failure", ["activate", "datalink", "compile", "setfilter", "setnonblock"])
def test_driver_failure_before_ready(api: Mock, failure: str) -> None:
    result = Mock()
    getattr(api, "pcap_" + failure).return_value = -8
    with pytest.raises(PermissionError if failure == "activate" else OSError):
        network.run(Kind.UDP, choice(), DEVICE, 4123, result, Event(), snapshot=snapshot)
    result.assert_not_called()
    api.pcap_next_ex.assert_not_called()
    api.pcap_close.assert_called_once_with(9)


def test_wrong_addresses_fragments_and_malformed_lengths(api: Mock) -> None:
    tx = frame(Kind.UDP, True)
    changed = [
        tx[:i] + bytes([v]) + tx[i + 1 :]
        for i, v in ((11, 77), (33, 1), (29, 2), (14, 0x43), (20, 0x20), (23, 6), (39, 1))
    ]
    assert len(capture(api, Kind.UDP, [*changed, tx[:-1]])) == 1


def test_report_driver_and_snaplen_loss(api: Mock) -> None:
    def dropped(_handle: int, stats: Any) -> int:
        stats[1], stats[2] = 3, 1
        return 0

    api.pcap_stats.side_effect = dropped
    records = capture(api, Kind.UDP, [frame(Kind.UDP, True)], short=True)
    assert all(r.event == "observation.lost" and not r.raw for r in records[1:])
    assert sum(int(dict(r.args)["count"]) for r in records[1:]) == 5


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_missing_driver_before_ready(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    load = network._load
    missing = Mock(side_effect=OSError("missing"))
    monkeypatch.setattr(network, "_load", lambda: load(platform))
    monkeypatch.setattr(network, "npcap_path", lambda: Path("fake") / "wpcap.dll")
    monkeypatch.setattr(c, "CDLL", missing)
    monkeypatch.setattr(Path, "is_file", lambda _: True)
    result = Mock()
    with pytest.raises(FileNotFoundError, match="pcap"):
        network.run(Kind.UDP, choice(), DEVICE, 4123, result, Event(), snapshot=snapshot)
    missing.assert_called_once()
    if platform == "win32":
        missing.assert_called_once_with(str(Path("fake") / "wpcap.dll"), winmode=0x900)
    result.assert_not_called()


def test_readonly_abi(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = Mock()
    monkeypatch.setattr(network, "_load", lambda: driver)
    network._library()
    assert driver.pcap_create.restype == c.c_void_p
    assert driver.pcap_close.restype is None
    assert not any("send" in name or "inject" in name for name in network._SIGNATURES)


@pytest.mark.parametrize("platform", ["linux", "unsupported"])
def test_no_system_library(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(Path, "is_file", lambda _: False)
    with pytest.raises(FileNotFoundError):
        network._load(platform)


def test_creation_failure_never_closes_invalid_handle(api: Mock) -> None:
    api.pcap_create.return_value = None
    with pytest.raises(OSError):
        network.run(Kind.UDP, choice(), DEVICE, 4123, Mock(), Event(), snapshot=snapshot)
    api.pcap_close.assert_not_called()


def test_cancel_during_setup(api: Mock) -> None:
    stop = Event()
    api.pcap_setfilter.side_effect = lambda *_: stop.set()
    receive = Mock()
    network.run(Kind.UDP, choice(), DEVICE, 4123, receive, stop, snapshot=snapshot)
    receive.assert_not_called()
    api.pcap_next_ex.assert_not_called()
    api.pcap_close.assert_called_once_with(9)


def test_statistics_error_closes_handle(api: Mock) -> None:
    api.pcap_stats.return_value = -1
    with pytest.raises(OSError, match="statistics"):
        capture(api, Kind.UDP, [])
    api.pcap_close.assert_called_once_with(9)


def test_linux_mac_only_and_no_pseudo_devices(api: Mock) -> None:
    snap = snapshot()
    names = ("lab0", "any", "lo", "rpcap://remote", "nflog", "a\0b")
    linux = replace(
        snap,
        guids=None,
        addrs={name: snap.addrs["lab0"][:1] for name in names},
        stats={name: snap.stats["lab0"] for name in names},
    )
    ((key, label),) = network.interfaces(snapshot=lambda: linux)
    assert "lab0" in label and LOCAL in label and HOST not in label
    with pytest.raises(ValueError):
        network.run(Kind.UDP, key, DEVICE, 4123, Mock(), Event(), snapshot=lambda: linux)
    assert not api.mock_calls
    stop = Event()
    network.run(
        Kind.ETHERNET, key, PEER, 0x88B5, lambda _: stop.set(), stop, snapshot=lambda: linux
    )
    assert api.pcap_create.call_args.args[0] == b"lab0"
    api.pcap_next_ex.assert_not_called()


def test_cancel_and_stale_selection_do_not_open(api: Mock) -> None:
    cancelled = Event()
    cancelled.set()
    network.run(Kind.UDP, choice(), DEVICE, 4123, Mock(), cancelled, snapshot=snapshot)
    with pytest.raises(ValueError):
        network.run(
            Kind.UDP, choice(), DEVICE, 4123, Mock(), Event(), snapshot=lambda: snapshot(False)
        )
    assert not api.mock_calls


def test_disconnect_after_start_stops_before_next_read(
    api: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    states = iter((snapshot(), snapshot(False)))
    clock = Mock(monotonic=Mock(side_effect=[0, 2]))
    monkeypatch.setattr(network, "time", clock)
    with pytest.raises(OSError, match="interface"):
        network.run(
            Kind.UDP, choice(), DEVICE, 4123, Mock(), Event(), snapshot=lambda: next(states)
        )
    api.pcap_next_ex.assert_not_called()
    api.pcap_close.assert_called_once_with(9)


@pytest.mark.parametrize("failure", ["set_snaplen", "set_promisc", "set_timeout", "next_ex"])
def test_configuration_and_read_errors_close_handle(api: Mock, failure: str) -> None:
    getattr(api, "pcap_" + failure).return_value = -1
    with pytest.raises(OSError):
        network.run(Kind.UDP, choice(), DEVICE, 4123, Mock(), Event(), snapshot=snapshot)
    api.pcap_close.assert_called_once_with(9)


def test_lost_count_is_incremental(api: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(network, "time", Mock(monotonic=Mock(side_effect=[0, 2, 2, 2])))

    def stats(_handle: int, counters: Any) -> int:
        counters[1] = 5 if api.pcap_next_ex.called else 3
        return 0

    api.pcap_stats.side_effect = stats
    records = capture(api, Kind.UDP, [frame(Kind.UDP, True)])
    assert [dict(r.args)["count"] for r in records if r.error] == ["3", "2"]


def test_idle_interval_reports_no_loss(api: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(network, "time", Mock(monotonic=Mock(side_effect=[0, 2, 2])))
    assert [r.event for r in capture(api, Kind.UDP, [])] == ["observation.ready"]
    assert api.pcap_stats.call_count == 2


@pytest.mark.parametrize("ipv6", [True, False])
def test_reject_all_prefixes_and_invalid_transport_headers(api: Mock, ipv6: bool) -> None:
    tx = frame(Kind.TCP_CLIENT, True, ipv6=ipv6)
    offset = (54 if ipv6 else 34) + 12
    invalid = [tx[:i] for i in range(1, len(tx))]
    invalid += [tx[:offset] + b"\xf0" + tx[offset + 1 :]]
    if ipv6:
        invalid += [tx[:20] + b"\x2c" + tx[21:]]
    assert len(capture(api, Kind.TCP_CLIENT, invalid, ipv6=ipv6)) == 1
