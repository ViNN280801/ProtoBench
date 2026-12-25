"""A2 export worker exit-at-shutdown harm: non-zero process exit masked to 0."""

from __future__ import annotations

from pathlib import Path

import pytest

from security.make_xlsx_atk_exit_mask import run_exit_mask_child

pytestmark = pytest.mark.security


@pytest.mark.xfail(strict=True, reason="ATK-xlsx-export-3")
def test_atexit_worker_join_preserves_nonzero_exit_code() -> None:
    src_root = Path(__file__).resolve().parents[2] / "src"
    details: list[str] = []
    mismatches: list[str] = []
    for mode, expected_rc in (("sys_exit", 7), ("unhandled", 1)):
        rc, wall_s, stderr = run_exit_mask_child(src_root, mode)
        details.append(f"mode={mode} rc={rc} wall={wall_s:.3f}s")
        assert rc >= 0, f"child died by signal rc={rc} stderr={stderr[-300:]}"
        assert "QThread: Destroyed" not in stderr
        assert wall_s < 3.5, f"exit took too long: {wall_s:.3f}s"
        if rc != expected_rc:
            mismatches.append(f"mode={mode} expected rc={expected_rc}, got rc={rc}")
    assert not mismatches, (
        f"_join_live_threads_at_exit os._exit(0) masked non-zero process exit codes: "
        f"{mismatches}; observed={details}"
    )
