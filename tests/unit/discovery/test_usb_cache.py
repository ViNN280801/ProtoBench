"""Cached OS properties can enrich only unambiguous USB records."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from support import linux_sysfs_tree

from protobench.infrastructure.discovery.usb_cache import (
    UsbStrings,
    cached_strings,
    setup_snapshot,
    iokit_snapshot,
)
from protobench.infrastructure.discovery.usb_linux import LinuxUsbDiscovery
from protobench.infrastructure.discovery.usb_pyusb import WARNING_NO_STRINGS, PyusbDiscovery

from .conftest import Tree
from .test_usb_hid_discovery import fake_module, usb_device, ids

pytestmark = pytest.mark.unit

STRINGS = UsbStrings(0x403, 0x6001, "Maker", "Instrument", "Q01", "SetupAPI", "WinUSB")


@pytest.mark.parametrize("count,entries", [(2, 1), (1, 2), (1, 0), (1, 1)])
def test_ambiguous_strings_are_never_guessed(count: int, entries: int) -> None:
    module = fake_module(
        "usb", core=SimpleNamespace(find=lambda **kw: [usb_device() for _ in range(count)])
    )
    devices = PyusbDiscovery(lambda: module, strings=lambda: (STRINGS,) * entries).scan().devices
    assert len(devices) == count
    for dev in devices:
        if count == entries == 1:
            assert dev.keys[0].value == "usb:0403:6001:Q01"
            assert dev.prop("product") == "Instrument" and dev.description == "Maker"
            assert dev.prop("driver") == "WinUSB" and not dev.warnings
        else:
            assert dev.warnings == (WARNING_NO_STRINGS,) and not dev.prop("serial_number")


@linux_sysfs_tree
def test_access_is_checked_without_open(tree: Tree) -> None:
    root = tree.usb_device("1-2", 0x403, 0x6001)
    tree.attrs(root, busnum="1", devnum="5")
    access = MagicMock(return_value=False)
    (info,) = LinuxUsbDiscovery(tree.sysfs, ids(tree), access).scan().devices
    assert info.warnings == ("devices.warning.no_access",)
    access.assert_called_once_with(str(tree.path("/dev/bus/usb/001/005")))


def test_wrong_os_does_not_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    for platform in ("linux", "darwin", "win32", "other"):
        assert cached_strings(platform) == ()


def test_setupapi_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ctypes.get_last_error", lambda: 259, raising=False)
    api = MagicMock()
    api.SetupDiGetClassDevsW.return_value = 42
    api.SetupDiEnumDeviceInfo.side_effect = [True, True, True, False]
    names = iter(
        [
            r"USB\VID_0403&PID_6001\Q01",
            r"USB\VID_0403&PID_6001&MI_00\Q01",
            r"USB\VID_0403&PID_6001\5&am",
        ]
    )

    def instance(handle: Any, device: Any, buffer: Any, *args: Any) -> bool:
        buffer.value = next(names)
        return True

    def prop(handle: Any, device: Any, key: Any, typ: Any, buffer: Any, *args: Any) -> bool:
        buffer.value = {0: "Instrument", 11: "Maker", 4: "WinUSB"}[key]
        return True

    api.SetupDiGetDeviceInstanceIdW.side_effect = instance
    api.SetupDiGetDeviceRegistryPropertyW.side_effect = prop
    assert setup_snapshot(api) == (
        STRINGS,
        UsbStrings(0x403, 0x6001, "Maker", "Instrument", "", "SetupAPI", "WinUSB"),
    )
    api.SetupDiDestroyDeviceInfoList.assert_called_once_with(42)


def test_iokit_snapshot() -> None:
    io, cf = MagicMock(), MagicMock()
    io.IOServiceMatching.return_value = 1
    io.IOServiceGetMatchingServices.return_value = 0
    io.IOIteratorNext.side_effect = [10, 0]
    cf.CFStringCreateWithCString.side_effect = lambda _, key, encoding: key
    io.IORegistryEntryCreateCFProperty.side_effect = lambda _, key, *args: key
    cf.CFGetTypeID.side_effect = lambda key: 1 if key.startswith(b"id") else 2
    cf.CFNumberGetTypeID.return_value = 1
    cf.CFStringGetTypeID.return_value = 2

    def number(key: Any, kind: Any, buf: Any) -> bool:
        buf._obj.value = 0x403 if key == b"idVendor" else 0x6001
        return True

    def string(key: Any, buf: Any, *args: Any) -> bool:
        buf.value = {
            b"USB Vendor Name": b"Maker",
            b"USB Product Name": b"Instrument",
            b"USB Serial Number": b"Q01",
        }[key]
        return True

    cf.CFNumberGetValue.side_effect = number
    cf.CFStringGetCString.side_effect = string
    assert iokit_snapshot(io, cf) == (
        UsbStrings(0x403, 0x6001, "Maker", "Instrument", "Q01", "IOKit"),
    )
    assert cf.CFRelease.call_count == 10 and io.IOObjectRelease.call_count == 2


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_unavailable_registry_libraries_are_optional(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    from protobench.infrastructure.discovery import usb_cache

    loader = MagicMock(side_effect=OSError())
    monkeypatch.setattr(usb_cache, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(usb_cache, "c", SimpleNamespace(WinDLL=loader, CDLL=loader))
    assert cached_strings(platform) == ()
    if platform == "win32":
        loader.assert_called_once_with("setupapi.dll", use_last_error=True, winmode=0x800)
    else:
        loader.assert_called_once_with("/System/Library/Frameworks/IOKit.framework/IOKit")


def test_setupapi_discards_partial_snapshot() -> None:
    api = MagicMock()
    api.SetupDiGetClassDevsW.return_value = None
    assert setup_snapshot(api) == ()
    api.SetupDiDestroyDeviceInfoList.assert_not_called()
    api.SetupDiGetClassDevsW.return_value = 42
    api.SetupDiEnumDeviceInfo.return_value = True
    api.SetupDiGetDeviceInstanceIdW.return_value = False
    assert setup_snapshot(api) == ()
    api.SetupDiDestroyDeviceInfoList.assert_called_once_with(42)


def test_only_incompatible_services_disable_generic_usb() -> None:
    from dataclasses import replace

    for driver in ("HidUsb", "USBSTOR", "usbccgp", "", "WinUSB"):
        info = PyusbDiscovery.describe(usb_device(), replace(STRINGS, driver=driver))
        assert info
        assert ("usb.error.winusb" in info.warnings) == (driver in ("HidUsb", "USBSTOR"))


@pytest.mark.parametrize("failure", ["match", "name", "property", "number", "string"])
def test_iokit_incomplete_snapshot_releases_acquired_resources(failure: str) -> None:
    io, cf = MagicMock(), MagicMock()
    io.IOServiceMatching.return_value = int(failure != "match")
    io.IOServiceGetMatchingServices.return_value = 0
    io.IOIteratorNext.side_effect = [10, 0]
    cf.CFStringCreateWithCString.return_value = int(failure != "name")
    io.IORegistryEntryCreateCFProperty.return_value = int(failure != "property")
    cf.CFGetTypeID.return_value = 1 if failure == "number" else 2
    cf.CFNumberGetTypeID.return_value = 1
    cf.CFStringGetTypeID.return_value = 2
    cf.CFNumberGetValue.return_value = False
    cf.CFStringGetCString.return_value = False
    assert iokit_snapshot(io, cf) == ()
    assert io.IOObjectRelease.call_count == (0 if failure == "match" else 2)
    expected = {"match": 0, "name": 0, "property": 2, "number": 4, "string": 4}
    assert cf.CFRelease.call_count == expected[failure]
