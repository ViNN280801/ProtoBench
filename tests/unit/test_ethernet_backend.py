"""All OS calls replaced with test doubles; no devices or network access."""

from __future__ import annotations

import ctypes
from typing import Any
from dataclasses import replace
from struct import pack
from threading import Event
from unittest.mock import Mock

import pytest

from protobench.domain.devices import DeviceInfo, ChannelKind, Prop, ScanResult, network_keys
from protobench.domain.ethernet import EthernetSettings, MAX_FRAME
from protobench.infrastructure.transports.ethernet import EthernetBackend, EthernetError
from protobench.infrastructure.transports.ethernet import linux, pcap

LOCAL = "00:10:20:30:40:50"
PEER = "02:00:00:00:00:01"
KIND = ChannelKind.ETHERNET
GUID = "{00000000-0000-0000-0000-000000000001}"
IFACE = DeviceInfo(
    KIND,
    network_keys(LOCAL, "test0"),
    "test0",
    "test0",
    properties=(Prop("identity", "mac", LOCAL, "fake"), Prop("state", "mtu", "1500", "fake")),
)
VALUE = EthernetSettings(destination=PEER, padding=False)
TX = bytes.fromhex("020000000001 001020304050 88b5") + b"test"
RX = TX[6:12] + TX[:6] + TX[12:]


def test_backend() -> None:
    driver = Mock()
    driver.send.return_value = len(TX)
    driver.receive.side_effect = [TX, RX, None]
    factory = Mock(return_value=driver)
    scan = Mock(return_value=ScanResult(KIND, (IFACE,)))
    backend = EthernetBackend(VALUE, IFACE, IFACE.keys[0], scan, "linux", factory)
    backend.open()
    factory.assert_called_once_with("linux", IFACE, False)
    assert backend.write(b"test", 1) == 4
    driver.send.assert_called_once_with(TX, 0.5)
    assert backend.transmitted_frame() == TX
    assert backend.endpoints() == (LOCAL, PEER)
    result = backend.read(65536, 1)
    assert result and result.data == b"test" and result.wire == RX
    assert backend.read(65536, 0) is None
    backend.cancel()
    backend.close()
    backend.close()
    driver.close.assert_called_once()


def test_linux_vlan() -> None:
    sock = Mock()
    sock.getsockname.return_value = ("test0", 3, 0, 1, bytes.fromhex("001020304050"))
    aux = pack("=IIIHHHH", 1 << 4, len(RX), len(RX), 0, 0, 0x1001, 0)
    sock.recvmsg.return_value = (RX, [(263, 8, aux)], 0, ("test0", 3, 0))
    driver = linux.Packet(IFACE, True, Mock(return_value=sock), lambda _: 3)
    sock.bind.assert_called_once_with(("test0", 3))
    sock.setsockopt.assert_any_call(263, 1, pack("=IHH8s", 3, 1, 0, b""))
    assert driver.receive(1) == RX[:12] + bytes.fromhex("8100 1001") + RX[12:]
    driver.close()


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_pcap(platform: str) -> None:
    api = Mock()
    api.pcap_open_live.return_value = 99
    api.pcap_datalink.return_value = 1
    api.pcap_setnonblock.return_value = 0
    api.pcap_sendpacket.return_value = 0
    api.pcap_next_ex.return_value = 0
    target = "\\Device\\NPF_" + GUID if platform == "win32" else "test0"
    driver = pcap.Pcap(platform, replace(IFACE, open_target=target), False, api)
    api.pcap_open_live.assert_called_once_with(target.encode(), MAX_FRAME, 0, 10, driver.error)
    assert driver.send(TX, 1) == len(TX)
    assert driver.receive(0) is None
    driver.close()
    api.pcap_close.assert_called_once_with(99)


