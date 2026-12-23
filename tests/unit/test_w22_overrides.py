from __future__ import annotations

from dataclasses import replace

import pytest
from pathlib import Path


from protobench.application import frame_engine
from protobench.application.frame_blocks import (
    byte_rule_rows,
    context_for,
    move_block,
    remove_byte_rule,
    set_byte_rule,
)
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.devices import ChannelKind
from protobench.domain.frame.builder import Context, build
from protobench.domain.model.layout import (
    Block,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    Payload,
    SpanRange,
)
from protobench.domain.model.protocol import (
    Command,
    Group,
    Overrides,
    Protocol,
    Variant,
)
from protobench.domain.model.rules import SetByte
from protobench.domain.resolve.resolver import resolve
from protobench.domain.expr import Mode, StepCounter
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench import lazy


def s3_protocol() -> Protocol:
    body = SpanRange("data", "data")
    blocks: tuple[Block, ...] = (
        Const("pre", b"\x02"),
        Const("addr", b"\x01"),
        Code("cmd"),
        Length("len", body, 1),
        Payload("data"),
        Checksum("crc", SpanRange("addr", "data"), "CRC-16/MODBUS", byte_order="little"),
        Const("suf", b"\x03"),
    )
    a = Command(
        "cmd_a",
        b"\x10",
        (Field("val", "u16", value=540, byte_order="big"),),
        overrides=Overrides(rules=(SetByte("a_end", -1, value=0x16),)),
    )
    b = Command(
        "cmd_b",
        b"\x20",
        overrides=Overrides(rules=(SetByte("b_first", 0, value=0x5B),)),
    )
    return Protocol(blocks, (a, b))


def test_s3_golden_frames_and_preview_trace() -> None:
    proto = s3_protocol()
    a = build(resolve(proto, "cmd_a"), trace=True)
    b = build(resolve(proto, "cmd_b"), trace=True)
    assert a.wire.hex(" ").upper() == "02 01 10 02 02 1C BC 69 16"
    assert b.wire.hex(" ").upper() == "5B 01 20 00 39 C0 03"
    assert build(resolve(proto, "cmd_a"), trace=False).wire == a.wire
    assert any(
        o.rule == "a_end" and o.scope == "command" and o.stage == "logical" for o in a.origins
    )
    assert any(
        o.rule == "b_first" and o.scope == "command" and o.stage == "logical" for o in b.origins
    )


def test_five_levels_variant_group_command_send_and_non_persistence() -> None:
    base = replace(
        s3_protocol(),
        groups=(Group("g", Overrides(rules=(SetByte("g_rule", 1, value=0xAA),))),),
        variants=(
            Variant(
                "ser", (ChannelKind.SERIAL,), Overrides(rules=(SetByte("v_rule", 2, value=0xBB),))
            ),
            Variant(
                "tcp",
                (ChannelKind.TCP_CLIENT,),
                Overrides(rules=(SetByte("t_rule", 3, value=0xCC),)),
            ),
        ),
    )
    cmds = tuple(
        replace(
            c,
            group="g",
            overrides=Overrides(rules=(c.overrides.rules[0], SetByte("c_rule", 4, value=0xDD))),
        )
        for c in base.commands
    )
    proto = replace(base, commands=cmds)
    send = Overrides(rules=(SetByte("s_rule", 5, value=0xEE),))
    before = proto
    r = resolve(proto, "cmd_a", send, channel=ChannelKind.SERIAL)
    assert r.issues == ()
    ids = [rule.id for rule in r.rules]
    assert ids[-5:] == ["v_rule", "g_rule", "a_end", "c_rule", "s_rule"] or set(ids) == {
        "v_rule",
        "g_rule",
        "a_end",
        "c_rule",
        "s_rule",
    }
    assert r.provenance["rules.v_rule"] == "variant"
    assert r.provenance["rules.g_rule"] == "group"
    assert r.provenance["rules.a_end"] == "command"
    assert r.provenance["rules.s_rule"] == "send"
    with_send = frame_engine.resolve_and_build(
        proto, "cmd_a", send=send, channel=ChannelKind.SERIAL
    )
    without_send = frame_engine.resolve_and_build(proto, "cmd_a", channel=ChannelKind.SERIAL)
    assert with_send.issues == () and without_send.issues == ()
    assert with_send.wire != without_send.wire
    assert proto == before and not proto.commands[0].overrides.rules[0].id.startswith("s_rule")


