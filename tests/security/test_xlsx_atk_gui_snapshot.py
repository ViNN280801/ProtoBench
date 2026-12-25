"""A2 export dialog GUI-thread snapshot responsiveness finding (PS 14.9 / rule 18)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from security.make_xlsx_atk_gui_snapshot import measure_plot_export_click_snapshot
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.security


@pytest.mark.xfail(strict=True, reason="ATK-xlsx-export-4")
def test_plot_export_click_snapshot_does_not_block_ui_over_200ms(
    qapp: QApplication, ui_ctx: UiContext, tmp_path: Path
) -> None:
    timing = measure_plot_export_click_snapshot(ui_ctx, tmp_path / "gui_snap")
    assert timing.last_error == "", f"export failed: {timing.last_error!r}"
    assert timing.worker_finished, "worker did not finish cleanly after cancel"
    assert timing.click_ms < 200.0 and timing.hb_gap_ms < 200.0, (
        f"GUI thread blocked during Export click snapshot: synchronous click handler "
        f"{timing.click_ms:.1f} ms (QElapsedTimer), max event-loop heartbeat gap "
        f"{timing.hb_gap_ms:.1f} ms on 16 curves x 500000 stored points (limit 200 ms)"
    )