@pytest.mark.parametrize("typed", [False, True])
@pytest.mark.parametrize("tagged", [False, True])
@pytest.mark.parametrize("scope", ["local", "custom", "broadcast", "multicast"])
def test_capture_and_reply(typed: bool, tagged: bool, scope: str) -> None:
    from protobench.application.exchange import Exchange
    from protobench.application.transport.delivery import SessionDelivery
    from protobench.infrastructure.transports.worker import ChannelWorker
    from protobench.infrastructure.transports.clock import PerfCounterClock
    from protobench.domain.transport import SendRequest, TransactionDone, SessionEvent
    from protobench.domain.model.protocol import Settings
    from protobench.domain.receive import ReceivePlan
    from protobench.infrastructure.pcapng import packet

    done = Event()
    release = Event()
    exchange = Exchange("device")
    exchange.configure(KIND, False)
    delivery = SessionDelivery(lambda _: None)
    responses: list[bytes | None] = []

    def observe(event: SessionEvent) -> None:
        exchange.post(event)
        if isinstance(event, TransactionDone):
            responses.append(event.response)
            done.set()

    delivery.observer = observe
    driver = Mock()
    driver.send.return_value = len(TX)
    local = "02:00:00:00:00:22" if scope == "custom" else LOCAL
    destination = {"broadcast": "ff:ff:ff:ff:ff:ff", "multicast": "01:00:00:00:00:01"}.get(
        scope, PEER
    )
    target = bytes.fromhex(destination.replace(":", ""))
    source = bytes.fromhex(local.replace(":", ""))
    recipient = target if destination != PEER else source
    tag = bytes.fromhex("8100 0001")
    suffix = (tag if tagged else b"") + TX[12:]
    value = replace(
        VALUE,
        promiscuous=True,
        source=local if scope == "custom" else "",
        destination=destination,
        receive_source=PEER,
        vlan=tagged,
        filter_type=False,
    )
    tx = target + source + suffix
    rx = recipient + TX[:6] + suffix
    driver.send.return_value = len(tx)
    replies = [
        bytes.fromhex("020000000099") + TX[:6] + suffix[:-4] + b"wrong",
        bytes.fromhex("010000000099") + TX[:6] + suffix[:-4] + b"wrong",
        recipient + TX[:6] + (b"" if tagged else tag) + TX[12:14] + b"wrong",
        rx,
    ]

    def receive(timeout: float) -> bytes | None:
        if replies:
            return replies.pop(0)
        release.wait(timeout)
        return None

    driver.receive.side_effect = receive
    backend = EthernetBackend(
        value,
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "linux",
        Mock(return_value=driver),
    )
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())
    plan = ReceivePlan(Settings(), message=True) if typed else None
    worker.submit(SendRequest(1, b"test", expect_response=True, timeout_ms=2000, receive=plan))
    worker.start()
    try:
        assert done.wait(3) and responses == [b"test"]
    finally:
        release.set()
        worker.close()
        assert worker.join(2)
    frames = [record for record in exchange.since(0).records if not record.event]
    assert [record.raw for record in frames] == [tx, rx]
    assert frames[1].local == recipient.hex(":")
    for record in frames:
        assert record.tx_ref == 1
        assert packet(record)[28 : 28 + len(record.raw)] == record.raw


def test_identity_race_and_permissions() -> None:
    changed = replace(IFACE, open_target="test1")
    factory = Mock()
    for options in (
        (),
        (IFACE, IFACE),
        (replace(IFACE, properties=()),),
        (replace(IFACE, warnings=("devices.warning.no_raw_privilege",)),),
    ):
        scan = Mock(return_value=ScanResult(KIND, options))
        backend = EthernetBackend(VALUE, IFACE, IFACE.keys[0], scan, "linux", factory)
        with pytest.raises(EthernetError):
            backend.open()
    factory.assert_not_called()
    before = ScanResult(KIND, (IFACE,))
    scan = Mock(side_effect=[before, ScanResult(KIND, (changed,))])
    backend = EthernetBackend(VALUE, IFACE, IFACE.keys[0], scan, "linux", factory)
    with pytest.raises(EthernetError, match="ethernet.error.missing"):
        backend.open()
    factory.return_value.close.assert_called_once()
    for platform in ("win32", "darwin", "linux"):
        denied = EthernetBackend(
            VALUE,
            IFACE,
            IFACE.keys[0],
            lambda: before,
            platform,
            Mock(side_effect=PermissionError()),
        )
        with pytest.raises(EthernetError, match="ethernet.error." + platform) as error:
            denied.open()
        assert error.value.permanent
    failed = EthernetBackend(
        VALUE, IFACE, IFACE.keys[0], lambda: before, "linux", Mock(side_effect=OSError())
    )
    with pytest.raises(EthernetError, match="ethernet.error.interface"):
        failed.open()
    with pytest.raises(EthernetError, match="ethernet.error.destination"):
        EthernetBackend(EthernetSettings(), IFACE, None, lambda: before, "linux", factory).open()
    with pytest.raises(EthernetError, match="ethernet.error.platform"):
        EthernetBackend(VALUE, IFACE, IFACE.keys[0], lambda: before, "foo", factory).open()


