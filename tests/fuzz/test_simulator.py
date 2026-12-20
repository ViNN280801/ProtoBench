"""Properties of a virtual byte link, independent of wall time and OS buffers."""

from __future__ import annotations

from collections import deque

import pytest
from hypothesis import example, given, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from protobench.domain.simulator import Echo, Faults, Fragmented, Garbage, Register, Scheduler
from protobench.domain.transport import Chunk
from protobench.infrastructure.transports.loopback import LoopbackBackend


class ExchangeMachine(RuleBasedStateMachine):
    """Model delayed FIFO replies, short reads, cancellation and reconnect."""

    def __init__(self) -> None:
        super().__init__()
        self.clock = Scheduler()
        self.port = LoopbackBackend(Echo(), self.clock, Faults(late_ns=7, chunk_size=8))
        self.port.open()
        self.pending: deque[tuple[int, bytes]] = deque()
        self.now = 0

    @rule(data=st.binary(max_size=80))
    def send(self, data: bytes) -> None:
        assert self.port.write(data, 0) == len(data)
        self.pending.append((self.now + 7, data))

    @rule(size=st.integers(1, 17), wait=st.integers(0, 12))
    def receive(self, size: int, wait: int) -> None:
        reply = self.port.read(size, wait / 1_000_000_000)
        if not self.pending or self.pending[0][0] > self.now + wait:
            self.now += wait
            assert reply is None
            return
        due, data = self.pending.popleft()
        self.now = max(self.now, due)
        cap = min(size, 8)
        assert reply == Chunk(data[:cap], len(data) <= cap)
        if len(data) > cap:
            self.pending.appendleft((due, data[cap:]))

    @rule()
    def disconnect(self) -> None:
        self.port.cancel()
        with pytest.raises(InterruptedError):
            self.port.read(1, 1)
        self.port.close()
        self.pending.clear()
        self.port.open()

    @invariant()
    def time_matches(self) -> None:
        assert self.clock.monotonic_ns() == self.now


TestExchange = ExchangeMachine.TestCase


@given(st.binary(max_size=256), st.integers(1, 32), st.integers(1, 32))
def test_fragmentation_is_lossless(data: bytes, chunk: int, size: int) -> None:
    backend = LoopbackBackend(Fragmented((data,), chunk_size=chunk, random_size=True), Scheduler())
    backend.open()
    result = bytearray()
    for _ in range(len(data) + 1):
        reply = backend.read(size, 0)
        assert reply and len(reply.data) <= min(size, chunk)
        result.extend(reply.data)
        if reply.frame_complete:
            break
    assert result == data
    assert backend.read(size, 0) is None


@given(st.integers(0, 255), st.integers(1, 1000), st.integers(0, 2**60), st.binary(max_size=40))
def test_register_ignores_unknown_commands(
    value: int, tick: int, elapsed: int, data: bytes
) -> None:
    clock = Scheduler()
    port = LoopbackBackend(Register(read=b"?", write=b"=", tick_ns=tick), clock)
    port.open()
    port.write(b"=" + bytes([value]), 0)
    if data != b"?" and not (data.startswith(b"=") and len(data) == 2):
        port.write(data, 0)
    clock.advance_to(elapsed)
    port.write(b"?", 0)
    assert port.read(1, 0) == Chunk(bytes([(value + elapsed // tick) % 256]))
    assert port.read(1, 0) is None


@given(st.integers(1, 255), st.integers(1, 255))
@example(1, 1)
def test_seeded_noise_does_not_change_when_reader_splits_reads(a: int, b: int) -> None:
    source = Garbage()
    port = LoopbackBackend(source, Scheduler())
    port.open()
    whole = port.read(a + b, 0)
    source.reset()
    first, second = port.read(a, 0), port.read(b, 0)
    assert whole and first and second
    assert whole.data == first.data + second.data


@given(st.lists(st.integers(0, 255), min_size=1, max_size=50), st.integers(1, 15))
def test_register_stream_grouping_cannot_change_replies(values: list[int], size: int) -> None:
    source = Register(read=b"get", write=b"go", tick_ns=1)
    data = b"".join(b"go" + bytes([value]) + b"get" for value in values)
    for offset in range(0, len(data), size):
        source.consume_stream(data[offset : offset + size], 0)
    assert [source.produce(1, 0) for _ in values] == [Chunk(bytes([v])) for v in values]
    assert source.produce(1, 0) is None


@given(
    st.sampled_from(
        [(b"B", b"ABC"), (b"ABC", b"B"), (b"BA", b"ABA"), (b"ABAB", b"BAA"), (b"BB", b"ABBBBB!")]
    ),
    st.lists(st.sampled_from(list(b"ABC!")), max_size=90).map(bytes),
    st.integers(1, 12),
)
@example((b"B", b"ABC"), b"AB!", 1)
@example((b"ABC", b"B"), b"ABxABC", 2)
def test_stream_overlap_agrees_with_left_to_right_commands(
    markers: tuple[bytes, bytes], data: bytes, size: int
) -> None:
    read, write = markers
    device = Register(read=read, write=write, tick_ns=1)
    for pos in range(0, len(data), size):
        device.consume_stream(data[pos : pos + size], 0)

    value = 0
    remaining = data
    while remaining:
        if remaining.startswith(read):
            assert device.produce(1, 0) == Chunk(bytes([value]))
            remaining = remaining[len(read) :]
        elif remaining.startswith(write) and len(remaining) > len(write):
            value = remaining[len(write)]
            remaining = remaining[len(write) + 1 :]
        elif read.startswith(remaining) or write.startswith(remaining):
            break
        else:
            remaining = remaining[1:]
    assert device.produce(1, 0) is None
