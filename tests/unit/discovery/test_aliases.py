"""The alias registry, its JSON text and the book over the settings facade (A77, A78)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from protobench.application.devices.aliases import (
    ALIASES,
    CANONICAL_VIEW,
    DEVICE_KEYS,
    ERROR_FULL,
    ERROR_TAKEN,
    ERROR_TOO_LONG,
    MAX_ALIAS,
    MAX_RECORDS,
    AliasBook,
    AliasError,
    AliasFormatError,
    AliasRegistry,
    Fingerprint,
)
from protobench.application.ports import SyncStatus
from protobench.application.settings.facade import Settings
from protobench.application.settings.keys import SettingsRegistry
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, Prop
from protobench.infrastructure.settings_qt import QSettingsStore

pytestmark = pytest.mark.unit

SERIAL = ChannelKind.SERIAL
K1 = DeviceKey("serial", "usb:0403:6001:A1:if0")
K2 = DeviceKey("location", "usb:1a86:7523@1-4:1.0")
K3 = DeviceKey("path", "/dev/ttyS0")
FP = Fingerprint(system_name="/dev/ttyUSB0", description="FT232R", vid="0403", pid="6001")


class MemoryStore:
    """In-memory ``SettingsStore`` counting writes."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.writes = 0

    def read(self, name: str) -> str | None:
        return self.data.get(name)

    def write(self, name: str, text: str) -> None:
        self.data[name] = text
        self.writes += 1

    def remove(self, name: str) -> None:
        self.data.pop(name, None)

    def names(self) -> list[str]:
        return list(self.data)

    def sync(self) -> SyncStatus:
        return SyncStatus.OK


def settings(store: MemoryStore) -> Settings:
    return Settings(store, SettingsRegistry(DEVICE_KEYS))


def test_name_find_and_strongest_key_wins() -> None:
    reg = AliasRegistry().with_alias(SERIAL, K2, "Bench", FP, 10)
    reg = reg.with_alias(SERIAL, K1, "Photometer", FP, 11)
    assert reg.find(SERIAL, [K3, K2, K1]).alias == "Photometer"  # type: ignore[union-attr]
    assert reg.find(SERIAL, [K3]) is None
    assert reg.find(ChannelKind.HID, [K1]) is None
    assert len(reg) == 2


def test_alias_is_unique_per_type_ignoring_case() -> None:
    reg = AliasRegistry().with_alias(SERIAL, K1, "Bench", FP, 1)
    with pytest.raises(AliasError) as err:
        reg.with_alias(SERIAL, K2, "bench", FP, 2)
    assert err.value.message_id == ERROR_TAKEN
    other = reg.with_alias(ChannelKind.HID, K2, "Bench", FP, 2)
    assert len(other) == 2
    assert reg.with_alias(SERIAL, K1, "BENCH", FP, 3).get(SERIAL, K1).alias == "BENCH"  # type: ignore[union-attr]


def test_empty_alias_removes_and_too_long_is_refused() -> None:
    reg = AliasRegistry().with_alias(SERIAL, K1, "Bench", FP, 1)
    assert len(reg.with_alias(SERIAL, K1, "   ", FP, 2)) == 0
    with pytest.raises(AliasError) as err:
        reg.with_alias(SERIAL, K1, "x" * (MAX_ALIAS + 1), FP, 2)
    assert err.value.message_id == ERROR_TOO_LONG


def test_registry_is_bounded() -> None:
    reg = AliasRegistry()
    for i in range(MAX_RECORDS):
        reg = reg.with_alias(SERIAL, DeviceKey("path", f"/dev/x{i}"), f"a{i}", FP, 1)
    with pytest.raises(AliasError) as err:
        reg.with_alias(SERIAL, K1, "one more", FP, 1)
    assert err.value.message_id == ERROR_FULL
    assert (
        len(reg.with_alias(SERIAL, DeviceKey("path", "/dev/x0"), "renamed", FP, 1)) == MAX_RECORDS
    )


def test_first_seen_kept_on_rename_and_touched_updates_last_seen() -> None:
    reg = AliasRegistry().with_alias(SERIAL, K1, "A", FP, 100)
    reg = reg.with_alias(SERIAL, K1, "B", FP, 200)
    record = reg.get(SERIAL, K1)
    assert record is not None and (record.first_seen, record.last_seen) == (100, 200)
    touched = reg.touched(SERIAL, [K1, K2], 300)
    assert touched.get(SERIAL, K1).last_seen == 300  # type: ignore[union-attr]
    assert reg.touched(SERIAL, [K2], 300) is reg


def test_without() -> None:
    reg = AliasRegistry().with_alias(SERIAL, K1, "A", FP, 1)
    assert len(reg.without(SERIAL, K1)) == 0
    assert reg.without(SERIAL, K2) is reg


