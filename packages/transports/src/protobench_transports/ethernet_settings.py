"""One explicitly addressed L2 instrument. All values stop before the NIC's FCS."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from struct import pack

from protobench_transports.devices import DeviceInfo, normalise_mac

LIMITS = {"ether_type": (0, 65535), "priority": (0, 7), "vlan_id": (1, 4094)}
TEXT = {"destination": 17, "source": 17, "receive_source": 17, "bpf": 256}
MAX_FRAME = 65535 + 18
_VLAN = 0x8100


def unicast(mac: str) -> bool:
    return bool(mac and mac != "00:00:00:00:00:00" and not int(mac[:2], 16) & 1)


def _mac(value: str) -> bytes:
    return bytes.fromhex(value.replace(":", ""))


@lru_cache(maxsize=128)
def _tests(expression: str) -> tuple[tuple[int, bytes], ...]:
    """Numeric Ethernet BPF subset shared by all drivers, with no hostname lookups.

    Match conjunctions on wire offsets, before stripping the tag. Reject any
    unsupported expression in full rather than silently disabling a filter.
    """
    tests: list[tuple[int, bytes]] = []
    if expression:
        for term in re.split(r" +and +", expression.lower()):
            if match := re.fullmatch(r"ether +(src|dst|proto) +([a-f0-9:x-]+)", term):
                key, text = match.groups()
                if key == "proto":
                    tests.append((12, int(text, 0).to_bytes(2)))
                elif mac := normalise_mac(text):
                    tests.append((6 if key == "src" else 0, _mac(mac)))
                else:
                    raise ValueError("ethernet.error.bpf")
            elif match := re.fullmatch(
                r"ether\[([0-9]{1,5})(?::([124]))?\] *=?= *(0x[a-f0-9]+|[0-9]+)", term
            ):
                offset, size, value = match.groups()
                width = int(size or "1")
                if int(offset) + width > MAX_FRAME:
                    raise ValueError("ethernet.error.bpf")
                tests.append((int(offset), int(value, 0).to_bytes(width)))
            else:
                raise ValueError("ethernet.error.bpf")
    return tuple(tests)


@dataclass(frozen=True, slots=True)
class EthernetSettings:
    destination: str = ""
    source: str = ""
    ether_type: int = 0x88B5
    vlan: bool = False
    vlan_id: int = 1
    priority: int = 0
    filter_type: bool = True
    receive_source: str = ""
    promiscuous: bool = False
    padding: bool = True
    bpf: str = ""

    def __post_init__(self) -> None:
        for key, (low, high) in LIMITS.items():
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(key)
        for flag in (self.vlan, self.filter_type, self.promiscuous, self.padding):
            if type(flag) is not bool:
                raise ValueError("flag")
        for name in ("destination", "source", "receive_source"):
            value = getattr(self, name)
            if type(value) is not str:
                raise ValueError(name)
            if value:
                mac = normalise_mac(value)
                if (
                    len(value) != 17
                    or not mac
                    or mac == "00:00:00:00:00:00"
                    or (name != "destination" and not unicast(mac))
                ):
                    raise ValueError("ethernet.error." + name)
                object.__setattr__(self, name, mac)
        try:
            if type(self.bpf) is not str or len(self.bpf) > TEXT["bpf"]:
                raise ValueError
            _tests(self.bpf)
        except (OverflowError, ValueError) as exc:
            raise ValueError("ethernet.error.bpf") from exc

    @property
    def peer(self) -> str:
        return self.receive_source or self.destination

    def error(self, local: str = "") -> str:
        if not self.destination:
            return "ethernet.error.destination"
        if not unicast(self.peer):
            return "ethernet.error.receive_source"
        if self.peer == (self.source or local):
            return "ethernet.error.self"
        return ""


def interface_error(info: DeviceInfo, platform: str) -> str:
    if platform not in ("win32", "linux", "darwin"):
        return "ethernet.error.platform"
    if platform == "linux" and "devices.warning.no_raw_privilege" in info.warnings:
        return "ethernet.error.linux"
    if platform == "win32" and "devices.warning.no_npcap" in info.warnings:
        return "ethernet.error.driver"
    if (
        not info.open_target
        or not unicast(normalise_mac(info.prop("mac")))
        or info.prop("hw_type") in ("loopback", "tunnel", "ppp")
        or info.prop("is_up") == "no"
    ):
        return "ethernet.error.interface"
    return ""


def encode_frame(value: EthernetSettings, local: str, payload: bytes) -> bytes:
    tag = pack("!HH", _VLAN, (value.priority << 13) | value.vlan_id) if value.vlan else b""
    header = (
        _mac(value.destination) + _mac(value.source or local) + tag + pack("!H", value.ether_type)
    )
    frame = header + payload
    return frame.ljust(60, b"\0") if value.padding else frame


def decode_frame(value: EthernetSettings, frame: bytes, local: str = "") -> bytes | None:
    """One selected peer only, even when a custom local MAC needs promiscuous mode."""
    if not 14 <= len(frame) <= MAX_FRAME or value.error(local) or frame[6:12] != _mac(value.peer):
        return None
    # A group reply must use the exact group explicitly addressed by the request.
    if frame[:6] != _mac(value.source or local) and (
        unicast(value.destination) or frame[:6] != _mac(value.destination)
    ):
        return None
    if any(frame[offset : offset + len(test)] != test for offset, test in _tests(value.bpf)):
        return None
    offset = 12
    if value.vlan:
        if (
            len(frame) < 18
            or frame[12:14] != b"\x81\x00"
            or int.from_bytes(frame[14:16]) & 0xFFF != value.vlan_id
        ):
            return None
        offset += 4
    kind = int.from_bytes(frame[offset : offset + 2])
    # Never pass an unexpected VLAN header (including a stacked tag) as data.
    # A literal TPID is still a legal explicitly selected 16-bit protocol.
    if kind != value.ether_type and (value.filter_type or kind in (_VLAN, 0x88A8)):
        return None
    return frame[offset + 2 :]
