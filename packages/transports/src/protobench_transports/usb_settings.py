"""USB transfers and HID reports. Physical targets come only from device discovery."""

from __future__ import annotations

from dataclasses import dataclass, replace

from protobench_transports.devices import ChannelKind, DeviceInfo, DeviceKey


_USB_STRINGS = ("serial_number", "manufacturer", "product")


def match_usb_device(
    previous: DeviceInfo, current: DeviceInfo, key: DeviceKey | None
) -> DeviceInfo | None:
    """Keep fresh coordinates and the strongest evidence for the selected tier."""
    if previous.kind != current.kind:
        return None
    fields = (
        "vid",
        "pid",
        "interface_number",
        "usage_page",
        "usage",
        "bus_type",
        "hid_name",
        "release_number",
    )
    if any(previous.prop(k) != current.prop(k) for k in fields):
        return None
    if current.kind == ChannelKind.USB and key and key.tier == "location":
        if key not in previous.keys or key not in current.keys:
            return None
        # The OS string cache is unavailable while another unit shares the VID/PID.
        # Never replace a known value or promote the selection to a serial key.
        for field in _USB_STRINGS:
            old, new = previous.prop(field), current.prop(field)
            if old and new and old != new:
                return None
        missing = tuple(
            p
            for p in previous.properties
            if p.key in _USB_STRINGS and p.value and not current.prop(p.key)
        )
        return replace(current, properties=missing + current.properties) if missing else current
    if any(previous.prop(k) != current.prop(k) for k in _USB_STRINGS):
        return None
    if key and key.tier != "path":
        return current

    # DeviceListModel adds the usage page to the display name of HID collections.
    def name(info: DeviceInfo) -> str:
        usage = info.prop("usage_page").removeprefix("0x")
        return info.system_name.removesuffix(f" {usage}") if usage else info.system_name

    if (
        previous.open_target == current.open_target
        and previous.keys == current.keys
        and name(previous) == name(current)
        and previous.description == current.description
        and all(
            previous.prop(k) == current.prop(k)
            for k in ("sysfs_path", "hid_phys", "bus", "address")
        )
    ):
        return current
    return None


TRANSFER_TYPES = ("bulk", "interrupt", "control")
REPORT_TYPES = ("output", "input", "feature")
USB_LIMITS = {
    "configuration": (1, 255),
    "interface": (0, 255),
    "alternate": (0, 255),
    "endpoint_out": (1, 15),
    "endpoint_in": (129, 143),
    "timeout_ms": (1, 60000),
    "max_packet": (1, 65535),
    "request_type": (0, 255),
    "request": (0, 255),
    "value": (0, 65535),
    "index": (0, 65535),
    "length": (0, 65535),
}
# hidraw allows at most 4096 bytes including the report ID.
HID_LIMITS = {"report_id": (0, 255), "report_length": (1, 4095)}


def _check(settings: object, limits: dict[str, tuple[int, int]]) -> None:
    for name, (low, high) in limits.items():
        value = getattr(settings, name)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(name)


@dataclass(frozen=True, slots=True)
class UsbSettings:
    configuration: int = 1
    interface: int = 0
    alternate: int = 0
    endpoint_out: int = 1
    endpoint_in: int = 129
    transfer: str = "bulk"
    timeout_ms: int = 1000
    max_packet: int = 512
    detach: bool = False
    request_type: int = 128
    request: int = 6
    value: int = 256
    index: int = 0
    length: int = 18

    def __post_init__(self) -> None:
        _check(self, USB_LIMITS)
        if self.transfer not in TRANSFER_TYPES or type(self.detach) is not bool:
            raise ValueError("transfer")

    def reason(self, platform: str) -> str:
        if self.detach and platform != "linux":
            return "usb.error.detach"
        return ""


@dataclass(frozen=True, slots=True)
class HidSettings:
    """Report length counts payload only. ID zero selects unnumbered reports."""

    report: str = "output"
    report_id: int = 0
    report_length: int = 64

    def __post_init__(self) -> None:
        _check(self, HID_LIMITS)
        if self.report not in REPORT_TYPES:
            raise ValueError("report")
