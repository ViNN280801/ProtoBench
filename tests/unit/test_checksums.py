"""Checksums: the CRC catalogue, custom CRCs, fast paths, sums and the word reversal.

Reference vectors and their sources:

- CRC catalogue: Greg Cook, "Catalogue of parametrised CRC algorithms",
  https://reveng.sourceforge.io/crc-catalogue/all.htm, retrieved 2026-12-09; the check value
  of every entry is the CRC of ASCII ``123456789`` (``tests/data/crc_catalogue.txt`` names
  the copies it was read from).
- Sums: SUM8, SUM16, XOR and LRC of ``123456789`` computed by hand (sum 0x1DD, XOR 0x31);
  the Intel HEX record checksum from the record ``:0300300002337A1E`` (Intel, "Hexadecimal
  Object File Format Specification" rev. A, 1988); RFC 1071 section 3, the numerical
  example; Fletcher-16 from the examples of the Wikipedia article "Fletcher's checksum"
  (retrieved 2026-12-09); Adler-32 of "Wikipedia" from the Wikipedia article "Adler-32".
"""

from __future__ import annotations

import pytest
from checksum_reference import CatalogueLine, catalogue_lines, crc_bitwise, rfc1071_reference

from protobench.domain.checksums import (
    CATALOGUE,
    MAX_CUSTOM_WIDTH,
    CrcParams,
    Rejected,
    algorithm,
    catalogue_entry,
    crc_algorithm,
    make_crc_params,
    names,
    reverse_words,
)
from protobench.domain.checksums.base import Checksum, as_bytes, format_hex
from protobench.domain.checksums.crc import Crc, Crc32Reflected, CrcHqx, reflect, table_crc
from protobench.domain.checksums.sums import SUMS
from protobench.domain.validation import Issue

CHECK_INPUT = b"123456789"
LINES = catalogue_lines()


def found(name: str) -> Checksum:
    got = algorithm(name)
    assert not isinstance(got, Rejected), got
    return got


def params(*args: int | bool) -> CrcParams:
    got = make_crc_params(*args)  # type: ignore[arg-type]
    assert isinstance(got, CrcParams), got
    return got


def codes(rejected: object) -> list[tuple[str, str]]:
    assert isinstance(rejected, Rejected), rejected
    return [(i.code, i.path) for i in rejected.issues]


# ----- the catalogue -----------------------------------------------------------------------
def test_catalogue_matches_the_source_text_entry_by_entry() -> None:
    assert len(LINES) == 113
    assert list(CATALOGUE) == [line.name for line in LINES]
    for line in LINES:
        entry = CATALOGUE[line.name]
        p = entry.params
        assert (p.width, p.poly, p.init, p.refin, p.refout, p.xorout) == (
            line.width,
            line.poly,
            line.init,
            line.refin,
            line.refout,
            line.xorout,
        ), line.name
        assert (entry.check, entry.residue) == (line.check, line.residue), line.name


@pytest.mark.parametrize("line", LINES, ids=[line.name for line in LINES])
def test_every_catalogue_check_value_is_reproduced(line: CatalogueLine) -> None:
    algo = found(line.name)
    assert algo.compute(CHECK_INPUT) == line.check
    assert algo.name == line.name
    assert algo.width == line.width
    assert algo.size == (line.width + 7) // 8
    p = CATALOGUE[line.name].params
    assert table_crc(p, CHECK_INPUT) == line.check
    assert crc_bitwise(line.width, line.poly, line.init, line.refin, line.refout, line.xorout,
                       CHECK_INPUT) == line.check  # fmt: skip


