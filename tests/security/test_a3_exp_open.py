"""A3: over-limit YAML experiment files must be refused without blocking the GUI >200 ms.

PS 14.9 / plan 7.1 UI blocked over 200 ms and refusal budget; ES 11.3 step limit.
A2 ATK-expfile-2 fixed 40000-step JSON via ProgramsArea._early_step_limit_issue, but that
pre-check returns None immediately when path.suffix.lower() != ".json" (programs.py:124).
Measured full-scale on base c865be5 (PySide6 6.9.3, offscreen, real ProgramsArea):
- 20000 valid-shaped YAML wait steps (~0.85 MB): open_from_path returns False after
  356.3 ms synchronous GUI-thread slot time.
- 40000 YAML wait steps (~1.71 MB): open_from_path returns False after 713.6 ms.
- 24000 YAML wait steps (1021075 bytes, well under the 16 MiB file cap and <150 MiB RSS):
  open_from_path returns False after 420.2-470.7 ms with 0 QTimer heartbeat beats.
Committed test asserts clean refusal ok is False with slot_ms and heartbeat gap < 200 ms.
"""

from __future__ import annotations

import importlib
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from security.make_a3_exp_open import write_over_limit_yaml
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.security


@pytest.mark.xfail(
    strict=True, reason="ATK-yaml-exp-open-1: over-limit YAML open blocks GUI >200 ms"
)
def test_over_limit_yaml_experiment_refused_without_gui_block(
    qapp: QApplication, ui_ctx: UiContext, tmp_path: Path
) -> None:
    path = write_over_limit_yaml(tmp_path / "over_limit.yaml", steps=24_000)
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    area = ProgramsArea(ui_ctx, codec=codec, files=files)
    area.resize(800, 600)
    area.show()
    heartbeats: list[float] = []
    timer = QTimer(area)
    timer.setInterval(10)
    timer.timeout.connect(lambda: heartbeats.append(time.perf_counter()))
    timer.start()
    qapp.processEvents()
    try:
        t0 = time.perf_counter()
        ok = area.open_from_path(path, discard=True)
        t1 = time.perf_counter()
        timer.stop()
        gaps_ms = [(b - a) * 1000 for a, b in zip(heartbeats, heartbeats[1:], strict=False)]
        slot_ms = (t1 - t0) * 1000
        max_gap_ms = max(gaps_ms) if gaps_ms else slot_ms
        assert not ok, "over-limit YAML experiment must be refused cleanly"
        assert slot_ms < 200.0 and max_gap_ms < 200.0, (
            f"over-limit YAML open blocked GUI thread for slot_ms={slot_ms:.1f} ms, "
            f"max heartbeat gap={max_gap_ms:.1f} ms, beats={len(heartbeats)} "
            f"(limit 200 ms; .yaml bypasses _early_step_limit_issue)"
        )
    finally:
        timer.stop()
        area.shutdown()
        area.close()
        area.deleteLater()
        qapp.processEvents()
