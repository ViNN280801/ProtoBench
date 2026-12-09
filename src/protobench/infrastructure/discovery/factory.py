"""Builds the enumerators for the running OS (used by the composition root ``app.py``)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from types import ModuleType

from protobench.application.devices.aliases import AliasRegistry
from protobench.application.devices.endpoints import EndpointDiscovery
from protobench.application.devices.ports import DeviceDiscovery
from protobench.domain.devices import ChannelKind

from .hid_hidapi import HidapiDiscovery
from .hid_linux import LinuxHidDiscovery
from .network import LocalAddressDiscovery, NetworkDiscovery
from .serial_ports import SerialDiscovery
from .sysfs import Sysfs
from .usb_ids import UsbIds
from .usb_linux import LinuxUsbDiscovery
from .usb_pyusb import PyusbDiscovery


def build_discoveries(
    registry: Callable[[], AliasRegistry],
    load_usb: Callable[[], ModuleType],
    load_hid: Callable[[], ModuleType],
    platform: str = sys.platform,
    sysfs: Sysfs | None = None,
    usb_backend: Callable[[], object | None] = lambda: None,
) -> dict[ChannelKind, DeviceDiscovery]:
    """One enumerator per channel type; Linux reads sysfs, the other OS use pyusb and hidapi."""
    fs = sysfs or Sysfs()
    ids = UsbIds()
    linux = platform.startswith("linux")
    usb: DeviceDiscovery = (
        LinuxUsbDiscovery(fs, ids) if linux else PyusbDiscovery(load_usb, usb_backend)
    )
    hid: DeviceDiscovery = LinuxHidDiscovery(fs, ids) if linux else HidapiDiscovery(load_hid)
    return {
        ChannelKind.SERIAL: SerialDiscovery(sysfs=fs, usb_ids=ids, platform=platform),
        ChannelKind.TCP_CLIENT: EndpointDiscovery(ChannelKind.TCP_CLIENT, registry),
        ChannelKind.TCP_SERVER: LocalAddressDiscovery(
            ChannelKind.TCP_SERVER, sysfs=fs, platform=platform
        ),
        ChannelKind.UDP: LocalAddressDiscovery(ChannelKind.UDP, sysfs=fs, platform=platform),
        ChannelKind.ETHERNET: NetworkDiscovery(sysfs=fs, platform=platform),
        ChannelKind.USB: usb,
        ChannelKind.HID: hid,
    }
