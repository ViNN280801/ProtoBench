"""Execution order, range edits and typed arguments."""

import pytest

from protobench.domain.devices import ChannelKind
from protobench.domain.expr import StepCounter, Value
from protobench.domain.frame.builder import BuiltFrame, Context, build
from protobench.domain.model.layout import (
    Address,
    BitField,
    Bits,
    Block,
    Checksum,
    Code,
    Const,
    Field,
    Insert,
    Length,
    Payload,
    Remove,
    Set,
    Size,
    SpanRange,
)
from protobench.domain.model.protocol import (
    Command,
    Escaping,
    Overrides,
    Parameter,
    Protocol,
    Settings,
    Table,
    Variant,
)
from protobench.domain.model.rules import ByteRule, InsertBytes, RemoveBytes, SetByte
from protobench.domain.resolve.resolver import resolve

DEFAULTS = Settings()


def assembled(
    *blocks: Block,
    rules: tuple[ByteRule, ...] = (),
    settings: Settings = DEFAULTS,
    trace: bool = False,
) -> BuiltFrame:
    return build(resolve(Protocol(blocks, (Command("c"),), settings, rules), "c"), trace=trace)


def test_two_channels_share_one_command() -> None:
    body = SpanRange("cmd", "data")
    text = Overrides(
        layout=(
            Remove("drop", "n"),
            Insert("prefix", Const("start", b"&")),
            *(Set(n, n, (("representation", "hex_upper"),)) for n in ("cmd", "es", "data")),
            Insert("xor", Checksum("sm", body, "XOR", form="hex_upper"), "data"),
            Insert("end", Const("cr", b"\r"), "sm"),
        )
    )
    proto = Protocol(
        (Length("n", body, 1), Code("cmd"), Field("es", "u8", 0), Payload("data")),
        (Command("c", b"\x18"),),
        variants=(
            Variant("hid", (ChannelKind.HID,)),
            Variant("text", (ChannelKind.SERIAL, ChannelKind.TCP_CLIENT), text),
        ),
    )
    assert build(resolve(proto, "c")).issues
    assert build(resolve(proto, "c", channel=ChannelKind.UDP)).issues
    assert build(resolve(proto, "c", channel=ChannelKind.HID)).wire == b"\x02\x18\x00"
    for channel in (ChannelKind.SERIAL, ChannelKind.TCP_CLIENT):
        assert build(resolve(proto, "c", channel=channel)).wire == b"&180009\r"


def test_bit_fields_params_address_and_computed_sizes() -> None:
    cmd = Command("c", params=(Parameter("n", "u8", 2, 1, 3, "t"), Parameter("raw", "bytes")))
    proto = Protocol(
        (
            Address("address", "u8", source="session"),
            Field("data", "bytes", param="raw", size=Size("n")),
            Bits(
                "flags",
                2,
                (
                    BitField("a", 1, 2, param="n", table="t"),
                    BitField("b", 12, 4, expr="blk.data[0]"),
                ),
                byte_order="little",
            ),
        ),
        (cmd,),
        tables=(Table("t", (1, 2)),),
    )
    resolved = resolve(proto, "c")
    ctx = Context(address=5)
    assert build(resolved, {"raw": b"\x0a!"}, ctx).wire == bytes.fromhex("05 0A 21 04 A0")
    assert build(resolved, {"raw": b"\x00", "n": 1}, ctx).wire == bytes.fromhex("05 00 02 00")
    assert build(resolved, {"raw": b"xx"}).issues
    invalid: tuple[dict[str, Value], ...] = (
        {},
        {"raw": b""},
        {"raw": b"abc", "n": 3},
        {"raw": b"x", "n": 0},
        {"raw": b"xx", "n": True},
        {"raw": b"xx", "extra": 0},
    )
    for args in invalid:
        assert build(resolved, args, ctx).issues


def test_computed_order_and_one_counter_reading_without_commit() -> None:
    counter = StepCounter(3)
    proto = Protocol(
        (
            Field("a", "u8", expr="blk.b[0]+counter()"),
            Field("b", "u8", expr="now_ms()+counter()"),
            Field("c", "u8", expr='crc("XOR",frame[:2])'),
        ),
        (Command("c"),),
    )
    resolved = resolve(proto, "c")
    result = build(resolved, ctx=Context(counter=counter, now_ms=2))
    assert result.wire == bytes([8, 5, 13]) and counter.peek() == 3
    assert result.counter_used


