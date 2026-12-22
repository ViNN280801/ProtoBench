"""Synthetic two-channel exchange. Same command and fields, different byte representations."""

from dataclasses import replace

import pytest

from protobench.domain.model.layout import (
    Bits,
    Block,
    BitField,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    SpanRange,
)
from protobench.domain.model.protocol import Command, Protocol, Receive, Settings, Table
from protobench.domain.model.types import Invalid
from protobench.domain.receive import Deframer, ReceivePlan
from protobench.domain.resolve.resolver import resolve

pytestmark = pytest.mark.unit

BODY = b"\xa5" + bytes(34)
ASCII = b"&1800A5" + b"0" * 68 + b"7D\r"
HID = b"\x25\x18\0" + BODY + bytes(26)


def channel(hid: bool) -> ReceivePlan:
    form = "binary" if hid else "hex_upper"
    span = SpanRange("cmd", "data")
    blocks = (
        Length("n", span, 1) if hid else Const("start", b"&"),
        Code("cmd", representation=form),
        Field("es", "u8", representation=form),
        Field("data", "bytes", size=35, representation=form),
        *(() if hid else (Checksum("sum", span, "XOR", form=form), Const("end", b"\r"))),
    )
    command = Command("read", b"\x18", response=blocks)
    settings = Settings(receive=Receive("none") if hid else Receive("terminator", terminator=b"\r"))
    return ReceivePlan.for_command(
        resolve(Protocol((), (command,), settings), "read"), message=hid, padded=hid
    )


def test_verified_replies_expose_same_code_status_and_payload() -> None:
    for plan, data in [(channel(True), HID), (channel(False), ASCII)]:
        d = Deframer(plan)
        frame = d.feed(data, 0)[0]
        assert frame.problem is None and frame.matches and d.errors == 0
        assert frame.wire == data
        values = {b.id: b.value for b in frame.blocks}
        assert (values["cmd"], values["es"], values["data"]) == (b"\x18", 0, BODY)
        assert len(frame.blocks[2].raw) == (1 if plan.message else 2)


@pytest.mark.parametrize(
    "hid,wire",
    [
        (True, HID.replace(b"\x18", b"\x19")),
        (False, ASCII.replace(b"18", b"19").replace(b"7D", b"7C")),
    ],
)
def test_valid_other_code_is_unsolicited(hid: bool, wire: bytes) -> None:
    f = Deframer(channel(hid)).feed(wire, 1)[0]
    assert not f.matches and not f.problem


@pytest.mark.parametrize(
    "data,reason",
    [
        (ASCII.replace(b"18", b"GG"), "checksum"),
        (ASCII.replace(b"18", b"GG").replace(b"7D", b"74"), "value"),
        (ASCII.replace(b"&", b"!"), "constant"),
        (ASCII[1:], "length"),
        (HID[:37], "length"),
        (b"\x26" + HID[1:], "length"),
    ],
)
def test_invalid_frame_never_matches(data: bytes, reason: str) -> None:
    d = Deframer(channel(not data.endswith(b"\r")))
    f = d.feed(data, 0)[0]
    assert f.problem and f.problem.code.endswith(reason) and not f.matches
    assert not f.blocks and d.errors == 1


def test_optional_tail_table_and_bits() -> None:
    settings = Settings(receive=Receive("none"))
    blocks = (
        Bits("flags", 1, (BitField("group", 1, 2, table="ok"),)),
        Field("tail", "u16", optional=True),
    )
    d = Deframer(ReceivePlan(settings, blocks, tables=(Table("ok", (2,)),), message=True))
    assert d.feed(b"\4", 0)[0].matches
    assert d.feed(b"\4\1", 0)[0].problem
    assert d.feed(b"\4\1\2", 0)[0].blocks[1].value == 258
    assert d.feed(b"\6", 0)[0].problem


def test_unusable_layout_or_match_refused_before_request() -> None:
    plan = channel(True)
    invalid: list[tuple[Block, ...]] = [
        (Code("a"), Code("b")),
        (Field("x", "bytes", size="rest"), Code("c")),
        (Field("x", "u8"),),
    ]
    for blocks in invalid:
        with pytest.raises(Invalid):
            replace(plan, blocks=blocks)
    with pytest.raises(Invalid):
        ReceivePlan.for_command(resolve(Protocol((), (Command("x"),)), "x"))


