"""The settings facade: the only way the program reads and writes persisted values."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from protobench_ui.application.ports import SettingsStore, SyncStatus
from protobench_ui.application.settings.keys import AnyKey, IntCodec, SettingKey, SettingsRegistry
from protobench_core.validation import Issue, issue

_log = logging.getLogger(__name__)

#: Format of the saved settings; raised when a key changes its meaning (VERSIONING.md: MINOR).
CURRENT_FORMAT = 1
FORMAT_KEY = SettingKey("meta/format", CURRENT_FORMAT, IntCodec(1, 1_000_000), in_profile=False)

type Migration = Callable[[SettingsStore], None]
type Listener = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class MigrationReport:
    """What :meth:`Settings.migrate` found: the stored format and what was done."""

    found: int | None
    applied: tuple[int, ...]
    newer: bool


class SettingValueError(ValueError):
    """A value refused by its key's codec or validator."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class Settings:
    """Typed access to the store: invalid or old stored values fall back to the default."""

    def __init__(self, store: SettingsStore, registry: SettingsRegistry) -> None:
        self._store = store
        self._registry = registry
        self._listeners: list[Listener] = []
        if registry.get(FORMAT_KEY.name) is None:
            registry.register(FORMAT_KEY)

    @property
    def registry(self) -> SettingsRegistry:
        """The registry of known keys."""
        return self._registry

    def get[T](self, key: SettingKey[T]) -> T:
        """Return the stored value of ``key`` or its default when absent or invalid."""
        text = self._store.read(key.name)
        if text is None:
            return key.default
        try:
            return key.decode(text)
        except ValueError:
            _log.warning("setting %s: invalid stored value, default used", key.name)
            return key.default

    def set[T](self, key: SettingKey[T], value: T) -> None:
        """Store ``value``; raise :class:`SettingValueError` when the key refuses it."""
        try:
            text = key.encode(value)
        except ValueError as exc:
            raise SettingValueError(key.name) from exc
        self._write(key.name, text)

    def has(self, key: AnyKey) -> bool:
        """True when a valid value of ``key`` is stored (not only its default)."""
        text = self._store.read(key.name)
        if text is None:
            return False
        try:
            key.decode(text)
        except ValueError:
            return False
        return True

    def reset(self, key: AnyKey) -> None:
        """Remove the stored value of ``key`` so that its default applies."""
        if self._store.read(key.name) is not None:
            self._store.remove(key.name)
            self._notify(key.name)

    def reset_profile(self) -> None:
        """Return every profile key to its default."""
        for key in self._registry:
            if key.in_profile:
                self.reset(key)
        self._store.sync()

    def text_of(self, key: AnyKey) -> str:
        """Return the stored text of ``key``, or the text of its default."""
        text = self._store.read(key.name)
        if text is not None:
            try:
                key.decode(text)
            except ValueError:
                text = None
        return text if text is not None else _default_text(key)

    def profile_texts(self) -> dict[str, str]:
        """Return the text of every profile key (stored or default), for an export."""
        return {key.name: self.text_of(key) for key in self._registry if key.in_profile}

    def check_text(self, name: str, text: str) -> bool:
        """Tell whether ``text`` is a valid stored text for the key ``name``."""
        key = self._registry.get(name)
        if key is None:
            return False
        try:
            key.decode(text)
        except ValueError:
            return False
        return True

    def apply_texts(self, texts: Mapping[str, str]) -> None:
        """Store already checked texts (a validated profile import)."""
        for name, text in texts.items():
            if not self.check_text(name, text):
                raise SettingValueError(name)
        for name, text in texts.items():
            self._write(name, text)
        self._store.sync()

    def migrate(self, migrations: Mapping[int, Migration] | None = None) -> MigrationReport:
        """Bring the store to :data:`CURRENT_FORMAT`.

        ``migrations[n]`` converts format ``n`` to ``n + 1``. A store from a newer version is
        left as it is: its format marker is not lowered, the start-up check keeps the keys
        this version does not know (when they pass the grammar and the ``@`` rule), and each
        known value is still checked when read.
        """
        steps = migrations or {}
        text = self._store.read(FORMAT_KEY.name)
        found: int | None
        try:
            found = FORMAT_KEY.decode(text) if text is not None else None
        except ValueError:
            found = None
        if found is not None and found > CURRENT_FORMAT:
            return MigrationReport(found, (), True)
        applied: list[int] = []
        version = found if found is not None else CURRENT_FORMAT
        while version < CURRENT_FORMAT:
            step = steps.get(version)
            if step is not None:
                step(self._store)
                applied.append(version)
            version += 1
        self._write(FORMAT_KEY.name, str(CURRENT_FORMAT))
        self._store.sync()
        return MigrationReport(found, tuple(applied), False)

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener(name)`` after each change; return the unsubscribe function."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def refresh(self) -> Issue | None:
        """Refresh a snapshot-backed store for a merge, or do nothing for memory stores."""
        refresh = getattr(self._store, "refresh", None)
        if refresh is None:
            return None
        status = refresh()
        if status is SyncStatus.OK:
            return None
        _log.warning("settings could not be refreshed: %s", status)
        return issue("settings.save_failed")

    def sync(self) -> Issue | None:
        """Flush the store; return the issue to show when the file could not be written."""
        status = self._store.sync()
        if status is SyncStatus.OK:
            return None
        _log.warning("settings could not be saved: %s", status)
        return issue("settings.save_failed")

    def _write(self, name: str, text: str) -> None:
        if self._store.read(name) == text:
            return
        self._store.write(name, text)
        self._notify(name)

    def _notify(self, name: str) -> None:
        for listener in tuple(self._listeners):
            listener(name)


def _default_text(key: AnyKey) -> str:
    # The key checked its default when it was created.
    return key.encode(key.default)  # type: ignore[arg-type]
