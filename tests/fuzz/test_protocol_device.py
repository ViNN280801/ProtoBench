"""Device documents, wire matching and state timing under arbitrary fragmentation."""

from hypothesis import example, given, strategies as st

from device_samples import codec, scenario, simulate
from protobench.domain.simulator import Scheduler
from protobench.domain.transport import Chunk
from protobench.infrastructure.formats import FormatError


@given(st.binary(max_size=2048) | st.text(max_size=2048).map(str.encode))
def test_all_device_readers_are_total(data: bytes) -> None:
    for fmt in ("json", "yaml", "ini"):
        try:
            codec.decode(data, fmt)
        except FormatError as exc:
            assert exc.problem.code and exc.problem.path


@given(st.integers(0, 65535), st.text(max_size=50), st.binary(max_size=50))
def test_device_interchange(reading: int, tag: str, data: bytes) -> None:
    doc = codec.validate(
        scenario(
            {
                "values": {"reading": reading},
                "params": {"n": 1},
                "X": [tag, False, -0.0, data.hex()],
            }
        )
    )
    canonical = codec.encode(doc)
    for fmt in ("ini", "yaml", "json"):
        doc = codec.decode(codec.encode(doc, fmt), fmt)
        assert codec.encode(doc) == canonical


@given(st.lists(st.lists(st.sampled_from([81, 1, 2, 0]), max_size=15).map(bytes), max_size=25))
@example([b"QQ", b"\x01Q", b"\x02Q\0Q\1"])
def test_fragmentation_preserves_state_and_earliest_complete_match(chunks: list[bytes]) -> None:
    device = simulate(
        {"fault": "garbage", "garbage": "41", "next_state": "busy"},
        {
            "fault": "garbage",
            "garbage": "42",
            "state": "busy",
            "next_state": "start",
            "params": {"n": 2},
        },
    ).device
    for chunk in chunks:
        device.consume_stream(chunk, 0)
    data = b"".join(chunks)
    busy = False
    while (i := data.find(b"Q\2" if busy else b"Q\1")) >= 0:
        data = data[i + 2 :]
        assert device.produce(1, 0) == Chunk(b"B" if busy else b"A")
        busy = not busy
    assert device.produce(10, 0) is None


@given(
    st.lists(
        st.tuples(st.integers(0, 10), st.sampled_from(["reset", "reopen", "read"])), max_size=24
    )
)
@example([(6, "reset"), (4, "read"), (1, "reopen"), (0, "read")])
def test_initial_state_age_tracks_resets_across_reconnects(events: list[tuple[int, str]]) -> None:
    sim = simulate(
        {"fault": "garbage", "garbage": "41"},
        {"fault": "garbage", "garbage": "42", "after_ms": 5},
    )
    clock = Scheduler()
    clock.advance_to(3_000_000)
    link = sim.loopback(clock)
    link.open()
    age = 0
    for elapsed, action in events:
        age += elapsed
        clock.advance_to(clock.monotonic_ns() + elapsed * 1_000_000)
        if action == "reset":
            sim.device.reset()
            age = 0
        elif action == "reopen":
            link.close()
            link.open()
        else:
            link.write(b"Q\x01", 1)
            assert link.read(10, 0) == Chunk(b"A" if age < 5 else b"B")
    link.close()
