"""Byte stuffing presets and custom schemes.

Sources: SLIP, RFC 1055 ("A Nonstandard for Transmission of IP Datagrams over Serial
Lines"): END C0 is sent as DB DC, ESC DB as DB DD. HDLC-like framing, RFC 1662 section 4.2:
7E and 7D are sent as 7D followed by the byte XOR 20. Architecture design 3.6: the worked
example with escape 7D, XOR 20 and the set 02 03 7D.
"""

from __future__ import annotations

import pytest

from protobench.domain.checksums import Rejected
from protobench.domain.frame.escape import (
    DLE,
    HDLC,
    PRESETS,
    SLIP,
    EscapeScheme,
    make_escape_scheme,
    xor_scheme,
)


def scheme(got: EscapeScheme | Rejected) -> EscapeScheme:
    assert isinstance(got, EscapeScheme), got
    return got


def codes(got: object) -> list[tuple[str, str]]:
    assert isinstance(got, Rejected), got
    return [(i.code, i.path) for i in got.issues]


H = bytes.fromhex


@pytest.mark.parametrize(
    ("preset", "plain", "wire"),
    [
        (SLIP, H("01C002DB03"), H("01DBDC02DBDD03")),
        (SLIP, H("DBDC"), H("DBDDDC")),
        (HDLC, H("7E7D20"), H("7D5E7D5D20")),
        (HDLC, H("5E5D"), H("5E5D")),
        (DLE, H("021003"), H("02101003")),
        (DLE, b"", b""),
    ],
)
def test_presets(preset: EscapeScheme, plain: bytes, wire: bytes) -> None:
    assert preset.apply(plain) == wire
    assert preset.remove(wire) == plain


def test_preset_table() -> None:
    assert dict(PRESETS) == {"SLIP": SLIP, "HDLC": HDLC, "DLE": DLE}
    assert SLIP.escaped == {0xC0, 0xDB}
    assert HDLC.escaped == {0x7D, 0x7E}
    assert DLE.escaped == {0x10}
    assert scheme(xor_scheme(0x7D, {0x7E}, 0x20)) == HDLC


def test_architecture_worked_example() -> None:
    custom = scheme(xor_scheme(0x7D, {0x02, 0x03}, 0x20))
    assert custom.escaped == {0x02, 0x03, 0x7D}
    covered = H("011002021CBC69")
    assert H("02") + custom.apply(covered) + H("03") == H("0201107D227D221CBC6903")


@pytest.mark.parametrize("preset", [SLIP, HDLC, DLE])
def test_escaping_takes_a_non_contiguous_buffer(preset: EscapeScheme) -> None:
    plain = H("01C0DB7D7E1002")
    spread = bytes(b for byte in plain for b in (byte, 0xAA))
    view = memoryview(spread)[::2]
    assert not view.c_contiguous and view.tobytes() == plain
    wire = preset.apply(view)
    assert wire == preset.apply(plain)
    wire_spread = bytes(b for byte in wire for b in (byte, 0xAA))
    assert preset.remove(memoryview(wire_spread)[::2]) == plain


def test_remove_refusals() -> None:
    got = SLIP.remove(H("01DB"))
    assert codes(got) == [("escape.error.dangling", "data")]
    assert isinstance(got, Rejected) and got.issues[0].arguments() == {"offset": "1"}
    got = SLIP.remove(H("01DB02"))
    assert codes(got) == [("escape.error.substitute", "data")]
    assert isinstance(got, Rejected)
    assert got.issues[0].arguments() == {"offset": "2", "value": "0x2"}
    assert codes(HDLC.remove(H("7D"))) == [("escape.error.dangling", "data")]
    # A raw escaped byte passes: delimiting is the receive side's job.
    assert SLIP.remove(H("C0")) == H("C0")
    assert SLIP.remove(memoryview(H("DBDDDBDC"))) == H("DBC0")


def test_refused_bytes_are_shown_in_hex() -> None:
    got = make_escape_scheme(300, {300: -1})
    assert isinstance(got, Rejected)
    assert [i.arguments() for i in got.issues] == [
        {"value": "0x12C"},
        {"value": "0x12C"},
        {"value": "-0x1"},
    ]
    wire = SLIP.remove(H("DBFF"))
    assert isinstance(wire, Rejected) and wire.issues[0].arguments()["value"] == "0xFF"


