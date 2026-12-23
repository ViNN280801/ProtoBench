"""Virtual time, byte-level scripted devices and transport faults."""

from __future__ import annotations

import pytest

from protobench.application.transport.ports import Backend, Clock
from protobench.domain.simulator import (
    CableUnplugged,
    CorruptedCrc,
    Device,
    Disconnecting,
    Echo,
    Faults,
    Flood,
    Fragmented,
    FrozenDevice,
    Garbage,
    Intermittent,
    Malicious,
    Oversized,
    PartialThenFrozen,
    Perfect,
    Register,
    Repeating,
    Scheduler,
    Silent,
    SlowTrickle,
    WorksThenDisconnects,
    ZeroRead,
)
from protobench.domain.transport import Chunk, ControlKind, ControlOp
from protobench.infrastructure.transports.loopback import LoopbackBackend

MS = 1_000_000


def opened(device: Device, scheduler: Scheduler | None = None, **kwargs: int) -> Backend:
    backend = LoopbackBackend(device, scheduler or Scheduler(), Faults(**kwargs))
    backend.open()
    return backend


def test_two_sessions_share_clock_and_stable_order_even_for_nested_events() -> None:
    scheduler = Scheduler()
    clock: Clock = scheduler
    first = opened(Echo(), scheduler)
    second = opened(Echo(), scheduler)

    def event() -> None:
        first.write(b"a", 0)
        scheduler.at(5, lambda: push(second, b"d"))

    def push(port: Backend, data: bytes) -> None:
        port.write(data, 0)

    scheduler.at(5, event)
    scheduler.at(5, lambda: push(second, b"b"))
    scheduler.at(4, lambda: push(second, b"c"))
    assert first.read(1, 1) == Chunk(b"a")
    assert clock.monotonic_ns() == 5
    assert [second.read(1, 0) for _ in range(3)] == [Chunk(bytes([x])) for x in b"cbd"]
    assert second.read(1, 0.1) is None
    assert clock.monotonic_ns() == 100 * MS + 5
    with pytest.raises(ValueError):
        scheduler.advance_to(0)
    with pytest.raises(ValueError):
        scheduler.at(0, event)


def test_livelock_and_recursive_time_travel_are_bounded() -> None:
    scheduler = Scheduler()
    scheduler.at(0, lambda: scheduler.advance_to(10))
    with pytest.raises(RuntimeError):
        scheduler.advance_to(1)

    def again() -> None:
        scheduler.at(0, again)

    scheduler.at(0, again)
    with pytest.raises(RuntimeError):
        scheduler.advance_to(1)


def test_perfect_queue_and_v4_injection_count_reset() -> None:
    scheduler = Scheduler()
    device = Perfect((b"abc",))
    backend = opened(device, scheduler)
    assert backend.write(b"read", 0) == 4
    assert device.consumed_count == 1
    assert backend.read(2, 0) == Chunk(b"ab", False)
    assert backend.read(2, 0) == Chunk(b"c")
    scheduler.at(8, lambda: device.add_response(b"later"))
    assert backend.read(8, 1) == Chunk(b"later")
    assert scheduler.monotonic_ns() == 8
    device.add_response(b"discard")
    device.reset()
    assert device.consumed_count == 0 and backend.read(8, 0) is None


def test_echo_preserves_binary_boundaries_and_cancel_interrupts_wait() -> None:
    scheduler = Scheduler()
    backend = opened(Echo(), scheduler)
    for data in (b"\x00\xff", b"", b"AB"):
        assert backend.write(data, 0) == len(data)
        assert backend.read(8, 0) == Chunk(data)
    scheduler.at(7, backend.cancel)
    with pytest.raises(InterruptedError):
        backend.read(1, 3600)
    assert scheduler.monotonic_ns() == 7
    backend.close()
    backend.close()
    with pytest.raises(ConnectionError):
        backend.write(b"", 0)
    backend.open()
    with pytest.raises(NotImplementedError):
        backend.control(ControlOp(ControlKind.RTS))
    with pytest.raises(ValueError):
        backend.read(0, 0)
    with pytest.raises(ValueError):
        backend.write(b"x", -1)