def test_driver_errors_and_cancel() -> None:
    from protobench.domain.network import RequestError
    from protobench.domain.transport import ControlOp

    driver = Mock()
    driver.send.side_effect = [0, OSError()]
    driver.receive.side_effect = [RX, TX, OSError()]
    backend = EthernetBackend(
        replace(VALUE, promiscuous=True),
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "linux",
        Mock(return_value=driver),
    )
    backend.open()
    with pytest.raises(RequestError):
        backend.write(bytes(1501), 1)
    for _ in range(2):
        with pytest.raises(EthernetError, match="ethernet.error.write"):
            backend.write(b"a", 1)
    with pytest.raises(EthernetError, match="ethernet.error.read"):
        backend.read(2, 1)
    assert backend.read(100, 0) is None
    with pytest.raises(EthernetError, match="ethernet.error.read"):
        backend.read(100, 1)
    backend.control(Mock(spec=ControlOp))
    backend.cancel()
    with pytest.raises(EthernetError, match="ethernet.error.missing"):
        backend.write(b"a", 1)
    assert backend.read(100, 1) is None
    backend.close()


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_pcap_abi_and_failures(platform: str) -> None:
    api = Mock()
    target = "\\Device\\NPF_" + GUID if platform == "win32" else "test0"
    info = replace(IFACE, open_target=target)
    with pytest.raises(EthernetError):
        pcap.Pcap(platform, replace(info, open_target="rpcap://other"), False, api)
    api.pcap_open_live.return_value = None
    with pytest.raises(EthernetError, match="ethernet.error." + platform):
        pcap.Pcap(platform, info, True, api)
    api.pcap_open_live.return_value = 97
    api.pcap_datalink.return_value = 0
    with pytest.raises(EthernetError):
        pcap.Pcap(platform, info, True, api)
    api.pcap_close.assert_called_once_with(97)
    api.pcap_datalink.return_value = 1
    api.pcap_setnonblock.return_value = 0
    api.pcap_sendpacket.return_value = -1
    driver = pcap.Pcap(platform, info, True, api)
    assert api.pcap_open_live.call_args.args[2] == 1
    with pytest.raises(EthernetError):
        driver.send(TX, 1)
    header = ctypes.create_string_buffer(32)
    body = ctypes.create_string_buffer(RX)
    offset = 8 if platform == "win32" else 16

    def next_frame(handle: int, head: Any, buf: Any) -> int:
        assert handle == 97
        ctypes.cast(head, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(header)
        ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(body)
        return 1

    api.pcap_next_ex.side_effect = next_frame
    ctypes.memmove(ctypes.addressof(header) + offset, pack("=II", len(RX), len(RX)), 8)
    assert driver.receive(0) == RX
    for size, original in ((1, 10), (MAX_FRAME + 1, MAX_FRAME + 1)):
        ctypes.memmove(ctypes.addressof(header) + offset, pack("=II", size, original), 8)
        with pytest.raises(EthernetError):
            driver.receive(0)
    api.pcap_next_ex.side_effect = None
    api.pcap_next_ex.return_value = -1
    with pytest.raises(EthernetError):
        driver.receive(0)
    driver.close()


def test_os_and_library_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.infrastructure.transports import ethernet
    from protobench.infrastructure.discovery import windows_network as windows
    from pathlib import Path
    from types import SimpleNamespace

    # The native factories can only use test doubles, even on a matching host OS.
    platform = SimpleNamespace(platform="other")
    for module in (windows, linux, pcap, ethernet):
        monkeypatch.setattr(module, "sys", platform)
    with pytest.raises(OSError):
        windows.npcap_path()
    with pytest.raises(OSError):
        windows.adapter_guid("test")
    with pytest.raises(EthernetError):
        linux.Packet(IFACE, False)
    with pytest.raises(EthernetError):
        pcap.Pcap("linux", IFACE, False)
    with pytest.raises(EthernetError):
        pcap.Pcap("darwin", IFACE, False)
    with pytest.raises(EthernetError):
        ethernet._open("linux", IFACE, False)
    api = Mock()
    loader = Mock(return_value=api)
    monkeypatch.setattr(
        pcap, "c", SimpleNamespace(CDLL=loader, create_string_buffer=ctypes.create_string_buffer)
    )
    monkeypatch.setattr(pcap, "npcap_path", lambda: Path("test") / "wpcap.dll")
    for name in ("win32", "darwin"):
        platform.platform = name
        info = replace(IFACE, open_target="\\Device\\NPF_" + GUID) if name == "win32" else IFACE
        api.pcap_open_live.return_value = 99
        api.pcap_datalink.return_value = 1
        api.pcap_setnonblock.return_value = 0
        driver = ethernet._open(name, info, False)
        assert api.pcap_open_live.restype is ctypes.c_void_p
        assert api.pcap_close.argtypes == [ctypes.c_void_p]
        driver.close()
    loader.side_effect = OSError()
    with pytest.raises(EthernetError):
        pcap.Pcap("darwin", IFACE, False)
    platform.platform = "linux"
    socket = Mock()
    socket.socket.return_value.getsockname.return_value = (
        "test0",
        3,
        0,
        1,
        bytes.fromhex("001020304050"),
    )
    socket.AF_PACKET = 17
    monkeypatch.setattr(linux, "socket", socket)
    ethernet._open("linux", IFACE, False).close()
    socket.socket.assert_called_once_with(17, socket.SOCK_RAW, 0)


def test_linux_truncation_direction_access() -> None:
    sock = Mock()
    sock.getsockname.return_value = ("test0", 3, 0, 1, bytes(6))
    with pytest.raises(EthernetError):
        linux.Packet(IFACE, False, Mock(return_value=sock))
    sock.close.assert_called_once()
    sock.getsockname.return_value = ("test0", 3, 0, 1, bytes.fromhex("001020304050"))
    driver = linux.Packet(IFACE, False, Mock(return_value=sock))
    sock.recvmsg.side_effect = [
        TimeoutError(),
        (RX, [], 32, ()),
        (TX, [], 0, ("", 0, 4)),
        (RX, [], 0, ("", 0, 0)),
    ]
    assert driver.receive(0) is None
    with pytest.raises(EthernetError):
        driver.receive(0)
    assert driver.receive(0) is None
    assert driver.receive(0) == RX
    sock.send.return_value = len(TX)
    assert driver.send(TX, 0.1) == len(TX)
    driver.close()


def test_adapter_guid_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from uuid import UUID
    from protobench.infrastructure.discovery import windows_network as windows
    from protobench.infrastructure.discovery.network import NetworkDiscovery, psutil_snapshot

    api = Mock()

    def write_guid(luid: object, address: Any) -> int:
        ctypes.memmove(address, UUID(GUID).bytes_le, 16)
        return 0

    api.ConvertInterfaceAliasToLuid.return_value = 0
    api.ConvertInterfaceLuidToGuid.side_effect = write_guid
    assert windows.adapter_guid("test0", api) == GUID
    api.ConvertInterfaceAliasToLuid.return_value = 1
    assert windows.adapter_guid("test0", api) == ""
    monkeypatch.setattr(windows, "adapter_guid", lambda _: GUID)
    monkeypatch.setattr(
        windows, "npcap_path", Mock(return_value=Mock(is_file=Mock(return_value=False)))
    )
    table = Mock(AF_LINK=17)
    table.net_if_addrs.return_value = {"test0": [SimpleNamespace(family=17, address=PEER)]}
    table.net_if_stats.return_value = {}
    discovery = NetworkDiscovery(psutil_snapshot(lambda: table, windows=True), platform="win32")
    (info,) = discovery.scan().devices
    assert info.keys == network_keys(PEER, GUID)
    assert info.open_target == "\\Device\\NPF_" + GUID
    assert info.warnings == ("devices.warning.no_npcap",)
    with pytest.raises(EthernetError, match="ethernet.error.driver"):
        EthernetBackend(VALUE, info, info.keys[0], discovery.scan, "win32", Mock()).open()


def test_windows_system_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from protobench.infrastructure.discovery import windows_network as windows

    api = Mock()

    def directory(folder: Any, length: int) -> int:
        folder.value = "System32"
        return len(folder.value)

    api.GetSystemDirectoryW.side_effect = directory
    api.ConvertInterfaceAliasToLuid.return_value = 1
    monkeypatch.setattr(windows, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        windows,
        "c",
        SimpleNamespace(
            WinDLL=Mock(return_value=api),
            create_unicode_buffer=ctypes.create_unicode_buffer,
            create_string_buffer=ctypes.create_string_buffer,
            c_wchar_p=ctypes.c_wchar_p,
            c_uint64=ctypes.c_uint64,
            byref=ctypes.byref,
        ),
    )
    assert windows.npcap_path().parts == ("System32", "Npcap", "wpcap.dll")
    assert windows.adapter_guid("test") == ""
    api.GetSystemDirectoryW.side_effect = None
    api.GetSystemDirectoryW.return_value = 0
    with pytest.raises(OSError):
        windows.npcap_path()


def test_auxiliary_vlan_is_not_inferred() -> None:
    sock = Mock()
    sock.getsockname.return_value = ("test0", 3, 0, 1, bytes.fromhex("001020304050"))
    driver = linux.Packet(IFACE, False, Mock(return_value=sock))
    sock.recvmsg.return_value = (RX, [(0, 0, b""), (263, 8, bytes(20))], 0, ("test0", 3, 0))
    assert driver.receive(0) == RX
    driver.close()


@pytest.mark.parametrize("stage", ["before", "during", "opened", "after"])
def test_cancel_during_lookup(stage: str) -> None:
    scans = 0

    def scan() -> ScanResult:
        nonlocal scans
        scans += 1
        if (stage == "during" and scans == 1) or (stage == "after" and scans == 2):
            backend.cancel()
        return ScanResult(KIND, (IFACE,))

    def acquire(*_args: object) -> Mock:
        if stage == "opened":
            backend.cancel()
        return driver

    driver = Mock()
    factory = Mock(side_effect=acquire)
    backend = EthernetBackend(VALUE, IFACE, IFACE.keys[0], scan, "linux", factory)
    if stage == "before":
        backend.cancel()
    with pytest.raises(EthernetError):
        backend.open()
    backend.close()
    assert scans == {"before": 0, "during": 1, "opened": 1, "after": 2}[stage]
    assert factory.call_count == driver.close.call_count == int(stage in ("opened", "after"))


@pytest.mark.parametrize("custom", [True, False])
def test_local_peer_refused_before_open(custom: bool) -> None:
    value = replace(VALUE, source=PEER) if custom else replace(VALUE, destination=LOCAL)
    factory = Mock()
    backend = EthernetBackend(
        value, IFACE, IFACE.keys[0], lambda: ScanResult(KIND, (IFACE,)), "linux", factory
    )
    with pytest.raises(EthernetError, match="ethernet.error.self"):
        backend.open()
    factory.assert_not_called()


@pytest.mark.parametrize("kind", [ChannelKind.TCP_SERVER, ChannelKind.UDP])
def test_ip_channels_ignore_ethernet_access(kind: ChannelKind) -> None:
    from protobench.application.devices.endpoints import merge_interface_identities

    interface = replace(
        IFACE, warnings=("devices.warning.no_npcap", "devices.warning.no_raw_privilege")
    )
    ip = DeviceInfo(
        kind, (), "test0", "test0", properties=(Prop("identity", "if_name", "test0", "fake"),)
    )
    merged = merge_interface_identities(ScanResult(kind, (ip,)), ScanResult(KIND, (interface,)))
    assert merged.devices[0].keys == IFACE.keys and not merged.devices[0].warnings


@pytest.mark.parametrize("action", ["expiry", "cancel", "close"])
def test_uncertain_pcap_write(action: str) -> None:
    from protobench.application.transport.delivery import SessionDelivery
    from protobench.domain.transport import SendRequest, TransactionDone, TxStatus, Tx
    from protobench.infrastructure.transports.worker import ChannelWorker
    from protobench.infrastructure.transports.clock import PerfCounterClock

    entered, release, closed = Event(), Event(), Event()

    def stalled(*args: object) -> int:
        entered.set()
        assert release.wait(4)
        return 0

    api = Mock()
    api.pcap_open_live.return_value = 81
    api.pcap_datalink.return_value = 1
    api.pcap_setnonblock.return_value = 0
    api.pcap_sendpacket.side_effect = stalled
    api.pcap_close.side_effect = lambda _: closed.set()
    driver = pcap.Pcap("darwin", IFACE, False, api)
    backend = EthernetBackend(
        VALUE,
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "darwin",
        Mock(return_value=driver),
    )
    events: list[object] = []
    delivery = SessionDelivery(lambda _: None)
    delivery.observer = events.append
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())
    worker.set_reconnect_enabled(True)
    worker.submit(
        SendRequest(
            1,
            b"test",
            expect_response=True,
            timeout_ms=50 if action == "expiry" else 3000,
            retries=2,
        )
    )
    worker.submit(SendRequest(2, b"next"))
    worker.start()
    try:
        assert entered.wait(1)
        if action == "cancel":
            worker.cancel(1)
        elif action == "close":
            worker.close()
        assert worker.join(0.35)
        one, two = [e for e in events if isinstance(e, TransactionDone)]
        assert one.status == (TxStatus.TIMEOUT if action == "expiry" else TxStatus.CANCELLED)
        assert two.status in (TxStatus.ERROR, TxStatus.CANCELLED)
        assert not closed.is_set()
        with pytest.raises(EthernetError):
            driver.receive(0)
        with pytest.raises(EthernetError):
            driver.send(TX, 1)
    finally:
        release.set()
        worker.close()
        assert worker.join(2)
        assert closed.wait(2)
    api.pcap_close.assert_called_once_with(81)
    api.pcap_sendpacket.assert_called_once_with(81, TX, len(TX))
    api.pcap_next_ex.assert_not_called()
    assert not any(isinstance(event, Tx) for event in events)


