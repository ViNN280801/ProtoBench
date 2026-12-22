"""Model operations used by the block editor."""

from dataclasses import replace

import pytest

from protobench.domain.model.layout import (
    Const,
    Field,
    Insert,
    Length,
    Move,
    Payload,
    Raw,
    Remove,
    Set,
    Size,
    SpanRange,
)
from protobench.domain.model.protocol import (
    Command,
    Escaping,
    Group,
    Overrides,
    Parameter,
    Protocol,
    Settings,
)
from protobench.domain.model.types import Invalid
from protobench.domain.resolve.edit import Draft

BASE = Draft(
    Protocol(
        (
            Const("body", b"abc"),
            Field("field", "u8", 4),
            Length("len", SpanRange("body", "field"), 1),
            Field("sum", "u8", expr='blk.body[0] if "blk.body" == "blk.body" else 0'),
        ),
        (Command("c", group="g"),),
        groups=(Group("g"),),
    ),
    "c",
)


def test_patch_each_scope_without_mutating_the_base() -> None:
    for scope in ("protocol", "group", "command", "send"):
        draft = replace(BASE, scope=scope)
        split = draft.split("body", 1, "right")
        assert split.frame().wire == b"abc\x04\x04a"
        assert split.merge("body", "right").frame().wire == draft.frame().wire
        resized = split.resize("right", 3, fill=33)
        assert resized.frame().wire == b"abc!\x04\x05a"
        assert resized.hex_edit("field", b"\x08").frame().wire == b"abc!\x08\x05a"
        if scope != "protocol":
            assert resized.protocol.blocks == BASE.protocol.blocks
            assert resized.reset("right", "data").frame().wire == split.frame().wire
    assert BASE.frame().wire == b"abc\x04\x04a"


def test_typed_fields_require_conversion_and_detachment_is_explicit() -> None:
    with pytest.raises(Invalid):
        BASE.resize("field", 2)
    with pytest.raises(Invalid):
        BASE.split("body", 0, "end")
    with pytest.raises(Invalid):
        BASE.hex_edit("field", b"\x01\x02")
    detached = BASE.detach().to_raw("field", b"\x04").resize("field", 2)
    assert isinstance(detached.layout()[1], Raw)
    assert detached.frame().wire == b"abc\x04\x00\x05a"
    assert detached.protocol.commands[0].overrides.detached_layout == BASE.protocol.blocks


def test_atomic_rename_rewrites_patches_spans_and_only_expression_names() -> None:
    draft = BASE.edit(Set("op", "body", (("data", b"xyz"),)))
    updated = draft.rename("body", "sample")
    assert updated.frame().wire == b"xyz\x04\x04x"
    last = updated.layout()[-1]
    assert isinstance(last, Field)
    assert last.expr == 'blk.sample[0] if "blk.body" == "blk.body" else 0'
    with pytest.raises(Invalid):
        draft.rename("body", "field")
    assert draft.edit(Remove("drop", "body")).frame().issues
    assert draft.frame().wire == updated.frame().wire


def test_cannot_change_unknown_scope_or_merge_non_neighbors() -> None:
    with pytest.raises(Invalid):
        replace(BASE, scope="invalid").edit(Remove("drop", "body"))
    with pytest.raises(Invalid):
        BASE.merge("body", "field")
    with pytest.raises(Invalid):
        replace(BASE, send=Overrides(layout=(Remove("bad", "other"),)), scope="send").layout()


def test_hex_edit_uses_selected_scope_only() -> None:
    from protobench.domain.devices import ChannelKind
    from protobench.domain.model.protocol import Variant

    base = Draft(
        Protocol(
            (Field("x", "u16", 1),),
            (Command("c", overrides=Overrides(settings=Settings(byte_order="little"))),),
            variants=(Variant("tcp", (ChannelKind.TCP_CLIENT,)),),
        ),
        "c",
        scope="variant",
        channel=ChannelKind.TCP_CLIENT,
    )
    updated = base.hex_edit("x", b"\x01\x02")
    assert updated.layout() == (Field("x", "u16", 258),)
    assert updated.frame().wire == b"\x02\x01"
    with pytest.raises(Invalid):
        base.rename("missing", "new")


