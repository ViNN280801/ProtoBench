"""USB generic devices on Linux from sysfs (``/sys/bus/usb/devices``), never opened (A84).

Root hubs (``usbN``) are the host controllers and are not listed; external hubs are.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult, usb_keys
from protobench.infrastructure.discovery.common import PropList, hex4, timed_scan
from protobench.infrastructure.discovery.serial_ports import WARNING_NO_ACCESS, can_open
from protobench.infrastructure.discovery.sysfs import Sysfs, parse_hex
from protobench.infrastructure.discovery.usb_descriptors import (
    DeviceDescriptor,
    bcd_text,
    parse_descriptors,
)
from protobench.infrastructure.discovery.usb_ids import UsbIds

_DEVICE_DIR = re.compile(r"^\d+-\d+(?:\.\d+)*$")
_INTERFACE_DIR = re.compile(r"^\d+-\d+(?:\.\d+)*:\d+\.\d+$")
_ENDPOINT_DIR = re.compile(r"^ep_[0-9a-f]{2}$")

SOURCE = "sysfs"


class LinuxUsbDiscovery:
    """Lists USB devices with descriptors, strings, drivers and endpoints from sysfs."""

    def __init__(
        self,
        sysfs: Sysfs | None = None,
        usb_ids: UsbIds | None = None,
        access: Callable[[str], bool] = can_open,
    ) -> None:
        self._access = access
        self._sysfs = sysfs or Sysfs()
        self._ids = usb_ids or UsbIds()

    @property
    def kind(self) -> ChannelKind:
        return ChannelKind.USB

    def scan(self) -> ScanResult:
        return timed_scan(self.kind, self._scan)

    def _scan(self) -> tuple[list[DeviceInfo], list[str]]:
        base = self._sysfs.path("/sys/bus/usb/devices")
        devices = [
            self.describe(entry)
            for entry in self._sysfs.children(base)
            if _DEVICE_DIR.match(entry.name)
        ]
        return [d for d in devices if d is not None], []

    def describe(self, folder: Path) -> DeviceInfo | None:
        """One device folder as a record; ``None`` when it has no ids."""
        fs = self._sysfs
        vid = parse_hex(fs.text(folder / "idVendor"))
        pid = parse_hex(fs.text(folder / "idProduct"))
        if vid is None or pid is None:
            return None
        manufacturer = fs.text(folder / "manufacturer")
        product = fs.text(folder / "product")
        serial = fs.text(folder / "serial")
        port = folder.name
        props = PropList(SOURCE)
        props.add("identity", "vid", hex4(vid))
        props.add("identity", "pid", hex4(pid))
        props.add("identity", "manufacturer", manufacturer)
        props.add("identity", "product", product)
        props.add("identity", "serial_number", serial)
        props.add("identity", "vendor_name", self._ids.vendor(vid), source="usb.ids")
        props.add("identity", "product_name", self._ids.product(vid, pid), source="usb.ids")
        bus, address = fs.text(folder / "busnum"), fs.text(folder / "devnum")
        warnings: tuple[str, ...] = ()
        if re.fullmatch("[0-9]{1,3}", bus) and re.fullmatch("[0-9]{1,3}", address):
            path = fs.path(f"/dev/bus/usb/{int(bus):03d}/{int(address):03d}")
            if not self._access(str(path)):
                warnings = (WARNING_NO_ACCESS,)
        props.add("location", "bus", bus)
        props.add("location", "port_path", port)
        props.add("location", "address", address)
        props.add("location", "speed_mbit", fs.text(folder / "speed"))
        props.add("location", "removable", fs.text(folder / "removable"), enum=True)
        props.add("location", "sysfs_path", str(fs.resolve(folder) or folder))
        props.add("configuration", "active_configuration", fs.text(folder / "bConfigurationValue"))
        props.add("configuration", "max_power", fs.text(folder / "bMaxPower"))
        descriptor = parse_descriptors(fs.binary(folder / "descriptors"))
        if descriptor is not None:
            self._descriptor_props(props, descriptor)
        self._interface_props(props, folder)
        name = product or self._ids.product(vid, pid) or f"{hex4(vid)}:{hex4(pid)}"
        return DeviceInfo(
            kind=ChannelKind.USB,
            keys=usb_keys(vid, pid, serial=serial, location=port),
            system_name=f"{hex4(vid)}:{hex4(pid)} {name}".strip(),
            open_target=f"usb:{port}",
            description=manufacturer or self._ids.vendor(vid),
            properties=props.items(),
            warnings=warnings,
        )

    @staticmethod
    def _descriptor_props(props: PropList, d: DeviceDescriptor) -> None:
        props.add("descriptor", "bcd_usb", bcd_text(d.bcd_usb))
        props.add("descriptor", "device_class", f"{d.cls:02x}/{d.subclass:02x}/{d.protocol:02x}")
        props.add("descriptor", "max_packet0", str(d.max_packet0))
        props.add("descriptor", "bcd_device", bcd_text(d.bcd_device))
        props.add("descriptor", "num_configurations", str(d.num_configurations))
        unit = 8 if d.bcd_usb >= 0x0300 else 2
        for config in d.configurations:
            group = f"config:{config.value}"
            props.add(group, "attributes", f"0x{config.attributes:02x}")
            props.add(group, "self_powered", bool(config.attributes & 0x40))
            props.add(group, "remote_wakeup", bool(config.attributes & 0x20))
            props.add(group, "max_power_ma", str(config.max_power_units * unit))
            for intf in config.interfaces:
                for ep in intf.endpoints:
                    egroup = f"endpoint:0x{ep.address:02x}"
                    props.add(egroup, "interface_number", str(intf.number))
                    props.add(egroup, "direction", ep.direction, enum=True)
                    props.add(egroup, "transfer", ep.transfer, enum=True)
                    props.add(egroup, "max_packet", str(ep.max_packet))
                    props.add(egroup, "interval", str(ep.interval))

    def _interface_props(self, props: PropList, folder: Path) -> None:
        fs = self._sysfs
        for entry in fs.children(folder):
            if not _INTERFACE_DIR.match(entry.name) or not entry.name.startswith(folder.name):
                continue
            number = parse_hex(fs.text(entry / "bInterfaceNumber"))
            group = f"interface:{number if number is not None else entry.name}"
            cls = fs.text(entry / "bInterfaceClass")
            sub = fs.text(entry / "bInterfaceSubClass")
            proto = fs.text(entry / "bInterfaceProtocol")
            props.add(group, "interface_class", f"{cls}/{sub}/{proto}" if cls else "")
            props.add(group, "alternate_setting", fs.text(entry / "bAlternateSetting"))
            endpoints = parse_hex(fs.text(entry / "bNumEndpoints"))
            props.add(group, "num_endpoints", str(endpoints) if endpoints is not None else "")
            props.add(group, "interface_string", fs.text(entry / "interface"))
            props.add(group, "driver", fs.link_name(entry / "driver"))
