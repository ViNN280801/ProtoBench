"""The per-PC alias registry (A77, A78): user names of devices, keyed by identity keys.

The registry is stored as one JSON text through the settings facade: ``QSettings`` treats
``/`` and ``\\`` in key names as group separators, and device keys contain ``/``. An alias
never moves to another device by itself; the fingerprint is kept to show an absent device
and to hint at the same device on another socket.
"""

from __future__ import annotations

import json
import logging
import re
from uuid import NAMESPACE_URL, uuid5
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import cast

from protobench_ui.application.edits import Edit
from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.keys import (
    MAX_TEXT,
    BoolCodec,
    SettingKey,
    StrCodec,
    StrListCodec,
)
from protobench_transports.devices import (
    MAX_VALUE,
    TIER_ORDER,
    ChannelKind,
    DeviceInfo,
    DeviceKey,
    clean_text,
)

_log = logging.getLogger(__name__)

FORMAT = 1
_FP_FIELDS = ("system_name", "description", "manufacturer", "product", "vid", "pid")
MAX_ALIAS = 120
MAX_RECORDS = 200
_MAX_FIELD = 256

#: Message ids of refusals (shown to the user).
ERROR_TAKEN = "devices.error.alias_taken"
ERROR_TOO_LONG = "devices.error.alias_too_long"
ERROR_FULL = "devices.error.registry_full"
ERROR_REFERENCE = "devices.error.alias_reference"
ERROR_ID = "devices.error.alias_id"
ERROR_CONFLICT = "devices.error.alias_conflict"


class AliasError(ValueError):
    """A refused change; ``message_id`` is the message shown to the user."""

    def __init__(self, message_id: str) -> None:
        super().__init__(message_id)
        self.message_id = message_id


class AliasFormatError(ValueError):
    """Stored text that is not an alias registry."""


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """What the device looked like when it was named."""

    system_name: str = ""
    description: str = ""
    manufacturer: str = ""
    product: str = ""
    vid: str = ""
    pid: str = ""

    @classmethod
    def of(cls, info: DeviceInfo) -> Fingerprint:
        """Fingerprint of a scanned device."""
        return cls(
            system_name=info.system_name,
            description=info.description,
            manufacturer=info.prop("manufacturer"),
            product=info.prop("product"),
            vid=info.prop("vid"),
            pid=info.prop("pid"),
        )


def default_id(kind: str, tier: str, key: str) -> str:
    """Stable portable ID, independent of display name and record order."""
    return str(uuid5(NAMESPACE_URL, f"protobench:aliases:{kind}:{tier}:{key}"))


@dataclass(frozen=True, slots=True)
class AliasRecord:
    """One alias: the key it was made with, the name, the fingerprint, seen times (Unix s)."""

    kind: ChannelKind
    key: DeviceKey
    alias: str
    fingerprint: Fingerprint
    first_seen: int = 0
    last_seen: int = 0
    extras: str = ""
    entry_id: str = ""

    @property
    def portable_id(self) -> str:
        return self.entry_id or default_id(self.kind.value, self.key.tier, self.key.value)


def check_alias(text: str) -> str:
    """Return ``text`` cleaned for use as an alias; raise :class:`AliasError` when too long."""
    alias = clean_text(text, limit=MAX_ALIAS + 1)
    if len(alias) > MAX_ALIAS:
        raise AliasError(ERROR_TOO_LONG)
    return alias


