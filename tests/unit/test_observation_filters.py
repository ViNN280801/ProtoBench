"""The same compiled predicates work on live and archived exchange records."""

from __future__ import annotations

from dataclasses import replace
from typing import Never

import pytest

from protobench.application.exchange import FrameDecode, Record
from protobench.application.observation import Source
from protobench.application.observation_filters import (
    MAX_MASK_BYTES,
    MAX_QUERY,
    MAX_RULES,
    FilterError,
    Filters,
    Rule,
    field_value,
)
from protobench.domain.devices import ChannelKind

SOURCE = Source("s", "Probe", "Power Systems", "LX", "ABCD", "0123", "F12", "B", "P", "device")
RECORD = Record(
    "s", 1, 121, 240, ChannelKind.USB, "rx", b"\xab\x00\x7e", "device", "pc", 0, command_id="read"
)


@pytest.mark.parametrize("value", ["", "x", "-2", "1.0", "4294967296", "1" * 5000, "\u0660"])
def test_unknown_usb_report_size_is_not_an_empty_transfer(value: str) -> None:
    source = Source("s", "Mouse", origin="USBPcap", coverage="metadata")
    row = replace(RECORD, channel=ChannelKind.HID, raw=b"", args=(("length", value),))
    assert field_value("length", source, row) == ""
    assert Filters().compile()(source, row)
    assert not Filters(min_bytes=0).compile()(source, row)
    assert not Filters(max_bytes=0).compile()(source, row)
    assert not Filters(rules=(Rule("length", "0"),)).compile()(source, row)


def test_usb_report_size_does_not_override_ordinary_payload_lengths() -> None:
    source = Source("s", "Meter", origin="USBPcap")
    row = replace(RECORD, args=(("length", "7"),))
    assert field_value("length", source, row) == "3"
    assert Filters(max_bytes=3).compile()(source, row)
    assert not Filters(min_bytes=7).compile()(source, row)


def test_unknown_tcp_role_is_not_a_client() -> None:
    source = replace(SOURCE, origin="pcapng", protocol="TCP")
    record = replace(RECORD, channel=ChannelKind.TCP_CLIENT)
    assert field_value("channel", source, record) == "TCP"
    assert not Filters(channel=ChannelKind.TCP_CLIENT.value).compile()(source, record)
    assert Filters(rules=(Rule("channel", "TCP"),)).compile()(source, record)


def test_fields_search_includes_command_endpoint_and_decoded_values() -> None:
    from protobench.domain.receive import BlockValue

    block = BlockValue("v", "sample.v", "u8", 0, 1, 18, b"\x12", "V", True)
    row = replace(RECORD, peer="EP 0x81", delta=1250000, decoded=(block,))
    for term in ("READ", "EP 0x81", "sample.v", "18 V", "ABCD"):
        assert Filters(query=term, mode="fields").compile()(SOURCE, row)
    assert not Filters(query="sample.v", mode="fields").compile()(SOURCE, RECORD)
    assert field_value("delta", SOURCE, row) == "1.250"


def test_fields_fold_the_same_source_once_and_follow_source_changes() -> None:
    folds: list[str] = []

    class Counted(str):
        def casefold(self) -> str:
            folds.append(self)
            return super().casefold()

    source = replace(SOURCE, name=Counted("Meter"))
    other = replace(source, name="Stra\u00dfe")
    check = Filters(mode="fields", query="STRASSE").compile()
    for seq in range(64):
        assert not check(source, replace(RECORD, seq=seq))
    assert folds == ["Meter"]
    assert check(other, RECORD)
    assert not check(source, RECORD)


def test_fields_skip_numeric_conversions_when_looking_for_letters() -> None:
    class Unmeasured(bytes):
        def __len__(self) -> Never:
            raise AssertionError("A decimal length cannot contain this query")

    assert not Filters(mode="fields", query="signal").compile()(
        SOURCE, replace(RECORD, raw=Unmeasured(b"signal"))
    )


def test_fields_do_not_format_a_value_when_its_name_matches() -> None:
    from protobench.domain.receive import BlockValue

    class Unformatted(bytes):
        def __str__(self) -> Never:
            raise AssertionError("The field name already matched")

    block = BlockValue("signal", "reply.path", "bytes", 0, 1, Unformatted(b"x"), b"x", "mV")
    row = replace(RECORD, frames=(FrameDecode(None, False, (block,)),))
    for query in ("SIGNAL", "reply.PATH", "MV"):
        assert Filters(mode="fields", query=query).compile()(SOURCE, row)


