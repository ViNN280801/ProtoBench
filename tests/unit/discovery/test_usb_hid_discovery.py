"""USB generic and HID enumeration: Linux sysfs trees, fake pyusb and hidapi modules."""

from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from support import linux_sysfs_tree

from protobench.domain.devices import ChannelKind
from protobench.infrastructure.discovery.common import ERROR_LIBRARY
from protobench.infrastructure.discovery.hid_hidapi import WARNING_NO_KEY, HidapiDiscovery
from protobench.infrastructure.discovery.hid_linux import LinuxHidDiscovery, first_usage
from protobench.infrastructure.discovery.serial_ports import WARNING_NO_ACCESS
from protobench.infrastructure.discovery.usb_descriptors import bcd_text, parse_descriptors
from protobench.infrastructure.discovery.usb_ids import UsbIds, parse_usb_ids
from protobench.infrastructure.discovery.usb_linux import LinuxUsbDiscovery
from protobench.infrastructure.discovery.usb_pyusb import WARNING_NO_STRINGS, PyusbDiscovery

from .conftest import Tree, descriptor_bytes

pytestmark = pytest.mark.unit

USB_IDS = (
    "# comment\n"
    "05e3  Genesys Logic, Inc.\n"
    "\t0608  Hub\n"
    "\t\t0001  interface line ignored\n"
    "2ea8  RY Micro\n"
    "C 09  Hub\n"
    "1234  after classes, not a vendor\n"
)
MOUSE_REPORT = bytes.fromhex("05010902a1010901a100")


def ids(tree: Tree) -> UsbIds:
    return UsbIds([tree.write("/usr/share/hwdata/usb.ids", USB_IDS), tree.path("/missing")])


def test_usb_ids_parser_and_lookup(tree: Tree) -> None:
    table = parse_usb_ids(USB_IDS.splitlines())
    assert set(table) == {0x05E3, 0x2EA8}
    names = ids(tree)
    assert names.vendor(0x05E3) == "Genesys Logic, Inc."
    assert names.product(0x05E3, 0x0608) == "Hub"
    assert names.product(0x2EA8, 1) == "" and names.vendor(0x1234) == ""
    assert names.source.endswith("usb.ids")
    assert UsbIds([tree.path("/none")]).vendor(1) == ""