# Architecture design 3.8: the 17 values reproduced by an independent implementation there.
AD_3_8 = [
    ("CRC-8/SMBUS", 8, 0x07, 0x00, False, False, 0x00, 0xF4),
    ("CRC-8/MAXIM-DOW", 8, 0x31, 0x00, True, True, 0x00, 0xA1),
    ("CRC-8/AUTOSAR", 8, 0x2F, 0xFF, False, False, 0xFF, 0xDF),
    ("CRC-8/I-432-1", 8, 0x07, 0x00, False, False, 0x55, 0xA1),
    ("CRC-8/ROHC", 8, 0x07, 0xFF, True, True, 0x00, 0xD0),
    ("CRC-16/ARC", 16, 0x8005, 0x0000, True, True, 0x0000, 0xBB3D),
    ("CRC-16/MODBUS", 16, 0x8005, 0xFFFF, True, True, 0x0000, 0x4B37),
    ("CRC-16/USB", 16, 0x8005, 0xFFFF, True, True, 0xFFFF, 0xB4C8),
    ("CRC-16/XMODEM", 16, 0x1021, 0x0000, False, False, 0x0000, 0x31C3),
    ("CRC-16/IBM-3740", 16, 0x1021, 0xFFFF, False, False, 0x0000, 0x29B1),
    ("CRC-16/KERMIT", 16, 0x1021, 0x0000, True, True, 0x0000, 0x2189),
    ("CRC-16/IBM-SDLC", 16, 0x1021, 0xFFFF, True, True, 0xFFFF, 0x906E),
    ("CRC-16/DNP", 16, 0x3D65, 0x0000, True, True, 0xFFFF, 0xEA82),
    ("CRC-32/ISO-HDLC", 32, 0x04C11DB7, 0xFFFFFFFF, True, True, 0xFFFFFFFF, 0xCBF43926),
    ("CRC-32/ISCSI", 32, 0x1EDC6F41, 0xFFFFFFFF, True, True, 0xFFFFFFFF, 0xE3069283),
    ("CRC-32/BZIP2", 32, 0x04C11DB7, 0xFFFFFFFF, False, False, 0xFFFFFFFF, 0xFC891918),
    ("CRC-32/MPEG-2", 32, 0x04C11DB7, 0xFFFFFFFF, False, False, 0x00000000, 0x0376E6E7),
]


@pytest.mark.parametrize("row", AD_3_8, ids=[r[0] for r in AD_3_8])
def test_architecture_values_by_name_and_as_custom_params(row: tuple[object, ...]) -> None:
    name, width, poly, init, refin, refout, xorout, check = row
    assert isinstance(name, str) and isinstance(check, int)
    assert found(name).compute(CHECK_INPUT) == check
    custom = crc_algorithm(params(width, poly, init, refin, refout, xorout))  # type: ignore[arg-type]
    assert custom.compute(CHECK_INPUT) == check
    assert custom.name == ""
    assert CATALOGUE[name].params == custom.params


def test_widths_beyond_a_byte_and_below_it() -> None:
    assert found("CRC-82/DARC").size == 11
    assert found("CRC-3/GSM").size == 1
    assert found("CRC-64/XZ").size == 8
    assert found("CRC-12/UMTS").compute(b"") == 0  # refin false, refout true, init 0


def test_empty_input_gives_init_through_the_output_steps() -> None:
    # No bits: the register keeps init; refout reflects it, xorout is applied.
    assert found("CRC-16/MODBUS").compute(b"") == 0xFFFF
    assert found("CRC-32/ISO-HDLC").compute(b"") == 0
    assert found("CRC-16/IBM-3740").compute(b"") == 0xFFFF
    assert found("CRC-8/AUTOSAR").compute(b"") == 0x00
    assert found("CRC-5/USB").compute(b"") == 0x1F ^ 0x1F
    assert found("CRC-3/ROHC").compute(b"") == 0x7  # init 7 reflected is 7


def test_buffers_of_every_kind_are_accepted() -> None:
    algo = found("CRC-16/MODBUS")
    for data in (CHECK_INPUT, bytearray(CHECK_INPUT), memoryview(CHECK_INPUT)):
        assert algo.compute(data) == 0x4B37
    assert algo.compute(memoryview(b"x123456789y")[1:-1]) == 0x4B37


def strided() -> memoryview:
    """``123456789`` as a non-contiguous view: every second byte of a longer buffer."""
    view = memoryview(b"1a2b3c4d5e6f7g8h9i")[::2]
    assert not view.c_contiguous and view.tobytes() == CHECK_INPUT
    return view


