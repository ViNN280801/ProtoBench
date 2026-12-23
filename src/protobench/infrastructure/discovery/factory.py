"""Builds the enumerators for the running OS (used by the composition root ``app.py``)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from types import ModuleType

from protobench.application.devices.aliases import AliasRegistry
from protobench.application.devices.endpoints import EndpointDiscovery
from protobench.application.devices.ports import DeviceDiscovery
from protobench.domain.devices import ChannelKind
from protobench.infrastructure.discovery.hid_hidapi import HidapiDiscovery
from protobench.infrastructure.discovery.hid_linux import LinuxHidDiscovery
from protobench.infrastructure.discovery.network import (
    LocalAddressDiscovery,
    NetworkDiscovery,
    psutil_snapshot,
)
from protobench.infrastructure.discovery.serial_ports import SerialDiscovery, pyserial_comports
from protobench.infrastructure.discovery.sysfs import Sysfs
from protobench.infrastructure.discovery.usb_cache import cached_strings
from protobench.infrastructure.discovery.usb_ids import UsbIds
from protobench.infrastructure.discovery.usb_linux import LinuxUsbDiscovery
from protobench.infrastructure.discovery.usb_pyusb import PyusbDiscovery


def build_discoveries(
    registry: Callable[[], AliasRegistry],
    load_usb: Callable[[], ModuleType],
    load_hid: Callable[[], ModuleType],
    load_serial_ports: Callable[[], ModuleType],
    load_psutil: Callable[[], ModuleType],
    platform: str = sys.platform,
    sysfs: Sysfs | None = None,
    usb_backend: Callable[[], object | None] = lambda: None,
) -> dict[ChannelKind, DeviceDiscovery]:
    """One enumerator per channel type; Linux reads sysfs, the other OS use pyusb and hidapi."""
    fs = sysfs or Sysfs()
    ids = UsbIds()
    linux = platform.startswith("linux")
    usb: DeviceDiscovery = (
        LinuxUsbDiscovery(fs, ids)
        if linux
        else PyusbDiscovery(load_usb, usb_backend, lambda: cached_strings(platform))
    )
    hid: DeviceDiscovery = LinuxHidDiscovery(fs, ids) if linux else HidapiDiscovery(load_hid)
    net = psutil_snapshot(load_psutil)
    return {
        ChannelKind.SERIAL: SerialDiscovery(
            pyserial_comports(load_serial_ports), sysfs=fs, usb_ids=ids, platform=platform
        ),
        ChannelKind.TCP_CLIENT: EndpointDiscovery(ChannelKind.TCP_CLIENT, registry),
        ChannelKind.TCP_SERVER: LocalAddressDiscovery(ChannelKind.TCP_SERVER, net, fs, platform),
        ChannelKind.UDP: LocalAddressDiscovery(ChannelKind.UDP, net, fs, platform),
        ChannelKind.ETHERNET: NetworkDiscovery(
            psutil_snapshot(load_psutil, windows=platform == "win32"), fs, platform
        ),
        ChannelKind.USB: usb,
        ChannelKind.HID: hid,
    }