@pytest.mark.parametrize(
    "mode", ["idle", "split", "partial", "multiple", "idle_split", "idle_next", "idle_late"]
)
def test_ethernet_deferred_wire(mode: str) -> None:
    from unit.test_channel_session import FakeClock
    from unit.test_channel_worker import drain
    from protobench.application.transport.delivery import SessionDelivery
    from protobench.domain.model.protocol import Receive, Settings
    from protobench.domain.receive import ReceivePlan
    from protobench.domain.transport import Chunk, Frame, Rx, SendRequest, TransactionDone, TxStatus
    from protobench.infrastructure.transports.worker import ChannelWorker

    clock = FakeClock()
    driver = Mock()
    driver.send.return_value = len(TX)
    backend = EthernetBackend(
        VALUE,
        IFACE,
        IFACE.keys[0],
        lambda: ScanResult(KIND, (IFACE,)),
        "linux",
        Mock(return_value=driver),
    )
    backend.open()
    delivery = SessionDelivery(lambda _: None)
    worker = ChannelWorker(lambda: backend, delivery, clock)
    delim = (
        Receive("idle", gap_ms=5)
        if mode.startswith("idle")
        else Receive("terminator", terminator=b"!")
    )
    plan = ReceivePlan(Settings(receive=delim))
    request = SendRequest(41, b"test", expect_response=True, timeout_ms=20, receive=plan)
    worker._send_attempt(backend, request, 0, 1)
    data = [b"a"]
    if mode in ("split", "idle_split"):
        data.append(b"b!")
    if mode == "multiple":
        data = [b"a!b!c"]
    if mode == "idle_next":
        data.append(b"z")
    wires: list[bytes] = []
    times: list[int] = []
    for index, payload in enumerate(data):
        clock.now = (index + 1) * (7_000_000 if mode == "idle_next" else 1_000_000)
        if mode == "idle_late":
            clock.now = 18_000_000
        wires.append(RX[:14] + payload)
        times.append(clock.now)
        worker._receive(Chunk(payload, peer=PEER, wire=wires[-1]), clock.now, worker._active, LOCAL)
    clock.now = 20_000_000
    worker._expire_active(backend)
    events: list[object] = []
    drain(delivery, events)
    backend.close()
    rx = [e for e in events if isinstance(e, Rx)]
    assert [e.data for e in rx] == wires
    assert [e.t_ns for e in rx] == times
    (done,) = [e for e in events if isinstance(e, TransactionDone)]
    if mode in ("partial", "idle_late"):
        assert done.status == TxStatus.TIMEOUT and rx[0].matched_tx_id is None
    else:
        assert done.status == TxStatus.ANSWERED
        last = 0 if mode == "idle_next" else len(rx) - 1
        assert [e for e in rx if e.matched_tx_id == 41] == [rx[last]]
        assert done.received_at_ns == times[last]
        (logical,) = [e for e in events if isinstance(e, Frame) and e.matched_tx_id == 41]
        assert logical.received and logical.received.t_ns == logical.t_ns == times[last]
        assert done.response == (b"a!" if mode == "multiple" else b"".join(data[: last + 1]))
