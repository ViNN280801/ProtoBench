"""Transient per-session channel state shared by the connection panel and the worker factory.

Nothing here is persisted: the chosen channel kind picks the backend the composition root
builds for a session, and a TLS key password is consumed by exactly one backend open so
an automatic reconnect pauses with the translated password reason.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from threading import Lock

from protobench.application.connection_profiles import ChannelDraft, Retry
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey
from protobench.domain.usb import match_usb_device


class UsbLocation:
    """Share confirmed strings across panel scans and worker reconnects for one selection."""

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


class ChannelKindBook:
    """Which channel kind a session opens; Serial when the panel never chose one."""

    def __init__(self) -> None:
        self._consumed: set[str] = set()
        self._devices: dict[str, tuple[ChannelDraft, DeviceInfo | UsbLocation]] = {}
        self._policies: dict[str, Retry] = {}
        self._kinds: dict[str, ChannelKind] = {}

    def set(self, session_id: str, kind: ChannelKind) -> None:
        self._kinds[session_id] = kind
        self._devices.pop(session_id, None)
        self._consumed.discard(session_id)

    def set_device(
        self, session_id: str, draft: ChannelDraft, info: DeviceInfo | UsbLocation
    ) -> None:
        """A fresh row starts a selection. Republishing its location keeps confirmed evidence."""
        if isinstance(info, UsbLocation) and info.key != draft.device:
            raise ValueError("device")
        row = info.info if isinstance(info, UsbLocation) else info
        if draft.kind != row.kind or self.get(session_id) != draft.kind:
            raise ValueError("kind")
        if isinstance(info, DeviceInfo):
            info = UsbLocation.for_device(info, draft.device) or info
        self._devices[session_id] = draft, info
        self._consumed.discard(session_id)

    def usb_location(self, session_id: str) -> UsbLocation | None:
        entry = self._devices.get(session_id)
        return entry[1] if entry and isinstance(entry[1], UsbLocation) else None

    def device(self, session_id: str) -> tuple[ChannelDraft, DeviceInfo] | None:
        entry = self._devices.get(session_id)
        if entry is None:
            return None
        draft, selection = entry
        return draft, selection.info if isinstance(selection, UsbLocation) else selection

    def device_for_open(self, session_id: str) -> tuple[ChannelDraft, DeviceInfo] | None:
        """A transient selection authorizes only one worker, even across sessions."""
        selection = self.device(session_id)
        if session_id in self._consumed:
            return None
        if selection and selection[0].device is None:
            self._consumed.add(session_id)
        return selection

    def get(self, session_id: str) -> ChannelKind:
        return self._kinds.get(session_id, ChannelKind.SERIAL)

    def policy(self, session_id: str) -> Retry | None:
        return self._policies.get(session_id)

    def set_policy(self, session_id: str, retry: Retry) -> None:
        self._policies[session_id] = retry

    def forget(self, session_id: str) -> None:
        self._devices.pop(session_id, None)
        self._consumed.discard(session_id)
        self._policies.pop(session_id, None)
        self._kinds.pop(session_id, None)


class TlsPasswordBook:
    """One-shot TLS key passwords: taken by the next backend open, never stored or logged."""

    def __init__(self) -> None:
        self._passwords: dict[str, str] = {}

    def set(self, session_id: str, password: str | None) -> None:
        if password:
            self._passwords[session_id] = password
        else:
            self._passwords.pop(session_id, None)

    def take(self, session_id: str) -> str | None:
        return self._passwords.pop(session_id, None)

    def clear(self, session_id: str) -> None:
        self._passwords.pop(session_id, None)

    def provider(self, session_id: str) -> Callable[[], str | None]:
        """A callable for the backend; each call consumes the password exactly once."""

        def take() -> str | None:
            return self.take(session_id)

        return take
