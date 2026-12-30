"""Recent numeric replies for a single session, independent of program recordings."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench_ui.application.plot_series import PlotSeriesController
    from protobench_ui.domain.plot_settings import CurveSettings, PlotSettings

MAX_FIELDS = 128
PREVIEW_SAMPLES = 512
EXCHANGE_PREFIX = "@exchange/"
FieldKey = tuple[str, str]
Position = tuple[FieldKey, float, float, int]


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _valid_name(name: str) -> bool:
    return 0 < len(name) <= 128 and name.isprintable() and bool(name.strip())


def exchange_curve(curve: CurveSettings) -> bool:
    return curve.source_kind == "field" and curve.source.startswith(EXCHANGE_PREFIX)


class ExchangeFields:
    """Keep a small preview until a plot is opened. Each canvas pulls just its new samples."""

    def __init__(self) -> None:
        self._start: int | None = None
        self._live_key: FieldKey | None = None
        self._live_window: deque[tuple[int, float, float]] = deque(maxlen=0)
        self._history: dict[FieldKey, deque[tuple[int, float, float]]] = {}
        self._positions: dict[PlotSeriesController, dict[str, Position]] = {}

    @property
    def keys(self) -> tuple[FieldKey, ...]:
        return tuple(self._history)

    def receive(
        self, command: str, fields: Mapping[str, object], timestamp_ns: int
    ) -> list[FieldKey]:
        new: list[FieldKey] = []
        if not _valid_name(command):
            return new
        for field, raw in fields.items():
            value = _number(raw)
            if value is None or not _valid_name(field):
                continue
            key = command, field
            if key not in self._history:
                if len(self._history) == MAX_FIELDS:
                    continue
                self._history[key] = deque(maxlen=PREVIEW_SAMPLES)
                new.append(key)
            if self._start is None:
                self._start = timestamp_ns
            elapsed = (timestamp_ns - self._start) / 1_000_000_000
            history = self._history[key]
            if history and elapsed < history[-1][1]:
                continue
            # A field-local sequence counts missed values even at identical timestamps.
            sample = (history[-1][0] + 1 if history else 1, elapsed, value)
            history.append(sample)
            if key == self._live_key:
                self._live_window.append(sample)
        return new

    def start_live(self, key: FieldKey, limit: int) -> None:
        """Only the selected field has a larger window. Ordinary plots retain their preview."""
        self._live_key = key
        self._live_window = deque(self._history.get(key, ()), maxlen=limit)

    def stop_live(self) -> None:
        self._live_key = None
        self._live_window.clear()

    def live_values(self, key: FieldKey, cursor: int) -> tuple[int, list[tuple[float, float]]]:
        """Read the new tail only, O(1) when idle and O(window) at worst."""
        history = self._live_window if self._live_key == key else self._history.get(key)
        if not history or history[-1][0] <= cursor:
            return cursor, []
        pending: list[tuple[float, float]] = []
        for revision, elapsed, value in reversed(history):
            if revision <= cursor:
                break
            pending.append((elapsed, value))
        pending.reverse()
        return history[-1][0], pending

    def detach(self, controller: PlotSeriesController) -> None:
        self._positions.pop(controller, None)

    def pull(self, controller: PlotSeriesController, settings: PlotSettings) -> bool:
        if not self._history:
            return False
        positions = self._positions.setdefault(controller, {})
        selected = {
            curve.id: curve
            for curve in settings.curves
            if settings.x_mode == "time" and exchange_curve(curve)
        }
        changed = False
        for cid, (key, scale, offset, _) in tuple(positions.items()):
            curve = selected.get(cid)
            if (
                curve is None
                or (curve.source, curve.field) != (EXCHANGE_PREFIX + key[0], key[1])
                or (curve.scale, curve.offset) != (scale, offset)
            ):
                controller.remove_series(cid)
                del positions[cid]
                changed = True
        if changed:
            controller.configure_from_settings(settings)
        for cid, curve in selected.items():
            key = (curve.source.removeprefix(EXCHANGE_PREFIX), curve.field)
            history = self._history.get(key)
            if not history:
                continue
            last = positions[cid][3] if cid in positions else 0
            if last >= history[-1][0]:
                continue
            pending: list[tuple[float, float]] = []
            for revision, t, value in reversed(history):
                if revision <= last:
                    break
                pending.append((t, value))
            for t, value in reversed(pending):
                controller.ingest_fields(t, {curve.field: value}, series_id=cid)
            positions[cid] = (key, curve.scale, curve.offset, history[-1][0])
            changed = True
        return changed