def test_json_round_trip_keeps_everything() -> None:
    reg = AliasRegistry().with_alias(SERIAL, K1, "Photometer " + chr(0x444), FP, 5)
    reg = reg.with_alias(
        ChannelKind.ETHERNET, DeviceKey("mac", "10:ff:e0:f4:63:be"), "Lab", Fingerprint(), 6
    )
    text = reg.to_json()
    assert "/" in text  # keys with "/" live inside one value (pitfalls 2026-12-08)
    assert AliasRegistry.from_json(text) == reg
    assert hash(AliasRegistry.from_json(text)) == hash(reg)


@pytest.mark.parametrize(
    "text",
    [
        "[",
        "[]",
        '{"format": 2, "aliases": []}',
        '{"format": 1}',
        '{"format": 1, "aliases": {}}',
        "x" * 70000,
        "[" * 5000,
    ],
)
def test_bad_documents_raise(text: str) -> None:
    with pytest.raises(AliasFormatError):
        AliasRegistry.from_json(text)


def test_empty_text_is_an_empty_registry() -> None:
    assert len(AliasRegistry.from_json("")) == 0


def test_bad_records_are_skipped() -> None:
    good = json.loads(AliasRegistry().with_alias(SERIAL, K1, "A", FP, 1).to_json())["aliases"][0]
    bad = [
        1,
        {**good, "kind": "modem"},
        {**good, "tier": "colour"},
        {**good, "key": ""},
        {**good, "key": "a\u0000b" * 300},
        {**good, "alias": ""},
        {**good, "alias": 5},
        {**good, "last_seen": -1},
        {**good, "first_seen": True},
        {**good, "fingerprint": []},
        {**good, "fingerprint": {"vid": 3}},
        {**good, "alias": "a", "key": "/dev/other"},  # repeated alias of the type
    ]
    text = json.dumps({"format": 1, "aliases": [good, *bad]})
    reg = AliasRegistry.from_json(text)
    assert [r.alias for r in reg.records()] == ["A"]


def test_fingerprint_of_device() -> None:
    info = DeviceInfo(
        SERIAL,
        (K1,),
        "/dev/ttyUSB0",
        "/dev/ttyUSB0",
        "FT232R",
        (
            Prop("identity", "vid", "0403", "pyserial"),
            Prop("identity", "manufacturer", "FTDI", "pyserial"),
        ),
    )
    fp = Fingerprint.of(info)
    assert (fp.system_name, fp.description, fp.vid, fp.manufacturer, fp.pid) == (
        "/dev/ttyUSB0",
        "FT232R",
        "0403",
        "FTDI",
        "",
    )


def test_settings_keys() -> None:
    store = MemoryStore()
    s = settings(store)
    assert s.get(CANONICAL_VIEW) is True
    assert s.get(ALIASES) == ""
    store.data[ALIASES.name] = "{broken"
    assert s.get(ALIASES) == ""  # invalid stored text falls back to the default
    assert ALIASES.in_profile is False


def test_book_rename_forget_persist_and_notify() -> None:
    store = MemoryStore()
    book = AliasBook(settings(store))
    calls: list[int] = []
    unsubscribe = book.subscribe(lambda: calls.append(1))
    book.rename(SERIAL, K1, "Bench", FP, 1)
    assert AliasRegistry.from_json(store.data[ALIASES.name]).get(SERIAL, K1) is not None
    reloaded = AliasBook(settings(store))
    assert reloaded.registry.get(SERIAL, K1).alias == "Bench"  # type: ignore[union-attr]
    book.forget(SERIAL, K1)
    assert len(AliasRegistry.from_json(store.data[ALIASES.name])) == 0
    unsubscribe()
    unsubscribe()
    book.rename(SERIAL, K1, "Again", FP, 2)
    assert calls == [1, 1]


def test_book_observe_writes_only_on_presence_change() -> None:
    store = MemoryStore()
    book = AliasBook(settings(store))
    book.rename(SERIAL, K1, "Bench", FP, 1)
    writes = store.writes
    book.observe(SERIAL, [K1, K3], 10)  # first scan: baseline, no write
    book.observe(SERIAL, [K1, K3], 11)
    book.observe(SERIAL, [K1], 12)
    assert store.writes == writes
    assert book.registry.get(SERIAL, K1).last_seen == 12  # type: ignore[union-attr]
    book.observe(SERIAL, [K3], 13)  # the aliased device went away: written
    assert store.writes == writes + 1
    stored = AliasRegistry.from_json(store.data[ALIASES.name]).get(SERIAL, K1)
    assert stored is not None and stored.last_seen == 12
    book.flush()
    assert store.writes == writes + 1  # same text: the facade skips the write


