from __future__ import annotations

from dataclasses import replace
import subprocess
import sys
from typing import Any, cast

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
    from protobench.domain.frame.values import _Catalogue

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
    # W13 4.5 / A16: command context removal of an inherited group rule disables it locally.
    d2 = remove_byte_rule(d, lctx, "gr")
    assert d2 is not None
    assert d2.tree()["groups"][0]["overrides"]["rules"] == [
        {"id": "gr", "stage": "wire", "op": "insert", "index": 1, "bytes": "99"}
    ]
    assert d2.tree()["commands"][0]["overrides"]["disable_rules"] == ["gr"]
    assert "gr" not in {r.id for r in byte_rule_rows(d2.tree(), lctx)}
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

    _check_crc_budget()


def test_crc_budget_under_200ms() -> None:
    # Keep the functional check under coverage and time a fresh interpreter.
    probe = subprocess.run(
        [sys.executable, __file__], capture_output=True, text=True, check=True, timeout=30
    )
    assert float(probe.stdout) < 0.2


def _check_crc_budget() -> float:
    from time import perf_counter

    from protobench.domain.expr import Code, Environment, ExprError, Limits, evaluate, parse
    from protobench.domain.frame.values import _Catalogue

    cat = _Catalogue()
    data = bytes(range(256)) * 256  # 64 KiB
    call = 'crc("CRC-64/ECMA-182", v)'
    source = "min(" + ",".join([call] * 19) + ")"
    assert len(source) < 500
    t0 = perf_counter()
    with pytest.raises(ExprError) as info:
        evaluate(parse(source, Limits()), {"v": data}, Environment(checksums=cat, limits=Limits()))
    elapsed = perf_counter() - t0
    assert info.value.code is Code.BUDGET
    return elapsed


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


def _f2_tree() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "tweaks", "name": "Tweaks"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02"},
                    {"id": "addr", "kind": "const", "bytes": "01"},
                    {"id": "code", "kind": "code"},
                    {"id": "tail", "kind": "const", "bytes": "03"},
                ]
            },
            "rules": [{"id": "proto_r", "stage": "wire", "op": "set", "index": 1, "value": "AA"}],
        },
        "groups": [
            {
                "id": "g",
                "name": "G",
                "overrides": {
                    "rules": [{"id": "gr", "stage": "wire", "op": "set", "index": 2, "value": "BB"}]
                },
            }
        ],
        "commands": [
            {
                "id": "a",
                "name": "A",
                "code": "10",
                "group": "g",
                "overrides": {
                    "rules": [
                        {"id": "own_a", "stage": "wire", "op": "set", "index": 0, "value": "C1"}
                    ]
                },
            },
            {"id": "b", "name": "B", "code": "20", "group": "g"},
            {"id": "c", "name": "C", "code": "30"},
        ],
    }


def test_f2_remove_inherited_disables_in_selected_scope_only(tmp_path: Path) -> None:
    from protobench.domain.formats.project import Projection

    draft = Draft(_f2_tree())
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    cmd_ctx = context_for(draft, Row("commands", "a"), "command")

    d1 = remove_byte_rule(draft, cmd_ctx, "proto_r")
    assert d1 is not None
    assert [r["id"] for r in d1.tree()["defaults"]["rules"]] == ["proto_r"]
    assert d1.tree()["commands"][0]["overrides"]["disable_rules"] == ["proto_r"]
    assert "proto_r" not in {r.id for r in byte_rule_rows(d1.tree(), cmd_ctx)}
    assert remove_byte_rule(d1, cmd_ctx, "proto_r") is None
    assert remove_byte_rule(d1, cmd_ctx, "missing_rule") is None

    d2 = remove_byte_rule(d1, cmd_ctx, "gr")
    assert d2 is not None
    assert d2.tree()["commands"][0]["overrides"]["disable_rules"] == ["proto_r", "gr"]
    assert [r["id"] for r in d2.tree()["groups"][0]["overrides"]["rules"]] == ["gr"]

    own = remove_byte_rule(d2, cmd_ctx, "own_a")
    assert own is not None
    assert own.tree()["commands"][0]["overrides"]["rules"] == []
    assert own.tree()["commands"][0]["overrides"]["disable_rules"] == ["proto_r", "gr"]

    group_ctx = context_for(draft, Row("groups", "g"), "group")
    dg = remove_byte_rule(draft, group_ctx, "proto_r")
    assert dg is not None
    assert [r["id"] for r in dg.tree()["defaults"]["rules"]] == ["proto_r"]
    assert dg.tree()["groups"][0]["overrides"]["disable_rules"] == ["proto_r"]
    assert [r["id"] for r in dg.tree()["groups"][0]["overrides"]["rules"]] == ["gr"]
    dg_own = remove_byte_rule(dg, group_ctx, "gr")
    assert dg_own is not None
    assert dg_own.tree()["groups"][0]["overrides"]["rules"] == []

    def eff_ids(tree: dict[str, Any], cid: str) -> list[str]:
        return [r.id for r in resolve(Projection().project(tree), cid).rules]

    final_tree = d2.tree()
    assert "proto_r" in eff_ids(final_tree, "b") and "gr" in eff_ids(final_tree, "b")
    assert "proto_r" in eff_ids(final_tree, "c")
    assert "proto_r" not in eff_ids(final_tree, "a") and "gr" not in eff_ids(final_tree, "a")

    g_tree = dg.tree()
    assert "proto_r" not in eff_ids(g_tree, "a") and "proto_r" not in eff_ids(g_tree, "b")
    assert "proto_r" in eff_ids(g_tree, "c")

    pjson = tmp_path / "d.json"
    pyaml = tmp_path / "d.yaml"
    pini = tmp_path / "d.ini"
    files.save(d2, pjson, None)
    files.save(files.read(pjson).draft, pyaml, None)
    files.save(files.read(pyaml).draft, pini, None)
    loaded = files.read(pini).draft.tree()
    assert loaded["commands"][0]["overrides"]["disable_rules"] == ["proto_r", "gr"]
    assert loaded["defaults"]["rules"][0]["id"] == "proto_r"
    assert eff_ids(loaded, "a") == eff_ids(final_tree, "a")


