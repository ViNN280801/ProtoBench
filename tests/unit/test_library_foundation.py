"""Unit tests for the Extended reference library foundation API."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from support import needs_symlinks

from protobench import lazy
from protobench.application.library_programs import (
    LibraryProgramEntry,
    ProgramLibraryItem,
    entry_key_matches,
    parse_program_manifest,
    program_manifest_entries,
)
from protobench.application.protocol_editor import (
    Draft,
    LibraryEntry,
    ProtocolFiles,
    Row,
    Stored,
)
from protobench.domain.formats.document import FormatError
from protobench.domain.model.experiment import (
    CleanupBlock,
    ExperimentDocument,
    LogStep,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
    WaitStep,
)
from protobench.infrastructure.formats import ExperimentCodec, experiment_tree
from protobench.infrastructure.protocol_editor import EditorFiles

pytestmark = pytest.mark.unit


def _as_protocol_files(files: EditorFiles) -> ProtocolFiles:
    return files


def _snapshot(root: Path) -> dict[str, tuple[int, int, str]]:
    return {
        item.name: (
            item.stat().st_size,
            item.stat().st_mtime_ns,
            hashlib.sha256(item.read_bytes()).hexdigest(),
        )
        for item in sorted(root.iterdir())
        if item.is_file() and not item.is_symlink()
    }


def _protocol_fixture(root: Path) -> tuple[EditorFiles, LibraryEntry, bytes, dict[str, Any]]:
    root.mkdir(parents=True, exist_ok=True)
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    sample = (
        Draft.new("Fixture", "0.1.0.0")
        .change(Row(), "protocol.id", "proto_sample")
        .change(Row(), "protocol.version", "v1")
    )
    doc = files.codec.validate(sample.tree())
    raw = files.codec.encode(doc)
    (root / "proto_sample.json").write_bytes(raw)
    manifest_item = {
        "kind": "protocol",
        "id": "proto_sample",
        "version": "v1",
        "digest": doc.digest,
        "path": "proto_sample.json",
    }
    (root / "manifest.json").write_text(json.dumps({"entries": [manifest_item]}), encoding="utf-8")
    entry = LibraryEntry("proto_sample", "v1", doc.digest, "proto_sample.json")
    return files, entry, raw, manifest_item


def _program_model() -> ExperimentDocument:
    send = SendSpec(role="meter", command="read")
    return ExperimentDocument(
        id="prog_demo",
        name="Demo starter program",
        app_version="0.1.0.0",
        roles=(
            Role(
                "meter",
                ProtocolRef(id="proto_sample", version="v1", file="proto_sample.json"),
                response_timeout_ms=1000,
                cleanup=CleanupBlock(
                    deadline_ms=5000,
                    steps=(LogStep(id="c_log", message="done"),),
                ),
            ),
        ),
        program=(
            SendStep(id="s_read", send=send),
            WaitStep(id="w_pause", duration_ms=100),
            LogStep(id="l_done", message="logged"),
        ),
    )


def _write_program(
    root: Path,
    model: ExperimentDocument | None = None,
    *,
    key: str = "prog_demo",
    filename: str = "prog_demo.json",
    version: str = "r1",
) -> tuple[LibraryProgramEntry, bytes]:
    codec = ExperimentCodec(lazy.load)
    raw = codec.encode(codec.from_model(model or _program_model()))
    (root / filename).write_bytes(raw)
    entry = LibraryProgramEntry(key, version, hashlib.sha256(raw).hexdigest(), filename)
    return entry, raw


def _manifest_item(entry: LibraryProgramEntry) -> dict[str, Any]:
    return {
        "kind": "program",
        "id": entry.key,
        "version": entry.version,
        "digest": entry.digest,
        "path": entry.relative,
    }


def _write_program_manifest(root: Path, items: list[dict[str, Any]]) -> Path:
    path = root / "programs_manifest.json"
    path.write_text(json.dumps({"entries": items}), encoding="utf-8")
    return path


def test_pure_parse_program_manifest_valid() -> None:
    first = LibraryProgramEntry("a-1_2", "rev 1", "a" * 64, "sub/prog.json")
    second = LibraryProgramEntry("B", "x" * 128, "0" * 64, "f" * 512)
    raw = json.dumps({"entries": [_manifest_item(first), _manifest_item(second)]}).encode()
    assert parse_program_manifest(raw) == (first, second)
    assert parse_program_manifest(b'{"entries": []}') == ()
    assert entry_key_matches("Key_1-x")
    assert not entry_key_matches("bad key")
    assert not entry_key_matches("a" * 65)
    assert entry_key_matches("a" * 64)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"\xff",
        b"[]",
        b"{}",
        b'{"entries": {}}',
        b'{"entries": [null]}',
        b'{"entries": ["prog"]}',
        b'{"entries": [{}]}',
        b'{"entries":[{"kind":"protocol","id":"a","version":"1","path":"a.json",'
        b'"digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}]}',
    ],
)
def test_pure_parse_program_manifest_structure_refusals(raw: bytes) -> None:
    with pytest.raises(ValueError) as info:
        parse_program_manifest(raw)
    assert type(info.value) is ValueError


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", ""),
        ("id", "bad id"),
        ("id", "a" * 65),
        ("id", 7),
        ("version", "v" * 129),
        ("version", 1),
        ("digest", "A" * 64),
        ("digest", "g" * 64),
        ("digest", "abc"),
        ("digest", None),
        ("path", ""),
        ("path", "../x.json"),
        ("path", "/x.json"),
        ("path", "C:/x.json"),
        ("path", "sub//x.json"),
        ("path", "sub./x.json"),
        ("path", "bad name.json"),
        ("path", "p" * 513),
        ("path", 3),
        ("kind", "protocol"),
    ],
)
def test_pure_parse_program_manifest_field_refusals(field: str, value: object) -> None:
    item: dict[str, Any] = {
        "kind": "program",
        "id": "prog",
        "version": "1",
        "digest": "b" * 64,
        "path": "prog.json",
    }
    item[field] = value
    with pytest.raises(ValueError) as info:
        parse_program_manifest(json.dumps({"entries": [item]}).encode())
    assert type(info.value) is ValueError


def test_pure_manifest_duplicate_checks_and_validator() -> None:
    base = {
        "kind": "program",
        "id": "prog",
        "version": "1",
        "digest": "b" * 64,
        "path": "prog.json",
    }
    other_path = base | {"path": "other.json"}
    other_key = base | {"id": "other"}
    with pytest.raises(ValueError, match="duplicate program key"):
        program_manifest_entries({"entries": [base, other_path]})
    with pytest.raises(ValueError, match="duplicate program path"):
        program_manifest_entries({"entries": [base, other_key]})
    with pytest.raises(ValueError):
        program_manifest_entries("bad")


def test_program_entries_absent_and_valid(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "missing-library")
    assert files.program_entries() == ()

    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    assert files.program_entries() == ()
    first, _ = _write_program(root)
    second, _ = _write_program(
        root, _program_model(), key="prog_two", filename="prog_two.json", version="2.0"
    )
    _write_program_manifest(root, [_manifest_item(first), _manifest_item(second)])
    before = _snapshot(root)
    assert files.program_entries() == (first, second)
    assert _snapshot(root) == before


def test_program_entries_manifest_limit_boundaries(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    path = root / "programs_manifest.json"
    exact = b'{"entries":[]}'.ljust(1024 * 1024)
    path.write_bytes(exact)
    assert files.program_entries() == ()
    path.write_bytes(exact + b" ")
    with pytest.raises(FormatError, match="limit"):
        files.program_entries()


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b'{"entries":{}}',
        b'{"entries":[{}]}',
        b'{"entries":[{"kind":"protocol"}]}',
        b'{"entries":[],"entries":[]}',
        b"\xff",
    ],
)
def test_program_entries_invalid_json_and_shape(tmp_path: Path, raw: bytes) -> None:
    root = tmp_path / "library"
    root.mkdir()
    (root / "programs_manifest.json").write_bytes(raw)
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    with pytest.raises(FormatError):
        files.program_entries()


@pytest.mark.parametrize(
    "mutation",
    [
        "wrong_kind",
        "bad_hex",
        "traversal",
        "duplicate_key",
        "duplicate_path",
        "long_version",
    ],
)
def test_program_entries_manifest_rules_via_editor(tmp_path: Path, mutation: str) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    entry, _ = _write_program(root)
    a = _manifest_item(entry)
    items: list[dict[str, Any]] = [a]
    if mutation == "wrong_kind":
        items = [a | {"kind": "protocol"}]
    elif mutation == "bad_hex":
        items = [a | {"digest": "G" * 64}]
    elif mutation == "traversal":
        items = [a | {"path": "../prog.json"}]
    elif mutation == "duplicate_key":
        items = [a, a | {"path": "other.json"}]
    elif mutation == "duplicate_path":
        items = [a, a | {"id": "other_key"}]
    elif mutation == "long_version":
        items = [a | {"version": "v" * 129}]
    _write_program_manifest(root, items)
    with pytest.raises(FormatError):
        files.program_entries()


@needs_symlinks
def test_program_entries_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"entries":[]}', encoding="utf-8")
    root = tmp_path / "library"
    root.mkdir()
    manifest = root / "programs_manifest.json"
    manifest.symlink_to(outside)
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    with pytest.raises(FormatError):
        files.program_entries()

    linked_root = tmp_path / "linked_root"
    linked_root.symlink_to(root, target_is_directory=True)
    with pytest.raises(FormatError):
        EditorFiles(lazy.load, "0.1.0.0", linked_root).program_entries()


def test_program_entries_manifest_is_directory(tmp_path: Path) -> None:
    root = tmp_path / "library"
    (root / "programs_manifest.json").mkdir(parents=True)
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    with pytest.raises(FormatError):
        files.program_entries()


def test_read_program_entry_happy_path_and_protocol_type(tmp_path: Path) -> None:
    root = tmp_path / "library"
    files, proto_entry, raw_proto, _ = _protocol_fixture(root)
    model = _program_model()
    entry, raw = _write_program(root, model)
    _write_program_manifest(root, [_manifest_item(entry)])
    before = _snapshot(root)

    typed: ProtocolFiles = _as_protocol_files(files)
    assert typed.program_entries() == (entry,)
    item = typed.read_program_entry(entry)
    assert isinstance(item, ProgramLibraryItem)
    assert item.entry == entry
    assert item.digest == entry.digest == hashlib.sha256(raw).hexdigest()
    assert item.model == model

    stored: Stored = typed.read_entry(proto_entry)
    assert stored.digest == proto_entry.digest
    assert stored.disk == hashlib.sha256(raw_proto).hexdigest()
    assert stored.draft.tree() == json.loads(raw_proto)
    assert "x-library" not in stored.draft.tree()
    assert stored.draft.record(Row())["protocol"] == {
        "id": "proto_sample",
        "name": "Fixture",
        "version": "v1",
    }
    assert _snapshot(root) == before


def test_read_program_entry_refuses_non_member_and_tampered_bytes(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    entry, raw = _write_program(root)
    _write_program_manifest(root, [_manifest_item(entry)])

    stranger = LibraryProgramEntry("stranger", "r1", entry.digest, "stranger.json")
    with pytest.raises(FormatError):
        files.read_program_entry(stranger)
    wrong_digest = LibraryProgramEntry(entry.key, entry.version, "0" * 64, entry.relative)
    with pytest.raises(FormatError):
        files.read_program_entry(wrong_digest)

    (root / entry.relative).write_bytes(raw + b" ")
    with pytest.raises(FormatError, match="conflict"):
        files.read_program_entry(entry)


def _install_raw_program(root: Path, raw: bytes, key: str = "prog_demo") -> LibraryProgramEntry:
    filename = f"{key}.json"
    (root / filename).write_bytes(raw)
    entry = LibraryProgramEntry(key, "r1", hashlib.sha256(raw).hexdigest(), filename)
    _write_program_manifest(root, [_manifest_item(entry)])
    return entry


def test_read_program_entry_refuses_invalid_json_wrong_kind_and_schema(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)

    bad_json = _install_raw_program(root, b'{"format": broken')
    with pytest.raises(FormatError):
        files.read_program_entry(bad_json)

    schema_bad = _install_raw_program(
        root,
        json.dumps(
            {
                "format": "protobench.experiment",
                "format_version": 1,
                "app": {"version": "0.1.0.0"},
                "id": "p",
                "name": "P",
                "roles": "not-a-list",
            }
        ).encode(),
        key="schema_bad",
    )
    with pytest.raises(FormatError):
        files.read_program_entry(schema_bad)

    codec = files.codec
    protocol_raw = codec.encode(codec.validate(Draft.new("D", "0.1.0.0").tree()))
    wrong_kind = _install_raw_program(root, protocol_raw, key="wrong_kind")
    with pytest.raises(FormatError, match="experiment.wrong_kind"):
        files.read_program_entry(wrong_kind)


def test_read_program_entry_refuses_static_preflight_error(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    tree = experiment_tree(_program_model())
    tree["program"][0]["send"]["role"] = "ghost_role"
    raw = json.dumps(tree, ensure_ascii=False, separators=(",", ":")).encode()
    entry = _install_raw_program(root, raw)
    with pytest.raises(FormatError):
        files.read_program_entry(entry)


@needs_symlinks
def test_read_program_entry_dangling_symlink(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    entry, _ = _write_program(root)
    _write_program_manifest(root, [_manifest_item(entry)])
    target = root / entry.relative
    target.unlink()
    target.symlink_to(tmp_path / "outside_missing.json")
    assert files.program_entries() == (entry,)
    with pytest.raises(FormatError):
        files.read_program_entry(entry)


def test_read_program_entry_missing_and_oversize(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    entry, _ = _write_program(root)
    _write_program_manifest(root, [_manifest_item(entry)])

    target = root / entry.relative
    target.unlink()
    with pytest.raises(FormatError):
        files.read_program_entry(entry)

    big = b"x" * (16 * 1024 * 1024 + 1)
    target.write_bytes(big)
    big_entry = LibraryProgramEntry(
        entry.key, entry.version, hashlib.sha256(big).hexdigest(), entry.relative
    )
    _write_program_manifest(root, [_manifest_item(big_entry)])
    with pytest.raises(FormatError, match="limit"):
        files.read_program_entry(big_entry)


@needs_symlinks
def test_read_program_entry_post_resource_symlink_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    entry, _ = _write_program(root)
    _write_program_manifest(root, [_manifest_item(entry)])
    outside = tmp_path / "outside.json"
    outside.write_bytes((root / entry.relative).read_bytes())
    link = tmp_path / "link.json"
    link.symlink_to(outside)

    original_resource = files._resource

    def swapped_resource(name: str) -> Path:
        if name == entry.relative:
            return link
        return original_resource(name)

    monkeypatch.setattr(files, "_resource", swapped_resource)
    with pytest.raises(FormatError):
        files.read_program_entry(entry)


def test_read_entry_rejects_digest_version_x_library_and_tampering(tmp_path: Path) -> None:
    root = tmp_path / "library"
    files, entry, raw, manifest_item = _protocol_fixture(root)

    stranger = LibraryEntry("other", "v1", entry.digest, "other.json")
    with pytest.raises(FormatError):
        files.read_entry(stranger)

    for override in ({"digest": "0" * 64}, {"version": "v2"}, {"id": "other_proto"}):
        bad = manifest_item | override
        (root / "manifest.json").write_text(json.dumps({"entries": [bad]}), encoding="utf-8")
        listed = files.entries()[0]
        with pytest.raises(FormatError, match="conflict"):
            files.read_entry(listed)

    (root / "manifest.json").write_text(json.dumps({"entries": [manifest_item]}), encoding="utf-8")
    tampered = json.loads(raw)
    tampered["protocol"]["name"] = "Tampered name"
    (root / entry.relative).write_bytes(json.dumps(tampered).encode())
    with pytest.raises(FormatError, match="conflict"):
        files.read_entry(entry)

    sample = (
        Draft.new("Fixture", "0.1.0.0")
        .change(Row(), "protocol.id", "proto_sample")
        .change(Row(), "protocol.version", "v1")
    )
    marked_tree = sample.tree() | {
        "x-library": {"id": "proto_sample", "version": "v1", "digest": entry.digest}
    }
    marked_doc = files.codec.validate(marked_tree)
    marked_raw = files.codec.encode(marked_doc)
    (root / entry.relative).write_bytes(marked_raw)
    marked_manifest = manifest_item | {"digest": marked_doc.digest}
    (root / "manifest.json").write_text(
        json.dumps({"entries": [marked_manifest]}), encoding="utf-8"
    )
    marked_entry = files.entries()[0]
    with pytest.raises(FormatError, match="conflict"):
        files.read_entry(marked_entry)


def test_read_entry_rejects_bad_paths(tmp_path: Path) -> None:
    root = tmp_path / "library"
    files, _, _, manifest_item = _protocol_fixture(root)

    for bad_path in ("../proto_sample.json", "/tmp/proto_sample.json", "C:/x.json"):
        (root / "manifest.json").write_text(
            json.dumps({"entries": [manifest_item | {"path": bad_path}]}), encoding="utf-8"
        )
        with pytest.raises(FormatError):
            files.read_entry(files.entries()[0])


@needs_symlinks
def test_read_entry_rejects_symlinked_paths(tmp_path: Path) -> None:
    root = tmp_path / "library"
    files, _, raw, manifest_item = _protocol_fixture(root)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "nested.json").write_bytes(raw)
    (root / "sub").symlink_to(outside_dir, target_is_directory=True)
    (root / "manifest.json").write_text(
        json.dumps({"entries": [manifest_item | {"path": "sub/nested.json"}]}), encoding="utf-8"
    )
    listed = files.entries()
    assert len(listed) == 1
    with pytest.raises(FormatError):
        files.read_entry(listed[0])