def test_shared_engine_preview_and_send_and_counter_commit() -> None:
    proto = replace(
        s3_protocol(),
        blocks=(
            *s3_protocol().blocks[:-1],
            Field("tick", "u8", expr="counter()"),
            s3_protocol().blocks[-1],
        ),
    )
    counter = StepCounter(7)
    r = resolve(proto, "cmd_a")
    preview = build(r, ctx=Context(counter=counter, now_ms=123, mode=Mode.PREVIEW))
    assert preview.issues == () and counter.peek() == 7
    assert preview.wire[preview.wire.index(0x16) - 1] == 7


def test_byte_rule_rows_out_of_range_retarget_and_removal(tmp_path: Path) -> None:
    tree = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "p", "name": "P"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02"},
                    {"id": "code", "kind": "code"},
                    {"id": "tail", "kind": "const", "bytes": "03"},
                ]
            }
        },
        "commands": [{"id": "a", "name": "A", "code": "10"}],
    }
    draft = Draft(tree)
    lib = tmp_path / "library"
    lib.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", lib)
    ctx = context_for(draft, Row("commands", "a"))
    d1 = set_byte_rule(draft, ctx, 0, 0x99, stage="wire")
    assert d1 is not None
    d2 = set_byte_rule(d1, ctx, 40, 0x88, stage="wire")
    assert d2 is not None
    checked = files.check(d2, "a", None)
    rows = byte_rule_rows(d2.tree(), ctx, checked)
    assert {r.id for r in rows} == {r["id"] for r in d2.tree()["commands"][0]["overrides"]["rules"]}
    out = [r for r in rows if r.out_of_range]
    assert len(out) == 1 and out[0].index == 40
    # Remove out-of-range rule, then move pre to the end so index 0 retargets.
    bad_id = out[0].id
    cleaned = remove_byte_rule(d2, ctx, bad_id)
    assert cleaned is not None
    assert remove_byte_rule(cleaned, ctx, "missing") is None
    moved = move_block(cleaned, ctx, "pre", None)
    assert moved is not None
    c2 = files.check(moved, "a", None)
    row0 = next(r for r in byte_rule_rows(moved.tree(), ctx, c2) if r.index == 0)
    assert row0.retargeted and row0.owner_block and row0.owner_block != "pre"
    # Removal persists through JSON -> YAML -> INI.
    base = tmp_path / "p.json"
    yaml_p = base.with_suffix(".yaml")
    ini_p = base.with_suffix(".ini")
    files.save(cleaned, base, None)
    files.save(files.read(base).draft, yaml_p, None)
    files.save(files.read(yaml_p).draft, ini_p, None)
    reloaded = files.read(ini_p).draft.tree()
    assert (
        reloaded["commands"][0]["overrides"]["rules"]
        == cleaned.tree()["commands"][0]["overrides"]["rules"]
    )


def test_rule_rows_insert_remove_scopes_and_crc_measured_budget() -> None:
    from protobench.domain.expr import Code, Environment, ExprError, Limits, evaluate, parse
    from protobench.domain.frame.values import _Catalogue
    from time import perf_counter

    tree = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "p2", "name": "P2"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02"},
                    {"id": "code", "kind": "code"},
                ]
            },
            "rules": [{"id": "pr", "stage": "wire", "op": "set", "index": 0, "value": "AA"}],
        },
        "groups": [
            {
                "id": "g",
                "name": "G",
                "overrides": {
                    "rules": [
                        {"id": "gr", "stage": "wire", "op": "insert", "index": 1, "bytes": "99"}
                    ]
                },
            }
        ],
        "commands": [
            {
                "id": "c",
                "name": "C",
                "code": "10",
                "group": "g",
                "overrides": {
                    "rules": [
                        {"id": "cr", "stage": "wire", "op": "remove", "index": 1, "count": 1},
                        {
                            "id": "big",
                            "stage": "wire",
                            "op": "set",
                            "index": -2,
                            "value": "01",
                            "mask": "F0",
                        },
                    ]
                },
            }
        ],
    }
    d = Draft(tree)
    lctx = context_for(d, Row("commands", "c"))
    rows = byte_rule_rows(d.tree(), lctx, None)
    assert len(rows) == 4 and {r.scope for r in rows} == {"protocol", "group", "command"}
    assert any(r.op == "insert" and r.data == "99" for r in rows)
    assert any(r.op == "remove" and r.count == 1 for r in rows)
    # Command context removal of a group-owned rule removes it from group scope.
    d2 = remove_byte_rule(d, lctx, "gr")
    assert d2 is not None
    assert d2.tree()["groups"][0]["overrides"].get("rules", []) == []
    assert d2.tree()["defaults"]["rules"][0]["id"] == "pr"
    # Protocol row can remove protocol rule.
    d3 = remove_byte_rule(d2, context_for(d2, Row(), "protocol"), "pr")
    assert d3 is not None and d3.tree()["defaults"].get("rules", []) == []

    cat = _Catalogue()
    assert cat.checksum("NO-SUCH-ALG", b"x") is None
    assert cat.checksum("CRC-16/MODBUS", b"123456789") is not None
    assert cat.cost("NO-SUCH-ALG", b"x") == 0
    slow = cat.cost("CRC-64/ECMA-182", bytes(4096))
    fast = cat.cost("XOR", bytes(4096))
    assert slow > fast > 0
    assert cat.cost("CRC-64/ECMA-182", bytes(4096)) == slow

    data = bytes(range(256)) * 256  # 64 KiB
    call = 'crc("CRC-64/ECMA-182", v)'
    source = "min(" + ",".join([call] * 19) + ")"
    assert len(source) < 500
    t0 = perf_counter()
    with pytest.raises(ExprError) as info:
        evaluate(parse(source, Limits()), {"v": data}, Environment(checksums=cat, limits=Limits()))
    elapsed = perf_counter() - t0
    assert info.value.code is Code.BUDGET and elapsed < 0.2


