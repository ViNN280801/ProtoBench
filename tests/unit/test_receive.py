"""Receive boundaries. HDLC substitution is RFC 1662 section 4.2."""

from dataclasses import replace
from functools import partial
from protobench import lazy

import pytest

from protobench.domain.model.layout import Const, Length, Payload, SpanRange
from protobench.domain.model.protocol import Escaping, Receive, Settings
from protobench.domain.model.types import Invalid
from protobench.domain.receive import Deframer, ReceivePlan, validate_receive
from protobench.infrastructure.receive_regex import compile_pattern

pytestmark = pytest.mark.unit

HDLC = Escaping(True, "hdlc")
FIXED = Receive("fixed", size=2)
LENGTH = Receive("length", offset=0, size=1)
TERM = Receive("terminator", terminator=b"\r\n")


PLAIN = Escaping()


def reader(rx: Receive, escape: Escaping = PLAIN, *, message: bool = False) -> Deframer:
    return Deframer(ReceivePlan(Settings(receive=rx, escaping=escape), message=message))


@pytest.mark.parametrize("rx", [FIXED, LENGTH])
def test_arbitrary_cuts_across_two_escaped_frames(rx: Receive) -> None:
    wire = b"\x02}^" * 2
    for cut_mask in range(32):
        d = reader(rx, HDLC)
        start = 0
        events = []
        for end in range(1, len(wire) + 1):
            if end == len(wire) or cut_mask & (1 << (end - 1)):
                events.extend(d.feed(wire[start:end], 1))
                start = end
        assert [(f.wire, f.logical, f.t_ns, f.problem) for f in events] == [
            (b"\x02}^", b"\x02~", 1, None)
        ] * 2
        assert not d.finish(2) and d.errors == 0


def test_split_escape_in_length_and_overlapping_preamble() -> None:
    d = reader(LENGTH, Escaping(True, "custom", escape=125, set=b"~}\x02", xor=32))
    assert not d.feed(b"}", 0)
    assert not d.feed(b'"}', 1)
    assert d.feed(b"^", 2)[0].logical == b"\2~"
    d = reader(Receive("fixed", size=5, sync=b"aaab"))
    assert not d.feed(b"noiseaaaa", 0)
    assert d.feed(b"bx", 1)[0].wire == b"aaabx"


@pytest.mark.parametrize("rx", [FIXED, LENGTH])
def test_limit_pending_and_resync(rx: Receive) -> None:
    d = reader(replace(rx, max_frame=2, sync=b"\x02"), HDLC)
    bad, good = d.feed(b"\x02}^\x02X", 0)
    assert bad.problem and bad.wire == b"\x02}" and good.logical == b"\x02X"
    assert d.errors == 1
    d = reader(rx, HDLC)
    assert not d.feed(b"\x02}", 0)
    assert d.finish(2)[0].problem
    bad, good = d.feed(b"\x02}*\x02A", 3)
    assert bad.problem and good.logical == b"\x02A" and d.errors == 2


@pytest.mark.parametrize(
    ("rx", "data"),
    [
        (Receive("length", offset=1, size=2, byte_order="little", adjust=3), b"X\1\0a"),
        (Receive("length", offset=0, size=4, adjust=-1), b"\0\0\0\5"),
        (Receive("length", offset=0, size=1, encoding="decimal", width=4), b"0005x"),
        (Receive("length", offset=0, size=1, encoding="hex_lower", width=2), b"0a12345678"),
        (Receive("length", offset=0, size=1, encoding="hex_upper", width=2), b"0A12345678"),
    ],
)
def test_complete_length_only(rx: Receive, data: bytes) -> None:
    d = reader(rx)
    assert not d.feed(data[:-1], 1)
    assert d.feed(data[-1:], 2)[0].logical == data


@pytest.mark.parametrize("data", [b"000", b"002", b"256", b"-03", b"1_2", b" 03", b"123"])
def test_length_bad_digits_overflow_or_impossible_target(data: bytes) -> None:
    d = reader(Receive("length", max_frame=10, offset=0, size=1, encoding="decimal", width=3))
    bad, good = d.feed(data + b"003", 0)
    assert bad.problem and good.logical == b"003"