def test_fields_preserve_cell_boundaries_and_compound_values() -> None:
    from protobench.domain.receive import BlockValue

    value = BlockValue("v", "sample.v", "u8", 0, 1, 18, b"\x12", "V", True)
    hidden = replace(value, path="not-visible")
    row = replace(
        RECORD,
        peer="left",
        local="right",
        args=(("label", "ok\0ok"), ("detail", "Stra\u00dfe")),
        decoded=(hidden,),
        frames=(FrameDecode("first", False, ()), FrameDecode("second", True, (value,))),
    )
    for term in ("label ok\0ok", "detail STRASSE", "second", "V sample.v 18 v", " "):
        assert Filters(mode="fields", query=term).compile()(SOURCE, row)
    for term in (
        "ProbePower",
        "left right",
        "left\0right",
        "leftright",
        "okdetail",
        "firstsecond",
        "secondsample",
        "not-visible",
        " read ",
        "ab 00 7e",
    ):
        assert not Filters(mode="fields", query=term).compile()(SOURCE, row)


def test_fields_keep_source_matches_subject_to_all_other_constraints() -> None:
    check = Filters(
        mode="fields", query="probe", errors_only=True, rules=(Rule("direction", "rx"),)
    ).compile()
    assert not check(SOURCE, RECORD)
    assert check(SOURCE, replace(RECORD, problem="crc"))
    assert not check(SOURCE, replace(RECORD, direction="tx", problem="crc"))


def test_fields_preserve_canonical_numeric_values_and_issue_position() -> None:
    source = Source("s", "Meter", origin="USBPcap", coverage="metadata")
    row = replace(RECORD, delta=-1_250_000, tx_ref=789, args=(("length", "00042"),))
    for term in ("-1.250", "789", "42"):
        assert Filters(mode="fields", query=term).compile()(source, row)
    with pytest.raises(FilterError) as error:
        Filters(mode="fields", query="\u00df" * (MAX_QUERY + 1)).compile()
    assert error.value.position == MAX_QUERY + 1


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", True),
        ("   ", True),
        (" ab007E ", True),
        ("\tAB 00\n7e", True),
        ("ab ?0 7?", True),
        ("?b??7E", True),
        ("?? ?? ??", True),
        ("?? ?? ?? ??", False),
        ("a? 7?", False),
        ("ab 0?", True),
        ("b0", False),
        ("b?", False),
        ("AA", False),
    ],
)
def test_hex_search_is_byte_aligned(query: str, expected: bool) -> None:
    check = Filters(query=query, mode="hex").compile()
    assert check(SOURCE, RECORD) is expected


def test_mask_missing_a_required_byte_sequence_skips_per_byte_iteration() -> None:
    class NoIteration(bytes):
        def __iter__(self) -> Never:
            raise AssertionError("A missing literal can be ruled out without iterating")

    check = Filters(query="54 4? 4d 50", mode="hex").compile()
    raw = NoIteration(b"TEM_P" * 1024)
    assert not check(SOURCE, replace(RECORD, raw=raw))


def test_masked_search_preserves_partial_overlaps_and_has_bounded_width() -> None:
    check = Filters(query="a? ?? b1", mode="hex").compile()
    assert check(SOURCE, replace(RECORD, raw=b"\xa2\xa3\x00\xb1"))
    mask = "??" * (MAX_MASK_BYTES - 1) + "f?"
    check = Filters(query=mask, mode="hex").compile()
    data = bytes(100_000)
    assert not check(SOURCE, replace(RECORD, raw=data))
    assert check(SOURCE, replace(RECORD, raw=data + b"\xff"))
    assert not check(SOURCE, RECORD)


