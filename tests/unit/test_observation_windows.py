"""Only one verifiable, eligible address can start a USB reader."""

from dataclasses import replace

import pytest

from protobench.domain.devices import ChannelKind, DeviceInfo, Prop
from protobench.infrastructure.observation_windows import identify, command, addresses


def info(klass: str = "ff/00/00", page: str = "", usage: str = "") -> DeviceInfo:
    props = {
        "address": "3",
        "port_path": "2-3",
        "vid": "0421",
        "pid": "0099",
        "interface_class": klass,
        "usage_page": page,
        "usage": usage,
    }
    return DeviceInfo(
        ChannelKind.USB,
        (),
        "Tester",
        "usb:2-3",
        properties=tuple(Prop("interface", key, value, "device") for key, value in props.items()),
    )


def test_external_command_only_allows_an_exact_existing_address() -> None:
    hub = r"\\.\USBPcap2"
    text = (
        "value {arg=5}{value=3}{display=[3] Tester}{enabled=true}\n"
        "value {arg=5}{value=3_1}{display=Child}{enabled=false}"
    )
    assert addresses(text) == (3,)
    assert command(hub, 3)[-2:] == ["--devices", "3"]
    for value in (-1, 0, 128):
        with pytest.raises(ValueError):
            command(hub, value)
    with pytest.raises(ValueError):
        command(hub + " -A", 3)


def test_ambiguous_device_or_hub_binding_is_rejected() -> None:
    a = info()
    hub = r"\\.\USBPcap2"
    ports = {hub: (3,)}
    assert len(identify(ports, (a,), ())) == 1
    assert not identify(ports, (a, replace(a, system_name="Other")), ())
    assert not identify({**ports, r"\\.\USBPcap3": (3,)}, (a,), ())
    assert not identify(ports, (info("09/00/00"),), ())


def test_only_instrument_hid_or_mouse_metadata_allowed() -> None:
    ports = {r"\\.\USBPcap2": (3,)}
    mouse = info("03/01/02", "0x0001", "0x0002")
    keyboard = info("03/01/01", "0x0001", "0x0006")
    meter = info("03/00/00", "0xff00", "0x0001")
    assert not identify(ports, (keyboard,), (keyboard,))
    assert not identify(ports, (keyboard,), (meter,))
    assert not identify(ports, (mouse,), (meter,))
    assert not identify(ports, (mouse,), (mouse, keyboard))
    assert not identify(ports, (meter,), ())
    assert identify(ports, (meter,), (meter,))[0].protocol == "HID"
    assert identify(ports, (mouse,), (mouse,))[0].coverage == "metadata"
    same_id = replace(
        mouse,
        properties=tuple(
            replace(p, value="5") if p.key == "address" else p for p in mouse.properties
        ),
    )
    assert not identify(ports, (meter, same_id), (meter,))
