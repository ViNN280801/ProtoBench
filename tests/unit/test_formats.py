"""Interchange, validation and engine compatibility for protocol format v1."""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from protobench_ui.resource_files import resources_dir
from protobench import lazy
from protobench.infrastructure.formats import Codec, schema_text

codec = Codec(lazy.load)
decode, encode = codec.decode, codec.encode

pytestmark = pytest.mark.unit
SCHEMA = resources_dir() / "schemas/protocol-v1.json"


def sample() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.2.3.4"},
        "protocol": {"id": "demo", "name": "Demo", "x-note": {"source": "50%"}},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "prefix", "kind": "const", "bytes": "02"},
                    {"id": "code", "kind": "code"},
                ]
            }
        },
        "commands": [{"id": "A", "name": "Start", "code": "10", "payload": [], "await": "none"}],
    }


def test_example_and_committed_schema() -> None:
    raw = json.dumps(sample(), separators=(",", ":")).encode()
    doc = decode(raw)
    assert encode(doc) == raw
    assert doc.issues[0].path == "protocol.x-note"
    assert schema_text() == SCHEMA.read_text(encoding="utf-8")
    schema = json.loads(schema_text())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(sample())


@pytest.mark.parametrize("fmt", ["yaml", "ini", "json"])
def test_round_trip(fmt: str) -> None:
    tree = sample()
    tree["commands"][0]["X"] = {
        "Opaque": [False, -0.0, 1e20, "no", "016", "0x16", {}, [], {"more": "a\n\u0085\u2028"}]
    }
    tree["protocol"]["name"] = "no"
    tree["app"]["unknown"] = []
    tree["groups"] = [{"id": "A", "name": "Y", "overrides": {"settings": {}, "layout": []}}]
    tree["commands"][0]["group"] = "A"
    doc = decode(json.dumps(tree).encode())
    data = encode(doc, fmt)
    assert encode(decode(data, fmt)) == encode(doc)
    if fmt == "ini":
        assert b"[commands.A]" in data and b"[defaults.layout.blocks.prefix]" in data
        assert b"app.version" in data


@pytest.mark.parametrize(
    ("fmt", "data"),
    [
        ("json", s)
        for s in [
            b'{"x":null}',
            b'{"x":NaN}',
            b'{"x":1e999}',
            b'{"x":-9223372036854775809}',
            b'{"x":1,"\\u0078":2}',
            b'{"x":"\\ud800"}',
            b'{"x":1,}',
            b"{}x",
            b"\xff",
            b"[" * 100000,
        ]
    ]
    + [
        ("yaml", s)
        for s in [
            b"a: &x {}",
            b"a: *x",
            b"<<: {}",
            b"false: a",
            b"a: 1\na: 2",
            b"a: !!python/name:os.open",
            b"a: .nan",
            b"a: null",
            b"---\n{}\n---\n{}",
            b"[]",
        ]
    ]
    + [
        ("ini", s)
        for s in [
            b"[file]\na=1\na=2",
            b"[file]\na=[]\n b=2",
            b"[DEFAULT]",
            b"[file]\na = null",
            b"[file]\na=1 ; ok",
            b"[commands]",
            b"[commands.A]\nid=1",
            b"[file]\ncommands=[]\n[commands.A]",
        ]
    ],
)
def test_bad_input(fmt: str, data: bytes) -> None:
    from protobench.infrastructure.formats import FormatError

    with pytest.raises(FormatError) as caught:
        decode(data, fmt, source="example")
    assert caught.value.problem.path
    assert caught.value.problem.source == "example"


@pytest.mark.parametrize("fmt", ["yaml", "ini", "json"])
def test_field_location(fmt: str) -> None:
    from protobench.infrastructure.formats import FormatError

    doc = decode(json.dumps(sample()).encode())
    data = encode(doc, fmt).replace(b"none", b"bad_mode")
    with pytest.raises(FormatError) as caught:
        decode(data, fmt)
    problem = caught.value.problem
    assert problem.path == "commands[A].await"
    assert problem.line == data[: data.index(b"bad_mode")].count(b"\n") + 1


def test_engine_and_channel_overrides() -> None:
    from protobench.domain.devices import ChannelKind
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve

    tree = sample()
    tree["defaults"]["layout"]["blocks"].append({"id": "payload", "kind": "payload"})
    tree["commands"][0].update(
        params=[{"id": "value", "type": "u8", "default": 16}],
        payload=[{"id": "body", "kind": "field", "type": "u8", "param": "value"}],
    )
    tree["variants"] = [
        {"id": "binary", "kinds": ["hid"], "overrides": {}},
        {
            "id": "text",
            "kinds": ["serial", "tcp_client"],
            "overrides": {
                "settings": {"receive": {"mode": "terminator", "terminator": "0D"}},
                "layout": [
                    {
                        "id": "render",
                        "op": "set",
                        "block": "payload",
                        "props": {"representation": "hex_upper"},
                    },
                    {
                        "id": "end",
                        "op": "insert",
                        "after": "payload",
                        "block": {
                            "id": "crc",
                            "kind": "checksum",
                            "algorithm": "XOR",
                            "range": {"from": "code", "to": "payload"},
                        },
                    },
                ],
            },
        },
    ]
    doc = decode(json.dumps(tree).encode())
    for fmt in ("ini", "yaml", "json"):
        result = decode(encode(doc, fmt), fmt)
        assert result.digest == doc.digest
        binary = resolve(result.protocol, "A", channel=ChannelKind.HID)
        text = resolve(result.protocol, "A", channel=ChannelKind.SERIAL)
        assert build(binary).wire == bytes.fromhex("02 10 10")
        assert build(text).wire == bytes.fromhex("02 10 31 30 11")
        assert resolve(result.protocol, "A", channel=ChannelKind.UDP).issues