def test_logical_range_and_undecidable_length() -> None:
    blocks = (
        Const("prefix", b"~"),
        Length("length", SpanRange("prefix", "suffix"), 1),
        Payload("body"),
        Const("suffix", b"}"),
    )
    settings = Settings(receive=Receive("length", offset=1, size=1), escaping=HDLC)
    plan = ReceivePlan(settings, blocks)
    frame = Deframer(plan).feed(b"~\4}^}", 1)[0]
    assert frame.logical == b"~\4~}" and not frame.problem
    assert validate_receive(replace(settings, receive=replace(settings.receive, offset=2)), blocks)
    assert validate_receive(
        replace(settings, escaping=replace(HDLC, range=SpanRange("x", "y"))), blocks
    )


def test_wire_markers_are_included_and_overflow_tail_not_a_frame() -> None:
    d = reader(replace(TERM, max_frame=4), HDLC)
    assert not d.feed(b"}^\r", 1)
    f, bad, good = d.feed(b"\nABC\r\nX\r\n", 2)
    assert f.logical == b"~\r\n" and bad.problem and good.wire == b"X\r\n"
    d = reader(Receive("start_end", start=b"AB", terminator=b"yyz"))
    assert not d.feed(b"junkA", 0)
    assert d.feed(b"ABXyyyz", 0)[0].wire == b"ABXyyyz"


@pytest.mark.parametrize("mode", ["none", "idle"])
def test_idle_is_monotonic_and_empty_reads_do_not_reset_it(mode: str) -> None:
    d = reader(Receive(mode, gap_ms=1))
    assert not d.feed(b"a", 0)
    assert not d.feed(b"", 900000)
    assert d.feed(b"b", 1000000)[0].logical == b"a"
    assert not d.poll(1999999)
    assert d.poll(2000000)[0].wire == b"b"
    assert not d.poll(3000000)


def test_message_boundaries_only_in_none_and_clear_after_overflow() -> None:
    d = reader(Receive("none", max_frame=2), message=True)
    assert d.feed(b"abc", 0)[0].problem
    assert d.feed(b"xy", 1)[0].wire == b"xy"
    assert d.feed(b"", 2)[0].wire == b""
    assert not reader(TERM, message=True).feed(b"XY", 0)


@pytest.mark.parametrize(
    "rx",
    [
        Receive("unknown"),
        Receive(max_frame=65537),
        Receive(max_frame=0),
        Receive(sync=b""),
        Receive("fixed", size=True),
        Receive("fixed", size=0),
        Receive("length", offset=-1, size=2),
        Receive("length", offset=0, size=3),
        Receive("length", offset=0, size=2, encoding="hex_upper"),
        Receive("idle", gap_ms=0),
        Receive("terminator"),
        Receive("start_end", terminator=b"x"),
        Receive("regex", pattern="", timeout_ms=1),
        Receive("regex", pattern="x", timeout_ms=0),
    ],
)
def test_refuse_incomplete_settings(rx: Receive) -> None:
    assert validate_receive(Settings(receive=rx))
    with pytest.raises(Invalid):
        reader(rx)


@pytest.mark.parametrize(
    "pattern", ["", "(", "a*", "(?:abc)?", "(?R)", "a{999999999}", "(a{300}){300}", "x" * 1025]
)
def test_refuse_unsafe_or_empty_regex(pattern: str) -> None:
    with pytest.raises(Invalid):
        compile_pattern(pattern, 5, load=lazy.load)


