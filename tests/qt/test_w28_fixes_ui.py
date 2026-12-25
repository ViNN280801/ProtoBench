"""W28 R2 Qt regression: pre-leased session Start click shows localized preflight issue."""

from __future__ import annotations

import importlib
import time
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import ExperimentEditor
from protobench.application.programs import PerfCounterClock
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.program_tab.panels import SessionChoice

from integration.w28_fixtures import (
    MainTimer,
    PH_PROTOCOL_ID,
    PhotometerSim,
    TcpSimRig,
    load_experiment,
    photometer_protocol,
    t9_tree,
)

pytestmark = pytest.mark.qt


def _click(qtbot: Any, w: Any) -> None:
    qtbot.mouseClick(w, Qt.MouseButton.LeftButton)


def _st(obj: Any) -> str:
    return str(obj.state.value)


def test_w28_r2_qt_start_click_preleased_session_shows_issues_and_recovers(
    qtbot: QtBot, tmp_path: Path
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx: UiContext = build(app, tmp_path / "settings.ini")
    dev = PhotometerSim()
    rig = TcpSimRig(dev, photometer_protocol(), "s_r2_qt_busy", owner="w28-qt")
    rig.open()
    area: ProgramsArea | None = None
    ext = None
    try:
        clock = PerfCounterClock()
        timer = MainTimer(clock)
        codec = ExperimentCodec(importlib.import_module)
        files = Files(codec, "0.1.0.0")
        doc = load_experiment(t9_tree())
        sid = rig.session.session_id
        area = ProgramsArea(
            ctx,
            codec=codec,
            files=files,
            handles={sid: rig.handle},
            bindings={"ph": sid},
            session_choices=[SessionChoice(session_id=sid, title=sid, protocol_id=PH_PROTOCOL_ID)],
            clock=clock,
            timer=timer,
            editor=ExperimentEditor(doc, codec=codec, files=files),
        )
        qtbot.addWidget(area)
        area.show()
        QApplication.processEvents()

        ext = rig.session.acquire("external-terminal")
        run_btn = area.buttons["run"]
        assert run_btn.isEnabled()

        for lang in ("ru", "en"):
            ctx.translator.set_language(lang)
            expected = ctx.t("channel.error.session_busy")
            assert expected and expected != "channel.error.session_busy"
            QApplication.processEvents()
            _click(qtbot, run_btn)
            QApplication.processEvents()
            assert _st(area.controller) == "idle"
            assert not ext.released and rig.session._active_lease is ext
            assert not rig.session._experiment_running
            assert area.problem_banner.isVisible()
            txt = area.problem_label.text()
            assert expected in txt, txt
            assert "channel.error.session_busy" not in txt
            assert area.start_run() is False

        ext.release()
        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            rig.pump()
            timer.run_due()
            area.controller.service.pump()
            if rig.session._active_lease is None:
                break
            time.sleep(0.005)
        assert rig.session._active_lease is None

        _click(qtbot, run_btn)
        end = time.perf_counter() + 3.0
        while time.perf_counter() < end and _st(area.controller) == "idle":
            rig.pump()
            timer.run_due()
            area.controller.service.pump()
            QApplication.processEvents()
            time.sleep(0.005)
        assert _st(area.controller) == "running"
        area.controller.stop(emergency=True)
        end = time.perf_counter() + 4.0
        while time.perf_counter() < end and _st(area.controller) != "finished":
            rig.pump()
            timer.run_due()
            area.controller.service.pump()
            QApplication.processEvents()
            time.sleep(0.005)
        assert _st(area.controller) == "finished"
        assert dev.lamp_on is False and dev.commands.count("lamp_off") == 1
    finally:
        ctx.translator.set_language("en")
        if ext is not None and not ext.released:
            ext.release()
        if area is not None and shiboken6.isValid(area):
            area.shutdown()
            area.close()
        rig.close()