@pytest.mark.parametrize(
    "change",
    [
        {"commands": [{"id": "A", "name": "demo"}]},
        {"commands": [{"id": "A", "name": "demo", "code": "02", "group": "missing"}]},
        {"commands": [{"id": "A", "name": "demo", "code": "02", "await": "response"}]},
        {
            "commands": [
                {
                    "id": "A",
                    "name": "demo",
                    "code": "02",
                    "params": [{"id": "v", "type": "u8", "default": 256}],
                }
            ]
        },
        {"link": {"timeout_ms": 1, "message": "A"}},
        {"keepalive": {"period_ms": 1, "command": "unknown"}},
        {"channels": [{"id": "a", "kind": "serial", "settings": {"baudrate": -1}}]},
        {"variants": []},
        {
            "variants": [
                {"id": "a", "kinds": ["udp"], "overrides": {}},
                {"id": "b", "kinds": ["udp"], "overrides": {}},
            ]
        },
        {"defaults": {"layout": {"blocks": []}, "receive": {"mode": "fixed"}}},
        {
            "defaults": {
                "layout": {"blocks": []},
                "receive": {"mode": "regex", "pattern": "(", "timeout_ms": 1},
            }
        },
        {
            "defaults": {
                "layout": {
                    "blocks": [
                        {"id": "a", "kind": "length", "size": 1, "range": {"from": "a", "to": "x"}}
                    ]
                }
            }
        },
        {"defaults": {"layout": {"blocks": [{"id": "a", "kind": "field", "type": "text"}]}}},
        {
            "defaults": {
                "layout": {
                    "blocks": [
                        {
                            "id": "a",
                            "kind": "bits",
                            "size": 1,
                            "fields": [{"id": "bit", "offset": 7, "width": 2, "value": 0}],
                        }
                    ]
                }
            }
        },
    ],
)
def test_semantic_errors(change: dict[str, Any]) -> None:
    from protobench.infrastructure.formats import FormatError

    with pytest.raises(FormatError):
        decode(json.dumps(sample() | change).encode())


@pytest.mark.parametrize("indent", [None, 2])
def test_alias_location_and_normalization(indent: int | None) -> None:
    tree = sample()
    tree["defaults"]["layout"]["blocks"].append(
        {
            "id": "crc",
            "kind": "checksum",
            "algorithm": "MODBUS",
            "range": {"from": "prefix", "to": "code"},
            "check": "4B 37",
        }
    )
    data = json.dumps(tree, indent=indent).encode()
    doc = decode(data)
    assert doc.issues[-1].path == "defaults.layout.blocks[crc].algorithm"
    assert doc.issues[-1].line == data[: data.index(b"MODBUS")].count(b"\n") + 1
    assert b'"CRC-16/MODBUS"' in encode(doc)
    assert all(i.line is not None for i in doc.issues)


def test_future_version_reports_writer() -> None:
    from protobench.infrastructure.formats import FormatError

    with pytest.raises(FormatError) as err:
        decode(json.dumps(sample() | {"format_version": 2}).encode())
    assert err.value.problem.arguments() == {"version": "2", "writer": "1.2.3.4"}


def test_migration_chain_preserves_original_and_reports() -> None:
    from protobench.domain.formats.migrations import Migration, migrate, rename
    from protobench.infrastructure.formats import FormatError

    before = sample()

    def upgrade(obj: dict[str, Any]) -> None:
        rename(obj["protocol"], "name", "title")

    steps = {1: Migration(upgrade, "formats.migrated")}
    upgraded, report = migrate(before, 2, steps)
    assert before == sample()
    assert upgraded["format_version"] == 2 and upgraded["protocol"]["title"] == "Demo"
    assert report[0].arguments() == {"previous": "1", "current": "2"}
    with pytest.raises(FormatError):
        migrate(before, 3, steps)
    with pytest.raises(FormatError):
        migrate(before | {"format_version": 0}, 1, {})


def test_save_conflict_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.infrastructure.formats import FormatError, files

    path = tmp_path / "sample.ini"
    storage = files.Files(codec, "2.0.0.0")
    initial = decode(json.dumps(sample()).encode())
    saved = storage.save(initial, path)
    assert saved.digest != initial.digest
    assert saved.root.tree()["app"]["version"] == "2.0.0.0"
    assert storage.read(path) == saved
    original = path.read_bytes()
    path.write_bytes(original + b"\n")
    with pytest.raises(FormatError) as err:
        storage.save(saved, path)
    assert err.value.problem.code == "formats.conflict"
    updated = storage.read(path)
    for _ in range(21):
        updated = storage.save(updated, path)
    backups = list((tmp_path / "backups").glob("*.bak"))
    assert len(backups) == 20
    original = path.read_bytes()

    def refuse(target: Path, data: bytes) -> None:
        raise OSError

    monkeypatch.setattr("protobench_storage.formats.files.atomic_write_bytes", refuse)
    with pytest.raises(FormatError):
        storage.save(updated, path)
    assert path.read_bytes() == original


