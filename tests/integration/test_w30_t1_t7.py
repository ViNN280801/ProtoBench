"""W30 acceptance T1-T7 on product simulator world (ES 11.1 lines 1527-1533)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.programs import ProgramService
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import read_journal
from protobench.application.simulator_world import VirtualWorldRig
from protobench.domain.program.runner import (
    Cancel,
    CleanupVerdict,
    HoldChoice,
    HoldDecisionEvent,
    PauseCommand,
    Record,
    ResumeCommand,
    RunOutcome,
    RunState,
    SendAt,
    StopCommand,
)
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import WorldDevice
from protobench.domain.simulator.world_protocol import (
    model_absorbance,
    photometer_protocol,
)
from protobench.domain.simulator.world_scenarios import (
    DEFAULT_SETPOINTS,
    t1_experiment_tree,
)
from protobench.infrastructure.simulator_world_net import WorldTcpRig

from integration.w30_helpers import (
    MODEL_NOISE_BOUND,
    NS,
    emit_evidence,
    load_doc,
    num,
    t2_tree,
    t3_tree,
    t4_tree,
    t5_tree,
    t6_tree,
    t7_tree,
)


def _state(svc: ProgramService) -> RunState:
    return svc.state


def test_w30_t1_happy_path(tmp_path: Path) -> None:
    """T1: 5 steps, 60 s settle within 0.1, model A(T), complete journal, cleanups done."""
    doc = load_doc(t1_experiment_tree(), tmp_path)
    rig = VirtualWorldRig(seed=42)
    th = rig.add_thermostat("s_th")
    ph = rig.add_photometer("s_ph")
    bmap = {"thermostat": "s_th", "photometer": "s_ph"}
    handles: dict[str, Any] = {"s_th": th, "s_ph": ph}
    wall0 = time.perf_counter()
    sim0 = rig.clock.monotonic_ns()
    header = build_header("run_w30_t1", doc, bmap, handles, clock=rig.clock)
    writer = RunJournalWriter.create(
        tmp_path, header=header, clock=rig.clock, flush_interval_s=0.05
    )
    jps = JournaledProgramService(rig.clock, rig.timer, writer, finish_timeout_s=2.0)
    try:
        jps.start(doc, bmap, handles)
        ok = rig.pump_until(
            lambda: jps.done is not None and jps.state is RunState.FINISHED,
            timeout_ms=10_000_000,
        )
        for _ in range(3):
            rig.advance_ms(1)
        wall_s = time.perf_counter() - wall0
        sim_s = (rig.clock.monotonic_ns() - sim0) / 1e9
        assert ok and jps.done is not None
        assert jps.state is RunState.FINISHED
        assert jps.done.outcome is RunOutcome.COMPLETED
        assert jps.done.verdicts == {
            "thermostat": CleanupVerdict.DONE,
            "photometer": CleanupVerdict.DONE,
        }
        assert not writer.is_alive

        res = read_journal(writer.layout.journal)
        assert res.header is not None and res.is_clean_finished and not res.issues
        rows = res.rows()
        assert len(rows) == 5
        max_t_err = 0.0
        max_a_err = 0.0
        for row, sp in zip(rows, DEFAULT_SETPOINTS, strict=True):
            t_val = num(row.values, "t_series")
            a_val = num(row.values, "a_series")
            t_err = abs(t_val - sp)
            a_err = abs(a_val - model_absorbance(t_val))
            max_t_err = max(max_t_err, t_err)
            max_a_err = max(max_a_err, a_err)
            assert t_err <= 0.1
            assert a_err <= MODEL_NOISE_BOUND
            assert t_val != 1.0 and a_val != 1.0

        assert rig.world.heater_on is False
        assert th.device.lamp_on is False and ph.device.lamp_on is False
        assert isinstance(rig.world.get_variable("bath_temp_c"), float)
        assert len(th.device.wire_frames) > 300
        assert ph.device.command_log.count("measure") == 5
        emit_evidence(
            "T1",
            {
                "simulated_s": round(sim_s, 4),
                "wall_s": round(wall_s, 4),
                "rows": len(rows),
                "max_t_err_c": round(max_t_err, 6),
                "max_a_model_err": round(max_a_err, 6),
                "max_t_allow_c": 0.1,
                "max_a_allow": MODEL_NOISE_BOUND,
                "journal_clean": res.is_clean_finished,
                "verdicts": {k: v.value for k, v in jps.done.verdicts.items()},
            },
        )
    finally:
        if writer.is_alive:
            writer.close(timeout_s=3.0)
        rig.close()


def test_w30_t2_never_settle_exact_deadline_hold_stop_lamp_off() -> None:
    rig = VirtualWorldRig()
    th = rig.add_thermostat("s_th")
    rig.faults.never_settle(True, 0.3)
    doc = load_doc(t2_tree(hold_timeout_ms=10_000))
    svc = ProgramService(rig.clock, rig.timer)
    wall0 = time.perf_counter()
    svc.start(doc, {"th": "s_th"}, {"s_th": th})
    t0 = rig.clock.now_ns
    deadline = t0 + 200 * NS
    rig.advance_to(deadline - 1)
    st_pre = svc.state
    assert st_pre is RunState.RUNNING
    rig.advance_to(deadline)
    st_at = svc.state
    assert st_at is RunState.HOLD
    assert svc.runner is not None and svc.runner.last_error is not None
    hold_entries = [e for e in svc.runner.journal if e.kind == "state" and e.detail == "hold"]
    assert len(hold_entries) == 1 and hold_entries[0].run_ns == 200 * NS
    assert svc.runner.last_error.code == "program.error.step_timeout"
    assert th.device.read_count >= 5

    rig.advance_ms(15)
    st_hold2 = svc.state
    assert st_hold2 is RunState.HOLD
    stop_ns = rig.clock.now_ns
    svc.on_event(StopCommand(stop_ns, emergency=False))
    assert rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=2000)
    assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
    assert svc.done.verdicts["th"] is CleanupVerdict.DONE
    assert th.device.lamp_on is False and rig.world.heater_on is False
    wire_names = [n for _t, n, _b in th.wire_events]
    assert wire_names[-1] == "lamp_off"
    wall_s = time.perf_counter() - wall0
    emit_evidence(
        "T2",
        {
            "simulated_s": (rig.clock.monotonic_ns() - t0) / 1e9,
            "wall_s": round(wall_s, 4),
            "hold_run_ns": hold_entries[0].run_ns,
            "deadline_ns": 200 * NS,
            "deadline_delta_ns": hold_entries[0].run_ns - 200 * NS,
            "osc_amplitude_c": 0.3,
        },
    )
    svc.close()


def test_w30_t3_cable_pull_parallel_hold_monitor_reconnect_retry() -> None:
    rig = VirtualWorldRig()
    th = rig.add_thermostat("s_th")
    ph = rig.add_photometer("s_ph")
    doc = load_doc(t3_tree(parallel_timeout_ms=1500, measure_timeout_ms=400))
    records: list[Record] = []
    svc = ProgramService(
        rig.clock,
        rig.timer,
        listener=lambda a: records.append(a) if isinstance(a, Record) else None,
    )
    wall0 = time.perf_counter()
    svc.start(doc, {"th": "s_th", "ph": "s_ph"}, {"s_th": th, "s_ph": ph})
    t0 = rig.clock.now_ns
    assert rig.pump_until(lambda: "measure" in ph.device.command_log, timeout_ms=1000)
    rig.faults.pull_photometer_cable("s_ph")
    assert rig.pump_until(lambda: svc.state is RunState.HOLD, timeout_ms=2000)
    hold_run_ns = rig.clock.now_ns - t0
    assert hold_run_ns <= 1500 * NS

    rc0 = th.device.read_count
    rig.advance_ms(400)
    mon_reads = th.device.read_count - rc0
    assert mon_reads >= 3 and svc.state is RunState.HOLD

    rig.faults.replug_photometer_cable("s_ph")
    assert ph.reconnect()
    svc.pump()
    assert svc.state is RunState.HOLD
    svc.on_event(HoldDecisionEvent(HoldChoice.RETRY, rig.clock.now_ns))
    assert rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=5000)
    assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
    assert svc.done.verdicts == {
        "th": CleanupVerdict.DONE,
        "ph": CleanupVerdict.DONE,
    }
    assert len(records) == 1
    a_row = num(records[0].values, "a_series")
    world_t = float(rig.world.get_variable("bath_temp_c") or 25.0)
    assert abs(a_row - model_absorbance(world_t)) <= MODEL_NOISE_BOUND + 0.01
    assert a_row != 1.0

    # Link-level real TCP physical disconnect and reconnect on the same world device.
    tcp_world = SimulatorWorld(WorldConfig())
    tcp_ph_dev = WorldDevice(
        tcp_world,
        photometer_protocol(),
        kind="photometer",
        reply_delay_ns=2_000_000,
        measurement_delay_ns=3_000_000,
    )
    tcp_rig = WorldTcpRig(scale=1.0)
    tcp_h = tcp_rig.add_session("sess_tcp_ph", tcp_ph_dev, photometer_protocol())
    tcp_rig.open()
    real_discover_state = ""
    try:
        tcp_ph_dev.faults.cable_pulled = True
        waiter = threading.Event()
        end = time.perf_counter() + 3.0
        while time.perf_counter() < end:
            tcp_rig.pump()
            if tcp_rig.sessions["sess_tcp_ph"].state.value == "closed":
                break
            waiter.wait(0.01)
        real_discover_state = tcp_rig.sessions["sess_tcp_ph"].state.value
        assert real_discover_state in ("closed", "failed", "reconnecting")
        tcp_ph_dev.faults.cable_pulled = False
        assert tcp_h.reconnect()
        end = time.perf_counter() + 3.0
        while time.perf_counter() < end:
            tcp_rig.pump()
            if tcp_rig.sessions["sess_tcp_ph"].state.value == "open":
                break
            waiter.wait(0.005)
        assert tcp_rig.sessions["sess_tcp_ph"].state.value == "open"
    finally:
        tcp_rig.close()

    wall_s = time.perf_counter() - wall0
    sim_s = (rig.clock.now_ns - t0) / 1e9
    emit_evidence(
        "T3",
        {
            "simulated_s": round(sim_s, 4),
            "wall_s": round(wall_s, 4),
            "join_failed_within_ms": round(hold_run_ns / NS, 3),
            "parallel_timeout_ms": 1500,
            "monitor_polls_in_hold": mon_reads,
            "row_a": a_row,
            "real_tcp_state_when_pulled": real_discover_state,
            "real_tcp_reconnected": True,
        },
    )
    svc.close()
    rig.close()


def test_w30_t4_gone_hold_timeout_cleanup_failed() -> None:
    rig = VirtualWorldRig()
    th = rig.add_thermostat("s_th")
    ph = rig.add_photometer("s_ph")
    rig.faults.photometer_gone("s_ph")
    doc = load_doc(t4_tree(hold_timeout_ms=400))
    ctl = ProgramRunController(rig.clock, rig.timer)
    assert isinstance(ctl.service, ProgramService)
    wall0 = time.perf_counter()
    assert ctl.start(doc, {"th": "s_th", "ph": "s_ph"}, {"s_th": th, "s_ph": ph})
    assert rig.pump_until(lambda: ctl.state is RunState.HOLD, timeout_ms=2000)
    assert ctl.disconnected_sessions == frozenset({"s_ph"})
    hold_deadline = ctl.hold_deadline_ns
    assert hold_deadline is not None
    rig.advance_to(hold_deadline - 1)
    pre = ctl.state
    rig.advance_to(hold_deadline)
    at = ctl.state
    assert rig.pump_until(lambda: ctl.state is RunState.FINISHED, timeout_ms=3000)
    wall_s = time.perf_counter() - wall0

    assert pre is RunState.HOLD and at is RunState.STOPPING
    assert ctl.outcome is RunOutcome.FAILED
    assert ctl.verdicts["ph"] is CleanupVerdict.NOT_REACHABLE
    assert str(ctl.verdicts["ph"]) == "not reachable"
    assert ctl.verdicts["th"] is CleanupVerdict.DONE
    assert ctl.role_state("th") == "safe" and ctl.role_state("ph") == "unsafe"
    assert "lamp_off" not in ph.device.command_log
    assert th.device.lamp_on is False and "lamp_off" in th.device.command_log
    emit_evidence(
        "T4",
        {
            "simulated_s": (rig.clock.monotonic_ns() - 1_000_000_000) / 1e9,
            "wall_s": round(wall_s, 4),
            "hold_timeout_ms": 400,
            "verdicts": {k: v.value for k, v in ctl.verdicts.items()},
            "role_states": {"th": ctl.role_state("th"), "ph": ctl.role_state("ph")},
            "outcome": str(ctl.outcome),
        },
    )
    ctl.close()


def test_w30_t5_cleanup_mute_deadline_parallel_stage_unsafe() -> None:
    rig = VirtualWorldRig()
    th = rig.add_thermostat("s_th")
    ph = rig.add_photometer("s_ph")
    rig.faults.thermostat_mute(cleanup_only=True)
    doc = load_doc(t5_tree(deadline_ms=300))
    ctl = ProgramRunController(rig.clock, rig.timer)
    assert ctl.start(doc, {"th": "s_th", "ph": "s_ph"}, {"s_th": th, "s_ph": ph})
    assert rig.pump_until(lambda: ctl.state is RunState.STOPPING, timeout_ms=1000)
    t_clean = rig.clock.now_ns

    rig.advance_ms(10)
    ph_at_10 = ctl.verdicts.get("ph")
    st_mid = ctl.state
    rig.advance_to(t_clean + 299 * NS)
    th_at_299 = ctl.verdicts.get("th")
    st_299 = ctl.state
    rig.advance_to(t_clean + 300 * NS)
    st_300 = ctl.state

    assert ph_at_10 is CleanupVerdict.DONE and st_mid is RunState.STOPPING
    assert th_at_299 is None and st_299 is RunState.STOPPING
    assert st_300 is RunState.FINISHED
    assert rig.clock.now_ns - t_clean == 300 * NS
    assert ctl.verdicts["th"] is CleanupVerdict.FAILED
    assert ctl.verdicts["ph"] is CleanupVerdict.DONE
    assert ctl.role_state("th") == "unsafe" and ctl.role_state("ph") == "safe"
    assert "lamp_off" in ctl.unconfirmed["th"]
    assert ctl.outcome is RunOutcome.COMPLETED
    emit_evidence(
        "T5",
        {
            "simulated_s": (rig.clock.monotonic_ns() - 1_000_000_000) / 1e9,
            "ph_done_after_ms": 10.0,
            "th_cancelled_at_ms": (rig.clock.now_ns - t_clean) / NS,
            "block_deadline_ms": 300.0,
            "role_states": {"th": ctl.role_state("th"), "ph": ctl.role_state("ph")},
        },
    )
    ctl.close()


def test_w30_t6_emergency_stop_cleanup_next_on_each_wire() -> None:
    rig = VirtualWorldRig()
    th = rig.add_thermostat("s_th")
    ph = rig.add_photometer("s_ph")
    doc = load_doc(t6_tree())
    after_stop: list[Any] = []
    stopped = False

    def listen(action: object) -> None:
        if stopped:
            after_stop.append(action)

    svc = ProgramService(rig.clock, rig.timer, listener=listen)
    wall0 = time.perf_counter()
    svc.start(doc, {"th": "s_th", "ph": "s_ph"}, {"s_th": th, "s_ph": ph})
    assert rig.pump_until(
        lambda: "read_t" in th.device.command_log and "read_a" in ph.device.command_log,
        timeout_ms=1000,
    )
    rig.advance_ms(20)
    stop_ns = rig.clock.now_ns
    stopped = True
    svc.on_event(StopCommand(stop_ns, emergency=True))
    assert rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=5000)
    wall_s = time.perf_counter() - wall0

    th_after = [n for t, n, _b in th.wire_events if t >= stop_ns]
    ph_after = [n for t, n, _b in ph.wire_events if t >= stop_ns]
    assert th_after == ["lamp_off"]
    assert ph_after == ["lamp_off"]
    noncleanup_sends = [a for a in after_stop if isinstance(a, SendAt) and not a.is_cleanup]
    assert noncleanup_sends == []
    for sid in ("s_th", "s_ph"):
        seq = [
            a
            for a in after_stop
            if (isinstance(a, Cancel) and a.session_id == sid and a.request_id is None)
            or (isinstance(a, SendAt) and a.session_id == sid and a.is_cleanup)
        ]
        assert seq and isinstance(seq[0], Cancel)
        assert sum(isinstance(a, SendAt) for a in seq) == 1
    assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
    assert svc.done.verdicts == {"th": CleanupVerdict.DONE, "ph": CleanupVerdict.DONE}
    emit_evidence(
        "T6",
        {
            "simulated_s": (rig.clock.monotonic_ns() - 1_000_000_000) / 1e9,
            "wall_s": round(wall_s, 4),
            "wire_after_stop": {"th": th_after, "ph": ph_after},
            "noncleanup_sends_after_stop": len(noncleanup_sends),
        },
    )
    svc.close()
    rig.close()


def test_w30_t7_pause_100s_periodic_loop_phase_no_burst() -> None:
    rig = VirtualWorldRig()
    th = rig.add_thermostat("s_th")
    doc = load_doc(t7_tree(count=300))
    svc = ProgramService(rig.clock, rig.timer)
    wall0 = time.perf_counter()
    svc.start(doc, {"th": "s_th"}, {"s_th": th})
    rig.advance_ms(3500)
    set_before = [t for t, n, _b in th.wire_events if n == "set_t"]
    assert len(set_before) >= 3

    svc.on_event(PauseCommand(rig.clock.now_ns))
    p0 = rig.clock.now_ns
    assert _state(svc) is RunState.PAUSED
    rig.advance_ms(100_000)
    p1 = rig.clock.now_ns
    assert _state(svc) is RunState.PAUSED

    during = [n for t, n, _b in th.wire_events if p0 < t <= p1]
    assert during.count("set_t") == 0
    assert during.count("read_t") >= 350

    svc.on_event(ResumeCommand(p1))
    assert _state(svc) is RunState.RUNNING
    rig.advance_ms(5000)
    set_after = [t for t, n, _b in th.wire_events if n == "set_t" and t >= p1]
    diffs = [b - a for a, b in zip(set_after, set_after[1:], strict=False)]
    assert len(diffs) >= 5
    # First post-resume wire interval shares FIFO with an in-flight monitor poll:
    # measured 998 ms, bounded within 990..1000 ms; later periods exact 1000 ms.
    assert 990 * NS <= diffs[0] <= 1000 * NS, diffs
    assert diffs[1:] == [1000 * NS] * len(diffs[1:]), diffs
    planned = [
        at for at, cmd in th.scheduled_sends if cmd == "set_t" and at is not None and at >= p1
    ]
    assert len(planned) >= 5
    planned_offsets = [(t - p1) // NS for t in planned[:6]]
    assert planned_offsets == [0, 1000, 2000, 3000, 4000, 5000], planned_offsets
    first_offset_ns = set_after[0] - p1

    svc.on_event(StopCommand(rig.clock.now_ns, emergency=True))
    assert rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=2000)
    assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
    emit_evidence(
        "T7",
        {
            "simulated_s": (rig.clock.monotonic_ns() - 1_000_000_000) / 1e9,
            "wall_s": round(time.perf_counter() - wall0, 4),
            "paused_ms": (p1 - p0) / NS,
            "monitor_reads_while_paused": during.count("read_t"),
            "program_sends_while_paused": during.count("set_t"),
            "resume_period_ms": diffs[0] / NS,
            "resume_first_offset_ms": first_offset_ns / NS,
            "planned_offsets_ms": planned_offsets[:6],
        },
    )
    svc.close()
    rig.close()
