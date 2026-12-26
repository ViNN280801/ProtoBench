"""Builders for A3 USB and HID descriptor serial strings reaching the device combo tooltip."""

from __future__ import annotations

from typing import Any

from security.a3_widgets import markup_font_payload
from protobench.application.devices.device_list import DeviceEntry
from protobench.domain.devices import DeviceInfo
from protobench.infrastructure.discovery.hid_hidapi import HidapiDiscovery
from protobench.infrastructure.discovery.usb_cache import UsbStrings
from protobench.infrastructure.discovery.usb_pyusb import PyusbDiscovery


class FakePyusbDevice:
    idVendor = 0x1234
    idProduct = 0x5678
    bus = 1
    port_numbers = (1, 2)
    address = 5
    speed = 12
    bcdUSB = 0x0200
    bDeviceClass = 0
    bDeviceSubClass = 0
    bDeviceProtocol = 0
    bMaxPacketSize0 = 64
    bcdDevice = 0x0100
    bNumConfigurations = 0

    def __iter__(self) -> Any:
        return iter(())


def usb_serial_info(serial: str | None = None) -> DeviceInfo:
    cached = UsbStrings(
        0x1234, 0x5678, "SyntheticMfr", "SyntheticProd", serial or markup_font_payload(), "sysfs"
    )
    info = PyusbDiscovery.describe(FakePyusbDevice(), cached)
    assert info is not None
    return info


def hid_serial_info(serial: str | None = None) -> DeviceInfo:
    return HidapiDiscovery.describe(
        {
            "vendor_id": 0x1234,
            "product_id": 0x5678,
            "serial_number": serial or markup_font_payload(),
            "product_string": "SyntheticHidProd",
            "manufacturer_string": "SyntheticHidMfr",
            "path": "/dev/hidraw9",
            "interface_number": 0,
            "bus_type": 1,
        }
    )


def entry_for(info: DeviceInfo) -> DeviceEntry:
    key = info.keys[0] if info.keys else None
    return DeviceEntry(info.kind, key, info, None, True)
