"""The device list of one channel type: a scan merged with the alias registry (6.8).

Present devices come first in natural order of their system names; aliased devices that the
scan did not see follow, most recently seen first (A80, UX103). A key shared by two present
devices is never used for an alias: both entries get the duplicate warning (A76).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace

from protobench_transports.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
from protobench_ui.application.devices.aliases import AliasRecord, AliasRegistry, Fingerprint

#: How long a device that appeared after the first scan keeps the "new" mark (UX32, UX104).
NEW_MARK_SECONDS = 30

_DIGITS = re.compile(r"(\d+)")


def natural_key(text: str) -> tuple[tuple[int, int | str], ...]:
    """Sort key that puts ``ttyS2`` before ``ttyS10``."""
    parts: list[tuple[int, int | str]] = []
    for chunk in _DIGITS.split(text.casefold()):
        if chunk.isdigit():
            parts.append((0, int(chunk)))
        elif chunk:
            parts.append((1, chunk))
    return tuple(parts)


@dataclass(frozen=True, slots=True)
class DeviceEntry:
    """One row of the device list."""

    kind: ChannelKind
    key: DeviceKey | None
    info: DeviceInfo | None
    record: AliasRecord | None
    present: bool
    is_new: bool = False
    duplicate: bool = False

    @property
    def alias(self) -> str:
        """The user's name, or an empty string."""
        return self.record.alias if self.record is not None else ""

    @property
    def system_name(self) -> str:
        """The canonical name: from the scan, or from the fingerprint of an absent device."""
        if self.info is not None:
            return self.info.system_name
        return self.record.fingerprint.system_name if self.record is not None else ""

    @property
    def description(self) -> str:
        """Short description (product, interface kind)."""
        if self.info is not None:
            return self.info.description
        return self.record.fingerprint.description if self.record is not None else ""

    @property
    def last_seen(self) -> int:
        """Unix seconds of the last scan that saw an aliased device, else 0."""
        return self.record.last_seen if self.record is not None else 0

    @property
    def fingerprint(self) -> Fingerprint | None:
        """The fingerprint to store with a new alias."""
        if self.info is not None:
            return Fingerprint.of(self.info)
        return self.record.fingerprint if self.record is not None else None

    @property
    def identity(self) -> str:
        """Stable id of the row for keeping the selection: the key, else the system name."""
        if self.key is not None:
            return f"{self.key.tier}:{self.key.value}"
        if self.info is not None and self.info.open_target:
            return f"target:{self.info.open_target}"
        return f"name:{self.system_name}"

    @property
    def can_rename(self) -> bool:
        """An alias needs a key that tells this device apart."""
        return self.key is not None and not self.duplicate


def _display_info(kind: ChannelKind, info: DeviceInfo) -> DeviceInfo:
    """Distinguish equal HID top-level collections by their usage page."""
    if kind != ChannelKind.HID:
        return info
    usage = info.prop("usage_page")
    if not usage:
        return info
    suffix = usage[2:] if usage.startswith("0x") else usage
    if not suffix or info.system_name.endswith(f" {suffix}"):
        return info
    return replace(info, system_name=f"{info.system_name} {suffix}")


def _unique_values(devices: tuple[DeviceInfo, ...]) -> Counter[DeviceKey]:
    counter: Counter[DeviceKey] = Counter()
    for info in devices:
        counter.update(set(info.keys))
    return counter


class DeviceListModel:
    """Keeps the list of one type between scans (the "new" marks need the history)."""

    def __init__(self, kind: ChannelKind, new_mark_seconds: int = NEW_MARK_SECONDS) -> None:
        self._kind = kind
        self._new_mark = new_mark_seconds
        self._first_seen: dict[str, int] = {}
        self._baseline_done = False
        self._entries: tuple[DeviceEntry, ...] = ()
        self._errors: tuple[str, ...] = ()

    @property
    def kind(self) -> ChannelKind:
        """The channel type of the list."""
        return self._kind

    @property
    def entries(self) -> tuple[DeviceEntry, ...]:
        """Rows in display order."""
        return self._entries

    @property
    def errors(self) -> tuple[str, ...]:
        """Message ids of the last scan's errors (shown per type, not as a dialog)."""
        return self._errors

    def report_errors(self, errors: tuple[str, ...]) -> None:
        """Retain the last confirmed device list when an active scan fails."""
        self._errors = errors

    def present_keys(self) -> tuple[DeviceKey, ...]:
        """Keys of the present devices (for :meth:`AliasBook.observe`)."""
        keys: list[DeviceKey] = []
        for entry in self._entries:
            if entry.present and entry.info is not None:
                keys.extend(entry.info.keys)
        return tuple(keys)

    def resolve(self, key: DeviceKey) -> DeviceEntry | None:
        """Resolve the requested tier even when a row now prefers a stronger key."""
        matches = [entry for entry in self._entries if entry.info and key in entry.info.keys]
        if matches:
            return matches[0] if len(matches) == 1 else None
        return next(
            (entry for entry in self._entries if not entry.present and entry.key == key), None
        )

    def find(self, identity: str) -> DeviceEntry | None:
        """The row with ``identity``, or ``None``."""
        for entry in self._entries:
            if entry.identity == identity:
                return entry
        return None

    def update(self, scan: ScanResult, registry: AliasRegistry, now: int) -> None:
        """Merge a scan of this type with the registry."""
        if scan.kind != self._kind:
            raise ValueError("scan of another channel type")
        counts = _unique_values(scan.devices)
        used: set[DeviceKey] = set()
        present: list[DeviceEntry] = []
        for info in scan.devices:
            info = _display_info(self._kind, info)
            unique = [k for k in info.keys if counts[k] == 1]
            shared = [k for k in info.keys if counts[k] > 1]
            record = registry.find(self._kind, unique)
            shared_record = registry.find(self._kind, shared)
            key = record.key if record is not None else (unique[0] if unique else None)
            duplicate = not unique or (record is None and shared_record is not None)
            if record is not None:
                used.add(record.key)
            identity = f"{key.tier}:{key.value}" if key is not None else info.system_name
            seen = self._first_seen.setdefault(identity, now if self._baseline_done else -(2**62))
            is_new = self._baseline_done and now - seen < self._new_mark
            present.append(
                DeviceEntry(
                    self._kind, key, info, record, True, is_new, duplicate and bool(info.keys)
                )
            )
        present.sort(key=lambda e: natural_key(e.system_name))
        seen_keys = set(counts)
        absent = [
            DeviceEntry(self._kind, r.key, None, r, False)
            for r in registry.records(self._kind)
            if r.key not in used and r.key not in seen_keys
        ]
        absent.sort(key=lambda e: (-e.last_seen, natural_key(e.alias)))
        self._entries = tuple(present) + tuple(absent)
        self._errors = scan.errors
        self._baseline_done = True
