"""Scripted reply, idle, partial read and link failure scenarios."""

from __future__ import annotations

from collections.abc import Iterable
from random import Random

from protobench_transports.simulator.device import Device, Outage, Perfect, payload
from protobench_transports.simulator.scheduler import natural
from protobench_transports.transport import Chunk


class Silent(Device):
    """Accept every command without producing data."""


class FrozenDevice(Perfect):
    def __init__(self, good_frames: int = 0) -> None:
        super().__init__()
        self._good = natural(good_frames)
        self._frozen = False

    def reset(self) -> None:
        super().reset()
        self._frozen = False

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        if self._frozen or not self._frames or self.frames_sent >= self._good:
            self._frozen = True
            return None
        return super().produce(size, now_ns)


class PartialThenFrozen(Perfect):
    def __init__(self, prefix: bytes) -> None:
        self._prefix = payload(prefix)
        super().__init__((prefix,))

    def reset(self) -> None:
        super().reset()
        self.add_response(self._prefix)

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        if self.frames_sent:
            return None
        part = super().produce(size, now_ns)
        return Chunk(part.data, False) if part else None


class Fragmented(Perfect):
    def __init__(
        self,
        responses: Iterable[bytes] = (),
        *,
        chunk_size: int = 2,
        random_size: bool = False,
        seed: int = 42,
    ) -> None:
        super().__init__(responses)
        self._chunk = natural(chunk_size, 1)
        self._random = random_size
        self._seed = seed
        self._rng = Random(seed)

    def reset(self) -> None:
        super().reset()
        self._rng.seed(self._seed)

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        cap = min(self._chunk, size)
        return super().produce(self._rng.randint(1, cap) if self._random else cap, now_ns)


class SlowTrickle(Perfect):
    def __init__(
        self, responses: Iterable[bytes] = (), *, chunk_size: int = 1, gap_ns: int = 5_000_000
    ) -> None:
        super().__init__(responses)
        self._chunk = natural(chunk_size, 1)
        self._gap = natural(gap_ns)

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        if not self._frames:
            return None
        if self.wake_ns is None:
            self.wake_ns = now_ns + self._gap
        if now_ns < self.wake_ns:
            return None
        self.wake_ns = None
        return super().produce(min(size, self._chunk), now_ns)


class ZeroRead(Device):
    """Successful empty reads with an idle interval, optionally ending in disconnect."""

    def __init__(self, calls: int = 0, *, idle_ns: int = 1_000_000) -> None:
        super().__init__()
        self._calls = natural(calls)
        self._idle = natural(idle_ns, 1)
        self._sent = 0

    def reset(self) -> None:
        super().reset()
        self._sent = 0

    def check(self, now_ns: int) -> None:
        if self._calls and self._sent >= self._calls:
            raise ConnectionError("empty read limit reached")

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        if self.wake_ns is None:
            self.wake_ns = now_ns + self._idle
        if now_ns < self.wake_ns:
            return None
        self.wake_ns = None
        self._sent += 1
        return Chunk(b"")


class CorruptedCrc(Perfect):
    """Alter a queued response once, independently of receiver buffer sizes."""

    def __init__(
        self,
        responses: Iterable[bytes] = (),
        *,
        strategy: str = "last",
        rate: float = 1.0,
        seed: int = 42,
    ) -> None:
        if strategy not in ("last", "first", "invert", "random") or not 0 <= rate <= 1:
            raise ValueError("invalid corruption settings")
        self._strategy = strategy
        self._rate = rate
        self._seed = seed
        self._rng = Random(seed)
        super().__init__(responses)

    def reset(self) -> None:
        super().reset()
        self._rng.seed(self._seed)

    def add_response(self, data: bytes, ready_ns: int = 0, *, copies: int = 1) -> None:
        if payload(data) and self._rng.random() < self._rate:
            frame = bytearray(data)
            if self._strategy == "random":
                frame[self._rng.randrange(len(frame))] ^= 0xAA
            elif self._strategy == "invert":
                frame[-1] ^= 0xFF
            else:
                pos = 0 if self._strategy == "first" else -1
                frame[pos] = (frame[pos] + 1) % 256
            data = bytes(frame)
        super().add_response(data, ready_ns, copies=copies)


class CableUnplugged(Device):
    def __init__(self, detect_ns: int = 0) -> None:
        super().__init__()
        self._detect = natural(detect_ns)

    def check(self, now_ns: int) -> None:
        if now_ns >= self._detect:
            raise ConnectionError("cable unplugged")
        self.wake_ns = self._detect


class Disconnecting(Perfect):
    def __init__(self, responses: Iterable[bytes] = (), *, after_bytes: int) -> None:
        super().__init__(responses)
        self._limit = natural(after_bytes)

    def check(self, now_ns: int) -> None:
        if self.bytes_sent >= self._limit or not self._frames:
            raise ConnectionError("byte limit reached")

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        self.check(now_ns)
        return super().produce(min(size, self._limit - self.bytes_sent), now_ns)


class WorksThenDisconnects(Perfect):
    def __init__(self, responses: Iterable[bytes] = (), *, good_frames: int | None = None) -> None:
        super().__init__(responses)
        self._limit = None if good_frames is None else natural(good_frames)

    def check(self, now_ns: int) -> None:
        if not self._frames:
            raise ConnectionError("responses exhausted")
        if self._limit is not None and self.frames_sent >= self._limit:
            raise ConnectionError("frame limit reached")

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        self.check(now_ns)
        return super().produce(size, now_ns)


class Intermittent(Perfect):
    """Periodic or seeded probabilistic outages, optionally capped by max_outages.

    Durations are fixed at outage_ns or drawn inclusively up to max_outage_ns.
    Reset restores the initial sequence of decisions and durations.
    """

    def __init__(
        self,
        responses: Iterable[bytes] = (),
        *,
        every: int = 0,
        outage_ns: int,
        max_outage_ns: int | None = None,
        max_outages: int | None = None,
        probability: float = 0,
        seed: int = 42,
    ) -> None:
        super().__init__(responses)
        if not 0 <= probability <= 1:
            raise ValueError("invalid failure probability")
        self._every = natural(every)
        self._outage = natural(outage_ns, 1)
        self._upper = (
            self._outage if max_outage_ns is None else natural(max_outage_ns, self._outage)
        )
        self._limit = None if max_outages is None else natural(max_outages)
        self._probability = probability
        self._seed = seed
        self._rng = Random(seed)
        self._resume = self._previous = self._outages = 0

    def reset(self) -> None:
        super().reset()
        self._rng.seed(self._seed)
        self._resume = self._previous = self._outages = 0

    def check(self, now_ns: int) -> None:
        if now_ns < self._resume:
            raise Outage("temporary outage")

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        periodic = self._every and self.frames_sent - self._previous >= self._every
        eligible = self._limit is None or self._outages < self._limit
        if eligible and (periodic or self._rng.random() < self._probability):
            self._outages += 1
            duration = self._outage
            if self._upper != duration:
                duration = self._rng.randint(duration, self._upper)
            self._resume = now_ns + duration
            self._previous = self.frames_sent
            raise Outage("temporary outage")
        return super().produce(size, now_ns)