def test_usb_ids_skips_a_huge_file(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    import protobench.infrastructure.discovery.usb_ids as module

    monkeypatch.setattr(module, "MAX_SIZE", 10)
    assert ids(tree).vendor(0x05E3) == ""


@linux_sysfs_tree
def test_linux_usb_device_with_descriptors(tree: Tree) -> None:
    tree.usb_device(
        "1-2",
        0x0403,
        0x6001,
        manufacturer="FTDI",
        product="FT232R USB UART",
        serial="A1B2C3",
        interfaces=((0, "ff", "ftdi_sio"),),
        descriptors=descriptor_bytes(),
    )
    tree.usb_device("1-9", 0x05E3, 0x0608, product=None, interfaces=((0, "09", "hub"),))
    tree.attrs("/sys/devices/pci0000:00/0000:00:14.0/usb1", idVendor="1d6b", idProduct="0002")
    tree.link("/sys/bus/usb/devices/usb1", "/sys/devices/pci0000:00/0000:00:14.0/usb1")
    tree.attrs("/sys/bus/usb/devices/1-2:1.0")  # interface entries are skipped
    tree.attrs("/sys/devices/pci0000:00/broken")
    tree.link("/sys/bus/usb/devices/3-1", "/sys/devices/pci0000:00/broken")
    result = LinuxUsbDiscovery(tree.sysfs, ids(tree)).scan()
    assert result.kind is ChannelKind.USB and result.errors == ()
    ftdi, hub = result.devices
    assert ftdi.system_name == "0403:6001 FT232R USB UART" and ftdi.description == "FTDI"
    assert [(k.tier, k.value) for k in ftdi.keys] == [
        ("serial", "usb:0403:6001:A1B2C3"),
        ("location", "usb:0403:6001@1-2"),
    ]
    assert ftdi.open_target == "usb:1-2"
    groups = {(p.group, p.key): p.value for p in ftdi.properties}
    assert groups[("descriptor", "bcd_usb")] == "2.00"
    assert groups[("descriptor", "max_packet0")] == "64"
    assert groups[("config:1", "max_power_ma")] == "90"
    assert groups[("config:1", "self_powered")] == "no"
    assert groups[("endpoint:0x81", "direction")] == "in"
    assert groups[("endpoint:0x02", "transfer")] == "bulk"
    assert groups[("interface:0", "driver")] == "ftdi_sio"
    assert groups[("interface:0", "num_endpoints")] == "2"
    assert groups[("location", "port_path")] == "1-2"
    assert hub.system_name == "05e3:0608 Hub" and hub.description == "Genesys Logic, Inc."
    assert [k.tier for k in hub.keys] == ["location"]


def test_descriptor_parser_edges() -> None:
    assert parse_descriptors(b"") is None
    assert parse_descriptors(b"\x12\x02" + bytes(16)) is None
    data = descriptor_bytes(bcd_usb=0x0320, endpoints=3)
    parsed = parse_descriptors(data)
    assert parsed is not None and parsed.vid == 0x0403
    assert len(parsed.configurations[0].interfaces[0].endpoints) == 3
    truncated = parse_descriptors(data[:-3])
    assert truncated is not None and len(truncated.configurations[0].interfaces[0].endpoints) == 2
    zero = parse_descriptors(data[:18] + b"\x00\x02")
    assert zero is not None and zero.configurations == []
    assert bcd_text(0x0110) == "1.10"


@linux_sysfs_tree
def test_linux_hid_nodes(tree: Tree) -> None:
    usb = tree.usb_device(
        "1-1",
        0x2EA8,
        0x2203,
        manufacturer="RY Micro    ",
        product="RY Micro USB HID",
        serial="RYMicro",
        interfaces=((0, "03", "usbhid"), (1, "03", "usbhid")),
    )
    uevent = (
        "DRIVER=hid-generic\nHID_ID=0003:00002EA8:00002203\nHID_NAME=RY Micro USB HID\n"
        "HID_PHYS=usb-0000:00:14.0-1/input0\nHID_UNIQ=RYMicro\nbad line\n"
    )
    tree.hidraw("hidraw0", usb, 0, uevent, MOUSE_REPORT)
    tree.hidraw("hidraw1", usb, 1, uevent.replace("input0", "input1"), b"")
    tree.hidraw(
        "hidraw7", None, 0, "HID_ID=0005:0000046D:0000B342\nHID_NAME=Keys\nHID_UNIQ=aa:bb\n"
    )
    tree.attrs("/sys/devices/virtual/x/hidraw/hidraw9")
    tree.link("/sys/class/hidraw/hidraw9", "/sys/devices/virtual/x/hidraw/hidraw9")
    tree.link("/sys/devices/virtual/x/hidraw/hidraw9/device", "/sys/devices/virtual/x")
    allowed = {str(tree.path("/dev/hidraw0"))}
    result = LinuxHidDiscovery(tree.sysfs, ids(tree), lambda p: p in allowed).scan()
    first, second, bt = result.devices
    assert first.system_name == "2ea8:2203 RY Micro USB HID #0"
    assert first.description == "RY Micro" and first.open_target == "/dev/hidraw0"
    assert [k.value for k in first.keys] == [
        "usb:2ea8:2203:RYMicro:if0",
        "usb:2ea8:2203@1-1:1.0",
        "/dev/hidraw0",
    ]
    props = {p.key: p.value for p in first.properties}
    assert (props["usage_page"], props["usage"]) == ("0x0001", "0x0002")
    assert props["bus_type"] == "usb" and props["driver"] == "hid-generic"
    assert props["vendor_name"] == "RY Micro" and first.warnings == ()
    assert "usage_page" not in {p.key for p in second.properties}
    assert second.warnings == (WARNING_NO_ACCESS,)
    assert bt.system_name == "046d:b342 Keys" and [k.tier for k in bt.keys] == ["serial", "path"]
    assert {p.key: p.value for p in bt.properties}["bus_type"] == "bluetooth"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (MOUSE_REPORT, (0x01, 0x02)),
        (bytes.fromhex("0600ff0901a101"), (0xFF00, 0x01)),
        (bytes.fromhex("0b02000100a101"), (0x01, 0x02)),  # extended usage with the page
        (bytes.fromhex("fe020000aa0501a101"), (0x01, 0)),  # long item skipped
        (bytes.fromhex("0901a101"), None),
        (b"", None),
        (bytes.fromhex("06"), None),
        (bytes.fromhex("fe"), None),
    ],
)
def test_first_usage(data: bytes, expected: tuple[int, int] | None) -> None:
    assert first_usage(data) == expected


