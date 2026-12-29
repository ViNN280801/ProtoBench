"""Incremental time-axis samples for plots in one program tab."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench.application.plot_series import PlotSeriesController
    from protobench.application.run_recording import RunRecordingJob
    from protobench.domain.model.experiment import ExperimentDocument
    from protobench.domain.plot_settings import PlotSettings


class RunPlotSource:
    """Retain only this run's series buffers. Each canvas advances independently."""

    def __init__(self, document: ExperimentDocument, job: RunRecordingJob) -> None:
        self.series = document.series
        self._roles = {s.id: s.source.role if s.source else "" for s in self.series}
        self._store = job.store
        self._run_id = job.run_id
        self._origin = job.t0_mono_ns
        self._positions: dict[PlotSeriesController, dict[str, tuple[str, float, float, int]]] = {}

    def detach(self, controller: PlotSeriesController, settings: PlotSettings) -> None:
        for cid in self._positions.pop(controller, {}):
            controller.remove_series(cid)
        controller.configure_from_settings(settings)

    def live_values(
        self, field: str, cursor: int, limit: int
    ) -> tuple[int, list[tuple[float, float]]]:
        """Catch up one live trace in a single bounded read, independently of normal plots."""
        key = (self._run_id, field)
        end = self._store.cursor(key)
        if cursor >= end:
            return cursor, []
        batch = self._store.slice(key, max(cursor, end - limit), limit=limit)
        return batch.next_cursor, [
            ((timestamp - self._origin) / 1_000_000_000, value) for timestamp, value in batch.points
        ]

    def pull(self, controller: PlotSeriesController, settings: PlotSettings) -> bool:
        positions = self._positions.setdefault(controller, {})
        selected = {
            curve.id: curve
            for curve in settings.curves
            if settings.x_mode == "time"
            and curve.source_kind == "field"
            and curve.field in self._roles
            and (not curve.source or curve.source == self._roles[curve.field])
        }
        changed = False
        for cid in tuple(positions):
            curve = selected.get(cid)
            if curve is None or positions[cid][:3] != (curve.field, curve.scale, curve.offset):
                controller.remove_series(cid)
                del positions[cid]
                changed = True
        if changed:
            controller.configure_from_settings(settings)
        for cid, curve in selected.items():
            key = (self._run_id, curve.field)
            cursor = positions[cid][3] if cid in positions else 0
            end = self._store.cursor(key)
            if cursor >= end:
                continue
            # Opening a plot after a long run needs only its retained display window.
            batch = self._store.slice(key, max(cursor, end - settings.max_points), limit=256)
            for timestamp, value in batch.points:
                controller.ingest_fields(
                    (timestamp - self._origin) / 1_000_000_000, {curve.field: value}, series_id=cid
                )
            positions[cid] = (curve.field, curve.scale, curve.offset, batch.next_cursor)
            changed = True
        return changed