def test_book_starts_empty_on_a_bad_stored_registry() -> None:
    store = MemoryStore()
    store.data[ALIASES.name] = '{"format": 9, "aliases": []}'
    assert len(AliasBook(settings(store)).registry) == 0


def test_flush_writes_only_changed_last_seen_times() -> None:
    store = MemoryStore()
    book = AliasBook(settings(store))
    book.flush()
    assert ALIASES.name not in store.data and store.writes == 0  # nothing to write on exit
    book.rename(SERIAL, K1, "Bench", FP, 1)
    writes = store.writes
    book.observe(SERIAL, [K1], 10)  # baseline scan: last_seen kept in memory
    book.flush()
    assert store.writes == writes + 1
    stored = AliasRegistry.from_json(store.data[ALIASES.name]).get(SERIAL, K1)
    assert stored is not None and stored.last_seen == 10
    book.flush()
    assert store.writes == writes + 1


def test_commands_undo_redo_put_one_record_back() -> None:
    book = AliasBook(settings(MemoryStore()))
    book.rename(SERIAL, K2, "Other", FP, 1)
    command = book.rename_command(SERIAL, K1, "Bench", FP, 5)
    assert command is not None and command.label_key == "undo.label.rename_device"
    assert command.label_args == {"name": "Bench"} and command.merge_key is None
    assert book.registry.get(SERIAL, K1) is None  # a command does nothing until pushed
    command.redo()
    assert book.registry.get(SERIAL, K1).alias == "Bench"  # type: ignore[union-attr]
    book.observe(SERIAL, [K2], 99)  # the poller touches another record meanwhile
    other = book.registry.get(SERIAL, K2)
    command.undo()
    assert book.registry.get(SERIAL, K1) is None
    assert book.registry.get(SERIAL, K2) == other
    command.redo()
    assert book.registry.get(SERIAL, K1).alias == "Bench"  # type: ignore[union-attr]
    assert not command.merge(command)


def test_rename_command_none_when_nothing_changes_and_errors_as_rename() -> None:
    book = AliasBook(settings(MemoryStore()))
    assert book.rename_command(SERIAL, K1, "", FP, 1) is None  # nothing to remove
    book.rename(SERIAL, K1, "Bench", FP, 1)
    assert book.rename_command(SERIAL, K1, "Bench", FP, 9) is None
    book.rename(SERIAL, K2, "Other", FP, 1)
    with pytest.raises(AliasError):
        book.rename_command(SERIAL, K1, "other", FP, 2)
    with pytest.raises(AliasError):
        book.rename_command(SERIAL, K1, "x" * 500, FP, 2)
    rename = book.rename_command(SERIAL, K1, "Renamed", FP, 2)
    assert rename is not None
    rename.redo()
    rename.undo()
    assert book.registry.get(SERIAL, K1).alias == "Bench"  # type: ignore[union-attr]


def test_forget_command_and_empty_rename_restore_the_record() -> None:
    book = AliasBook(settings(MemoryStore()))
    assert book.forget_command(SERIAL, K1) is None
    book.rename(SERIAL, K1, "Bench", FP, 1)
    record = book.registry.get(SERIAL, K1)
    forget = book.forget_command(SERIAL, K1)
    assert forget is not None and forget.label_key == "undo.label.forget_device"
    assert forget.label_args == {"name": "Bench"}
    forget.redo()
    assert len(book.registry) == 0
    forget.undo()
    assert book.registry.get(SERIAL, K1) == record
    clear = book.rename_command(SERIAL, K1, "", FP, 3)
    assert clear is not None and clear.label_key == "undo.label.forget_device"
    clear.redo()
    assert len(book.registry) == 0
    clear.undo()
    assert book.registry.get(SERIAL, K1) == record


def test_undo_and_redo_refuse_a_duplicate_without_changing_the_registry() -> None:
    book = AliasBook(settings(MemoryStore()))
    book.rename(SERIAL, K1, "First", FP, 1)
    command = book.rename_command(SERIAL, K1, "Second", FP, 2)
    assert command is not None
    command.redo()
    book.rename(SERIAL, K2, "First", FP, 3)

    with pytest.raises(AliasError) as err:
        command.undo()
    assert err.value.message_id == ERROR_TAKEN
    assert book.registry.get(SERIAL, K1).alias == "Second"  # type: ignore[union-attr]
    assert book.registry.get(SERIAL, K2).alias == "First"  # type: ignore[union-attr]

    book.rename(SERIAL, K2, "Other", FP, 4)
    command.undo()
    book.rename(SERIAL, K2, "Second", FP, 5)
    with pytest.raises(AliasError) as err:
        command.redo()
    assert err.value.message_id == ERROR_TAKEN
    assert book.registry.get(SERIAL, K1).alias == "First"  # type: ignore[union-attr]


