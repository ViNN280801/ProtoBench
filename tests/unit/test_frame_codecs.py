"""Typed hex edits and wire encodings."""

import math
from dataclasses import replace

import pytest

from protobench.domain.expr import Value
from protobench.domain.model.layout import Field, Order, TextFormat
from protobench.domain.model.types import Invalid, decode, encode


@pytest.mark.parametrize("width", range(8, 65, 8))
@pytest.mark.parametrize("signed", [False, True])
@pytest.mark.parametrize("order", ["little", "big"])
def test_all_integer_extremes(width: int, signed: bool, order: Order) -> None:
    field = Field("f", ("i" if signed else "u") + str(width), byte_order=order)
    low = -(1 << (width - 1)) if signed else 0
    high = (1 << (width - signed)) - 1
    for value in (low, high):
        data = value.to_bytes(width // 8, order, signed=signed)
        assert encode(field, value) == data
        assert decode(field, data) == value
    for bad in (low - 1, high + 1, True, 1.0, b"1"):
        with pytest.raises(Invalid):
            encode(field, bad)


@pytest.mark.parametrize(
    ("field", "value", "data"),
    [
        (Field("a", "i16", sign_magnitude=True), -258, b"\x81\x02"),
        (Field("a", "f32"), 1.0, b"\x3f\x80\0\0"),
        (Field("a", "f64", byte_order="little"), 1.0, bytes.fromhex("00 00 00 00 00 00 F0 3F")),
        (Field("a", "bcd", size=3), 123, b"\x00\x01\x23"),
        (Field("a", "bcd", byte_order="little"), 123, b"\x23\x01"),
        (Field("a", "bytes", size="rest"), b"", b""),
        (Field("a", "hex_text", reverse_bits=True, size=4), b"\x01\x0f", b"80F0"),
        (Field("a", "ascii", size=2), "hi", b"hi"),
        (Field("a", "text", encoding="utf-8"), "\u00e0", b"\xc3\xa0"),
        (Field("a", "i8", text_format=TextFormat("decimal", 3)), -7, b"-07"),
        (Field("a", "u16", text_format=TextFormat("hex_upper", precision=3)), 10, b"00A"),
        (Field("a", "u16", text_format=TextFormat("hex_lower")), 10, b"a"),
        (Field("a", "f64", text_format=TextFormat("fixed", 5, 1)), 5.5, b"005.5"),
    ],
)
def test_value_round_trip(field: Field, value: Value, data: bytes) -> None:
    assert encode(field, value) == data
    assert decode(field, data) == value
    represented = replace(field, representation="hex_upper")
    wire = data.hex().upper().encode()
    assert encode(represented, value) == wire
    assert decode(represented, wire) == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (Field("a", "bcd", size=1), 100),
        (Field("a", "bcd"), -1),
        (Field("a", "f32"), math.inf),
        (Field("a", "f32"), 1e100),
        (Field("a", "f64"), math.nan),
        (Field("a", "f64"), 1),
        (Field("a", "i8", sign_magnitude=True), -128),
        (Field("a", "u8", sign_magnitude=True), 1),
        (Field("a", "ascii"), "\u00e0"),
        (Field("a", "text", encoding="rot13"), "x"),
        (Field("a", "u8", size=2), 1),
        (Field("a", "bytes", size=1), b""),
        (Field("a", "u16", text_format=TextFormat("hex_upper", 1)), 16),
        (Field("a", "f64", text_format=TextFormat("fixed", precision=10**20)), 0.0),
        (Field("a", "text", encoding="utf-16le"), "x" * 32769),
        (Field("a", "bytes", representation="hex_upper"), b"x" * 32769),
    ],
)
def test_unrepresentable(field: Field, value: Value) -> None:
    with pytest.raises(Invalid):
        encode(field, value)


@pytest.mark.parametrize(
    ("field", "data"),
    [
        (Field("x", "u16"), b"\0"),
        (Field("x", "ascii"), b"\xff"),
        (Field("x", "f32"), b"\x7f\x80\0\0"),
        (Field("x", "bcd"), b"\xfe"),
        (Field("x", "i8", sign_magnitude=True), b"\x80"),
        (Field("x", "hex_text"), b"00 "),
        (Field("x", "u8", representation="hex_upper"), b"0g"),
        (Field("x", "u8", text_format=TextFormat("decimal")), b"999"),
    ],
)
def test_hex_edit_is_exact(field: Field, data: bytes) -> None:
    with pytest.raises(Invalid):
        decode(field, data)
