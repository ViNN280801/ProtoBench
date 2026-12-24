"""W26 S5 (ES T12) on simulator through real codec, editor and W25 ProgramService."""

from __future__ import annotations

import importlib
import time
from pathlib import Path
from typing import Any

from PySide6.QtWidgets import QApplication
import pytest
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import ExperimentEditor
from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.programs import PerfCounterClock
from protobench.domain.model.experiment import ExperimentDocument, LoopStep, Step
from protobench.domain.program.runner import (
    CleanupVerdict,
    RunOutcome,
    RunState,
)
from protobench.infrastructure.formats import ExperimentCodec
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.program_tab.qt_timer import QtTimer
from integration.w26_s5_fixtures import (
    ROLE_ID,
    SESSION_ID,
    DirectSimulatorHandle,
    RealTcpSessionRig,
    SpectroSimDevice,
    load_protocol,
    s5_experiment_tree,
    save_s5_file,
)
from unit.test_w25_support import FakeClock, FakeTimer


def _state_of(obj: Any) -> Any:
    return obj.state


PROGRAM_STEPS_EXPECTED = {"s_power", "s_set_wl", "s_start", "s_read", "s_rec"}


def _step_ids(steps: tuple[Step, ...]) -> set[str]:
    out: set[str] = set()
    for s in steps:
        out.add(s.id)
        for attr in ("steps", "then_steps", "else_steps"):
            child = getattr(s, attr, None)
            if isinstance(child, tuple):
                out |= _step_ids(child)
    return out


def test_s5_t12_exact_10min_virtual_time_600_reads_via_editor_and_service(tmp_path: Path) -> None:
    codec = ExperimentCodec(importlib.import_module)
    protocol = load_protocol()
    tree = s5_experiment_tree(count=600, period_ms=1000, read_on_error="inherit", timeout_ms=2000)
    tree["x-s5-extra"] = {"schedule": "10min"}
    path = tmp_path / "s5_program.json"
    files = save_s5_file(path, tree)

    # Real codec load -> editor param edit -> undo -> save via codec/Files gate -> reload.
    editor = ExperimentEditor.open_file(path, codec=codec, files=files)
    assert editor.set_send_param("s_set_wl", "wl", 600)
    assert editor.undo() and editor.redo()
    assert editor.undo()
    save_result = editor.save()
    assert save_result.ok, save_result
    assert editor.merged_tree()["x-s5-extra"] == {"schedule": "10min"}

    model: ExperimentDocument = ExperimentEditor.open_file(path, codec=codec, files=files).model
    device = SpectroSimDevice()
    handle = DirectSimulatorHandle(SESSION_ID, protocol, device)
    clock = FakeClock(5_000_000_000_000)
    timer = FakeTimer(clock)
    ctl = ProgramRunController(clock, timer)

    wall_start = time.perf_counter()
    start_ns = clock.monotonic_ns()
    assert ctl.start(model, {ROLE_ID: SESSION_ID}, {SESSION_ID: handle})

    guard = 0
    while _state_of(ctl) is not RunState.FINISHED:
        timer.advance_to(clock.now_ns)
        if ctl.state is RunState.FINISHED:
            break
        nt = ctl.service.runner.next_timer_ns() if ctl.service.runner is not None else None
        assert nt is not None, "running periodic S5 loop must expose next timer wake"
        target = max(nt, clock.now_ns + 1_000_000)
        timer.advance_to(target)
        guard += 1
        assert guard < 50_000, "S5 run did not quiesce within step budget"

    wall_s = time.perf_counter() - wall_start
    sim_s = (ctl.done.at_ns - start_ns) / 1_000_000_000 if ctl.done is not None else 0.0
    assert wall_s < 10.0, f"S5 virtual run took too long in wall time: {wall_s:.3f}s"
    assert ctl.done is not None and ctl.done.outcome is RunOutcome.COMPLETED
    assert ctl.done.verdicts.get(ROLE_ID) is CleanupVerdict.DONE

    # Exact 1 s drift-free grid for all 600 read sends.
    assert len(handle.read_at_ns) == 600
    t_first = handle.read_at_ns[0]
    assert t_first is not None
    for k, at in enumerate(handle.read_at_ns):
        assert at is not None and (at - t_first) == k * 1_000_000_000, (k, at, t_first)
    assert 598.0 <= sim_s <= 601.5, sim_s

    # Simulator order: power -> wavelength -> start -> 600 reads -> cleanup lamp off.
    assert device.command_log[:3] == ["power", "set_wl", "start"]
    assert device.command_log[3:-1] == ["read"] * 600
    assert device.command_log[-1] == "lamp_off"
    assert len(device.command_log) == 604
    assert device.read_count == 600 and device.wavelength_nm == 540
    assert device.power_on is False and device.running is False

    # Journal shows every program leaf and cleanup step executed.
    journal_steps = (
        {e.step_id for e in ctl.service.runner.journal if e.step_id}
        if ctl.service.runner
        else set()
    )
    leaf_ids = {s.id for s in model.program if not isinstance(s, LoopStep)}
    leaf_ids |= _step_ids(model.program) - {s.id for s in model.program if isinstance(s, LoopStep)}
    assert leaf_ids | {"c_lamp_off"} <= journal_steps