def test_as_bytes_copies_only_a_non_contiguous_buffer() -> None:
    copied = as_bytes(strided())
    assert isinstance(copied, bytes) and copied == CHECK_INPUT
    viewed = as_bytes(bytearray(CHECK_INPUT))
    assert isinstance(viewed, memoryview) and viewed.format == "B"
    assert bytes(viewed) == CHECK_INPUT
    words = as_bytes(memoryview(b"\x01\x00\x02\x00").cast("H"))
    assert isinstance(words, memoryview) and list(words) == [1, 0, 2, 0]
    assert as_bytes(memoryview(b"")) == b""


@pytest.mark.parametrize("name", names())
def test_every_algorithm_takes_a_non_contiguous_buffer(name: str) -> None:
    algo = found(name)
    assert algo.compute(strided()) == algo.compute(CHECK_INPUT)


def test_architecture_worked_example_crcs() -> None:
    # Architecture design 3.6: CRC-16/MODBUS over address..payload, written low byte first.
    modbus = found("CRC-16/MODBUS")
    assert modbus.compute(bytes.fromhex("011002021C")) == 0x69BC
    assert modbus.compute(bytes.fromhex("012000")) == 0xC039
    assert modbus.compute(bytes.fromhex("7F2000")) == 0xD859


# ----- fast paths --------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("CRC-16/XMODEM", CrcHqx),
        ("CRC-16/IBM-3740", CrcHqx),
        ("CRC-16/GENIBUS", CrcHqx),
        ("CRC-16/SPI-FUJITSU", CrcHqx),
        ("CRC-32/ISO-HDLC", Crc32Reflected),
        ("CRC-32/JAMCRC", Crc32Reflected),
        ("CRC-16/KERMIT", Crc),
        ("CRC-32/BZIP2", Crc),
        ("CRC-16/MODBUS", Crc),
    ],
)
def test_fast_path_is_chosen_by_parameters(name: str, kind: type) -> None:
    algo = found(name)
    assert type(algo) is kind
    entry = CATALOGUE[name]
    assert type(crc_algorithm(entry.params)) is kind
    data = bytes(range(256)) * 3
    assert algo.compute(data) == table_crc(entry.params, data)


def test_fast_path_guards_every_parameter() -> None:
    # One parameter off the fast family each: the table engine must be used.
    assert type(crc_algorithm(params(16, 0x1021, 0, True, False, 0))) is Crc
    assert type(crc_algorithm(params(16, 0x1021, 0, False, True, 0))) is Crc
    assert type(crc_algorithm(params(16, 0x1023, 0, False, False, 0))) is Crc
    assert type(crc_algorithm(params(17, 0x1021, 0, False, False, 0))) is Crc
    assert type(crc_algorithm(params(32, 0x04C11DB7, 0, False, True, 0))) is Crc
    assert type(crc_algorithm(params(32, 0x04C11DB7, 0, True, False, 0))) is Crc
    assert type(crc_algorithm(params(32, 0x04C11DB5, 0, True, True, 0))) is Crc
    assert type(crc_algorithm(params(33, 0x04C11DB7, 0, True, True, 0))) is Crc


@pytest.mark.parametrize(
    ("args", "check"),
    [
        # CRC-16/MODBUS with the output not reflected: reflect(0x4B37, 16).
        ((16, 0x8005, 0xFFFF, True, False, 0), 0xECD2),
        ((12, 0x80F, 0, True, False, 0), 0x863),
    ],
)
def test_reflected_input_with_a_normal_output(args: tuple[int | bool, ...], check: int) -> None:
    # No catalogue entry has refin true and refout false: these vectors pin that branch.
    p = params(*args)
    assert table_crc(p, CHECK_INPUT) == check
    assert crc_algorithm(p).compute(CHECK_INPUT) == check
    assert crc_bitwise(p.width, p.poly, p.init, p.refin, p.refout, p.xorout,
                       CHECK_INPUT) == check  # fmt: skip