def test_length_and_checksum_ranges_follow_insertions() -> None:
    r = SpanRange("n", "sm")
    result = assembled(
        Length("n", r, 1, adjust=-1, encoding="decimal", width=2),
        Const("body", b"ab"),
        Checksum("sm", SpanRange("n", "body"), "SUM8"),
        rules=(
            InsertBytes("before", 0, b"["),
            InsertBytes("mid", 1, b"+"),
            InsertBytes("inner", 3, b"!"),
            InsertBytes("end", -1, b"]"),
        ),
        trace=True,
    )
    assert result.wire == b"[+0!8ab" + bytes([sum(b"[+0!8ab") % 256]) + b"]"


def test_negative_positions_and_wire_mask() -> None:
    settings = Settings(escaping=Escaping(True, "dle"))
    result = assembled(
        Const("a", b"ab"),
        Const("b", b"c"),
        settings=settings,
        trace=True,
        rules=(
            RemoveBytes("drop", -2, 1),
            InsertBytes("insert", -2, b"\x10"),
            SetByte("mask", -2, 5, 15, stage="wire"),
        ),
    )
    assert result.logical == b"a\x10c"
    assert result.wire == b"a\x10\x15c"
    assert result.origins[1].block == "b"
    assert result.origins[2].rule == "mask"


@pytest.mark.parametrize(
    "rule",
    [
        RemoveBytes("r", 0, 1),
        RemoveBytes("r", 1, 2),
        RemoveBytes("r", 0, 0),
        SetByte("r", 2, 0),
        SetByte("r", -3, 0),
        SetByte("r", 0, 256),
        SetByte("r", 0, 0, True),
        InsertBytes("r", -4, b"x"),
        InsertBytes("r", 3, b"x"),
        InsertBytes("r", 1, b""),
        SetByte("r", 0, 0, stage="bad"),
    ],
)
def test_invalid_rule_is_atomic(rule: ByteRule) -> None:
    result = assembled(Length("n", SpanRange("n", "n"), 1), Const("b", b"x"), rules=(rule,))
    assert result.issues and not result.wire


@pytest.mark.parametrize(
    "blocks",
    [
        (Bits("b", 1, (BitField("x", 1, 2, 1), BitField("y", 2, 1, 0))),),
        (Bits("b", 1, (BitField("x", 7, 2, 1),)),),
        (Bits("b", 1, (BitField("x", 0, 1, 2),)),),
        (Field("a", "u8", expr="blk.b[0]"), Field("b", "u8", expr="blk.a[0]")),
        (Field("a", "u8", expr="blk.missing[0]"),),
        (Field("a", "u8", expr="missing"),),
        (Length("n", SpanRange("n", "n"), 1, adjust=-2),),
        (Length("n", SpanRange("n", "n"), 1, adjust=255),),
        (Length("n", SpanRange("n", "n"), 1, adjust=9, encoding="decimal", width=1),),
        (Checksum("a", SpanRange("a", "a"), "SUM8"),),
        (Checksum("a", SpanRange("b", "b"), "SUM8"), Checksum("b", SpanRange("a", "a"), "SUM8")),
        (Const("x", b"abc"), Checksum("a", SpanRange("x", "x"), "SUM8", input_word_reverse=2)),
        (Field("x", "u8", 1, param="p"),),
        (Code("missing"),),
        (Const("a", b"x" * 65537),),
    ],
)
def test_invalid_frames_are_total(blocks: tuple[Block, ...]) -> None:
    result = assembled(*blocks)
    assert result.issues and result.issues[0].path and not result.wire


def test_cap_applies_before_later_removal() -> None:
    s = Settings(escaping=Escaping(True, "slip"))
    assert len(assembled(Const("x", b"\xc0" * 32768), settings=s).wire) == 65536
    assert assembled(
        Const("x", b"\xc0" * 32769), settings=s, rules=(RemoveBytes("r", 0, 2, stage="wire"),)
    ).issues
    assert assembled(Const("x", b"X" * 65536), rules=(InsertBytes("r", -1, b"a"),)).issues


def test_checksums_published_vectors_and_order() -> None:
    # RFC 1071, section 3. RevEng Catalogue, CRC-3/GSM over ASCII 123456789.
    from protobench.domain.checksums import CrcParams

    span = SpanRange("input", "input")
    words = Const("input", bytes.fromhex("00 01 F2 03 F4 F5 F6 F7"))
    first = Checksum("first", span, "RFC1071", form="hex_lower", byte_order="little")
    second = Checksum("second", SpanRange("first", "first"), "XOR", form="hex_upper")
    assert assembled(words, first, second).wire == words.data + b"0d2254"
    custom = Checksum("crc", span, CrcParams(3, 3, 0, False, False, 7), check=b"\x04")
    assert assembled(Const("input", b"123456789"), custom).wire == b"123456789\x04"
    checked = Checksum(
        "reverse", span, "XOR", input_word_reverse=2, check_input=b"\x12\x23", check=b"\x31"
    )
    assert assembled(Const("input", b"az"), checked).wire == b"az\x1b"


