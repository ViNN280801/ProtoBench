"""State of a byte device, independent of the source of elapsed nanoseconds."""

from __future__ import annotations

from array import array
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from protobench_transports.simulator.scheduler import natural
from protobench_transports.transport import Chunk

MAX_IO = 1 << 20
MAX_FRAMES = 4096


def payload(data: bytes) -> bytes:
    if type(data) is not bytes or len(data) > MAX_IO:
        raise ValueError("invalid simulator payload")
    return data


class Outage(ConnectionError):
    """The device will recover on its own clock. Keep the physical endpoint."""


class Device:
    """One device per link. Times are relative to the first connection attempt.

    A read either returns one piece, raises ConnectionError, or returns None
    and optionally sets wake_ns. Reset clears progress and any queued replies.
    """

    def __init__(self) -> None:
        self.consumed_count = 0
        self.reset_count = 0
        self.wake_ns: int | None = None

    def reset(self) -> None:
        self.reset_count += 1
        self.consumed_count = 0
        self.wake_ns = None

    def check(self, now_ns: int) -> None:
        """Raise ConnectionError if the device has dropped the link."""

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self.consumed_count += 1

    def attach_clock(self, monotonic_ns: Callable[[], int], origin_ns: int) -> None:
        """Supply the first connection's time base for resets between I/O calls."""

    def validate_datagram(self) -> None:
        """Reject configured messages that exceed the UDP endpoint's capacity."""

    def validate_stream(self) -> None:
        """Reject configurations that need datagram boundaries before accepting input."""

    def consume_stream(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self.consume(data, now_ns, ready_ns)

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        return None

    def disconnect(self) -> None:
        """Forget peer state without resetting the device or its script."""
        self.wake_ns = None


class Perfect(Device):
    """Bounded FIFO. Short reads preserve the remainder and the frame boundary."""

    def __init__(self, responses: Iterable[bytes] = ()) -> None:
        super().__init__()
        self._frames: deque[tuple[int, bytes]] = deque()
        self._offset = 0
        self._queued = 0
        self.frames_sent = 0
        self.bytes_sent = 0
        for data in responses:
            self.add_response(data)

    def add_response(self, data: bytes, ready_ns: int = 0, *, copies: int = 1) -> None:
        payload(data)
        natural(copies, 1)
        if len(self._frames) + copies > MAX_FRAMES or self._queued + len(data) * copies > MAX_IO:
            raise BufferError("simulator response queue full")
        entry = (natural(ready_ns), data)
        self._frames.extend([entry] * copies)
        self._queued += len(data) * copies

    def disconnect(self) -> None:
        super().disconnect()
        # A new stream cannot start with a tail from the previous peer.
        if self._offset:
            self._queued -= len(self._frames.popleft()[1])
            self._offset = 0

    def discard(self) -> None:
        self._frames.clear()
        self.wake_ns = None
        self._queued = self._offset = 0

    def reset(self) -> None:
        super().reset()
        self.discard()
        self.frames_sent = self.bytes_sent = 0

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        if not self._frames:
            return None
        ready_ns, frame = self._frames[0]
        if now_ns < ready_ns:
            self.wake_ns = ready_ns
            return None
        self.wake_ns = None
        data = frame[self._offset : self._offset + size]
        self._offset += len(data)
        self.bytes_sent += len(data)
        complete = self._offset == len(frame)
        if complete:
            self._queued -= len(self._frames.popleft()[1])
            self._offset = 0
            self.frames_sent += 1
        return Chunk(data, complete)


class Echo(Perfect):
    def disconnect(self) -> None:
        self.discard()

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self.add_response(data, ready_ns)
        super().consume(data, now_ns)


class _Marker:
    """Incremental prefix matching for one register command (Knuth-Morris-Pratt).

    Build the fallback table once on stream setup. Noise and overlapping
    prefixes take linear time and no input buffer grows across calls.
    """

    def __init__(self, marker: bytes) -> None:
        self._marker = marker
        self._fallback = array("I", [0]) * len(marker)
        self.matched = 0
        for pos in range(1, len(marker)):
            self._fallback[pos] = self._advance(self._fallback[pos - 1], marker[pos])

    def _advance(self, length: int, byte: int) -> int:
        while length and (length == len(self._marker) or self._marker[length] != byte):
            length = self._fallback[length - 1]
        return length + int(self._marker[length] == byte)

    def feed(self, byte: int) -> int:
        self.matched = self._advance(self.matched, byte)
        return self.matched

    def retain_suffix(self, size: int) -> None:
        while self.matched > size:
            self.matched = self._fallback[self.matched - 1]


class _RegisterInput:
    """Keep completed commands until all earlier starts are resolved.

    An earlier, incomplete marker can hide several shorter commands. Track
    completions by start position in a ring that fits one longest marker and
    a value. Each byte enters and leaves the ring once.
    """

    _READ = 1
    _WRITE = 2

    def __init__(self, read: bytes, write: bytes) -> None:
        self._read = read
        self._write = write
        self._reader = _Marker(read)
        self._writer = _Marker(write)
        self._size = max(len(read), len(write)) + 1
        self._commands = bytearray(self._size)
        self._bytes = bytearray(self._size)
        self._start = self._end = 0

    def reset(self) -> None:
        self._start = self._end = 0
        self._reader.matched = self._writer.matched = 0

    def commands(self, data: bytes) -> Iterator[bytes]:
        for byte in data:
            slot = self._end % self._size
            self._commands[slot] = 0
            self._bytes[slot] = byte
            self._end += 1
            if self._reader.feed(byte) == len(self._read):
                self._commands[(self._end - len(self._read)) % self._size] = self._READ
            if self._writer.feed(byte) == len(self._write):
                self._commands[(self._end - len(self._write)) % self._size] = self._WRITE
            yield from self._drain()

    def _drain(self) -> Iterator[bytes]:
        while self._start < self._end:
            earliest = self._end - max(self._reader.matched, self._writer.matched)
            kind = self._commands[self._start % self._size]
            if self._start > earliest or (self._start == earliest and not kind):
                return
            if not kind:
                self._start += 1
                continue
            if kind == self._READ:
                command = self._read
            else:
                value_at = self._start + len(self._write)
                if value_at >= self._end:
                    return
                command = self._write + bytes([self._bytes[value_at % self._size]])
            self._start += len(command)
            remaining = self._end - self._start
            self._reader.retain_suffix(remaining)
            self._writer.retain_suffix(remaining)
            yield command


class Register(Perfect):
    """One unsigned byte. Writes set its value and tick origin. Reads snapshot it.

    Datagram and loopback writes are individual commands. TCP and PTY accept
    consecutive read markers and write markers followed by one arbitrary byte.
    Stream markers may share a prefix but neither may start with the other.
    The earliest valid command wins. If an earlier candidate fails, any
    complete commands inside it are processed when that becomes known.
    Unrecognized bytes are skipped. No general protocol framing is inferred.
    """

    def __init__(self, *, read: bytes, write: bytes, tick_ns: int) -> None:
        super().__init__()
        if (
            not payload(read)
            or not payload(write)
            or (read.startswith(write) and len(read) == len(write) + 1)
        ):
            raise ValueError("ambiguous register command")
        self._read = read
        self._write = write
        self._tick = natural(tick_ns, 1)
        self._stream: _RegisterInput | None = None
        self._origin = self._value = 0

    def reset(self) -> None:
        super().reset()
        self._clear_input()
        self._origin = self._value = 0

    def disconnect(self) -> None:
        self.discard()
        self._clear_input()

    def _clear_input(self) -> None:
        if self._stream is not None:
            self._stream.reset()

    def validate_stream(self) -> None:
        if self._stream is None:
            if self._read.startswith(self._write) or self._write.startswith(self._read):
                raise ValueError("ambiguous register stream markers")
            self._stream = _RegisterInput(self._read, self._write)

    def consume_stream(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self.validate_stream()
        assert self._stream is not None
        for command in self._stream.commands(payload(data)):
            self.consume(command, now_ns, ready_ns)

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        if data == self._read:
            value = self._value + (now_ns - self._origin) // self._tick
            self.add_response(bytes([value % 256]), ready_ns)
        elif data.startswith(self._write) and len(data) == len(self._write) + 1:
            self._origin, self._value = now_ns, data[-1]
        super().consume(data, now_ns)


@dataclass(frozen=True, slots=True)
class Faults:
    """Elapsed stall deadline, per-request latency, piece size/gap and periodic link."""

    stall_until_ns: int = 0
    late_ns: int = 0
    chunk_size: int = MAX_IO
    gap_ns: int = 0
    up_ns: int = 0
    down_ns: int = 0

    def __post_init__(self) -> None:
        for duration in (self.stall_until_ns, self.late_ns, self.gap_ns, self.up_ns, self.down_ns):
            natural(duration)
        natural(self.chunk_size, 1)
        if bool(self.up_ns) != bool(self.down_ns):
            raise ValueError("both phases of a flap are required")


class Link:
    """Drive the same device with elapsed virtual or real time, never both."""

    def __init__(self, device: Device, faults: Faults) -> None:
        self.device = device
        self._faults = faults
        self._drop_ns: int | None = None
        self._ready = max(faults.stall_until_ns, faults.late_ns)
        self._active = False
        self.wake_ns: int | None = None

    def open(self, now: int) -> None:
        if self._drop_ns is not None and now >= self._drop_ns:
            self.close()
        self.device.check(now)
        f = self._faults
        if f.up_ns:
            phase = now % (f.up_ns + f.down_ns)
            if phase >= f.up_ns:
                raise Outage("link down")
            self._drop_ns = now + f.up_ns - phase
        self._active = True

    def close(self) -> None:
        self._active = False
        self._drop_ns = None
        self.device.disconnect()
        self._ready = max(self._faults.stall_until_ns, self._faults.late_ns)

    def check_link(self, now: int) -> None:
        if not self._active:
            raise ConnectionError("closed link")
        if self._drop_ns is not None and now >= self._drop_ns:
            self.close()
            raise Outage("link dropped")

    def check(self, now: int) -> None:
        self.check_link(now)
        self.device.check(now)

    def write(self, data: bytes, now: int, *, stream: bool = False) -> int:
        self.check(now)
        consume = self.device.consume_stream if stream else self.device.consume
        consume(payload(data), now, now + self._faults.late_ns)
        return len(data)

    def read(self, size: int, now: int) -> Chunk | None:
        self.check(now)
        natural(size, 1)
        self.wake_ns = self._drop_ns
        if now < self._ready:
            self._wake_by(self._ready)
            if self.device.wake_ns is not None and self.device.wake_ns > now:
                self._wake_by(self.device.wake_ns)
            return None
        item = self.device.produce(min(size, self._faults.chunk_size, MAX_IO), now)
        if item is not None:
            self._ready = now + self._faults.gap_ns
        elif self.device.wake_ns is not None:
            self._wake_by(self.device.wake_ns)
        return item

    def _wake_by(self, when: int) -> None:
        if self.wake_ns is None or when < self.wake_ns:
            self.wake_ns = when
