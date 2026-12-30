"""Translated texts of device records: labels, property names, values, tiers (UX99, UX102)."""

from __future__ import annotations

import html
import time

from protobench_ui.application.devices.device_list import DeviceEntry
from protobench_ui.application.i18n.format import format_text
from protobench_transports.devices import Prop
from protobench_ui.presentation.context import UiContext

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


def escape_tooltip(text: str) -> str:
    """Escape device or file text for an HTML text node."""
    return html.escape(text, quote=True)


def literal_tooltip(text: str) -> str:
    """Keep plain text untouched and make Qt decode escaped entities exactly once."""
    escaped = escape_tooltip(text)
    if escaped == text:
        return text
    return f'<span style="white-space: pre-wrap">{escaped}</span>'


def value_text(ctx: UiContext, prop: Prop) -> str:
    """The shown value: raw text, or the translated token of an enumerated value."""
    if prop.enum and prop.value in ENUM_VALUES:
        return ctx.t(f"device.value.{prop.value}")
    return prop.value


def seen_text(ctx: UiContext, seconds: int) -> str:
    """Last-seen time in the current language's numeric date format."""
    if seconds <= 0:
        return ""
    try:
        local = time.localtime(seconds)
    except (OSError, OverflowError, ValueError):
        return ""
    return format_text(
        ctx.t("device.date_format"),
        {
            "day": f"{local.tm_mday:02d}",
            "month": f"{local.tm_mon:02d}",
            "year": f"{local.tm_year:04d}",
            "time": f"{local.tm_hour:02d}:{local.tm_min:02d}",
        },
    )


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
    detail = short_key(ctx, entry)
    if detail:
        other = ctx.t("connection.second_line", other=other, key=detail)
    if not entry.present:
        main = ctx.t("connection.absent_item", name=main, seen=seen_text(ctx, entry.last_seen))
    elif entry.is_new:
        main = ctx.t("connection.new_item", name=main)
    return main, other


def short_key(ctx: UiContext, entry: DeviceEntry) -> str:
    """VID:PID and serial when known, otherwise the stored identity key."""
    info = entry.info
    fingerprint = entry.fingerprint
    vid = info.prop("vid") if info is not None else (fingerprint.vid if fingerprint else "")
    pid = info.prop("pid") if info is not None else (fingerprint.pid if fingerprint else "")
    serial = info.prop("serial_number") if info is not None else ""
    if (not vid or not pid) and entry.key is not None and entry.key.value.startswith("usb:"):
        key_parts = entry.key.value.split(":")
        if len(key_parts) >= 3:
            vid, pid = vid or key_parts[1], pid or key_parts[2]
        if not serial and entry.key.tier == "serial" and len(key_parts) >= 4:
            serial = key_parts[3]
    parts: list[str] = []
    if vid or pid:
        parts.append(f"{vid}:{pid}")
    if serial:
        parts.append(ctx.t("device.short_serial", value=serial))
    if parts:
        return " - ".join(parts)
    return entry.key.value if entry.key is not None else entry.description


def key_text(ctx: UiContext, entry: DeviceEntry) -> str:
    """ "Identified by" text of the frame (UX97)."""
    if entry.duplicate:
        return ctx.t("devices.warning.duplicate")
    if entry.key is None:
        return ctx.t("devices.warning.no_identity")
    return ctx.t(f"device.tier.{entry.key.tier}", value=entry.key.value)