def test_make_escape_scheme_refusals() -> None:
    assert codes(make_escape_scheme(0x10, {0x02: 0x82})) == [
        ("escape.error.escape_not_escaped", "table")
    ]
    assert codes(make_escape_scheme(0x10, {0x10: 0x01, 0x02: 0x01})) == [
        ("escape.error.shared_substitute", "table")
    ]
    assert codes(make_escape_scheme(0x100, {0x100: 1})) == [
        ("escape.error.byte", "escape"),
        ("escape.error.byte", "table"),
    ]
    assert codes(make_escape_scheme(-1, {0x10: 0x10})) == [("escape.error.byte", "escape")]
    assert codes(make_escape_scheme(0x10, {0x10: -1})) == [("escape.error.byte", "table")]
    assert codes(xor_scheme(0x7D, {0x7E}, 0x100)) == [("escape.error.byte", "mask")]
    assert codes(xor_scheme(0x7D, {0x7E}, -1)) == [("escape.error.byte", "mask")]
    mask = xor_scheme(0x7D, {0x7E}, 0x100)
    assert isinstance(mask, Rejected) and mask.issues[0].arguments() == {"value": "0x100"}
    byte = make_escape_scheme(0x10, {0x10: 0x10, 0x02: 0x100})
    assert codes(byte) == [("escape.error.byte", "table")]
    assert isinstance(byte, Rejected) and byte.issues[0].arguments() == {"value": "0x100"}
    got = make_escape_scheme(0x10, {0x02: 0x82})
    assert isinstance(got, Rejected) and got.issues[0].arguments() == {"value": "0x10"}
    assert scheme(make_escape_scheme(0x10, {0x10: 0x10, 0x02: 0x82})).table == (
        (0x02, 0x82),
        (0x10, 0x10),
    )
    assert scheme(xor_scheme(0x00, set(), 0xFF)).table == ((0x00, 0xFF),)


def test_a_substitute_is_never_an_escaped_byte() -> None:
    # 5E -> 5E XOR 20 = 7E would send the HDLC flag, and 7E -> 5E the escaped 5E.
    got = xor_scheme(0x7D, {0x7E, 0x5E}, 0x20)
    assert codes(got) == [
        ("escape.error.substitute_escaped", "table"),
        ("escape.error.substitute_escaped", "table"),
    ]
    assert isinstance(got, Rejected)
    assert [i.arguments() for i in got.issues] == [{"value": "0x7E"}, {"value": "0x5E"}]
    # Mask 0: every byte stands for itself; only the escape byte may.
    got = xor_scheme(0x7D, {0x7E}, 0)
    assert codes(got) == [("escape.error.substitute_escaped", "table")]
    assert isinstance(got, Rejected) and got.issues[0].arguments() == {"value": "0x7E"}
    # SLIP with C0 as its own substitute would leave the delimiter on the wire.
    got = make_escape_scheme(0xDB, {0xC0: 0xC0, 0xDB: 0xDD})
    assert codes(got) == [("escape.error.substitute_escaped", "table")]
    assert isinstance(got, Rejected) and got.issues[0].arguments() == {"value": "0xC0"}
    # DLE doubling plus 03 -> 03 would send DLE ETX inside the data.
    got = make_escape_scheme(0x10, {0x10: 0x10, 0x03: 0x03})
    assert codes(got) == [("escape.error.substitute_escaped", "table")]
    # The escape byte standing for another escaped byte is refused too.
    got = make_escape_scheme(0x10, {0x10: 0x20, 0x20: 0x10})
    assert codes(got) == [
        ("escape.error.substitute_escaped", "table"),
        ("escape.error.substitute_escaped", "table"),
    ]


def test_dle_doubling_is_the_one_self_substitute() -> None:
    assert scheme(make_escape_scheme(0x10, {0x10: 0x10})) == DLE
    assert scheme(xor_scheme(0x10, set(), 0)) == DLE
    assert scheme(make_escape_scheme(0x10, {0x10: 0x10, 0x03: 0x83})).table == (
        (0x03, 0x83),
        (0x10, 0x10),
    )


WRONG_TYPES = [16.0, None, "16", True]


@pytest.mark.parametrize("bad", WRONG_TYPES, ids=repr)
def test_values_of_the_wrong_type_are_refused(bad: object) -> None:
    assert codes(make_escape_scheme(bad, {0x10: 0x10})) == [  # type: ignore[arg-type]
        ("escape.error.type", "escape")
    ]
    assert codes(make_escape_scheme(0x10, {0x10: bad})) == [  # type: ignore[dict-item]
        ("escape.error.type", "table")
    ]
    assert codes(make_escape_scheme(0x11, {0x11: 0x11, bad: 0x20})) == [  # type: ignore[dict-item]
        ("escape.error.type", "table")
    ]
    assert codes(xor_scheme(bad, {0x7E}, 0x20)) == [  # type: ignore[arg-type]
        ("escape.error.type", "escape")
    ]
    assert codes(xor_scheme(0x7D, {0x7E, bad}, 0x20)) == [  # type: ignore[arg-type]
        ("escape.error.type", "escaped")
    ]
    assert codes(xor_scheme(0x7D, {0x7E}, bad)) == [  # type: ignore[arg-type]
        ("escape.error.type", "mask")
    ]
    got = xor_scheme(0x7D, [0x7E], bad)  # type: ignore[arg-type]
    assert isinstance(got, Rejected) and got.issues[0].arguments() == {}


@pytest.mark.parametrize(
    ("escape", "table"),
    [
        (0x10, ((0x02, 0x02),)),
        (0x10, ((0x10, 0x01), (0x02, 0x01))),
        (0xDB, ((0xC0, 0xC0), (0xDB, 0xDD))),
        (0x10, ((0x03, 0x03), (0x10, 0x10))),
    ],
)
def test_constructor_guards_its_invariants(escape: int, table: tuple[tuple[int, int], ...]) -> None:
    with pytest.raises(ValueError, match="invariants"):
        EscapeScheme(escape, table)