def test_profile_attachment_is_inert_until_requested() -> None:
    from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile
    from protobench.domain.network import TcpSettings
    from protobench.infrastructure.connection_json import decode_profile, encode_profile
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["protocol"]["x-note"] = [{"fields": [1, {}, {"id": False}]}]
    tree["commands"][0].update(params=[{"id": "1", "type": "u8"}], example={"1": 2})
    tree["keepalive"] = {"command": "A", "period_ms": 500, "params": {"1": 3}}
    base = ChannelDraft(TcpSettings())
    assert codec.embedded(ConnectionProfile("test", base)) is None
    for valid in (True, False):
        if not valid:
            tree["commands"][0]["group"] = "missing"
        data = json.dumps(tree).encode()
        profile = ConnectionProfile("test", base, protocol=data)
        loaded, _ = decode_profile(encode_profile(profile, "1.0.0.0"))
        if valid:
            assert codec.embedded(loaded) == decode(data)
        else:
            with pytest.raises(FormatError):
                codec.embedded(loaded)


@pytest.mark.parametrize(("kind", "expected"), [("bytes", b"\xab"), ("ascii", b"AB")])
def test_patch_literal_follows_target_type(kind: str, expected: bytes) -> None:
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve

    tree = sample()
    tree["defaults"]["layout"]["blocks"] = [
        {"id": "v", "kind": "field", "type": kind, "value": "00"}
    ]
    tree["commands"][0]["overrides"] = {
        "layout": [{"id": "p", "op": "set", "block": "v", "props": {"value": "AB"}}]
    }
    assert build(resolve(codec.validate(tree).protocol, "A")).wire == expected


def test_length_offset_survives_projection() -> None:
    tree = sample()
    tree["defaults"]["receive"] = {"mode": "length", "size": 1, "offset": 1, "adjust": 2}
    assert codec.validate(tree).protocol.settings.receive.offset == 1


def test_credentials_in_hint_rejected_even_in_extensions() -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["channels"] = [
        {
            "id": "s",
            "kind": "tcp_client",
            "settings": {"tls": {"x-data": [{"Password": "synthetic"}]}},
        }
    ]
    with pytest.raises(FormatError):
        codec.validate(tree)


def test_two_channel_request_reply() -> None:
    from protobench.domain.devices import ChannelKind
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve

    tree = sample()
    header = [
        {"id": "n", "kind": "length", "size": 1, "range": {"from": "cmd", "to": "data"}},
        {"id": "cmd", "kind": "code"},
    ]
    status = {"id": "es", "kind": "field", "type": "u8"}
    tree["defaults"]["layout"]["blocks"] = [
        *header,
        status | {"value": 0},
        {"id": "data", "kind": "payload"},
    ]
    tree["commands"] = [
        {
            "id": "read",
            "name": "Read",
            "code": "18",
            "payload": [],
            "response": {
                "match": {"mode": "echo"},
                "layout": {
                    "blocks": [
                        *header,
                        status,
                        {"id": "data", "kind": "field", "type": "bytes", "size": 35},
                    ]
                },
            },
        }
    ]
    ops = [
        {"id": "drop", "op": "remove", "block": "n"},
        {"id": "prefix", "op": "insert", "block": {"id": "start", "kind": "const", "bytes": "26"}},
        *(
            {"id": key, "op": "set", "block": key, "props": {"representation": "hex_upper"}}
            for key in ("cmd", "es", "data")
        ),
        {
            "id": "xor",
            "op": "insert",
            "after": "data",
            "block": {
                "id": "sm",
                "kind": "checksum",
                "algorithm": "XOR",
                "form": "hex_upper",
                "range": {"from": "cmd", "to": "data"},
            },
        },
        {
            "id": "end",
            "op": "insert",
            "after": "sm",
            "block": {"id": "cr", "kind": "const", "bytes": "0D"},
        },
    ]
    tree["variants"] = [
        {"id": "bin", "kinds": ["hid"], "overrides": {"settings": {"receive": {"mode": "none"}}}},
        {
            "id": "text",
            "kinds": ["serial", "tcp_client", "tcp_server"],
            "overrides": {
                "settings": {"receive": {"mode": "terminator", "terminator": "0D"}},
                "layout": ops,
                "response_layout": ops,
            },
        },
    ]
    doc = codec.validate(tree)
    Draft202012Validator(json.loads(schema_text())).validate(tree)
    for fmt in ("yaml", "ini", "json"):
        doc = decode(encode(doc, fmt), fmt)
        hid = resolve(doc.protocol, "read", channel=ChannelKind.HID)
        serial = resolve(doc.protocol, "read", channel=ChannelKind.SERIAL)
        assert build(hid).wire == bytes.fromhex("02 18 00")
        assert build(serial).wire == b"&180009\r"
        assert [b.id for b in serial.response or ()] == ["start", "cmd", "es", "data", "sm", "cr"]
        assert [b.id for b in hid.response or ()] == ["n", "cmd", "es", "data"]
        assert resolve(doc.protocol, "read").issues