def test_s5_real_tcp_loopback_600_reads_pause_resume_and_cleanup(
    qtbot: QtBot, tmp_path: Path
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "s5_tcp.ini")
    protocol = load_protocol()
    codec = ExperimentCodec(importlib.import_module)
    # Sequential 600-read loop (compressed tick spacing) -> exact 600 TCP round trips.
    tree = s5_experiment_tree(count=600, period_ms=None, read_on_error="skip", timeout_ms=2000)
    doc = codec.validate(tree)

    device = SpectroSimDevice(reply_delay_ns=0)
    rig = RealTcpSessionRig(device, protocol)
    try:
        rig.open()
        clock = PerfCounterClock()
        qt_timer = QtTimer(clock=clock)
        area = ProgramsArea(
            ctx,
            editor=ExperimentEditor(doc.experiment, codec=codec),
            codec=codec,
            handles={SESSION_ID: rig.adapter},
            bindings={ROLE_ID: SESSION_ID},
            clock=clock,
            timer=qt_timer,
        )
        qtbot.addWidget(area)
        area.show()
        area._select_step("s_read")

        wall_start = time.perf_counter()
        assert area.start_run() and _state_of(area.controller) is RunState.RUNNING
        assert area.editor.mode.value == "locked"

        # Pause mid-loop on real wire, verify no new program reads while paused.
        qtbot.waitUntil(lambda: device.read_count >= 3, timeout=10000)
        area.buttons["pause"].click()
        qtbot.waitUntil(lambda: area.controller.state is RunState.PAUSED, timeout=5000)
        qtbot.wait(80)
        paused_reads = device.read_count
        qtbot.wait(80)
        assert device.read_count == paused_reads, "program must not send new commands while paused"
        assert area.editor.mode.value == "params_only"
        area._select_step("s_set_wl")
        assert set(area.properties_panel.param_edits) == {"wl"}
        assert area.properties_panel.param_edits["wl"].text() == "540"

        # Resume and run to all 600 reads + cleanup.
        area.buttons["run"].click()
        assert _state_of(area.controller) is RunState.RUNNING
        qtbot.waitUntil(
            lambda: area.controller.state is RunState.FINISHED,
            timeout=30000,
        )
        wall_s = time.perf_counter() - wall_start

        assert area.controller.done is not None
        assert area.controller.done.outcome is RunOutcome.COMPLETED
        assert area.controller.done.verdicts.get(ROLE_ID) is CleanupVerdict.DONE
        assert device.read_count == 600 and len(device.command_log) == 604
        assert device.command_log[:3] == ["power", "set_wl", "start"]
        assert device.command_log[-1] == "lamp_off"
        assert device.power_on is False and device.running is False

        # Run view shows cleanup result and current step highlight is visible; ack hides panel.
        assert not area.cleanup_panel.isHidden()
        area.cleanup_panel.ack_button.click()
        assert area.cleanup_panel.isHidden()
        area.cleanup_panel.show_verdicts({ROLE_ID: CleanupVerdict.DONE})
        assert wall_s < 30.0
        area.shutdown()
        qt_timer.close()
    finally:
        rig.close()