@pytest.mark.parametrize(
    "checksum",
    [
        Checksum("x", SpanRange("b", "b"), "no-such-algorithm"),
        Checksum("x", SpanRange("b", "b"), "SUM8", check=b"\x00"),
        Checksum("x", SpanRange("b", "b"), "SUM8", check_input=b""),
        Checksum("x", SpanRange("b", "b"), "SUM8", check=b"\xdd", input_word_reverse=4),
    ],
)
def test_checksum_reference_refusals(checksum: Checksum) -> None:
    assert assembled(Const("b", b"ab"), checksum).issues


def test_explicit_escape_range_and_invalid_presets() -> None:
    lo = SpanRange("inside", "inside")
    blocks = (Const("a", b"}"), Const("inside", b"}"), Const("b", b"}"))
    assert (
        assembled(*blocks, settings=Settings(escaping=Escaping(True, "hdlc", lo))).wire == b"}}]}"
    )
    for options in (
        Escaping(True, "custom"),
        Escaping(True, "unknown"),
        Escaping(True, "custom", lo, 125, b"}~", 3),
    ):
        assert assembled(*blocks, settings=Settings(escaping=options)).issues
    assert (
        assembled(Const("prefix", b"}"), settings=Settings(escaping=Escaping(True, "hdlc"))).wire
        == b"}"
    )


def test_representation_applies_to_payload_once() -> None:
    protocol = Protocol(
        (
            Length("n", SpanRange("slot", "slot"), 2, encoding="hex_lower", width=2),
            Payload("slot", representation="hex_upper"),
        ),
        (Command("c", payload=(Field("child", "u16", expr="0x00ac"),)),),
    )
    result = build(resolve(protocol, "c"), trace=True)
    assert result.wire == b"0400AC"
    assert result.origins[-1].block == "child" and result.origins[-1].stage == "computed"
    for block in (Payload("child"), Const("child", b"ab", representation="hex_upper")):
        duplicate = Protocol(protocol.blocks, (Command("c", payload=(block,)),))
        assert build(resolve(duplicate, "c")).issues


@pytest.mark.parametrize(
    "blocks",
    [
        (Field("a", "u8", expr="1 +"),),
        (Field("a", "u8", expr="1 // 0"),),
        (Field("a", "bytes", expr='x"00"'),),
        (Field("a", "u8", expr="blk.n[0]"), Length("n", SpanRange("a", "a"), 1)),
        (Field("a", "u8", expr="blk.c[0]"), Checksum("c", SpanRange("a", "a"), "SUM8")),
        (Field("a", "bytes", b"a", size=Size("1.0")),),
        (Field("a", "bytes", b"a", size="rest"), Const("b", b"b")),
        (Length("n", SpanRange("n", "n"), 3),),
        (Length("n", SpanRange("n", "n"), 1, encoding="?", width=1),),
        (Const("d", b"1", optional=True),),
    ],
)
def test_bad_values_never_escape(blocks: tuple[Block, ...]) -> None:
    assert assembled(*blocks).issues


def test_hex_length_zero_padded_and_computed_text() -> None:
    from protobench.domain.model.layout import TextFormat

    assert (
        assembled(
            Length("n", SpanRange("n", "n"), 1, encoding="hex_upper", width=4, adjust=6),
            Field("f", "u8", expr="7", text_format=TextFormat("decimal", 2)),
        ).wire
        == b"000A07"
    )


def test_frame_cap_includes_representation() -> None:
    assert assembled(Const("a", b"x" * 32768, representation="hex_upper")).wire == b"78" * 32768
    assert assembled(Const("a", b"x" * 32769, representation="hex_upper")).issues
    assert assembled(rules=(InsertBytes("i", 0, b"x"),)).issues


def test_empty_final_payload_owns_terminal_insert() -> None:
    assert (
        assembled(
            Length("n", SpanRange("payload", "payload"), 1),
            Payload("payload"),
            rules=(InsertBytes("i", -1, b"x"),),
        ).wire
        == b"\x01x"
    )


