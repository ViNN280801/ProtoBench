"""Serial ports from pyserial ``list_ports.comports()``; Linux extras from sysfs and udev.

The port is never opened (A84): opening may toggle DTR and reset a board. On Linux the
driver name comes from the sysfs ``driver`` link and the persistent names from the udev
symlinks in ``/dev/serial/by-id`` and ``by-path``; access rights are checked with
``os.access``, which does not open the node.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from types import ModuleType
from typing import Protocol, cast

from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult, clean_text, usb_keys
from protobench.infrastructure.discovery.common import PropList, hex4, timed_scan
from protobench.infrastructure.discovery.sysfs import Sysfs
from protobench.infrastructure.discovery.usb_ids import UsbIds

SOURCE = "pyserial"
WARNING_NO_ACCESS = "devices.warning.no_access"

_LOCATION = re.compile(r"^(?P<port>[^:]+)(?::(?P<config>[\w]+)\.(?P<interface>\d+))?$")


class PortInfo(Protocol):
    """The attributes of pyserial ``ListPortInfo`` that are read (3.5)."""

    device: str
    name: str | None
    description: str | None
    hwid: str | None
    vid: int | None
    pid: int | None
    serial_number: str | None
    location: str | None
    manufacturer: str | None
    product: str | None
    interface: str | None


def split_location(location: str) -> tuple[str, int | None]:
    """``1-2.3:1.0`` as (``1-2.3``, 0); Windows writes ``1-2.3:x.0``; else (text, None)."""
    match = _LOCATION.match(location.strip())
    if not match:
        return location.strip(), None
    number = match.group("interface")
    return match.group("port"), int(number) if number is not None else None


def can_open(path: str) -> bool:
    """Read and write rights on ``path`` (``os.access``: the node is not opened)."""
    return os.access(path, os.R_OK | os.W_OK)


def _na(value: object) -> str:
    text = clean_text(value)
    return "" if text.lower() == "n/a" else text


def pyserial_comports(load: Callable[[], ModuleType]) -> Callable[[], Iterable[PortInfo]]:
    """``list_ports.comports`` of pyserial, imported by ``load`` on the first scan."""

    def comports() -> Iterable[PortInfo]:
        return cast(Iterable[PortInfo], load().comports())

    return comports


class SerialDiscovery:
    """Lists serial ports with every attribute pyserial and the OS give."""

    def __init__(
        self,
        comports: Callable[[], Iterable[PortInfo]],
        sysfs: Sysfs | None = None,
        usb_ids: UsbIds | None = None,
        platform: str = sys.platform,
        access: Callable[[str], bool] | None = None,
    ) -> None:
        self._comports = comports
        self._sysfs = sysfs or Sysfs()
        self._ids = usb_ids or UsbIds()
        self._linux = platform.startswith("linux")
        self._access = access or can_open

    @property
    def kind(self) -> ChannelKind:
        return ChannelKind.SERIAL

    def scan(self) -> ScanResult:
        return timed_scan(self.kind, self._scan)

    def _scan(self) -> tuple[list[DeviceInfo], list[str]]:
        return [self.describe(port) for port in self._comports()], []

    def describe(self, port: PortInfo) -> DeviceInfo:
        """One pyserial port as a record."""
        device = clean_text(port.device)
        location = _na(port.location)
        usb_port, interface = split_location(location) if location else ("", None)
        serial = _na(port.serial_number)
        props = PropList(SOURCE)
        props.add("identity", "device", device)
        props.add("identity", "name", _na(port.name))
        props.add("identity", "description", _na(port.description))
        props.add("identity", "hwid", _na(port.hwid))
        props.add("identity", "vid", hex4(port.vid))
        props.add("identity", "pid", hex4(port.pid))
        props.add("identity", "serial_number", serial)
        props.add("identity", "manufacturer", _na(port.manufacturer))
        props.add("identity", "product", _na(port.product))
        props.add("identity", "interface_string", _na(port.interface))
        if port.vid is not None:
            props.add("identity", "vendor_name", self._ids.vendor(port.vid), source="usb.ids")
            if port.pid is not None:
                props.add(
                    "identity",
                    "product_name",
                    self._ids.product(port.vid, port.pid),
                    source="usb.ids",
                )
        props.add("location", "location", location)
        props.add("location", "usb_port", usb_port)
        props.add("location", "interface_number", "" if interface is None else str(interface))
        warnings: list[str] = []
        if self._linux:
            self._linux_props(props, port, device)
            if not self._access(device):
                warnings.append(WARNING_NO_ACCESS)
        description = _na(port.product) or _na(port.description)
        if description == device or description == _na(port.name):
            description = ""
        return DeviceInfo(
            kind=ChannelKind.SERIAL,
            keys=usb_keys(
                port.vid,
                port.pid,
                serial=serial,
                interface=interface,
                location=location,
                path=device,
            ),
            system_name=device,
            open_target=device,
            description=description,
            properties=props.items(),
            warnings=tuple(warnings),
        )

    def _linux_props(self, props: PropList, port: PortInfo, device: str) -> None:
        fs = self._sysfs
        subsystem = clean_text(getattr(port, "subsystem", None))
        device_path = clean_text(getattr(port, "device_path", None))
        props.add("system", "subsystem", subsystem, source="sysfs")
        props.add("system", "device_path", device_path, source="sysfs")
        props.add(
            "system", "usb_device_path", getattr(port, "usb_device_path", None), source="sysfs"
        )
        props.add(
            "system",
            "usb_interface_path",
            getattr(port, "usb_interface_path", None),
            source="sysfs",
        )
        if device_path:
            props.add(
                "system", "driver", fs.link_name(Path(device_path) / "driver"), source="sysfs"
            )
        node = fs.path(device)
        for folder, key in (("/dev/serial/by-id", "by_id"), ("/dev/serial/by-path", "by_path")):
            for name in fs.symlinks_to(fs.path(folder), node):
                props.add("system", key, f"{folder}/{name}", source="udev")