def test_silent_takes_entire_deadline_unlike_successful_zero_read() -> None:
    scheduler = Scheduler()
    silent = opened(Silent(), scheduler)
    zero = opened(ZeroRead(2), scheduler)
    silent.write(b"hello", 0)
    assert silent.read(1, 10) is None
    assert scheduler.monotonic_ns() == 10_000 * MS
    assert zero.read(1, 1) == Chunk(b"")
    assert zero.read(1, 1) == Chunk(b"")
    assert scheduler.monotonic_ns() == 10_002 * MS
    with pytest.raises(ConnectionError):
        zero.read(1, 1)


def test_frozen_ignores_further_replies_after_prefix_of_good_frames() -> None:
    frozen = FrozenDevice(1)
    frozen.add_response(b"ok")
    frozen.add_response(b"no")
    backend = opened(frozen)
    assert backend.read(2, 1) == Chunk(b"ok")
    assert backend.read(2, 3600) is None
    assert backend.write(b"still up", 0) == 8


def test_partial_freeze_stays_connected_with_incomplete_frame() -> None:
    backend = opened(PartialThenFrozen(b"xy"))
    assert backend.read(8, 1) == Chunk(b"xy", False)
    assert backend.read(8, 1) is None


def test_slow_trickle_delays_first_and_each_later_chunk() -> None:
    scheduler = Scheduler()
    backend = opened(SlowTrickle((b"ab",)), scheduler)
    assert backend.read(1, 0.004) is None
    assert backend.read(1, 0.001) == Chunk(b"a", False)
    assert backend.read(1, 1) == Chunk(b"b")
    assert scheduler.monotonic_ns() == 10 * MS


def test_fragmented_preserves_remainder_and_frame_boundary() -> None:
    backend = opened(Fragmented((b"12345", b"6")))
    assert [backend.read(8, 0) for _ in range(4)] == [
        Chunk(b"12", False),
        Chunk(b"34", False),
        Chunk(b"5"),
        Chunk(b"6"),
    ]


def test_flood_wraps_across_read_sizes_and_honours_budget() -> None:
    backend = opened(Flood(limit=257))
    assert backend.read(255, 0) == Chunk(bytes(range(255)))
    assert backend.read(8, 0) == Chunk(b"\xff\x00")
    assert backend.read(8, 0) is None


def test_repeating_preserves_position_and_count() -> None:
    backend = opened(Repeating(b"abc", repetitions=2))
    assert backend.read(1, 0) == Chunk(b"a", False)
    assert backend.read(9, 0) == Chunk(b"bc")
    assert backend.read(9, 0) == Chunk(b"abc")
    assert backend.read(9, 0) is None


def test_garbage_seed_replays_and_v4_noise_only_once() -> None:
    device = Garbage(seed=9)
    backend = opened(device)
    noise = backend.read(20, 0)
    assert noise and len(noise.data) == 20
    device.reset()
    assert backend.read(20, 0) == noise
    scripted = opened(Garbage(b"noise"))
    assert scripted.read(10, 0) == Chunk(b"noise")
    assert scripted.read(10, 0) is None


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [("last", b"\x01\x00"), ("first", b"\x02\xff"), ("invert", b"\x01\x00")],
)
def test_corrupted_crc_changes_selected_byte_once(strategy: str, expected: bytes) -> None:
    backend = opened(CorruptedCrc((b"\x01\xff",), strategy=strategy))
    assert backend.read(1, 0) == Chunk(expected[:1], False)
    assert backend.read(1, 0) == Chunk(expected[1:])


def test_corrupted_crc_forwards_copies_to_the_queue() -> None:
    device = CorruptedCrc(strategy="last", rate=1.0)
    device.add_response(b"\x01\xff", copies=3)
    chunks = [device.produce(16, 0) for _ in range(3)]
    assert [chunk.data for chunk in chunks if chunk is not None] == [b"\x01\x00"] * 3
    assert device.produce(16, 0) is None


def test_oversized_is_lazy_and_disconnects_after_last_byte() -> None:
    backend = opened(Oversized(65536))
    data = backend.read(65536, 0)
    assert data == Chunk(bytes(range(256)) * 256)
    with pytest.raises(ConnectionError):
        backend.read(1, 0)


def test_malformed_escape_flood() -> None:
    backend = opened(Malicious())
    assert backend.read(4, 0) == Chunk(b"\xc0" * 4)