def fake_module(name: str, **attrs: Any) -> ModuleType:
    module = ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def test_hidapi_entries() -> None:
    entries = [
        {
            "path": b"1-1:1.0",
            "vendor_id": 0x2EA8,
            "product_id": 0x2203,
            "serial_number": "RYMicro",
            "release_number": 342,
            "manufacturer_string": "RY Micro    ",
            "product_string": "RY Micro USB HID",
            "usage_page": 1,
            "usage": 2,
            "interface_number": 0,
            "bus_type": 1,
        },
        {
            "path": b"\\\\?\\HID#VID_05AC",
            "vendor_id": 0x05AC,
            "product_id": 0x024F,
            "serial_number": "",
            "release_number": None,
            "manufacturer_string": None,
            "product_string": "",
            "usage_page": None,
            "usage": None,
            "interface_number": -1,
            "bus_type": 99,
        },
    ]
    module = fake_module("hid", enumerate=lambda vid, pid: entries)
    first, second = HidapiDiscovery(lambda: module).scan().devices
    assert first.keys[0].value == "usb:2ea8:2203:RYMicro:if0" and len(first.keys) == 1
    assert first.open_target == "1-1:1.0" and first.warnings == ()
    props = {p.key: p.value for p in first.properties}
    assert props["release_number"] == "0156" and props["bus_type"] == "usb"
    assert second.keys == () and second.warnings == (WARNING_NO_KEY,)
    assert second.system_name == "05ac:024f 05ac:024f"
    assert {p.key: p.value for p in second.properties}["bus_type"] == "99"


def test_hidapi_missing_library() -> None:
    def load() -> ModuleType:
        raise ImportError("hid")

    assert HidapiDiscovery(load).scan().errors == (ERROR_LIBRARY,)


def usb_device(**overrides: Any) -> Any:
    ep_in = SimpleNamespace(bEndpointAddress=0x81, bmAttributes=2, wMaxPacketSize=512, bInterval=0)
    ep_out = SimpleNamespace(bEndpointAddress=0x02, bmAttributes=3, wMaxPacketSize=64, bInterval=1)

    class Intf(SimpleNamespace):
        def __iter__(self) -> Any:
            return iter([ep_in, ep_out])

    class Config(SimpleNamespace):
        def __iter__(self) -> Any:
            return iter(
                [
                    Intf(
                        bInterfaceNumber=0,
                        bInterfaceClass=0xFF,
                        bInterfaceSubClass=0,
                        bInterfaceProtocol=0,
                        bAlternateSetting=0,
                    )
                ]
            )

    class Dev(SimpleNamespace):
        def __iter__(self) -> Any:
            return iter([Config(bConfigurationValue=1, bmAttributes=0x80, bMaxPower=50)])

    fields: dict[str, Any] = dict(
        idVendor=0x0403,
        idProduct=0x6001,
        bus=1,
        port_numbers=(2, 3),
        address=9,
        speed=3,
        bcdUSB=0x0200,
        bDeviceClass=0,
        bDeviceSubClass=0,
        bDeviceProtocol=0,
        bMaxPacketSize0=64,
        bcdDevice=0x0600,
        bNumConfigurations=1,
    )
    fields.update(overrides)
    return Dev(**fields)


def test_pyusb_devices_without_strings() -> None:
    class Broken(SimpleNamespace):
        def __iter__(self) -> Any:
            raise OSError("no config")

    devices = [usb_device(), usb_device(idVendor=None), Broken(idVendor=1, idProduct=2, bus=None)]
    core = SimpleNamespace(find=lambda find_all, backend: iter(devices))
    module = fake_module("usb", core=core)
    first, broken = PyusbDiscovery(lambda: module).scan().devices
    assert [(k.tier, k.value) for k in first.keys] == [("location", "usb:0403:6001@1-2.3")]
    assert first.warnings == (WARNING_NO_STRINGS,) and first.open_target == "usb:1-2.3"
    props = {(p.group, p.key): p.value for p in first.properties}
    assert props[("location", "speed_mbit")] == "480"
    assert props[("config:1", "max_power_ma")] == "100"
    assert props[("endpoint:0x02", "transfer")] == "interrupt"
    assert props[("interface:0", "interface_class")] == "ff/00/00"
    assert broken.keys == () and broken.open_target == "usb:0001:0002"


def test_hidapi_entry_without_bus_type() -> None:
    info = HidapiDiscovery.describe({"vendor_id": 1, "product_id": 2, "path": b"p"})
    assert "bus_type" not in {p.key for p in info.properties}
    assert info.warnings == (WARNING_NO_KEY,)
