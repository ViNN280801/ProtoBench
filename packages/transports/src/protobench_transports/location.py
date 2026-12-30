"""Thread-safe USB location evidence shared across discovery and reconnects."""

from __future__ import annotations

from dataclasses import replace
from threading import Lock

from protobench_transports.devices import ChannelKind, DeviceInfo, DeviceKey
from protobench_transports.usb_settings import match_usb_device


class UsbLocation:
    """Keep confirmed USB identity strings across scans and reconnects."""

    def __init__(self, info: DeviceInfo, key: DeviceKey) -> None:
        self._info = info
        self._key = key
        self._lock = Lock()

    @classmethod
    def for_device(cls, info: DeviceInfo | None, key: DeviceKey | None) -> UsbLocation | None:
        if info and info.kind == ChannelKind.USB and key and key.tier == "location":
            return cls(info, key)
        return None

    @property
    def key(self) -> DeviceKey:
        return self._key

    @property
    def info(self) -> DeviceInfo:
        """Return an immutable snapshot. No I/O or callbacks under this lock."""
        with self._lock:
            return self._info

    def observe(self, info: DeviceInfo) -> DeviceInfo | None:
        with self._lock:
            matched = match_usb_device(self._info, info, self._key)
            if matched is None:
                return None
            # Retain the serial alias for physical exclusion even when the OS cache
            # disappears. The resolved row still offers only its current scan keys.
            aliases = tuple(
                k for k in self._info.keys if k.tier == "serial" and k not in matched.keys
            )
            self._info = replace(matched, keys=aliases + matched.keys) if aliases else matched
            return matched