def test_intermittent_v4_recovery_preserves_unsent_frames() -> None:
    scheduler = Scheduler()
    backend = opened(Intermittent((b"1", b"2"), every=1, outage_ns=10), scheduler)
    assert backend.read(1, 0) == Chunk(b"1")
    with pytest.raises(ConnectionError):
        backend.read(1, 0)
    with pytest.raises(ConnectionError):
        backend.open()
    scheduler.advance_to(10)
    backend.open()
    assert backend.read(1, 0) == Chunk(b"2")


def test_disconnect_mid_frame_at_byte_budget() -> None:
    backend = opened(Disconnecting((b"abc", b"def"), after_bytes=4))
    assert backend.read(8, 0) == Chunk(b"abc")
    assert backend.read(8, 0) == Chunk(b"d", False)
    with pytest.raises(ConnectionError):
        backend.read(8, 0)


def test_works_then_disconnects_between_frames() -> None:
    backend = opened(WorksThenDisconnects((b"abc", b"def"), good_frames=1))
    assert backend.read(8, 0) == Chunk(b"abc")
    with pytest.raises(ConnectionError):
        backend.read(8, 0)


def test_unplugged_detected_immediately_or_at_exact_deadline() -> None:
    with pytest.raises(ConnectionError):
        opened(CableUnplugged())
    scheduler = Scheduler()
    backend = opened(CableUnplugged(17), scheduler)
    with pytest.raises(ConnectionError):
        backend.read(8, 1)
    assert scheduler.monotonic_ns() == 17


def test_time_dependent_register_changes_on_write_and_elapsed_ticks() -> None:
    scheduler = Scheduler()
    backend = opened(Register(read=b"?", write=b"=", tick_ns=10), scheduler)
    backend.write(b"ignored", 0)
    backend.write(b"=\xfe", 0)
    scheduler.advance_to(19)
    backend.write(b"?", 0)
    scheduler.advance_to(21)
    backend.write(b"?", 0)
    assert backend.read(8, 0) == Chunk(b"\xff")
    assert backend.read(8, 0) == Chunk(b"\x00")
    assert backend.read(8, 0) is None


def test_stall_late_and_trickle_do_not_discard_timed_out_data() -> None:
    scheduler = Scheduler()
    backend = opened(
        Echo(), scheduler, stall_until_ns=12 * MS, late_ns=10 * MS, chunk_size=2, gap_ns=MS
    )
    backend.write(b"abc", 0)
    assert backend.read(3, 0.011) is None
    assert backend.read(3, 0.001) == Chunk(b"ab", False)
    assert backend.read(3, 0.001) == Chunk(b"c")
    backend.write(b"x", 0)
    assert backend.read(3, 0.009) is None
    assert backend.read(3, 0.001) == Chunk(b"x")


def test_flap_drop_even_when_time_jumps_over_whole_outage() -> None:
    scheduler = Scheduler()
    backend = opened(Echo(), scheduler, up_ns=10, down_ns=5)
    backend.write(b"old", 0)
    scheduler.advance_to(16)
    with pytest.raises(ConnectionError):
        backend.read(3, 0)
    backend.open()
    assert backend.read(3, 0) is None
    with pytest.raises(ConnectionError):
        backend.read(3, 1)
    assert scheduler.monotonic_ns() == 25
    with pytest.raises(ConnectionError):
        backend.open()
    scheduler.advance_to(30)
    backend.open()
    assert backend.write(b"new", 0) == 3


def test_overlapping_latency_and_trickle_preserve_earlier_deadlines() -> None:
    scheduler = Scheduler()
    backend = opened(Echo(), scheduler, late_ns=10, chunk_size=1, gap_ns=2)
    backend.write(b"ab", 0)
    scheduler.advance_to(9)
    backend.write(b"c", 0)
    assert backend.read(8, 1) == Chunk(b"a", False)
    assert scheduler.monotonic_ns() == 10
    assert backend.read(8, 1) == Chunk(b"b")
    assert scheduler.monotonic_ns() == 12
    assert backend.read(8, 1) == Chunk(b"c")
    assert scheduler.monotonic_ns() == 19


