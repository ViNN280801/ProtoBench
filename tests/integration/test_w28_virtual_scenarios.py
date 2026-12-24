"""W28 simulator scenarios on deterministic virtual clock with real wire frames.

Time base: simulated virtual nanoseconds (``VirtualClock`` + ``VirtualTimer``); no wall
sleeps. Each wire send executes ``build_frame`` and feeds real bytes into a real
``domain.simulator`` ``Device`` subclass; replies are produced by the device and
decoded from wire bytes before runner ``TxDoneEvent`` delivery.
"""

from __future__ import annotations

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.programs import ProgramService
from protobench.domain.program.runner import (
    Cancel,
    CleanupVerdict,
    HoldChoice,
    PauseCommand,
    ResumeCommand,
    RunOutcome,
    RunState,
    SendAt,
    StopCommand,
)

from integration.w28_fixtures import (
    NS,
    PhotometerSim,
    ThermostatSim,
    VirtualRig,
    emergency_tree,
    load_experiment,
    photometer_protocol,
    t2_tree,
    t4_tree,
    t5_tree,
    t7_tree,
    t9_tree,
    thermostat_protocol,
)


def test_w28_es_t2_thermostat_oscillates_settle_exact_deadline_hold_stop_lamp_off() -> None:
    rig = VirtualRig(start_ns=1_000_000_000)
    dev = ThermostatSim(osc_amp=0.3, start_target=25.0)
    h = rig.add_handle("s_th", thermostat_protocol(), dev)
    doc = load_experiment(t2_tree(hold_timeout_ms=10_000))
    svc = ProgramService(rig.clock, rig.timer)
    svc.start(doc, {"th": "s_th"}, {"s_th": h})

    t0 = rig.clock.now_ns
    deadline = t0 + 200 * NS
    rig.advance_to(deadline - 1)
    st_pre = svc.state
    assert st_pre is RunState.RUNNING, "settle must not time out before its exact deadline"

    rig.advance_to(deadline)
    st_at = svc.state
    assert st_at is RunState.HOLD
    assert svc.runner is not None
    hold_entries = [e for e in svc.runner.journal if e.kind == "state" and e.detail == "hold"]
    assert len(hold_entries) == 1 and hold_entries[0].run_ns == 200 * NS
    assert svc.runner.last_error is not None
    assert svc.runner.last_error.code == "program.error.step_timeout"
    assert dev.read_count >= 5

    rig.advance_ms(15)
    st_hold = svc.state
    assert st_hold is RunState.HOLD
    stop_ns = rig.clock.now_ns
    svc.on_event(StopCommand(stop_ns, emergency=False))
    st_stop = svc.state
    assert st_stop is RunState.STOPPING
    assert rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=1000, step_ms=1)

    assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
    assert svc.done.verdicts["th"] is CleanupVerdict.DONE
    assert dev.lamp_on is False and dev.heater_on is False
    wire_after_stop = [name for t, name, _b in h.wire_events if t >= stop_ns]
    assert wire_after_stop == ["lamp_off"], (wire_after_stop, h.wire_events[-5:])


def test_w28_es_t4_photometer_gone_hold_timeout_unreachable_cleanup_failed() -> None:
    rig = VirtualRig(start_ns=1_000_000_000)
    th_dev, ph_dev = ThermostatSim(), PhotometerSim()
    th_h = rig.add_handle("s_th", thermostat_protocol(), th_dev)
    ph_h = rig.add_handle("s_ph", photometer_protocol(), ph_dev)
    doc = load_experiment(t4_tree(hold_timeout_ms=400))
    ctl = ProgramRunController(rig.clock, rig.timer)
    assert ctl.start(doc, {"th": "s_th", "ph": "s_ph"}, {"s_th": th_h, "ph": ph_h})

    ph_dev.link_lost = True
    ph_h.set_link_state("closed")
    rig.advance_ms(1)
    st_hold = ctl.state
    assert st_hold is RunState.HOLD and ctl.held_step_id == "m_ph" and ctl.held_role_id == "ph"
    assert ctl.disconnected_sessions == frozenset({"s_ph"})
    hold_deadline = ctl.hold_deadline_ns
    assert hold_deadline is not None

    rig.advance_to(hold_deadline - 1)
    st_pre = ctl.state
    assert st_pre is RunState.HOLD
    rig.advance_to(hold_deadline)
    st_to = ctl.state
    assert st_to is RunState.STOPPING

    assert rig.pump_until(lambda: ctl.state is RunState.FINISHED, timeout_ms=2000, step_ms=1)
    assert ctl.outcome is RunOutcome.FAILED and str(ctl.outcome) == "failed"
    assert ctl.verdicts["ph"] is CleanupVerdict.NOT_REACHABLE
    assert str(ctl.verdicts["ph"]) == "not reachable"
    assert ctl.verdicts["th"] is CleanupVerdict.DONE
    assert ctl.role_state("th") == "safe" and ctl.role_state("ph") == "unsafe"
    assert ph_h.reconnect_calls >= 1
    assert "lamp_off" not in ph_dev.commands
    assert th_dev.commands.count("lamp_off") == 1 and th_dev.lamp_on is False
    assert ctl.unconfirmed["ph"] == ("lamp_off",)


