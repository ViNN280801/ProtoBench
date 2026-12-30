"""Connection profile contracts, including the schemas distributed with the app."""

import json
from pathlib import Path

import pytest

from protobench_ui.resource_files import resources_dir
from protobench.application.connection_profiles import ConnectionProfile, Retry, ChannelDraft
from protobench.application.devices.aliases import AliasRecord, AliasRegistry, Fingerprint
from protobench.domain.devices import ChannelKind, DeviceKey
from protobench.domain.network import TcpSettings, UdpSettings
from protobench.domain.serial import SerialSettings
from protobench.infrastructure.connection_files import ConnectionFiles
from protobench.infrastructure.connection_json import schema_text

VERSION = "0.1.0.0"
PORT = DeviceKey("path", "COM1")
RECORD = AliasRecord(ChannelKind.SERIAL, PORT, "Meter", Fingerprint("COM1"))
PROFILE = ConnectionProfile(
    "Meter", ChannelDraft(SerialSettings(port="COM1"), Retry(True), PORT), RECORD
)


@pytest.mark.parametrize(
    "settings",
    [
        SerialSettings(port="COM1", inter_byte_timeout_ms=20),
        TcpSettings(),
        TcpSettings(role="server"),
        UdpSettings(multicast_groups=("224.0.0.1",)),
    ],
)
def test_profile_roundtrip(
    tmp_path: Path, settings: SerialSettings | TcpSettings | UdpSettings
) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    profile = ConnectionProfile("Sample", ChannelDraft(settings))
    path = tmp_path / "export.json"
    files.export(path, profile)
    assert files.read(path) == (profile, False)


def test_alias_roundtrip(tmp_path: Path) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    aliases = AliasRegistry([RECORD])
    path = tmp_path / "devices.json"
    files.export_aliases(path, aliases)
    from dataclasses import replace

    explicit = replace(RECORD, entry_id=RECORD.portable_id)
    assert files.read_aliases(path) == (AliasRegistry([explicit]), False)


def test_migration(tmp_path: Path) -> None:
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    path = tmp_path / "v0.json"
    files.export(path, PROFILE)
    doc = json.loads(path.read_bytes())
    del doc["reconnect"], doc["alias"]
    doc["format_version"] = 0
    path.write_text(json.dumps(doc))
    actual, migrated = files.read(path)
    assert migrated and actual.channel.retry == Retry() and actual.alias is None
    assert json.loads(path.read_bytes()) == doc


def test_schema_examples(tmp_path: Path) -> None:
    from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    samples = tmp_path / "sample.json"
    for kind in ("profile", "aliases"):
        if kind == "profile":
            files.export(samples, PROFILE)
        else:
            files.export_aliases(samples, AliasRegistry([RECORD]))
        text = schema_text(kind)
        root = resources_dir() / "schemas"
        assert (root / f"{kind}-v1.json").read_text() == text
        schema = json.loads(text)
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(json.loads(samples.read_bytes()))


def test_backup_limit_per_identity_and_atomic_restore(tmp_path: Path) -> None:
    from dataclasses import replace

    store = ConnectionFiles(tmp_path / "profiles", VERSION)
    path = store.new_path()
    current = PROFILE
    store.change(path, None, current)
    assert store.read(store.copies(path)[0]) == (PROFILE, False)
    old = current
    for i in range(24):
        old = current
        current = replace(PROFILE, name=f"Name {i}")
        store.change(path, old, current)
    copies = store.copies(path)
    assert len(copies) == 20
    assert store.read(copies[0]) == (old, False)
    other = store.new_path()
    store.change(other, None, PROFILE)
    store.change(path, current, None)
    assert not path.exists() and len(store.copies(path)) == 20
    assert len(store.copies(other)) == 1
    store.change(path, None, store.read(store.copies(path)[0])[0])
    assert next(e.profile for e in store.list_profiles()[0] if e.path == path) == current


