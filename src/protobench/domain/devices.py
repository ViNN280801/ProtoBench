"""Device discovery records and alias identity keys (architecture 6.8, A76, A82).

Stdlib only. A scan returns :class:`DeviceInfo` records; each record offers its identity keys
in tiers, strongest first. The key text never holds a translated word: property keys and
warnings are message ids that the presentation layer translates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


class ChannelKind(StrEnum):
    """Connection types of the type drop-down (UX design section 07)."""

    SERIAL = "serial"
    TCP_CLIENT = "tcp_client"
    TCP_SERVER = "tcp_server"
    UDP = "udp"
    ETHERNET = "ethernet"
    USB = "usb"
    HID = "hid"


#: Order of the type drop-down.
KIND_ORDER: tuple[ChannelKind, ...] = (
    ChannelKind.SERIAL,
    ChannelKind.TCP_CLIENT,
    ChannelKind.TCP_SERVER,
    ChannelKind.UDP,
    ChannelKind.ETHERNET,
    ChannelKind.USB,
    ChannelKind.HID,
)

type KeyTier = Literal["serial", "location", "path", "mac", "os_id", "endpoint"]

#: Strength order of the tiers (A76): a lower index is a stronger key.
TIER_ORDER: tuple[KeyTier, ...] = ("serial", "location", "path", "mac", "os_id", "endpoint")

MAX_VALUE = 512
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def clean_text(value: object, limit: int = MAX_VALUE) -> str:
    """Return ``value`` as one printable line: control characters dropped, ends stripped.

    Device strings come from firmware and may hold padding, NUL bytes or junk; they are shown
    and stored, never interpreted.
    """
    if value is None:
        return ""
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)
    text = _CONTROL.sub("", text).strip()
    return text[:limit]


@dataclass(frozen=True, slots=True)
class DeviceKey:
    """What an alias is keyed by: a tier and its value, e.g. ``usb:0403:6001:A1B2C3:if0``."""

    tier: KeyTier
    value: str

    def __post_init__(self) -> None:
        if self.tier not in TIER_ORDER:
            raise ValueError(f"unknown key tier {self.tier!r}")
        if not self.value or len(self.value) > MAX_VALUE or _CONTROL.search(self.value):
            raise ValueError("bad key value")

    @property
    def rank(self) -> int:
        """Index in :data:`TIER_ORDER`; lower is stronger."""
        return TIER_ORDER.index(self.tier)


@dataclass(frozen=True, slots=True)
class Prop:
    """One fact about a device.

    ``group`` and ``key`` are message ids (``device.group.<group>``, ``device.prop.<key>``);
    a group may carry one argument after a colon (``interface:0``, ``endpoint:0x81``).
    ``value`` is raw text shown as it is, unless ``enum`` is set: then it is a token shown
    through ``device.value.<token>`` (``in``, ``bulk``, ``up``). ``source`` names where it
    came from (``pyserial``, ``sysfs``, ``psutil``, ``hidapi``, ``pyusb``, ``usb.ids``).
    """

    group: str
    key: str
    value: str
    source: str
    enum: bool = False

    @property
    def group_id(self) -> str:
        """The group without its argument."""
        return self.group.partition(":")[0]

    @property
    def group_arg(self) -> str:
        """The group argument, or an empty string."""
        return self.group.partition(":")[2]


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    """One device of one channel type as a scan saw it."""

    kind: ChannelKind
    keys: tuple[DeviceKey, ...]
    system_name: str
    open_target: str
    description: str = ""
    properties: tuple[Prop, ...] = ()
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        ranks = [key.rank for key in self.keys]
        if ranks != sorted(ranks):
            raise ValueError("keys must be ordered strongest first")

    def prop(self, key: str) -> str:
        """Return the first value of the property ``key`` or an empty string."""
        for item in self.properties:
            if item.key == key:
                return item.value
        return ""


@dataclass(frozen=True, slots=True)
class ScanResult:
    """What one scan of one channel type returned; ``errors`` are message ids."""

    kind: ChannelKind
    devices: tuple[DeviceInfo, ...] = ()
    errors: tuple[str, ...] = ()
    t_ns: int = 0
    details: tuple[str, ...] = ()


# --- identity keys -------------------------------------------------------------------------

_SERIAL_OK = re.compile(r"^[\x21-\x7e]{1,128}$")
#: Serial strings that cheap bridges report instead of a real number.
_PLACEHOLDER_SERIALS = frozenset({"0", "00000000", "0000000000000000", "123456789", "n/a"})


def usable_serial(serial: str) -> bool:
    """True when ``serial`` can identify a device: printable, no spaces, not a placeholder."""
    return bool(_SERIAL_OK.match(serial)) and serial.lower() not in _PLACEHOLDER_SERIALS


def usb_keys(
    vid: int | None,
    pid: int | None,
    *,
    serial: str = "",
    interface: int | None = None,
    location: str = "",
    path: str = "",
) -> tuple[DeviceKey, ...]:
    """Keys of a USB-backed device (A76): serial, then location, then the OS path.

    ``interface`` is the USB interface number (a composite device shows one port or HID
    entry per interface). The USB address is never part of a key: it changes on every plug.
    """
    keys: list[DeviceKey] = []
    suffix = f":if{interface}" if interface is not None else ""
    if vid is not None and pid is not None:
        ids = f"usb:{vid:04x}:{pid:04x}"
        if serial and usable_serial(serial):
            keys.append(DeviceKey("serial", f"{ids}:{serial}{suffix}"))
        if location:
            keys.append(DeviceKey("location", f"{ids}@{location}"))
    if path:
        keys.append(DeviceKey("path", path))
    return tuple(keys)


_MAC_RE = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")


def normalise_mac(text: str) -> str:
    """Return ``text`` as ``aa:bb:cc:dd:ee:ff`` or an empty string when it is not a MAC."""
    mac = text.strip().lower().replace("-", ":")
    return mac if _MAC_RE.match(mac) else ""


def is_global_mac(mac: str) -> bool:
    """True for a globally administered unicast MAC (bit 0x02 and 0x01 of octet 0 clear).

    All-zero addresses (loopback, tunnels) are not global. Virtual bridges and Docker
    interfaces use locally administered addresses that change, so they are keyed by OS id.
    """
    norm = normalise_mac(mac)
    if not norm or norm == "00:00:00:00:00:00":
        return False
    first = int(norm[:2], 16)
    return not first & 0x03


def network_keys(mac: str, os_id: str) -> tuple[DeviceKey, ...]:
    """Keys of a network interface (A82): a global MAC, then the OS id."""
    keys: list[DeviceKey] = []
    if is_global_mac(mac):
        keys.append(DeviceKey("mac", normalise_mac(mac)))
    if os_id:
        keys.append(DeviceKey("os_id", os_id))
    return tuple(keys)


def endpoint_key(host: str, port: int | None) -> DeviceKey:
    """Key of a TCP or UDP endpoint: host and port (UX97)."""
    host = host.strip().lower()
    return DeviceKey("endpoint", f"{host}:{port}" if port is not None else host)
