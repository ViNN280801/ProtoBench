"""Property checks for untrusted filter strings and byte masks."""

from __future__ import annotations

from hypothesis import example, given, strategies as st

from protobench.application.exchange import Record
from protobench.application.observation import Source
from protobench.application.observation_filters import FIELDS, FilterError, Filters, field_value
from protobench.domain.devices import ChannelKind

SOURCE = Source("s", "probe")


@given(st.one_of(st.text(max_size=32), st.integers(-100, 2**33).map(str)))
@example("4294967295")
@example("4294967296")
def test_usb_report_length_cannot_supply_searchable_bytes(value: str) -> None:
    source = Source("s", "Mouse", origin="USBPcap", coverage="metadata")
    row = Record("s", 1, 2, 3, ChannelKind.HID, "rx", args=(("length", value),))
    size = field_value("length", source, row)
    assert not Filters(query="??", mode="hex").compile()(source, row)
    if size:
        n = int(size)
        assert 0 <= n <= 0xFFFFFFFF
        assert Filters(min_bytes=n, max_bytes=n).compile()(source, row)
    else:
        assert not Filters(min_bytes=0).compile()(source, row)


@given(
    st.text(max_size=32),
    st.text(max_size=32),
    st.text(max_size=16),
    st.integers(-(2**63), 2**63 - 1),
)
@example("Stra\u00dfe", "abc", "strasse", -1_250_000)
@example("a\0b", "c", "b\0c", 0)
@example("x", "y", "-1.250", -1_250_000)
def test_fields_search_agrees_with_canonical_cells(
    name: str, peer: str, query: str, delta: int
) -> None:
    source = Source("s", name, manufacturer="Acme", protocol="TCP", origin="pcapng")
    row = Record(
        "s", 1, 2, 3, ChannelKind.TCP_CLIENT, "rx", b"abc", peer, "local", 1234, delta=delta
    )
    for term in (query, name, peer, query + peer, str(delta), "tcp_client"):
        needle = term.casefold()
        expected = any(
            needle in field_value(key, source, row).casefold() for key in FIELDS if key != "data"
        )
        assert Filters(query=term, mode="fields").compile()(source, row) == expected


@given(
    st.text(max_size=12),
    st.text(max_size=12),
    st.one_of(st.text(max_size=32), st.binary(max_size=32), st.floats(), st.booleans()),
    st.text(max_size=12),
    st.text(max_size=24),
)
@example("v", "x.y", "A B", "mV", "y A B m")
@example("v", "", b"\0", "", " ")
@example("v", "x.y", "x\ty", "V", "x\ty")
def test_fields_match_the_formatted_decode(
    name: str, path: str, value: str | bytes | float | bool, unit: str, query: str
) -> None:
    from protobench.domain.receive import BlockValue

    block = BlockValue(name, path, "field", 0, 1, value, b"x", unit or None)
    row = Record("s", 1, 2, 3, ChannelKind.USB, "rx", b"x", decoded=(block,))
    cells = [field_value(key, SOURCE, row) for key in FIELDS if key != "data"]
    cells.append(f"{name} {path} {str(value)} {unit}")
    text = str(value)
    for term in (query, name, path, text, unit, f"{path} {text}", f"{text} {unit}"):
        expected = any(term.casefold() in cell.casefold() for cell in cells)
        assert Filters(mode="fields", query=term).compile()(SOURCE, row) == expected


def check(spec: Filters, raw: bytes) -> bool:
    return spec.compile()(SOURCE, Record("s", 1, 2, 3, ChannelKind.USB, "rx", raw))


@given(st.text(max_size=150), st.binary(max_size=150))
def test_query_errors_are_local_and_text_matches_folded_unicode(query: str, raw: bytes) -> None:
    decoded = raw.decode("utf-8", "surrogateescape").casefold()
    assert check(Filters(query=query), raw) == (query.casefold() in decoded)
    try:
        result = check(Filters(query=query, mode="hex"), raw)
    except FilterError as error:
        assert 1 <= error.position <= len(query)
    else:
        assert isinstance(result, bool)


@given(
    st.lists(st.text(alphabet="0123456789abcdef???", min_size=2, max_size=2), max_size=12),
    st.binary(max_size=120),
)
@example(["a?", "??", "Ab"], b"\xab\xaa\xcd\xab")
@example(["54", "4?", "4d", "50"], b"TxMPTEMP")
@example(["54", "4?", "4d", "50"], b"TxMP")
@example(["54", "4?", "4d", "50"], b"TEXP")
@example(["?1", "ff", "ff", "3?"], b"\x01\xff\xff\xff\x31\xff\xff\x30")
@example(["ff", "ff", "?1"], b"\xff\xff\xff\x01")
@example(["bc"], b"\xab\xcd")
def test_hex_search_agrees_with_a_byte_aligned_reference(pairs: list[str], raw: bytes) -> None:
    pattern = "".join(pairs).lower()
    data = raw.hex()
    expected = any(
        all(digit == "?" or digit == data[start + i] for i, digit in enumerate(pattern))
        for start in range(0, len(data) - len(pattern) + 1, 2)
    )
    for delimiter in ("", " \t"):
        assert check(Filters(query=delimiter.join(pairs), mode="hex"), raw) == expected
