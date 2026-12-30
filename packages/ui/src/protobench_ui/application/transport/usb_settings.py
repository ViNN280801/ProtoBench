"""Flat, validated keys for the last USB and HID transfer parameters."""

from __future__ import annotations

from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.keys import (
    AnyKey,
    BoolCodec,
    ChoiceCodec,
    IntCodec,
    SettingKey,
)
from protobench_transports.usb_settings import (
    REPORT_TYPES,
    TRANSFER_TYPES,
    USB_LIMITS,
    HID_LIMITS,
    UsbSettings,
    HidSettings,
)


def _numbers(
    group: str, defaults: object, limits: dict[str, tuple[int, int]]
) -> dict[str, SettingKey[int]]:
    return {
        name: SettingKey(
            f"{group}/{name}", getattr(defaults, name), IntCodec(lo, hi), in_profile=False
        )
        for name, (lo, hi) in limits.items()
    }


_USB = _numbers("usb", UsbSettings(), USB_LIMITS)
_HID = _numbers("hid", HidSettings(), HID_LIMITS)
_TRANSFER = SettingKey("usb/transfer", "bulk", ChoiceCodec(TRANSFER_TYPES), in_profile=False)
_DETACH = SettingKey("usb/detach", False, BoolCodec(), in_profile=False)
_REPORT = SettingKey("hid/report", "output", ChoiceCodec(REPORT_TYPES), in_profile=False)
USB_KEYS: tuple[AnyKey, ...] = (*_USB.values(), *_HID.values(), _TRANSFER, _DETACH, _REPORT)


class UsbSettingsFacade:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def load_usb(self) -> UsbSettings:
        get = self._settings.get
        return UsbSettings(
            transfer=get(_TRANSFER),
            detach=get(_DETACH),
            **{name: get(key) for name, key in _USB.items()},
        )

    def load_hid(self) -> HidSettings:
        get = self._settings.get
        return HidSettings(report=get(_REPORT), **{name: get(key) for name, key in _HID.items()})

    def save(self, value: UsbSettings | HidSettings) -> None:
        if isinstance(value, UsbSettings):
            self._settings.set(_TRANSFER, value.transfer)
            self._settings.set(_DETACH, value.detach)
            keys = _USB
        else:
            self._settings.set(_REPORT, value.report)
            keys = _HID
        for name, key in keys.items():
            self._settings.set(key, getattr(value, name))