def test_cable_fault_preempts_stalled_reply() -> None:
    scheduler = Scheduler()
    backend = opened(CableUnplugged(10), scheduler, stall_until_ns=100)
    with pytest.raises(ConnectionError):
        backend.read(1, 1)
    assert scheduler.monotonic_ns() == 10


def test_exhausted_devices_refuse_further_writes() -> None:
    for device in (
        Oversized(1),
        Disconnecting((b"xy",), after_bytes=1),
        WorksThenDisconnects((b"x",)),
    ):
        backend = opened(device)
        assert backend.read(1, 1)
        with pytest.raises(ConnectionError):
            backend.write(b"lost", 0)


def test_open_does_not_resurrect_queued_data_after_a_missed_outage() -> None:
    scheduler = Scheduler()
    backend = opened(Echo(), scheduler, up_ns=10, down_ns=5)
    backend.write(b"lost", 0)
    scheduler.advance_to(15)
    backend.open()
    assert backend.read(4, 0) is None


def test_queue_limits_are_atomic_even_for_empty_replies() -> None:
    from protobench.domain.simulator.device import MAX_IO, MAX_FRAMES
    from protobench.domain.simulator.scheduler import MAX_EVENTS

    backend = opened(Echo())
    block = b"x" * MAX_IO
    backend.write(block, 0)
    with pytest.raises(BufferError):
        backend.write(b"x", 0)
    assert backend.read(MAX_IO + 1, 0) == Chunk(block)
    with pytest.raises(ValueError):
        backend.write(block + b"x", 0)
    for _ in range(MAX_FRAMES):
        backend.write(b"", 0)
    with pytest.raises(BufferError):
        backend.write(b"", 0)
    scheduler = Scheduler()
    for _ in range(MAX_EVENTS):
        scheduler.at(0, backend.cancel)
    with pytest.raises(BufferError):
        scheduler.at(0, backend.cancel)


def test_invalid_configuration_and_lifecycle() -> None:
    for factory in (
        lambda: Faults(up_ns=1),
        lambda: Faults(gap_ns=-1),
        lambda: Register(read=b"x1", write=b"x", tick_ns=1),
        lambda: Malicious("bogus"),
        lambda: Flood(b""),
        lambda: Intermittent(probability=2, outage_ns=10),
        lambda: CorruptedCrc(strategy="bogus"),
    ):
        with pytest.raises(ValueError):
            factory()
    with pytest.raises(ConnectionError):
        LoopbackBackend(Echo(), Scheduler()).read(1, 0)


@pytest.mark.parametrize("mode", Malicious.MODES)
def test_pattern_is_repeatable_across_read_sizes(mode: str) -> None:
    device = Malicious(mode, limit=61)
    backend = opened(device)
    full = backend.read(100, 0)
    assert full and len(full.data) == 61
    assert backend.read(1, 0) is None
    device.reset()
    chunks = [backend.read(1, 0) for _ in range(61)]
    assert b"".join(part.data for part in chunks if part) == full.data


def test_seeded_behaviors_restore_progress_on_reset() -> None:
    device = CorruptedCrc(strategy="random")
    device.add_response(b"abc")
    backend = opened(device)
    reply = backend.read(4, 0)
    assert reply and reply.data != b"abc"
    device.reset()
    device.add_response(b"abc")
    assert backend.read(4, 0) == reply
    fragmented = Fragmented((b"hello",), random_size=True)
    backend = opened(fragmented)
    piece = backend.read(4, 0)
    fragmented.reset()
    fragmented.add_response(b"hello")
    assert backend.read(4, 0) == piece
    outage = Intermittent(probability=1, outage_ns=20)
    with pytest.raises(ConnectionError):
        opened(outage).read(1, 0)
    outage.reset()
    opened(outage)
    zero = ZeroRead(1)
    backend = opened(zero)
    assert backend.read(1, 1) == Chunk(b"")
    zero.reset()
    assert backend.read(1, 1) == Chunk(b"")
    partial = PartialThenFrozen(b"x")
    backend = opened(partial)
    assert backend.read(1, 0) == Chunk(b"x", False)
    partial.reset()
    assert backend.read(1, 0) == Chunk(b"x", False)
    register = Register(read=b"?", write=b"=", tick_ns=5)
    backend = opened(register)
    backend.write(b"=x", 0)
    register.reset()
    backend.write(b"?", 0)
    assert backend.read(3, 0) == Chunk(b"\0")