def test_rich_command_and_all_hints() -> None:
    tree = sample()
    tree["defaults"].update(
        escaping={"enabled": True, "preset": "custom", "escape": "7D", "set": "7D 7E", "xor": "20"},
        rules=[{"id": "base", "op": "set", "value": "01", "index": -1, "mask": "FF"}],
        timing={
            "retries": 0,
            "inter_byte_ms": 0,
            "min_interval_ms": 0,
            "after_ms": 0,
            "response_timeout_ms": 31622400000,
        },
    )
    tree["channels"] = [
        {"id": "udp", "kind": "udp", "settings": {"multicast_groups": ["239.2.3.4"]}},
        {"id": "usb", "kind": "usb", "settings": {"x-driver": "inert"}},
        {"id": "tcp", "kind": "tcp_client", "settings": {"tls": {"enabled": False}}},
        {"id": "serial", "kind": "serial", "settings": {"baudrate": 9600}},
    ]
    tree["tables"] = [
        {"id": "t", "name": "Enum", "entries": [{"id": "ok", "name": "OK", "value": 1}]}
    ]
    tree["commands"][0].update(
        params=[{"id": "v", "type": "u8", "default": 1, "min": 0, "max": 2, "table": "t"}],
        overrides={
            "detached_layout": {
                "blocks": [
                    {"id": "a", "kind": "address", "type": "u8", "source": "session"},
                    {
                        "id": "b",
                        "kind": "bits",
                        "size": 1,
                        "fields": [{"id": "f", "width": 2, "offset": 0, "value": 1, "table": "t"}],
                    },
                    {
                        "id": "c",
                        "kind": "field",
                        "type": "u8",
                        "expr": "v+1",
                        "text_format": {"style": "decimal", "width": 3},
                    },
                    {
                        "id": "d",
                        "kind": "field",
                        "type": "bytes",
                        "size": {"expr": "v"},
                        "value": "02",
                    },
                    {"id": "e", "kind": "field", "type": "u8", "expr": "len(blk.d)"},
                ]
            },
            "layout": [{"id": "swap", "op": "move", "block": "a", "after": "b"}],
            "rules": [
                {"id": "a", "op": "insert", "index": -1, "bytes": "01"},
                {"id": "b", "op": "remove", "count": 1, "index": -1},
            ],
            "disable_rules": ["base"],
        },
    )
    tree["keepalive"] = {"period_ms": 1, "command": "A", "params_expr": {"v": "1"}}
    doc = codec.validate(tree)
    for fmt in ("ini", "yaml", "json"):
        assert decode(encode(doc, fmt), fmt).digest == doc.digest


def test_w23_reply_features_preserved_and_projected() -> None:
    tree = sample()
    tree["commands"][0].update(
        direction="unsolicited",
        response={
            "match": {"mode": "regex", "pattern": "abc", "timeout_ms": 10},
            "variants": [
                {
                    "id": "v",
                    "when": "1 == 1",
                    "layout": {
                        "blocks": [
                            {
                                "id": "re",
                                "kind": "repeat",
                                "count_expr": "2",
                                "blocks": [
                                    {
                                        "id": "temp",
                                        "kind": "field",
                                        "type": "u8",
                                        "scale": 0.1,
                                        "offset": 0,
                                        "unit": "K",
                                    }
                                ],
                            }
                        ]
                    },
                }
            ],
        },
    )
    tree["link"] = {"message": "A", "timeout_ms": 1}
    doc = codec.validate(tree)
    for fmt in ("ini", "yaml", "json"):
        imported = decode(encode(doc, fmt), fmt)
        assert imported.root.tree() == tree
        assert imported.protocol == doc.protocol
        assert imported.digest == doc.digest
        from protobench.domain.model.layout import Field, Repeat

        variant_blocks = doc.protocol.commands[0].alternatives[0]
        rep_block = variant_blocks[0]
        assert isinstance(rep_block, Repeat)
        nested = rep_block.blocks[0]
        assert isinstance(nested, Field)
        assert nested.scale == 0.1 and nested.unit == "K" and nested.offset == 0


def checksum_tree(algorithm: object, **options: object) -> dict[str, Any]:
    tree = sample()
    tree["defaults"]["layout"]["blocks"].append(
        {
            "id": "sum",
            "kind": "checksum",
            "algorithm": algorithm,
            "range": {"from": "prefix", "to": "code"},
            **options,
        }
    )
    return tree


def test_catalogue_and_sums() -> None:
    from protobench.domain import checksums
    from protobench.domain.formats.aliases import ALIASES
    from protobench.infrastructure.formats import FormatError

    # Greg Cook, Catalogue of parametrised CRC algorithms, Alias entries
    # https://reveng.sourceforge.io/crc-catalogue/all.htm
    names = set(checksums.names())
    assert len(ALIASES) == 74 and names.isdisjoint(ALIASES)
    for alias, primary in ALIASES.items():
        assert primary in names
        assert (
            codec.validate(checksum_tree(alias)).digest
            == codec.validate(checksum_tree(primary)).digest
        )
    validator = Draft202012Validator(json.loads(schema_text()))
    for name in (
        "SUM8",
        "SUM16",
        "XOR",
        "LRC",
        "RFC1071",
        "FLETCHER-16",
        "ADLER-32",
        "CRC-82/DARC",
    ):
        obj = checksum_tree(name)
        validator.validate(obj)
        assert not validator.is_valid(checksum_tree(name.lower()))
        with pytest.raises(FormatError):
            codec.validate(checksum_tree(name.lower()))
        doc = codec.validate(obj)
        for fmt in ("yaml", "ini", "json"):
            assert decode(encode(doc, fmt), fmt).digest == doc.digest
    custom = {"width": 8, "init": 0, "poly": 7, "xorout": 0, "refin": False, "refout": False}
    doc = codec.validate(checksum_tree(custom, check="F4"))
    assert decode(encode(doc, "ini"), "ini").digest == doc.digest
    with pytest.raises(FormatError):
        codec.validate(checksum_tree(custom | {"poly": 256}))
    codec.validate(
        checksum_tree("SUM8", input_word_reverse=4, check="0A", check_input="01 02 03 04")
    )
    with pytest.raises(FormatError):
        codec.validate(
            checksum_tree("SUM8", input_word_reverse=4, check="06", check_input="01 02 03")
        )


