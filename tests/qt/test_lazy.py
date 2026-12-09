"""Heavy modules stay unimported until the main window has painted (product spec 14.3).

Stand-in packages for every name of ``LAZY_MODULES`` are put on the path, so an early
import would succeed and show up in ``sys.modules`` instead of failing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from protobench.lazy import LAZY_MODULES

SCRIPT = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from protobench.app import build, make_splash
    from protobench.lazy import LAZY_MODULES
    from protobench.presentation.main_window import MainWindow

    app = QApplication(sys.argv[:1])
    splash = make_splash(Path(sys.argv[1]))
    splash.start()
    ctx = build(app, Path(sys.argv[1]))
    window = MainWindow(ctx)
    seen = {}

    def painted():
        seen["loaded"] = sorted(m for m in LAZY_MODULES if m in sys.modules)
        seen["qt"] = sorted(m for m in sys.modules if m.startswith("PySide6.Qt"))
        app.exit(0)

    window.first_painted.connect(splash.finish)
    window.first_painted.connect(painted)
    window.show()
    app.exec()
    window.shutdown()
    sys.stdout.write("REPORT " + json.dumps(seen) + "\\n")
    """
)


def test_no_lazy_module_before_first_paint(tmp_path: Path) -> None:
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in LAZY_MODULES:
        (stubs / f"{name}.py").write_text("LOADED = True\n", encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(stubs), *sys.path]))
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(tmp_path / "s.ini")],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(line.removeprefix("REPORT "))
    assert report["loaded"] == []
    assert set(report["qt"]) <= {
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtSvg",
        "PySide6.QtWidgets",
    }


def test_the_stand_ins_would_be_seen(tmp_path: Path) -> None:
    (tmp_path / "numpy.py").write_text("LOADED = True\n", encoding="utf-8")
    code = "import sys, protobench.lazy as l; l.numpy(); print('numpy' in sys.modules)"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), *sys.path]))
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert done.stdout.strip() == "True"
