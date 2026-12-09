"""Fuzz the byte stuffing: round trips of random schemes and the presets, and unstuffing
of any bytes. Profiles and example counts come from ``tests/conftest.py``."""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from protobench.domain.frame.escape import PRESETS, EscapeScheme, make_escape_scheme

DATA = st.binary(max_size=300)


@st.composite
def schemes(draw: st.DrawFn) -> EscapeScheme:
    escape = draw(st.integers(0, 255))
    others = draw(st.sets(st.integers(0, 255), max_size=8))
    originals = sorted({escape, *others})
    # A substitute is never an escaped byte, except the escape byte standing for itself.
    pool = [b for b in draw(st.permutations(range(256))) if b not in originals]
    table = dict(zip(originals, pool[: len(originals)], strict=True))
    if draw(st.booleans()):
        table[escape] = escape
    got = make_escape_scheme(escape, table)
    assert isinstance(got, EscapeScheme)
    return got


@given(st.one_of(schemes(), st.sampled_from(list(PRESETS.values()))), DATA)
@example(PRESETS["SLIP"], b"\xc0\xdb\xdc\xdd")
@example(PRESETS["DLE"], b"\x10\x10\x03")
def test_escaping_round_trips_and_leaves_no_escaped_byte_alone(
    scheme: EscapeScheme, data: bytes
) -> None:
    wire = scheme.apply(data)
    assert scheme.remove(wire) == data
    i = 0
    while i < len(wire):
        if wire[i] == scheme.escape:
            # The substitute after the escape: never an escaped byte, except the escape
            # byte standing for itself.
            after = wire[i + 1]
            assert after not in scheme.escaped or after == scheme.escape
            i += 2
            continue
        assert wire[i] not in scheme.escaped
        i += 1


@given(st.one_of(schemes(), st.sampled_from(list(PRESETS.values()))), DATA)
@example(PRESETS["HDLC"], b"\x7d")
@example(PRESETS["HDLC"], b"\x7d\x00")
def test_unescaping_any_bytes_is_total(scheme: EscapeScheme, data: bytes) -> None:
    got = scheme.remove(data)
    if isinstance(got, bytes):
        assert scheme.remove(scheme.apply(got)) == got