def test_fast_paths_take_any_init_and_xorout() -> None:
    # The reflected register starts from the reflected init: 1 becomes the top bit.
    assert crc_algorithm(params(32, 0x04C11DB7, 1, True, True, 0)).compute(b"") == 0x80000000
    p = params(32, 0x04C11DB7, 0x12345678, True, True, 0x0F0F0F0F)
    assert crc_algorithm(p).compute(CHECK_INPUT) == table_crc(p, CHECK_INPUT)
    p = params(16, 0x1021, 0x1234, False, False, 0x00FF)
    assert crc_algorithm(p).compute(CHECK_INPUT) == table_crc(p, CHECK_INPUT)


# ----- custom parameters -------------------------------------------------------------------
def test_custom_width_limits() -> None:
    assert MAX_CUSTOM_WIDTH == 64
    assert params(1, 1, 0, False, False, 0).width == 1
    assert params(64, 0x1B, 0, True, True, 0).width == 64
    assert codes(make_crc_params(0, 1, 0, False, False, 0)) == [("checksum.error.width", "width")]
    assert codes(make_crc_params(65, 1, 0, False, False, 0)) == [("checksum.error.width", "width")]
    got = make_crc_params(65, 1, 0, False, False, 0)
    assert isinstance(got, Rejected)
    assert got.issues[0].arguments() == {"value": "65", "max": "64"}


def test_custom_values_must_fit_the_width_and_the_poly_be_odd() -> None:
    assert codes(make_crc_params(8, 0x107, 0, False, False, 0)) == [
        ("checksum.error.range", "poly")
    ]
    assert codes(make_crc_params(8, 0x07, -1, False, False, 0x100)) == [
        ("checksum.error.range", "init"),
        ("checksum.error.range", "xorout"),
    ]
    assert codes(make_crc_params(8, 0x06, 0, False, False, 0)) == [
        ("checksum.error.poly_even", "poly")
    ]
    even = make_crc_params(8, 0x06, 0, False, False, 0)
    assert isinstance(even, Rejected) and even.issues[0].arguments() == {"value": "0x6"}
    assert codes(make_crc_params(8, -2, 0, False, False, 0)) == [("checksum.error.range", "poly")]
    assert params(8, 0xFF, 0xFF, False, False, 0xFF).init == 0xFF
    edge = make_crc_params(8, 0x07, 0x100, False, False, 0)
    assert isinstance(edge, Rejected)
    assert edge.issues[0].arguments() == {
        "field": "checksum.field.init",
        "value": "0x100",
        "width": "8",
    }


WRONG_TYPES = [8.0, None, "8", True]


@pytest.mark.parametrize("bad", WRONG_TYPES, ids=repr)
@pytest.mark.parametrize("field", ["width", "poly", "init", "xorout"])
def test_custom_numbers_of_the_wrong_type_are_refused(field: str, bad: object) -> None:
    args: dict[str, object] = {
        "width": 8,
        "poly": 0x07,
        "init": 0,
        "refin": False,
        "refout": False,
        "xorout": 0,
    }
    args[field] = bad
    assert codes(make_crc_params(**args)) == [("checksum.error.type", field)]  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [1, 0, None, "true", 1.0], ids=repr)
def test_custom_flags_must_be_bools(bad: object) -> None:
    got = make_crc_params(8, 0x07, 0, bad, bad, 0)  # type: ignore[arg-type]
    assert codes(got) == [("checksum.error.type", "refin"), ("checksum.error.type", "refout")]
    assert isinstance(got, Rejected) and got.issues[0].arguments() == {}


def test_every_wrong_type_is_reported_at_once() -> None:
    got = make_crc_params(None, 1.5, "0", 0, 1, True)  # type: ignore[arg-type]
    assert [path for _, path in codes(got)] == [
        "width",
        "poly",
        "init",
        "refin",
        "refout",
        "xorout",
    ]


def test_refused_values_are_shown_in_hex_and_cut() -> None:
    assert format_hex(0) == "0x0"
    assert format_hex(0x1FF) == "0x1FF"
    assert format_hex(-1) == "-0x1"
    assert format_hex((1 << 80) - 1) == "0x" + "F" * 20
    assert format_hex(1 << 80) == "0x1" + "0" * 19 + "..."
    huge = make_crc_params(8, 0x07, 1 << 10000, False, False, -0xAB)
    assert isinstance(huge, Rejected)
    assert [i.arguments() for i in huge.issues] == [
        {"field": "checksum.field.init", "value": "0x1" + "0" * 19 + "...", "width": "8"},
        {"field": "checksum.field.xorout", "value": "-0xAB", "width": "8"},
    ]


