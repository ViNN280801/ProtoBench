"""Parser of raw USB descriptors (the sysfs ``descriptors`` file, USB 2.0 spec chapter 9).

The file holds the device descriptor followed by the configuration descriptors with their
interface and endpoint descriptors. The parser never raises on bad data: it stops at the
first descriptor that does not fit.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DEVICE, CONFIGURATION, INTERFACE, ENDPOINT = 1, 2, 4, 5
TRANSFER_TYPES = ("control", "isochronous", "bulk", "interrupt")


@dataclass(slots=True)
class Endpoint:
    """One endpoint descriptor."""

    address: int
    attributes: int
    max_packet: int
    interval: int

    @property
    def direction(self) -> str:
        """``in`` or ``out`` (bit 7 of the address)."""
        return "in" if self.address & 0x80 else "out"

    @property
    def transfer(self) -> str:
        """Transfer type token."""
        return TRANSFER_TYPES[self.attributes & 0x03]


@dataclass(slots=True)
class Interface:
    """One interface (alternate setting) descriptor with its endpoints."""

    number: int
    alternate: int
    cls: int
    subclass: int
    protocol: int
    string_index: int
    endpoints: list[Endpoint] = field(default_factory=lambda: [])


@dataclass(slots=True)
class Configuration:
    """One configuration descriptor with its interfaces."""

    value: int
    attributes: int
    max_power_units: int
    string_index: int
    interfaces: list[Interface] = field(default_factory=lambda: [])


@dataclass(slots=True)
class DeviceDescriptor:
    """The device descriptor."""

    bcd_usb: int
    cls: int
    subclass: int
    protocol: int
    max_packet0: int
    vid: int
    pid: int
    bcd_device: int
    num_configurations: int
    configurations: list[Configuration] = field(default_factory=lambda: [])


def _u16(data: bytes, offset: int) -> int:
    return data[offset] | data[offset + 1] << 8


def bcd_text(value: int) -> str:
    """``0x0200`` as ``2.00`` (binary-coded decimal of USB versions)."""
    return f"{value >> 8 & 0xFF:x}.{value & 0xFF:02x}"


def parse_descriptors(data: bytes) -> DeviceDescriptor | None:
    """Parse ``data``; ``None`` when it does not start with a device descriptor."""
    if len(data) < 18 or data[0] < 18 or data[1] != DEVICE:
        return None
    device = DeviceDescriptor(
        bcd_usb=_u16(data, 2),
        cls=data[4],
        subclass=data[5],
        protocol=data[6],
        max_packet0=data[7],
        vid=_u16(data, 8),
        pid=_u16(data, 10),
        bcd_device=_u16(data, 12),
        num_configurations=data[17],
    )
    offset = data[0]
    config: Configuration | None = None
    interface: Interface | None = None
    while offset + 2 <= len(data):
        length, kind = data[offset], data[offset + 1]
        if length < 2 or offset + length > len(data):
            break
        chunk = data[offset : offset + length]
        if kind == CONFIGURATION and length >= 9:
            config = Configuration(chunk[5], chunk[7], chunk[8], chunk[6])
            device.configurations.append(config)
            interface = None
        elif kind == INTERFACE and length >= 9 and config is not None:
            interface = Interface(chunk[2], chunk[3], chunk[5], chunk[6], chunk[7], chunk[8])
            config.interfaces.append(interface)
        elif kind == ENDPOINT and length >= 7 and interface is not None:
            interface.endpoints.append(
                Endpoint(chunk[2], chunk[3], _u16(chunk, 4) & 0x07FF, chunk[6])
            )
        offset += length
    return device
