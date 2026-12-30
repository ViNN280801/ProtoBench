"""A settings store in memory: the program runs on it when its settings file cannot be used."""

from __future__ import annotations

from protobench_ui.application.ports import SyncStatus


class MemorySettingsStore:
    """:class:`~protobench_ui.application.ports.SettingsStore` that keeps values in memory only."""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}

    def read(self, name: str) -> str | None:
        return self._values.get(name)

    def write(self, name: str, text: str) -> None:
        self._values[name] = text

    def remove(self, name: str) -> None:
        self._values.pop(name, None)

    def names(self) -> list[str]:
        return list(self._values)

    def sync(self) -> SyncStatus:
        return SyncStatus.OK