@pytest.mark.parametrize(
    "args",
    [
        (0, 1, 0, False, False, 0),
        (8, 0x100, 0, False, False, 0),
        (8, 0x07, 0x100, False, False, 0),
        (8, 0x07, 0, False, False, -1),
        (8, 0x06, 0, False, False, 0),
        (8, -1, 0, False, False, 0),
    ],
)
def test_params_constructor_guards_its_invariants(
    args: tuple[int, int, int, bool, bool, int],
) -> None:
    with pytest.raises(ValueError, match="CRC"):
        CrcParams(*args)


def test_reflect() -> None:
    assert reflect(0b0001, 4) == 0b1000
    assert reflect(0x01, 8) == 0x80
    assert reflect(0x8005, 16) == 0xA001
    assert reflect(0b1, 1) == 0b1
    assert CrcParams(5, 0x05, 0, False, False, 0).mask == 0x1F


# ----- names -------------------------------------------------------------------------------
def test_names_list_sums_then_catalogue() -> None:
    all_names = names()
    assert len(all_names) == len(set(all_names)) == len(SUMS) + 113
    assert all_names[: len(SUMS)] == (
        "SUM8",
        "SUM16",
        "XOR",
        "LRC",
        "RFC1071",
        "FLETCHER-16",
        "ADLER-32",
    )
    assert all_names[len(SUMS) :] == tuple(line.name for line in LINES)


def test_unknown_names_are_refused() -> None:
    assert isinstance(algorithm("TWOS-COMPLEMENT"), Rejected)  # LRC is the one name
    for bad in ("CRC-16/NOPE", "crc-16/modbus", "rfc1071", "RFC 1071"):
        got = algorithm(bad)
        assert codes(got) == [("checksum.error.unknown", "algorithm")]
        assert isinstance(got, Rejected) and got.issues[0].arguments() == {"name": bad}
        assert codes(catalogue_entry(bad)) == [("checksum.error.unknown", "algorithm")]
    entry = catalogue_entry("CRC-16/MODBUS")
    assert not isinstance(entry, Rejected) and entry.check == 0x4B37
    assert codes(catalogue_entry("SUM8")) == [("checksum.error.unknown", "algorithm")]


def test_an_empty_name_has_its_own_refusal() -> None:
    for got in (algorithm(""), catalogue_entry("")):
        assert codes(got) == [("checksum.error.empty", "algorithm")]
        assert isinstance(got, Rejected) and got.issues[0].arguments() == {}


def test_every_range_refusal_names_its_field() -> None:
    got = make_crc_params(4, 0x10, 0x10, False, False, 0x10)
    assert isinstance(got, Rejected)
    assert [(i.path, i.arguments()["field"]) for i in got.issues] == [
        ("poly", "checksum.field.poly"),
        ("init", "checksum.field.init"),
        ("xorout", "checksum.field.xorout"),
    ]


def test_a_refusal_needs_an_issue() -> None:
    with pytest.raises(ValueError, match="issue"):
        Rejected(())
    assert Rejected.of(Issue("a"), Issue("b")).issues == (Issue("a"), Issue("b"))


# ----- sums --------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "data", "value"),
    [
        ("SUM8", CHECK_INPUT, 0xDD),
        ("SUM16", CHECK_INPUT, 0x01DD),
        ("SUM16", b"\xff" * 258, 0x00FE),  # 258 * 255 = 0x100FE, modulo 65536
        ("XOR", CHECK_INPUT, 0x31),
        ("LRC", CHECK_INPUT, 0x23),
        ("LRC", bytes.fromhex("03003000 02337A"), 0x1E),  # Intel HEX :0300300002337A1E
        ("RFC1071", bytes.fromhex("0001f203f4f5f6f7"), 0x220D),  # RFC 1071 section 3
        ("RFC1071", bytes.fromhex("0001f203f4f5f6"), 0x2304),  # odd: padded with 00
        ("FLETCHER-16", b"abcde", 0xC8F0),
        ("FLETCHER-16", b"abcdef", 0x2057),
        ("FLETCHER-16", b"abcdefgh", 0x0627),
        ("FLETCHER-16", CHECK_INPUT, 0x1EDE),
        ("ADLER-32", b"Wikipedia", 0x11E60398),
        ("ADLER-32", CHECK_INPUT, 0x091E01DE),
    ],
)  # fmt: skip
def test_sum_vectors(name: str, data: bytes, value: int) -> None:
    assert found(name).compute(data) == value


