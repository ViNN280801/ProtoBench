"""Unit tests for pure retargeting of cloned program protocol references."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from protobench import lazy
from protobench.application.library_programs import retarget_program_protocol
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.formats.project import Projection
from protobench.domain.model.experiment import (
    CleanupBlock,
    ExperimentDocument,
    LogStep,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
)
from protobench.domain.model.experiment_preflight import BoundProtocol, preflight
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec, experiment_tree
from protobench.infrastructure.protocol_editor import EditorFiles

pytestmark = pytest.mark.unit

SCHEMA_PATH = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "protobench"
    / "resources"
    / "schemas"
    / "experiment-v1.json"
)


def _protocol_draft(protocol_id: str, version: str, name: str) -> Draft:
    base = (
        Draft.new(name, "0.1.0.0")
        .change(Row(), "protocol.id", protocol_id)
        .change(Row(), "protocol.version", version)
    )
    return base.add(Row("commands", "read"), "Read status")


def _program_model(protocol_id: str, version: str, filename: str) -> ExperimentDocument:
    return ExperimentDocument(
        id="prog_retarget",
        name="Synthetic retarget program",
        app_version="0.1.0.0",
        roles=(
            Role(
                "meter",
                ProtocolRef(id=protocol_id, version=version, file=filename),
                response_timeout_ms=1000,
                cleanup=CleanupBlock(
                    deadline_ms=5000,
                    steps=(LogStep(id="c_log", message="cleanup done"),),
                ),
            ),
        ),
        program=(
            SendStep(id="s_read", send=SendSpec(role="meter", command="read")),
            LogStep(id="l_done", message="done"),
        ),
    )


def _write_protocol(root: Path, protocol_id: str, version: str) -> tuple[Path, Any]:
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    draft = _protocol_draft(protocol_id, version, f"Synthetic {protocol_id}")
    doc = files.codec.validate(draft.tree())
    raw = files.codec.encode(doc)
    path = root / f"{protocol_id}.json"
    path.write_bytes(raw)
    return path, Projection().project(doc.root.tree())


def test_retarget_copies_deeply_and_only_matching_roles() -> None:
    model = ExperimentDocument(
        id="prog_two_roles",
        name="Two roles",
        app_version="0.1.0.0",
        roles=(
            Role(
                "first",
                ProtocolRef(
                    id="old_proto",
                    version="2024-01-15",
                    digest="old_digest",
                    file="old.json",
                ),
                response_timeout_ms=1000,
            ),
            Role(
                "second",
                ProtocolRef(id="other_proto", version="9", file="other.json"),
                response_timeout_ms=1000,
            ),
            Role(
                "third",
                ProtocolRef(id="old_proto", version="2024-01-15", file="old.json"),
                response_timeout_ms=1000,
            ),
        ),
        program=(LogStep(id="l_only", message="nothing sent"),),
    )
    tree = experiment_tree(model)
    before = copy.deepcopy(tree)

    out = retarget_program_protocol(
        tree,
        from_protocol_id="old_proto",
        to_protocol_id="new_proto",
        to_version="2025-06-30",
        to_file="new_proto.json",
        to_digest="cloned_digest",
    )

    assert tree == before
    assert out is not tree
    assert out["roles"][0]["protocol"] == {
        "id": "new_proto",
        "version": "2025-06-30",
        "digest": "cloned_digest",
        "file": "new_proto.json",
    }
    assert out["roles"][2]["protocol"]["digest"] == "cloned_digest"
    assert out["roles"][0]["protocol"] is not tree["roles"][0]["protocol"]
    assert out["roles"][1] == tree["roles"][1]

    removed = retarget_program_protocol(
        tree,
        from_protocol_id="old_proto",
        to_protocol_id="new_proto_2",
        to_version=None,
        to_file="new_proto_2.json",
    )
    assert "version" not in removed["roles"][0]["protocol"]
    assert "digest" not in removed["roles"][0]["protocol"]
    assert removed["roles"][0]["protocol"]["file"] == "new_proto_2.json"
    assert tree["roles"][0]["protocol"]["version"] == "2024-01-15"
    assert tree["roles"][0]["protocol"]["digest"] == "old_digest"


def test_retarget_explicit_empty_version() -> None:
    tree: dict[str, Any] = {
        "roles": [
            {
                "protocol": {
                    "id": "a",
                    "version": "1",
                    "digest": "old",
                    "file": "a.json",
                }
            }
        ]
    }
    out = retarget_program_protocol(
        tree,
        from_protocol_id="a",
        to_protocol_id="b",
        to_version="",
        to_file="b.json",
        to_digest="new_digest",
    )
    assert out["roles"][0]["protocol"]["version"] == ""
    assert out["roles"][0]["protocol"]["digest"] == "new_digest"


@pytest.mark.parametrize(
    "bad_tree",
    [
        {},
        {"format": "protobench.experiment"},
        {"roles": []},
        {"roles": [{"protocol": {"id": "other", "file": "other.json"}}]},
        {"roles": None},
        {"roles": "not-a-list"},
        {"roles": ("tuple",)},
        {"roles": [None]},
        {"roles": ["not-a-dict"]},
        {"roles": [{"protocol": None}]},
        {"roles": [{"protocol": "not-a-dict"}]},
        {"roles": [{"id": "missing_protocol"}]},
    ],
)
def test_retarget_rejects_zero_matches_and_malformed_roles(
    bad_tree: dict[str, Any],
) -> None:
    before = copy.deepcopy(bad_tree)
    with pytest.raises(ValueError):
        retarget_program_protocol(
            bad_tree,
            from_protocol_id="a",
            to_protocol_id="b",
            to_version=None,
            to_file="b.json",
        )
    assert bad_tree == before


@pytest.mark.parametrize(
    "bad_file",
    [
        "",
        ".",
        "   ",
        " leading.json",
        "trailing.json ",
        "/abs/x.json",
        "C:/x.json",
        "C:rel.json",
        "sub\\x.json",
        "..",
        "./x.json",
        "../x.json",
        "sub/x.json",
        "sub/../x.json",
        "sub//x.json",
        "sub/",
        "x.json/",
        "/leading",
        "sub/\nx.json",
    ],
)
def test_retarget_rejects_unsafe_file(bad_file: str) -> None:
    with pytest.raises(ValueError, match="to_file"):
        retarget_program_protocol(
            {},
            from_protocol_id="a",
            to_protocol_id="b",
            to_version=None,
            to_file=bad_file,
        )


def test_retarget_schema_and_preflight_with_cloned_protocol(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    _write_protocol(bundle, "proto_orig", "2024-01-15")
    files = EditorFiles(lazy.load, "0.1.0.0", bundle)
    original_draft = _protocol_draft("proto_orig", "2024-01-15", "Synthetic proto_orig")
    doc = files.codec.validate(original_draft.tree())
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)

    prog_model = _program_model("proto_orig", "2024-01-15", "proto_orig.json")
    codec = ExperimentCodec(lazy.load)
    tree = experiment_tree(prog_model)
    validator.validate(tree)

    clone = _clone_via_manifest(files, bundle, original_draft)
    new_id = clone.record(Row())["protocol"]["id"]
    user_dir = tmp_path / "user"
    user_dir.mkdir()
    proto_path = user_dir / "prog_copy_protocol.json"
    saved = files.save(clone, proto_path, None)

    out = retarget_program_protocol(
        tree,
        from_protocol_id="proto_orig",
        to_protocol_id=new_id,
        to_version=saved.draft.record(Row())["protocol"]["version"],
        to_file=proto_path.name,
        to_digest=saved.digest,
    )
    validator.validate(out)
    out_no_ver = retarget_program_protocol(
        tree,
        from_protocol_id="proto_orig",
        to_protocol_id=new_id,
        to_version=None,
        to_file=proto_path.name,
        to_digest=saved.digest,
    )
    validator.validate(out_no_ver)

    validated = codec.validate(out).experiment
    cloned_stored = files.read(proto_path)
    cloned_proto = Projection().project(cloned_stored.draft.tree())
    pin = ProtocolRef(
        id=new_id,
        version=str(cloned_stored.draft.record(Row())["protocol"]["version"]),
        digest=cloned_stored.digest,
        file=proto_path.name,
    )
    issues = preflight(validated, protocols={"meter": BoundProtocol(cloned_proto, pin)})
    assert [i for i in issues if i.level == Level.ERROR] == []
    assert [i for i in issues if i.code.startswith("experiment.compat")] == []
    assert validated.roles[0].protocol.id == new_id
    assert validated.roles[0].protocol.digest == saved.digest
    assert validated.roles[0].protocol.digest != doc.digest
    assert validated.roles[0].protocol.file == proto_path.name
    assert (proto_path.parent / validated.roles[0].protocol.file).is_file()
    provenance = saved.draft.record(Row())["x-library"]
    assert provenance["version"] == "2024-01-15"
    assert provenance["digest"] == doc.digest


def _clone_via_manifest(files: EditorFiles, bundle: Path, draft: Draft) -> Draft:
    doc = files.codec.validate(draft.tree())
    raw = files.codec.encode(doc)
    target = bundle / "proto_orig.json"
    target.write_bytes(raw)
    (bundle / "manifest.json").write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "protocol",
                        "id": "proto_orig",
                        "version": "2024-01-15",
                        "digest": doc.digest,
                        "path": "proto_orig.json",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    entry = files.entries()[0]
    return files.copy(entry)