def test_alias_import_swaps_without_overwriting_unrelated_aliases(tmp_path: Path) -> None:
    from protobench.application.devices.aliases import AliasBook, AliasError, DEVICE_KEYS
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.keys import SettingsRegistry
    from protobench.application.settings.memory_store import MemorySettingsStore

    book = AliasBook(Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS)))
    kind = ChannelKind.SERIAL
    fp = Fingerprint()
    two = DeviceKey("path", "COM2")
    three = DeviceKey("path", "COM3")
    book.rename(kind, PORT, "one", fp, 1)
    book.rename(kind, two, "two", fp, 2)
    updates = AliasRegistry([AliasRecord(kind, PORT, "two", fp), AliasRecord(kind, two, "one", fp)])
    assert book.import_command(updates, lambda old, new: False) is None
    with pytest.raises(AliasError):
        book.import_command(updates, lambda old, new: old.key == two)
    command = book.import_command(updates, lambda old, new: True)
    assert command
    command.redo()
    assert book.registry == updates
    book.rename(kind, three, "third", fp, 3)
    command.undo()
    assert [r.alias for r in book.registry.records()] == ["one", "two", "third"]
    command.redo()
    book.rename(kind, two, "conflict", fp, 4)
    with pytest.raises(AliasError):
        command.validate(False)


def test_extensions_round_trip_at_owner_paths() -> None:
    from protobench.infrastructure import connection_json as codec

    base = json.loads(codec.encode_profile(PROFILE, VERSION))
    base["vendor"] = {"format": 7, "shape": [1, 2]}
    base["app"]["vendor-name"] = "unit"
    base["settings"]["calibration"] = 2.5
    base["alias"]["key"]["strength"] = "high"
    base["alias"]["id"] = "embedded_hint"
    base["alias"]["fingerprint"]["group"] = True
    profile, migrated = codec.decode_profile(json.dumps(base).encode())
    assert not migrated
    assert json.loads(codec.encode_profile(profile, VERSION)) == base


def test_alias_extensions_preserved_and_registry_boundary() -> None:
    from protobench.application.devices.aliases import AliasBook, AliasError, ALIASES, DEVICE_KEYS
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.keys import SettingsRegistry, MAX_TEXT
    from protobench.application.settings.memory_store import MemorySettingsStore
    from protobench.infrastructure import connection_json as codec

    first = AliasRegistry([RECORD])
    settings = Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS))
    settings.set(ALIASES, first.to_json())
    book = AliasBook(settings)
    assert book.registry == first
    external = json.loads(codec.encode_aliases(first, VERSION))
    external["app"]["title"] = "custom"
    external["aliases"][0]["custom"] = "x"

    def decode(size: int) -> AliasRegistry:
        external["aliases"][0]["custom"] = "x" * size
        return codec.decode_aliases(json.dumps(external, indent=2).encode())[0]

    size = MAX_TEXT - len(decode(1).to_json()) + 1
    limit = decode(size)
    assert len(limit.to_json()) == MAX_TEXT
    command = book.import_command(limit, lambda old, new: True)
    assert command
    command.redo()
    assert AliasBook(settings).registry == limit
    assert json.loads(codec.encode_aliases(book.registry, VERSION)) == external
    command.undo()
    assert book.registry == first
    with pytest.raises(AliasError):
        book.import_command(decode(size + 1), lambda old, new: True)
    assert AliasBook(settings).registry == first and book.registry == first


def test_migrate_before_alias_ids() -> None:
    from protobench.infrastructure import connection_json as codec

    aliases = AliasRegistry([RECORD])
    doc = json.loads(codec.encode_aliases(aliases, VERSION))
    doc["format_version"] = 0
    del doc["aliases"][0]["id"]
    assert codec.decode_aliases(json.dumps(doc).encode()) == (aliases, True)


