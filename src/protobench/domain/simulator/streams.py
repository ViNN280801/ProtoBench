"""Demand-driven byte sources. Even an unlimited flood allocates one read at a time."""

from __future__ import annotations

from random import Random

from protobench.domain.simulator.device import Device, MAX_IO, payload
from protobench.domain.simulator.scheduler import natural
from protobench.domain.transport import Chunk


class Flood(Device):
    """A continuous pattern with an optional total byte budget."""

    def __init__(self, pattern: bytes = bytes(range(256)), *, limit: int | None = None) -> None:
        super().__init__()
        if not payload(pattern):
            raise ValueError("empty flood pattern")
        self._pattern = pattern
        self._limit = None if limit is None else natural(limit)
        self.bytes_sent = 0

    def reset(self) -> None:
        super().reset()
        self.bytes_sent = 0

    def _generate(self, n: int) -> bytes:
        offset = self.bytes_sent % len(self._pattern)
        count = (offset + n - 1) // len(self._pattern) + 1
        return (self._pattern * count)[offset : offset + n]

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        n = size if self._limit is None else min(size, self._limit - self.bytes_sent)
        if not n:
            return None
        data = self._generate(n)
        self.bytes_sent += n
        return Chunk(data)


class Repeating(Flood):
    def __init__(
        self, pattern: bytes, *, chunk_size: int = MAX_IO, repetitions: int | None = None
    ) -> None:
        limit = None if repetitions is None else natural(repetitions) * len(pattern)
        super().__init__(pattern, limit=limit)
        self._chunk = natural(chunk_size, 1)

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        left = len(self._pattern) - self.bytes_sent % len(self._pattern)
        item = super().produce(min(left, size, self._chunk), now_ns)
        return Chunk(item.data, len(item.data) == left) if item else None


class Oversized(Flood):
    def __init__(self, total_size: int = 65536, *, pattern: bytes = bytes(range(256))) -> None:
        super().__init__(pattern, limit=total_size)

    def check(self, now_ns: int) -> None:
        if self.bytes_sent == self._limit:
            raise ConnectionError("oversized response exhausted")

    def produce(self, size: int, now_ns: int) -> Chunk:
        item = super().produce(size, now_ns)
        if item is None:
            raise ConnectionError("oversized response exhausted")
        return Chunk(item.data, self.bytes_sent == self._limit)


class Garbage(Flood):
    """Reproducible noise or a single pre-recorded burst."""

    def __init__(
        self, noise: bytes | None = None, *, seed: int = 42, chunk_size: int = MAX_IO
    ) -> None:
        super().__init__(noise or b"\x00", limit=None if noise is None else len(noise))
        self._seed = seed
        self._rng = Random(seed)
        self._spare = b""
        self._chunk = natural(chunk_size, 1)

    def reset(self) -> None:
        super().reset()
        self._rng.seed(self._seed)
        self._spare = b""

    def _generate(self, n: int) -> bytes:
        if self._limit is not None:
            return super()._generate(n)
        # Random consumes whole 32-bit words. Keep unused bytes for the next read.
        count = max(0, n - len(self._spare))
        block = self._spare + self._rng.randbytes((count + 3) // 4 * 4)
        self._spare = block[n:]
        return block[:n]

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        return super().produce(min(self._chunk, size), now_ns)


# Byte fixtures only. No decoder or device protocol is selected on the wire.
_PATTERNS = {
    "escape": b"\xc0",
    "nul": b"\x00",
    "ff": b"\xff",
    "control": bytes(range(32)),
    "alternating": b"\x00\xff",
    "header": b"\xab",
    "invalid": b"\xc0\x01\x02\x03\xdb\xaa\xc0",
    "dangling": b"\xc0\x01\x02\xdb\xc0",
    "mismatch": b"\xc0\x01\x00\x05\x11\x22\x00\xc0",
    "max_size": b"\xc0\x00\x00\xff" + b"Z" * 255 + b"\x00\xc0",
    "dense": b"\xdb\xdc\xdb\xdd",
    "pollution": b"A" * 258 + b"B\xc0",
}


def _control_pattern(mode: str) -> bytes:
    from protobench.domain.checksums import Rejected, algorithm

    crc = algorithm("CRC-8/MAXIM-DOW")
    if isinstance(crc, Rejected):
        raise RuntimeError("missing CRC-8")
    pattern = bytearray()
    for number in range(1 if mode == "replay" else 256):
        body = bytes([number, 0 if mode == "empty" else 0x20])
        if mode in ("sync", "replay"):
            body = bytes([number, 16, 1, 66]) if mode == "sync" else body + b"\x03\x01\x02\x03"
            body += bytes([crc.compute(body)])
        pattern += (
            b"\xc0" + body.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc") + b"\xc0"
        )
    return bytes(pattern)


class Malicious(Flood):
    """Malformed, control and repeating packet streams for local parser tests."""

    MODES = (*_PATTERNS, "empty", "ack", "sync", "replay", "fake", "mix")

    def __init__(self, mode: str = "escape", *, limit: int | None = None, seed: int = 42) -> None:
        if mode not in self.MODES:
            raise ValueError("unknown stream mode")
        rng = Random(seed)
        if mode == "fake":
            data = b"".join(
                b"\xc0" + bytes(rng.choices(range(1, 192), k=rng.randint(3, 7))) + b"\xc0"
                for _ in range(32)
            )
        elif mode == "mix":
            data = b"".join(rng.choices(tuple(_PATTERNS.values()), k=32))
        elif mode in _PATTERNS:
            data = _PATTERNS[mode]
        else:
            data = _control_pattern(mode)
        super().__init__(data, limit=limit)