def test_static_validation_rejects_ambiguous_and_invalid_blocks() -> None:
    from protobench.domain.model.layout import Payload, Size

    span = SpanRange("x", "x")
    invalid: list[tuple[Block, ...]] = [
        (Bits("x", Size("1"), ()),),
        (Bits("x", 1, (BitField("a", 0, 2), BitField("b", 1, 1))),),
        (Bits("x", 1, (BitField("a", 0, 1), BitField("a", 1, 1))),),
        (Bits("x", 1, (BitField("a", 0, 9),)),),
        (Length("x", span, 3),),
        (Length("x", span, 1, encoding="hex"),),
        (Length("x", span, 1, encoding="decimal"),),
        (Checksum("x", span, "XOR", form="decimal"),),
        (Checksum("x", span, "XOR"),),
        (Const("x", b"v", representation="hex"),),
        (Field("x", "bytes", size=Size("len")),),
        (Field("x", "u8"), Field("x", "i8")),
        (Payload("x"), Payload("y")),
        (Field("x", "u8", optional=True), Field("y", "u8")),
        (Length("x", span, True),),
    ]
    for blocks in invalid:
        with pytest.raises(Invalid):
            ReceivePlan(Settings(), blocks)
    with pytest.raises(Invalid):
        ReceivePlan(Settings(), match="echo")
    with pytest.raises(Invalid):
        ReceivePlan.for_command(resolve(Protocol((), (Command("x"),)), "missing"))


def test_variable_payload_and_explicit_escape_range() -> None:
    from protobench.domain.model.layout import Payload, TextFormat
    from protobench.domain.model.protocol import Escaping

    scheme = Escaping(True, "hdlc", SpanRange("x", "x"))
    settings = Settings(escaping=scheme, receive=Receive("fixed", size=6))
    blocks = (
        Const("begin", b"}"),
        Field("x", "u8"),
        Const("tail", b"}"),
        Field("count", "u8", text_format=TextFormat("decimal", 3)),
    )
    (frame,) = Deframer(ReceivePlan(settings, blocks)).feed(b"}}^}008", 1)
    assert frame.matches and frame.logical == b"}~}008"
    assert frame.blocks[1].value == 126 and frame.blocks[3].value == 8
    with pytest.raises(Invalid):
        ReceivePlan(settings)
    with pytest.raises(Invalid):
        ReceivePlan(settings, (Payload("v"), *blocks))
    plan = ReceivePlan(replace(settings, receive=Receive("none")), blocks, message=True)
    assert Deframer(plan).feed(b"aa", 2)[0].problem
    assert Deframer(plan).feed(b"}}^}008", 2)[0].matches

    d = Deframer(ReceivePlan(Settings(), (Payload("x", representation="hex_upper"),), message=True))
    for data in (b"A", b"ab", b"A5 ", b"G4"):
        assert d.feed(data, 0)[0].problem
    assert d.feed(b"A5", 1)[0].blocks[0].value == b"\xa5"


def test_omitted_optional_span_cannot_silently_satisfy_length() -> None:
    plan = ReceivePlan(
        Settings(),
        (Length("n", SpanRange("x", "x"), 1), Field("x", "u8", optional=True)),
        message=True,
    )
    assert Deframer(plan).feed(b"\0", 0)[0].problem


def test_text_width_length_and_rfc1071_response() -> None:
    # RFC 1071 section 3. Split body from the checksum by the fixed surrounding widths.
    from protobench.domain.model.layout import Payload

    span = SpanRange("x", "x")
    plan = ReceivePlan(
        Settings(),
        (
            Length("n", span, 1, encoding="decimal", width=3),
            Payload("x"),
            Checksum("sum", span, "RFC1071"),
        ),
        message=True,
    )
    body = bytes.fromhex("00 01 F2 03 F4 F5 F6 F7")
    for data, checksum in ((body, b"\x22\x0d"), (body[:-1], b"#\4")):
        wire = str(len(data)).zfill(3).encode() + data + checksum
        assert Deframer(plan).feed(wire, 0)[0].matches
        assert Deframer(plan).feed(wire[:-1] + b"\0", 0)[0].problem
