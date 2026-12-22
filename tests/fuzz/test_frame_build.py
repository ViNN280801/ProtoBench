"""Totality and trace parity on valid and invalid typed drafts."""

from hypothesis import given
from hypothesis import strategies as st

from protobench.domain.frame.builder import build
from protobench.domain.model.layout import (
    BitField,
    Bits,
    Block,
    Checksum,
    Const,
    Field,
    Length,
    Payload,
    Set,
    SpanRange,
)
from protobench.domain.model.protocol import Command, Escaping, Overrides, Protocol, Settings
from protobench.domain.model.rules import ByteRule, InsertBytes, RemoveBytes, SetByte
from protobench.domain.resolve.resolver import resolve

STAGES = st.sampled_from(("logical", "framed", "wire"))
NUMBER = st.one_of(st.integers(-8, 20), st.integers(), st.booleans())
FORM = st.sampled_from(("binary", "hex_upper"))
VALUE = st.one_of(NUMBER, st.binary(max_size=32), st.floats(), st.text(max_size=32))
TYPES = st.sampled_from(
    ("u8", "u32", "i24", "f32", "bcd", "text", "ascii", "bytes", "hex_text", "?")
)


@st.composite
def blocks(draw: st.DrawFn) -> tuple[Block, ...]:
    result: list[Block] = []
    for i in range(draw(st.integers(0, 7))):
        key = f"k{i}"
        span = SpanRange(f"k{draw(st.integers(0, 6))}", key)
        block = draw(
            st.one_of(
                st.builds(Const, st.just(key), st.binary(max_size=30), representation=FORM),
                st.builds(Field, st.just(key), TYPES, VALUE, size=st.one_of(NUMBER, st.none())),
                st.builds(
                    Field,
                    st.just(key),
                    TYPES,
                    expr=st.one_of(
                        st.text(max_size=80),
                        st.sampled_from(("1", "frame[0]", "len(blk.k0)", "1/0")),
                    ),
                ),
                st.builds(Length, st.just(key), st.just(span), NUMBER, adjust=NUMBER),
                st.builds(Checksum, st.just(key), st.just(span), st.sampled_from(("SUM8", "?"))),
                st.builds(
                    Bits,
                    st.just(key),
                    NUMBER,
                    st.tuples(st.builds(BitField, st.just("bit"), NUMBER, NUMBER, VALUE)),
                ),
                st.just(Payload(key, representation=draw(FORM))),
            )
        )
        result.append(block)
    return tuple(result)


@st.composite
def rules(draw: st.DrawFn) -> tuple[ByteRule, ...]:
    result: list[ByteRule] = []
    for i in range(draw(st.integers(0, 7))):
        key = st.just(f"rule{i}")
        result.append(
            draw(
                st.one_of(
                    st.builds(SetByte, key, NUMBER, NUMBER, NUMBER, stage=STAGES),
                    st.builds(RemoveBytes, key, NUMBER, NUMBER, stage=STAGES),
                    st.builds(InsertBytes, key, NUMBER, st.binary(max_size=15), stage=STAGES),
                )
            )
        )
    return tuple(result)


@given(blocks(), rules(), st.binary(max_size=32), FORM)
def test_build_is_total(
    layout: tuple[Block, ...], edits: tuple[ByteRule, ...], payload: bytes, form: str
) -> None:
    protocol = Protocol(layout, (Command("c", payload=(Const("p", payload),)),), rules=edits)
    patch = (
        Overrides(layout=(Set("change", "k0", (("representation", form),)),))
        if layout
        else Overrides()
    )
    for send in (Overrides(), patch):
        resolved = resolve(protocol, "c", send)
        plain = build(resolved)
        traced = build(resolved, trace=True)
        assert (plain.wire, plain.logical, plain.issues) == (
            traced.wire,
            traced.logical,
            traced.issues,
        )
        assert len(traced.origins) == len(plain.wire) <= 65536
        assert all(len(s.data) <= 65536 for s in traced.stages)
        if traced.issues:
            assert not traced.wire


@given(
    st.binary(min_size=1, max_size=128),
    st.integers(0, 255),
    st.integers(0, 255),
    FORM,
    st.sampled_from(("slip", "hdlc", "dle")),
)
def test_valid_logical_rule_then_length_sum_and_escape(
    data: bytes, mask: int, value: int, form: str, preset: str
) -> None:
    r = SpanRange("body", "body")
    p = Protocol(
        (Length("size", r, 2), Payload("body", representation=form), Checksum("s", r, "SUM8")),
        (Command("c", payload=(Const("inner", data),)),),
        Settings(escaping=Escaping(True, preset)),
        (SetByte("change", 2, value, mask),),
    )
    raw = data.hex().upper().encode() if form == "hex_upper" else data
    changed = bytes([(raw[0] & ~mask) | (value & mask)]) + raw[1:]
    logical = len(raw).to_bytes(2, "big") + changed + bytes([sum(changed) % 256])
    table = {
        "slip": {192: b"\xdb\xdc", 219: b"\xdb\xdd"},
        "hdlc": {125: b"}]", 126: b"}^"},
        "dle": {16: b"\x10\x10"},
    }[preset]
    wire = b"".join(table.get(b, bytes([b])) for b in logical)
    resolved = resolve(p, "c")
    frame = build(resolved, trace=True)
    assert frame.logical == logical
    assert frame.wire == build(resolved).wire == wire
    assert len(frame.origins) == len(wire)