def test_infinite_future_callback_chain_is_bounded() -> None:
    scheduler = Scheduler()

    def pulse() -> None:
        scheduler.at(scheduler.monotonic_ns() + 1, pulse)

    pulse()
    with pytest.raises(RuntimeError):
        opened(Silent(), scheduler).read(1, 1)


def test_delayed_preloaded_reply_obeys_deadline_before_disconnect() -> None:
    for source in (Disconnecting(after_bytes=1), WorksThenDisconnects()):
        source.add_response(b"a", ready_ns=20)
        clock = Scheduler()
        backend = opened(source, clock)
        assert backend.read(1, 1) == Chunk(b"a")
        assert clock.monotonic_ns() == 20


def test_successful_empty_corruption_and_exhausted_trickle() -> None:
    assert opened(CorruptedCrc((b"",))).read(1, 0) == Chunk(b"")
    assert opened(SlowTrickle()).read(1, 1) is None


def test_partial_freeze_cannot_be_revived_by_new_response() -> None:
    source = PartialThenFrozen(b"a")
    backend = opened(source)
    assert backend.read(1, 0) == Chunk(b"a", False)
    source.add_response(b"b")
    assert backend.read(1, 1) is None


def test_pty_adapter_survives_short_writes_and_backpressure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from protobench.infrastructure import simulator_net as net

    sent = bytearray()
    released: list[int] = []
    blocked = True

    def short_write(fd: int, data: bytes) -> int:
        nonlocal blocked
        assert fd == 7
        if blocked:
            blocked = False
            raise BlockingIOError
        sent.extend(data[:1])
        return 1

    fake = SimpleNamespace(
        openpty=lambda: (7, 8),
        ttyname=lambda fd: f"/dev/{fd}",
        read=lambda fd, n: b"abc",
        write=short_write,
        close=released.append,
        set_blocking=lambda *_: None,
    )
    monkeypatch.setattr(net, "_supports_pty", lambda: True)
    monkeypatch.setattr(net, "os", fake)
    monkeypatch.setattr(net, "select", SimpleNamespace(select=lambda r, w, *_: (r, w, [])))
    with net.pty_pair(Echo()) as server:
        assert server.path == "/dev/8"
        assert not server.poll(0)
        for _ in range(3):
            assert server.poll()
        assert sent == b"abc"
        server.close()
    assert released == [7, 8]
    released.clear()

    def fail(fd: int) -> str:
        raise OSError

    fake.ttyname = fail
    with pytest.raises(OSError), net.pty_pair(Echo()):
        pytest.fail("missing slave")
    assert released == [7, 8]


def test_constructor_cannot_attach_an_unbound_socket() -> None:
    import socket
    from protobench.infrastructure.simulator_net import Server

    with socket.socket() as sock, pytest.raises(ValueError):
        Server(Echo(), Faults(), sock)


def test_unlimited_write_from_send_raw() -> None:
    import math

    port = opened(Echo())
    assert port.write(b"ok", math.inf) == 2
    assert port.read(2, 0) == Chunk(b"ok")
    for timeout in (-math.inf, math.nan, -1.0):
        with pytest.raises(ValueError):
            port.write(b"x", timeout)


def test_freeze_latches_when_preloaded_queue_is_empty() -> None:
    clock = Scheduler()
    device = FrozenDevice(1)
    port = opened(device, clock)
    clock.at(5, lambda: device.add_response(b"late"))
    clock.at(9, port.cancel)
    with pytest.raises(InterruptedError):
        port.read(4, 1)
    assert clock.monotonic_ns() == 9
    port.open()
    assert port.read(4, 0) is None
    device.reset()
    device.add_response(b"ok")
    assert port.read(4, 1) == Chunk(b"ok")