@pytest.mark.parametrize("name", ["source", "first"])
def test_rename_preserves_detached_command_and_its_local_references(name: str) -> None:
    span = SpanRange(name, name)
    detached = Command(
        "other",
        payload=(Field("echo", "u8", expr=f"blk.{name}[0]"),),
        overrides=Overrides(
            settings=Settings(escaping=Escaping(True, "hdlc", span)),
            detached_layout=(Const(name, b"z"), Length("n", span, 1), Payload("slot")),
            layout=(Set("change", name, (("data", b"Z"),)), Move("end", "slot", name)),
        ),
    )
    draft = Draft(Protocol((Const("source", b"a"),), (Command("c"), detached)), "c")

    result = draft.rename("source", "first")

    assert result.layout() == (Const("first", b"a"),)
    assert result.protocol.commands[1] == detached
    assert replace(result, command_id="other").frame().wire == b"ZZ\x01"


def test_rename_tracks_reinserted_block_and_only_its_dependants() -> None:
    patch = Overrides(
        layout=(
            Remove("drop", "source"),
            Insert("add", Const("source", b"z")),
            Insert("echo", Field("copy", "u8", expr="blk.source[0]"), "source"),
            Set("edit", "source", (("data", b"Z"),)),
        ),
        settings=Settings(escaping=Escaping(True, "hdlc", SpanRange("source", "source"))),
    )
    draft = Draft(
        Protocol(
            (Const("source", b"a"), Payload("slot")),
            (
                Command(
                    "c", overrides=patch, payload=(Length("n", SpanRange("source", "source"), 1),)
                ),
                Command("other", overrides=patch),
            ),
        ),
        "c",
    )

    updated = draft.rename("source", "first")

    assert updated.protocol.blocks == draft.protocol.blocks
    assert updated.protocol.commands[1] == draft.protocol.commands[1]
    assert updated.protocol.commands[0].overrides.layout[:2] == (
        Remove("drop", "source"),
        Insert("add", Const("first", b"z")),
    )
    assert updated.frame().wire == b"ZZ\x01"


def test_rename_shared_block_leaves_independent_payload_id_alone() -> None:
    other = Command(
        "other",
        payload=(Const("source", b"z"),),
        overrides=Overrides(layout=(Remove("drop", "source"),)),
    )
    draft = Draft(Protocol((Const("source", b"a"), Payload("slot")), (Command("c"), other)), "c")

    updated = draft.rename("source", "first")

    assert updated.protocol.commands[1].payload == other.payload
    assert updated.protocol.commands[1].overrides.layout == (Remove("drop", "first"),)
    assert replace(updated, command_id="other").frame().wire == b"z"


def test_hex_edit_resolves_size_and_preserves_its_expression() -> None:
    size = Size("n")
    draft = Draft(
        Protocol(
            (Field("f", "bytes", value=b"A", size=size),),
            (Command("c", params=(Parameter("n", "u8", 1),)),),
        ),
        "c",
    )

    result = draft.hex_edit("f", b"B")

    assert result.layout() == (Field("f", "bytes", value=b"B", size=size),)
    assert result.frame().wire == b"B"
    with pytest.raises(Invalid):
        draft.hex_edit("f", b"BC")


def test_hex_edit_uses_preview_bindings_without_counter_advancement() -> None:
    from protobench.domain.expr import StepCounter
    from protobench.domain.frame.builder import Context

    size = Size("n + counter()")
    draft = Draft(
        Protocol(
            (Field("f", "bytes", value=b"AA", size=size),),
            (Command("c", params=(Parameter("n", "u8"),)),),
        ),
        "c",
    )
    counter = StepCounter(1)

    result = draft.hex_edit("f", b"BC", values={"n": 1}, ctx=Context(counter=counter))

    assert result.layout() == (Field("f", "bytes", value=b"BC", size=size),)
    assert counter.peek() == 1


def test_rename_rejects_ambiguous_shared_reference_across_variants() -> None:
    from protobench.domain.devices import ChannelKind
    from protobench.domain.model.protocol import Variant

    patch = Overrides(layout=(Set("change", "source", (("data", b"x"),)),))
    protocol = Protocol(
        (Const("source", b"a"),),
        (Command("c", overrides=patch),),
        variants=(
            Variant("hid", (ChannelKind.HID,)),
            Variant(
                "serial", (ChannelKind.SERIAL,), Overrides(detached_layout=(Const("source", b"s"),))
            ),
        ),
    )
    draft = Draft(protocol, "c", channel=ChannelKind.HID)

    with pytest.raises(Invalid):
        draft.rename("source", "first")

    assert draft.frame().wire == b"x"


