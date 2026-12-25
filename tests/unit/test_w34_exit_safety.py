"""Exit-time worker thread join and empty-series refusal tests (W34 review R11/R12)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import openpyxl  # type: ignore[import-untyped]
import pytest

from protobench.application.export_layouts import PlotSeriesSource
from protobench.application.export_xlsx import export_plot_data


def _child_env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    src_root = Path(__file__).resolve().parents[2] / "src"
    env["PYTHONPATH"] = str(src_root)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["W34_EXIT_MARKER"] = str(tmp_path / "late_atexit_marker.txt")
    return env


def _run_exit_child(sleep_s: float, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    code = (
        "import atexit, os, time\n"
        "from pathlib import Path\n"
        "marker = os.environ['W34_EXIT_MARKER']\n"
        "def late_probe():\n"
        "    Path(marker).write_text('late_ran', encoding='utf-8')\n"
        "atexit.register(late_probe)\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "from protobench.presentation.plots.export_render import ExportThread\n"
        "app = QCoreApplication([])\n"
        "def job(prog, cancel):\n"
        f"    time.sleep({sleep_s!r})\n"
        "    return None\n"
        "w = ExportThread(job)\n"
        "w.start()\n"
        "w.wait(200)\n"
        "print('THREAD_STARTED', flush=True)\n"
    )
    import time as _t

    start = _t.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=_child_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=35,
    )
    wall = _t.monotonic() - start
    return subprocess.CompletedProcess(
        proc.args, proc.returncode, f"{proc.stdout}\nWALL={wall:.3f}", proc.stderr
    )


@pytest.mark.parametrize("sleep_s", [5.0, 25.0])
def test_r11_stubborn_worker_never_aborts_and_exits_under_3s(
    sleep_s: float, tmp_path: Path
) -> None:
    proc = _run_exit_child(sleep_s, tmp_path)
    marker = tmp_path / "late_atexit_marker.txt"
    assert "THREAD_STARTED" in proc.stdout
    wall_line = [line for line in proc.stdout.splitlines() if line.startswith("WALL=")][0]
    wall = float(wall_line.split("=", 1)[1])
    assert proc.returncode == 0, f"rc={proc.returncode} stderr={proc.stderr[-500:]}"
    assert "QThread: Destroyed" not in proc.stderr
    assert wall < 3.5, f"exit wall {wall:.3f}s >= 3.5s (rc={proc.returncode})"
    assert not marker.exists(), (
        "normal Python teardown ran after hard-exit budget; expected immediate clean exit"
    )


def test_r11_cooperative_worker_exits_via_normal_teardown(tmp_path: Path) -> None:
    marker = str(tmp_path / "late_atexit_marker.txt")
    code = (
        "import atexit, os, time\n"
        "from pathlib import Path\n"
        "marker = os.environ['W34_EXIT_MARKER']\n"
        "def late_probe():\n"
        "    Path(marker).write_text('late_ran', encoding='utf-8')\n"
        "atexit.register(late_probe)\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "from protobench.presentation.plots.export_render import ExportThread\n"
        "app = QCoreApplication([])\n"
        "def job(prog, cancel):\n"
        "    while not cancel():\n"
        "        time.sleep(0.01)\n"
        "    return None\n"
        "w = ExportThread(job)\n"
        "w.start()\n"
        "w.wait(100)\n"
    )
    import time as _t

    t0 = _t.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=_child_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=10,
    )
    wall = _t.monotonic() - t0
    assert proc.returncode == 0, f"rc={proc.returncode} stderr={proc.stderr[-500:]}"
    assert wall < 3.5, f"cooperative exit took {wall:.3f}s"
    assert Path(marker).exists(), "normal atexit teardown did not run for cooperative thread"


def test_r12_zero_series_refused_even_when_allow_empty(tmp_path: Path) -> None:
    empty_src = PlotSeriesSource(series={}, title="bare")
    for fmt in ("xlsx", "csv"):
        target = tmp_path / f"bare_out_{fmt}"
        with pytest.raises(ValueError):
            export_plot_data(target, empty_src, format=fmt, allow_empty=True)
    assert list(tmp_path.iterdir()) == []


def test_r12_single_empty_series_with_allow_empty_has_wellformed_header(tmp_path: Path) -> None:
    src = PlotSeriesSource(series={"s": ()}, title="one_empty")
    res = export_plot_data(tmp_path / "one_empty", src, format="xlsx", allow_empty=True)
    path = res.paths[0]
    assert path.name == "one_empty.xlsx"
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    header = next(iter(ws.iter_rows(values_only=True)))
    wb.close()
    assert any("s" in str(h) for h in header), header
