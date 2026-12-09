"""Translated texts of device records: labels, property names, values, tiers (UX99, UX102)."""

from __future__ import annotations

import time

from protobench.application.devices.device_list import DeviceEntry
from protobench.domain.devices import Prop
from protobench.presentation.context import UiContext

#: Enumerated property values that have a message ``device.value.<token>``.
ENUM_VALUES = frozenset(
    {
        "yes",
        "no",
        "in",
        "out",
        "control",
        "isochronous",
        "bulk",
        "interrupt",
        "removable",
        "fixed",
        "unknown",
        "usb",
        "bluetooth",
        "virtual",
        "i2c",
        "spi",
        "full",
        "half",
        "ethernet",
        "wifi",
        "loopback",
        "tunnel",
        "bridge",
        "ppp",
        "permanent",
        "random",
        "stolen",
        "set",
        "up",
        "down",
        "dormant",
        "lowerlayerdown",
        "notpresent",
        "testing",
        "any",
        "alias",
        "history",
    }
)


def group_text(ctx: UiContext, prop: Prop) -> str:
    """Heading of a property group, with its argument (interface 0, endpoint 0x81)."""
    if prop.group_arg:
        return ctx.t(f"device.group_arg.{prop.group_id}", arg=prop.group_arg)
    return ctx.t(f"device.group.{prop.group_id}")


def value_text(ctx: UiContext, prop: Prop) -> str:
    """The shown value: raw text, or the translated token of an enumerated value."""
    if prop.enum and prop.value in ENUM_VALUES:
        return ctx.t(f"device.value.{prop.value}")
    return prop.value


def seen_text(seconds: int) -> str:
    """Last-seen time as ``2026-12-09 14:03`` (local time; digits only, no words)."""
    if seconds <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def entry_lines(ctx: UiContext, entry: DeviceEntry, canonical: bool) -> tuple[str, str]:
    """Main line and second line of a list item (UX99)."""
    system = entry.system_name
    alias = entry.alias
    if canonical or not alias:
        main = system
    else:
        main = alias
    if alias:
        other = system if not canonical else alias
    else:
        other = ctx.t("connection.no_alias")
    if entry.description:
        other = ctx.t("connection.second_line", other=other, detail=entry.description)
    if not entry.present:
        main = ctx.t("connection.absent_item", name=main, seen=seen_text(entry.last_seen))
    elif entry.is_new:
        main = ctx.t("connection.new_item", name=main)
    return main, other


def key_text(ctx: UiContext, entry: DeviceEntry) -> str:
    """ "Identified by" text of the frame (UX97)."""
    if entry.duplicate:
        return ctx.t("devices.warning.duplicate")
    if entry.key is None:
        return ctx.t("devices.warning.no_identity")
    return ctx.t(f"device.tier.{entry.key.tier}", value=entry.key.value)