def test_future_version_and_bad_field_have_positions(tmp_path: Path) -> None:
    from protobench.application.connection_profiles import ImportIssue

    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    path = tmp_path / "sample.json"
    files.export(path, PROFILE)
    doc = json.loads(path.read_bytes())
    doc["format_version"] = 2
    text = json.dumps(doc, indent=2)
    path.write_text(text)
    with pytest.raises(ImportIssue) as error:
        files.read(path)
    assert error.value.writer == VERSION and error.value.line == 3
    doc["format_version"] = 1
    doc["settings"]["baudrate"] = True
    text = json.dumps(doc, indent=2)
    path.write_text(text)
    with pytest.raises(ImportIssue) as error:
        files.read(path)
    assert error.value.path == "$.settings.baudrate"
    assert "baudrate" in text.splitlines()[error.value.line - 1]


@pytest.mark.parametrize("version", [0, 1])
def test_version_fixtures(version: int, tmp_path: Path) -> None:
    from dataclasses import replace

    root = Path(__file__).parents[1] / "data/profiles"
    files = ConnectionFiles(tmp_path / "profiles", VERSION)
    aliases, migrated = files.read_aliases(root / f"aliases-v{version}.json")
    expected = replace(RECORD, entry_id="0") if version else RECORD
    assert aliases == AliasRegistry([expected])
    assert migrated == (version == 0)
    profile, migrated = files.read(root / f"profile-v{version}.json")
    assert profile == replace(PROFILE, alias=None, channel=replace(PROFILE.channel, retry=Retry()))
    assert migrated == (version == 0)


