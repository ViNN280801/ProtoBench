"""W26 review fixes verified on real TCP loopback simulator sessions."""

from __future__ import annotations

import importlib
import sys
import shiboken6
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QCoreApplication
from PySide6.QtWidgets import QApplication

from protobench.application.experiment_editor import ExperimentEditor
from protobench.domain.model.experiment import SendStep
from protobench.domain.program.runner import RunState
from protobench.infrastructure.formats import ExperimentCodec
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from integration.w26_s5_fixtures import (
    ROLE_ID,
    SESSION_ID,
    RealTcpSessionRig,
    SpectroSimDevice,
    load_protocol,
    s5_experiment_tree,
    save_s5_file,
)

WL_TREE = {
    "format": "protobench.experiment",
    "format_version": 1,
    "app": {"version": "0.1.0.0"},
    "id": "pedit_tcp",
    "name": "Paused wavelength tuning",
    "roles": [{"id": ROLE_ID, "protocol": {"id": "spectro_demo"}, "response_timeout_ms": 1000}],
    "program": [
        {
            "id": "lp",
            "kind": "loop",
            "count": 40,
            "period_ms": 100,
            "steps": [
                {
                    "id": "sw",
                    "kind": "send",
                    "send": {
                        "role": ROLE_ID,
                        "command": "set_wl",
                        "params": {"wl": 500},
                        "timeout_ms": 500,
                    },
                }
            ],
        }
    ],
}


@pytest.mark.parametrize("case", [0, 1, 2])
def test_close_destroy_during_run_releases_lease_no_runtime_error(
    qtbot: Any, ui_ctx: UiContext, case: int
) -> None:
    codec = ExperimentCodec(importlib.import_module)
    doc = codec.validate(s5_experiment_tree(count=50, period_ms=100, timeout_ms=1000))
    dev = SpectroSimDevice(reply_delay_ns=0)
    rig = RealTcpSessionRig(dev, load_protocol())
    errors: list[str] = []
    old_hook = sys.excepthook

    def hook(t: type[BaseException], v: BaseException, tb: Any) -> None:
        errors.append(f"{t.__name__}: {v}")
        old_hook(t, v, tb)

    sys.excepthook = hook
    area = ProgramsArea(
        ui_ctx,
        editor=ExperimentEditor(doc.experiment, codec=codec),
        handles={SESSION_ID: rig.adapter},
        bindings={ROLE_ID: SESSION_ID},
    )
    try:
        rig.open()
        assert area.start_run()
        qtbot.waitUntil(lambda: dev.read_count >= 1, timeout=5000)
        area.shutdown()
        area.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
        QApplication.processEvents()
        assert not shiboken6.isValid(area)
        qtbot.waitUntil(
            lambda: rig.session.manual_allowed and not rig.session._experiment_running,
            timeout=3000,
        )
        assert errors == [], errors
    finally:
        sys.excepthook = old_hook
        if shiboken6.isValid(area):
            area.shutdown()
            area.deleteLater()
        rig.close()


def test_main_window_close_session_tab_during_run_releases_lease(
    qtbot: Any, ui_ctx: UiContext, tmp_path: Any
) -> None:
    from protobench.application.settings.app_keys import CONFIRM_EXIT

    ui_ctx.settings.set(CONFIRM_EXIT, False)
    dev = SpectroSimDevice(reply_delay_ns=0)
    rig = RealTcpSessionRig(dev, load_protocol())
    win = MainWindow(ui_ctx)
    errors: list[str] = []
    old_hook = sys.excepthook

    def hook(t: type[BaseException], v: BaseException, tb: Any) -> None:
        errors.append(f"{t.__name__}: {v}")
        old_hook(t, v, tb)

    sys.excepthook = hook
    try:
        tab = win.tab_for(win.sessions.sessions[0])
        p = tmp_path / "close_active.json"
        save_s5_file(p, s5_experiment_tree(count=50, period_ms=100))
        assert tab.programs.open_from_path(p)
        tab.programs.set_handles({SESSION_ID: rig.adapter}, {ROLE_ID: SESSION_ID})
        rig.open()
        assert tab.programs.start_run()
        qtbot.waitUntil(lambda: dev.read_count >= 1, timeout=5000)
        win.close_session(0)
        qtbot.waitUntil(
            lambda: rig.session.manual_allowed and not rig.session._experiment_running,
            timeout=3000,
        )
        assert errors == [], errors
    finally:
        sys.excepthook = old_hook
        win.shutdown()
        win._closing_confirmed = True
        win.close()
        win.deleteLater()
        rig.close()


def test_paused_param_update_reaches_wire_undo_and_invalid_refused(
    qtbot: Any, ui_ctx: UiContext
) -> None:
    codec = ExperimentCodec(importlib.import_module)
    doc = codec.validate(WL_TREE)
    dev = SpectroSimDevice(reply_delay_ns=0)
    rig = RealTcpSessionRig(dev, load_protocol())
    area = ProgramsArea(
        ui_ctx,
        editor=ExperimentEditor(doc.experiment, codec=codec),
        handles={SESSION_ID: rig.adapter},
        bindings={ROLE_ID: SESSION_ID},
    )
    qtbot.addWidget(area)
    try:
        rig.open()
        assert area.start_run()
        qtbot.waitUntil(lambda: dev.wavelength_nm == 500, timeout=5000)
        area.buttons["pause"].click()
        qtbot.waitUntil(lambda: area.controller.state is RunState.PAUSED, timeout=5000)
        runner = area.controller.service.runner
        assert runner is not None
        pins_before = runner.pinned_snapshots

        # Undo of paused param edit before resume resumes with original 500.
        assert area.editor.set_send_param("sw", "wl", 888)
        assert area.undo_edit()
        sw_step = area.editor.find_step("sw")
        assert isinstance(sw_step, SendStep)
        assert dict(sw_step.send.params)["wl"] == 500

        # Invalid paused param expression refuses resume atomically and stays paused.
        assert area.editor.set_send_param("sw", "wl", "(", expression=True)
        area._refresh_all()
        assert not area.start_run()
        assert area.controller.state is RunState.PAUSED
        assert not area.problem_banner.isHidden() and bool(area.problem_label.text())
        assert area.undo_edit()

        # Valid paused edit 777 reaches subsequent wire set_wl after resume.
        assert area.editor.set_send_param("sw", "wl", 777)
        area._refresh_all()
        assert area.start_run()
        assert area.editor.mode.value == "locked"
        assert not area.editor.set_send_param("sw", "wl", 999)
        qtbot.waitUntil(lambda: dev.wavelength_nm == 777, timeout=5000)
        assert runner.pinned_snapshots == pins_before

        area.shutdown()
        qtbot.waitUntil(lambda: rig.session.manual_allowed, timeout=3000)
    finally:
        area.shutdown()
        rig.close()
