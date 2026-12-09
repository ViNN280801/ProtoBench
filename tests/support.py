"""Helpers shared by the tests (``tests`` is on ``sys.path``: pytest ``pythonpath``)."""

from __future__ import annotations

from protobench.application.ports import SyncStatus


class MemoryStore:
    """In-memory :class:`~protobench.application.ports.SettingsStore` for unit tests."""

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values: dict[str, str] = dict(values or {})
        self.syncs = 0
        self.sync_status = SyncStatus.OK  # a test sets a failure here

    def read(self, name: str) -> str | None:
        return self.values.get(name)

    def write(self, name: str, text: str) -> None:
        self.values[name] = text

    def remove(self, name: str) -> None:
        self.values.pop(name, None)

    def names(self) -> list[str]:
        return list(self.values)

    def sync(self) -> SyncStatus:
        self.syncs += 1
        return self.sync_status