def test_outage_count_and_duration_range_replay_after_reset() -> None:
    clock = Scheduler()
    device = Intermittent(outage_ns=7, max_outage_ns=17, max_outages=4, probability=1, seed=12)
    port = opened(device, clock)

    def run() -> list[int]:
        delays: list[int] = []
        device.add_response(b"ok")
        for _ in range(4):
            with pytest.raises(ConnectionError):
                port.read(2, 0)
            start = clock.monotonic_ns()
            for delta in range(1, 19):
                clock.advance_to(start + delta)
                try:
                    port.open()
                except ConnectionError:
                    continue
                delays.append(delta)
                break
        assert port.read(2, 1) == Chunk(b"ok")
        return delays

    sample = run()
    assert len(sample) == 4 and len(set(sample)) > 1
    assert all(7 <= duration <= 17 for duration in sample)
    device.reset()
    assert run() == sample
    with pytest.raises(ValueError):
        Intermittent(outage_ns=1, max_outages=-2)


def test_one_failure_then_guaranteed_delivery_even_at_probability_one() -> None:
    clock = Scheduler()
    device = Intermittent((b"ok",), probability=1, outage_ns=3, max_outages=1)
    port = opened(device, clock)
    with pytest.raises(ConnectionError):
        port.read(2, 0)
    port.close()
    clock.advance_to(3)
    port.open()
    assert port.read(2, 0) == Chunk(b"ok")


def test_stream_setup_rejects_ambiguous_registers_but_keeps_datagram_settings() -> None:
    from protobench.infrastructure.simulator_net import tcp_server

    device = Register(read=b"G", write=b"GO", tick_ns=100)
    with pytest.raises(ValueError), tcp_server(device):
        pytest.fail("no delimiter to distinguish G from GO")
    port = opened(device)
    port.write(b"GOx", 0)
    port.write(b"G", 0)
    assert port.read(1, 0) == Chunk(b"x")


def test_stream_register_common_prefix_and_bound_on_unread_queries() -> None:
    from protobench.domain.simulator.device import MAX_FRAMES

    device = Register(read=b"GET", write=b"GO", tick_ns=1000)
    device.consume_stream(b"GG", 0)
    device.consume_stream(b"OGGET", 0)
    assert device.produce(1, 0) == Chunk(b"G")
    with pytest.raises(BufferError):
        device.consume_stream(b"GET" * (MAX_FRAMES + 1), 0)


def test_register_suffix_matching_and_long_markers() -> None:
    common = b"z" * 600
    device = Register(read=common + b"r", write=common + b"w", tick_ns=10)
    for part in (common, b"zzw", b"X", common[:2], common[2:] + b"r"):
        device.consume_stream(part, 0)
    assert device.produce(1, 0) == Chunk(b"X")


def test_register_complete_marker_inside_a_longer_marker_does_not_steal_bytes() -> None:
    device = Register(read=b"B", write=b"ABC", tick_ns=10)
    device.consume_stream(b"ABCxB", 0)
    assert device.produce(1, 0) == Chunk(b"x")
    assert device.produce(1, 0) is None


def test_reconnect_keeps_only_whole_unsent_script_frames() -> None:
    port = opened(Perfect((b"abc", b"next")))
    assert port.read(1, 0) == Chunk(b"a", False)
    port.close()
    port.open()
    assert port.read(8, 0) == Chunk(b"next")


@pytest.mark.parametrize("pieces", [(b"AB!",), (b"A", b"B", b"!"), (b"AB", b"!")])
def test_register_short_read_survives_failed_long_write(pieces: tuple[bytes, ...]) -> None:
    source = Register(read=b"B", write=b"ABC", tick_ns=100)
    for piece in pieces:
        source.consume_stream(piece, 0)
    assert source.produce(1, 0) == Chunk(b"\x00")
    assert source.produce(1, 0) is None


def test_register_shadowed_write_keeps_value_and_next_command() -> None:
    source = Register(read=b"ABC", write=b"B", tick_ns=100)
    source.consume_stream(b"AB", 0)
    source.consume_stream(b"xABC", 0)
    assert source.produce(1, 0) == Chunk(b"x")
    assert source.produce(1, 0) is None


def test_register_multiple_short_commands_recover_without_reusing_a_consumed_byte() -> None:
    source = Register(read=b"BB", write=b"ABBBBB!", tick_ns=100)
    source.consume_stream(b"ABBBBB", 0)
    assert source.produce(1, 0) is None
    source.consume_stream(b"?ABBBBB!xBB", 0)
    assert [source.produce(1, 0) for _ in range(3)] == [Chunk(b"\x00"), Chunk(b"\x00"), Chunk(b"x")]
    assert source.produce(1, 0) is None
