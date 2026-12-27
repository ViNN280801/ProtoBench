"""Worker-only USB and HID actions against controlled drivers."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from protobench.domain.devices import ChannelKind, DeviceInfo, Prop, ScanResult, usb_keys
from protobench.domain.network import RequestError
from protobench.domain.transport import Chunk
from protobench.domain.usb import UsbSettings, HidSettings
from protobench.infrastructure.transports.usb import UsbBackend, HidBackend, UsbError

INFO = DeviceInfo(
    ChannelKind.USB,
    usb_keys(1, 2, serial="f", location="3-4"),
    "fixture",
    "usb:3-4",
    properties=tuple(
        Prop("identity", k, v, "fixture")
        for k, v in {
            "vid": "0001",
            "pid": "0002",
            "serial_number": "f",
            "port_path": "3-4",
            "bus": "3",
            "address": "7",
        }.items()
    ),
)
HID = replace(INFO, kind=ChannelKind.HID, open_target="hidpath")


def generic(
    settings: UsbSettings, platform: str = "linux"
) -> tuple[UsbBackend, MagicMock, MagicMock]:
    usb = MagicMock()
    device = MagicMock(bus=3, port_numbers=(4,), address=7, serial_number="f")
    config = MagicMock(bConfigurationValue=2)
    intf = MagicMock(bInterfaceNumber=3, bAlternateSetting=4)
    intf.__iter__.return_value = [
        SimpleNamespace(bEndpointAddress=5, bmAttributes=2),
        SimpleNamespace(bEndpointAddress=134, bmAttributes=2),
    ]
    config.__iter__.return_value = [intf]
    device.__iter__.return_value = [config]
    device.get_active_configuration.return_value.bConfigurationValue = 2
    device.is_kernel_driver_active.return_value = settings.transfer != "control"
    device.ctrl_transfer.return_value = bytes([settings.configuration])
    usb.core.find.return_value = [device]
    return (
        UsbBackend(
            settings,
            INFO,
            lambda: ScanResult(INFO.kind, (INFO,)),
            platform,
            lambda: usb,
            lambda: 17,
        ),
        device,
        usb,
    )


SETTINGS = UsbSettings(
    configuration=2,
    interface=3,
    alternate=4,
    endpoint_out=5,
    endpoint_in=134,
    max_packet=100,
    timeout_ms=15,
    detach=True,
)


def test_bulk_transfer_releases_owned_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.infrastructure.transports.usb import generic as usb_module

    # Two calls can fall on the same clock tick. Adding 0.01 to this uptime
    # then subtracting the uptime rounds the 10 ms driver timeout up to 11.
    monkeypatch.setattr(usb_module, "time", SimpleNamespace(monotonic=lambda: 10000.0))
    backend, dev, usb = generic(SETTINGS)
    dev.read.return_value = [1, 3]
    dev.write.return_value = 2
    backend.open()
    usb.core.find.assert_called_once_with(find_all=True, backend=17, idVendor=1, idProduct=2)
    dev.set_configuration.assert_not_called()
    dev.detach_kernel_driver.assert_called_once_with(3)
    usb.util.claim_interface.assert_called_once_with(dev, 3)
    dev.set_interface_altsetting.assert_called_once_with(interface=3, alternate_setting=4)
    assert backend.read(256, 0.05) == Chunk(b"\x01\x03")
    dev.read.assert_called_once_with(134, 100, timeout=15)
    assert backend.write(b"ab", 0.01) == 2
    backend.close()
    dev.write.assert_called_once_with(5, b"ab", timeout=10)
    usb.util.release_interface.assert_called_once_with(dev, 3)
    dev.attach_kernel_driver.assert_called_once_with(3)
    usb.util.dispose_resources.assert_called_once_with(dev)


def test_control_transfer_only_on_request() -> None:
    cfg = replace(
        SETTINGS, transfer="control", request_type=0xC0, request=25, value=56, index=7, length=12
    )
    backend, dev, _ = generic(cfg)
    backend.open()
    assert backend.read(100, 0) is None
    assert not dev.ctrl_transfer.called
    dev.ctrl_transfer.return_value = [0xAB]
    assert backend.write(b"", 0.1) == 0
    dev.ctrl_transfer.assert_called_once_with(192, 25, 56, 7, 12, timeout=15)
    assert backend.read(100, 0) == Chunk(b"\xab")
    assert backend.read(100, 0) is None
    with pytest.raises(RequestError):
        backend.write(b"z", 0.1)
    backend.close()


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_report_id_and_padding(platform: str) -> None:
    hid = MagicMock()
    device = hid.device.return_value
    device.write.return_value = 5
    device.read.side_effect = [[3, 2, 3, 4, 5], [7, 2, 3, 4, 5], []]
    backend = HidBackend(
        HidSettings(report_id=7, report_length=4),
        HID,
        lambda: ScanResult(HID.kind, (HID,)),
        platform,
        lambda: hid,
    )
    backend.open()
    device.open_path.assert_called_once_with(b"hidpath")
    assert backend.write(b"ab", 1) == 2
    device.write.assert_called_once_with(b"\x07ab\0\0")
    assert backend.read(65536, 0.05) is None
    assert backend.read(65536, 0.05) == Chunk(bytes([2, 3, 4, 5]))
    assert backend.read(65536, 0.05) is None
    backend.close()
    device.close.assert_called_once()


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_detach_is_linux_only(platform: str) -> None:
    backend, dev, usb = generic(SETTINGS, platform)
    with pytest.raises(UsbError, match="usb.error.detach"):
        backend.open()
    assert not dev.mock_calls and not usb.mock_calls


@pytest.mark.parametrize(
    "failure,key",
    [
        (PermissionError(13, "denied"), "access"),
        (OSError(16, "busy"), "busy"),
        (FileNotFoundError(2, "gone"), "missing"),
        (TimeoutError(), "timeout"),
        (OSError(), "io"),
        (ImportError(), "library"),
    ],
)
def test_failed_claim_releases_driver(failure: Exception, key: str) -> None:
    backend, dev, usb = generic(SETTINGS)
    usb.util.claim_interface.side_effect = failure
    with pytest.raises(UsbError, match=f"usb.error.{key}"):
        backend.open()
    backend.close()
    dev.attach_kernel_driver.assert_called_once_with(3)
    usb.util.dispose_resources.assert_called_once_with(dev)
    usb.util.release_interface.assert_not_called()


def test_unconfigured_device_control_out() -> None:
    cfg = replace(SETTINGS, transfer="control", request_type=64, length=3)
    backend, dev, usb = generic(cfg)
    dev.get_active_configuration.side_effect = OSError(None, "Configuration not set")
    backend.open()
    dev.set_configuration.assert_called_once_with(2)
    dev.detach_kernel_driver.assert_not_called()
    with pytest.raises(RequestError, match="usb.error.length"):
        backend.write(b"x", 0.1)
    dev.ctrl_transfer.return_value = 3
    assert backend.write(b"abc", 1) == 3
    dev.ctrl_transfer.assert_called_once_with(64, 6, 256, 0, b"abc", timeout=15)
    backend.close()
    usb.util.dispose_resources.assert_called_once_with(dev)


def test_interrupt_validated_before_detach() -> None:
    backend, dev, _ = generic(replace(SETTINGS, transfer="interrupt"))
    with pytest.raises(UsbError, match="usb.error.endpoints"):
        backend.open()
    dev.detach_kernel_driver.assert_not_called()


def test_read_timeout_and_cancel() -> None:
    backend, dev, _ = generic(SETTINGS)
    backend.open()
    dev.read.side_effect = TimeoutError()
    assert backend.read(50, 0.1) is None
    dev.read.assert_called_once_with(134, 50, timeout=15)
    backend.cancel()
    with pytest.raises(UsbError, match="usb.error.cancelled"):
        backend.write(b"ab", 0.01)
    backend.close()


def test_feature_request_is_explicit() -> None:
    hid = MagicMock()
    dev = hid.device.return_value
    backend = HidBackend(
        HidSettings(report="feature", report_length=3),
        HID,
        lambda: ScanResult(HID.kind, (HID,)),
        "win32",
        lambda: hid,
    )
    backend.open()
    assert backend.read(8, 0) is None
    dev.get_feature_report.assert_not_called()
    dev.get_feature_report.return_value = [0, 1, 2, 3]
    assert backend.write(b"", 1) == 0
    dev.get_feature_report.assert_called_once_with(0, 4)
    assert backend.read(8, 0) == Chunk(b"\x01\x02\x03")
    dev.send_feature_report.return_value = 4
    assert backend.write(b"hi", 1) == 2
    dev.send_feature_report.assert_called_once_with(b"\0hi\0")
    with pytest.raises(RequestError):
        backend.write(b"toolong", 1)
    backend.close()


def test_location_selection_never_follows_a_shared_serial() -> None:
    moved = replace(INFO, keys=usb_keys(1, 2, serial="f", location="3-5"), open_target="usb:3-5")
    usb = MagicMock()
    backend = UsbBackend(
        SETTINGS,
        INFO,
        lambda: ScanResult(INFO.kind, (moved,)),
        "linux",
        lambda: usb,
        lambda: 17,
        key=INFO.keys[1],
    )
    with pytest.raises(UsbError, match="usb.error.missing"):
        backend.open()
    usb.core.find.assert_not_called()


@pytest.mark.parametrize("field,value", [("port_numbers", (5,)), ("serial_number", "g")])
def test_reused_address_is_not_claimed(field: str, value: object) -> None:
    backend, dev, usb = generic(SETTINGS)
    setattr(dev, field, value)
    with pytest.raises(UsbError, match="usb.error.missing"):
        backend.open()
    dev.detach_kernel_driver.assert_not_called()
    usb.util.claim_interface.assert_not_called()


def test_linux_hidraw(monkeypatch: pytest.MonkeyPatch) -> None:
    import struct
    import sys
    from protobench.infrastructure.transports.usb import hidraw

    info = replace(HID, open_target="/dev/hidraw42")
    io = MagicMock(O_RDWR=2, O_NONBLOCK=4, O_NOFOLLOW=8)
    io.open.return_value = 77
    io.write.return_value = 5

    def ioctl(fd: int, code: int, data: bytearray, mutate: bool) -> int:
        assert fd == 77 and mutate
        if code == 0x80084803:
            data[:] = struct.pack("=IHH", 3, 1, 2)
            return 0
        if code == 0xC0054807:
            assert data == b"\x03\0\0\0\0"
            data[1:] = b"read"
        else:
            assert code == 0xC0054806 and data == b"\x03test"
        return 5

    monkeypatch.setattr(hidraw, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(hidraw, "os", io)
    monkeypatch.setitem(sys.modules, "fcntl", MagicMock(ioctl=ioctl))
    poll = MagicMock()
    poll.select.side_effect = [([], [], [])] + [([77], [], [])] * 3
    monkeypatch.setattr(hidraw, "select", poll)
    io.read.side_effect = [BlockingIOError(), b"\3data", b""]
    for report in ("output", "feature"):
        backend = HidBackend(
            HidSettings(report, 3, 4),
            info,
            lambda: ScanResult(info.kind, (info,)),
            "linux",
            MagicMock(side_effect=AssertionError()),
        )
        backend.open()
        io.open.assert_called_with(info.open_target, 14)
        assert backend.write(b"test", 0.5) == 4
        if report == "output":
            io.write.assert_called_once_with(77, b"\3test")
            assert backend.read(100, 0.5) is None
            poll.select.assert_called_once_with([77], [], [], 0.1)
            assert backend.read(100, 0.5) is None
            assert backend.read(100, 0.5) == Chunk(b"data")
            with pytest.raises(UsbError, match="missing"):
                backend.read(100, 0.5)
        else:
            assert backend.write(b"", 1) == 0
            assert backend.read(100, 0) == Chunk(b"read")
        backend.close()
    assert io.close.call_count == 2
    with pytest.raises(UsbError, match="platform"):
        hidraw.Hidraw(replace(info, open_target="/dev/hidraw42/../file"))
    with pytest.raises(UsbError, match="missing"):
        hidraw.Hidraw(replace(info, properties=()))
    assert io.close.call_count == 3


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_non_linux_never_opens_hidraw(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    from protobench.infrastructure.transports.usb import hidraw

    monkeypatch.setattr(hidraw, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(hidraw, "os", None)
    with pytest.raises(UsbError, match="platform"):
        hidraw.Hidraw(replace(HID, open_target="/dev/hidraw42"))


@pytest.mark.parametrize(
    "reason", ["platform", "access", "winusb", "ambiguous", "moved", "scan", "malformed", "key"]
)
def test_invalid_target_never_opens(reason: str) -> None:
    from protobench.domain.devices import DeviceKey

    device = HID
    key = HID.keys[0]
    if reason == "access":
        device = replace(device, warnings=("devices.warning.no_access",))
    if reason == "winusb":
        device = replace(device, warnings=("usb.error.winusb",))
    if reason == "malformed":
        device = replace(device, properties=())
    if reason == "moved":
        device = replace(device, keys=())
    if reason == "key":
        key = DeviceKey("serial", "wrong")
    result = ScanResult(
        device.kind,
        (device, device) if reason == "ambiguous" else (device,),
        ("usb.error.io",) if reason == "scan" else (),
    )
    driver = MagicMock()
    backend = HidBackend(
        HidSettings(),
        HID,
        lambda: result,
        "unsupported" if reason == "platform" else "win32",
        driver,
        key=key,
    )
    with pytest.raises(UsbError):
        backend.open()
    driver.assert_not_called()


@pytest.mark.parametrize("report", ["input", "output", "feature"])
def test_report_errors_and_short_reads(report: str) -> None:
    driver = MagicMock()
    dev = driver.device.return_value
    dev.get_serial_number_string.return_value = "f"
    backend = HidBackend(
        HidSettings(report, 0, 2),
        HID,
        lambda: ScanResult(HID.kind, (HID,)),
        "win32",
        lambda: driver,
        key=HID.keys[0],
    )
    backend.open()
    assert backend.read(10, 0) is None
    with pytest.raises(RequestError):
        backend.write(b"x", 0)
    if report == "input":
        with pytest.raises(RequestError):
            backend.write(b"x", 1)
    else:
        dev.write.return_value = 1
        dev.send_feature_report.return_value = 1
        with pytest.raises(UsbError, match="partial"):
            backend.write(b"x", 1)
    if report == "feature":
        dev.get_feature_report.return_value = [2, 0, 0]
        with pytest.raises(UsbError, match="report_length"):
            backend.write(b"", 1)
    else:
        dev.read.side_effect = [b"\x00x", b"abc"]
        assert backend.read(8, 0.1) == Chunk(b"\x00x")
        with pytest.raises(UsbError, match="report_length"):
            backend.read(8, 0.1)
    backend.close()
    backend.close()
    dev.get_serial_number_string.return_value = "wrong"
    with pytest.raises(UsbError, match="missing"):
        backend.open()
    assert dev.close.call_count == 2


def test_bulk_invalid_and_cancelled_transfers() -> None:
    from protobench.domain.transport import ControlKind, ControlOp

    backend, dev, usb = generic(SETTINGS)
    dev.get_active_configuration.return_value.bConfigurationValue = 2
    dev.is_kernel_driver_active.return_value = False
    backend.open()
    assert backend.read(10, 0) is None
    dev.read.side_effect = FileNotFoundError(2, "unplugged")
    with pytest.raises(UsbError, match="missing"):
        backend.read(10, 1)
    with pytest.raises(RequestError, match="timeout"):
        backend.write(b"x", 0)
    with pytest.raises(RequestError, match="control"):
        backend.control(ControlOp(ControlKind.DTR))
    dev.write.return_value = 1
    with pytest.raises(UsbError, match="partial"):
        backend.write(b"xx", 1)
    backend.close()
    dev.get_active_configuration.side_effect = OSError("unplugged")
    with pytest.raises(UsbError, match="io"):
        backend.open()
    usb.core.find.return_value = []
    with pytest.raises(UsbError, match="missing"):
        backend.open()
    backend, dev, usb = generic(replace(SETTINGS, interface=33))
    with pytest.raises(UsbError, match="interface"):
        backend.open()
    backend, dev, usb = generic(replace(SETTINGS, detach=False), "win32")
    usb.util.claim_interface.side_effect = PermissionError("driver")
    with pytest.raises(UsbError, match="winusb"):
        backend.open()
    with pytest.raises(UsbError, match="library"):
        UsbBackend(
            SETTINGS,
            INFO,
            lambda: ScanResult(INFO.kind, (INFO,)),
            "linux",
            lambda: usb,
            lambda: None,
        ).open()


def test_driver_stuck_during_read_never_blocks_close() -> None:
    from threading import Event
    from protobench.application.transport.delivery import SessionDelivery
    from protobench.infrastructure.transports.worker import ChannelWorker
    from protobench.infrastructure.transports.clock import PerfCounterClock

    started, release = Event(), Event()
    backend, device, usb = generic(SETTINGS)

    def block(*args: object, **kwargs: object) -> None:
        started.set()
        release.wait(5)
        raise TimeoutError

    device.read.side_effect = block
    worker = ChannelWorker(lambda: backend, SessionDelivery(lambda _: None), PerfCounterClock())
    worker.start()
    try:
        assert started.wait(2)
        worker.close()
        assert backend.cancelled.is_set() and not worker.join(0.01)
    finally:
        release.set()
        assert worker.join(2)
    usb.util.dispose_resources.assert_called_once_with(device)


def test_hidraw_rechecks_identity_after_open(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.infrastructure.transports.usb import hid

    opened = MagicMock()
    monkeypatch.setattr(hid, "Hidraw", opened)
    info = replace(HID, open_target="/dev/hidraw1")
    moved = replace(info, open_target="/dev/hidraw2")
    scan = MagicMock(side_effect=[ScanResult(info.kind, (i,)) for i in (info, moved)])
    backend = HidBackend(HidSettings(), info, scan, "linux", MagicMock(), key=info.keys[0])
    with pytest.raises(UsbError, match="missing"):
        backend.open()
    opened.return_value.close.assert_called_once_with()


def test_interrupt_pair_preserves_transfer_boundaries() -> None:
    cfg = replace(SETTINGS, transfer="interrupt", alternate=0, detach=False)
    backend, dev, usb = generic(cfg)
    interface = next(iter(next(iter(dev))))
    interface.bAlternateSetting = 0
    for endpoint in interface:
        endpoint.bmAttributes = 3
    dev.read.side_effect = [b"a", b"bc"]
    dev.write.return_value = 2
    backend.open()
    try:
        assert backend.datagram
        assert backend.write(b"xy", 0.5) == 2
        dev.write.assert_called_once_with(cfg.endpoint_out, b"xy", timeout=cfg.timeout_ms)
        assert backend.read(128, 0.5) == Chunk(b"a")
        assert backend.read(128, 0.5) == Chunk(b"bc")
        dev.set_interface_altsetting.assert_not_called()
        dev.detach_kernel_driver.assert_not_called()
    finally:
        backend.close()
    usb.util.release_interface.assert_called_once_with(dev, cfg.interface)


def cached_usb_scan(
    *ports: int, serial: str = "ABC", manufacturer: str = "Maker", product: str = "Device"
) -> ScanResult:
    """Windows cache strings apply only when the model is unique on both sides."""
    from protobench.infrastructure.discovery.usb_cache import UsbStrings
    from protobench.infrastructure.discovery.usb_pyusb import PyusbDiscovery

    usb = MagicMock()
    usb.core.find.return_value = [
        SimpleNamespace(bus=3, port_numbers=(port,), address=address, idVendor=1, idProduct=2)
        for address, port in enumerate(ports, 7)
    ]
    strings = UsbStrings(1, 2, manufacturer, product, serial, "SetupAPI", "WinUSB")
    result = PyusbDiscovery(lambda: usb, strings=lambda: (strings,) * len(ports)).scan()
    assert not result.errors and len(result.devices) == len(ports)
    return result


@pytest.mark.parametrize("gain", [True, False])
@pytest.mark.parametrize("native", ["AbC", "different", ""])
def test_location_checks_serial_even_when_cache_changes(gain: bool, native: str) -> None:
    many, one = cached_usb_scan(4, 5), cached_usb_scan(4)
    before, after = (many, one) if gain else (one, many)
    selected = before.devices[0]
    key = selected.keys[-1]
    assert key.tier == "location"
    settings = replace(SETTINGS, detach=False)
    _, dev, usb = generic(settings)
    dev.serial_number = native
    backend = UsbBackend(
        settings, selected, lambda: after, "win32", lambda: usb, lambda: 17, key=key
    )
    assert backend.resolve().prop("serial_number") == "ABC"
    if native == "AbC":
        backend.open()
        backend.close()
        usb.util.claim_interface.assert_called_once_with(dev, settings.interface)
    else:
        with pytest.raises(UsbError, match="usb.error.missing"):
            backend.open()
        usb.util.claim_interface.assert_not_called()
    usb.util.dispose_resources.assert_called_once_with(dev)


def test_location_keeps_learned_metadata_and_rejects_conflicts() -> None:
    many = cached_usb_scan(4, 5)
    selected = many.devices[0]
    scan = MagicMock(return_value=cached_usb_scan(4))
    backend = UsbBackend(
        replace(SETTINGS, detach=False),
        selected,
        scan,
        "win32",
        MagicMock(),
        MagicMock(),
        key=selected.keys[0],
    )
    assert backend.resolve().prop("serial_number") == "ABC"
    scan.return_value = many
    assert backend.resolve().prop("serial_number") == "ABC"
    for conflict in (
        cached_usb_scan(4, serial="Other"),
        cached_usb_scan(4, manufacturer="Other"),
        cached_usb_scan(4, product="Other"),
        cached_usb_scan(4, 4),
        cached_usb_scan(5),
    ):
        scan.return_value = conflict
        with pytest.raises(UsbError, match="usb.error.missing"):
            backend.resolve()