def test_regex_binary_prefix_and_cumulative_budget() -> None:
    settings = Settings(receive=Receive("regex", pattern=r"\r\n", timeout_ms=100))
    d = Deframer(ReceivePlan(settings, compiler=partial(compile_pattern, load=lazy.load)))
    assert not d.feed(b"\xff\r", 1)
    assert [f.wire for f in d.feed(b"\nx\r\n", 2)] == [b"\xff\r\n", b"x\r\n"]
    costly = compile_pattern("(a+)+$", 1, load=lazy.load)
    with pytest.raises(TimeoutError):
        costly(b"a" * 4096 + b"b", 0.001)
    settings = Settings(receive=Receive("regex", pattern=r"a+b", timeout_ms=1))
    d = Deframer(ReceivePlan(settings, compiler=partial(compile_pattern, load=lazy.load)))
    assert d.feed(b"a" * 65536, 0)[0].problem and d.stopped
    assert not d.feed(b"b", 1)


def test_start_and_end_are_distinct_occurrences_even_when_identical() -> None:
    d = reader(Receive("start_end", start=b"~", terminator=b"~"))
    assert not d.feed(b"junk~x", 1)
    assert [f.wire for f in d.feed(b"~~y~", 2)] == [b"~x~", b"~y~"]
    d = reader(Receive("start_end", sync=b"XY", start=b"Y", terminator=b"Y"))
    assert [f.wire for f in d.feed(b"XYY!Y", 1)] == [b"XYY!Y"]


def test_combined_sync_and_start_fit_frame_and_sync_cannot_match_partially() -> None:
    with pytest.raises(Invalid):
        reader(Receive("start_end", sync=b"ab", start=b">", terminator=b"!", max_frame=3))
    with pytest.raises(Invalid):
        reader(Receive("fixed", sync=b"ab", size=1))
    d = reader(Receive("length", sync=b"\1x", offset=0, size=1))
    (bad,) = d.feed(b"\1x", 1)
    assert bad.problem and not bad.matches and bad.wire == b"\1x"
    d = reader(Receive("terminator", sync=b"A!B", terminator=b"!"))
    assert d.feed(b"A!Bx!", 1)[0].wire == b"A!Bx!"


@pytest.mark.parametrize("rx", [replace(FIXED, size=3), LENGTH])
def test_overflow_discards_pair_and_remaining_logical_bytes_without_sync(rx: Receive) -> None:
    d = reader(replace(rx, max_frame=3), HDLC)
    (bad,) = d.feed(b"\3}^", 0)
    assert bad.problem and bad.wire == b"\3}^"
    assert not d.feed(b"}", 1)
    (good,) = d.feed(b"^\3ok", 2)
    assert good.matches and good.logical == b"\3ok"
    bad, good = d.feed(b"\3x}^\3ok", 3)
    assert bad.problem and good.logical == b"\3ok" and d.errors == 2


def test_wire_mode_overflow_and_partial_sync() -> None:
    d = reader(Receive("none", gap_ms=1, max_frame=2, sync=b"ab"))
    assert not d.feed(b"xaaa", 0)
    (bad,) = d.poll(1000000)
    assert bad.problem and bad.wire == b"a"
    (bad,) = d.feed(b"ab123", 2000000)
    assert bad.problem and not d.poll(3000000)
    d = reader(Receive("none", sync=b"ab"), message=True)
    assert not d.feed(b"junk", 0)
    assert d.feed(b"a", 1)[0].problem
    assert d.feed(b"ab", 2)[0].matches
    d = reader(TERM, HDLC)
    assert d.feed(b"}?\r\n", 3)[0].problem


def test_regex_character_classes_and_zero_width_runtime() -> None:
    match = compile_pattern(r"[(){}?+]", 10, load=lazy.load)
    assert match(b"abc{", 0.01)
    settings = Settings(receive=Receive("regex", pattern=r"(?=b)", timeout_ms=50))
    d = Deframer(ReceivePlan(settings, compiler=partial(compile_pattern, load=lazy.load)))
    assert d.feed(b"b", 0)[0].problem and d.stopped
    with pytest.raises(Invalid):
        ReceivePlan(settings)
    for pattern in (
        ")",
        "a{e<=3}",
        "a{1,2,3}",
        "(" * 33 + "a" + ")" * 33,
        "(?ix)abc",
        r"a{4}+",
        "a" * 1024,
    ):
        if pattern in (r"a{4}+", "a" * 1024):
            compile_pattern(pattern, 100, load=lazy.load)
        else:
            with pytest.raises(Invalid):
                compile_pattern(pattern, 100, load=lazy.load)


