"""Serial port enumeration on fake pyserial output and a fake sysfs tree."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from support import linux_sysfs_tree

from protobench.infrastructure.discovery.common import ERROR_LIBRARY, ERROR_SCAN
from protobench.infrastructure.discovery.serial_ports import (
    WARNING_NO_ACCESS,
    SerialDiscovery,
    pyserial_comports,
    split_location,
)
from protobench.infrastructure.discovery.usb_ids import UsbIds

from .conftest import Tree

pytestmark = pytest.mark.unit


@dataclass
class FakePort:
    """The fields of pyserial 3.5 ``ListPortInfo`` (Linux adds the sysfs ones)."""

    device: str
    name: str | None = None
    description: str | None = "n/a"
    hwid: str | None = "n/a"
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None
    location: str | None = None
    manufacturer: str | None = None
    product: str | None = None
    interface: str | None = None
    subsystem: str | None = None
    device_path: str | None = None
    usb_device_path: str | None = None
    usb_interface_path: str | None = None


def ftdi(tree: Tree) -> FakePort:
    tty = tree.path("/sys/devices/pci0000:00/usb1/1-2/1-2.3:1.0/ttyUSB0")
    tree.attrs(str(tty.relative_to(tree.root)))
    tree.link(f"/{tty.relative_to(tree.root)}/driver", "/sys/bus/usb-serial/drivers/ftdi_sio")
    tree.write("/dev/ttyUSB0", "")
    tree.link("/dev/serial/by-id/usb-FTDI_FT232R_A1B2C3-if00-port0", "/dev/ttyUSB0")
    tree.link("/dev/serial/by-path/pci-0000:00:14.0-usb-0:2.3:1.0-port0", "/dev/ttyUSB0")
    return FakePort(
        device="/dev/ttyUSB0",
        name="ttyUSB0",
        description="FT232R USB UART - FT232R USB UART",
        hwid="USB VID:PID=0403:6001 SER=A1B2C3 LOCATION=1-2.3:1.0",
        vid=0x0403,
        pid=0x6001,
        serial_number="A1B2C3",
        location="1-2.3:1.0",
        manufacturer="FTDI",
        product="FT232R USB UART",
        interface=None,
        subsystem="usb-serial",
        device_path=str(tty),
        usb_device_path="/sys/devices/pci0000:00/usb1/1-2",
        usb_interface_path="/sys/devices/pci0000:00/usb1/1-2/1-2.3:1.0",
    )


def no_ids(tree: Tree) -> UsbIds:
    path = tree.write(
        "/usr/share/hwdata/usb.ids",
        "0403  Future Technology Devices International, Ltd\n\t6001  FT232 Serial (UART) IC\n",
    )
    return UsbIds([path])


@linux_sysfs_tree
def test_linux_usb_port_has_every_field(tree: Tree) -> None:
    disc = SerialDiscovery(lambda: [ftdi(tree)], tree.sysfs, no_ids(tree), "linux", lambda _p: True)
    result = disc.scan()
    assert result.errors == ()
    (info,) = result.devices
    assert info.system_name == info.open_target == "/dev/ttyUSB0"
    assert info.description == "FT232R USB UART"
    assert [k.tier for k in info.keys] == ["serial", "location", "path"]
    assert info.keys[0].value == "usb:0403:6001:A1B2C3:if0"
    props = {p.key: p.value for p in info.properties}
    assert props["vid"] == "0403" and props["pid"] == "6001"
    assert props["driver"] == "ftdi_sio"
    assert props["usb_port"] == "1-2.3" and props["interface_number"] == "0"
    assert props["by_id"] == "/dev/serial/by-id/usb-FTDI_FT232R_A1B2C3-if00-port0"
    assert props["by_path"].startswith("/dev/serial/by-path/pci-")
    assert props["vendor_name"].startswith("Future Technology")
    assert props["product_name"] == "FT232 Serial (UART) IC"
    assert props["subsystem"] == "usb-serial"
    assert "hwid" in props and "interface_string" not in props
    assert info.warnings == ()


@linux_sysfs_tree
def test_built_in_port_and_access_warning(tree: Tree) -> None:
    port = FakePort(
        "/dev/ttyS0",
        "ttyS0",
        "ttyS0",
        "PNP0501",
        subsystem="pnp",
        device_path=str(tree.path("/sys/devices/pnp0/00:01")),
    )
    tree.link("/sys/devices/pnp0/00:01/driver", "/sys/bus/pnp/drivers/serial")
    disc = SerialDiscovery(lambda: [port], tree.sysfs, UsbIds([]), "linux", lambda _p: False)
    (info,) = disc.scan().devices
    assert [k.tier for k in info.keys] == ["path"]
    assert info.description == ""  # the description only repeats the name
    assert info.warnings == (WARNING_NO_ACCESS,)
    props = {p.key: p.value for p in info.properties}
    assert props["driver"] == "serial" and props["hwid"] == "PNP0501"
    assert "vid" not in props and "by_id" not in props


def test_windows_port_skips_linux_facts() -> None:
    port = FakePort(
        "COM3",
        "COM3",
        "USB-SERIAL CH340 (COM3)",
        "USB VID:PID=1A86:7523 SER= LOCATION=1-4:x.0",
        vid=0x1A86,
        pid=0x7523,
        serial_number="",
        location="1-4:x.0",
    )
    disc = SerialDiscovery(lambda: [port], usb_ids=UsbIds([]), platform="win32")
    (info,) = disc.scan().devices
    assert [(k.tier, k.value) for k in info.keys] == [
        ("location", "usb:1a86:7523@1-4:x.0"),
        ("path", "COM3"),
    ]
    assert info.description == "USB-SERIAL CH340 (COM3)"
    assert not any(p.source == "sysfs" for p in info.properties)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1-2.3:1.0", ("1-2.3", 0)),
        ("1-4:x.2", ("1-4", 2)),
        ("1-4", ("1-4", None)),
        ("odd:text:here", ("odd:text:here", None)),
    ],
)
def test_split_location(text: str, expected: tuple[str, int | None]) -> None:
    assert split_location(text) == expected


def test_failing_backend_gives_an_error_result() -> None:
    def broken() -> list[FakePort]:
        raise OSError("no /sys")

    result = SerialDiscovery(broken, platform="win32").scan()
    assert result.errors == (ERROR_SCAN,) and result.details == ("OSError",)


def test_missing_library_is_named() -> None:
    def missing() -> list[FakePort]:
        raise ImportError("serial")

    assert SerialDiscovery(missing, platform="win32").scan().errors == (ERROR_LIBRARY,)


def test_pyserial_comports_uses_the_loader() -> None:
    from serial.tools import list_ports  # type: ignore[import-untyped]

    result = SerialDiscovery(
        pyserial_comports(lambda: list_ports), platform="win32", usb_ids=UsbIds([])
    ).scan()
    assert result.errors == ()


def test_vendor_without_product_and_linux_port_without_device_path(tree: Tree) -> None:
    port = FakePort("/dev/ttyACM0", "ttyACM0", vid=0x2341, pid=None, subsystem="usb")
    disc = SerialDiscovery(lambda: [port], tree.sysfs, no_ids(tree), "linux", lambda _p: True)
    (info,) = disc.scan().devices
    keys = {p.key for p in info.properties}
    assert "product_name" not in keys and "driver" not in keys
    assert [k.tier for k in info.keys] == ["path"]