@pytest.mark.parametrize("operation", ["change", "create", "export"])
def test_another_process_cannot_overwrite_in_flight_save(
    tmp_path: Path, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A competing application reaches change or export after the first writer's checks."""
    import subprocess
    import sys
    from dataclasses import replace

    store = ConnectionFiles(tmp_path / "profiles", VERSION)
    path = tmp_path / "portable.json" if operation == "export" else store.new_path()
    initial = None if operation == "create" else PROFILE
    if operation == "change":
        store.change(path, None, PROFILE)
    elif operation == "export":
        store.export(path, PROFILE)
    actual_write = store._write
    winner = replace(PROFILE, name="Lab A")
    contender = """
from dataclasses import replace
from pathlib import Path
import sys
from protobench.infrastructure.connection_files import ConnectionFiles
from protobench.infrastructure.connection_json import decode_profile

path = Path(sys.argv[1])
other = ConnectionFiles(Path(sys.argv[2]), "0.1.0.0")
operation = sys.argv[3]
before = decode_profile(sys.stdin.buffer.read())[0]
try:
    if operation == "create":
        other.change(other.new_path(), None, replace(before, name="LAB a"))
    elif operation == "export":
        other.export(path, replace(before, name="Lab B"))
    else:
        other.change(path, before, replace(before, name="Lab B"))
except ValueError as exc:
    if str(exc) == "conflict":
        sys.exit(0)
    raise
sys.exit(1)
"""
    from protobench.infrastructure.connection_json import encode_profile

    def interleave(target: Path, old: bytes | None, new: bytes | None) -> None:
        result = subprocess.run(
            [sys.executable, "-c", contender, str(target), str(store.root), operation],
            input=encode_profile(PROFILE, VERSION),
            capture_output=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        actual_write(target, old, new)

    monkeypatch.setattr(store, "_write", interleave)
    if operation == "export":
        store.export(path, winner)
    else:
        store.change(path, initial, winner)
        assert len(store.list_profiles()[0]) == 1
    assert store.read(path)[0] == winner
    assert len(store.copies(path)) == (1 if operation == "create" else 2)
    monkeypatch.undo()
    if operation == "export":
        store.export(path, PROFILE)
    else:
        store.change(path, winner, PROFILE)
    assert store.read(store.copies(path)[0])[0] == winner


@pytest.mark.parametrize(
    ("version", "field", "value", "position"),
    [
        (2, "kind", "future", "$.format_version"),
        (1, "kind", "future", "$.kind"),
        (1, "settings", False, "$.settings"),
        (1, "settings.tls", 2, "$.settings.tls"),
        (1, "app", [], "$.app"),
        (1, "protocol", "text", "$.protocol"),
        (1, "settings.multicast_groups", "text", "$.settings.multicast_groups"),
    ],
)
def test_header_and_field_diagnostics(
    tmp_path: Path, version: int, field: str, value: object, position: str
) -> None:
    from protobench.application.connection_profiles import ImportIssue
    from protobench.infrastructure.connection_json import encode_profile

    store = ConnectionFiles(tmp_path / "profiles", VERSION)
    path = tmp_path / "input.json"
    settings = UdpSettings() if "multicast" in field else TcpSettings()
    doc = json.loads(encode_profile(ConnectionProfile("Lab", ChannelDraft(settings)), VERSION))
    doc["format_version"] = version
    owner, _, key = field.rpartition(".")
    (doc[owner] if owner else doc)[key] = value
    text = json.dumps(doc, indent=2)
    path.write_text(text)
    with pytest.raises(ImportIssue) as result:
        store.read(path)
    error = result.value
    assert error.path == position and error.writer == (VERSION if version == 2 else "")
    assert text.splitlines()[error.line - 1].lstrip().startswith(f'"{position.split(".")[-1]}"')


@pytest.mark.parametrize("version", [0, 1])
def test_alias_ids_survive_import_restart_rename_and_neighbors(version: int) -> None:
    from uuid import UUID
    from protobench.application.devices.aliases import AliasBook, AliasError, DEVICE_KEYS, ALIASES
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.keys import SettingsRegistry
    from protobench.application.settings.memory_store import MemorySettingsStore
    from protobench.infrastructure import connection_json as codec

    root = Path(__file__).parents[1] / "data/profiles"
    doc = json.loads((root / f"aliases-v{version}.json").read_bytes())
    if version:
        doc["aliases"][0]["id"] = "meter_port"
        doc["vendor"] = {"reference": "meter_port"}
    registry, _ = codec.decode_aliases(json.dumps(doc).encode())
    settings = Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS))
    book = AliasBook(settings)
    book.rename(RECORD.kind, PORT, RECORD.alias, Fingerprint(), 1)
    command = book.import_command(registry, lambda old, new: True)
    if command:
        command.redo()
    book = AliasBook(settings)
    initial = json.loads(codec.encode_aliases(book.registry, VERSION))["aliases"][0]["id"]
    if version:
        assert initial == "meter_port"
    else:
        assert UUID(initial).version == 5
        assert json.loads(codec.encode_aliases(registry, VERSION))["aliases"][0]["id"] == initial
    book.rename(RECORD.kind, DeviceKey("path", "COM0"), "Neighbor", Fingerprint(), 2)
    book.rename(RECORD.kind, PORT, "Renamed", Fingerprint(), 3)
    book = AliasBook(settings)
    result = json.loads(codec.encode_aliases(book.registry, VERSION))
    assert next(r["id"] for r in result["aliases"] if r["alias"] == "Renamed") == initial
    if version:
        assert result["vendor"]["reference"] == initial
    doc["format_version"] = 1
    item = doc["aliases"][0]
    item["id"] = initial
    item["key"]["value"] = "COM3"
    doc["aliases"].insert(
        0, {**item, "key": {"tier": "path", "value": "COM4"}, "alias": "Extra", "id": "unused"}
    )
    incoming, _ = codec.decode_aliases(json.dumps(doc).encode())
    old_text = settings.get(ALIASES)
    with pytest.raises(AliasError, match="alias_id"):
        book.import_command(incoming, lambda a, b: True)
    assert settings.get(ALIASES) == old_text
    assert AliasBook(settings).registry == book.registry
    doc["aliases"][0]["id"] = initial
    with pytest.raises(AliasError, match="alias_id"):
        codec.decode_aliases(json.dumps(doc).encode())