def test_logical_length_rejects_missing_suffix_and_restarts_on_next_sync() -> None:
    blocks = (
        Const("prefix", b"~"),
        Length("n", SpanRange("prefix", "suffix"), 1),
        Payload("x"),
        Const("suffix", b"$"),
    )
    settings = Settings(receive=Receive("length", offset=1, size=1, sync=b"~"), escaping=HDLC)
    bad, good = Deframer(ReceivePlan(settings, blocks)).feed(b"~\2junk~\3$", 0)
    assert bad.problem and good.matches


def test_boundary_inside_preamble_and_overflow_discard_to_terminator() -> None:
    d = reader(Receive("fixed", sync=b"ok", size=2))
    assert d.feed(b"ok", 1)[0].matches
    d = reader(Receive("fixed", max_frame=2, sync=b"q}", size=2), HDLC)
    assert d.feed(b"q}", 1)[0].problem
    d = reader(Receive("terminator", terminator=b"!", max_frame=3))
    bad, good = d.feed(b"badjunk!ok!", 1)
    assert bad.problem and good.wire == b"ok!"


def test_regex_compilation_and_total_search_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from protobench.domain.receive import stream

    timer = iter((1, 40_000_001, 70_000_000, 110_000_000))
    monkeypatch.setattr(stream, "thread_time_ns", lambda: next(timer))
    settings = Settings(receive=Receive("regex", timeout_ms=70, pattern="Z", sync=b"XY"))
    d = Deframer(ReceivePlan(settings, compiler=partial(compile_pattern, load=lazy.load)))
    assert not d.feed(b"XY", 1)
    assert d.feed(b"a", 2)[0].problem and d.stopped


@pytest.mark.parametrize("rx", [replace(FIXED, size=4), LENGTH])
def test_malformed_pair_is_not_a_boundary_within_known_frame(rx: Receive) -> None:
    d = reader(rx, HDLC)
    bad, good = d.feed(b"\4}*ab\4xyz", 1)
    assert bad.problem and good.logical == b"\4xyz"


def test_full_cap_overlapping_marker_is_precomputed_once_for_all_peers() -> None:
    marker = b"a" * 65534 + b"b"
    plan = ReceivePlan(Settings(receive=Receive("terminator", terminator=marker)))
    left, right = Deframer(plan), Deframer(plan)
    assert left._end._marker is right._end._marker
    assert not left.feed(b"xa", 1)
    assert right.feed(b"y" + marker, 2)[0].wire == b"y" + marker
    assert left.feed(marker[1:], 3)[0].wire == b"x" + marker


def test_overrun_inside_length_fails_closed_without_sync() -> None:
    d = reader(Receive("length", max_frame=2, offset=0, size=2), HDLC)
    (bad,) = d.feed(b"\0}^\0\2", 0)
    assert bad.problem and d.stopped and not d.feed(b"\0\2", 1)


def test_regex_oversize_packet_seeks_the_next_sync() -> None:
    settings = Settings(
        receive=Receive("regex", sync=b"X", pattern="!", max_frame=3, timeout_ms=100)
    )
    plan = ReceivePlan(settings, compiler=partial(compile_pattern, load=lazy.load))
    for data in (b"XabXy!", b"XabmoreXy!"):
        d = Deframer(plan)
        bad, good = d.feed(data, 1)
        assert bad.problem and bad.problem.code == "receive.error.limit"
        assert good.matches and good.wire == b"Xy!" and d.errors == 1


DLE = Escaping(True, "dle")
STX = b"\x10\x02"
ETX = b"\x10\x03"
DLE_BLOCKS = (Const("prefix", STX), Payload("body"), Const("suffix", ETX))
DLE_RX = Receive("start_end", start=STX, terminator=ETX)