class AliasRegistry:
    """Immutable set of aliases; every change returns a new registry."""

    __slots__ = ("_records", "extras")

    def __init__(self, records: Iterable[AliasRecord] = (), extras: str = "") -> None:
        self.extras = extras
        self._records: dict[tuple[ChannelKind, DeviceKey], AliasRecord] = {}
        for record in records:
            self._records[(record.kind, record.key)] = record

    def __len__(self) -> int:
        return len(self._records)

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, AliasRegistry)
            and self._records == other._records
            and self.extras == other.extras
        )

    def __hash__(self) -> int:
        return hash((frozenset(self._records.items()), self.extras))

    def records(self, kind: ChannelKind | None = None) -> tuple[AliasRecord, ...]:
        """Every record, or the records of ``kind``, in insertion order."""
        return tuple(r for r in self._records.values() if kind is None or r.kind == kind)

    def get(self, kind: ChannelKind, key: DeviceKey) -> AliasRecord | None:
        """The record made with ``key``, or ``None``."""
        return self._records.get((kind, key))

    def find(self, kind: ChannelKind, keys: Iterable[DeviceKey]) -> AliasRecord | None:
        """The record of the strongest of ``keys`` that has one."""
        for key in sorted(keys, key=lambda k: k.rank):
            record = self._records.get((kind, key))
            if record is not None:
                return record
        return None

    def with_alias(
        self,
        kind: ChannelKind,
        key: DeviceKey,
        alias: str,
        fingerprint: Fingerprint,
        now: int,
    ) -> AliasRegistry:
        """Name the device of ``key``; an empty alias removes the name (UX108)."""
        text = check_alias(alias)
        if not text:
            return self.without(kind, key)
        folded = text.casefold()
        for record in self._records.values():
            if record.kind == kind and record.key != key and record.alias.casefold() == folded:
                raise AliasError(ERROR_TAKEN)
        old = self._records.get((kind, key))
        if old is None and len(self._records) >= MAX_RECORDS:
            raise AliasError(ERROR_FULL)
        first = old.first_seen if old is not None and old.first_seen else now
        clean = Fingerprint(
            **{n: clean_text(getattr(fingerprint, n), _MAX_FIELD) for n in _FP_FIELDS}
        )
        record = AliasRecord(
            kind,
            key,
            text,
            clean,
            first,
            now,
            old.extras if old else "",
            old.entry_id if old else "",
        )
        records = dict(self._records)
        records[(kind, key)] = record
        return AliasRegistry(records.values(), self.extras)

    def with_record(
        self, kind: ChannelKind, key: DeviceKey, record: AliasRecord | None
    ) -> AliasRegistry:
        """Put ``record`` at ``key`` as it is (``None`` removes it); the other records stay."""
        if record is None:
            return self.without(kind, key)
        if record.kind != kind or record.key != key:
            raise ValueError("record identity does not match its slot")
        alias = check_alias(record.alias)
        if not alias:
            raise ValueError("an alias record needs a name")
        folded = alias.casefold()
        for other in self._records.values():
            if other.kind == kind and other.key != key and other.alias.casefold() == folded:
                raise AliasError(ERROR_TAKEN)
        if (kind, key) not in self._records and len(self._records) >= MAX_RECORDS:
            raise AliasError(ERROR_FULL)
        clean = Fingerprint(
            **{n: clean_text(getattr(record.fingerprint, n), _MAX_FIELD) for n in _FP_FIELDS}
        )
        checked = replace(record, alias=alias, fingerprint=clean)
        if self._records.get((kind, key)) == checked:
            return self
        records = dict(self._records)
        records[(kind, key)] = checked
        return AliasRegistry(records.values(), self.extras)

    def without(self, kind: ChannelKind, key: DeviceKey) -> AliasRegistry:
        """Forget the alias of ``key`` (UX103 "forget")."""
        if (kind, key) not in self._records:
            return self
        records = dict(self._records)
        del records[(kind, key)]
        return AliasRegistry(records.values(), self.extras)

    def touched(self, kind: ChannelKind, keys: Iterable[DeviceKey], now: int) -> AliasRegistry:
        """Set ``last_seen`` of the records of ``keys`` to ``now``."""
        records = dict(self._records)
        changed = False
        for key in keys:
            old = records.get((kind, key))
            if old is not None and old.last_seen != now:
                records[(kind, key)] = replace(old, last_seen=now)
                changed = True
        return AliasRegistry(records.values(), self.extras) if changed else self

    # --- JSON -------------------------------------------------------------------------

    def to_json(self) -> str:
        """The stored text (compact JSON, non-ASCII kept)."""
        items = [
            {
                **({"extras": r.extras} if r.extras else {}),
                **({"id": r.entry_id} if r.entry_id else {}),
                "kind": r.kind.value,
                "tier": r.key.tier,
                "key": r.key.value,
                "alias": r.alias,
                "first_seen": r.first_seen,
                "last_seen": r.last_seen,
                "fingerprint": {
                    "system_name": r.fingerprint.system_name,
                    "description": r.fingerprint.description,
                    "manufacturer": r.fingerprint.manufacturer,
                    "product": r.fingerprint.product,
                    "vid": r.fingerprint.vid,
                    "pid": r.fingerprint.pid,
                },
            }
            for r in self._records.values()
        ]
        return json.dumps(
            {
                "format": FORMAT,
                "aliases": items,
                **({"extras": self.extras} if self.extras else {}),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, text: str) -> AliasRegistry:
        """Parse stored text; a bad record is skipped, a bad document raises.

        Raises :class:`AliasFormatError` for text that is not a registry of this format.
        """
        if len(text) > MAX_TEXT:
            raise AliasFormatError("too long")
        if not text.strip():
            return cls()
        try:
            loaded: object = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise AliasFormatError("not JSON") from exc
        if not isinstance(loaded, dict):
            raise AliasFormatError("not an object")
        doc = cast(dict[str, object], loaded)
        if doc.get("format") != FORMAT:
            raise AliasFormatError("unknown format")
        items = doc.get("aliases")
        if not isinstance(items, list):
            raise AliasFormatError("no alias list")
        records: list[AliasRecord] = []
        seen_alias: set[tuple[ChannelKind, str]] = set()
        for item in cast(list[object], items)[:MAX_RECORDS]:
            record = _record_of(item)
            if record is None:
                _log.warning("alias registry: a bad record skipped")
                continue
            folded = (record.kind, record.alias.casefold())
            if folded in seen_alias:
                _log.warning("alias registry: a repeated alias skipped")
                continue
            seen_alias.add(folded)
            records.append(record)
        return cls(records, _stored_extras(doc))


def _stored_extras(data: Mapping[str, object]) -> str:
    text = data.get("extras")
    if not isinstance(text, str) or not text:
        return ""
    try:
        decoded: object = json.loads(text)
        if isinstance(decoded, dict):
            return text
    except (ValueError, RecursionError):
        pass
    return ""


def _text(value: object, limit: int = _MAX_FIELD) -> str | None:
    if not isinstance(value, str) or len(value) > limit:
        return None
    return clean_text(value, limit)


def _seconds(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**40:
        return None
    return value


def _record_of(item: object) -> AliasRecord | None:
    if not isinstance(item, dict):
        return None
    data = cast(dict[str, object], item)
    kind_text, tier, key_text = (
        data.get("kind"),
        data.get("tier"),
        _text(data.get("key"), MAX_VALUE),
    )
    alias = _text(data.get("alias"), MAX_ALIAS)
    first, last = _seconds(data.get("first_seen", 0)), _seconds(data.get("last_seen", 0))
    fp = data.get("fingerprint", {})
    if (
        not isinstance(kind_text, str)
        or kind_text not in {k.value for k in ChannelKind}
        or tier not in TIER_ORDER
        or not key_text
        or not alias
        or first is None
        or last is None
        or not isinstance(fp, dict)
    ):
        return None
    fields = cast(Mapping[str, object], fp)
    texts = {name: _text(fields.get(name, "")) for name in _FP_FIELDS}
    if any(v is None for v in texts.values()):
        return None
    try:
        key = DeviceKey(tier, key_text)
    except ValueError:
        return None
    entry_id = data.get("id", "")
    if not isinstance(entry_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,64}", entry_id):
        return None
    return AliasRecord(
        kind=ChannelKind(kind_text),
        entry_id=entry_id,
        key=key,
        alias=alias,
        fingerprint=Fingerprint(**{k: v or "" for k, v in texts.items()}),
        first_seen=first,
        last_seen=last,
        extras=_stored_extras(data),
    )


def _valid_registry_text(text: str) -> bool:
    try:
        AliasRegistry.from_json(text)
    except AliasFormatError:
        return False
    return True


#: The registry text (A77). Not part of the exported look-and-feel profile: aliases describe
#: this PC's hardware and travel in their own ``protobench.aliases`` file.
ALIASES = SettingKey(
    "devices/aliases",
    "",
    StrCodec(max_length=MAX_TEXT),
    validator=_valid_registry_text,
    in_profile=False,
)
#: The "canonical view" check box (UX100: one app-wide setting, on by default).
CANONICAL_VIEW = SettingKey("devices/canonical_view", True, BoolCodec())
#: Recently entered serial paths and TCP/UDP targets, encoded by the application history.
DEVICE_HISTORY = SettingKey(
    "devices/history",
    (),
    StrListCodec(max_items=64, max_item_length=600),
    in_profile=False,
)
#: Aliased devices for which the user chose "wait and connect" (UX103).
WAITING_DEVICES = SettingKey(
    "devices/waiting",
    (),
    StrListCodec(max_items=200, max_item_length=600),
    in_profile=False,
)

DEVICE_KEYS = (ALIASES, CANONICAL_VIEW, DEVICE_HISTORY, WAITING_DEVICES)

type BookListener = Callable[[], None]


class AliasBook:
    """The registry bound to the settings facade.

    ``last_seen`` is kept in memory while a device stays present and written when the set of
    present aliased devices of a type changes, so a 1 s poll does not write the settings file
    every second.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._registry = AliasRegistry.from_json(settings.get(ALIASES))
        self._baseline = self._registry
        self._baseline_text = settings.text_of(ALIASES)
        self._present: dict[ChannelKind, frozenset[DeviceKey]] = {}
        self._listeners: list[BookListener] = []
        self._dirty = False

    @property
    def registry(self) -> AliasRegistry:
        """The current registry."""
        return self._registry

    def rename(
        self, kind: ChannelKind, key: DeviceKey, alias: str, fingerprint: Fingerprint, now: int
    ) -> None:
        """Set, change or (empty text) remove an alias; raise :class:`AliasError`."""
        self._store(self._registry.with_alias(kind, key, alias, fingerprint, now))

    def forget(self, kind: ChannelKind, key: DeviceKey) -> None:
        """Remove the alias of ``key``."""
        self._store(self._registry.without(kind, key))

    def put(self, kind: ChannelKind, key: DeviceKey, record: AliasRecord | None) -> None:
        """Put one record back as it was (``None`` removes it); the other records stay."""
        self._store(self._registry.with_record(kind, key, record))

    def check_put(self, kind: ChannelKind, key: DeviceKey, record: AliasRecord | None) -> None:
        """Validate an undo/redo restore against the latest external registry."""
        self._merge(self._registry.with_record(kind, key, record))

    def rename_command(
        self, kind: ChannelKind, key: DeviceKey, alias: str, fingerprint: Fingerprint, now: int
    ) -> AliasEdit | None:
        """The undoable form of :meth:`rename`; ``None`` when the alias stays the same.

        Raises :class:`AliasError` exactly as :meth:`rename` does.
        """
        after = self._registry.with_alias(kind, key, alias, fingerprint, now).get(kind, key)
        before = self._registry.get(kind, key)
        if before is None and after is None:
            return None
        if before is not None and after is not None:
            if replace(after, last_seen=before.last_seen) == before:
                return None
        if after is None:
            assert before is not None
            return AliasEdit(self, kind, key, before, None, "forget_device", before.alias)
        return AliasEdit(self, kind, key, before, after, "rename_device", after.alias)

    def forget_command(self, kind: ChannelKind, key: DeviceKey) -> AliasEdit | None:
        """The undoable form of :meth:`forget`; ``None`` when there is no alias."""
        before = self._registry.get(kind, key)
        if before is None:
            return None
        return AliasEdit(self, kind, key, before, None, "forget_device", before.alias)

    def import_command(
        self, incoming: AliasRegistry, replace_name: Callable[[AliasRecord, AliasRecord], bool]
    ) -> AliasImport | None:
        """Resolve every conflict before committing the batch, including name swaps."""
        _check_ids(self.registry, incoming)
        _check_references(self.registry, incoming)
        changed: list[AliasRecord] = []
        for record in incoming.records():
            old = self.registry.get(record.kind, record.key)
            if old:
                if old.alias != record.alias and not replace_name(old, record):
                    # Keeping the local name must not discard the incoming ID and
                    # leave imported extension references pointing at a missing record.
                    record = replace(record, alias=old.alias)
                record = _import_record(old, record)
                if record == old:
                    continue
            changed.append(record)
        if incoming.extras and self.registry.extras and self.registry.extras != incoming.extras:
            raise AliasError(ERROR_CONFLICT)
        extras = incoming.extras or self.registry.extras
        if not changed and extras == self.registry.extras:
            return None
        keys = {(r.kind, r.key) for r in changed}
        before = tuple(r for r in self.registry.records() if (r.kind, r.key) in keys)
        command = AliasImport(self, before, tuple(changed), extras)
        command.validate(True)
        return command

    def apply_import(self, records: AliasRegistry) -> None:
        self._store(records)

    def check_import(self, records: AliasRegistry) -> None:
        merged = self._merge(records)
        try:
            ALIASES.encode(merged.to_json())
        except ValueError as exc:
            raise AliasError(ERROR_FULL) from exc

    def observe(self, kind: ChannelKind, present: Iterable[DeviceKey], now: int) -> None:
        """Note which keys of ``kind`` a scan saw; persist when the aliased set changes."""
        keys = frozenset(present)
        aliased = frozenset(k for k in keys if self._registry.get(kind, k) is not None)
        before = self._present.get(kind)
        self._present[kind] = aliased
        updated = self._registry.touched(kind, aliased, now)
        if before is not None and before != aliased:
            self._store(updated, force=True)
        else:
            self._dirty = self._dirty or updated is not self._registry
            self._registry = updated

    def flush(self) -> None:
        """Write the ``last_seen`` times kept in memory (on exit); nothing when none changed."""
        if self._dirty:
            self._store(self._registry, force=True)

    def subscribe(self, listener: BookListener) -> Callable[[], None]:
        """Call ``listener()`` after each stored change; return the unsubscribe function."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _store(self, registry: AliasRegistry, force: bool = False) -> None:
        if registry == self._registry and not force:
            return
        merged = self._merge(registry)
        try:
            ALIASES.encode(merged.to_json())
        except ValueError as exc:
            raise AliasError(ERROR_FULL) from exc
        self._registry = merged
        self._dirty = False
        self._settings.set(ALIASES, merged.to_json())
        if self._settings.sync() is None:
            self._baseline = merged
            self._baseline_text = merged.to_json()
        for listener in tuple(self._listeners):
            listener()

    def _merge(self, desired: AliasRegistry) -> AliasRegistry:
        if self._baseline_text:
            self._settings.set(ALIASES, self._baseline_text)
        else:
            self._settings.reset(ALIASES)
        if self._settings.refresh() is not None:
            raise AliasError(ERROR_CONFLICT)
        external = AliasRegistry.from_json(self._settings.get(ALIASES))
        keys = {
            key
            for registry in (self._baseline, desired, external)
            for record in registry.records()
            for key in ((record.kind, record.key),)
        }
        old = self._baseline.extras
        if old != desired.extras and old != external.extras and desired.extras != external.extras:
            raise AliasError(ERROR_CONFLICT)
        merged = AliasRegistry(extras=external.extras if old == desired.extras else desired.extras)
        for kind, key in sorted(
            keys, key=lambda item: (item[0].value, item[1].rank, item[1].value)
        ):
            before = self._baseline.get(kind, key)
            own = desired.get(kind, key)
            other = external.get(kind, key)
            record = _merged_record(before, own, other)
            if record is not None:
                merged = merged.with_record(kind, key, record)
        _check_ids(merged)
        _check_references(external, merged, complete=True)
        return merged


def _check_ids(*registries: AliasRegistry) -> None:
    owners: dict[str, tuple[ChannelKind, DeviceKey]] = {}
    for registry in registries:
        for record in registry.records():
            owner = (record.kind, record.key)
            if owners.setdefault(record.portable_id, owner) != owner:
                raise AliasError(ERROR_ID)


def _check_references(
    current: AliasRegistry, incoming: AliasRegistry, *, complete: bool = False
) -> None:
    """An extension anywhere in the old document may reference any ID.

    At commit, also check extensions added since the preview. Undo can remove
    the extensions and restore the previous ID in one transaction.
    """
    changed = any(
        (complete or record.entry_id)
        and (previous := current.get(record.kind, record.key))
        and previous.portable_id != record.portable_id
        for record in incoming.records()
    )
    if not changed:
        return
    if current.extras and (not complete or current.extras == incoming.extras):
        raise AliasError(ERROR_REFERENCE)
    for record in current.records():
        if record.extras:
            updated = incoming.get(record.kind, record.key)
            if not complete or (updated and updated.extras == record.extras):
                raise AliasError(ERROR_REFERENCE)


def _import_record(old: AliasRecord, record: AliasRecord) -> AliasRecord:
    if old.extras and record.extras and record.extras != old.extras:
        raise AliasError(ERROR_CONFLICT)
    return replace(
        old if old.alias == record.alias else record,
        extras=record.extras or old.extras,
        entry_id=record.entry_id or old.entry_id,
    )


def _core(record: AliasRecord) -> AliasRecord:
    return replace(record, last_seen=0)


def _merged_record(
    baseline: AliasRecord | None, own: AliasRecord | None, other: AliasRecord | None
) -> AliasRecord | None:
    own_changed = own != baseline
    other_changed = other != baseline
    if not own_changed:
        return other
    if not other_changed or own == other:
        return own
    if own is None or other is None:
        raise AliasError(ERROR_CONFLICT)
    if baseline is not None:
        own_core_changed = _core(own) != _core(baseline)
        other_core_changed = _core(other) != _core(baseline)
        if not own_core_changed:
            return replace(other, last_seen=max(own.last_seen, other.last_seen))
        if not other_core_changed:
            return replace(own, last_seen=max(own.last_seen, other.last_seen))
    if _core(own) == _core(other):
        return replace(own, last_seen=max(own.last_seen, other.last_seen))
    raise AliasError(ERROR_CONFLICT)


class AliasEdit:
    """One undoable alias change: puts ONE record back, so the other records stay as they are."""

    merge_key: str | None = None

    def __init__(
        self,
        book: AliasBook,
        kind: ChannelKind,
        key: DeviceKey,
        before: AliasRecord | None,
        after: AliasRecord | None,
        label: str,
        name: str,
    ) -> None:
        self._book = book
        self._kind = kind
        self._key = key
        self._before = before
        self._after = after
        self.label_key = f"undo.label.{label}"
        self.label_args: dict[str, str] = {"name": name}

    def validate(self, redo: bool) -> None:
        """Check the record this command would restore, without changing the book."""
        self._book.check_put(self._kind, self._key, self._after if redo else self._before)

    def redo(self) -> None:
        """Apply the change."""
        self._book.put(self._kind, self._key, self._after)

    def undo(self) -> None:
        """Put the record back as it was."""
        self._book.put(self._kind, self._key, self._before)

    def merge(self, other: Edit) -> bool:
        """Alias changes never merge."""
        return False


class AliasImport:
    """One history step containing just the records the user accepted."""

    merge_key: str | None = None
    label_key = "connection_profiles.import_names"

    def __init__(
        self,
        book: AliasBook,
        before: tuple[AliasRecord, ...],
        after: tuple[AliasRecord, ...],
        extras: str,
    ) -> None:
        self.book = book
        self.old_extras = book.registry.extras
        self.new_extras = extras
        self.before = before
        self.after = after
        self.label_args: dict[str, str] = {}

    def _result(self, redo: bool) -> AliasRegistry:
        if self.book.registry.extras != (self.old_extras if redo else self.new_extras):
            raise AliasError(ERROR_CONFLICT)
        result = AliasRegistry(
            self.book.registry.records(), self.new_extras if redo else self.old_extras
        )
        expected = {(r.kind, r.key): r for r in (self.before if redo else self.after)}
        for item in self.after:
            old = expected.get((item.kind, item.key))
            actual = result.get(item.kind, item.key)
            if actual != old and (not actual or not old or _core(actual) != _core(old)):
                raise AliasError(ERROR_CONFLICT)
            result = result.without(item.kind, item.key)
        for record in self.after if redo else self.before:
            result = result.with_record(record.kind, record.key, record)
        try:
            ALIASES.encode(result.to_json())
        except ValueError as exc:
            raise AliasError(ERROR_FULL) from exc
        return result

    def validate(self, redo: bool) -> None:
        self.book.check_import(self._result(redo))

    def redo(self) -> None:
        self.book.apply_import(self._result(True))

    def undo(self) -> None:
        self.book.apply_import(self._result(False))

    def merge(self, other: Edit) -> bool:
        return False
