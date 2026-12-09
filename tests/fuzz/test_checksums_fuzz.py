"""Fuzz every checksum against the slow references of ``tests/checksum_reference.py``, and
the word reversal for totality and round trips. Profiles and example
counts come from ``tests/conftest.py``."""

from __future__ import annotations

import binascii

from checksum_reference import (
    adler32_reference,
    catalogue_lines,
    crc_bitwise,
    fletcher16_reference,
    internet_reference,
)
from hypothesis import example, given
from hypothesis import strategies as st

from protobench.domain.checksums import (
    CATALOGUE,
    CrcParams,
    Rejected,
    algorithm,
    crc_algorithm,
    make_crc_params,
    reverse_words,
)
from protobench.domain.checksums.sums import Sum

DATA = st.binary(max_size=300)
NAMES = st.sampled_from(sorted(CATALOGUE))


@st.composite
def crc_params(draw: st.DrawFn) -> CrcParams:
    width = draw(st.integers(1, 64))
    top = (1 << width) - 1
    return CrcParams(
        width,
        draw(st.integers(0, top)) | 1,
        draw(st.integers(0, top)),
        draw(st.booleans()),
        draw(st.booleans()),
        draw(st.integers(0, top)),
    )


@given(crc_params(), DATA)
@example(CrcParams(1, 1, 0, False, False, 0), b"\x01")
@example(CrcParams(7, 0x09, 0x7F, False, True, 0), b"\xff\x00")
@example(CrcParams(64, 0x1B, 0, True, False, 1), b"")
def test_parametric_crc_equals_the_bitwise_reference(params: CrcParams, data: bytes) -> None:
    p = params
    expected = crc_bitwise(p.width, p.poly, p.init, p.refin, p.refout, p.xorout, data)
    assert crc_algorithm(p).compute(data) == expected
    assert 0 <= expected < 1 << p.width


@given(NAMES, DATA)
@example("CRC-82/DARC", b"\x00" * 11)
def test_catalogue_crc_equals_the_bitwise_reference(name: str, data: bytes) -> None:
    p = CATALOGUE[name].params
    got = algorithm(name)
    assert not isinstance(got, Rejected)
    assert got.compute(data) == crc_bitwise(
        p.width, p.poly, p.init, p.refin, p.refout, p.xorout, data
    )


@given(st.integers(0, 0xFFFF), st.integers(0, 0xFFFF), DATA)
def test_crc_hqx_fast_path_family(init: int, xorout: int, data: bytes) -> None:
    p = CrcParams(16, 0x1021, init, False, False, xorout)
    assert crc_algorithm(p).compute(data) == crc_bitwise(16, 0x1021, init, False, False,
                                                         xorout, data)  # fmt: skip
    assert binascii.crc_hqx(data, init) ^ xorout == crc_algorithm(p).compute(data)


@given(st.integers(0, 0xFFFFFFFF), st.integers(0, 0xFFFFFFFF), DATA)
@example(1, 0, b"")  # found by this test: the start value must be the reflected init
def test_crc32_fast_path_family(init: int, xorout: int, data: bytes) -> None:
    p = CrcParams(32, 0x04C11DB7, init, True, True, xorout)
    assert crc_algorithm(p).compute(data) == crc_bitwise(32, 0x04C11DB7, init, True, True,
                                                         xorout, data)  # fmt: skip


@given(DATA)
@example(b"\xff" * 300)
@example(b"\x01")
def test_sums_equal_their_references(data: bytes) -> None:
    def value(name: str) -> int:
        got = algorithm(name)
        assert isinstance(got, Sum)
        return got.compute(data)

    total = sum(data)
    xor = 0
    for byte in data:
        xor ^= byte
    assert value("SUM8") == total % 256
    assert value("SUM16") == total % 65536
    assert value("XOR") == xor
    assert value("LRC") == (256 - total % 256) % 256
    assert value("INTERNET") == internet_reference(data)
    assert value("FLETCHER-16") == fletcher16_reference(data)
    assert value("ADLER-32") == adler32_reference(data)


# Outside data: mostly numbers and flags, sometimes a value of the wrong type.
ANY = st.one_of(st.none(), st.floats(), st.text(max_size=3), st.binary(max_size=2))
NUMBER = st.one_of(st.integers(-2, 70), st.integers(-2, 1 << 66), st.booleans(), ANY)
FLAG = st.one_of(st.booleans(), st.integers(-1, 2), ANY)


@given(NUMBER, NUMBER, NUMBER, FLAG, FLAG, NUMBER)
@example(8.0, 7, 0, False, False, 0)
@example(True, 1, 0, False, False, 0)
@example(8, 7, 0, 1, 0, 0)
def test_make_crc_params_is_total(
    width: object, poly: object, init: object, refin: object, refout: object, xorout: object
) -> None:
    got = make_crc_params(width, poly, init, refin, refout, xorout)  # type: ignore[arg-type]
    assert isinstance(got, CrcParams | Rejected)
    if isinstance(got, CrcParams):
        assert crc_algorithm(got).compute(b"123456789") < 1 << got.width


@given(DATA, st.integers(-1, 9))
def test_reverse_words_is_total_and_an_involution(data: bytes, size: int) -> None:
    got = reverse_words(data, size)
    if isinstance(got, Rejected):
        assert size < 1 or len(data) % size
        return
    assert len(got) == len(data)
    assert reverse_words(got, size) == data


def test_every_catalogue_line_is_fuzzed() -> None:
    assert sorted(CATALOGUE) == sorted(line.name for line in catalogue_lines())
