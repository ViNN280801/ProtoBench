"""Pure tree-level block layout and byte rule operations for W19."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from protobench import lazy
from protobench_ui.application import frame_blocks
from protobench.application.frame_blocks import (
    can_merge,
    can_resize,
    can_split,
    context_for,
    detach_layout,
    effective_slots,
    hex_edit,
    insert_block,
    merge_blocks,
    move_block,
    new_block,
    parse_hex,
    parse_typed_value,
    remove_block,
    remove_byte_rule,
    reset_block,
    scope_row,
    resize_block,
    set_block_props,
    set_byte_rule,
    set_value,
    split_block,
    to_raw_block,
    unique_id,
    visual_items,
)
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.model.types import Invalid
from protobench.infrastructure.protocol_editor import EditorFiles


@pytest.fixture
def files(tmp_path: Path) -> EditorFiles:
    return EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")


def raw_tree() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "blocks", "name": "Blocks", "byte_order": "big"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02", "x-tag": "keep"},
                    {"id": "code", "kind": "code"},
                    {
                        "id": "crc",
                        "kind": "checksum",
                        "algorithm": "SUM8",
                        "range": {"from": "code", "to": "code"},
                    },
                    {
                        "id": "word",
                        "kind": "field",
                        "type": "u16",
                        "value": 4660,
                        "x-meta": {"note": "keep"},
                    },
                    {"id": "data", "kind": "payload"},
                    {"id": "tail", "kind": "const", "bytes": "03"},
                ]
            }
        },
        "groups": [
            {
                "id": "g",
                "name": "Group",
                "overrides": {
                    "layout": [
                        {"id": "grp_tail", "op": "set", "block": "tail", "props": {"bytes": "0D"}}
                    ]
                },
            }
        ],
        "commands": [
            {
                "id": "a",
                "name": "A",
                "code": "10",
                "group": "g",
                "payload": [{"id": "pa", "kind": "field", "type": "u8", "value": 1}],
            },
            {
                "id": "b",
                "name": "B",
                "code": "11",
                "group": "g",
                "payload": [
                    {"id": "pb1", "kind": "field", "type": "u8", "value": 2},
                    {"id": "pb2", "kind": "const", "bytes": "AB CD"},
                ],
            },
            {"id": "solo", "name": "Solo", "code": "20"},
        ],
    }


def make_draft() -> Draft:
    return Draft(raw_tree())


def cmd_ctx(draft: Draft, cid: str = "b", target: str = "") -> Any:
    return context_for(draft, Row("commands", cid), target)


def ids(effective: Any) -> list[str]:
    return [block["id"] for block in effective.slots]


def test_context_targets_and_fallbacks() -> None:
    draft = make_draft()
    assert context_for(draft, Row("commands", "b")).scope == "command"
    assert context_for(draft, Row("commands", "b")).variant is None
    assert context_for(draft, Row("commands", "b"), "protocol").scope == "protocol"
    assert context_for(draft, Row("commands", "b"), "group").group_id == "g"
    assert context_for(draft, Row("commands", "solo"), "group").scope == "command"
    assert context_for(draft, Row("commands", "missing")).scope == "protocol"
    assert context_for(draft, Row("groups", "g")).scope == "group"
    assert context_for(draft, Row("groups", "g"), "command").scope == "group"
    assert context_for(draft, Row()).scope == "protocol"
    assert context_for(draft, Row(), "command").scope == "protocol"


def test_effective_and_visual_items_provenance_and_expansion() -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    eff = effective_slots(draft.tree(), ctx)
    assert ids(eff) == ["pre", "code", "crc", "word", "data", "tail"]
    assert eff.block_scopes["tail"] == "protocol"
    assert eff.prop_scopes["tail"]["bytes"] == "group"
    visual = visual_items(draft.tree(), ctx)
    keys = [item.key for item in visual]
    assert keys == ["pre", "code", "crc", "word", "pb1", "pb2", "tail"]
    ctx_b = cmd_ctx(draft, "b")
    keys_b = [item.key for item in visual_items(draft.tree(), ctx_b)]
    assert keys_b == ["pre", "code", "crc", "word", "pb1", "pb2", "tail"]
    children = [item for item in visual_items(draft.tree(), ctx_b) if item.container == "payload"]
    assert [c.key for c in children] == ["pb1", "pb2"]
    assert all(c.slot_id == "data" and c.scope == "command" and not c.inherited for c in children)
    pre_item = visual_items(draft.tree(), ctx_b)[0]
    assert pre_item.inherited and pre_item.scope == "protocol"
    assert pre_item.block["x-tag"] == "keep"
    assert context_for(draft, Row("commands", "b"), "protocol")
    group_visual = visual_items(draft.tree(), context_for(draft, Row("groups", "g")))
    assert "data" in [item.key for item in group_visual]
    solo_ctx = cmd_ctx(draft, "solo")
    assert "data" in [item.key for item in visual_items(draft.tree(), solo_ctx)]


def test_set_block_props_protocol_and_patch_and_reset(files: EditorFiles) -> None:
    draft = make_draft()
    pctx = context_for(draft, Row(), "protocol")
    changed = set_block_props(draft, pctx, "pre", {"bytes": "AA BB"})
    assert changed is not None
    assert changed.record(Row())["defaults"]["layout"]["blocks"][0]["bytes"] == "AA BB"
    assert changed.record(Row())["defaults"]["layout"]["blocks"][0]["x-tag"] == "keep"
    assert set_block_props(changed, pctx, "pre", {"bytes": "AA BB"}) is None
    with_order = set_block_props(changed, pctx, "pre", {"byte_order": "little"})
    assert with_order is not None
    cleared = set_block_props(with_order, pctx, "pre", {"byte_order": None})
    assert cleared is not None
    assert "byte_order" not in effective_slots(cleared.tree(), pctx).slots[0]

    bctx = cmd_ctx(draft)
    patched = set_block_props(draft, bctx, "pre", {"bytes": "5B"})
    assert patched is not None
    assert draft.record(Row())["defaults"]["layout"]["blocks"][0]["bytes"] == "02"
    assert patched.record(Row("commands", "b"))["overrides"]["layout"][-1] == {
        "id": patched.record(Row("commands", "b"))["overrides"]["layout"][-1]["id"],
        "op": "set",
        "block": "pre",
        "props": {"bytes": "5B"},
    }
    assert set_block_props(patched, bctx, "pre", {"bytes": "5B"}) is None
    eff = effective_slots(patched.tree(), bctx)
    assert eff.prop_scopes["pre"]["bytes"] == "command"
    reset = reset_block(patched, bctx, "pre")
    assert reset is not None
    assert effective_slots(reset.tree(), bctx).slots == effective_slots(draft.tree(), bctx).slots
    assert reset_block(reset, bctx, "pre") is None
    assert reset_block(draft, pctx, "pre") is None

    checked = files.check(patched, "b", None)
    assert checked.frame.wire.startswith(bytes.fromhex("5B 11"))
    assert files.check(reset, "b", None).frame.wire == wire(draft, "b")


def wire(draft: Draft, cid: str, variant: str | None = None) -> bytes:
    from protobench.domain.formats.descriptors import RECORDS, CHOICES

    block_fields = {m.name for name in CHOICES["Block"][1].values() for m in RECORDS[name].fields}

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            items = (
                node.items()
                if "kind" not in node
                else ((k, v) for k, v in node.items() if k in block_fields)
            )
            return {k: clean(v) for k, v in items}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    from protobench.domain.formats.project import Projection
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve

    tree = clean(draft.tree())
    proto = Projection().project(tree)
    return build(resolve(proto, cid, variant=variant)).wire


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5b", b"\x5b"),
        ("5B", b"\x5b"),
        ("02 1c", b"\x02\x1c"),
        ("021C", b"\x02\x1c"),
        ("0x02, 0x1c", b"\x02\x1c"),
        ("", b""),
    ],
)
def test_parse_hex_valid(text: str, expected: bytes) -> None:
    assert parse_hex(text) == expected


@pytest.mark.parametrize("text", ["5", "GG", "5B 1", "0x", "12-34", "12\n34extra"])
def test_parse_hex_rejects_bad_text(text: str) -> None:
    with pytest.raises(Invalid):
        parse_hex(text)


def test_hex_edit_typed_fields_and_endianness(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    edited = hex_edit(draft, ctx, "word", "beef")
    assert edited is not None
    eff_word = next(b for b in effective_slots(edited.tree(), ctx).slots if b["id"] == "word")
    assert eff_word["value"] == 0xBEEF
    assert eff_word["x-meta"] == {"note": "keep"}
    assert edited.record(Row("commands", "b"))["overrides"]["layout"][-1]["op"] == "set"
    wire = files.check(edited, "b", None).frame.wire
    assert bytes.fromhex("BE EF") in wire

    little = set_block_props(draft, ctx, "word", {"byte_order": "little"})
    assert little is not None
    swapped = hex_edit(little, ctx, "word", "EFBE")
    assert swapped is not None
    assert bytes.fromhex("EF BE") in files.check(swapped, "b", None).frame.wire
    with pytest.raises(Invalid):
        hex_edit(draft, ctx, "word", "01")
    with pytest.raises(Invalid):
        hex_edit(draft, ctx, "crc", "00")
    assert set_block_props(draft, ctx, "word", {"byte_order": "big"}) is not None


def test_hex_edit_clears_param_binding_at_command_scope_via_valid_patch(files: EditorFiles) -> None:
    tree = raw_tree()
    tree["defaults"]["layout"]["blocks"].append(
        {"id": "bound", "kind": "field", "type": "u8", "param": "p"}
    )
    for cmd in tree["commands"]:
        cmd["params"] = [{"id": "p", "type": "u8", "default": 7}]
    draft = Draft(tree)
    ctx = cmd_ctx(draft)
    before = files.check(draft, "b", None)
    assert before.frame.issues == ()

    edited = hex_edit(draft, ctx, "bound", "2A")
    assert edited is not None
    checked = files.check(edited, "b", None)
    assert checked.frame.issues == ()
    block = next(b for b in effective_slots(edited.tree(), ctx).slots if b["id"] == "bound")
    assert block.get("param") is None and block.get("value") == 42
    assert b"\x2a" in checked.frame.wire
    reset = reset_block(edited, ctx, "bound")
    assert reset is not None
    assert files.check(reset, "b", None).frame.wire == before.frame.wire


def test_set_value_encodes_and_rejects_unrepresentable(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    updated = set_value(draft, ctx, "word", 513)
    assert updated is not None
    assert bytes.fromhex("02 01") in files.check(updated, "b", None).frame.wire
    with pytest.raises(Invalid):
        set_value(draft, ctx, "word", 70000)
    text_tree = raw_tree()
    text_tree["defaults"]["layout"]["blocks"].append(
        {"id": "blob", "kind": "field", "type": "bytes", "value": "01 02"}
    )
    td = Draft(text_tree)
    b_up = set_value(td, context_for(td, Row("commands", "b"), "protocol"), "blob", b"\xfe")
    assert b_up is not None
    blob = next(b for b in b_up.tree()["defaults"]["layout"]["blocks"] if b["id"] == "blob")
    assert blob["value"] == "FE"


def test_split_merge_resize_and_to_raw(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    assert can_split({"kind": "field", "id": "x", "type": "u16"}, "layout", "command") == (
        "blocks.reason.typed"
    )
    with pytest.raises(Invalid):
        split_block(draft, ctx, "word", 1)
    with pytest.raises(Invalid):
        split_block(draft, ctx, "pre", 0)
    with pytest.raises(Invalid):
        split_block(draft, context_for(draft, Row("groups", "g")), "pb2", 1)

    raw_word = to_raw_block(draft, ctx, "word", bytes.fromhex("12 34"))
    raw_block = next(b for b in effective_slots(raw_word.tree(), ctx).slots if b["id"] == "word")
    assert raw_block["kind"] == "raw" and raw_block["bytes"] == "12 34"
    assert raw_block["x-meta"] == {"note": "keep"}
    assert wire(raw_word, "b") == wire(draft, "b")

    split = split_block(raw_word, ctx, "word", 1, new_id="word_hi")
    eff = effective_slots(split.tree(), ctx).slots
    positions = [b["id"] for b in eff]
    assert positions.index("word_hi") == positions.index("word") + 1
    assert wire(split, "b") == wire(draft, "b")
    merged = merge_blocks(split, ctx, "word", "word_hi")
    assert wire(merged, "b") == wire(draft, "b")
    assert ids(effective_slots(merged.tree(), ctx)) == ids(effective_slots(draft.tree(), ctx))

    resized = resize_block(draft, ctx, "tail", 3, fill=0x55)
    assert resized is not None
    assert files.check(resized, "b", None).frame.wire.endswith(bytes.fromhex("0D 55 55"))
    tail_block = next(b for b in effective_slots(resized.tree(), ctx).slots if b["id"] == "tail")
    assert tail_block["bytes"] == "0D 55 55"
    with pytest.raises(Invalid):
        resize_block(draft, ctx, "crc", 2)
    length_tree = raw_tree()
    length_tree["defaults"]["layout"]["blocks"].insert(
        1, {"id": "len", "kind": "length", "size": 1, "range": {"from": "code", "to": "code"}}
    )
    ld = Draft(length_tree)
    lctx = context_for(ld, Row("commands", "b"))
    l2 = resize_block(ld, lctx, "len", 2)
    assert l2 is not None
    with pytest.raises(Invalid):
        resize_block(l2, lctx, "len", 3)
    with pytest.raises(Invalid):
        resize_block(draft, ctx, "word", 4)
    assert can_resize({"kind": "length", "size": 1}, "layout", "command") == ""
    assert can_merge({"kind": "const", "bytes": "01"}, {"kind": "raw", "bytes": "02"}) == ""


def test_payload_child_split_merge_move_and_scope_guard(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    assert visual_items(draft.tree(), ctx)[0].inherited
    split = split_block(draft, ctx, "pb2", 1)
    command_b = split.record(Row("commands", "b"))
    payload_ids = [b["id"] for b in command_b["payload"]]
    assert payload_ids == ["pb1", "pb2", split_payload_child_id(command_b)]
    assert not any(
        op.get("block") in ("pb2",) for op in command_b.get("overrides", {}).get("layout", [])
    )
    assert wire(split, "b") == wire(draft, "b")

    merged = merge_blocks(split, ctx, "pb2", split_payload_child_id(command_b))
    assert merged is not None
    assert merged.record(Row("commands", "b"))["payload"] == draft.record(Row("commands", "b"))[
        "payload"
    ] or wire(merged, "b") == wire(draft, "b")

    moved = move_block(draft, ctx, "pb2", "pb1")
    assert moved is not None
    assert [b["id"] for b in moved.record(Row("commands", "b"))["payload"]] == ["pb2", "pb1"]
    assert move_block(moved, ctx, "pb2", "pb2") is None
    assert can_split({"kind": "const", "bytes": "AA BB"}, "payload", "group") == (
        "blocks.reason.scope"
    )


def split_payload_child_id(command_b: dict[str, Any]) -> str:
    return str(next(b["id"] for b in command_b["payload"] if b["id"] not in ("pb1", "pb2")))


def test_move_layout_blocks_noop_and_visual_anchor(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    moved = move_block(draft, ctx, "crc", "tail")
    assert moved is not None
    assert ids(effective_slots(moved.tree(), ctx)) == [
        "pre",
        "code",
        "word",
        "data",
        "crc",
        "tail",
    ]
    assert all(i.level.name != "ERROR" for i in files.check(moved, "b", None).issues)
    # Dropping before a payload child anchors to the preceding layout slot, never a child id.
    before_pa = move_block(draft, ctx, "crc", "pb1")
    assert before_pa is not None
    assert ids(effective_slots(before_pa.tree(), ctx)) == [
        "pre",
        "code",
        "word",
        "crc",
        "data",
        "tail",
    ]
    assert move_block(draft, ctx, "pre", "code") is None
    assert move_block(draft, ctx, "tail", None) is None
    assert move_block(draft, ctx, "tail", "tail") is None
    # At protocol scope reorder the base list directly.
    pctx = context_for(draft, Row(), "protocol")
    pm = move_block(draft, pctx, "crc", "tail")
    assert pm is not None
    base_ids = [b["id"] for b in pm.tree()["defaults"]["layout"]["blocks"]]
    assert base_ids == ["pre", "code", "word", "data", "crc", "tail"]


def test_insert_and_remove_blocks_and_dangling_reference_a13(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    added, new_id = insert_block(draft, ctx, "const", after_key="pre")
    assert new_id not in [b["id"] for b in draft.tree()["defaults"]["layout"]["blocks"]]
    assert any(b["id"] == new_id for b in effective_slots(added.tree(), ctx).slots)
    assert wire(added, "b") == wire(draft, "b")[:1] + b"\x00" + wire(draft, "b")[1:]

    # Insert after a payload child lands inside command payload.
    added_payload, child_id = insert_block(draft, ctx, "field", after_key="pb1")
    assert child_id in [b["id"] for b in added_payload.record(Row("commands", "b"))["payload"]]
    added_into, child2 = insert_block(draft, ctx, "raw", into_payload=True)
    assert child2 in [b["id"] for b in added_into.record(Row("commands", "b"))["payload"]]

    with pytest.raises(Invalid):
        insert_block(draft, ctx, "code", after_key="pre")
    with pytest.raises(Invalid):
        insert_block(draft, ctx, "payload", after_key="pre")
    with pytest.raises(Invalid):
        insert_block(draft, ctx, "const", after_key="missing", block_id="custom")
    custom, cid = insert_block(draft, ctx, "const", after_key="pre", block_id="custom")
    assert cid == "custom"
    with pytest.raises(Invalid):
        insert_block(custom, ctx, "const", after_key="pre", block_id="custom")

    # A13: remove a block referenced by a range. The edit succeeds, issues are shown, undo restores.
    ltree = raw_tree()
    ltree["defaults"]["layout"]["blocks"].append(
        {"id": "len", "kind": "length", "size": 1, "range": {"from": "word", "to": "word"}}
    )
    ld = Draft(ltree)
    before_check = files.check(ld, "b", None)
    assert all(i.level.name != "ERROR" for i in before_check.issues)
    removed = remove_block(ld, ctx, "word")
    from protobench.domain.formats.document import FormatError

    with pytest.raises(FormatError) as caught:
        files.check(removed, "b", None)
    assert caught.value.problem.code == "frame.error.range"
    assert removed.record(Row("commands", "b")) != ld.record(Row("commands", "b"))
    assert files.check(ld, "b", None).digest == before_check.digest

    removed_payload = remove_block(draft, ctx, "pb1")
    assert "pb1" not in [b["id"] for b in removed_payload.record(Row("commands", "b"))["payload"]]
    with pytest.raises(Invalid):
        remove_block(draft, context_for(draft, Row(), "protocol"), "pb1")


def test_byte_rules_scope_mask_update_and_removal(files: EditorFiles) -> None:
    draft = make_draft()
    bctx = cmd_ctx(draft, "b")
    actx = context_for(draft, Row("commands", "a"))
    b_rule = set_byte_rule(draft, bctx, 0, 0x5B, stage="wire")
    assert b_rule is not None
    assert files.check(b_rule, "b", None).frame.wire[0] == 0x5B
    assert files.check(b_rule, "a", None).frame.wire == wire(draft, "a")
    assert set_byte_rule(b_rule, bctx, 0, 0x5B, stage="wire") is None

    twice = set_byte_rule(b_rule, bctx, 0, 0x5A, stage="wire")
    assert twice is not None
    rules_b = twice.record(Row("commands", "b"))["overrides"]["rules"]
    assert len(rules_b) == 1 and rules_b[0]["value"] == "5A"

    masked = set_byte_rule(draft, bctx, 1, 0x0B, stage="logical", mask=0x0F)
    assert masked is not None
    assert files.check(masked, "b", None).frame.wire[1] == (0x11 & ~0x0F) | 0x0B
    with pytest.raises(Invalid):
        set_byte_rule(draft, bctx, 0, 300, stage="wire")
    with pytest.raises(Invalid):
        set_byte_rule(draft, bctx, 0, 1, stage="bad")

    pctx = context_for(draft, Row(), "protocol")
    prule = set_byte_rule(draft, pctx, 0, 0xAA)
    assert prule is not None
    assert prule.tree()["defaults"]["rules"][-1]["value"] == "AA"
    cleaned = remove_byte_rule(b_rule, bctx, rules_b[0]["id"])
    assert cleaned is not None
    assert remove_byte_rule(cleaned, bctx, "nonexistent") is None
    assert cleaned.record(Row("commands", "b"))["overrides"]["rules"] == []
    assert actx.scope == "command"


def test_detach_layout_and_variant_context(files: EditorFiles) -> None:
    tree = raw_tree()
    tree["variants"] = [
        {"id": "v1", "kinds": ["serial"], "overrides": {"settings": {"byte_order": "little"}}}
    ]
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"), variant="v1")
    assert ctx.variant == "v1"
    assert context_for(draft, Row("commands", "b"), variant="nope").variant is None
    assert detach_layout(draft, context_for(draft, Row(), "protocol")) is None
    detached = detach_layout(draft, ctx)
    assert detached is not None
    overrides = detached.record(Row("commands", "b"))["overrides"]
    assert overrides["detached_layout"]["blocks"] == list(effective_slots(draft.tree(), ctx).slots)
    assert overrides["layout"] == []
    assert detach_layout(detached, ctx) is None
    assert wire(detached, "b") == wire(draft, "b")
    edited = set_block_props(detached, ctx, "tail", {"bytes": "01"})
    assert edited is not None
    assert files.check(edited, "b", "v1").frame.wire.endswith(b"\x01")


def test_unique_id_rules_and_disabled_blocks() -> None:
    assert unique_id({"a", "a_2"}, "a") == "a_3"
    assert len(unique_id(set(), "x" * 80)) <= 64
    assert unique_id(set(), "bad id!") == "bad_id"
    tree = raw_tree()
    tree["defaults"]["layout"]["blocks"][0]["enabled"] = False
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"))
    items = visual_items(draft.tree(), ctx)
    pre = next(i for i in items if i.key == "pre")
    assert pre.block.get("enabled") is False


def test_variants_byte_order_in_context(files: EditorFiles) -> None:
    tree = raw_tree()
    tree["variants"] = [
        {"id": "le", "kinds": ["udp"], "overrides": {"settings": {"byte_order": "little"}}}
    ]
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"), variant="le")
    assert ctx.variant == "le"
    edited = hex_edit(draft, ctx, "word", "7856")
    assert edited is not None
    block = next(b for b in effective_slots(edited.tree(), ctx).slots if b["id"] == "word")
    assert block["value"] == 0x5678
    assert bytes.fromhex("78 56") in files.check(edited, "b", "le").frame.wire


@pytest.mark.parametrize(
    ("type_name", "text", "expected"),
    [
        ("u8", "0x2A", 42),
        ("u16", "513", 513),
        ("i16", "-12", -12),
        ("i32", "-0x10", -16),
        ("f32", "1.25", 1.25),
        ("f64", "-0.5", -0.5),
        ("bcd", "0012", 12),
        ("ascii", "Hi", "Hi"),
        ("text", "A B", "A B"),
        ("bytes", "5b 01", b"\x5b\x01"),
        ("hex_text", "AB", b"\xab"),
    ],
)
def test_parse_typed_value_valid(type_name: str, text: str, expected: object) -> None:
    from protobench.application.frame_blocks import parse_typed_value

    assert parse_typed_value(type_name, text) == expected


@pytest.mark.parametrize(
    ("type_name", "text"),
    [
        ("u8", "1.5"),
        ("u8", "²"),
        ("u8", "1,5"),
        ("u8", ""),
        ("f32", "nan"),
        ("f32", "1,5"),
        ("bcd", "-1"),
        ("bytes", "5"),
        ("unknown", "1"),
    ],
)
def test_parse_typed_value_invalid(type_name: str, text: str) -> None:
    from protobench.application.frame_blocks import parse_typed_value

    with pytest.raises(Invalid):
        parse_typed_value(type_name, text)


def test_address_hex_edit_clears_session_source(files: EditorFiles) -> None:
    tree = raw_tree()
    tree["defaults"]["layout"]["blocks"].append(
        {"id": "addr", "kind": "address", "type": "u8", "source": "session"}
    )
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "a"))
    updated = hex_edit(draft, ctx, "addr", "2F")
    assert updated is not None
    block = next(b for b in effective_slots(updated.tree(), ctx).slots if b["id"] == "addr")
    assert block.get("source") is None and block.get("value") == 47


def test_edge_refusals_and_noops(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    with pytest.raises(Invalid):
        set_block_props(draft, ctx, "word", {"unknown_prop": 1})
    with pytest.raises(Invalid):
        set_block_props(draft, ctx, "missing", {"value": 1})
    with pytest.raises(Invalid):
        move_block(draft, ctx, "missing", None)
    with pytest.raises(Invalid):
        move_block(draft, ctx, "pre", "missing")
    with pytest.raises(Invalid):
        remove_block(draft, ctx, "missing")
    with pytest.raises(Invalid):
        insert_block(draft, context_for(draft, Row(), "protocol"), "const", into_payload=True)
    with pytest.raises(Invalid):
        set_byte_rule(draft, ctx, True, 1)
    assert merge_blocks is not None
    with pytest.raises(Invalid):
        merge_blocks(draft, ctx, "pre", "crc")
    # Non-protocol scope insert and range setter paths.
    with pytest.raises(Invalid):
        to_raw_block(draft, ctx, "pre", b"ab")
    pctx = context_for(draft, Row(), "protocol")
    raw_typed = to_raw_block(draft, pctx, "word", b"\x12\x34")
    assert (
        raw_typed.tree()["defaults"]["layout"]["blocks"]
        is not draft.tree()["defaults"]["layout"]["blocks"]
    )
    rm_pre = remove_block(draft, pctx, "pre")
    assert all(b["id"] != "pre" for b in rm_pre.tree()["defaults"]["layout"]["blocks"])
    ins_p, _ = insert_block(draft, pctx, "length", after_key="code")
    assert any(b["kind"] == "length" for b in ins_p.tree()["defaults"]["layout"]["blocks"])


def test_reset_block_restores_patch_removed_block(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    removed = remove_block(draft, ctx, "pre")
    assert all(b["id"] != "pre" for b in effective_slots(removed.tree(), ctx).slots)
    restored = reset_block(removed, ctx, "pre")
    assert restored is not None
    assert "pre" in [b["id"] for b in effective_slots(restored.tree(), ctx).slots]
    assert reset_block(draft, ctx, "never_existed") is None


def test_byte_rule_index_can_dangle_after_shrink_as_domain_issue(files: EditorFiles) -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    ruled = set_byte_rule(draft, ctx, 8, 0x5B, stage="wire")
    assert ruled is not None
    shrunk = resize_block(ruled, ctx, "tail", 0)
    assert shrunk is not None
    from protobench.domain.formats.project import Projection
    from protobench.domain.frame.builder import build
    from protobench.domain.resolve.resolver import resolve

    known = _known_for_unit(shrunk.tree())
    proto = Projection().project(known)
    resolved = resolve(proto, "b")
    assert resolved.issues == ()
    frame = build(resolved, trace=True)
    assert any(i.code == "frame.error.size" for i in frame.issues)


def _known_for_unit(tree: dict[str, Any]) -> dict[str, Any]:
    from protobench.domain.formats.descriptors import CHOICES, RECORDS

    fields = {m.name for name in CHOICES["Block"][1].values() for m in RECORDS[name].fields}

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            pairs = (
                node.items()
                if "kind" not in node
                else ((k, v) for k, v in node.items() if k in fields)
            )
            return {k: clean(v) for k, v in pairs}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    result: dict[str, Any] = clean(tree)
    return result


def test_scope_and_layer_defensive_branches() -> None:
    tree = raw_tree()
    tree["groups"].append({"id": "g_empty", "name": "Empty"})
    tree["variants"] = [
        {
            "id": "v1",
            "overrides": {
                "layout": [{"id": "vo1", "op": "set", "block": "tail", "props": {"bytes": "EE"}}]
            },
        }
    ]
    draft = Draft(tree)
    empty_g = context_for(draft, Row("groups", "g_empty"), "group")
    assert empty_g.command_id == ""
    assert context_for(draft, Row("commands", "b"), "command", "nope").variant is None
    assert scope_row(context_for(draft, Row())) == Row()
    assert frame_blocks._overrides_for_scope(tree, context_for(draft, Row())) == {}

    vctx = context_for(draft, Row("commands", "b"), "command", "v1")
    full = effective_slots(tree, vctx)
    parent = effective_slots(tree, vctx, parent=True)
    assert "vo1" in [op["id"] for op in full.target_ops] or len(parent.slots) >= 1
    assert len(effective_slots(tree, vctx, parent=True).slots) >= 1

    gctx = context_for(draft, Row("groups", "g"), "group")
    assert frame_blocks._overrides_for_scope(tree, gctx)["layout"]
    assert detach_layout(draft, context_for(draft, Row())) is None

    ops = [
        {"id": "o1", "op": "insert", "block": "not-a-dict"},
        {"id": "o2", "op": "insert", "block": {"id": "bad id", "kind": "const"}},
        {"id": "o3", "op": "insert", "block": {"id": "pre", "kind": "const"}, "after": "code"},
        {
            "id": "o4",
            "op": "insert",
            "block": {"id": "fresh", "kind": "const", "bytes": "01"},
            "after": "no_anchor",
        },
        {
            "id": "o5",
            "op": "insert",
            "block": {"id": "self_anchor", "kind": "const"},
            "after": "self_anchor",
        },
        {"id": "o6", "op": "set", "block": "missing", "props": {"bytes": "00"}},
        {"id": "o7", "op": "set", "block": 42, "props": {"bytes": "00"}},
        {"id": "o8", "op": "set", "block": "tail", "props": {}},
        {"id": "o9", "op": "set", "block": "tail", "props": {"x-extra": None}},
        {"id": "o10", "op": "move", "block": "tail", "after": "tail"},
        {"id": "o11", "op": "move", "block": "tail", "after": "no_such_after"},
        {"id": "o12", "op": "move", "block": "absent_move", "after": "pre"},
    ]
    tree["commands"][1]["overrides"] = {"layout": ops}
    slots = effective_slots(tree, context_for(draft, Row("commands", "b"))).slots
    ids_list = [b["id"] for b in slots]
    assert "fresh" not in ids_list and "pre" in ids_list and "tail" in ids_list


def test_reason_guards_and_hex_and_new_block_edges() -> None:
    assert can_split({"kind": "code"}) == "blocks.reason.kind"
    assert can_split({"kind": "const", "bytes": 123}) == "blocks.reason.kind"
    assert can_split({"kind": "const", "bytes": "GG"}) == "blocks.reason.kind"
    assert can_split({"kind": "const", "bytes": "AA"}, "payload", "group") == "blocks.reason.scope"
    assert (
        can_merge({"kind": "const"}, {"kind": "const"}, "payload", "group") == "blocks.reason.scope"
    )
    assert can_merge({"kind": "const"}, None) == "blocks.reason.merge"
    assert can_merge({"kind": "const"}, {"kind": "const"}, adjacent=False) == "blocks.reason.merge"
    assert can_merge({"kind": "code"}, {"kind": "const"}) == "blocks.reason.merge"
    assert can_merge({"kind": "field"}, {"kind": "const"}) == "blocks.reason.typed"
    assert (
        can_merge(
            {"kind": "const", "bytes": "AA", "enabled": False}, {"kind": "const", "bytes": "BB"}
        )
        == "blocks.reason.merge"
    )
    assert (
        can_merge(
            {"kind": "const", "bytes": "AA", "representation": "hex_upper"},
            {"kind": "const", "bytes": "BB"},
        )
        == "blocks.reason.merge"
    )
    assert (
        can_merge({"kind": "const", "bytes": "GG"}, {"kind": "const", "bytes": "BB"})
        == "blocks.reason.merge"
    )
    assert can_resize({"kind": "const"}, "payload", "group") == "blocks.reason.scope"
    assert can_resize({"kind": "code"}) == "blocks.reason.resize"

    with pytest.raises(Invalid):
        parse_hex(cast("str", 123))
    with pytest.raises(Invalid):
        new_block("unknown_kind", "x1")
    with pytest.raises(Invalid):
        new_block("const", "bad id")
    assert new_block("checksum", "c1", ("a", "b"))["algorithm"] == "SUM8"
    assert new_block("bits", "b1")["fields"][0]["id"] == "b0"

    assert parse_typed_value("i8", "-0x10") == -16
    assert parse_typed_value("f32", "1.5e-2") == 0.015
    assert parse_typed_value("f32", "1.") == 1.0
    assert parse_typed_value("f32", ".5") == 0.5
    for bad_type, bad_text in (("f32", "1e999"), ("bcd", "1a"), ("mystery", "1"), ("u8", "0xZZ")):
        with pytest.raises(Invalid):
            parse_typed_value(bad_type, bad_text)


def test_ops_extra_defensive_and_noop_paths() -> None:
    draft = make_draft()
    ctx = cmd_ctx(draft)
    pctx = context_for(draft, Row(), "protocol")
    gctx = context_for(draft, Row("groups", "g"), "group")

    with pytest.raises(Invalid):
        insert_block(
            draft,
            ctx,
            "length",
            tree_block={
                "id": "tb_bad",
                "kind": "length",
                "size": {"bad_kw": 1},
                "range": {"from": "pre", "to": "code"},
            },
        )
    with pytest.raises(Invalid):
        insert_block(draft, ctx, "weird", block_id="wb1")
    with pytest.raises(Invalid):
        insert_block(draft, ctx, "const", tree_block={"id": "wb2", "kind": "weird"})
    with pytest.raises(Invalid):
        insert_block(draft, ctx, "code", block_id="second_code")
    d_code, bid_code = insert_block(
        draft,
        pctx,
        "const",
        after_key=None,
        tree_block={"kind": "const", "bytes": "FF", "id": "from_tree"},
    )
    assert bid_code == "from_tree" and "from_tree" in ids(effective_slots(d_code.tree(), pctx))

    with pytest.raises(Invalid):
        insert_block(draft, gctx, "const", into_payload=True)
    with pytest.raises(Invalid):
        insert_block(draft, gctx, "const", after_key="pb1")
    with pytest.raises(Invalid):
        insert_block(draft, ctx, "const", after_key="no_slot_here")

    with pytest.raises(Invalid):
        hex_edit(draft, ctx, "data", "AA")
    with pytest.raises(Invalid):
        hex_edit(draft, ctx, "missing", "AA")
    pair_draft = insert_block(
        draft,
        pctx,
        "const",
        after_key="pre",
        block_id="pair",
        tree_block={"id": "pair", "kind": "const", "bytes": "AA BB"},
    )[0]
    with pytest.raises(Invalid):
        split_block(pair_draft, pctx, "pair", 1, new_id="tail")
    with pytest.raises(Invalid):
        split_block(pair_draft, pctx, "pair", 1, new_id="bad id")
    with pytest.raises(Invalid):
        merge_blocks(draft, ctx, "pre", "no_right")

    # Direct _save_items guard for non-protocol layout container.
    with pytest.raises(Invalid):
        frame_blocks._save_items(draft, gctx, "layout", [])
    _blk, c_cont, c_items, _ci = frame_blocks._locate(draft.record(Row()), ctx, "pre")
    assert c_cont == "layout" and c_items

    assert set_block_props(draft, pctx, "word", {"param": "speed"}) is not None
    assert set_block_props(draft, pctx, "word", {"expr": "1 + 2"}) is not None
    assert set_block_props(draft, ctx, "word", {"value": 99}) is not None

    assert move_block(draft, ctx, "pre", "pre") is None
    assert move_block(draft, ctx, "pb1", "pb2") is None
    assert move_block(draft, pctx, "tail", None) is None
    assert move_block(draft, ctx, "pb1", None) is not None

    with pytest.raises(Invalid):
        set_byte_rule(draft, ctx, 99999, 1)
    with pytest.raises(Invalid):
        set_byte_rule(draft, ctx, 0, 256)
    with pytest.raises(Invalid):
        set_byte_rule(draft, ctx, 0, 1, mask=-1)
    with pytest.raises(Invalid):
        set_byte_rule(draft, ctx, 0, 1, stage="bad_stage")
    r1 = set_byte_rule(draft, pctx, 3, 0xAA, stage="wire", mask=0x0F)
    assert r1 is not None
    assert set_byte_rule(r1, pctx, 3, 0xAA, stage="wire", mask=0x0F) is None
    r2 = set_byte_rule(r1, pctx, 3, 0xAA, stage="wire", mask=255)
    assert r2 is not None and "mask" not in r2.tree()["defaults"]["rules"][-1]
    assert remove_byte_rule(draft, pctx, "absent_rule") is None

    # Length resize validation and generic kind refusal.
    l_draft = insert_block(draft, pctx, "length", after_key="code", block_id="len1")[0]
    with pytest.raises(Invalid):
        resize_block(l_draft, pctx, "len1", 3)
    with pytest.raises(Invalid):
        resize_block(l_draft, pctx, "code", 2)
    pblk_d = draft.change(
        Row("commands", "b"), "payload", [{"id": "pc", "kind": "const", "bytes": "AA"}]
    )
    assert resize_block(pblk_d, context_for(pblk_d, Row("commands", "b")), "pc", 2) is not None


def test_field_size_expr_and_hex_upper_to_raw_and_reset_ops() -> None:
    tree = raw_tree()
    tree["defaults"]["layout"]["blocks"].append(
        {
            "id": "blob",
            "kind": "field",
            "type": "bytes",
            "size": {"expr": "4"},
            "value": "00 00 00 00",
        }
    )
    tree["defaults"]["layout"]["blocks"].append(
        {"id": "badsize", "kind": "field", "type": "bytes", "size": {"expr": "1.5"}, "value": "00"}
    )
    draft = Draft(tree)
    pctx = context_for(draft, Row(), "protocol")
    edited = hex_edit(draft, pctx, "blob", "01 02 03 04")
    assert edited is not None
    bad_hex_edit = edited
    with pytest.raises(Invalid):
        hex_edit(bad_hex_edit, pctx, "badsize", "00 00 00 00")

    # hex_upper payload slot conversion and disabled provenance in to_raw_block.
    tree2 = raw_tree()
    for b in tree2["defaults"]["layout"]["blocks"]:
        if b["id"] == "data":
            b["representation"] = "hex_upper"
        if b["id"] == "word":
            b["enabled"] = False
    draft2 = Draft(tree2)
    bctx2 = context_for(draft2, Row("commands", "b"), "command")
    raw_draft = to_raw_block(draft2, bctx2, "word", b"12")
    raw_block = next(b for b in effective_slots(raw_draft.tree(), bctx2).slots if b["id"] == "word")
    assert raw_block["kind"] == "raw" and raw_block["enabled"] is False

    # reset_block refuses pure inserts without an inherited counterpart.
    c_ctx = cmd_ctx(draft)
    ins_draft, _ = insert_block(draft, c_ctx, "const", after_key="pre", block_id="cmd_tmp")
    assert reset_block(ins_draft, c_ctx, "cmd_tmp") is None
    assert frame_blocks.can_reset_block(ins_draft.tree(), c_ctx, "cmd_tmp") is False


def _two_const_tree() -> dict[str, Any]:
    tree = raw_tree()
    blocks = tree["defaults"]["layout"]["blocks"]
    idx = next(i for i, b in enumerate(blocks) if b["id"] == "data")
    blocks[idx:idx] = [
        {"id": "c1", "kind": "const", "bytes": "AA"},
        {"id": "c2", "kind": "const", "bytes": "BB"},
    ]
    return tree


def _range_len_tree() -> dict[str, Any]:
    tree = raw_tree()
    by_id = {b["id"]: b for b in tree["defaults"]["layout"]["blocks"]}
    by_id["crc"]["range"] = {"from": "code", "to": "word"}
    length = {
        "id": "len",
        "kind": "length",
        "size": 1,
        "range": {"from": "code", "to": "word"},
    }
    tree["defaults"]["layout"]["blocks"] = [
        by_id["pre"],
        length,
        by_id["code"],
        by_id["word"],
        by_id["crc"],
        by_id["data"],
        by_id["tail"],
    ]
    return tree


def test_rev1_reset_split_merge_and_pure_insert(files: EditorFiles) -> None:
    from protobench.infrastructure.formats import Codec

    codec = Codec(lazy.load)
    draft = Draft(raw_tree())
    ctx = context_for(draft, Row("commands", "b"), "command")
    inherited_wire = wire(draft, "b")
    inherited_slots = effective_slots(draft.tree(), ctx).slots

    raw_word = to_raw_block(draft, ctx, "word", b"\x12\x34")
    split = split_block(raw_word, ctx, "word", 1)
    right_id = next(
        b["id"]
        for b in effective_slots(split.tree(), ctx).slots
        if b["id"] not in ("pre", "code", "crc", "word", "data", "tail")
    )
    for target in ("word", right_id):
        reset = reset_block(split, ctx, target)
        assert reset is not None
        assert effective_slots(reset.tree(), ctx).slots == inherited_slots
        assert wire(reset, "b") == inherited_wire
        assert codec.validate(reset.tree()).digest

    ins_draft, _ = insert_block(draft, ctx, "const", after_key="pre", block_id="newblk")
    assert reset_block(ins_draft, ctx, "newblk") is None
    assert "newblk" in [b["id"] for b in effective_slots(ins_draft.tree(), ctx).slots]

    c_draft = Draft(_two_const_tree())
    c_wire = wire(c_draft, "b")
    c_slots = effective_slots(c_draft.tree(), ctx).slots
    merged = merge_blocks(c_draft, ctx, "c1", "c2")
    assert "c2" not in [b["id"] for b in effective_slots(merged.tree(), ctx).slots]
    for target in ("c1", "c2"):
        reset = reset_block(merged, ctx, target)
        assert reset is not None
        assert effective_slots(reset.tree(), ctx).slots == c_slots
        assert wire(reset, "b") == c_wire

    d_pi1, _ = insert_block(
        draft,
        ctx,
        "const",
        after_key="pre",
        block_id="tmpc",
        tree_block={"id": "tmpc", "kind": "const", "bytes": "AA BB"},
    )
    d_pi2, _ = insert_block(
        d_pi1,
        ctx,
        "const",
        after_key="tmpc",
        block_id="tmpd",
        tree_block={"id": "tmpd", "kind": "const", "bytes": "CC"},
    )
    pi_merged = merge_blocks(d_pi2, ctx, "tmpc", "tmpd")
    for pi_key in ("tmpc", "tmpd"):
        pi_reset = reset_block(pi_merged, ctx, pi_key)
        assert pi_reset is not None
        pi_ids = [b["id"] for b in effective_slots(pi_reset.tree(), ctx).slots]
        assert pi_ids == ["pre", "tmpc", "tmpd", "code", "crc", "word", "data", "tail"], pi_ids
        assert wire(pi_reset, "b") == wire(d_pi2, "b")

    for fmt in ("json", "yaml", "ini"):
        doc = codec.validate(merged.tree())
        encoded = codec.encode(doc, fmt)
        assert codec.decode(encoded, fmt).digest == doc.digest
    reset = reset_block(merged, ctx, "c1")
    assert reset is not None
    for fmt in ("json", "yaml", "ini"):
        doc = codec.validate(reset.tree())
        assert codec.decode(codec.encode(doc, fmt), fmt).digest == doc.digest


def test_rev1_reset_moved_and_param_edited_block(files: EditorFiles) -> None:
    tree = raw_tree()
    cmd = next(c for c in tree["commands"] if c["id"] == "b")
    cmd["params"] = [{"id": "p1", "type": "u16", "default": 4660}]
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"), "command")
    base_word = next(b for b in effective_slots(draft.tree(), ctx).slots if b["id"] == "word")
    base_wire = wire(draft, "b")

    cur: Draft = set_block_props(draft, ctx, "word", {"param": "p1"}) or draft
    cur = move_block(cur, ctx, "word", "pre") or cur
    cur = set_block_props(cur, ctx, "word", {"byte_order": "little"}) or cur
    moved_word = next(b for b in effective_slots(cur.tree(), ctx).slots if b["id"] == "word")
    assert moved_word != base_word
    reset = reset_block(cur, ctx, "word")
    assert reset is not None
    assert effective_slots(reset.tree(), ctx).slots == effective_slots(draft.tree(), ctx).slots
    assert wire(reset, "b") == base_wire


def test_rev1_split_merge_range_endpoints_and_serialization(files: EditorFiles) -> None:
    from protobench.infrastructure.formats import Codec

    from protobench.domain.validation import Level

    codec = Codec(lazy.load)
    draft = Draft(_range_len_tree())
    ctx = context_for(draft, Row("commands", "b"), "command")
    before = files.check(draft, "b", None)
    assert before.frame.issues == ()
    assert not [i for i in before.issues if i.level == Level.ERROR]

    raw_word = to_raw_block(draft, ctx, "word", b"\x12\x34")
    split = split_block(raw_word, ctx, "word", 1)
    eff = effective_slots(split.tree(), ctx)
    right_id = next(
        b["id"]
        for b in eff.slots
        if b["id"] not in {x["id"] for x in draft.record(Row())["defaults"]["layout"]["blocks"]}
    )
    for rng_owner in ("len", "crc"):
        rng = next(b for b in eff.slots if b["id"] == rng_owner)["range"]
        assert rng == {"from": "code", "to": right_id}
    after_split = files.check(split, "b", None)
    assert after_split.frame.issues == ()
    assert not [i for i in after_split.issues if i.level == Level.ERROR]
    assert after_split.frame.wire == before.frame.wire

    for reset_target in ("word", right_id):
        reset_sp = reset_block(split, ctx, reset_target)
        assert reset_sp is not None
        assert (
            effective_slots(reset_sp.tree(), ctx).slots == effective_slots(draft.tree(), ctx).slots
        )
        assert wire(reset_sp, "b") == wire(draft, "b")

    merged = merge_blocks(split, ctx, "word", right_id)
    eff_m = effective_slots(merged.tree(), ctx)
    for rng_owner in ("len", "crc"):
        assert next(b for b in eff_m.slots if b["id"] == rng_owner)["range"]["to"] == "word"
    after_merge = files.check(merged, "b", None)
    assert after_merge.frame.issues == ()
    assert after_merge.frame.wire == before.frame.wire

    c_tree = _two_const_tree()
    c_blocks = c_tree["defaults"]["layout"]["blocks"]
    c_blocks.insert(
        0,
        {"id": "clen", "kind": "length", "size": 1, "range": {"from": "c2", "to": "tail"}},
    )
    c_tree["defaults"]["layout"]["blocks"].insert(
        2,
        {
            "id": "ccrc",
            "kind": "checksum",
            "algorithm": "SUM8",
            "range": {"from": "c2", "to": "c2"},
        },
    )
    cd = Draft(c_tree)
    cm = merge_blocks(cd, ctx, "c1", "c2")
    ids = [b["id"] for b in effective_slots(cm.tree(), ctx).slots]
    for b in effective_slots(cm.tree(), ctx).slots:
        if isinstance(b.get("range"), dict):
            assert b["range"]["from"] in ids and b["range"]["to"] in ids
            assert "c2" not in (b["range"]["from"], b["range"]["to"])
    checked_cm = files.check(cm, "b", None)
    assert checked_cm.resolved is not None and checked_cm.resolved.issues == ()

    for base in (split, cm):
        for fmt in ("json", "yaml", "ini"):
            doc = codec.validate(base.tree())
            assert codec.decode(codec.encode(doc, fmt), fmt).digest == doc.digest

    resized = resize_block(split, ctx, right_id, 3, fill=0x55)
    assert resized is not None
    rng = next(b for b in effective_slots(resized.tree(), ctx).slots if b["id"] == "len")["range"]
    assert rng == {"from": "code", "to": right_id}
    assert files.check(resized, "b", None).frame.issues == ()


def test_rev1_set_block_props_validates_range_and_props() -> None:
    draft = Draft(_range_len_tree())
    ctx = context_for(draft, Row("commands", "b"), "command")
    original = draft.tree()
    for rng in (
        {"from": "tail", "to": "code"},
        {"from": "missing", "to": "code"},
        {"from": "code", "to": "missing"},
    ):
        with pytest.raises(Invalid) as err:
            set_block_props(draft, ctx, "len", {"range": rng})
        assert err.value.problem.code == "frame.error.range"
        assert draft.tree() == original
    with pytest.raises(Invalid):
        set_block_props(draft, ctx, "pre", {"unknown_prop": 1})
    assert draft.tree() == original
    same = set_block_props(draft, ctx, "len", {"range": {"from": "code", "to": "code"}})
    assert same is not None


def test_rev1_set_block_props_coalesces_repeated_edits(files: EditorFiles) -> None:
    tree = raw_tree()
    cmd = next(c for c in tree["commands"] if c["id"] == "b")
    cmd["params"] = [{"id": "p1", "type": "u16", "default": 9}]
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"), "command")

    cur = draft
    for i in range(50):
        props = {"param": "p1"} if i % 2 == 0 else {"value": 1000 + i}
        cur = set_block_props(cur, ctx, "word", props) or cur
    ops = cur.record(scope_row(ctx))["overrides"]["layout"]
    word_ops = [
        op
        for op in ops
        if op.get("block") == "word"
        or (isinstance(op.get("block"), dict) and op["block"].get("id") == "word")
    ]
    assert len(word_ops) <= 2, word_ops
    final_word = next(b for b in effective_slots(cur.tree(), ctx).slots if b["id"] == "word")
    assert final_word["value"] == 1049 and "param" not in final_word
    checked = files.check(cur, "b", None)
    assert checked.resolved is not None and checked.resolved.issues == ()
    assert checked.frame.issues == ()

    hex_cur = draft
    for i in range(50):
        hex_cur = hex_edit(hex_cur, ctx, "pre", f"{i:02X}") or hex_cur
    hex_ops = hex_cur.record(scope_row(ctx))["overrides"]["layout"]
    pre_ops = [op for op in hex_ops if op.get("block") == "pre"]
    assert len(pre_ops) == 1, pre_ops
    assert hex_ops[-1]["props"] == {"bytes": f"{49:02X}"}

    from protobench.infrastructure.formats import Codec

    codec = Codec(lazy.load)
    for result in (cur, hex_cur):
        doc = codec.validate(result.tree())
        for fmt in ("json", "yaml", "ini"):
            assert codec.decode(codec.encode(doc, fmt), fmt).digest == doc.digest


def test_rev1_logical_block_bytes_for_hex_and_to_raw(files: EditorFiles) -> None:
    tree = raw_tree()
    tree["defaults"]["layout"]["blocks"][0]["bytes"] = "7E"
    tree["defaults"]["escaping"] = {"enabled": True, "preset": "hdlc"}
    tree["defaults"]["rules"] = [
        {"id": "ins1", "op": "insert", "stage": "wire", "index": 3, "bytes": "99"}
    ]
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"), "command")
    before = files.check(draft, "b", None)

    word_logical = frame_blocks.logical_block_bytes(draft.tree(), ctx, "word")
    assert word_logical == b"\x12\x34"
    raw_d = to_raw_block(draft, ctx, "word", word_logical)
    after_raw = files.check(raw_d, "b", None)
    assert after_raw.frame.wire == before.frame.wire

    pre_logical = frame_blocks.logical_block_bytes(draft.tree(), ctx, "pre")
    assert pre_logical == b"\x7e"
    same = hex_edit(draft, ctx, "pre", pre_logical.hex(" ").upper())
    assert same is None
    assert files.check(same or draft, "b", None).frame.wire == before.frame.wire


def _new1_tree() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "p", "name": "P", "byte_order": "big"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02"},
                    {"id": "code", "kind": "code"},
                    {"id": "word", "kind": "field", "type": "u16", "expr": "18"},
                    {"id": "tail", "kind": "const", "bytes": "03 04"},
                ]
            }
        },
        "commands": [{"id": "b", "name": "B", "code": "11", "payload": []}],
    }


@pytest.mark.parametrize(
    ("proto_le", "extra", "expr", "expected_hex", "escaping", "rules"),
    [
        (False, {}, "18", "00 12", False, []),
        (False, {"type": "u32"}, "65538", "00 01 00 02", False, []),
        (False, {"byte_order": "little"}, "4660", "34 12", False, []),
        (True, {}, "4660", "34 12", False, []),
        (
            False,
            {},
            "32274",
            "7e 12",
            True,
            [
                {"id": "wi", "op": "insert", "stage": "wire", "index": 0, "bytes": "99"},
                {"id": "ws", "op": "set", "stage": "wire", "index": 2, "value": "EE"},
            ],
        ),
        (
            False,
            {},
            "32274",
            "7e 12",
            True,
            [{"id": "li", "op": "insert", "stage": "logical", "index": 0, "bytes": "55"}],
        ),
    ],
)
def test_new1_expr_logical_bytes_and_to_raw_preserve_wire(
    files: EditorFiles,
    proto_le: bool,
    extra: dict[str, Any],
    expr: str,
    expected_hex: str,
    escaping: bool,
    rules: list[dict[str, Any]],
) -> None:
    from protobench.infrastructure.formats import Codec

    tree = _new1_tree()
    word = next(b for b in tree["defaults"]["layout"]["blocks"] if b["id"] == "word")
    word.update(extra)
    word["expr"] = expr
    if proto_le:
        tree["protocol"]["byte_order"] = "little"
    if escaping:
        tree["defaults"]["escaping"] = {"enabled": True, "preset": "hdlc"}
    if rules:
        tree["defaults"]["rules"] = rules

    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"), "command")
    checked = files.check(draft, "b", None)
    assert checked.frame.issues == () and checked.frame.wire
    expected = bytes.fromhex(expected_hex)

    from protobench.presentation.viewmodels.frame_blocks import build_canvas_view

    view = build_canvas_view(draft.tree(), ctx, checked, 3)
    cell = next(c for c in view.cells if c.id == "word")
    assert cell.logical == expected, (cell.logical.hex(" "), expected_hex)
    assert cell.logical != b"\x00\x00"

    with pytest.raises(Invalid):
        frame_blocks.logical_block_bytes(draft.tree(), ctx, "word")

    assert frame_blocks.can_to_raw(draft.tree(), ctx, "word", checked) == ""
    data = frame_blocks.logical_block_bytes(draft.tree(), ctx, "word", checked)
    assert data == expected
    raw_d = to_raw_block(draft, ctx, "word", data)
    after = files.check(raw_d, "b", None)
    assert after.frame.wire == checked.frame.wire
    assert after.frame.issues == ()
    assert not [i for i in after.issues if i.level.name == "ERROR"]

    codec = Codec(lazy.load)
    doc = codec.validate(raw_d.tree())
    for fmt in ("json", "yaml", "ini"):
        assert codec.decode(codec.encode(doc, fmt), fmt).digest == doc.digest


def test_new1_to_raw_field_kind_domain_audit(files: EditorFiles) -> None:
    tree = _new1_tree()
    tree["commands"][0]["params"] = [{"id": "p", "type": "u16", "default": 4660}]
    tree["defaults"]["layout"]["blocks"].extend(
        [
            {"id": "pw", "kind": "field", "type": "u16", "param": "p"},
            {"id": "addrv", "kind": "address", "type": "u8", "value": 42},
        ]
    )
    draft = Draft(tree)
    ctx = context_for(draft, Row("commands", "b"), "command")
    checked = files.check(draft, "b", None)
    assert checked.frame.issues == () and checked.frame.wire
    from protobench.presentation.viewmodels.frame_blocks import build_canvas_view

    view = build_canvas_view(draft.tree(), ctx, checked, 3)
    cells = {c.id: c for c in view.cells}
    assert cells["pw"].logical == b"\x12\x34"
    for key in ("pw", "addrv"):
        assert frame_blocks.can_to_raw(draft.tree(), ctx, key, checked) == ""
        raw_d = to_raw_block(
            draft, ctx, key, frame_blocks.logical_block_bytes(draft.tree(), ctx, key, checked)
        )
        assert files.check(raw_d, "b", None).frame.wire == checked.frame.wire

    tree_sess = _new1_tree()
    tree_sess["defaults"]["layout"]["blocks"].append(
        {"id": "sa", "kind": "address", "type": "u8", "source": "session"}
    )
    tree_sess["defaults"]["layout"]["blocks"].append(
        {
            "id": "bts",
            "kind": "bits",
            "size": 1,
            "fields": [{"id": "bf", "offset": 0, "width": 4, "value": 5}],
        }
    )
    tree_sess["defaults"]["layout"]["blocks"].insert(
        1, {"id": "len", "kind": "length", "size": 1, "range": {"from": "pre", "to": "pre"}}
    )
    ds = Draft(tree_sess)
    ctxs = context_for(ds, Row("commands", "b"), "command")
    cs = files.check(ds, "b", None)
    for key in ("sa", "bts", "len", "pre", "code"):
        reason = frame_blocks.can_to_raw(ds.record(Row()), ctxs, key, cs)
        assert reason, key
    with pytest.raises(Invalid):
        frame_blocks.logical_block_bytes(ds.record(Row()), ctxs, "sa", cs)
    for key in ("bts", "len", "pre", "code"):
        with pytest.raises(Invalid):
            to_raw_block(ds, ctxs, key, b"\x01")

    tree_both = _new1_tree()
    both_word = next(b for b in tree_both["defaults"]["layout"]["blocks"] if b["id"] == "word")
    both_word["value"] = 18
    from protobench.domain.formats.document import FormatError

    db = Draft(tree_both)
    ctxb = context_for(db, Row("commands", "b"), "command")
    with pytest.raises(FormatError):
        files.check(db, "b", None)
    with pytest.raises(Invalid):
        frame_blocks.logical_block_bytes(db.record(Row()), ctxb, "word", None)
    assert frame_blocks.can_to_raw(db.record(Row()), ctxb, "word", None) != ""