def test_timeout_on_error_hold_retry_and_stop_policies_on_real_tcp_simulator(
    qtbot: QtBot, tmp_path: Path
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "s5_err.ini")
    protocol = load_protocol()
    codec = ExperimentCodec(importlib.import_module)

    # 1) HOLD: read dropped -> Hold banner -> recover and retry -> completed with cleanup done.
    tree_hold = s5_experiment_tree(count=2, period_ms=None, read_on_error="hold", timeout_ms=100)
    doc_hold = codec.validate(tree_hold)
    device = SpectroSimDevice(reply_delay_ns=0)
    device.drop_reads_from = 1
    rig = RealTcpSessionRig(device, protocol)
    try:
        rig.open()
        area = ProgramsArea(
            ctx,
            editor=ExperimentEditor(doc_hold.experiment, codec=codec),
            handles={SESSION_ID: rig.adapter},
            bindings={ROLE_ID: SESSION_ID},
        )
        qtbot.addWidget(area)
        area.show()
        assert area.start_run()
        qtbot.waitUntil(lambda: area.controller.state is RunState.HOLD, timeout=8000)
        assert not area.hold_panel.isHidden()
        assert area.hold_panel.title_label.text() == ctx.t("programs.hold.title")
        assert area.hold_panel.retry_button.text() == ctx.t("programs.hold.retry")
        assert area.hold_panel.reason_label.text()

        device.drop_reads_from = None  # device recovers; operator retries the failed step
        area.hold_panel.retry_button.click()
        qtbot.waitUntil(lambda: area.controller.state is RunState.FINISHED, timeout=15000)
        assert area.controller.done is not None
        assert area.controller.done.outcome is RunOutcome.COMPLETED
        assert area.controller.done.verdicts.get(ROLE_ID) is CleanupVerdict.DONE
        assert device.power_on is False  # cleanup lamp_off ran after recovery
        area.shutdown()
    finally:
        rig.close()

    # 2) STOP via program default (UX64 inherit): failed run still runs cleanup and shows it.
    tree_stop = s5_experiment_tree(
        count=3, period_ms=None, read_on_error="inherit", default_on_error="stop", timeout_ms=100
    )
    doc_stop = codec.validate(tree_stop)
    device2 = SpectroSimDevice(reply_delay_ns=0)
    device2.drop_reads_from = 1
    rig2 = RealTcpSessionRig(device2, protocol)
    try:
        rig2.open()
        area2 = ProgramsArea(
            ctx,
            editor=ExperimentEditor(doc_stop.experiment, codec=codec),
            handles={SESSION_ID: rig2.adapter},
            bindings={ROLE_ID: SESSION_ID},
        )
        qtbot.addWidget(area2)
        area2.show()
        assert area2.start_run()
        qtbot.waitUntil(lambda: area2.controller.state is RunState.FINISHED, timeout=10000)
        assert area2.controller.done is not None
        assert area2.controller.done.outcome is RunOutcome.FAILED
        assert area2.controller.done.verdicts.get(ROLE_ID) is CleanupVerdict.DONE
        assert device2.command_log[-1] == "lamp_off" and device2.power_on is False
        assert not area2.cleanup_panel.isHidden()
        assert area2._state.text() == ctx.t("programs.outcome.failed")
        area2.shutdown()
    finally:
        rig2.close()

    # 3) SKIP policy: dropped read skips step, run completes and cleanup succeeds.
    tree_skip = s5_experiment_tree(count=1, period_ms=None, read_on_error="skip", timeout_ms=100)
    doc_skip = codec.validate(tree_skip)
    device3 = SpectroSimDevice(reply_delay_ns=0)
    device3.drop_reads_from = 1
    rig3 = RealTcpSessionRig(device3, protocol)
    try:
        rig3.open()
        area3 = ProgramsArea(
            ctx,
            editor=ExperimentEditor(doc_skip.experiment, codec=codec),
            handles={SESSION_ID: rig3.adapter},
            bindings={ROLE_ID: SESSION_ID},
        )
        qtbot.addWidget(area3)
        assert area3.start_run()
        qtbot.waitUntil(lambda: area3.controller.state is RunState.FINISHED, timeout=10000)
        assert (
            area3.controller.done is not None
            and area3.controller.done.outcome is RunOutcome.COMPLETED
        )
        assert area3.controller.done.verdicts.get(ROLE_ID) is CleanupVerdict.DONE
        area3.shutdown()
    finally:
        rig3.close()


def test_prompt_step_and_graceful_stop_on_tcp_simulator(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "s5_prompt.ini")
    protocol = load_protocol()
    codec = ExperimentCodec(importlib.import_module)
    tree = s5_experiment_tree(count=100, period_ms=500, timeout_ms=2000)
    tree["program"].insert(
        3,
        {"id": "s_prompt", "kind": "prompt", "message": "Place cuvette", "mode": "info"},
    )
    doc = codec.validate(tree)
    device = SpectroSimDevice(reply_delay_ns=0)
    rig = RealTcpSessionRig(device, protocol)
    alerts: list[Any] = []
    monkeypatch.setattr(QApplication, "alert", staticmethod(lambda w, *a: alerts.append(w)))
    try:
        rig.open()
        area = ProgramsArea(
            ctx,
            editor=ExperimentEditor(doc.experiment, codec=codec),
            handles={SESSION_ID: rig.adapter},
            bindings={ROLE_ID: SESSION_ID},
        )
        qtbot.addWidget(area)
        area.show()
        assert area.start_run()
        qtbot.waitUntil(lambda: not area.prompt.isHidden(), timeout=5000)
        assert alerts and area.tab_suffix().find(ctx.t("programs.tab.prompt_suffix")) >= 0
        area.prompt_continue.click()
        assert area.prompt.isHidden()
        qtbot.waitUntil(lambda: device.read_count >= 1, timeout=5000)
        # Single step while running? Pause first then step once.
        area.buttons["pause"].click()
        qtbot.waitUntil(lambda: area.controller.state is RunState.PAUSED, timeout=5000)
        area.buttons["step"].click()
        # Stop with cleanup (second stop if still stopping -> non-crashing).
        area.buttons["stop"].click()
        qtbot.waitUntil(lambda: area.controller.state is RunState.FINISHED, timeout=15000)
        assert (
            area.controller.done is not None and area.controller.done.outcome is RunOutcome.STOPPED
        )
        assert area.controller.done.verdicts.get(ROLE_ID) is CleanupVerdict.DONE
        assert device.power_on is False
        area.shutdown()
    finally:
        rig.close()
