"""Auto last-look restore stays lazy until after MainWindow.first_painted (PS 14.3)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.plot_templates import PlotTemplateStore
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.areas.plots import PlotsArea

pytestmark = pytest.mark.qt

SCRIPT = textwrap.dedent(
    """
    import json, os, sys
    from pathlib import Path
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from protobench.app import build
    from protobench.application.settings.app_keys import CONFIRM_EXIT
    from protobench.presentation.main_window import MainWindow

    app = QApplication(sys.argv[:1])
    ctx = build(app, Path(sys.argv[1]))
    ctx.settings.set(CONFIRM_EXIT, False)
    win = MainWindow(ctx)
    tab = win.tab_for(win.sessions.sessions[0])
    seen = {}

    def painted():
        assert "pyqtgraph" not in sys.modules, "pyqtgraph imported before first_painted"
        assert "numpy" not in sys.modules, "numpy imported before first_painted"
        seen["pg_at_first_paint"] = "pyqtgraph" in sys.modules
        seen["np_at_first_paint"] = "numpy" in sys.modules
        seen["canvases_at_first_paint"] = len(tab.plots.canvases)

    win.first_painted.connect(painted)
    tab.work.setCurrentWidget(tab.plots)
    win.show()
    QTimer.singleShot(400, app.quit)
    app.exec()
    seen["canvases_after"] = len(tab.plots.canvases)
    seen["title_after"] = tab.plots.canvases[0].settings.title_text if tab.plots.canvases else ""
    seen["pg_after"] = "pyqtgraph" in sys.modules
    win.shutdown()
    sys.stdout.write("REPORT " + json.dumps(seen) + "\\n")
    sys.stdout.flush()
    os._exit(0)
    """
)


def test_auto_last_look_restores_after_first_painted_in_real_main_window(tmp_path: Path) -> None:
    from protobench.application.settings.app_keys import build_registry
    from protobench.application.settings.facade import Settings
    from protobench.infrastructure.settings_qt import QSettingsStore

    ini = tmp_path / "startup.ini"
    settings = Settings(QSettingsStore(ini), build_registry("en", []))
    look = PlotSettings(
        title_text="Persisted lazy look",
        curves=(CurveSettings(id="c1", title="A", field="I"),),
    )
    assert PlotTemplateStore(settings).save_last_look(look).ok
    settings.sync()

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="offscreen",
        PYTHONPATH=os.pathsep.join(sys.path),
    )
    env.pop("TMPDIR", None)
    done = subprocess.run(
        [sys.executable, "-u", "-c", SCRIPT, str(ini)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(line.removeprefix("REPORT "))
    assert report == {
        "pg_at_first_paint": False,
        "np_at_first_paint": False,
        "canvases_at_first_paint": 0,
        "canvases_after": 1,
        "title_after": "Persisted lazy look",
        "pg_after": True,
    }


def test_shutdown_before_deferred_restore_cancels_timer(qtbot: QtBot, tmp_path: Path) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "close.ini")
    look = PlotSettings(
        title_text="Never restored",
        curves=(CurveSettings(id="c1", field="I"),),
    )
    assert PlotTemplateStore(ctx.settings).save_last_look(look).ok
    area = PlotsArea(ctx)
    qtbot.addWidget(area)
    assert area.settings.title_text == "Never restored"
    area.show()
    area.shutdown()
    area.shutdown()
    area.close()
    QTest.qWait(50)
    assert area.canvases == ()
    assert not area._timer.isActive()
    assert area._restore_timer is None
    ctx.translator.set_language("en")
