"""Properties of portable USB settings, OS text and report boundaries."""

from __future__ import annotations

from types import ModuleType
from hypothesis import example, given, strategies as st

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.domain.devices import DeviceKey, ScanResult, clean_text
from protobench.domain.transport import Chunk
from protobench.domain.usb import REPORT_TYPES, TRANSFER_TYPES, HidSettings, UsbSettings
from protobench.infrastructure.connection_json import decode_profile, encode_profile
from protobench.infrastructure.discovery.hid_hidapi import HidapiDiscovery
from protobench.infrastructure.transports.usb import HidBackend

BYTE = st.integers(0, 255)
WORD = st.integers(0, 65535)
USB = st.builds(
    UsbSettings,
    st.integers(1, 255),
    BYTE,
    BYTE,
    st.integers(1, 15),
    st.integers(129, 143),
    st.sampled_from(TRANSFER_TYPES),
    st.integers(1, 60000),
    st.integers(1, 65535),
    st.booleans(),
    BYTE,
    BYTE,
    WORD,
    WORD,
    WORD,
)
HID = st.builds(HidSettings, st.sampled_from(REPORT_TYPES), BYTE, st.integers(1, 4095))


@given(st.one_of(USB, HID))
def test_profile_restores_all_parameters(value: UsbSettings | HidSettings) -> None:
    key = DeviceKey("location", "usb:0001:0002@1-2")
    original = ConnectionProfile("USB", ChannelDraft(value, device=key))
    assert decode_profile(encode_profile(original, "1.2.3.4")) == (original, False)


@given(st.binary(max_size=700), st.text(max_size=700))
@example(b"input\x00path", "a\tb")
@example(b"path\xff", "\x00")
@example(b"a" * 513, "long" * 180)
def test_only_lossless_paths_are_usable(path: bytes, serial: str) -> None:
    info = HidapiDiscovery.describe(
        {
            "vendor_id": 1,
            "product_id": 2,
            "path": path,
            "serial_number": serial,
        }
    )
    if info.open_target:
        assert info.open_target.isprintable()
        assert info.open_target.encode() == path
    else:
        assert "usb.error.missing" in info.warnings
    assert info.prop("serial_number") == clean_text(clean_text(serial))


@given(BYTE, st.binary(max_size=256))
@example(0, b"\0x\0")
@example(255, b"")
def test_hid_report_boundary(report_id: int, data: bytes) -> None:
    class Driver:
        packet = b""

        def open_path(self, path: bytes) -> None:
            assert path == b"fixture"

        def write(self, report: bytes) -> int:
            self.packet = report
            return len(report)

        def read(self, size: int, timeout: int) -> bytes:
            return self.packet if report_id else self.packet[1:]

        def close(self) -> None:
            pass

    module = ModuleType("fake")
    device = Driver()
    vars(module)["device"] = lambda: device
    info = HidapiDiscovery.describe({"vendor_id": 1, "product_id": 2, "path": b"fixture"})
    backend = HidBackend(
        HidSettings("output", report_id, 256),
        info,
        lambda: ScanResult(info.kind, (info,)),
        "darwin",
        lambda: module,
    )
    backend.open()
    assert backend.write(data, 0.1) == len(data)
    padded = data.ljust(256, b"\0")
    assert device.packet == bytes([report_id]) + padded
    assert backend.transmitted_frame() == (device.packet if report_id else padded)
    assert backend.read(256, 0.1) == Chunk(padded)
    backend.close()


@given(
    st.text(alphabet="abcdef0123456789", min_size=1, max_size=16),
    st.integers(1, 255),
    st.booleans(),
    st.booleans(),
)
@example("f", 2, True, True)
@example("f", 2, False, True)
def test_occupied_hid_aliases(
    serial: str, port: int, both_present: bool, same_number: bool
) -> None:
    from protobench.domain.devices import ChannelKind, DeviceInfo, usb_keys
    from protobench.infrastructure.transports.native import claim_target

    def row(number: str, index: int) -> DeviceInfo:
        return DeviceInfo(
            ChannelKind.HID,
            usb_keys(1, 2, serial=number, location=f"1-{index}"),
            "device",
            f"hid{index}",
        )

    original = row("s" + serial, 1)
    candidate = row(("s" if same_number else "t") + serial, port)
    devices = (original, candidate) if both_present and port != 1 else (candidate,)
    scan = ScanResult(candidate.kind, devices)
    owner = claim_target(original, ScanResult(original.kind, (original,)))
    assert owner is not None
    other = claim_target(candidate, scan)
    try:
        assert (other is not None) == (port != 1 and (both_present or not same_number))
    finally:
        owner.release()
        if other is not None:
            other.release()


@given(st.lists(st.sampled_from(["", "A", "B"]), min_size=1, max_size=15))
@example(["", "A", "", "B"])
def test_usb_location_remembers_first_confirmed_serial(values: list[str]) -> None:
    from protobench.application.transport.channel_state import UsbLocation
    from protobench.domain.devices import ChannelKind, DeviceInfo, Prop, usb_keys

    def device(serial: str) -> DeviceInfo:
        return DeviceInfo(
            ChannelKind.USB,
            usb_keys(1, 2, serial=serial, location="1-2"),
            "fixture",
            "usb:1-2",
            properties=(Prop("identity", "serial_number", serial, "fixture"),) if serial else (),
        )

    initial = device("")
    location = UsbLocation(initial, initial.keys[0])
    expected = ""
    for value in values:
        row = device(value)
        matched = location.observe(row)
        if expected and value and expected != value:
            assert matched is None
        else:
            expected = expected or value
            assert matched and matched.keys == row.keys
            assert matched.prop("serial_number") == expected
        snapshot = location.info
        assert snapshot.prop("serial_number") == expected
        assert snapshot.keys == device(expected).keys
