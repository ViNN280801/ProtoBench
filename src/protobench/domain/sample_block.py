"""Reassemble overlapping ASCII sample windows without inventing missing values."""

from dataclasses import dataclass
import math
import re

from protobench.domain.model.experiment import SampleBlock

_DECIMAL = re.compile(rb"[+-]?[0-9]{1,16}(?:\.[0-9]{1,16})?")


@dataclass(slots=True)
class SampleWindow:
    spec: SampleBlock
    start_ns: int
    received: int = 0
    _last: int = 0
    _origin: int | None = None

    def read(self, raw: object, timestamp_ns: int) -> tuple[tuple[int, float], ...]:
        """A reply holds the latest ordinal followed by samples in descending order."""
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= 8192:
            return ()
        header, *values = raw.removesuffix(b"\r\n\x1a").rstrip(b"\r\n").split(b",", 257)
        if not header.isdigit() or len(header) > 10 or not 1 <= len(values) <= 256:
            return ()
        count = int(header)
        if count <= self._last or count < len(values) or count >= self.spec.samples + len(values):
            return ()
        step = self.spec.period_ms * 1_000_000
        first = max(self._last + 1, count - len(values) + 1)
        last = min(count, self.spec.samples)
        if self._origin is None:
            self._origin = max(self.start_ns, timestamp_ns - count * step)
        points: list[tuple[int, float]] = []
        for index in range(first, last + 1):
            token = values[count - index].strip()
            if not _DECIMAL.fullmatch(token):
                # A later overlapping response may still recover this sample.
                break
            value = float(token)
            if not math.isfinite(value):
                break
            points.append((self._origin + index * step, value))
            self.received += 1
            self._last = index
        return tuple(points)
