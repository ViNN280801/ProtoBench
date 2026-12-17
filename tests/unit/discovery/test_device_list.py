"""The device list model: order, aliases, duplicates, absent devices, new marks (6.8)."""

from __future__ import annotations

import pytest

from protobench.application.devices.aliases import AliasRegistry, Fingerprint
from protobench.application.devices.device_list import DeviceListModel, natural_key
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, Prop, ScanResult, usb_keys

pytestmark = pytest.mark.unit

SERIAL = ChannelKind.SERIAL


def port(path: str, serial: str = "", location: str = "", vid: int | None = 0x0403) -> DeviceInfo:
    keys = usb_keys(
        vid,
        0x6001 if vid else None,
        serial=serial,
        interface=0 if vid else None,
        location=location,
        path=path,
    )
    return DeviceInfo(SERIAL, keys, path, path, "FT232R")


def scan(*devices: DeviceInfo, errors: tuple[str, ...] = ()) -> ScanResult:
    return ScanResult(SERIAL, devices, errors)


def test_present_in_natural_order_then_absent_by_last_seen() -> None:
    reg = AliasRegistry()
    reg = reg.with_alias(
        SERIAL, DeviceKey("path", "/dev/gone1"), "old", Fingerprint("/dev/gone1"), 10
    )
    reg = reg.with_alias(
        SERIAL, DeviceKey("path", "/dev/gone2"), "newer", Fingerprint("/dev/gone2"), 20
    )
    model = DeviceListModel(SERIAL)
    model.update(scan(port("/dev/ttyS10", vid=None), port("/dev/ttyS2", vid=None)), reg, 100)
    names = [(e.system_name, e.present, e.alias) for e in model.entries]
    assert names == [
        ("/dev/ttyS2", True, ""),
        ("/dev/ttyS10", True, ""),
        ("/dev/gone2", False, "newer"),
        ("/dev/gone1", False, "old"),
    ]
    absent = model.entries[2]
    assert absent.info is None and absent.last_seen == 20 and absent.description == ""
    assert absent.fingerprint == Fingerprint("/dev/gone2")


def test_alias_found_by_any_unique_key() -> None:
    dev = port("/dev/ttyUSB0", serial="A1", location="1-2:1.0")
    reg = AliasRegistry().with_alias(SERIAL, dev.keys[1], "Bench", Fingerprint(), 5)
    model = DeviceListModel(SERIAL)
    model.update(scan(dev), reg, 6)
    entry = model.entries[0]
    assert entry.alias == "Bench" and entry.key == dev.keys[1] and entry.can_rename
    assert entry.identity == f"location:{dev.keys[1].value}"
    assert model.find(entry.identity) is entry
    assert model.find("nothing") is None
    assert entry.last_seen == 5


def test_unaliased_device_uses_its_strongest_unique_key() -> None:
    dev = port("/dev/ttyUSB0", serial="A1", location="1-2:1.0")
    model = DeviceListModel(SERIAL)
    model.update(scan(dev), AliasRegistry(), 1)
    entry = model.entries[0]
    assert entry.key == dev.keys[0] and entry.alias == "" and not entry.duplicate
    assert entry.fingerprint == Fingerprint("/dev/ttyUSB0", "FT232R", "", "", "", "")


def test_shared_serial_moves_identity_to_location() -> None:
    a = port("/dev/ttyUSB0", serial="FIXED", location="1-2:1.0")
    b = port("/dev/ttyUSB1", serial="FIXED", location="1-3:1.0")
    model = DeviceListModel(SERIAL)
    model.update(scan(a, b), AliasRegistry(), 1)
    assert [e.key.tier for e in model.entries if e.key] == ["location", "location"]
    assert not any(e.duplicate for e in model.entries)


def test_alias_on_a_shared_key_is_shown_on_neither() -> None:
    a = port("/dev/ttyUSB0", serial="FIXED", location="1-2:1.0")
    b = port("/dev/ttyUSB1", serial="FIXED", location="1-3:1.0")
    reg = AliasRegistry().with_alias(SERIAL, a.keys[0], "Bench", Fingerprint(), 1)
    model = DeviceListModel(SERIAL)
    model.update(scan(a, b), reg, 2)
    assert [e.alias for e in model.entries] == ["", ""]
    assert all(e.duplicate and not e.can_rename for e in model.entries)
    assert all(e.present for e in model.entries)  # the record is not listed as absent


def test_device_without_keys_cannot_be_renamed() -> None:
    dev = DeviceInfo(ChannelKind.HID, (), "1234:5678 Pad", "path")
    model = DeviceListModel(ChannelKind.HID)
    model.update(ScanResult(ChannelKind.HID, (dev,)), AliasRegistry(), 1)
    entry = model.entries[0]
    assert entry.key is None and not entry.duplicate and not entry.can_rename
    assert entry.identity == "target:path"


def test_keyless_hid_collections_have_distinct_identities_and_usage_page_names() -> None:
    def collection(path: str, usage_page: str) -> DeviceInfo:
        return DeviceInfo(
            ChannelKind.HID,
            (),
            "2ea8:2203 RY Micro USB HID #1",
            path,
            properties=(Prop("hid", "usage_page", usage_page, "hidapi"),),
        )

    model = DeviceListModel(ChannelKind.HID)
    model.update(
        ScanResult(
            ChannelKind.HID,
            (collection("path-generic", "0x0001"), collection("path-vendor", "0xff00")),
        ),
        AliasRegistry(),
        1,
    )

    assert [entry.system_name for entry in model.entries] == [
        "2ea8:2203 RY Micro USB HID #1 0001",
        "2ea8:2203 RY Micro USB HID #1 ff00",
    ]
    assert [entry.identity for entry in model.entries] == [
        "target:path-generic",
        "target:path-vendor",
    ]
    assert model.find("target:path-vendor").info.open_target == "path-vendor"  # type: ignore[union-attr]


def test_new_mark_after_the_first_scan_expires() -> None:
    model = DeviceListModel(SERIAL, new_mark_seconds=30)
    first = port("/dev/ttyS0", vid=None)
    model.update(scan(first), AliasRegistry(), 100)
    assert not model.entries[0].is_new
    model.update(scan(first, port("/dev/ttyUSB0", serial="X")), AliasRegistry(), 101)
    assert [e.is_new for e in model.entries] == [False, True]
    model.update(scan(first, port("/dev/ttyUSB0", serial="X")), AliasRegistry(), 131)
    assert [e.is_new for e in model.entries] == [False, False]


def test_errors_and_present_keys() -> None:
    dev = port("/dev/ttyUSB0", serial="A1")
    model = DeviceListModel(SERIAL)
    model.update(scan(dev, errors=("devices.error.scan_failed",)), AliasRegistry(), 1)
    assert model.errors == ("devices.error.scan_failed",)
    assert model.present_keys() == dev.keys
    assert model.kind is SERIAL


def test_scan_of_another_type_is_refused() -> None:
    with pytest.raises(ValueError):
        DeviceListModel(SERIAL).update(ScanResult(ChannelKind.USB), AliasRegistry(), 1)


def test_natural_key() -> None:
    assert sorted(["ttyS10", "ttyS2", "COM11", "com3"], key=natural_key) == [
        "com3",
        "COM11",
        "ttyS2",
        "ttyS10",
    ]