def test_rename_keeps_inherited_escape_range_valid_after_detach() -> None:
    span = SpanRange("source", "source")
    protocol = Protocol(
        (Const("source", b"}"),),
        (
            Command("c"),
            Command("other", overrides=Overrides(detached_layout=(Const("source", b"}"),))),
        ),
        settings=Settings(escaping=Escaping(True, "hdlc", span)),
    )
    result = Draft(protocol, "c").rename("source", "first")

    assert result.frame().wire == b"}]"
    assert result.protocol.commands[1].overrides.settings.escaping.range == span
    assert replace(result, command_id="other").frame().wire == b"}]"


def test_rename_rejects_effective_send_payload_collision() -> None:
    protocol = Protocol((Payload("slot"),), (Command("c", payload=(Const("first", b"a"),)),))
    draft = Draft(protocol, "c", scope="send").edit(Insert("add", Const("source", b"z")))

    with pytest.raises(Invalid):
        draft.rename("source", "first")

    assert draft.frame().wire == b"za"


def test_rename_variant_insertion_and_send_references_only_on_selected_channel() -> None:
    from protobench.domain.devices import ChannelKind
    from protobench.domain.model.protocol import Variant

    patch = Overrides(layout=(Insert("add", Const("source", b"z")),))
    protocol = Protocol(
        (Const("head", b"H"),),
        (Command("c"),),
        variants=(
            Variant("hid", (ChannelKind.HID,), patch),
            Variant("serial", (ChannelKind.SERIAL,), patch),
        ),
    )
    draft = Draft(protocol, "c", scope="send", channel=ChannelKind.HID)
    draft = draft.edit(
        Move("front", "head", "source"), Insert("echo", Field("copy", "u8", expr="blk.source[0]"))
    )

    updated = draft.rename("source", "first")

    assert updated.protocol.variants and updated.protocol.variants[1].overrides == patch
    assert updated.send.layout[0] == Move("front", "head", "first")
    assert updated.frame().wire == b"zzH"


def test_group_rename_rewrites_descendant_settings_and_set_properties() -> None:
    from protobench.domain.model.layout import BitField, Bits

    scope = Overrides(
        detached_layout=(
            Const("x", b"A"),
            Field("v", "u8", expr="2"),
            Bits("bits", 1, (BitField("part", 0, 8, expr="blk.x[0]"),)),
            Length("n", SpanRange("v", "bits"), 1),
        )
    )
    span = SpanRange("x", "x")
    overrides = Overrides(
        layout=(
            Set("len", "n", (("range", span),)),
            Set("field", "v", (("expr", "blk.x[0]"),)),
            Set("flags", "bits", (("fields", (BitField("part", 0, 8, expr="blk.x[0]"),)),)),
        ),
    )
    draft = Draft(
        Protocol(
            (Const("x", b"P"),),
            (Command("c", group="g", overrides=overrides),),
            groups=(Group("g", scope),),
        ),
        "c",
        send=Overrides(settings=Settings(escaping=Escaping(True, "hdlc", span))),
    )

    updated = draft.rename("x", "name")

    assert updated.protocol.blocks == draft.protocol.blocks
    assert updated.send.settings.escaping.range == SpanRange("name", "name")
    assert updated.frame().wire == b"AAA\x01"
    with pytest.raises(Invalid):
        draft.rename("x", "not-an-identifier")


def test_rename_refuses_collision_in_descendant_insertion() -> None:
    draft = BASE.edit(Insert("insert", Const("same", b"a")), Remove("remove", "same"))

    with pytest.raises(Invalid):
        draft.rename("body", "same")


def test_rename_refuses_invalid_expression_in_referencing_scope() -> None:
    draft = BASE.edit(Set("replace", "sum", (("expr", "blk.body["),)))

    with pytest.raises(Invalid):
        draft.rename("body", "renamed")


@pytest.mark.parametrize(
    ("old", "new", "at_start"),
    [
        ("prefix", "start", True),
        ("start", "prefix", True),
        ("suffix", "end", False),
        ("end", "suffix", False),
    ],
)
def test_rename_refuses_implicit_delimiter_role_changes(old: str, new: str, at_start: bool) -> None:
    blocks = Const(old, b"~"), Const("data", b"~")
    settings = Settings(escaping=Escaping(True, "hdlc"))
    protocol = Protocol(blocks if at_start else blocks[::-1], (Command("c"),), settings)
    draft = Draft(protocol, "c")
    before = draft.frame().wire

    with pytest.raises(Invalid):
        draft.rename(old, new)

    assert draft.frame().wire == before