@pytest.mark.parametrize("keep_name", [True, False])
def test_explicit_default_id_supersedes_prior_id_without_losing_references(keep_name: bool) -> None:
    from dataclasses import replace
    from protobench.application.devices.aliases import AliasBook, ALIASES, DEVICE_KEYS
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.keys import SettingsRegistry
    from protobench.application.settings.memory_store import MemorySettingsStore
    from protobench.infrastructure import connection_json as codec

    prior = AliasRegistry([replace(RECORD, entry_id="meter_port")])
    settings = Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS))
    settings.set(ALIASES, prior.to_json())
    book = AliasBook(settings)
    doc = json.loads(codec.encode_aliases(AliasRegistry([RECORD]), VERSION))
    doc["vendor"] = {"reference": RECORD.portable_id}
    if keep_name:
        doc["aliases"][0]["alias"] = "Rename"
    incoming, _ = codec.decode_aliases(json.dumps(doc).encode())
    assert incoming.records()[0].entry_id == RECORD.portable_id
    command = book.import_command(incoming, lambda old, new: not keep_name)
    assert command
    command.redo()
    restarted = AliasBook(settings)
    result = json.loads(codec.encode_aliases(restarted.registry, VERSION))
    assert result["aliases"][0]["alias"] == RECORD.alias
    assert result["aliases"][0]["id"] == result["vendor"]["reference"] == RECORD.portable_id
    assert json.loads(settings.get(ALIASES))["aliases"][0]["id"] == RECORD.portable_id
    command.undo()
    assert AliasBook(settings).registry == prior
    command.redo()
    assert AliasBook(settings).registry == restarted.registry


@pytest.mark.parametrize("owner", ["root", "entry", "neighbor"])
def test_alias_id_change_with_references_is_refused_atomically(owner: str) -> None:
    from dataclasses import replace
    from protobench.application.devices.aliases import AliasBook, ALIASES, DEVICE_KEYS, AliasError
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.keys import SettingsRegistry
    from protobench.application.settings.memory_store import MemorySettingsStore
    from protobench.infrastructure import connection_json as codec

    extra = '{"vendor":{"reference":"meter_port"}}'
    other = replace(
        RECORD,
        key=DeviceKey("path", "COM2"),
        alias="Neighbor",
        extras=extra if owner == "neighbor" else "",
    )
    original = replace(RECORD, entry_id="meter_port", extras=extra if owner == "entry" else "")
    prior = AliasRegistry([original, other], extras=extra if owner == "root" else "")
    settings = Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS))
    settings.set(ALIASES, prior.to_json())
    book = AliasBook(settings)
    new = replace(RECORD, key=DeviceKey("path", "COM3"), alias="New")
    incoming, _ = codec.decode_aliases(codec.encode_aliases(AliasRegistry([new, RECORD]), VERSION))
    with pytest.raises(AliasError, match="alias_reference"):
        book.import_command(incoming, lambda old, new: True)
    assert book.registry == prior and settings.get(ALIASES) == prior.to_json()


def test_alias_import_checks_new_references_again_on_redo() -> None:
    from dataclasses import replace
    from protobench.application.devices.aliases import AliasBook, ALIASES, DEVICE_KEYS, AliasError
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.keys import SettingsRegistry
    from protobench.application.settings.memory_store import MemorySettingsStore
    from protobench.infrastructure import connection_json as codec

    prior = AliasRegistry([replace(RECORD, entry_id="meter_port")])
    settings = Settings(MemorySettingsStore(), SettingsRegistry(DEVICE_KEYS))
    settings.set(ALIASES, prior.to_json())
    book = AliasBook(settings)
    root = Path(__file__).parents[1] / "data/profiles"
    legacy, _ = codec.decode_aliases((root / "aliases-v0.json").read_bytes())
    assert book.import_command(legacy, lambda old, new: True) is None
    incoming, _ = codec.decode_aliases(codec.encode_aliases(AliasRegistry([RECORD]), VERSION))
    command = book.import_command(incoming, lambda old, new: True)
    assert command
    command.redo()
    command.undo()
    key = DeviceKey("path", "COM9")
    book.put(
        RECORD.kind, key, replace(RECORD, key=key, alias="Later", extras='{"ref":"meter_port"}')
    )
    saved = settings.get(ALIASES)
    with pytest.raises(AliasError, match="alias_reference"):
        command.validate(True)
    assert settings.get(ALIASES) == saved