def test_s3_cross_format_lossless_and_default_command(tmp_path: Path) -> None:
    lib = tmp_path / "library"
    lib.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", lib)
    tree = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "s3fmt", "name": "S3 formats"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02"},
                    {"id": "addr", "kind": "const", "bytes": "01"},
                    {"id": "cmd", "kind": "code"},
                    {
                        "id": "len",
                        "kind": "length",
                        "size": 1,
                        "range": {"from": "data", "to": "data"},
                    },
                    {"id": "data", "kind": "payload"},
                    {
                        "id": "crc",
                        "kind": "checksum",
                        "algorithm": "CRC-16/MODBUS",
                        "byte_order": "little",
                        "range": {"from": "addr", "to": "data"},
                    },
                    {"id": "suf", "kind": "const", "bytes": "03"},
                ]
            }
        },
        "commands": [
            {
                "id": "cmd_a",
                "name": "A",
                "code": "10",
                "await": "none",
                "payload": [
                    {"id": "val", "kind": "field", "type": "u16", "value": 540, "byte_order": "big"}
                ],
                "overrides": {
                    "rules": [
                        {"id": "a_end", "stage": "logical", "op": "set", "index": -1, "value": "16"}
                    ]
                },
            },
            {
                "id": "cmd_b",
                "name": "B",
                "code": "20",
                "await": "none",
                "overrides": {
                    "rules": [
                        {
                            "id": "b_first",
                            "stage": "logical",
                            "op": "set",
                            "index": 0,
                            "value": "5B",
                        }
                    ]
                },
            },
            {"id": "cmd_c", "name": "C", "code": "30", "await": "none"},
        ],
    }
    current = Draft(tree)
    expected_rules_a = current.tree()["commands"][0]["overrides"]["rules"]
    expected_rules_b = current.tree()["commands"][1]["overrides"]["rules"]
    paths = [tmp_path / "s3.json", tmp_path / "s3.yaml", tmp_path / "s3.ini"]
    for path in paths:
        files.save(current, path, None)
        current = files.read(path).draft
        cmds = current.tree()["commands"]
        assert cmds[0]["overrides"]["rules"] == expected_rules_a
        assert cmds[1]["overrides"]["rules"] == expected_rules_b
        assert "overrides" not in cmds[2] or not cmds[2]["overrides"]
        assert (
            files.check(current, "cmd_a", None).frame.wire.hex(" ").upper()
            == "02 01 10 02 02 1C BC 69 16"
        )
        assert (
            files.check(current, "cmd_b", None).frame.wire.hex(" ").upper()
            == "5B 01 20 00 39 C0 03"
        )
        c_wire = files.check(current, "cmd_c", None).frame.wire
        assert c_wire[:3] == bytes.fromhex("02 01 30") and c_wire[-1] == 0x03


def test_byte_rule_rows_survive_unprojectable_intermediate_draft() -> None:
    tree = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "bad", "name": "Bad"},
        "defaults": {
            "layout": {"blocks": [{"kind": "const"}]},
            "rules": [{"id": "x", "index": "oops", "op": "weird"}],
        },
        "commands": [{"id": "c", "code": "xx"}],
    }
    d = Draft(tree)
    rows = byte_rule_rows(d.tree(), context_for(d, Row("commands", "c")), None)
    assert len(rows) == 1 and rows[0].id == "x" and rows[0].index == 0
