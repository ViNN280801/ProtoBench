"""Hypothesis fuzzing of single-instance length-prefixed framing and ack parsing."""

from __future__ import annotations

import struct
import time

from hypothesis import example, given
from hypothesis import strategies as st

from protobench.infrastructure import single_instance as si


@st.composite
def valid_requests(draw: st.DrawFn) -> dict[str, object]:
    kind = draw(st.sampled_from(sorted(si.REQUEST_TYPES)))
    if kind == "activate":
        return {"type": kind, "files": []}
    count = draw(st.integers(min_value=0, max_value=si.MAX_FILES))
    alphabet = st.characters(blacklist_characters=["\x00"], min_codepoint=32, max_codepoint=0xD7FF)
    files = draw(
        st.lists(
            st.text(alphabet=alphabet, min_size=1, max_size=80),
            min_size=0,
            max_size=count,
        )
    )
    return {"type": kind, "files": files}


@given(data=st.binary(max_size=150_000))
@example(data=struct.pack(">I", 0xFFFFFFFF) + b"")
@example(data=b"\x00\x00\x00\x01\xff")
@example(data=struct.pack(">I", 5) + b'{"a":1}')
def test_any_byte_stream_never_raises_or_overreads(data: bytes) -> None:
    result = si.try_parse_frame(data)
    assert len(result.remaining) <= len(data)
    if result.message is not None:
        assert result.rejected is False
        assert si.validate_request(result.message) == result.message
    elif not result.rejected:
        assert result.remaining == data

    ack_ok, rest = si.try_parse_ack_frame(data)
    assert len(rest) <= len(data)
    if ack_ok is None:
        assert rest == data or len(rest) <= len(data)


@given(
    prefix=st.integers(min_value=si.MAX_PAYLOAD + 1, max_value=0xFFFFFFFF),
    tail=st.binary(max_size=256),
)
@example(prefix=0xFFFFFFFF, tail=b"")
@example(prefix=0x7FFFFFFF, tail=b"\x00" * 100)
def test_huge_declared_length_rejected_instantly(prefix: int, tail: bytes) -> None:
    frame = struct.pack(">I", prefix) + tail
    start = time.perf_counter()
    result = si.try_parse_frame(frame)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    assert result.rejected is True
    assert result.message is None
    assert result.remaining == b""
    assert elapsed_ms < 100.0

    ack_ok, _rest = si.try_parse_ack_frame(frame)
    assert ack_ok is False


@given(
    request=valid_requests(),
    cuts=st.lists(st.integers(min_value=0, max_value=200), min_size=1, max_size=30),
)
def test_valid_message_round_trip_under_arbitrary_splits(
    request: dict[str, object], cuts: list[int]
) -> None:
    frame = si.encode_message(request)
    expected = si.validate_request(request)
    for cut in cuts:
        if cut >= len(frame):
            continue
        partial = si.try_parse_frame(frame[:cut])
        assert partial.rejected is False
        assert partial.message is None
        assert partial.remaining == frame[:cut]
    full = si.try_parse_frame(frame)
    assert full.message == expected and full.remaining == b"" and not full.rejected


@given(body=st.binary(min_size=1, max_size=si.MAX_PAYLOAD + 64))
@example(body=b'{"type":"open_session","files":["\\u0000"]}')
def test_length_prefixed_arbitrary_body_never_raises(body: bytes) -> None:
    frame = struct.pack(">I", len(body)) + body
    result = si.try_parse_frame(frame)
    if result.message is None:
        assert result.rejected is True
