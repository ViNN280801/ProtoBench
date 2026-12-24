"""W28 Qt tests: real qtbot widget clicks on Hold/rebind/reconnect/cleanup/prompt UI.

All run timers are driven by ``VirtualClock``/``VirtualTimer`` (no wall sleeps);
``qtbot.mouseClick`` dispatches real widget mouse events on visible widgets.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QWidget
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import ExperimentEditor
from protobench.application.settings.app_keys import PROGRAM_FOLLOW
from protobench.domain.program.runner import CleanupVerdict, RunOutcome, RunState
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.program_tab.panels import SessionChoice

from integration.w28_fixtures import (
    BAD_PROTOCOL_ID,
    PH_PROTOCOL_ID,
    PhotometerSim,
    ThermostatSim,
    VirtualRig,
    VirtualSimHandle,
    base_tree,
    load_experiment,
    photometer_protocol,
    t5_tree,
    t9_tree,
    thermostat_protocol,
)

FORBIDDEN_CHARS = tuple(chr(c) for c in (0x0451, 0x0401, 0x2013, 0x2014, 0x00AB, 0x00BB))
QWIDGET_MAX_W = 10_000

pytestmark = pytest.mark.qt


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> Iterator[UiContext]:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    c = build(app, tmp_path / "settings.ini")
    yield c
    c.translator.set_language("en")


def _cs(obj: Any) -> str:
    return str(obj.state.value)


def _click(qtbot: Any, w: QWidget) -> None:
    assert shiboken6.isValid(w)
    parent = w.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            parent.ensureWidgetVisible(w)
            break
        parent = parent.parentWidget()
    QApplication.processEvents()
    qtbot.mouseClick(w, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def _area_with(
    qtbot: QtBot,
    ctx: UiContext,
    tree: dict[str, Any],
    rig: VirtualRig,
    handles: Mapping[str, VirtualSimHandle],
    bindings: Mapping[str, str],
    choices: Sequence[SessionChoice] = (),
) -> ProgramsArea:
    codec = ExperimentCodec(importlib.import_module)
    doc = load_experiment(tree)
    files = Files(codec, "0.1.0.0")
    choices_t = tuple(choices) or tuple(
        SessionChoice(session_id=sid, title=sid, protocol_id=PH_PROTOCOL_ID) for sid in handles
    )
    area = ProgramsArea(
        ctx,
        codec=codec,
        files=files,
        handles=dict(handles),
        bindings=dict(bindings),
        session_choices=list(choices_t),
        clock=rig.clock,
        timer=rig.timer,
        editor=ExperimentEditor(doc, codec=codec, files=files),
    )
    qtbot.addWidget(area)
    area.show()
    QApplication.processEvents()
    return area


@pytest.fixture
def area_guard() -> Iterator[Any]:
    areas: list[ProgramsArea] = []

    def register(a: ProgramsArea) -> ProgramsArea:
        areas.append(a)
        return a

    yield register
    for a in areas:
        if shiboken6.isValid(a):
            a.shutdown()
            assert not a._ui_timer.isActive()
            a.close()


def _hold_ph_area(
    qtbot: QtBot,
    ctx: UiContext,
    area_guard: Any,
    *,
    drop_measure: bool = True,
) -> tuple[ProgramsArea, VirtualRig, VirtualSimHandle, PhotometerSim]:
    rig = VirtualRig()
    dev = PhotometerSim()
    if drop_measure:
        dev.drop_measure_from = 1
    h = rig.add_handle("sess_old", photometer_protocol(), dev)
    area = area_guard(
        _area_with(
            qtbot,
            ctx,
            t9_tree(measure_timeout_ms=150),
            rig,
            {"sess_old": h},
            {"ph": "sess_old"},
        )
    )
    assert area.start_run()
    assert rig.pump_until(lambda: _cs(area.controller) == "hold", timeout_ms=2000)
    QApplication.processEvents()
    assert area.hold_panel.isVisible()
    return area, rig, h, dev


def test_w28_qt_hold_reconnect_and_retry_clicks_then_cleanup_ack(
    qtbot: QtBot, ctx: UiContext, area_guard: Any
) -> None:
    area, rig, h, dev = _hold_ph_area(qtbot, ctx, area_guard, drop_measure=True)
    h.set_link_state("closed")
    rig.advance_ms(2)
    QApplication.processEvents()
    assert _cs(area.controller) == "hold"

    assert area.hold_panel.reconnect_button.text() == ctx.t("programs.hold.reconnect")
    _click(qtbot, area.hold_panel.reconnect_button)
    rig.advance_ms(2)
    assert h.reconnect_calls >= 1 and h.link_state == "open"
    assert _cs(area.controller) == "hold"

    dev.drop_measure_from = None
    _click(qtbot, area.hold_panel.retry_button)
    assert _cs(area.controller) == "running"
    assert rig.pump_until(lambda: _cs(area.controller) == "finished", timeout_ms=3000)
    QApplication.processEvents()
    assert area.controller.outcome is RunOutcome.COMPLETED
    cp = area.cleanup_panel
    assert cp.isVisible() and not cp.acknowledged
    assert not area._ui_timer.isActive(), "UI timer stopped on run finish"
    _click(qtbot, cp.ack_button)
    cp2 = area.cleanup_panel
    assert cp2.acknowledged
    assert not cp2.isVisible()


def test_w28_qt_hold_skip_and_stop_buttons_real_clicks(
    qtbot: QtBot, ctx: UiContext, area_guard: Any
) -> None:
    area_skip, rig_skip, _h, _d = _hold_ph_area(qtbot, ctx, area_guard, drop_measure=True)
    _click(qtbot, area_skip.hold_panel.skip_button)
    assert rig_skip.pump_until(
        lambda: area_skip.controller.state == RunState.FINISHED, timeout_ms=3000
    )
    assert area_skip.controller.outcome is RunOutcome.COMPLETED
    area_skip.shutdown()

    area_stop, rig_stop, _h2, _d2 = _hold_ph_area(qtbot, ctx, area_guard, drop_measure=True)
    _click(qtbot, area_stop.hold_panel.stop_button)
    st_s = area_stop.controller.state
    assert st_s in (RunState.STOPPING, RunState.FINISHED)
    assert rig_stop.pump_until(
        lambda: area_stop.controller.state == RunState.FINISHED, timeout_ms=3000
    )
    assert area_stop.controller.outcome is RunOutcome.FAILED
    assert area_stop.controller.verdicts["ph"] is CleanupVerdict.DONE


def test_w28_qt_rebind_compatible_and_incompatible_combo_clicks(
    qtbot: QtBot, ctx: UiContext, area_guard: Any
) -> None:
    rig = VirtualRig()
    dev_old = PhotometerSim()
    dev_old.drop_measure_from = 1
    h_old = rig.add_handle("sess_old", photometer_protocol(), dev_old)
    h_new = rig.add_handle("sess_new", photometer_protocol(), PhotometerSim())
    bad_proto = photometer_protocol(BAD_PROTOCOL_ID, compatible=False)
    h_bad = rig.add_handle("sess_bad", bad_proto, PhotometerSim())
    choices = [
        SessionChoice(session_id="sess_old", title="Old meter", protocol_id=PH_PROTOCOL_ID),
        SessionChoice(session_id="sess_new", title="Second meter", protocol_id=PH_PROTOCOL_ID),
        SessionChoice(session_id="sess_bad", title="Foreign meter", protocol_id=BAD_PROTOCOL_ID),
    ]
    area = area_guard(
        _area_with(
            qtbot,
            ctx,
            t9_tree(measure_timeout_ms=150),
            rig,
            {"sess_old": h_old, "sess_new": h_new, "sess_bad": h_bad},
            {"ph": "sess_old"},
            choices,
        )
    )
    assert area.start_run()
    assert rig.pump_until(lambda: _cs(area.controller) == "hold", timeout_ms=2000)
    QApplication.processEvents()

    combo = area.hold_panel.rebind_combo
    idx_bad = combo.findData("sess_bad")
    assert idx_bad > 0
    combo.setCurrentIndex(idx_bad)
    _click(qtbot, area.hold_panel.rebind_button)
    assert _cs(area.controller) == "hold"
    assert area.bindings()["ph"] == "sess_old"
    fb = area.hold_panel.rebind_feedback_label.text()
    assert fb and "ph" in fb and not fb.startswith("programs.")
    assert h_bad.device.commands.count("measure") == 0

    old_measures = dev_old.commands.count("measure")
    idx_new = combo.findData("sess_new")
    assert idx_new > 0
    combo.setCurrentIndex(idx_new)
    _click(qtbot, area.hold_panel.rebind_button)
    assert area.hold_panel.rebind_feedback_label.text() == ctx.t(
        "programs.hold.rebind_feedback_ok", role="ph", session="sess_new"
    )
    assert rig.pump_until(lambda: _cs(area.controller) == "finished", timeout_ms=3000)
    assert area.bindings()["ph"] == "sess_new"
    assert h_new.device.commands.count("measure") >= 1
    assert dev_old.commands.count("measure") == old_measures


def test_w28_qt_abandon_cleanup_nonblocking_confirm_and_cancel_clicks(
    qtbot: QtBot, ctx: UiContext, area_guard: Any
) -> None:
    tree = t5_tree(th_deadline_ms=20_000)
    tree["roles"] = [r for r in tree["roles"] if r["id"] == "th"]
    tree["program"] = [p for p in tree["program"] if p.get("send", {}).get("role") != "ph"]
    rig = VirtualRig()
    th_dev = ThermostatSim()
    th_dev.drop_cmd = "lamp_off"
    th_h = rig.add_handle("s_th", thermostat_protocol(), th_dev)
    area = area_guard(_area_with(qtbot, ctx, tree, rig, {"s_th": th_h}, {"th": "s_th"}))
    _click(qtbot, area.buttons["run"])
    assert rig.pump_until(lambda: _cs(area.controller) == "stopping", timeout_ms=2000)
    QApplication.processEvents()
    assert area.abandon_button.isEnabled()

    _click(qtbot, area.abandon_button)
    box1 = area._abandon_box
    assert box1 is not None and shiboken6.isValid(box1) and box1.isVisible()
    assert QApplication.activeModalWidget() is None, "confirmation is non-modal/non-blocking"
    assert _cs(area.controller) == "stopping"
    no_btn = box1.findChild(QPushButton, "programs_abandon_confirm_no")
    assert no_btn is not None and no_btn.text() == ctx.t("common.cancel")
    _click(qtbot, no_btn)
    assert not box1.isVisible() and _cs(area.controller) == "stopping"

    _click(qtbot, area.abandon_button)
    box2 = area._abandon_box
    assert box2 is not None and box2.isVisible()
    yes_btn = box2.findChild(QPushButton, "programs_abandon_confirm_yes")
    assert yes_btn is not None and yes_btn.text() == ctx.t("programs.cleanup.abandon_confirm")
    _click(qtbot, yes_btn)
    QApplication.processEvents()
    assert _cs(area.controller) == "finished"
    assert area.controller.role_state("th") == "unsafe"
    assert area.controller.verdicts["th"] is CleanupVerdict.FAILED
    assert area.cleanup_panel.isVisible()
    assert "lamp_off" in area.cleanup_panel.body_label.text()


def test_w28_qt_second_stop_click_escalates_to_emergency(
    qtbot: QtBot, ctx: UiContext, area_guard: Any
) -> None:
    tree = base_tree("w28_second_stop_ui")
    tree["roles"] = [
        {
            "id": "th",
            "protocol": {"id": "w28_thermostat"},
            "response_timeout_ms": 5000,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 1000,
                "steps": [
                    {
                        "id": "coff",
                        "kind": "send",
                        "send": {"role": "th", "command": "lamp_off", "timeout_ms": 500},
                    }
                ],
            },
        }
    ]
    tree["program"] = [
        {
            "id": "slow",
            "kind": "send",
            "send": {
                "role": "th",
                "command": "set_t",
                "params": {"target": 40},
                "timeout_ms": 5000,
            },
        }
    ]
    rig = VirtualRig()
    th_dev = ThermostatSim()
    th_dev.reply_delay_ns = 3000 * 1_000_000
    th_h = rig.add_handle("s_th", thermostat_protocol(), th_dev)
    area = area_guard(_area_with(qtbot, ctx, tree, rig, {"s_th": th_h}, {"th": "s_th"}))
    _click(qtbot, area.buttons["run"])
    rig.advance_ms(1)
    assert _cs(area.controller) == "running"
    stop_b = area.buttons["stop"]
    _click(qtbot, stop_b)
    assert area.controller.stop_pending and _cs(area.controller) == "running"
    _click(qtbot, stop_b)
    assert _cs(area.controller) == "stopping", "second Stop escalates to emergency at once"
    assert rig.pump_until(lambda: _cs(area.controller) == "finished", timeout_ms=2000)
    assert th_dev.lamp_on is False


def test_w28_qt_locales_retranslate_typography_layout_accessible_and_settings(
    qtbot: QtBot, ctx: UiContext, area_guard: Any
) -> None:
    ctx.settings.set(PROGRAM_FOLLOW, False)
    area, _rig, _h, _d = _hold_ph_area(qtbot, ctx, area_guard, drop_measure=True)
    assert area.follow.isChecked() is False

    widgets = [
        area.hold_panel.retry_button,
        area.hold_panel.skip_button,
        area.hold_panel.reconnect_button,
        area.hold_panel.stop_button,
        area.hold_panel.rebind_button,
        area.hold_panel.rebind_combo,
        area.abandon_button,
        area.emergency_button,
    ]
    for lang in ("en", "ru"):
        ctx.translator.set_language(lang)
        t = ctx.t
        assert area.hold_panel.retry_button.text() == t("programs.hold.retry")
        assert area.hold_panel.skip_button.text() == t("programs.hold.skip")
        assert area.hold_panel.reconnect_button.text() == t("programs.hold.reconnect")
        assert area.hold_panel.rebind_button.text() == t("programs.hold.rebind_retry")
        assert area.abandon_button.text() == t("programs.cleanup.abandon")
        for w in widgets:
            assert w.accessibleName(), (lang, w.objectName())
            assert w.maximumWidth() > QWIDGET_MAX_W, (w.objectName(), w.maximumWidth())
            assert w.maximumWidth() - w.minimumWidth() > 0
        texts = [
            area.hold_panel.reconnect_button.text(),
            area.hold_panel.rebind_button.text(),
            t("programs.cleanup.abandon_text"),
            area.hold_panel.rebind_feedback_label.text(),
        ]
        for text in texts:
            for bad in FORBIDDEN_CHARS:
                assert bad not in text, (lang, text)
        for size in ((640, 420), (1000, 700), (1600, 1000)):
            area.resize(*size)
            lay = area.layout()
            if lay is not None:
                lay.activate()
            assert area.hold_panel.rebind_combo.width() <= area.width() + 1
    area.shutdown()
    assert not area._ui_timer.isActive()


def test_w28_qt_operator_prompt_nonmodal_and_real_button_clicks(
    qtbot: QtBot, ctx: UiContext, area_guard: Any
) -> None:
    tree = base_tree("w28_prompt_ui")
    tree["roles"] = [{"id": "th", "protocol": {"id": "w28_thermostat"}, "response_timeout_ms": 100}]
    tree["variables"] = [{"id": "note", "type": "string", "initial": ""}]
    tree["program"] = [
        {"id": "p1", "kind": "prompt", "message": "Proceed?", "mode": "confirm"},
        {"id": "p2", "kind": "prompt", "message": "Note text", "mode": "input", "variable": "note"},
    ]
    rig = VirtualRig()
    h = rig.add_handle("s_th", thermostat_protocol(), ThermostatSim())
    area = area_guard(_area_with(qtbot, ctx, tree, rig, {"s_th": h}, {"th": "s_th"}))
    _click(qtbot, area.buttons["run"])
    rig.advance_ms(1)
    QApplication.processEvents()
    assert area.controller.prompts and area.prompt.isVisible()
    assert QApplication.activeModalWidget() is None
    assert area.emergency_button.isEnabled()

    _click(qtbot, area.prompt_no)
    rig.advance_ms(1)
    QApplication.processEvents()
    assert area.prompt.isVisible() and area.prompt_input.isVisible()
    area.prompt_input.setText("operator-note")
    _click(qtbot, area.prompt_continue)
    assert area.controller.variables["note"] == "operator-note"
    assert rig.pump_until(lambda: _cs(area.controller) == "finished", timeout_ms=2000)
