"""Read boundaries have no semantic meaning on streams at equivalent timestamps."""

from dataclasses import replace
from functools import partial

from hypothesis import example, given, strategies as st

from protobench import lazy
from protobench.domain.frame.escape import PRESETS
from protobench.domain.model.layout import Const, Field, Payload, SpanRange
from protobench.domain.model.protocol import Escaping, Receive, Settings
from protobench.domain.model.types import Invalid
from protobench.domain.receive import Deframer, ReceivePlan, Received
from protobench.infrastructure.receive_regex import compile_pattern

MODES = (
    Receive("none", gap_ms=2),
    Receive("idle", gap_ms=1),
    Receive("fixed", size=3),
    Receive("length", offset=0, size=1),
    Receive("length", offset=2, size=1, encoding="decimal", width=2),
    Receive("terminator", terminator=b"\0"),
    Receive("start_end", start=b"A", terminator=b"Z"),
    Receive("regex", pattern=r"[0-9]+Z", timeout_ms=100),
)
ESCAPES = st.sampled_from(("hdlc", "slip", "dle"))
CUTS = st.lists(st.integers(min_value=0, max_value=80), max_size=20)
BYTES = st.one_of(
    st.binary(max_size=80),
    st.lists(st.sampled_from(b"AAABZZ\x7d\x5e\0\x10\x10\xdb\xdd\x0303"), max_size=80).map(bytes),
)


def collect(plan: ReceivePlan, data: bytes, cuts: list[int]) -> list[Received]:
    d = Deframer(plan)
    out: list[Received] = []
    start = 0
    for idx in sorted([*cuts, len(data)]):
        out.extend(d.feed(data[start:idx], 0))
        start = idx
    out.extend(d.poll(3_000_000))
    out.extend(d.finish(4_000_000))
    assert d.errors == sum(f.problem is not None for f in out)
    assert all(
        len(f.logical) <= len(f.wire) <= (plan.settings.receive.max_frame or 65536) for f in out
    )
    assert all(not f.matches for f in out if f.problem)
    return out


@given(st.sampled_from(MODES), BYTES, CUTS, ESCAPES, st.sampled_from((None, b"AA", b"\0")))
def test_splits_preserve_frames_and_failures(
    rx: Receive, data: bytes, cuts: list[int], preset: str, sync: bytes | None
) -> None:
    settings = Settings(
        receive=replace(rx, sync=sync, max_frame=20), escaping=Escaping(True, preset)
    )
    plan = ReceivePlan(settings, compiler=partial(compile_pattern, load=lazy.load))
    assert collect(plan, data, cuts) == collect(plan, data, [])


@given(st.lists(st.binary(max_size=24), min_size=1, max_size=8), ESCAPES, CUTS)
def test_escaped_lengths_reconstruct_exact_bodies(
    bodies: list[bytes], preset: str, cuts: list[int]
) -> None:
    logical = [bytes([len(b) + 1]) + b for b in bodies]
    wire = [PRESETS[preset.upper()].apply(data) for data in logical]
    plan = ReceivePlan(
        Settings(receive=Receive("length", offset=0, size=1), escaping=Escaping(True, preset))
    )
    frames = collect(plan, b"".join(wire), cuts)
    assert [f.wire for f in frames] == wire
    assert [f.logical for f in frames if f.matches] == logical


@given(
    st.sampled_from(("u16", "ascii", "text", "bytes", "bcd", "hex_text", "i24", "f32", "f64")),
    st.sampled_from(("binary", "hex_upper")),
    st.binary(min_size=1, max_size=64),
)
def test_response_codec_total(kind: str, form: str, data: bytes) -> None:
    plan = ReceivePlan(
        Settings(), (Field("field", kind, size=len(data), representation=form),), message=True
    )
    (frame,) = Deframer(plan).feed(data, 1)
    assert frame.matches is (frame.problem is None)


@given(st.text(alphabet="a*+?()|[]{}:<=>!$^,13\\w", max_size=24), st.binary(max_size=16))
def test_pattern_compiler_refuses_bad_patterns_without_leaking_errors(
    pattern: str, data: bytes
) -> None:
    try:
        search = compile_pattern(pattern, 10, load=lazy.load)
        assert isinstance(search(data, 0.01), bool)
    except (Invalid, TimeoutError):
        return


@given(
    st.lists(
        st.lists(st.sampled_from(b"\x10\x02\x03\x10A"), max_size=12).map(bytes),
        min_size=1,
        max_size=5,
    ),
    CUTS,
)
@example([b"\x10\x03", b"\x10\x03"], [3, 4, 7])
def test_dle_stuffed_payloads_between_literal_markers(bodies: list[bytes], cuts: list[int]) -> None:
    start, end = b"\x10\x02", b"\x10\x03"
    rx = Receive("start_end", start=start, terminator=end)
    plan = ReceivePlan(Settings(receive=rx, escaping=Escaping(True, "dle")))
    wire = [start + PRESETS["DLE"].apply(body) + end for body in bodies]
    frames = collect(plan, b"".join(wire), cuts)
    assert [f.wire for f in frames] == wire
    assert [f.logical for f in frames if f.matches] == [start + b + end for b in bodies]


@given(
    st.lists(st.sampled_from(b"\x10\x03\x02B"), max_size=32).map(bytes),
    st.integers(0, 255),
    CUTS,
)
@example(b"\x10\x03", 0x10, [1, 2, 3])
def test_dle_extra_trailer_and_variable_body(body: bytes, value: int, cuts: list[int]) -> None:
    end = b"\x10\x03"
    blocks = (
        Payload("body"),
        Const("tag", b"A"),
        Field("status", "u8"),
        Const("suffix", b"\x10" + end),
    )
    plan = ReceivePlan(
        Settings(
            receive=Receive("terminator", terminator=end),
            escaping=Escaping(True, "dle", SpanRange("body", "body")),
        ),
        blocks,
    )
    tail = b"A" + bytes([value, 0x10]) + end
    wire = PRESETS["DLE"].apply(body) + tail
    frames = collect(plan, wire * 2, cuts)
    assert [f.logical for f in frames if f.matches] == [body + tail] * 2
    assert [f.wire for f in frames] == [wire] * 2
