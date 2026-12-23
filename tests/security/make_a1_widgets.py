"""Programmatic inputs for A1 widget markup-injection findings."""

from __future__ import annotations

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.application.devices.device_list import DeviceEntry
from protobench.domain.devices import ChannelKind, DeviceInfo, Prop
from protobench.domain.network import TcpSettings

DEVICE_TOKEN = "ZQXW9"
PROFILE_TOKEN = "QZX9P"


def device_markup_value() -> str:
    return f"<font color='#ff0000'>{DEVICE_TOKEN}</font>"


def profile_markup_name() -> str:
    return f"<font color='#ff0000'>{PROFILE_TOKEN}</font>"


def device_entry() -> DeviceEntry:
    info = DeviceInfo(
        ChannelKind.SERIAL,
        (),
        "dev-plain",
        "loop",
        properties=(Prop("protobench", "system_name", device_markup_value(), "test"),),
    )
    return DeviceEntry(ChannelKind.SERIAL, None, info, None, True)


def profile_with_markup_name() -> ConnectionProfile:
    draft = ChannelDraft(TcpSettings(host="127.0.0.1", port=12345))
    return ConnectionProfile(profile_markup_name(), draft)
