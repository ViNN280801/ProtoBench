"""Read only cached descriptors, enriched by unambiguous OS properties."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from protobench.infrastructure.discovery.usb_cache import UsbStrings
from types import ModuleType
from typing import Any, cast

from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult, usb_keys
from protobench.infrastructure.discovery.common import PropList, hex4, timed_scan
from protobench.infrastructure.discovery.usb_descriptors import TRANSFER_TYPES, bcd_text

SOURCE = "pyusb"
WARNING_NO_STRINGS = "devices.warning.no_strings"
SPEEDS = {1: "1.5", 2: "12", 3: "480", 4: "5000", 5: "10000"}


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class PyusbDiscovery:
    """Lists devices of ``usb.core.find(find_all=True)``.

    ``load_usb`` returns the ``usb`` package (``protobench.lazy.usb``); ``backend`` returns a
    libusb backend or ``None`` for pyusb's default search.
    """

    def __init__(
        self,
        load_usb: Callable[[], ModuleType],
        backend: Callable[[], object | None] = lambda: None,
        strings: Callable[[], tuple[UsbStrings, ...]] = tuple,
    ) -> None:
        self._load = load_usb
        self._backend = backend
        self._strings = strings

    @property
    def kind(self) -> ChannelKind:
        return ChannelKind.USB

    def scan(self) -> ScanResult:
        return timed_scan(self.kind, self._scan)

    def _scan(self) -> tuple[list[DeviceInfo], list[str]]:
        usb = self._load()
        core: Any = usb.core  # pyright: ignore[reportAttributeAccessIssue]
        found = cast(Iterable[object], core.find(find_all=True, backend=self._backend()))
        nodes = [
            (dev, (getattr(dev, "idVendor", None), getattr(dev, "idProduct", None)))
            for dev in found
        ]
        counts = Counter(pair for _, pair in nodes)
        cache = self._strings()
        available = Counter((item.vid, item.pid) for item in cache)
        unique: dict[tuple[object, object], UsbStrings] = {
            (item.vid, item.pid): item
            for item in cache
            if available[item.vid, item.pid] == 1 and counts[item.vid, item.pid] == 1
        }
        devices = [self.describe(dev, unique.get(pair)) for dev, pair in nodes]
        return [d for d in devices if d is not None], []

    @staticmethod
    def describe(dev: Any, cached: UsbStrings | None = None) -> DeviceInfo | None:
        """One ``usb.core.Device`` as a record (descriptors only)."""
        vid = _int(getattr(dev, "idVendor", None))
        pid = _int(getattr(dev, "idProduct", None))
        if vid is None or pid is None:
            return None
        bus = _int(getattr(dev, "bus", None))
        raw_ports: object = getattr(dev, "port_numbers", None)
        items: list[object] = []
        if isinstance(raw_ports, (tuple, list)):
            items = list(cast("tuple[object, ...] | list[object]", raw_ports))
        port_text = ".".join(str(p) for p in items)
        location = f"{bus}-{port_text}" if bus is not None and port_text else ""
        props = PropList(SOURCE)
        props.add("identity", "vid", hex4(vid))
        props.add("identity", "pid", hex4(pid))
        serial = ""
        warnings: list[str] = []
        if cached:
            serial = cached.serial
            props.add("identity", "manufacturer", cached.manufacturer, source=cached.source)
            props.add("identity", "product", cached.product, source=cached.source)
            props.add("identity", "serial_number", serial, source=cached.source)
            props.add("identity", "driver", cached.driver, source=cached.source)
            if cached.driver.lower() in {"hidusb", "usbstor", "usbser", "usbhub", "usbhub3"}:
                warnings.append("usb.error.winusb")
        if not cached or not (cached.manufacturer or cached.product or serial):
            warnings.append(WARNING_NO_STRINGS)
        props.add("location", "bus", bus)
        props.add("location", "port_path", location)
        props.add("location", "address", _int(getattr(dev, "address", None)))
        props.add("location", "speed_mbit", SPEEDS.get(_int(getattr(dev, "speed", None)) or 0, ""))
        bcd_usb = _int(getattr(dev, "bcdUSB", None))
        if bcd_usb is not None:
            props.add("descriptor", "bcd_usb", bcd_text(bcd_usb))
        names = ("bDeviceClass", "bDeviceSubClass", "bDeviceProtocol")
        cls = [_int(getattr(dev, n, None)) or 0 for n in names]
        props.add("descriptor", "device_class", "/".join(f"{c:02x}" for c in cls))
        props.add("descriptor", "max_packet0", _int(getattr(dev, "bMaxPacketSize0", None)))
        bcd_device = _int(getattr(dev, "bcdDevice", None))
        if bcd_device is not None:
            props.add("descriptor", "bcd_device", bcd_text(bcd_device))
        props.add(
            "descriptor", "num_configurations", _int(getattr(dev, "bNumConfigurations", None))
        )
        unit = 8 if (bcd_usb or 0) >= 0x0300 else 2
        try:
            configs = list(dev)
        except Exception:  # noqa: BLE001 - a config descriptor the backend cannot read
            configs = []
        for config in configs:
            group = f"config:{config.bConfigurationValue}"
            props.add(group, "attributes", f"0x{config.bmAttributes:02x}")
            props.add(group, "max_power_ma", str(config.bMaxPower * unit))
            for intf in config:
                igroup = f"interface:{intf.bInterfaceNumber}"
                props.add(
                    igroup,
                    "interface_class",
                    f"{intf.bInterfaceClass:02x}/{intf.bInterfaceSubClass:02x}/"
                    f"{intf.bInterfaceProtocol:02x}",
                )
                props.add(igroup, "alternate_setting", str(intf.bAlternateSetting))
                for ep in intf:
                    egroup = f"endpoint:0x{ep.bEndpointAddress:02x}"
                    props.add(egroup, "interface_number", str(intf.bInterfaceNumber))
                    direction = "in" if ep.bEndpointAddress & 0x80 else "out"
                    props.add(egroup, "direction", direction, enum=True)
                    props.add(
                        egroup, "transfer", TRANSFER_TYPES[int(ep.bmAttributes) & 3], enum=True
                    )
                    props.add(egroup, "max_packet", str(ep.wMaxPacketSize & 0x07FF))
                    props.add(egroup, "interval", str(ep.bInterval))
        return DeviceInfo(
            kind=ChannelKind.USB,
            keys=usb_keys(vid, pid, serial=serial, location=location),
            system_name=f"{hex4(vid)}:{hex4(pid)}"
            + (f" {cached.product}" if cached and cached.product else ""),
            description=cached.manufacturer if cached else "",
            open_target=f"usb:{location}" if location else f"usb:{hex4(vid)}:{hex4(pid)}",
            properties=props.items(),
            warnings=tuple(warnings),
        )
