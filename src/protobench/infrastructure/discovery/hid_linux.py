"""USB HID (and Bluetooth HID) devices on Linux from sysfs ``/sys/class/hidraw``.

The PyPI hidapi wheel uses its libusb backend on Linux, and its ``enumerate()`` opens every
USB device node to read strings and report descriptors (seen here: the ``/dev/bus/usb``
nodes change their times at each call, hidapi 0.16.0). sysfs gives the same facts without
opening anything (A84): ``uevent`` of the HID device, the world-readable
``report_descriptor`` and the parent USB interface and device folders.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult, usb_keys
from protobench.infrastructure.discovery.common import PropList, hex4, timed_scan
from protobench.infrastructure.discovery.serial_ports import WARNING_NO_ACCESS, can_open
from protobench.infrastructure.discovery.sysfs import Sysfs, parse_hex, parse_uevent
from protobench.infrastructure.discovery.usb_ids import UsbIds

SOURCE = "sysfs"
BUS_TYPES = {0x0003: "usb", 0x0005: "bluetooth", 0x0006: "virtual", 0x0018: "i2c"}

_HID_ID = re.compile(r"^([0-9A-Fa-f]{4,8}):([0-9A-Fa-f]{4,8}):([0-9A-Fa-f]{4,8})$")
_INTERFACE_DIR = re.compile(r"^(\d+-\d+(?:\.\d+)*):\d+\.(\d+)$")


def first_usage(descriptor: bytes) -> tuple[int, int] | None:
    """Usage page and usage of the first top-level collection of a report descriptor.

    Short items only (HID 1.11 section 6.2.2.2); a long item (``0xFE``) is skipped by its
    size. Returns ``None`` when no usage page precedes the first collection.
    """
    page: int | None = None
    usage: int | None = None
    i = 0
    while i < len(descriptor):
        prefix = descriptor[i]
        if prefix == 0xFE:
            if i + 1 >= len(descriptor):
                break
            i += 3 + descriptor[i + 1]
            continue
        size = (0, 1, 2, 4)[prefix & 0x03]
        if i + 1 + size > len(descriptor):
            break
        value = int.from_bytes(descriptor[i + 1 : i + 1 + size], "little")
        item_type, tag = (prefix >> 2) & 0x03, prefix >> 4
        if item_type == 1 and tag == 0:
            page = value & 0xFFFF
        elif item_type == 2 and tag == 0 and usage is None:
            usage = value
        elif item_type == 0 and tag == 0x0A:
            break
        i += 1 + size
    if usage is not None and usage > 0xFFFF:
        page, usage = usage >> 16, usage & 0xFFFF
    if page is None:
        return None
    return page, usage if usage is not None else 0


class LinuxHidDiscovery:
    """Lists ``hidraw`` nodes with the HID and USB facts sysfs gives."""

    def __init__(
        self,
        sysfs: Sysfs | None = None,
        usb_ids: UsbIds | None = None,
        access: Callable[[str], bool] | None = None,
    ) -> None:
        self._sysfs = sysfs or Sysfs()
        self._ids = usb_ids or UsbIds()
        self._access = access or can_open

    @property
    def kind(self) -> ChannelKind:
        return ChannelKind.HID

    def scan(self) -> ScanResult:
        return timed_scan(self.kind, self._scan)

    def _scan(self) -> tuple[list[DeviceInfo], list[str]]:
        base = self._sysfs.path("/sys/class/hidraw")
        found = [self.describe(entry) for entry in self._sysfs.children(base)]
        return [d for d in found if d is not None], []

    def describe(self, node: Path) -> DeviceInfo | None:
        """One ``hidraw`` entry as a record; ``None`` when its HID folder is unreadable."""
        fs = self._sysfs
        hid_dir = fs.resolve(node / "device")
        if hid_dir is None:
            return None
        event = parse_uevent(fs.lines(hid_dir / "uevent"))
        match = _HID_ID.match(event.get("HID_ID", ""))
        if not match:
            return None
        bus, vid, pid = (int(g, 16) for g in match.groups())
        vid &= 0xFFFF
        pid &= 0xFFFF
        dev_path = f"/dev/{node.name}"
        props = PropList(SOURCE)
        props.add("identity", "device", dev_path)
        props.add("identity", "vid", hex4(vid))
        props.add("identity", "pid", hex4(pid))
        props.add("identity", "hid_name", event.get("HID_NAME", ""))
        props.add("identity", "bus_type", BUS_TYPES.get(bus, f"{bus:04x}"), enum=bus in BUS_TYPES)
        props.add("identity", "vendor_name", self._ids.vendor(vid), source="usb.ids")
        props.add("identity", "product_name", self._ids.product(vid, pid), source="usb.ids")
        usage = first_usage(fs.binary(hid_dir / "report_descriptor"))
        if usage is not None:
            props.add("hid", "usage_page", f"0x{usage[0]:04x}")
            props.add("hid", "usage", f"0x{usage[1]:04x}")
        props.add("hid", "hid_phys", event.get("HID_PHYS", ""))
        props.add("hid", "driver", event.get("DRIVER", ""))
        props.add("system", "sysfs_path", str(hid_dir))
        serial = event.get("HID_UNIQ", "")
        manufacturer = product = ""
        interface: int | None = None
        location = ""
        intf = hid_dir.parent
        intf_match = _INTERFACE_DIR.match(intf.name)
        if intf_match:
            usb_dir = intf.parent
            interface = parse_hex(fs.text(intf / "bInterfaceNumber"))
            location = intf.name
            manufacturer = fs.text(usb_dir / "manufacturer")
            product = fs.text(usb_dir / "product")
            serial = fs.text(usb_dir / "serial") or serial
            props.add("usb", "manufacturer", manufacturer)
            props.add("usb", "product", product)
            props.add("usb", "serial_number", serial)
            props.add("usb", "release_number", fs.text(usb_dir / "bcdDevice"))
            props.add("usb", "interface_number", "" if interface is None else str(interface))
            props.add("usb", "usb_port", intf_match.group(1))
            props.add("usb", "interface_protocol", fs.text(intf / "bInterfaceProtocol"))
        else:
            props.add("identity", "serial_number", serial)
        warnings = () if self._access(str(fs.path(dev_path))) else (WARNING_NO_ACCESS,)
        name = product or event.get("HID_NAME", "") or f"{hex4(vid)}:{hex4(pid)}"
        suffix = f" #{interface}" if interface is not None else ""
        return DeviceInfo(
            kind=ChannelKind.HID,
            keys=usb_keys(
                vid, pid, serial=serial, interface=interface, location=location, path=dev_path
            ),
            system_name=f"{hex4(vid)}:{hex4(pid)} {name}{suffix}",
            open_target=dev_path,
            description=manufacturer or self._ids.vendor(vid),
            properties=props.items(),
            warnings=warnings,
        )