def test_undo_of_forget_refuses_to_exceed_the_record_cap() -> None:
    book = AliasBook(settings(MemoryStore()))
    keys = [DeviceKey("path", f"/dev/x{i}") for i in range(MAX_RECORDS)]
    for i, key in enumerate(keys):
        book.rename(SERIAL, key, f"a{i}", FP, i + 1)
    forgotten = book.forget_command(SERIAL, keys[0])
    assert forgotten is not None
    forgotten.redo()
    added = DeviceKey("path", "/dev/new")
    book.rename(SERIAL, added, "new", FP, MAX_RECORDS + 1)

    with pytest.raises(AliasError) as err:
        forgotten.undo()

    assert err.value.message_id == ERROR_FULL
    assert len(book.registry) == MAX_RECORDS
    assert book.registry.get(SERIAL, keys[0]) is None
    assert book.registry.get(SERIAL, added).alias == "new"  # type: ignore[union-attr]


def live_book(path: Path) -> AliasBook:
    return AliasBook(Settings(QSettingsStore(path), SettingsRegistry(DEVICE_KEYS)))


def test_two_live_books_merge_independent_records_and_external_updates(tmp_path: Path) -> None:
    path = tmp_path / "aliases.ini"
    first = live_book(path)
    second = live_book(path)
    first.rename(SERIAL, K1, "Photometer", FP, 1)
    second.rename(SERIAL, K2, "Pump", FP, 2)

    outside = live_book(path)
    outside.rename(SERIAL, K3, "Spectrometer", FP, 3)
    first.forget(SERIAL, K1)

    restarted = live_book(path)
    assert restarted.registry.get(SERIAL, K1) is None
    assert restarted.registry.get(SERIAL, K2).alias == "Pump"  # type: ignore[union-attr]
    assert restarted.registry.get(SERIAL, K3).alias == "Spectrometer"  # type: ignore[union-attr]


def test_two_live_books_merge_last_seen_with_another_copys_alias_edit(tmp_path: Path) -> None:
    path = tmp_path / "aliases.ini"
    first = live_book(path)
    first.rename(SERIAL, K1, "Before", FP, 1)
    second = live_book(path)
    first.observe(SERIAL, (K1,), 10)
    first.flush()
    second.rename(SERIAL, K1, "After", FP, 11)

    merged = live_book(path).registry.get(SERIAL, K1)
    assert merged is not None and merged.alias == "After" and merged.last_seen == 11

    outside = live_book(path)
    outside.rename(SERIAL, K1, "Outside", FP, 12)
    second.observe(SERIAL, (K1,), 20)
    second.flush()
    merged = live_book(path).registry.get(SERIAL, K1)
    assert merged is not None and merged.alias == "Outside" and merged.last_seen == 20


def test_two_live_books_report_a_real_same_record_conflict_without_overwriting(
    tmp_path: Path,
) -> None:
    path = tmp_path / "aliases.ini"
    first = live_book(path)
    second = live_book(path)
    first.rename(SERIAL, K1, "First choice", FP, 1)

    with pytest.raises(AliasError) as err:
        second.rename(SERIAL, K1, "Second choice", FP, 2)

    assert err.value.message_id == "devices.error.alias_conflict"
    restarted = live_book(path)
    assert restarted.registry.get(SERIAL, K1).alias == "First choice"  # type: ignore[union-attr]
    assert len(restarted.registry) == 1


def test_external_write_between_merge_and_sync_stays_a_save_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "aliases.ini"
    first = live_book(path)
    first.rename(SERIAL, K1, "Photometer", FP, 1)
    second = live_book(path)
    second_settings = second._settings
    outside = live_book(path)
    original_sync = second_settings.sync
    inserted = False

    def update_outside_then_sync() -> object:
        nonlocal inserted
        if not inserted:
            inserted = True
            outside.rename(SERIAL, K3, "Outside", FP, 3)
        return original_sync()

    monkeypatch.setattr(second_settings, "sync", update_outside_then_sync)
    second.rename(SERIAL, K2, "Pump", FP, 2)
    monkeypatch.setattr(second_settings, "sync", original_sync)

    assert second_settings.sync() is not None
    restarted = live_book(path)
    assert restarted.registry.get(SERIAL, K1).alias == "Photometer"  # type: ignore[union-attr]
    assert restarted.registry.get(SERIAL, K2) is None
    assert restarted.registry.get(SERIAL, K3).alias == "Outside"  # type: ignore[union-attr]