@pytest.mark.parametrize(
    "change",
    [
        {"bad.key": 1},
        {"X": {"1": 0}},
        {"app": {"version": "1.0.0"}},
        {"commands": {}},
        {"commands": [False]},
        {"commands": [{}, {}]},
        {"commands": [*sample()["commands"], *sample()["commands"]]},
        {"protocol": {"id": "x"}},
        {"protocol": {"id": "x", "name": "a", "encoding": "unknown"}},
        {"variants": [{"id": "V", "kinds": ["hid", "hid"], "overrides": {}}]},
        {"channels": [{"id": "a", "kind": "tcp_server", "settings": {"role": "client"}}]},
        {"channels": [{"id": "a", "kind": "udp", "settings": {"remote_host": ""}}]},
        {"channels": [{"id": "a", "kind": "tcp_client", "settings": {"host": ""}}]},
        {"keepalive": {"period_ms": 10, "command": "A", "params": {"bad": 3}}},
        {"keepalive": {"period_ms": 10, "command": "A", "params": {"bad.key": 3}}},
        {"keepalive": {"period_ms": 10, "command": "A", "params_expr": {"x": "(11"}}},
    ],
)
def test_wrong_structure(change: dict[str, Any]) -> None:
    from protobench.infrastructure.formats import FormatError

    with pytest.raises(FormatError):
        codec.validate(sample() | change)


@pytest.mark.parametrize(
    "props",
    [
        {"expr": "bad"},
        {"expr": "len(blk.x)"},
        {"expr": "len(blk.sum)"},
        {"type": "bytes", "value": "ff"},
        {"type": "bytes", "size": 0, "value": ""},
        {"sign_magnitude": True, "value": 0},
        {"value": 256},
        {"value": 0, "table": "bad"},
        {"value": 1, "offset": 1},
        {"value": 0, "size": 1.0},
        {"param": "unknown"},
    ],
)
def test_bad_field(props: dict[str, Any]) -> None:
    from protobench.infrastructure.formats import FormatError

    obj = checksum_tree("XOR")
    obj["defaults"]["layout"]["blocks"].insert(
        0, {"id": "x", "kind": "field", "type": "u8", **props}
    )
    with pytest.raises(FormatError):
        codec.validate(obj)


@pytest.mark.parametrize(
    "change",
    [
        {"response": {"match": {"mode": "next"}}},
        {
            "response": {
                "match": {"mode": "param", "offset": 1, "param": "bad"},
                "layout": {"blocks": []},
            }
        },
        {
            "response": {
                "match": {"mode": "next"},
                "layout": {"blocks": [{"id": "x", "kind": "payload"}]},
            }
        },
        {"params": [{"id": "x", "type": "u8", "table": "bad"}]},
        {"params": [{"id": "x", "type": "u8", "min": 5, "max": 1}]},
        {"params": [{"id": "x", "type": "u8", "min": 5, "default": 4}]},
        {"params": [{"id": "x", "type": "u8"}]},
        {"params": [{"id": "x", "type": "u8", "default": 1}], "example": {"undeclared": 1}},
    ],
)
def test_invalid_references_and_constraints(change: dict[str, Any]) -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["commands"][0].update(change)
    tree["keepalive"] = {"period_ms": 1, "command": "A"}
    with pytest.raises(FormatError):
        codec.validate(tree)


@pytest.mark.parametrize("fmt", ["json", "ini", "yaml"])
def test_malformed_value_in_valid_envelope(fmt: str) -> None:
    from protobench.infrastructure.formats import FormatError

    data = encode(codec.validate(sample()), fmt)
    if fmt == "json":
        cases = [
            data[:-1] + b',"X":' + value + b"}"
            for value in (
                b'{"a":2,"\\u0061":1}',
                b"null",
                b"NaN",
                b"1e309",
                b"-Infinity",
                b'"\\ud800"',
                b"18446744073709551616",
                b"-9223372036854775809",
                b"[1,]",
                b'{"abc" 1}',
                b'{"a":1,}',
            )
        ]
    elif fmt == "ini":
        cases = [
            data + b"\n" + tail
            for tail in (
                b"X = 5 # invalid",
                b"X = 1\n Y = 2",
                b"X = 1\nX = 2",
                b"[file]",
                b"X = [null]",
                b"X = 1.0e9999",
                b"X = 1\nX.y = 2",
                b"[commands.A.payload]",
                b"overrides = {}\noverrides.rules = []",
                b"params = []\n[commands.A.params.p]",
                b'params = [{"id":"p","type":"u8"}]',
                b'example = {"id":2}',
                b"[defaults.layout.blocks.prefix.fields.test]",
                b'overrides = {"settings":{}}',
            )
        ]
    else:
        cases = [
            data + b"\n" + tail
            for tail in (
                b"X: &anchor hello",
                b"X: *a",
                b"X: {a: 1, a: 2}",
                b"X: {<<: {}}",
                b"X: !!str 1",
                b"X: !!python/name:os.open",
                b"X: .inf",
                b"X: null",
                b"X: 2001-01-01",
                b"X: {true: false}",
                b"X: {[a]: b}",
                b"---\n{}",
            )
        ]
    for case in cases:
        with pytest.raises(FormatError) as err:
            decode(case, fmt, source="test")
        assert err.value.problem.source == "test" and err.value.problem.line