def test_rename_checks_implicit_boundaries_after_send_reordering() -> None:
    send = Overrides(
        settings=Settings(escaping=Escaping(True, "hdlc")), layout=(Move("front", "prefix"),)
    )
    draft = Draft(
        Protocol((Const("data", b"~"), Const("prefix", b"~")), (Command("c"),)), "c", send=send
    )

    with pytest.raises(Invalid):
        draft.rename("prefix", "start")

    assert draft.frame().wire == b"~}^"


def test_rename_explicit_escape_reference_and_non_delimiters() -> None:
    settings = Settings(escaping=Escaping(True, "hdlc", SpanRange("prefix", "data")))
    draft = Draft(
        Protocol((Const("prefix", b"~"), Const("data", b"~")), (Command("c"),), settings), "c"
    )
    assert draft.rename("prefix", "start").frame().wire == b"}^}^"
    implicit = replace(
        draft, protocol=replace(draft.protocol, settings=Settings(escaping=Escaping(True, "hdlc")))
    )
    assert implicit.rename("data", "start").frame().wire == b"~}^"
    assert implicit.rename("data", "new").frame().wire == b"~}^"
    disabled = replace(draft, protocol=replace(draft.protocol, settings=Settings()))
    assert disabled.rename("prefix", "start").frame().wire == b"~~"


def test_command_payload_edit_and_rename_maintain_shared_references() -> None:
    span = SpanRange("v", "v")
    protocol = Protocol(
        (Length("n", span, 1), Payload("slot")),
        (
            Command("c", payload=(Field("v", "u8", 1),)),
            Command("d", payload=(Field("v", "u8", 3),)),
        ),
        settings=Settings(escaping=Escaping(True, "hdlc", span)),
    )
    draft = Draft(protocol, "c")

    edited = draft.hex_edit("v", bytes([2]))
    updated = edited.rename("v", "reading")

    assert draft.frame().wire == bytes([1, 1])
    assert edited.protocol.commands[0].payload == (Field("v", "u8", 2),)
    assert not edited.protocol.commands[0].overrides.layout
    assert updated.protocol.commands[0].payload == (Field("reading", "u8", 2),)
    assert updated.layout() == (
        Length("n", SpanRange("reading", "reading"), 1),
        Field("reading", "u8", 2),
    )
    assert updated.frame().wire == bytes([1, 2])
    assert replace(updated, command_id="d").frame().wire == bytes([1, 3])
    assert updated.protocol.commands[1] == protocol.commands[1]
    assert updated.detach().frame().wire == bytes([1, 2])


def test_payload_rename_updates_local_and_send_references_without_renaming_the_slot() -> None:
    protocol = Protocol(
        (Payload("slot"),),
        (
            Command(
                "c",
                payload=(Field("v", "u8", 5), Field("copy", "u8", expr="blk.v[0]")),
                overrides=Overrides(
                    layout=(Insert("length", Length("n", SpanRange("v", "v"), 1)),)
                ),
            ),
        ),
    )
    draft = Draft(
        protocol,
        "c",
        send=Overrides(layout=(Insert("echo", Field("x", "u8", expr="blk.v[0]"), "slot"),)),
    )

    updated = draft.rename("v", "reading")

    assert updated.frame().wire == draft.frame().wire == bytes([1, 5, 5, 5])
    assert updated.protocol.blocks == (Payload("slot"),)
    with pytest.raises(Invalid):
        draft.rename("v", "slot")
    with pytest.raises(Invalid):
        draft.rename("v", "copy")
    with pytest.raises(Invalid):
        draft.rename("v", "x")


def test_payload_hex_edit_uses_slot_representation_without_storing_it_twice() -> None:
    field = Field("v", "bytes", b"A", size=Size("1"))
    protocol = Protocol(
        (Payload("slot", representation="hex_upper"),), (Command("c", payload=(field,)),)
    )
    draft = Draft(protocol, "c")

    updated = draft.hex_edit("v", b"42")

    assert updated.frame().wire == b"42"
    assert updated.protocol.commands[0].payload == (replace(field, value=b"B"),)
    with pytest.raises(Invalid):
        draft.hex_edit("v", b"B")
    for scope in ("protocol", "send"):
        with pytest.raises(Invalid):
            replace(draft, scope=scope).hex_edit("v", b"43")


