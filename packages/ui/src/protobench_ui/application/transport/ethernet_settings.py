"""Last usable Ethernet parameters. Device identity belongs to the session."""

from dataclasses import fields
from typing import Any

from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.keys import BoolCodec, IntCodec, SettingKey, StrCodec
from protobench_transports.ethernet_settings import EthernetSettings, LIMITS, TEXT


def _key(name: str) -> SettingKey[Any]:
    key = "ethernet/" + name
    default = getattr(EthernetSettings(), name)
    if name in TEXT:
        return SettingKey(key, default, StrCodec(TEXT[name]), in_profile=False)
    if name in LIMITS:
        return SettingKey(key, default, IntCodec(*LIMITS[name]), in_profile=False)
    return SettingKey(key, default, BoolCodec(), in_profile=False)


_KEYS = {f.name: _key(f.name) for f in fields(EthernetSettings)}
ETHERNET_KEYS = tuple(_KEYS.values())


class EthernetSettingsFacade:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def load(self) -> EthernetSettings:
        try:
            return EthernetSettings(
                **{name: self._settings.get(key) for name, key in _KEYS.items()}
            )
        except ValueError:
            return EthernetSettings()

    def save(self, value: EthernetSettings) -> None:
        for name, key in _KEYS.items():
            self._settings.set(key, getattr(value, name))