def test_wire_limits_and_localized_refusals(tmp_path: Path, translator: Any) -> None:
    from protobench.infrastructure.connection_tree import (
        MAX_BYTES,
        MAX_DEPTH,
        MAX_NODES,
        MAX_TEXT_BYTES,
    )
    from protobench.infrastructure.formats import FormatError, files
    from protobench.infrastructure.formats.readers import Budget

    data = encode(codec.validate(sample()))
    assert decode(data.ljust(MAX_BYTES))
    for raw_key, raw_value in (
        (b"X" * (MAX_TEXT_BYTES + 1), b"0"),
        (b"X", b'"' + b"a" * (MAX_TEXT_BYTES + 1) + b'"'),
    ):
        with pytest.raises(FormatError) as err:
            decode(b"[file]\n" + raw_key + b"=" + raw_value, "ini")
        assert err.value.problem.code == "formats.limit"
    with pytest.raises(FormatError) as caught:
        decode(data.ljust(MAX_BYTES + 1))
    issue = caught.value.problem
    assert issue.code == "formats.limit"
    en = translator.t(issue.code)
    translator.set_language("ru")
    assert translator.t(issue.code) != en and not translator.missing
    budget = Budget.start()
    budget.nodes = MAX_NODES - 1
    budget.count(MAX_DEPTH, "X")
    with pytest.raises(FormatError):
        budget.count(1, "X")
    with pytest.raises(FormatError):
        Budget(0).check_time()

    def nested(n: int) -> bytes:
        return data[:-1] + b',"X":' + b"[" * n + b"0" + b"]" * n + b"}"

    assert decode(nested(62))
    with pytest.raises(FormatError) as err:
        decode(nested(63))
    assert err.value.problem.code == "formats.limit"
    text = "\u00e9" * (MAX_TEXT_BYTES // 2)
    assert codec.validate(sample() | {"X": text})
    assert codec.validate(sample() | {"X" * MAX_TEXT_BYTES: 1})
    for key, value in (("X", text + "a"), ("X" * (MAX_TEXT_BYTES + 1), 1)):
        with pytest.raises(FormatError):
            decode(
                data[:-1]
                + b',"'
                + key.encode()
                + b'":'
                + json.dumps(value, ensure_ascii=False).encode()
                + b"}"
            )

    store = files.Files(codec, "1.0.0.0")
    with pytest.raises(FormatError):
        store.read(tmp_path / "missing.json")
    path = tmp_path / "sample.yml"
    from protobench.infrastructure.connection_files import directory_writer

    with directory_writer(tmp_path), pytest.raises(FormatError) as err:
        store.save(decode(data), path)
    assert err.value.problem.code == "formats.conflict"
    assert not path.exists()
    saved = store.save(decode(data), path)
    assert store.read(path) == saved


def test_serialization_guards_and_migration_collision() -> None:
    from protobench.domain.formats.migrations import rename
    from protobench.infrastructure.formats import FormatError

    doc = codec.validate(sample())
    with pytest.raises(FormatError):
        encode(doc, "wrong")
    with pytest.raises(FormatError):
        decode(encode(doc), "wrong")
    with pytest.raises(FormatError):
        codec.validate(sample() | {"X": None})
    with pytest.raises(FormatError):
        rename(sample(), "protocol", "commands")
    rename(sample(), "absent", "protocol")
    tree = doc.root.tree()
    tree["commands"][0]["name"] = "edited"
    assert tree != doc.root.tree()


def test_ini_discriminator_order_and_unknown_subtrees() -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["defaults"]["layout"]["blocks"][0]["fields"] = [{"opaque": 1}]
    tree["commands"][0]["example"] = {}
    tree["channels"] = [{"id": "T", "kind": "tcp_server", "settings": {"tls": {"enabled": False}}}]
    doc = codec.validate(tree)
    encoded = encode(doc, "ini")
    assert b"fields = [" in encoded
    swapped = encoded.replace(b'kind = "tcp_server"\n', b"") + b'kind = "tcp_server"\n'
    assert decode(swapped, "ini").root.tree() == tree
    with pytest.raises(FormatError):
        decode(encoded + b"[defaults.layout.blocks.prefix.fields.foo]\n", "ini")


@pytest.mark.parametrize(
    "blocks",
    [
        [
            {
                "kind": "bits",
                "id": "b",
                "size": 1,
                "fields": [{"id": "v", "value": 2, "offset": 0, "width": 1}],
            }
        ],
        [{"kind": "checksum", "id": "b", "algorithm": "SUM8", "range": {"from": "b", "to": "b"}}],
        [
            {
                "kind": "length",
                "id": "b",
                "size": 1,
                "encoding": "decimal",
                "range": {"from": "b", "to": "b"},
            }
        ],
        [{"kind": "const", "id": "b", "bytes": "01 02 03 04", "representation": "hex_lower"}],
        [{"kind": "bogus", "id": "x"}],
    ],
)
def test_bad_blocks(blocks: list[dict[str, Any]]) -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["defaults"]["layout"]["blocks"] = blocks
    with pytest.raises(FormatError):
        codec.validate(tree)


def test_bad_echo_and_repeat_references() -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    msg = tree["commands"][0]
    msg["response"] = {"match": {"mode": "echo"}, "layout": {"blocks": []}}
    with pytest.raises(FormatError):
        codec.validate(tree)
    msg["response"]["match"] = {"mode": "next"}
    for count, block in [
        ("65537", {"id": "a", "kind": "field", "type": "u8"}),
        ("-1", {"id": "a", "kind": "field", "type": "u8"}),
        ("2", {"id": "a", "kind": "field", "type": "u8", "table": "bad"}),
        ("2", {"id": "a", "kind": "length", "size": 1, "range": {"from": "a", "to": "b"}}),
    ]:
        msg["response"]["layout"]["blocks"] = [
            {"id": "r", "kind": "repeat", "count_expr": count, "blocks": [block]}
        ]
        with pytest.raises(FormatError):
            codec.validate(tree)


def test_identity_patch_and_noncanonical_bytes_blocked() -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["defaults"]["layout"]["blocks"] = [
        {"id": "a", "kind": "field", "type": "bytes", "value": "01"}
    ]
    for props in ({"value": "ab"}, {"value": "AB", "id": "other"}, {"value": "AB", "kind": "raw"}):
        tree["commands"][0]["overrides"] = {
            "layout": [{"id": "p", "op": "set", "block": "a", "props": props}]
        }
        with pytest.raises(FormatError):
            codec.validate(tree)


@pytest.mark.parametrize("fmt", ["json", "yaml", "ini"])
def test_exact_tree_boundaries_for_each_reader(fmt: str) -> None:
    from protobench.infrastructure.formats import FormatError
    from protobench.infrastructure.connection_tree import MAX_BYTES, MAX_TEXT_BYTES

    data = encode(codec.validate(sample()), fmt)
    assert decode(data.ljust(MAX_BYTES), fmt)
    with pytest.raises(FormatError):
        decode(data.ljust(MAX_BYTES + 1), fmt)
    for value in (b"1" * (MAX_TEXT_BYTES + 1),):
        if fmt == "ini":
            malformed = data + b'\nX = "' + value + b'"\n'
        else:
            malformed = b'{"X":"' + value + b'"}'
        with pytest.raises(FormatError) as err:
            decode(malformed, fmt)
        assert err.value.problem.code == "formats.limit"


def test_aliasing_edited_values_still_charges_file_size() -> None:
    from protobench.infrastructure.formats import FormatError

    text = "a" * 1048576
    with pytest.raises(FormatError) as err:
        codec.validate(sample() | {"X": [text] * 17})
    assert err.value.problem.code == "formats.limit"


def test_failed_replacement_preserves_original_and_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.infrastructure.formats import FormatError, files

    path = tmp_path / "current.json"
    original = json.dumps(sample(), indent=2).encode()
    path.write_bytes(original)
    store = files.Files(codec, "2.0.0.0")
    doc = store.read(path)
    from protobench.infrastructure.profile_ini import atomic_write as original_write

    def refuse(target: Path, data: bytes) -> None:
        if target == path:
            raise OSError
        original_write(target, data)

    monkeypatch.setattr("protobench_storage.formats.files.atomic_write_bytes", refuse)
    with pytest.raises(FormatError) as err:
        store.save(doc, path)
    assert err.value.problem.source == str(path)
    assert path.read_bytes() == original
    assert [p.read_bytes() for p in (tmp_path / "backups").glob("*.bak")] == [original]


@pytest.mark.parametrize(
    "tree",
    [
        {
            "commands": [],
            "variants": [
                {
                    "id": "v",
                    "kinds": ["usb"],
                    "overrides": {"settings": {"receive": {"mode": "fixed"}}},
                }
            ],
        },
        {
            "defaults": {
                "layout": {"blocks": [{"id": "x", "kind": "const", "bytes": "A0 " * 65536 + "A0"}]}
            }
        },
        {
            "defaults": {
                "layout": {
                    "blocks": [
                        {
                            "id": "x",
                            "kind": "const",
                            "bytes": "A0 " * 32768 + "A0",
                            "representation": "hex_upper",
                        }
                    ]
                }
            }
        },
    ],
)
def test_unusable_layouts_fail_validation(tree: dict[str, Any]) -> None:
    from protobench.infrastructure.formats import FormatError

    with pytest.raises(FormatError):
        codec.validate(sample() | tree)


@pytest.mark.parametrize("mixed", [False, True])
def test_ambiguous_reply_rejected_per_command(mixed: bool) -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    field = {"id": "a", "kind": "field", "type": "bytes"}
    blocks = [field]
    tree["commands"][0]["response"] = {"match": {"mode": "next"}, "layout": {"blocks": blocks}}
    if mixed:
        tree["commands"].append(
            {
                "id": "B",
                "name": "Text",
                "code": "02",
                "response": {
                    "match": {"mode": "next"},
                    "separator": ",",
                    "layout": {"blocks": [field | {"id": str(i), "token": i} for i in range(2)]},
                },
            }
        )
    doc = codec.validate(tree)
    if mixed:
        response_blocks = doc.protocol.commands[1].response or ()
        assert [b.id for b in response_blocks] == ["0", "1"]
        assert [getattr(b, "token", None) for b in response_blocks] == [0, 1]
        assert doc.protocol.commands[1].separator == ","
    blocks.append(field | {"id": "b"})
    with pytest.raises(FormatError) as bad:
        codec.validate(tree)
    assert bad.value.problem.path == "commands[A].response.layout"


def test_ambiguous_reply_in_one_channel() -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["defaults"]["receive"] = {"mode": "regex", "pattern": "OK", "timeout_ms": 10}
    field = {"id": "a", "kind": "field", "type": "bytes"}
    tree["commands"][0]["response"] = {
        "match": {"mode": "echo"},
        "layout": {"blocks": [{"id": "echo", "kind": "code"}, field]},
    }
    patch: dict[str, Any] = {}
    tree["variants"] = [
        {"id": "binary", "kinds": ["usb"], "overrides": {}},
        {"id": "text", "kinds": ["serial"], "overrides": patch},
    ]
    assert codec.validate(tree).protocol
    patch["response_layout"] = [{"id": "extra", "op": "insert", "block": field | {"id": "b"}}]
    with pytest.raises(FormatError) as bad:
        codec.validate(tree)
    assert bad.value.problem.path == "commands[A].response.layout"


@pytest.mark.parametrize("form", ["binary", "hex_upper"])
def test_request_limit_after_representation(form: str) -> None:
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    head = {"id": "a", "kind": "const", "bytes": "AA " * 32767 + "AA"}
    size = 32768 if form == "binary" else 16384
    tail = {"id": "b", "kind": "const", "bytes": bytes(size).hex(" "), "representation": form}
    tree["defaults"]["layout"]["blocks"] = [head, tail]
    frame = build(resolve(codec.validate(tree).protocol, "A"))
    assert len(frame.wire) == 65536
    head["bytes"] += " AA"
    with pytest.raises(FormatError) as bad:
        codec.validate(tree)
    assert bad.value.problem.code == "frame.error.size"


def test_represented_payload_includes_placeholders_and_literal_widths() -> None:
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    head = {"id": "a", "kind": "const", "bytes": bytes(65522).hex(" ")}
    tree["defaults"]["layout"]["blocks"] = [head, {"id": "p", "kind": "payload"}]
    span = {"from": "data", "to": "data"}
    tree["commands"][0]["payload"] = [
        {"id": "n", "kind": "length", "size": 2, "range": span},
        {"id": "data", "kind": "field", "type": "ascii", "value": "test"},
        {"id": "check", "kind": "checksum", "algorithm": "XOR", "range": span},
    ]
    tree["variants"] = [
        {"id": "plain", "kinds": ["hid"], "overrides": {}},
        {
            "id": "text",
            "kinds": ["serial"],
            "overrides": {
                "layout": [
                    {
                        "id": "hex",
                        "op": "set",
                        "block": "p",
                        "props": {"representation": "hex_upper"},
                    }
                ]
            },
        },
    ]
    frame = build(resolve(codec.validate(tree).protocol, "A", variant="text"))
    assert len(frame.wire) == 65536
    head["bytes"] += " 00"
    with pytest.raises(FormatError) as bad:
        codec.validate(tree)
    assert bad.value.problem.code == "frame.error.size"


def test_request_minimum_size_with_unbound_parameters_and_rules() -> None:
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["commands"][0]["params"] = [{"id": "x", "type": "bytes"}, {"id": "y", "type": "u16"}]
    tree["defaults"]["layout"]["blocks"] = [
        {"id": "x", "kind": "field", "type": "bytes", "param": "x"},
        {"id": "y", "kind": "field", "type": "u16", "param": "y"},
        {"id": "z", "kind": "raw", "bytes": bytes(65534).hex(" ")},
    ]
    remove = {"id": "remove", "op": "remove", "index": 0, "count": 1}
    insert = {"id": "insert", "op": "insert", "index": 0, "bytes": "01", "stage": "wire"}
    tree["defaults"]["rules"] = [insert, remove]
    resolved = resolve(codec.validate(tree).protocol, "A")
    assert len(build(resolved, {"x": b"", "y": 0}).wire) == 65536
    assert build(resolved, {"x": b"x", "y": 0}).issues[0].code == "frame.error.size"
    remove["stage"] = "wire"
    with pytest.raises(FormatError) as bad:
        codec.validate(tree)
    assert bad.value.problem.code == "frame.error.size"


def test_computed_reply_width_projects_and_decodes() -> None:
    from functools import partial
    from protobench import lazy
    from protobench.domain.receive import ResponsePlan
    from protobench.domain.resolve.resolver import resolve
    from protobench.infrastructure.receive_regex import compile_pattern

    tree = sample()
    tree["commands"][0]["response"] = {
        "match": {"mode": "next"},
        "layout": {
            "blocks": [
                {"id": "n", "kind": "field", "type": "u8"},
                {"id": "data", "kind": "field", "type": "bytes", "size": {"expr": "n"}},
            ]
        },
    }
    doc = codec.validate(tree)
    assert doc.root.tree() == tree
    resolved = resolve(doc.protocol, "A")
    plan = ResponsePlan.for_command(
        resolved,
        compiler=partial(compile_pattern, load=lazy.load),
    )
    values = {v.id: v.value for v in plan.decode(b"\x03abc").values if v.field}
    assert values["data"] == b"abc"


def test_literal_size_expression_contributes_to_request_limit() -> None:
    from protobench.infrastructure.formats import FormatError

    tree = sample()
    tree["commands"][0]["params"] = [{"id": "x", "type": "bytes"}]
    tree["defaults"]["layout"]["blocks"].append(
        {"id": "x", "kind": "field", "type": "bytes", "param": "x", "size": {"expr": "65535"}}
    )
    with pytest.raises(FormatError) as bad:
        codec.validate(tree)
    assert bad.value.problem.code == "frame.error.size"