@pytest.mark.parametrize(
    ("query", "position"),
    [
        ("Z1", 1),
        (" AB 0g", 6),
        ("A B", 2),
        ("AB\nF", 4),
        ("0x01", 2),
        ("0\u0660", 2),
        ("aa" * (MAX_QUERY // 2 + 1), MAX_QUERY + 1),
        ("??" * (MAX_MASK_BYTES + 1), MAX_MASK_BYTES * 2 + 1),
    ],
)
def test_hex_error_points_into_original_text(query: str, position: int) -> None:
    with pytest.raises(FilterError) as error:
        Filters(query=query, mode="hex").compile()
    assert error.value.position == position


def test_text_casefold_does_not_join_bytes_across_invalid_utf8_or_packet_boundaries() -> None:
    text = "Stra\u00dfe \u0394".encode()
    check = Filters(query="STRASSE \u03b4").compile()
    assert check(SOURCE, replace(RECORD, raw=b"\xff" + text + b"\xf0"))
    assert not check(SOURCE, replace(RECORD, raw=b"stra\xffsse " + text[-2:]))
    assert not check(SOURCE, replace(RECORD, raw=text[:-2]))
    assert not check(SOURCE, replace(RECORD, raw=text[-2:]))
    assert check(SOURCE, replace(RECORD, raw=bytes(65531) + text + bytes(65536)))
    assert not check(SOURCE, replace(RECORD, raw=bytes(150_000)))
    assert not Filters(query=" ").compile()(SOURCE, RECORD)


def test_metadata_and_inclusive_time_and_size_bounds_are_conjunctive() -> None:
    check = Filters(
        manufacturer="WER sys",
        channel="usb",
        direction="rx",
        after_ns=240,
        before_ns=240,
        min_bytes=3,
        max_bytes=3,
    ).compile()
    assert check(SOURCE, RECORD)
    for other in (
        replace(RECORD, wall_ns=239),
        replace(RECORD, wall_ns=241),
        replace(RECORD, raw=b"12"),
        replace(RECORD, raw=b"1234"),
        replace(RECORD, channel=ChannelKind.HID),
        replace(RECORD, direction="tx"),
    ):
        assert not check(SOURCE, other)
    unknown = replace(SOURCE, manufacturer="")
    assert not check(unknown, RECORD)
    check = Filters(manufacturer="?").compile()
    assert check(unknown, RECORD)
    assert not check(SOURCE, RECORD)
    assert Filters().compile()(unknown, RECORD)


def test_error_filter_includes_transport_and_frame_errors() -> None:
    check = Filters(errors_only=True).compile()
    event = replace(RECORD, direction="event", error=True, event="monitor.timeout", raw=b"")
    assert check(SOURCE, event)
    assert check(SOURCE, replace(RECORD, problem="crc"))
    assert check(SOURCE, replace(RECORD, frames=(FrameDecode(None, False, (), "crc"),)))
    assert not check(SOURCE, RECORD)
    assert Filters(direction="event", max_bytes=0).compile()(SOURCE, event)
    assert not Filters(direction="event").compile()(SOURCE, RECORD)


def test_context_menu_and_exact_rules_share_the_same_field_values() -> None:
    expected = dict(
        name="Probe",
        manufacturer="Power Systems",
        model="LX",
        vid="ABCD",
        pid="0123",
        serial="F12",
        address="B",
        protocol="P",
        command="read",
        length="3",
        direction="rx",
        channel="usb",
        event="",
        peer="device",
        local="pc",
        tx_ref="0",
        data="AB 00 7E",
    )
    for field, value in expected.items():
        assert field_value(field, SOURCE, RECORD) == value
        assert Filters(rules=(Rule(field, value),)).compile()(SOURCE, RECORD)
        assert not Filters(rules=(Rule(field, value, True),)).compile()(SOURCE, RECORD)
    empty = replace(RECORD, tx_ref=None, command_id=None)
    assert field_value("tx_ref", SOURCE, empty) == field_value("command", SOURCE, empty) == ""
    with pytest.raises(FilterError):
        field_value("unknown", SOURCE, empty)


def test_allow_any_in_one_group_and_veto_independently_in_each_group() -> None:
    check = Filters(
        rules=(
            Rule("channel", "usb"),
            Rule("channel", "hid"),
            Rule("direction", "rx"),
            Rule("direction", "tx"),
            Rule("direction", "tx", True),
            Rule("peer", "blocked", True),
        )
    ).compile()
    assert check(SOURCE, RECORD)
    assert check(SOURCE, replace(RECORD, channel=ChannelKind.HID))
    assert not check(SOURCE, replace(RECORD, channel=ChannelKind.UDP))
    assert not check(SOURCE, replace(RECORD, direction="tx"))
    assert not check(SOURCE, replace(RECORD, peer="blocked"))


@pytest.mark.parametrize(
    "spec",
    [
        Filters(mode="invalid"),
        Filters(direction="in"),
        Filters(channel="unknown"),
        Filters(after_ns=2, before_ns=1),
        Filters(min_bytes=3, max_bytes=2),
        Filters(min_bytes=-1),
        Filters(max_bytes=-1),
        Filters(query="a" * (MAX_QUERY + 1)),
        Filters(rules=(Rule("not-a-field", "x"),)),
        Filters(rules=(Rule("peer", "x"),) * (MAX_RULES + 1)),
    ],
)
def test_invalid_filter_is_rejected_before_any_records_are_read(spec: Filters) -> None:
    with pytest.raises(FilterError) as error:
        spec.compile()
    assert error.value.position >= 1
