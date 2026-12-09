"""Fake sysfs trees for the discovery tests, written into ``tmp_path``.

The trees copy the shape of the real Linux tree measured on the development PC (kernel
6.1, 2026-12-09): ``/sys/bus/usb/devices/<port>`` with attribute files, interface folders
``<port>:<config>.<n>`` and ``driver`` links; ``/sys/class/hidraw/hidrawN/device`` links
to the HID folder below the interface; ``/dev/serial/by-id`` links to the tty node.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path

import pytest

from protobench.infrastructure.discovery.sysfs import Sysfs


@dataclass
class Tree:
    """Helpers to write a fake root."""

    root: Path

    @property
    def sysfs(self) -> Sysfs:
        return Sysfs(self.root)

    def path(self, rel: str) -> Path:
        return self.root / rel.lstrip("/")

    def write(self, rel: str, text: str | bytes) -> Path:
        path = self.path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
        return path

    def attrs(self, rel: str, **values: str | bytes) -> Path:
        folder = self.path(rel)
        folder.mkdir(parents=True, exist_ok=True)
        for name, value in values.items():
            self.write(f"{rel}/{name}", value if isinstance(value, bytes) else f"{value}\n")
        return folder

    def link(self, rel: str, target: str) -> Path:
        """A symlink at ``rel`` pointing to ``target`` (relative or root-relative)."""
        path = self.path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        if target.startswith("/"):
            dest = self.path(target)
            dest.parent.mkdir(parents=True, exist_ok=True)
            target = os.path.relpath(dest, path.parent)
        os.symlink(target, path)
        return path

    def usb_device(
        self,
        port: str,
        vid: int,
        pid: int,
        *,
        manufacturer: str | None = None,
        product: str | None = None,
        serial: str | None = None,
        interfaces: tuple[tuple[int, str, str], ...] = ((0, "03", "usbhid"),),
        descriptors: bytes | None = None,
    ) -> str:
        """A USB device under a controller, its folder linked from ``/sys/bus/usb/devices``."""
        real = f"/sys/devices/pci0000:00/0000:00:14.0/usb1/{port}"
        values: dict[str, str | bytes] = {
            "idVendor": f"{vid:04x}",
            "idProduct": f"{pid:04x}",
            "busnum": port.split("-")[0],
            "devnum": "7",
            "speed": "12",
            "removable": "removable",
            "bConfigurationValue": "1",
            "bMaxPower": "100mA",
            "bcdDevice": "0100",
        }
        if manufacturer is not None:
            values["manufacturer"] = manufacturer
        if product is not None:
            values["product"] = product
        if serial is not None:
            values["serial"] = serial
        if descriptors is not None:
            values["descriptors"] = descriptors
        self.attrs(real, **values)
        for number, cls, driver in interfaces:
            intf = f"{real}/{port}:1.{number}"
            self.attrs(
                intf,
                bInterfaceNumber=f"{number:02x}",
                bInterfaceClass=cls,
                bInterfaceSubClass="00",
                bInterfaceProtocol="00",
                bAlternateSetting=" 0",
                bNumEndpoints="02",
            )
            self.link(f"{intf}/driver", f"/sys/bus/usb/drivers/{driver}")
        self.link(f"/sys/bus/usb/devices/{port}", real)
        return real

    def hidraw(
        self, node: str, usb_real: str | None, interface: int, uevent: str, report: bytes = b""
    ) -> str:
        """A ``hidraw`` node with its HID folder below a USB interface (or a virtual bus)."""
        base = (
            f"{usb_real}/{Path(usb_real).name}:1.{interface}"
            if usb_real
            else "/sys/devices/virtual/misc/uhid"
        )
        hid_dir = f"{base}/0003:2EA8:2203.000{interface + 1}"
        self.attrs(hid_dir, report_descriptor=report)
        self.write(f"{hid_dir}/uevent", uevent)
        self.attrs(f"{hid_dir}/hidraw/{node}")
        self.link(f"/sys/class/hidraw/{node}", f"{hid_dir}/hidraw/{node}")
        self.link(f"{hid_dir}/hidraw/{node}/device", hid_dir)
        self.write(f"/dev/{node}", "")
        return hid_dir


def descriptor_bytes(
    vid: int = 0x0403, pid: int = 0x6001, bcd_usb: int = 0x0200, endpoints: int = 2
) -> bytes:
    """A device descriptor and one configuration with one interface and bulk endpoints."""
    device = struct.pack(
        "<BBHBBBBHHHBBBB", 18, 1, bcd_usb, 0, 0, 0, 64, vid, pid, 0x0600, 1, 2, 3, 1
    )
    eps = b"".join(
        struct.pack("<BBBBHB", 7, 5, (0x81 if i % 2 == 0 else 0x02) + i // 2, 2, 64, 0)
        for i in range(endpoints)
    )
    intf = struct.pack("<BBBBBBBBB", 9, 4, 0, 0, endpoints, 0xFF, 0xFF, 0xFF, 2)
    total = 9 + len(intf) + len(eps)
    config = struct.pack("<BBHBBBBB", 9, 2, total, 1, 1, 0, 0x80, 45)
    return device + config + intf + eps


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path / "root")
