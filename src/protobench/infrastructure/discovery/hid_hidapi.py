"""USB HID devices from hidapi ``enumerate()`` (Windows and macOS).

On Windows hidapi reads the facts through SetupAPI and HidD calls on a handle without read
or write access. When strings are not cached, the HidD string calls may make the HID class
driver issue GET_DESCRIPTOR control requests. On macOS hidapi reads IOKit properties. On Linux
:mod:`.hid_linux` is used instead (the PyPI wheel's libusb backend opens devices).
The hidapi path depends on the backend and the OS: it is shown and used to open the device,
never as an alias key (architecture 6.8).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import ModuleType
from typing import cast

from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult, clean_text, usb_keys
from protobench.infrastructure.discovery.common import PropList, hex4, timed_scan

SOURCE = "hidapi"
WARNING_NO_KEY = "devices.warning.no_identity"
#: ``hid_bus_type`` of hidapi 0.14+ (not the Linux bus numbers).
BUS_TYPES = {1: "usb", 2: "bluetooth", 3: "i2c", 4: "spi"}


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class HidapiDiscovery:
    """Lists hidapi entries; ``load_hid`` returns the ``hid`` module (``protobench.lazy.hid``)."""

    def __init__(self, load_hid: Callable[[], ModuleType]) -> None:
        self._load = load_hid

    @property
    def kind(self) -> ChannelKind:
        return ChannelKind.HID

    def scan(self) -> ScanResult:
        return timed_scan(self.kind, self._scan)

    def _scan(self) -> tuple[list[DeviceInfo], list[str]]:
        module = self._load()
        entries = cast(list[Mapping[str, object]], module.enumerate(0, 0))
        return [self.describe(entry) for entry in entries], []

    @staticmethod
    def describe(entry: Mapping[str, object]) -> DeviceInfo:
        """One hidapi dictionary as a record."""
        vid = _int(entry.get("vendor_id"))
        pid = _int(entry.get("product_id"))
        interface = _int(entry.get("interface_number"))
        if interface is not None and interface < 0:
            interface = None
        raw = entry.get("path")
        path = clean_text(raw)
        if raw not in (path, path.encode("utf-8", errors="replace")) or not path.isprintable():
            path = ""
        serial = clean_text(entry.get("serial_number"))
        manufacturer = clean_text(entry.get("manufacturer_string"))
        product = clean_text(entry.get("product_string"))
        bus = _int(entry.get("bus_type"))
        usage_page = _int(entry.get("usage_page"))
        usage = _int(entry.get("usage"))
        release = _int(entry.get("release_number"))
        props = PropList(SOURCE)
        props.add("identity", "device", path)
        props.add("identity", "vid", hex4(vid))
        props.add("identity", "pid", hex4(pid))
        props.add("usb", "manufacturer", manufacturer)
        props.add("usb", "product", product)
        props.add("usb", "serial_number", serial)
        props.add("usb", "release_number", f"{release:04x}" if release is not None else "")
        props.add("usb", "interface_number", "" if interface is None else str(interface))
        if bus is not None:
            props.add("identity", "bus_type", BUS_TYPES.get(bus, str(bus)), enum=bus in BUS_TYPES)
        props.add("hid", "usage_page", f"0x{usage_page:04x}" if usage_page is not None else "")
        props.add("hid", "usage", f"0x{usage:04x}" if usage is not None else "")
        keys = usb_keys(vid, pid, serial=serial, interface=interface)
        name = product or f"{hex4(vid)}:{hex4(pid)}"
        suffix = f" #{interface}" if interface is not None else ""
        return DeviceInfo(
            kind=ChannelKind.HID,
            keys=keys,
            system_name=f"{hex4(vid)}:{hex4(pid)} {name}{suffix}",
            open_target=path,
            description=manufacturer,
            properties=props.items(),
            warnings=("usb.error.missing",) if not path else (() if keys else (WARNING_NO_KEY,)),
        )