def test_w28_es_t5_thermostat_stops_answering_in_cleanup_deadline_and_stage_parallel() -> None:
    rig = VirtualRig(start_ns=1_000_000_000)
    th_dev, ph_dev = ThermostatSim(), PhotometerSim()
    th_dev.drop_cmd = "lamp_off"
    th_h = rig.add_handle("s_th", thermostat_protocol(), th_dev)
    ph_h = rig.add_handle("s_ph", photometer_protocol(), ph_dev)
    doc = load_experiment(t5_tree(th_deadline_ms=300))
    ctl = ProgramRunController(rig.clock, rig.timer)
    assert ctl.start(doc, {"th": "s_th", "ph": "s_ph"}, {"s_th": th_h, "ph": ph_h})
    assert rig.pump_until(lambda: ctl.state is RunState.STOPPING, timeout_ms=1000, step_ms=1)
    t_clean = rig.clock.now_ns

    rig.advance_ms(10)
    assert ctl.verdicts.get("ph") is CleanupVerdict.DONE, "photometer not delayed by thermostat"
    st_mid = ctl.state
    assert st_mid is RunState.STOPPING
    assert ctl.cleanup_stage_info == (1, 1)

    rig.advance_to(t_clean + 299 * NS)
    st_299 = ctl.state
    assert st_299 is RunState.STOPPING and ctl.verdicts.get("th") is None
    rig.advance_to(t_clean + 300 * NS)
    st_300 = ctl.state
    assert st_300 is RunState.FINISHED, "cleanup ended at exact stage block deadline sum"
    assert rig.clock.now_ns - t_clean == 300 * NS
    assert ctl.verdicts["th"] is CleanupVerdict.FAILED
    assert ctl.verdicts["ph"] is CleanupVerdict.DONE
    assert ctl.role_state("th") == "unsafe" and ctl.role_state("ph") == "safe"
    assert "lamp_off" in ctl.unconfirmed["th"]
    assert ctl.outcome is RunOutcome.COMPLETED


def test_w28_es_t7_pause_100s_periodic_loop_no_program_wire_monitor_continues_phase_no_burst() -> (
    None
):
    rig = VirtualRig(start_ns=1_000_000_000)
    dev = ThermostatSim()
    h = rig.add_handle("s_th", thermostat_protocol(), dev)
    doc = load_experiment(t7_tree(count=300))
    svc = ProgramService(rig.clock, rig.timer)
    svc.start(doc, {"th": "s_th"}, {"s_th": h})
    rig.advance_ms(3500)
    set_before = [
        t for t, name in zip(dev.frame_times_ns, dev.commands, strict=True) if name == "set_t"
    ]
    assert len(set_before) >= 3

    svc.on_event(PauseCommand(rig.clock.now_ns))
    p0 = rig.clock.now_ns
    st_p0 = svc.state
    assert st_p0 is RunState.PAUSED
    rig.advance_ms(100_000)
    p1 = rig.clock.now_ns
    st_p1 = svc.state
    assert st_p1 is RunState.PAUSED

    during_names = [
        name for t, name in zip(dev.frame_times_ns, dev.commands, strict=True) if p0 < t <= p1
    ]
    assert during_names.count("set_t") == 0, "zero program commands on wire while paused"
    assert during_names.count("read_t") >= 350, "monitor kept polling during 100 s pause"

    svc.on_event(ResumeCommand(p1))
    st_r = svc.state
    assert st_r is RunState.RUNNING
    rig.advance_ms(5000)
    set_after = [
        t
        for t, name in zip(dev.frame_times_ns, dev.commands, strict=True)
        if name == "set_t" and t >= p1
    ]
    offsets_ms = [(t - p1) // NS for t in set_after]
    assert offsets_ms == [0, 1000, 2000, 3000, 4000, 5000]
    diffs = [b - a for a, b in zip(set_after, set_after[1:], strict=False)]
    assert all(d == 1000 * NS for d in diffs)
    svc.on_event(StopCommand(rig.clock.now_ns, emergency=True))
    assert rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=2000)
    assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED


