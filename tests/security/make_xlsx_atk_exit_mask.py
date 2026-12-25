"""Child-process builder for ATK-xlsx-export-3 exit-code masking by atexit handler."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

CHILD_CODE = (
    "import sys, time\n"
    "from PySide6.QtCore import QCoreApplication\n"
    "from protobench.presentation.plots.export_render import ExportThread\n"
    "app = QCoreApplication([])\n"
    "mode = sys.argv[1]\n"
    "def stubborn_job(prog, cancel):\n"
    "    time.sleep(15.0)\n"
    "    return None\n"
    "w = ExportThread(stubborn_job)\n"
    "w.start()\n"
    "w.wait(100)\n"
    "if mode == 'sys_exit':\n"
    "    sys.exit(7)\n"
    "raise RuntimeError('fatal failure that must exit non-zero')\n"
)


def run_exit_mask_child(
    src_root: Path, mode: str, *, timeout_s: float = 30.0
) -> tuple[int, float, str]:
    env = dict(os.environ)
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(src_root) + (os.pathsep + prev_pp if prev_pp else "")
    env["QT_QPA_PLATFORM"] = "offscreen"
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", CHILD_CODE, mode],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout_s,
        check=False,
    )
    wall_s = time.monotonic() - t0
    return proc.returncode, wall_s, proc.stderr