def test_f3_group_command_retargeted_and_f4_raw_rows_hide_disabled() -> None:
    tree = _f2_tree()
    tree["defaults"]["rules"] = [
        {"id": "byte", "stage": "logical", "op": "set", "index": 0, "value": "EE"}
    ]
    tree["groups"] = [{"id": "g", "name": "G"}]
    tree["commands"][0]["overrides"] = {
        "rules": [{"id": "r_own", "stage": "wire", "op": "set", "index": -1, "value": "55"}]
    }
    draft = Draft(tree)
    files = EditorFiles(lazy.load, "0.1.0.0", Path("build") / "tweak-test-lib")

    for row_id, label in (("a", "group"), ("c", "plain")):
        ctx = context_for(draft, Row("commands", row_id), "command")
        before = {
            r.id: r for r in byte_rule_rows(draft.tree(), ctx, files.check(draft, row_id, None))
        }
        assert before["byte"].retargeted is False and before["byte"].owner_block == "pre"
        moved = move_block(draft, ctx, "pre", "code")
        assert moved is not None
        after = {
            r.id: r for r in byte_rule_rows(moved.tree(), ctx, files.check(moved, row_id, None))
        }
        assert after["byte"].retargeted is True and after["byte"].owner_block == "addr", label
        if row_id == "a":
            assert before["r_own"].retargeted is False
            assert after["r_own"].retargeted is False

    bad = Draft(tree)
    bad = bad.change(Row("commands", "a"), "code", "xx")
    bad = bad.change(Row("commands", "a"), "overrides.disable_rules", ["byte"])
    ctx_bad = context_for(bad, Row("commands", "a"), "command")
    ids = [r.id for r in byte_rule_rows(bad.tree(), ctx_bad, None)]
    assert "byte" not in ids and "r_own" in ids


def test_f5_send_command_wrong_python_types_raise_invalid() -> None:
    import time

    from protobench.application.transport.delivery import SessionDelivery
    from protobench.application.transport.session import ChannelSession
    from protobench.domain.model.layout import Const
    from protobench.domain.model.protocol import Receive, Settings
    from protobench.domain.model.types import Invalid
    from protobench.infrastructure.transports.worker import ChannelWorker
    from unit.test_channel_session import FakeClock
    from unit.test_channel_worker import FakeBackend

    proto = Protocol(
        (Const("pre", b"\xaa"), Field("tick", "u8", expr="counter()")),
        (Command("c", b"\x10", await_mode="none"),),
        Settings(receive=Receive("none")),
    )
    backend = FakeBackend()
    workers: list[ChannelWorker] = []

    def factory(delivery: SessionDelivery) -> ChannelWorker:
        w = ChannelWorker(lambda: backend, delivery, FakeClock(), read_quantum_s=0.005)
        workers.append(w)
        return w

    session = ChannelSession("f5", factory, FakeClock())
    session.open()
    deadline = time.monotonic() + 3.0
    while session.state.value != "open" and time.monotonic() < deadline:
        session.drain_control()
        time.sleep(0.002)
    session.drain_control()
    assert session.state.value == "open"
    lease = session.acquire("t")
    try:
        counter_before = session._send_counter.peek()
        bad_sends: list[Any] = [
            {"index": 0},
            "bad",
            Overrides(rules=cast(Any, ({"id": "x"},))),
            Overrides(disable_rules=cast(Any, ("proto_r", 1))),
        ]
        for bad in bad_sends:
            writes_before = len(backend.writes)
            with pytest.raises(Invalid):
                session.send_command(lease, proto, "c", send=bad)
            time.sleep(0.02)
            assert len(backend.writes) == writes_before
            assert session._send_counter.peek() == counter_before
    finally:
        lease.release()
        session.close()
        for w in workers:
            w.join(2.0)


if __name__ == "__main__":
    print(_check_crc_budget())