def test_w28_p10_virtual_reconnect_budget_offers_retry_when_open() -> None:
    rig = VirtualRig()
    dev = PhotometerSim()
    h = rig.add_handle("s_ph", photometer_protocol(), dev)
    assert h.link_state == "open" and h.reconnect_calls == 0

    tree = t9_tree(measure_timeout_ms=200)
    tree["fault_policy"]["reconnect_wait_ms"] = 120
    tree["fault_policy"]["hold_timeout_ms"] = 1000
    doc = load_experiment(tree)
    ctl = ProgramRunController(rig.clock, rig.timer)
    assert ctl.start(doc, {"ph": "s_ph"}, {"s_ph": h})
    h.set_link_state("reconnecting")
    rig.advance_ms(1)
    st_hold = ctl.state
    assert st_hold is RunState.HOLD and ctl.disconnected_sessions == frozenset({"s_ph"})
    rig.advance_ms(130)
    st_after = ctl.state
    assert st_after is RunState.HOLD
    runner = ctl.service.runner
    assert runner is not None
    assert any(e.kind == "reconnect_timeout" for e in runner.journal)
    h.set_link_state("open")
    rig.advance_ms(1)
    st_reopen = ctl.state
    assert st_reopen is RunState.HOLD, "retry offered when session open again; operator decides"
    assert ctl.hold_decision(HoldChoice.RETRY) is True
    assert rig.pump_until(lambda: ctl.state is RunState.FINISHED, timeout_ms=2000)
    assert ctl.outcome is RunOutcome.COMPLETED


def test_w28_emergency_stop_virtual_wire_only_cleanup_and_cancel_first() -> None:
    rig = VirtualRig(start_ns=1_000_000_000)
    th_dev, ph_dev = ThermostatSim(), PhotometerSim()
    th_dev.reply_delay_ns = 50 * NS
    ph_dev.reply_delay_ns = 50 * NS
    th_h = rig.add_handle("s_th", thermostat_protocol(), th_dev)
    ph_h = rig.add_handle("s_ph", photometer_protocol(), ph_dev)
    doc = load_experiment(emergency_tree())
    actions: list[tuple[int, str, bool]] = []
    cancels: list[str] = []

    def listen(a: object) -> None:
        if isinstance(a, SendAt):
            actions.append((rig.clock.now_ns, a.command_id, a.is_cleanup))
        elif isinstance(a, Cancel):
            cancels.append(a.session_id)

    svc = ProgramService(rig.clock, rig.timer, listener=listen)
    svc.start(doc, {"th": "s_th", "ph": "s_ph"}, {"s_th": th_h, "s_ph": ph_h})
    rig.advance_ms(15)
    assert "read_t" in th_dev.commands and "measure" in ph_dev.commands
    stop_ns = rig.clock.now_ns
    svc.on_event(StopCommand(stop_ns, emergency=True))
    assert rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=2000)

    th_wire_after = [
        name for t, name in zip(th_dev.frame_times_ns, th_dev.commands, strict=True) if t >= stop_ns
    ]
    ph_wire_after = [
        name for t, name in zip(ph_dev.frame_times_ns, ph_dev.commands, strict=True) if t >= stop_ns
    ]
    assert th_wire_after == ["lamp_off"] and ph_wire_after == ["lamp_off"]
    post_stop_sends = [x for x in actions if x[2] is False and x[0] >= stop_ns]
    assert post_stop_sends == [], (post_stop_sends, actions)
    assert set(cancels) == {"s_th", "s_ph"}
    assert th_dev.lamp_on is False and ph_dev.lamp_on is False
    assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
