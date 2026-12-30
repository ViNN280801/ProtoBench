"""Saved channel snapshots, independent of the settings profile and of live channels."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from protobench_ui.application.devices.aliases import AliasRecord, AliasRegistry
from protobench_ui.application.static_png import valid_png
from protobench_transports.devices import (
    ChannelKind,
    DeviceKey,
    clean_text,
    endpoint_key,
    is_global_mac,
    normalise_mac,
)
from protobench_transports.ethernet_settings import EthernetSettings
from protobench_transports.network import (
    TcpSettings,
    UdpSettings,
    tcp_settings_error,
    udp_settings_error,
)
from protobench_transports.usb_settings import UsbSettings, HidSettings
from protobench_transports.serial_settings import SerialSettings

MAX_DELAY = 600_000
MAX_IMAGE_BYTES = 600 * 1024
MAX_IMAGE_SIDE = 384
MAX_PHOTO_FILE_BYTES = 24 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Retry:
    enabled: bool = False
    initial_ms: int = 500
    maximum_ms: int = 30000

    def __post_init__(self) -> None:
        if not 1 <= self.initial_ms <= self.maximum_ms <= MAX_DELAY:
            raise ValueError("reconnect")


def _check_ethernet_key(key: DeviceKey) -> None:
    if key.tier == "mac" and (
        not is_global_mac(key.value) or normalise_mac(key.value) != key.value
    ):
        raise ValueError("$.device.value")
    if key.tier not in ("mac", "os_id"):
        raise ValueError("$.device.tier")


type ChannelSettings = (
    SerialSettings | TcpSettings | UdpSettings | UsbSettings | HidSettings | EthernetSettings
)


@dataclass(frozen=True, slots=True)
class ChannelDraft:
    settings: ChannelSettings
    retry: Retry = Retry()
    device: DeviceKey | None = None

    @property
    def kind(self) -> ChannelKind:
        if isinstance(self.settings, SerialSettings):
            return ChannelKind.SERIAL
        if isinstance(self.settings, UsbSettings):
            return ChannelKind.USB
        if isinstance(self.settings, HidSettings):
            return ChannelKind.HID
        if isinstance(self.settings, EthernetSettings):
            return ChannelKind.ETHERNET
        if isinstance(self.settings, UdpSettings):
            return ChannelKind.UDP
        return ChannelKind.TCP_CLIENT if self.settings.role == "client" else ChannelKind.TCP_SERVER

    def default_key(self) -> DeviceKey | None:
        value = self.settings
        if isinstance(value, SerialSettings) and value.port:
            return DeviceKey("path", value.port)
        if isinstance(value, TcpSettings) and value.role == "client" and value.host:
            return endpoint_key(value.host, value.port)
        if isinstance(value, UdpSettings) and not value.reply_to_last_sender and value.remote_host:
            return endpoint_key(value.remote_host, value.remote_port)
        return None

    @property
    def effective_key(self) -> DeviceKey | None:
        return self.device or self.default_key()

    def equivalent(self, other: ChannelDraft) -> bool:
        """The panel may store an explicit key for the same path or network endpoint."""
        return (
            self.settings == other.settings
            and self.retry == other.retry
            and self.effective_key == other.effective_key
        )

    def check_identity(self) -> None:
        key = self.device
        if not key:
            return
        if self.kind in (ChannelKind.USB, ChannelKind.HID):
            if key.tier not in ("serial", "location") or not key.value.startswith("usb:"):
                raise ValueError("$.device")
        elif self.kind == ChannelKind.ETHERNET:
            _check_ethernet_key(key)
        elif self.kind == ChannelKind.SERIAL:
            if key.tier not in ("serial", "location", "path"):
                raise ValueError("$.device.tier")
            if key.tier == "path" and self.default_key() and self.default_key() != key:
                raise ValueError("$.device.value")
        elif self.kind == ChannelKind.TCP_CLIENT or key.tier == "endpoint":
            if self.default_key() != key:
                raise ValueError("$.device.value")
        elif key.tier not in ("mac", "os_id"):
            raise ValueError("$.device.tier")

    def error(self) -> str:
        if isinstance(self.settings, TcpSettings):
            return tcp_settings_error(self.settings)
        if isinstance(self.settings, UdpSettings):
            return udp_settings_error(self.settings)
        if isinstance(self.settings, (UsbSettings, HidSettings)):
            return "" if self.device else "connection_profiles.choose_device"
        if isinstance(self.settings, EthernetSettings):
            return self.settings.error() if self.device else "connection_profiles.choose_device"
        if not self.settings.port.strip() and self.device is None:
            return "connection_profiles.choose_device"
        return ""


@dataclass(frozen=True, slots=True)
class ConnectionProfile:
    name: str
    channel: ChannelDraft
    alias: AliasRecord | None = None
    # Canonical UTF-8 protocol document, never interpreted or executed on import.
    protocol: bytes | None = None
    extras: str = ""
    image_png: bytes | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.name or clean_text(self.name, 120) != self.name:
            raise ValueError("name")
        if self.image_png is not None and not valid_png(
            self.image_png,
            max_bytes=MAX_IMAGE_BYTES,
            max_width=MAX_IMAGE_SIDE,
            max_height=MAX_IMAGE_SIDE,
        ):
            raise ValueError("$.image_png")
        self.channel.check_identity()
        if self.channel.error():
            raise ValueError("settings")
        if self.alias and (
            self.alias.kind != self.channel.kind or self.alias.key != self.channel.effective_key
        ):
            raise ValueError("alias")


@dataclass(frozen=True, slots=True)
class ProfileEntry:
    path: Path
    profile: ConnectionProfile
    migrated: bool
    modified: float


class ProfileConflict(ValueError):
    """Another writer is active or has already changed this file."""


class ImportIssue(ValueError):
    """Source position and optional newer-format writer for translated diagnostics."""

    def __init__(self, path: str, line: int, writer: str = "") -> None:
        super().__init__(path)
        self.path = path
        self.line = line
        self.writer = writer


class ProfileFiles(Protocol):
    """Storage port. Managed file names are independent of all user input."""

    def list_profiles(self) -> tuple[list[ProfileEntry], int]: ...
    def copies(self, path: Path) -> list[Path]: ...
    def change(
        self, path: Path, before: ConnectionProfile | None, after: ConnectionProfile | None
    ) -> None: ...
    def new_path(self) -> Path: ...
    def read(self, path: Path) -> tuple[ConnectionProfile, bool]: ...
    def read_protocol(self, path: Path) -> bytes: ...
    def read_photo(self, path: Path) -> bytes: ...
    def read_aliases(self, path: Path) -> tuple[AliasRegistry, bool]: ...
    def export(self, path: Path, profile: ConnectionProfile) -> None: ...
    def export_aliases(self, path: Path, registry: AliasRegistry) -> None: ...
    def encode_draft(self, draft: ChannelDraft) -> str: ...
    def decode_draft(self, text: str) -> ChannelDraft: ...
