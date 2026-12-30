"""Inert device documents share the protocol codec's interchange rules."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from protobench_ui.resource_files import resources_dir
from protobench import lazy
from protobench.domain.formats.descriptors import Tree
from protobench.infrastructure.formats import Codec, FormatError, schema_text
from protobench.infrastructure.formats.device import DeviceCodec
from protobench.infrastructure.formats.files import Files

codec = DeviceCodec(lazy.load)


def scenario() -> Tree:
    return {
        "format": "protobench.device",
        "format_version": 1,
        "app": {"version": "1.2.3.4"},
        "protocol": "demo",
        "rules": [
            {"id": "first", "command": "read", "values": {"v": 10}, "x-data": [1, {}]},
            {"id": "later", "command": "read", "after_ms": 5, "fault": "silence"},
        ],
    }


def test_device_schema_and_canonical_json() -> None:
    doc = codec.validate(scenario())
    assert doc.issues[0].path == "rules[first].x-data"
    assert codec.encode(doc) == json.dumps(scenario(), separators=(",", ":")).encode()
    path = resources_dir() / "schemas/device-v1.json"
    assert schema_text("Device") == path.read_text(encoding="utf-8")
    schema = json.loads(schema_text("Device"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(scenario())
    with pytest.raises(FormatError):
        Codec(lazy.load).encode(doc)
    with pytest.raises(FormatError):
        Codec(lazy.load).decode(codec.encode(doc))


@pytest.mark.parametrize("fmt", ["ini", "json", "yaml"])
def test_device_files_preserve_extensions_and_report_bad_fields(tmp_path: Path, fmt: str) -> None:
    storage = Files(codec, "2.0.0.0")
    path = tmp_path / f"meter.{fmt}"
    saved = storage.save(codec.validate(scenario()), path)
    assert saved.digest == storage.read(path).digest
    assert saved.root.tree() == scenario() | {"app": {"version": "2.0.0.0"}}
    with pytest.raises(FormatError) as caught:
        codec.decode(path.read_bytes().replace(b"silence", b"execute"), fmt, source="device")
    assert caught.value.problem.path == "rules[later].fault"
    assert caught.value.problem.line
    assert caught.value.problem.source == "device"


@pytest.mark.parametrize(
    "change",
    [
        {"format": "protobench.protocol"},
        {"format_version": 2},
        {"protocol": "../file"},
        {"rules": []},
        {"rules": [{"id": "r", "command": "c", "delay_ms": True}]},
        {"rules": [{"id": "r", "command": "c", "fault": "flood"}]},
        {"rules": [{"id": "r", "command": "c", "count": 2}]},
        {"rules": [{"id": "r", "command": "c", "fault": "garbage"}]},
        {"rules": [{"id": "r", "command": "c", "fault": "silence", "values": {"x": 1}}]},
        {"link": {"up_ms": 1}},
        {"link": {"chunk_size": 0}},
    ],
)
def test_bad_device(change: Tree) -> None:
    with pytest.raises(FormatError):
        codec.validate(scenario() | change)


def test_declared_rule_cannot_be_unreachable() -> None:
    obj = scenario()
    obj["rules"][1]["state"] = "missing"
    with pytest.raises(FormatError, match="frame.error.reference"):
        codec.validate(obj)