@pytest.mark.parametrize("rx", [DLE_RX, Receive("terminator", terminator=ETX, sync=STX)])
@pytest.mark.parametrize("layout", [True, False])
def test_dle_body_contains_end_marker_at_every_cut(rx: Receive, layout: bool) -> None:
    plan = ReceivePlan(Settings(receive=rx, escaping=DLE), DLE_BLOCKS if layout else None)
    wire = STX + b"\x10\x10\x03" + ETX
    logical = STX + ETX + ETX
    for mask in range(1 << (len(wire) - 1)):
        d = Deframer(plan)
        start = 0
        for end in range(1, len(wire)):
            if mask & (1 << (end - 1)):
                assert not d.feed(wire[start:end], 0)
                start = end
        first, second = d.feed(wire[start:] + wire, 1)
        for f in (first, second):
            assert f.wire == wire and f.logical == logical and f.matches
        assert d.at_boundary and not d.errors


def test_dle_markers_without_blocks_are_literal() -> None:
    d = reader(DLE_RX, DLE)
    (frame,) = d.feed(STX + b"A" + ETX, 0)
    assert frame.matches and frame.logical == frame.wire == STX + b"A" + ETX


@pytest.mark.parametrize("cap", [4, 5, 6])
def test_overflow_discards_through_real_dle_end(cap: int) -> None:
    d = reader(Receive("terminator", terminator=ETX, max_frame=cap), DLE)
    wire = b"abcX\x10\x10\x03" + ETX
    bad, good = d.feed(wire + b"x" + ETX, 0)
    assert bad.problem and bad.problem.code == "receive.error.limit"
    assert bad.wire == wire[:cap] and not bad.matches
    assert good.matches and good.logical == b"x" + ETX and d.errors == 1


def test_explicit_range_ignores_literal_escape_before_stuffed_body() -> None:
    rx = Receive("terminator", terminator=ETX)
    blocks = (Const("head", b"\x10"), Payload("x"), Const("end", ETX))
    settings = Settings(receive=rx, escaping=replace(DLE, range=SpanRange("x", "x")))
    d = Deframer(ReceivePlan(settings, blocks))
    (f,) = d.feed(b"\x10\x10\x10\x03" + ETX, 0)
    assert f.matches and f.logical == b"\x10" + ETX + ETX


def test_hdlc_substitute_cannot_start_overlapping_terminator() -> None:
    d = reader(Receive("terminator", terminator=b"^^"), HDLC)
    (f,) = d.feed(b"}^^^", 0)
    assert f.matches and f.logical == b"~^^" and f.wire == b"}^^^"


def test_slip_unknown_substitute_rejected_before_next_valid_frame() -> None:
    # RFC 1055 wire codes. The receive policy rejects unknown substitutions.
    d = reader(Receive("terminator", terminator=b"\xc0"), Escaping(True, "slip"))
    assert not d.feed(b"\xdb", 0)
    bad, good = d.feed(b"\x01\xc0\xdb\xdc\xc0", 1)
    assert bad.problem and bad.problem.code == "escape.error.substitute"
    assert not bad.matches and bad.wire == b"\xdb\x01\xc0"
    assert good.matches and good.logical == b"\xc0\xc0" and d.errors == 1


def test_literal_escape_after_selected_body_is_not_an_escape_introducer() -> None:
    settings = Settings(
        receive=Receive("terminator", terminator=ETX),
        escaping=replace(DLE, range=SpanRange("body", "body")),
    )
    blocks = (Payload("body"), Const("tail", b"\x10"), Const("suffix", ETX))
    d = Deframer(ReceivePlan(settings, blocks))
    (f,) = d.feed(b"A\x10" + ETX, 0)
    assert f.matches and f.logical == b"A\x10" + ETX