def test_payload_represents_binary_lengths_and_sums() -> None:
    body = SpanRange("a", "a")
    protocol = Protocol(
        (Payload("slot", representation="hex_upper"),),
        (
            Command(
                "c",
                payload=(
                    Length("n", body, 2, byte_order="little"),
                    Const("a", b"\x10"),
                    Checksum("xor", body, "XOR"),
                ),
            ),
        ),
    )
    assert build(resolve(protocol, "c")).wire == b"02001001"


def test_code_slot_and_timing_validation() -> None:
    from protobench.domain.model.protocol import Timing

    p = Protocol(
        (Code("first"), Payload("payload")), (Command("c", code=b"a", payload=(Code("second"),)),)
    )
    assert build(resolve(p, "c")).issues
    for timing in (Timing(retries=True), Timing(after_ms=-1), Timing(response_timeout_ms=0)):
        assert assembled(Const("body", b"1"), settings=Settings(timing=timing)).issues


def test_value_scope_survives_representation_and_cleared_sources() -> None:
    from protobench.domain.model.protocol import Group

    group = Group("g", Overrides(layout=(Set("render", "v", (("representation", "hex_upper"),)),)))
    command = Command(
        "c", group="g", overrides=Overrides(layout=(Set("assign", "v", (("value", 2),)),))
    )
    protocol = Protocol((Field("v", "u8", 1),), (command,), groups=(group,))
    send = Overrides(layout=(Set("clear", "v", (("expr", None), ("param", None))),))

    frame = build(resolve(protocol, "c", send), trace=True)

    assert frame.wire == b"02"
    assert [o.scope for o in frame.origins] == ["command", "command"]


def test_code_and_payload_value_origins_are_the_command() -> None:
    protocol = Protocol(
        (Code("op"), Payload("data")),
        (Command("c", code=b"A", payload=(Const("body", b"B"),)),),
    )
    send = Overrides(
        layout=tuple(Set(k, k, (("representation", "hex_upper"),)) for k in ("data", "op"))
    )

    frame = build(resolve(protocol, "c", send), trace=True)

    assert frame.wire == b"4142"
    assert {o.scope for o in frame.origins} == {"command"}


def test_represented_payload_placeholders_are_zero_bytes_at_final_width() -> None:
    body = SpanRange("data", "data")
    proto = Protocol(
        (Field("v", "u8", expr="frame[1] | frame[4]"), Payload("slot", representation="hex_upper")),
        (
            Command(
                "c",
                payload=(Length("n", body, 1), Checksum("sm", body, "XOR"), Const("data", b"A")),
            ),
        ),
    )

    frame = build(resolve(proto, "c"), trace=True)

    assert frame.stages[0].data == bytes(5) + b"41"
    explicit = assembled(
        Field("v", "u8", expr="frame[1] | frame[4]"),
        Length("n", body, 1, encoding="hex_upper", width=2),
        Checksum("sm", body, "XOR", form="hex_upper"),
        Const("data", b"A", representation="hex_upper"),
        trace=True,
    )
    assert frame.stages == explicit.stages
    assert frame.wire == explicit.wire == b"\x00020541"


