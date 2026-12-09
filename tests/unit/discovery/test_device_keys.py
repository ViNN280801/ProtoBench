"""Device records and the alias key tiers (A76, A82, UX97)."""

from __future__ import annotations

import pytest

from protobench.domain.devices import (
    ChannelKind,
    DeviceInfo,
    DeviceKey,
    Prop,
    clean_text,
    endpoint_key,
    is_global_mac,
    network_keys,
    normalise_mac,
    usable_serial,
    usb_keys,
)

pytestmark = pytest.mark.unit


def test_usb_keys_serial_then_location_then_path() -> None:
    keys = usb_keys(
        0x0403, 0x6001, serial="A1B2C3", interface=0, location="1-2.3:1.0", path="/dev/ttyUSB0"
    )
    assert [(k.tier, k.value) for k in keys] == [
        ("serial", "usb:0403:6001:A1B2C3:if0"),
        ("location", "usb:0403:6001@1-2.3:1.0"),
        ("path", "/dev/ttyUSB0"),
    ]


def test_usb_keys_without_serial_fall_back_to_location() -> None:
    keys = usb_keys(0x1A86, 0x7523, serial="", location="1-4:1.0", path="/dev/ttyUSB1")
    assert [k.tier for k in keys] == ["location", "path"]


@pytest.mark.parametrize(
    "serial", ["", "0", "00000000", "123456789", "N/A", "has space", chr(0x410)]
)
def test_placeholder_or_odd_serials_are_not_keys(serial: str) -> None:
    assert not usable_serial(serial)
    keys = usb_keys(1, 2, serial=serial, location="1-1")
    assert [k.tier for k in keys] == ["location"]


def test_built_in_port_has_only_a_path_key() -> None:
    assert usb_keys(None, None, path="/dev/ttyS0") == (DeviceKey("path", "/dev/ttyS0"),)


def test_device_without_interface_has_no_suffix() -> None:
    keys = usb_keys(0x2EA8, 0x2203, serial="RYMicro", location="1-1")
    assert keys[0].value == "usb:2ea8:2203:RYMicro"


@pytest.mark.parametrize(
    ("mac", "global_"),
    [
        ("10:ff:e0:f4:63:be", True),
        ("10-FF-E0-F4-63-BE", True),
        ("7e:ba:c6:aa:20:5f", False),  # docker bridge: locally administered
        ("82:ad:4e:5d:ed:e6", False),
        ("01:00:5e:00:00:01", False),  # multicast
        ("00:00:00:00:00:00", False),  # loopback
        ("not a mac", False),
        ("", False),
    ],
)
def test_global_mac_rule(mac: str, global_: bool) -> None:
    assert is_global_mac(mac) is global_


def test_network_keys() -> None:
    assert network_keys("10:FF:E0:F4:63:BE", "eth0") == (
        DeviceKey("mac", "10:ff:e0:f4:63:be"),
        DeviceKey("os_id", "eth0"),
    )
    assert network_keys("82:ad:4e:5d:ed:e6", "docker0") == (DeviceKey("os_id", "docker0"),)
    assert network_keys("", "") == ()


def test_normalise_mac() -> None:
    assert normalise_mac(" AA-BB-CC-DD-EE-FF ") == "aa:bb:cc:dd:ee:ff"
    assert normalise_mac("aa:bb:cc") == ""


def test_endpoint_key() -> None:
    assert endpoint_key("Example.ORG", 502) == DeviceKey("endpoint", "example.org:502")
    assert endpoint_key("0.0.0.0", None).value == "0.0.0.0"


@pytest.mark.parametrize("value", ["", "a\nb", "x" * 600])
def test_bad_key_values_are_refused(value: str) -> None:
    with pytest.raises(ValueError):
        DeviceKey("path", value)


def test_unknown_tier_is_refused() -> None:
    with pytest.raises(ValueError):
        DeviceKey("colour", "x")  # type: ignore[arg-type]


def test_keys_must_be_ordered() -> None:
    with pytest.raises(ValueError):
        DeviceInfo(
            ChannelKind.SERIAL,
            (DeviceKey("path", "/dev/x"), DeviceKey("serial", "usb:1:2:3")),
            "x",
            "x",
        )


def test_prop_lookup_and_group_argument() -> None:
    prop = Prop("endpoint:0x81", "direction", "in", "sysfs", True)
    info = DeviceInfo(ChannelKind.USB, (), "x", "x", properties=(prop,))
    assert info.prop("direction") == "in"
    assert info.prop("missing") == ""
    assert (prop.group_id, prop.group_arg) == ("endpoint", "0x81")
    assert Prop("identity", "vid", "1", "s").group_arg == ""


def test_clean_text() -> None:
    assert clean_text(None) == ""
    assert clean_text(b"RY Micro    \x00") == "RY Micro"
    assert clean_text("a\tb\x7f") == "ab"
    assert clean_text("x" * 10, limit=4) == "xxxx"
    assert clean_text(b"\xff") == "�"
