"""Rejected portable files must not damage a library or reach the channel."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import json

import pytest
from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
from protobench.domain.network import TcpSettings
from protobench.infrastructure import connection_files as files
from protobench.infrastructure import connection_json as codec
from protobench.infrastructure.connection_tree import MAX_BYTES, parse

VERSION = "0.1.0.0"
PROFILE = ConnectionProfile("Source", ChannelDraft(TcpSettings()))
BASE = codec.encode_profile(PROFILE, VERSION)


@pytest.mark.parametrize(
    "data",
    [
        b'{"a":1,"a":2}',
        b'{"n":NaN}',
        b'{"n":1e999}',
        b'{"n":null}',
        b'{"t":"\xff"}',
        b'{"t":"\\udaaa"}',
        b'{"i":18446744073709551616}',
        b'{"invalid key":1}',
        b'{"t":[{},{}]}',
        b'{"t":[{"id":"A"},{"id":"A"}]}',
        b'{"q":' + b"[" * 5000 + b"]" * 5000 + b"}",
        b'{"t":' + b"[" * 65 + b"]" * 65 + b"}",
        b'{"t":"' + b"a" * (1024**2 + 1) + b'"}',
    ],
)
def test_hostile_trees(data: bytes) -> None:
    with pytest.raises(ValueError):
        parse(data)


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("format_version", True),
        ("format_version", 2),
        ("kind", []),
        ("name", 1),
        ("name", ""),
        ("name", " padded "),
        ("reconnect", {}),
        ("device", {"tier": "missing", "value": "COM1"}),
        ("protocol", {"format": "other"}),
        ("alias", {}),
        ("settings", False),
        ("password", "secret"),
    ],
)
def test_reject_wrong_field(key: str, bad: object) -> None:
    doc = json.loads(BASE)
    doc[key] = bad
    with pytest.raises(ValueError):
        codec.decode_profile(json.dumps(doc).encode())


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("auto_reconnect", 1),
        ("port", True),
        ("role", "server"),
        ("host", ""),
        ("tls", []),
        ("host", "a" * 254),
        ("port", 70000),
        ("port", 10.5),
        ("tls_password", "not a password"),
    ],
)
def test_reject_unsafe_settings(field: str, bad: object) -> None:
    doc = json.loads(BASE)
    doc["settings"][field] = bad
    with pytest.raises(ValueError):
        codec.decode_profile(json.dumps(doc).encode())


def test_limit_paths_and_conflicts(tmp_path: Path) -> None:
    store = files.ConnectionFiles(tmp_path / "profiles", VERSION)
    path = store.new_path()
    store.change(path, None, PROFILE)
    other = replace(PROFILE, name="Renamed")
    with pytest.raises(ValueError):
        store.change(tmp_path / "outside.json", None, PROFILE)
    with pytest.raises(ValueError):
        store.change(path, other, None)
    with pytest.raises(ValueError):
        store.export(path, other)
    with pytest.raises(ValueError):
        store.change(store.new_path(), None, replace(PROFILE, name="sourCe"))
    assert store.read(path) == (PROFILE, False)
    huge = tmp_path / "huge.json"
    with huge.open("wb") as stream:
        stream.truncate(MAX_BYTES + 1)
    with pytest.raises(ValueError):
        store.read(huge)
    store.new_path().write_bytes(b"no")
    assert store.list_profiles()[1] == 1


def test_write_failure_keeps_last_good_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = files.ConnectionFiles(tmp_path / "profiles", VERSION)
    path = store.new_path()
    store.change(path, None, PROFILE)
    original = path.read_bytes()
    from protobench.infrastructure.profile_ini import atomic_write

    real = atomic_write

    def fail(target: Path, data: bytes) -> None:
        if target == path:
            raise OSError("disk full")
        real(target, data)

    monkeypatch.setattr(files, "atomic_write", fail)
    with pytest.raises(OSError):
        store.change(path, PROFILE, replace(PROFILE, name="Replacement"))
    assert path.read_bytes() == original
    assert store.copies(path)[0].read_bytes() == original


@pytest.mark.parametrize(
    "device",
    [
        {"tier": "path", "value": "COM1"},
        {"tier": "endpoint", "value": "127.0.0.1:65537"},
        {"tier": "endpoint", "value": "localhost:42"},
    ],
)
def test_reject_mismatched_client_identity(device: dict[str, str]) -> None:
    doc = json.loads(BASE)
    doc["device"] = device
    with pytest.raises(ValueError):
        codec.decode_profile(json.dumps(doc).encode())


@pytest.mark.parametrize("name", ["tls_PassWord", "private_key", "clientPassPhrase", "secret"])
def test_secret_fields_refuse_entire_document_before_backup(tmp_path: Path, name: str) -> None:
    from protobench.application.devices.aliases import AliasRegistry

    unsafe = {"vendor": [{"id": "A", "details": {name: "synthetic"}}]}
    protocol = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": VERSION},
        **unsafe,
    }
    doc = json.loads(BASE)
    doc["protocol"] = protocol
    with pytest.raises(ValueError, match=rf"^\$\.protocol\.vendor\[0\]\.details\.{name}$"):
        codec.decode_profile(json.dumps(doc).encode())
    with pytest.raises(ValueError):
        codec.protocol_tree(json.dumps(protocol).encode())
    store = files.ConnectionFiles(tmp_path / "profiles", VERSION)
    path = store.new_path()
    with pytest.raises(ValueError):
        store.change(path, None, replace(PROFILE, extras=json.dumps(unsafe)))
    assert not path.exists() and not store.copies(path)
    export = tmp_path / "names.json"
    with pytest.raises(ValueError):
        store.export_aliases(export, AliasRegistry(extras=json.dumps(unsafe)))
    assert not export.exists() and not store.copies(export)