@pytest.mark.parametrize("source", ["frame[0]", "blk.data[0]"])
def test_expansion_budget_precedes_scope_copy(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    from protobench.domain.frame import values

    monkeypatch.setattr(values, "MAX_EXPANSION_STEPS", 50)
    result = assembled(Const("data", b"a" * 4096), Field("copy", "u8", expr=source))

    assert result.issues[0].code == "expr.error.budget" and not result.wire


def test_expansion_budget_bounds_dependency_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.domain.frame import values

    monkeypatch.setattr(values, "MAX_EXPANSION_STEPS", 100)
    protocol = Protocol(
        (*(Field(f"f{i}", "u8", expr="blk.slot[0]") for i in range(5)), Payload("slot")),
        (Command("c", payload=tuple(Field(f"x{i}", "u8", expr="1") for i in range(30))),),
    )

    result = build(resolve(protocol, "c"))

    assert result.issues[0].code == "expr.error.budget" and not result.wire


def test_expression_origin_survives_later_formatting() -> None:
    from protobench.domain.model.protocol import Group

    group = Group("g", Overrides(layout=(Set("formula", "v", (("value", None), ("expr", "42"))),)))
    command = Command(
        "c",
        group="g",
        overrides=Overrides(layout=(Set("render", "v", (("representation", "hex_upper"),)),)),
    )
    protocol = Protocol((Field("v", "u8", 1),), (command,), groups=(group,))

    result = build(resolve(protocol, "c"), trace=True)

    assert result.wire == b"2A"
    assert {o.scope for o in result.origins} == {"group"}


def test_repeated_reference_expands_payload_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.domain.frame import values

    monkeypatch.setattr(values, "MAX_EXPANSION_STEPS", 198)
    protocol = Protocol(
        (Field("sum", "u8", expr="blk.slot[0]+blk.slot[1]+blk.slot[2]"), Payload("slot")),
        (Command("c", payload=tuple(Field(f"x{i}", "u8", expr="1") for i in range(30))),),
    )

    result = build(resolve(protocol, "c"))

    assert result.wire == bytes([3]) + bytes([1]) * 30


def test_value_origin_of_bound_params_bits_and_session_address() -> None:
    protocol = Protocol(
        (
            Field("p", "u8", param="n"),
            Address("address", "u8", source="session"),
            Bits("b", 1, (BitField("bit", 0, 1, value=1),)),
        ),
        (Command("c", params=(Parameter("n", "u8", 2),)),),
    )
    send = Overrides(
        layout=tuple(Set(k, k, (("representation", "hex_upper"),)) for k in ("p", "address", "b"))
    )
    result = build(resolve(protocol, "c", send), ctx=Context(address=3), trace=True)

    assert result.wire == b"020301"
    assert [o.scope for o in result.origins] == ["command"] * 2 + ["protocol"] * 4


def test_expansion_budget_covers_walks_of_cached_expression_trees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from protobench.domain.frame import values

    fields = tuple(BitField(f"bit{i}", 3 * i, 3, expr="1+1+1+1+1") for i in range(8))
    monkeypatch.setattr(values, "MAX_EXPANSION_STEPS", 50)

    result = assembled(Bits("bits", 3, fields))

    assert result.issues and result.issues[0].code == "expr.error.budget"


def test_value_origin_of_length_and_checksum_overrides() -> None:
    span = SpanRange("data", "data")
    patch = Overrides(
        layout=(
            Set("adjust", "n", (("adjust", 3),)),
            Set("algorithm", "sm", (("algorithm", "LRC"),)),
        )
    )
    protocol = Protocol(
        (Length("n", span, 1), Const("data", bytes([1, 2])), Checksum("sm", span, "XOR")),
        (Command("c", overrides=patch),),
    )

    frame = build(resolve(protocol, "c"), trace=True)

    assert frame.wire == bytes([5, 1, 2, 253])
    assert [o.scope for o in frame.origins] == ["command", "protocol", "protocol", "command"]


@pytest.mark.parametrize("little", [True, False])
@pytest.mark.parametrize("hexadecimal", [True, False])
@pytest.mark.parametrize("computed", [True, False])
def test_bit_sources_follow_bytes_through_computation_and_rendering(
    little: bool, hexadecimal: bool, computed: bool
) -> None:
    high = BitField("hi", 8, 8, expr="10") if computed else BitField("hi", 8, 8, value=10)
    low = BitField("lo", 0, 8, param="n")
    block = Bits(
        "bits",
        2,
        (high, low),
        byte_order="little" if little else "big",
        representation="hex_upper" if hexadecimal else "binary",
    )
    params = (Parameter("n", "u8", 42),)
    protocol = Protocol((block,), (Command("c", params=params),))

    frame = build(resolve(protocol, "c"), trace=True)

    expected = bytes([42, 10]) if little else bytes([10, 42])
    assert frame.wire == (expected.hex().upper().encode() if hexadecimal else expected)
    scopes = ["command", "protocol"] if little else ["protocol", "command"]
    assert [o.scope for o in frame.origins] == [
        scope for scope in scopes for _ in range(2 if hexadecimal else 1)
    ]


def test_rendered_nibbles_preserve_distinct_sources() -> None:
    fields = (BitField("hi", 4, 4, value=10), BitField("lo", 0, 4, param="n"))
    protocol = Protocol(
        (Bits("bits", 1, fields, representation="hex_upper"),),
        (Command("c", params=(Parameter("n", "u8", 3),)),),
    )
    result = build(resolve(protocol, "c"), trace=True)
    assert result.wire == b"A3"
    assert [o.scope for o in result.origins] == ["protocol", "command"]


def test_one_binary_byte_reports_the_narrowest_contributing_bit_scope() -> None:
    fields = (BitField("hi", 4, 4, value=10), BitField("lo", 0, 4, param="n"))
    protocol = Protocol(
        (Bits("bits", 1, fields),), (Command("c", params=(Parameter("n", "u8", 3),)),)
    )
    result = build(resolve(protocol, "c"), trace=True)
    assert result.wire == bytes([0xA3])
    assert result.origins[0].scope == "command"