@pytest.mark.parametrize(
    ("name", "width", "empty"),
    [
        ("SUM8", 8, 0),
        ("SUM16", 16, 0),
        ("XOR", 8, 0),
        ("LRC", 8, 0),
        ("RFC1071", 16, 0xFFFF),
        ("FLETCHER-16", 16, 0),
        ("ADLER-32", 32, 1),
    ],
)
def test_sum_widths_and_empty_input(name: str, width: int, empty: int) -> None:
    algo = found(name)
    assert (algo.name, algo.width, algo.size) == (name, width, width // 8)
    assert algo.compute(b"") == empty
    assert algo.compute(memoryview(b"")) == empty


def test_lrc_makes_the_byte_sum_zero_and_rfc1071_folds_carries() -> None:
    data = bytes(range(1, 200))
    assert (sum(data) + found("LRC").compute(data)) & 0xFF == 0
    # 0xFFFF + 0xFFFF = 0x1FFFE folds to 0xFFFF; its complement is 0.
    assert found("RFC1071").compute(b"\xff\xff\xff\xff") == 0
    # Many words: the carry folds more than once.
    assert found("RFC1071").compute(b"\xff\xfe" * 70000) == rfc1071_reference(b"\xff\xfe" * 70000)
    assert found("FLETCHER-16").compute(b"\xff" * 1000) == 0


# ----- input transforms --------------------------------------------------------------------
def test_reverse_words() -> None:
    assert reverse_words(b"12345678") == b"43218765"
    assert reverse_words(bytearray(b"1234"), 2) == b"2143"
    assert reverse_words(b"123", 1) == b"123"
    assert reverse_words(b"") == b""
    assert reverse_words(memoryview(b"abcdefgh"), 8) == b"hgfedcba"


def test_reverse_words_takes_a_non_contiguous_buffer() -> None:
    view = memoryview(b"1a2b3c4d")[::2]
    assert not view.c_contiguous
    assert reverse_words(view, 2) == b"2143"
    assert reverse_words(strided(), 3) == b"321654987"


def test_reverse_words_feeds_the_dad_crc() -> None:
    # DAD (Ex1800) frames: CRC-32/MPEG-2 over the frame with every 4-byte word reversed (as a
    # CRC unit that reads 32-bit little-endian words); device reference "12345678" -> FEFC54F9.
    data = reverse_words(b"12345678")
    assert isinstance(data, bytes)
    assert found("CRC-32/MPEG-2").compute(data) == 0xFEFC54F9
    assert found("CRC-32/MPEG-2").compute(b"12345678") != 0xFEFC54F9


def test_reverse_words_refusals() -> None:
    got = reverse_words(b"12345")
    assert codes(got) == [("checksum.error.word_length", "data")]
    assert isinstance(got, Rejected)
    assert got.issues[0].arguments() == {"length": "5", "word_size": "4"}
    assert codes(reverse_words(b"12", 0)) == [("checksum.error.word_size", "word_size")]
    zero = reverse_words(b"12", 0)
    assert isinstance(zero, Rejected) and zero.issues[0].arguments() == {"value": "0"}
    assert codes(reverse_words(b"", -1)) == [("checksum.error.word_size", "word_size")]


@pytest.mark.parametrize("bad", [*WRONG_TYPES, 4.0], ids=repr)
def test_reverse_words_refuses_a_word_size_of_the_wrong_type(bad: object) -> None:
    assert codes(reverse_words(b"1234", bad)) == [  # type: ignore[arg-type]
        ("checksum.error.type", "word_size")
    ]
