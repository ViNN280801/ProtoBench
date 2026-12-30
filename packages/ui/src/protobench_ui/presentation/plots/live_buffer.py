"""Build a detached live snapshot from the last painted data and one accepted batch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from protobench_ui import lazy
from protobench_ui.application.plot_series import PlotSeriesController


@dataclass(frozen=True, slots=True)
class _Tail:
    key: str
    before: int
    after: int
    count: int
    points: list[tuple[float, float]]


class LiveSeries(PlotSeriesController):
    """The controller owns history. Keep only the latest small batch until painting."""

    def __init__(self, capacity: int) -> None:
        super().__init__(capacity)
        self._tail: _Tail | None = None

    def ingest_live(self, key: str, points: list[tuple[float, float]]) -> None:
        """Take ownership of a new batch from the exchange or recording reader."""
        self._tail = None
        before = self.series_revision(key)
        if not points or self.ingest_values(key, points) != len(points):
            return
        count = self.per_series_stats(key).count
        # For a large catch-up, converting both flat columns avoids unpacking many pairs.
        if len(points) * 2 < count:
            self._tail = _Tail(key, before, self.series_revision(key), count, points)

    def snapshot(
        self, key: str, painted: tuple[Any, ...] | None, previous: tuple[Any, Any]
    ) -> tuple[Any, Any]:
        """Reuse the retained suffix only if the previous frame directly precedes this batch."""
        tail, self._tail = self._tail, None
        xs, ys = previous
        np: Any = lazy.numpy()
        if (
            tail is None
            or tail.key != key
            or painted != (tail.before,)
            or self.series_revision(key) != tail.after
            or xs is None
            or ys is None
        ):
            x, y = self.xs_ys(key)
            return np.asarray(x), np.asarray(y)
        retained = tail.count - len(tail.points)
        # Never reuse writable storage from a frame that Qt or a paused view may still hold.
        out = np.empty((2, tail.count), dtype=np.float64)
        out[0, :retained] = xs[-retained:]
        out[1, :retained] = ys[-retained:]
        out[:, retained:] = np.asarray(tail.points, dtype=np.float64).T
        return out[0], out[1]