def test_sync_can_end_inside_selected_escape_pair() -> None:
    settings = Settings(
        receive=replace(DLE_RX, sync=STX + b"\x10"),
        escaping=DLE,
    )
    d = Deframer(ReceivePlan(settings, DLE_BLOCKS))
    assert not d.feed(b"\x10" + STX + b"\x10", 0)
    (f,) = d.feed(ETX + ETX, 1)
    assert f.matches and f.logical == STX + ETX + ETX


def test_extra_literal_after_selected_body_does_not_end_body_early() -> None:
    settings = Settings(
        receive=Receive("terminator", terminator=ETX),
        escaping=replace(DLE, range=SpanRange("body", "body")),
    )
    blocks = (Payload("body"), Const("tail", b"X"), Const("suffix", ETX))
    d = Deframer(ReceivePlan(settings, blocks))
    (f,) = d.feed(b"\x10" + ETX + b"X" + ETX, 0)
    assert f.matches and f.logical == ETX + b"X" + ETX


def test_dle_overlap_fallback_skips_candidate_inside_previous_pair() -> None:
    marker = b"\x10\x10\x03"
    d = reader(Receive("terminator", terminator=marker), DLE)
    assert not d.feed(b"\x10\x10\x10\x03", 0)
    (f,) = d.feed(marker, 1)
    assert f.problem and f.problem.code == "escape.error.substitute"
    assert f.wire == b"\x10\x10\x10\x03" + marker


def test_literal_field_before_end_marker_can_hold_an_escape_byte() -> None:
    from protobench.domain.model.layout import Field

    settings = Settings(
        receive=Receive("terminator", terminator=ETX),
        escaping=replace(DLE, range=SpanRange("body", "body")),
    )
    blocks = (Payload("body"), Field("tail", "u8"), Const("suffix", ETX))
    (f,) = Deframer(ReceivePlan(settings, blocks)).feed(b"A\x10" + ETX, 0)
    assert f.matches and f.blocks[1].value == 16


def test_fixed_stuffed_body_then_unstuffed_field_and_marker() -> None:
    from protobench.domain.model.layout import Field

    settings = Settings(
        receive=Receive("terminator", terminator=ETX),
        escaping=replace(DLE, range=SpanRange("body", "body")),
    )
    blocks = (Field("body", "u16"), Field("tail", "u8"), Const("suffix", ETX))
    d = Deframer(ReceivePlan(settings, blocks))
    (f,) = d.feed(b"\x10" + ETX + b"\x10" + ETX, 0)
    assert f.matches and f.logical == ETX + b"\x10" + ETX


@pytest.mark.parametrize("body", [b"", ETX, b"B" + ETX, b"A", b"\x10"])
def test_literal_trailer_must_fit_and_match_before_accepting_dle_marker(body: bytes) -> None:
    settings = Settings(
        receive=Receive("terminator", terminator=ETX),
        escaping=replace(DLE, range=SpanRange("body", "body")),
    )
    blocks = (Payload("body"), Const("tail", b"A\x10"), Const("suffix", ETX))
    plan = ReceivePlan(settings, blocks)
    wire = body.replace(b"\x10", b"\x10\x10") + b"A\x10" + ETX
    for cut in range(len(wire) + 1):
        d = Deframer(plan)
        (f,) = d.feed(wire[:cut], 0) + d.feed(wire[cut:], 0)
        assert f.matches and f.wire == wire and f.blocks[0].raw == body
        assert d.errors == 0 and d.at_boundary


def test_dle_trailer_cannot_start_on_second_byte_of_stuffed_pair() -> None:
    settings = Settings(
        receive=Receive("terminator", terminator=ETX),
        escaping=replace(DLE, range=SpanRange("body", "body")),
    )
    blocks = (Payload("body"), Const("tail", b"\x10\x10"), Const("suffix", ETX))
    d = Deframer(ReceivePlan(settings, blocks))
    assert not d.feed(b"\x10" * 4 + b"\x03", 1)
    (f,) = d.feed(b"\x10\x10" + ETX, 2)
    assert f.matches and f.blocks[0].raw == b"\x10\x10\x03" and d.errors == 0
