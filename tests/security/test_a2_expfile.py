"""A2 experiment files: valid open within limits and hostile refusal must not freeze UI.

Full-scale measured on base c3353be8 (real Qt event loop, 10 ms QTimer heartbeat):
- ATK-expfile-1: valid 10000-step JSON (1 role, 10000 log steps with unique valid ids,
  depth 1, within ES 11.3 10000-step limit, 709 KB earlier / ~0.75 MB compact):
  open_from_path returned True but blocked the GUI slot for 49489.6 ms with ZERO timer
  beats (PS 14.9 open within limits over 10 s AND UI block >200 ms). Profile at N=1000
  showed O(N^2) work in _refresh_all -> _update_step_progress -> set_run_progress
  (step_model.py _index_of list.index per row + per-row dataChanged signals); N=2000
  breakdown: open_file 39.1 ms, properties bind 0.0 ms, set_document 1.2 ms, while full
  open_from_path took 2964.3 ms. Committed test uses 2000 valid steps (~2.9 s on base).
- ATK-expfile-2: hostile 40000-step JSON (2.87 MB compact, below 16 MiB reader cap) is
  refused (returns False) only AFTER blocking the GUI thread synchronously in
  ExperimentEditor.open_file -> Files.read -> ExperimentCodec.decode for ~920 ms
  (150000 steps / 10.84 MB took 3489.5 ms on GUI thread). Committed test asserts both
  clean refusal (False) and GUI slot duration under 200 ms.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from security.make_a2_expfile import (
    HOSTILE_STEPS_COMMITTED,
    VALID_STEPS_COMMITTED,
    make_programs_area,
    write_experiment_json,
)
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext


def _measure_open_slot(area: ProgramsArea, path: Path) -> tuple[bool, float, int]:
    """Call public open_from_path with an armed 10 ms QTimer heartbeat and return stats."""
    timer = QTimer()
    timer.setInterval(10)
    beats = [0]

    def beat() -> None:
        beats[0] += 1

    timer.timeout.connect(beat)
    timer.start()
    t0 = time.perf_counter()
    try:
        result = area.open_from_path(path)
    finally:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        timer.stop()
    return bool(result), elapsed_ms, beats[0]


@pytest.mark.xfail(
    strict=True,
    reason="ATK-expfile-1: valid 10000-step experiment within limits freezes UI open on GUI thread",
)
def test_valid_experiment_within_step_limit_opens_without_long_ui_block(
    ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = make_programs_area(ui_ctx)
    path = write_experiment_json(tmp_path / "valid_2000.json", VALID_STEPS_COMMITTED)
    try:
        ok, slot_ms, beats = _measure_open_slot(area, path)
        assert ok is True, "valid 2000-step experiment within ES 11.3 limits was refused"
        assert slot_ms < 200.0, (
            f"valid experiment open within step limits blocked GUI thread for {slot_ms:.1f} ms "
            f"(heartbeat beats during slot={beats}); full-scale 10000-step open took 49489.6 ms "
            "(>10 s PS 14.9 open limit and >200 ms UI block)"
        )
    finally:
        area.close()
        area.deleteLater()
        QApplication.processEvents()


@pytest.mark.xfail(
    strict=True,
    reason="ATK-expfile-2: hostile oversized experiment refusal blocks GUI thread over 200 ms",
)
def test_hostile_over_cap_experiment_refused_without_blocking_gui(
    ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = make_programs_area(ui_ctx)
    path = write_experiment_json(tmp_path / "hostile_40000.json", HOSTILE_STEPS_COMMITTED)
    try:
        ok, slot_ms, beats = _measure_open_slot(area, path)
        assert ok is False, "oversized 40000-step hostile experiment must be refused"
        assert slot_ms < 200.0, (
            f"refusal of hostile 40000-step experiment blocked GUI thread synchronously for "
            f"{slot_ms:.1f} ms (heartbeat beats during slot={beats}); 150000-step file blocked "
            "3489.5 ms before refusal"
        )
    finally:
        area.close()
        area.deleteLater()
        QApplication.processEvents()