def test_command_payload_structural_edits_stay_inside_the_slot() -> None:
    protocol = Protocol(
        (Const("prefix", b">"), Payload("slot")),
        (Command("c", payload=(Field("v", "u16", 0x4142),)),),
    )
    draft = Draft(protocol, "c")

    raw = draft.to_raw("v", b"AB")
    split = raw.split("v", 1, "right").resize("right", 2, 33)

    assert split.frame().wire == b">AB!"
    assert split.merge("v", "right").frame().wire == b">AB!"
    assert split.edit(Move("move", "right")).frame().wire == b">B!A"
    assert split.edit(Remove("remove", "v")).frame().wire == b">B!"
    assert split.protocol.blocks == protocol.blocks
    assert not split.protocol.commands[0].overrides.layout
    with pytest.raises(Invalid):
        split.merge("prefix", "v")


def test_first_payload_insert_and_inherited_expression_rename() -> None:
    from protobench.domain.model.layout import BitField, Bits

    protocol = Protocol(
        (
            Payload("slot"),
            Field("copy", "u8", expr="blk.child[0]"),
            Bits("bits", 1, (BitField("f", 0, 8, expr="blk.child[0]"),)),
        ),
        (Command("c", overrides=Overrides(layout=(Insert("rename0", Const("marker", b"M")),))),),
    )
    draft = Draft(protocol, "c")
    inserted = draft.edit_payload(Insert("first", Const("child", b"A")))
    renamed = inserted.rename("child", "renamed")

    assert inserted.frame().wire == renamed.frame().wire == b"MAAA"
    assert renamed.layout(expand_payload=False)[1] == Payload("slot")
    assert draft.protocol.commands[0].payload == ()
    with pytest.raises(Invalid):
        inserted.edit_payload(Insert("duplicate", Const("child", b"A")))
    with pytest.raises(Invalid):
        replace(draft, scope="group").edit_payload(Insert("first", Const("child", b"A")))


def test_rename_payload_checks_implicit_escape_role_after_expansion() -> None:
    draft = Draft(
        Protocol(
            (Payload("slot"),),
            (Command("c", payload=(Const("prefix", b"~"),)),),
            Settings(escaping=Escaping(True, "hdlc")),
        ),
        "c",
    )
    with pytest.raises(Invalid):
        draft.rename("prefix", "head")
    assert draft.frame().wire == b"~"


def test_rename_payload_keeps_independent_send_binding_after_detach() -> None:
    span = SpanRange("v", "v")
    protocol = Protocol(
        (Payload("slot"),),
        (Command("c", payload=(Const("v", b"A"),)),),
        Settings(escaping=Escaping(True, "hdlc", span)),
    )
    draft = Draft(protocol, "c", send=Overrides(detached_layout=(Const("v", b"~"),)))

    updated = draft.rename("v", "reading")

    assert updated.frame().wire == draft.frame().wire == b"}^"
    assert updated.send.settings.escaping.range == span
    assert replace(updated, send=Overrides()).frame().wire == b"A"


def test_convert_represented_child_to_raw_preserves_displayed_bytes() -> None:
    protocol = Protocol(
        (Payload("slot", representation="hex_upper"),),
        (Command("c", payload=(Field("v", "u8", 65),)),),
    )
    draft = Draft(protocol, "c")

    raw = draft.to_raw("v", draft.frame().wire)

    assert raw.frame().wire == draft.frame().wire == b"41"
    assert raw.protocol.commands[0].payload == (Raw("v", b"A"),)
    assert raw.to_raw("v", raw.frame().wire) == raw
    two = raw.resize("v", 2, 66)
    assert two.split("v", 1, "tail").merge("v", "tail").frame().wire == b"4142"
    assert draft.hex_edit("v", b"FF").to_raw("v", b"FF").frame().wire == b"FF"
    for invalid in (b"4", b"ff", b"GG", b"4 1"):
        with pytest.raises(Invalid):
            draft.to_raw("v", invalid)
    assert draft.frame().wire == b"41"


def test_convert_to_raw_removes_only_the_child_representation() -> None:
    field = Field("v", "u8", 65, representation="hex_upper")
    draft = Draft(Protocol((Payload("slot"),), (Command("c", payload=(field,)),)), "c")

    raw = draft.to_raw("v", draft.frame().wire)

    assert raw.frame().wire == draft.frame().wire == b"41"
    assert raw.protocol.commands[0].payload == (Raw("v", b"41"),)
