"""W30 acceptance T8-T13 on product simulator world (ES 11.1 lines 1534-1539)."""

from __future__ import annotations

import csv
import importlib
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from collections.abc import Callable
from typing import Any

from protobench.application.programs import ProgramService
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import (
    RecoveryScanner,
    export_run,
    read_journal,
)
from protobench.application.simulator_world import (
    VirtualWorldRig,
    dry_run_on_world,
)
from protobench.domain.model.experiment_preflight import check_compatibility
from protobench.domain.program.journal import LONG_CSV_HEADER, RunStatusClass, decode_record_line
from protobench.domain.program.runner import (
    CleanupVerdict,
    RunOutcome,
    RunState,
)
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import WorldDevice
from protobench.domain.simulator.world_protocol import (
    model_absorbance,
    photometer_protocol,
    spectro_protocol,
)
from protobench.domain.simulator.world_scenarios import (
    s5_experiment_tree,
    t1_experiment_tree,
)
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.infrastructure.simulator_world_net import WorldTcpRig

from integration.w30_helpers import (
    MODEL_NOISE_BOUND,
    NS,
    RefusedHandle,
    emit_evidence,
    load_doc,
    num,
    refused_photometer_protocol,
    t2_tree,
    t8_tree,
    t9_tree,
    t10_tree,
)

SRC_DIR = Path(__file__).resolve().parents[2] / "src"

T13_CHILD_CODE = r"""
import sys
import time
from pathlib import Path
from collections.abc import Callable

sys.path.insert(0, sys.argv[4])

from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.simulator_world import VirtualWorldRig
from protobench.infrastructure.formats import ExperimentCodec
import importlib

data_root = Path(sys.argv[1])
ready = Path(sys.argv[2])
run_id = sys.argv[3]

tree = {
    "format": "protobench.experiment",
    "format_version": 1,
    "app": {"version": "0.1.0.0"},
    "id": "w30_t13_world",
    "name": "W30 T13 world run",
    "roles": [
        {"id": "th", "protocol": {"id": "w30_thermostat"}, "response_timeout_ms": 200},
        {"id": "ph", "protocol": {"id": "w30_photometer"}, "response_timeout_ms": 200},
    ],
    "series": [
        {"id": "t_series", "source": {"role": "th", "command": "read_t", "field": "T"}},
        {"id": "a_series", "source": {"role": "ph", "command": "measure", "field": "A"}},
    ],
    "program": [
        {
            "id": "lp",
            "kind": "loop",
            "count": 100000,
            "period_ms": 50,
            "on_overrun": "skip",
            "steps": [
                {
                    "id": "rt", "kind": "send",
                    "send": {"role": "th", "command": "read_t", "timeout_ms": 100},
                },
                {
                    "id": "pm", "kind": "send",
                    "send": {"role": "ph", "command": "measure", "timeout_ms": 100},
                },
                {"id": "rec", "kind": "record", "series": ["t_series", "a_series"]},
            ],
        }
    ],
}
doc = ExperimentCodec(importlib.import_module).validate(tree).experiment
rig = VirtualWorldRig()
th = rig.add_thermostat("s_th")
ph = rig.add_photometer("s_ph")
bmap = {"th": "s_th", "ph": "s_ph"}
handles = {"s_th": th, "s_ph": ph}
header = build_header(run_id, doc, bmap, handles, clock=rig.clock)
writer = RunJournalWriter.create(data_root, header=header, clock=rig.clock)
jps = JournaledProgramService(rig.clock, rig.timer, writer)
jps.start(doc, bmap, handles)
target = rig.clock.now_ns
for _ in range(40):
    target += 20_000_000
    rig.advance_to(target)
    jps.service.pump()
if not writer.flush_now(timeout_s=5.0):
    sys.exit(9)
ready.write_text(str(time.time_ns()), encoding="utf-8")

deadline = time.monotonic() + 30.0
while time.monotonic() < deadline:
    target += 20_000_000
    rig.advance_to(target)
    jps.service.pump()
    time.sleep(0.01)
sys.exit(3)
"""


def test_w30_t8_guard_runaway_96_emergency_stop_bound() -> None:
    period_ms, timeout_ms = 100, 60
    cfg = WorldConfig(
        start_temp_c=20.0,
        tau_s=2.5,
        thermostat_noise_c=0.004,
        runaway_target_c=96.0,
        runaway_ramp_s=2.0,
        seed=11,
    )
    rig = VirtualWorldRig(config=cfg)
    th = rig.add_thermostat("s_th")
    doc = load_doc(t8_tree(period_ms=period_ms, timeout_ms=timeout_ms))
    svc = ProgramService(rig.clock, rig.timer)
    wall0 = time.perf_counter()
    svc.start(doc, {"th": "s_th"}, {"s_th": th})
    t0 = rig.clock.monotonic_ns()
    ok = rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=30_000)
    wall_s = time.perf_counter() - wall0
    assert ok and svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
    assert svc.done.verdicts["th"] is CleanupVerdict.DONE
    assert not rig.world.runaway_active and abs(rig.world.temp_c - 96.0) <= 0.05
    assert th.device.command_log[0] == "runaway"
    assert th.device.command_log[-1] == "lamp_off"

    cross_ns = rig.world.runaway_reached_ns
    assert cross_ns is not None and svc.runner is not None
    guard_entries = [
        e
        for e in svc.runner.journal
        if e.kind == "guard" and e.step_id == "g96" and e.detail == "emergency_stop"
    ]
    assert guard_entries, [(e.kind, e.step_id, e.detail) for e in svc.runner.journal]
    guard_journal = guard_entries[0]
    stop_journal = next(
        e for e in svc.runner.journal if e.kind == "state" and e.detail == "stopping"
    )
    assert guard_journal.run_ns <= stop_journal.run_ns
    assert 0 <= (t0 + guard_journal.run_ns) - cross_ns <= (period_ms + timeout_ms) * NS
    stop_abs_ns = t0 + stop_journal.run_ns
    budget_ns = (period_ms + timeout_ms) * NS
    elapsed_ns = stop_abs_ns - cross_ns
    assert 0 <= elapsed_ns <= budget_ns, (elapsed_ns, cross_ns, stop_abs_ns)
    assert rig.world.heater_on is False and th.device.lamp_on is False

    # Direct fault-controller runaway knob also drives the same world ramp to 96 C.
    rig2 = VirtualWorldRig(config=cfg)
    th2 = rig2.add_thermostat("s_th")
    t_start = rig2.clock.now_ns
    rig2.faults.runaway(target_c=96.0, ramp_s=1.0, at_ns=t_start)
    rig2.advance_ms(1000)
    assert rig2.world.temp_c == 96.0
    assert th2.device.command_log == []

    emit_evidence(
        "T8",
        {
            "simulated_s": round((rig.clock.monotonic_ns() - t0) / 1e9, 4),
            "wall_s": round(wall_s, 4),
            "elapsed_from_cross_ms": round(elapsed_ns / NS, 3),
            "elapsed_from_cross_ns": elapsed_ns,
            "budget_ns": budget_ns,
            "budget_ms": period_ms + timeout_ms,
            "margin_ms": round((budget_ns - elapsed_ns) / NS, 3),
            "monitor_period_ms": period_ms,
            "exchange_timeout_ms": timeout_ms,
        },
    )
    svc.close()
    rig.close()
    rig2.close()


def test_w30_t9_rebind_hold_compatibility_retry_both_journal(tmp_path: Path) -> None:
    rig = VirtualWorldRig()
    proto = photometer_protocol()
    p1 = WorldDevice(rig.world, proto, kind="photometer", clock=rig.clock)
    p2 = WorldDevice(rig.world, proto, kind="photometer", clock=rig.clock)
    h1 = rig.add_session("sess_ph_old", proto, p1)
    h2 = rig.add_session("sess_ph_new", proto, p2)
    p1.faults.drop_commands = frozenset({"measure"})

    doc = load_doc(t9_tree(measure_timeout_ms=500), tmp_path)
    wall0 = time.perf_counter()
    sim0 = rig.clock.now_ns
    header = build_header(
        "run_w30_t9", doc, {"ph": "sess_ph_old"}, {"sess_ph_old": h1}, clock=rig.clock
    )
    writer = RunJournalWriter.create(
        tmp_path, header=header, clock=rig.clock, flush_interval_s=0.05
    )
    jps = JournaledProgramService(rig.clock, rig.timer, writer, finish_timeout_s=2.0)
    svc = jps.service
    try:
        jps.start(doc, {"ph": "sess_ph_old"}, {"sess_ph_old": h1, "sess_ph_new": h2})
        assert rig.pump_until(lambda: jps.state is RunState.HOLD, timeout_ms=2000)

        compat_ok = check_compatibility(doc, {"ph": photometer_protocol()})
        assert [i for i in compat_ok if i.level is Level.ERROR] == []
        old_measures = p1.command_log.count("measure")
        assert old_measures >= 1

        bad_proto = refused_photometer_protocol()
        bad_errors = [
            i for i in check_compatibility(doc, {"ph": bad_proto}) if i.level is Level.ERROR
        ]
        assert bad_errors
        stub = RefusedHandle("sess_bad", bad_proto)
        ok_bad, iss_bad = svc.rebind_role("ph", "sess_bad", stub, retry=True)
        assert not ok_bad and iss_bad and jps.state is RunState.HOLD
        assert stub.sent_calls == 0 and stub.release_calls == 0
        assert svc.runner is not None and svc.runner.bindings["ph"] == "sess_ph_old"
        assert any(e.kind == "rebind_refused" for e in svc.runner.journal)

        ok_good, _issues = jps.rebind_role("ph", "sess_ph_new", h2, retry=True)
        assert ok_good and svc.runner is not None
        assert svc.runner.bindings["ph"] == "sess_ph_new"
        assert rig.pump_until(lambda: jps.state is RunState.FINISHED, timeout_ms=5000)
        assert jps.done is not None and jps.done.outcome is RunOutcome.COMPLETED
        assert p1.command_log.count("measure") == old_measures
        assert p1.command_log.count("lamp_off") == 0
        assert p2.command_log.count("measure") >= 1
        assert p2.command_log.count("lamp_off") == 1 and p2.lamp_on is False
        wall_s = time.perf_counter() - wall0
        sim_s = (rig.clock.now_ns - sim0) / 1e9
    finally:
        if writer.is_alive:
            writer.close(timeout_s=3.0)

    res = read_journal(writer.layout.journal)
    assert res.header is not None and res.is_clean_finished
    log_hits = []
    event_hits = []
    for rec in res.records:
        data = dict(rec.data)
        args = data.get("args")
        if (
            rec.type == "log"
            and isinstance(args, dict)
            and args.get("old_session") == "sess_ph_old"
            and args.get("new_session") == "sess_ph_new"
        ):
            log_hits.append(rec)
        if (
            rec.type == "event"
            and data.get("detail") == "sess_ph_old->sess_ph_new"
            and data.get("runner_kind") == "rebind"
        ):
            event_hits.append(rec)
    assert log_hits and event_hits
    rig.close()

    # Real TCP sockets rebind to second simulated photometer and journal both sessions.
    tcp_world = SimulatorWorld(WorldConfig())
    tp1 = WorldDevice(
        tcp_world,
        photometer_protocol(),
        kind="photometer",
        reply_delay_ns=2_000_000,
        measurement_delay_ns=3_000_000,
    )
    tp2 = WorldDevice(
        tcp_world,
        photometer_protocol(),
        kind="photometer",
        reply_delay_ns=2_000_000,
        measurement_delay_ns=3_000_000,
    )
    tp1.faults.drop_commands = frozenset({"measure"})
    tcp_rig = WorldTcpRig(scale=1.0, owner="w30-t9-tcp")
    tr1 = tcp_rig.add_session("tcp_ph_old", tp1, photometer_protocol())
    tr2 = tcp_rig.add_session("tcp_ph_new", tp2, photometer_protocol())
    tcp_rig.open()
    tcp_writer = None
    waiter = threading.Event()
    tcp_wall0 = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory() as td:
            tdoc = load_doc(t9_tree(measure_timeout_ms=500))
            h = build_header(
                "run_w30_t9_tcp",
                tdoc,
                {"ph": "tcp_ph_old"},
                {"tcp_ph_old": tr1},
                clock=tcp_rig.clock,
            )
            tw = RunJournalWriter.create(Path(td), header=h, clock=tcp_rig.clock)
            tcp_writer = tw
            tjps = JournaledProgramService(tcp_rig.clock, tcp_rig.timer, tw)
            tjps.start(tdoc, {"ph": "tcp_ph_old"}, {"tcp_ph_old": tr1, "tcp_ph_new": tr2})

            def pump_until(pred: Callable[[], bool], timeout_s: float) -> bool:
                end = time.perf_counter() + timeout_s
                while time.perf_counter() < end:
                    tcp_rig.pump()
                    if pred():
                        return True
                    waiter.wait(0.002)
                return pred()

            assert pump_until(lambda: tjps.state is RunState.HOLD, 5.0)
            ok_tcp, _ = tjps.rebind_role("ph", "tcp_ph_new", tr2, retry=True)
            assert ok_tcp
            assert pump_until(lambda: tjps.state is RunState.FINISHED, 8.0)
            assert tjps.done is not None and tjps.done.outcome is RunOutcome.COMPLETED
            assert tp2.command_log.count("lamp_off") == 1
            assert not tw.is_alive
            tres = read_journal(tw.layout.journal)
            both_named = any(
                "tcp_ph_old" in str(r.data) and "tcp_ph_new" in str(r.data) for r in tres.records
            )
            assert both_named and tres.is_clean_finished
    finally:
        if tcp_writer is not None and tcp_writer.is_alive:
            tcp_writer.close(timeout_s=3.0)
        tcp_rig.close()
    tcp_wall_s = time.perf_counter() - tcp_wall0

    emit_evidence(
        "T9",
        {
            "simulated_s": round(sim_s, 4),
            "wall_s": round(wall_s + tcp_wall_s, 4),
            "real_tcp_wall_s": round(tcp_wall_s, 4),
            "journal_log_hits": len(log_hits),
            "journal_event_hits": len(event_hits),
            "old_measures_after_rebind": p1.command_log.count("measure") - old_measures,
            "real_tcp_rebind_completed": True,
        },
    )


def test_w30_t10_three_roles_shared_session_never_overlap_completes() -> None:
    rig = VirtualWorldRig()
    shared = rig.add_thermostat("s_shared")
    other = rig.add_thermostat("s_other")
    doc = load_doc(t10_tree())
    svc = ProgramService(rig.clock, rig.timer)
    wall0 = time.perf_counter()
    svc.start(
        doc,
        {"r1": "s_shared", "r2": "s_shared", "r3": "s_other"},
        {"s_shared": shared, "s_other": other},
    )
    ok = rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=20_000)
    wall_s = time.perf_counter() - wall0
    assert ok and svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
    assert svc.done.verdicts == {
        "r1": CleanupVerdict.DONE,
        "r2": CleanupVerdict.DONE,
        "r3": CleanupVerdict.DONE,
    }
    assert not svc.preflight_issues
    assert svc.runner is not None
    assert svc.runner.bindings["r1"] == "s_shared" and svc.runner.bindings["r2"] == "s_shared"

    assert shared.max_outstanding == 1
    assert len(shared.intervals) >= 18
    ordered = sorted((s, e) for s, e, _tid in shared.intervals)
    overlaps = 0
    for i in range(1, len(ordered)):
        if ordered[i][0] < ordered[i - 1][1]:
            overlaps += 1
    assert overlaps == 0
    assert shared.device.max_outstanding <= 1
    emit_evidence(
        "T10",
        {
            "simulated_s": round((rig.clock.monotonic_ns() - 1_000_000_000) / 1e9, 4),
            "wall_s": round(wall_s, 4),
            "max_outstanding_observed": shared.max_outstanding,
            "exchange_intervals": len(ordered),
            "overlaps": overlaps,
            "device_max_outstanding": shared.device.max_outstanding,
        },
    )
    svc.close()
    rig.close()


def test_w30_t11_dry_run_time_scale_world_journal_and_physics() -> None:
    doc = load_doc(t1_experiment_tree())
    wall0 = time.perf_counter()
    unscaled = dry_run_on_world(doc, time_scale=1.0, seed=42)
    scaled = dry_run_on_world(doc, time_scale=150.0, seed=42)
    wall_s = time.perf_counter() - wall0

    assert unscaled.outcome is RunOutcome.COMPLETED
    assert scaled.outcome is RunOutcome.COMPLETED
    assert unscaled.journal == scaled.journal
    assert unscaled.verdicts == scaled.verdicts
    assert len(unscaled.rows) == 5 and len(scaled.rows) == 5
    setpoints = (25.0, 35.0, 45.0, 55.0, 65.0)
    max_a_err = 0.0
    for row_u, row_s, sp in zip(unscaled.rows, scaled.rows, setpoints, strict=True):
        assert row_u == row_s
        t_v = num(row_u, "t_series")
        a_v = num(row_u, "a_series")
        assert abs(t_v - sp) <= 0.1 and t_v != 1.0 and a_v != 1.0
        max_a_err = max(max_a_err, abs(a_v - model_absorbance(t_v)))
        assert max_a_err <= MODEL_NOISE_BOUND

    wall_ratio = scaled.virtual_elapsed_ns / max(1, scaled.wall_elapsed_ns)
    assert scaled.wall_elapsed_ns < scaled.virtual_elapsed_ns
    assert abs(wall_ratio - 150.0) < 0.05, wall_ratio

    # Faulty world dry run: DryRunDriver auto-answers Prompt actions and advances Hold
    # to its configured hold_timeout_ms timer rather than waiting for a human (ES 8.1/8.4).
    def osc_factory() -> SimulatorWorld:
        w = SimulatorWorld(WorldConfig(seed=5))
        w.set_never_settle(True, 0.3)
        return w

    fault_doc = load_doc(t2_tree(hold_timeout_ms=2000))
    fault_run = dry_run_on_world(fault_doc, world_factory=osc_factory, time_scale=20.0)
    assert any(j.kind == "state" and j.detail == "hold" for j in fault_run.journal)
    assert fault_run.outcome in (RunOutcome.FAILED, RunOutcome.STOPPED)

    emit_evidence(
        "T11",
        {
            "simulated_s": round(unscaled.virtual_elapsed_ns / 1e9, 4),
            "scaled_wall_sim_s": round(scaled.wall_elapsed_ns / 1e9, 4),
            "wall_s": round(wall_s, 4),
            "wall_ratio_measured": round(wall_ratio, 6),
            "time_scale": 150.0,
            "journal_identical": unscaled.journal == scaled.journal,
            "rows": len(unscaled.rows),
            "max_a_model_err": round(max_a_err, 6),
            "fault_hold_outcome": fault_run.result.outcome.value,
        },
    )


def test_w30_t12_s5_600_timed_reads_on_world_runner(tmp_path: Path) -> None:
    codec = ExperimentCodec(importlib.import_module)
    tree = s5_experiment_tree(count=600, period_ms=1000, read_on_error="inherit", timeout_ms=2000)
    tree["x-s5-extra"] = {"schedule": "10min"}
    path = tmp_path / "s5_program.json"
    files = Files(codec, "0.1.0.0")
    files.save(codec.validate(tree), path)
    doc = files.read(path).experiment
    assert doc.id == "s5_program"

    proto = spectro_protocol()
    rig = VirtualWorldRig(seed=17)
    h = rig.add_spectro("sess_spectro", proto)
    records: list[Any] = []
    svc = ProgramService(
        rig.clock,
        rig.timer,
        listener=lambda a: records.append(a),
    )
    wall0 = time.perf_counter()
    start_ns = rig.clock.monotonic_ns()
    svc.start(doc, {"meter": "sess_spectro"}, {"sess_spectro": h})
    ok = rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=10_000_000)
    wall_s = time.perf_counter() - wall0
    done_ns = svc.done.at_ns if svc.done is not None else rig.clock.now_ns
    sim_s = (done_ns - start_ns) / 1e9

    assert ok and svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
    assert svc.done.verdicts.get("meter") is CleanupVerdict.DONE
    assert len(h.read_at_ns) == 600
    t_first = h.read_at_ns[0]
    assert t_first is not None
    for k, at in enumerate(h.read_at_ns):
        assert at is not None and (at - t_first) == k * 1_000_000_000, (k, at, t_first)
    assert 598.0 <= sim_s <= 601.5, sim_s

    from protobench.domain.program.runner import Record

    recs = [a for a in records if isinstance(a, Record)]
    assert len(recs) == 600
    assert all(num(r.values, "i_series") > 0 for r in recs)
    log = h.device.command_log
    assert log[:3] == ["power", "set_wl", "start"]
    assert log[3:-1] == ["read"] * 600
    assert log[-1] == "lamp_off" and len(log) == 604
    assert h.device.read_count == 600 and h.device.wavelength_nm == 540
    assert h.device.power_on is False and h.device.running is False
    assert rig.world.get_variable("spectro_power_on") is False
    assert h.max_outstanding == 1

    # One-role S5 also passes through JournaledProgramService on world sessions.
    rig2 = VirtualWorldRig(seed=18)
    h2 = rig2.add_spectro("sess_spectro", proto)
    hdr = build_header(
        "run_w30_t12", doc, {"meter": "sess_spectro"}, {"sess_spectro": h2}, clock=rig2.clock
    )
    wr = RunJournalWriter.create(tmp_path, header=hdr, clock=rig2.clock)
    jps = JournaledProgramService(rig2.clock, rig2.timer, wr, finish_timeout_s=2.0)
    try:
        jps.start(doc, {"meter": "sess_spectro"}, {"sess_spectro": h2})
        assert rig2.pump_until(
            lambda: jps.done is not None and jps.state is RunState.FINISHED, timeout_ms=10_000_000
        )
        assert jps.done is not None and jps.done.outcome is RunOutcome.COMPLETED
        jres = read_journal(wr.layout.journal)
        assert jres.is_clean_finished and len(jres.rows()) == 600
    finally:
        if wr.is_alive:
            wr.close(timeout_s=3.0)
        rig2.close()

    emit_evidence(
        "T12",
        {
            "simulated_s": round(sim_s, 4),
            "wall_s": round(wall_s, 4),
            "reads": len(h.read_at_ns),
            "record_rows": len(recs),
            "period_ms": 1000.0,
            "grid_exact": True,
            "command_count": len(log),
            "max_outstanding": h.max_outstanding,
        },
    )
    svc.close()
    rig.close()


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("TMPDIR", None)
    return env


def test_w30_t13_crash_sigkill_journal_recovery_and_export(tmp_path: Path) -> None:
    run_id = "runw30t13crash"
    ready = tmp_path / "ready.marker"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            T13_CHILD_CODE,
            str(tmp_path),
            str(ready),
            run_id,
            str(SRC_DIR),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_child_env(),
    )
    wall0 = time.perf_counter()
    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if ready.is_file() and ready.stat().st_size > 0:
                break
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                raise AssertionError(f"child exited early rc={proc.returncode}: {out!r} {err!r}")
            time.sleep(0.02)
        assert ready.is_file() and ready.stat().st_size > 0, "child never signalled ready"
        ready_wall_ns = int(ready.read_text("utf-8").strip())

        journal_path = tmp_path / run_id / "journal.jsonl"
        rows_at_ready = len(read_journal(journal_path).rows())
        settle_deadline = time.monotonic() + 4.0
        grew = False
        while time.monotonic() < settle_deadline:
            time.sleep(0.05)
            if len(read_journal(journal_path).rows()) >= rows_at_ready + 10:
                grew = True
                break
        assert grew, "world journal did not grow durably before kill"

        t_kill_before = time.time_ns()
        assert proc.poll() is None
        proc.kill()
        proc.wait(timeout=10)
        t_kill_after = time.time_ns()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
    wall_s = time.perf_counter() - wall0

    # Popen.kill uses TerminateProcess(..., 1) on Windows and SIGKILL on POSIX.
    assert proc.returncode == (1 if sys.platform == "win32" else -9)
    scanner = RecoveryScanner(tmp_path)
    recoverable = scanner.recoverable_runs()
    assert [r.run_id for r in recoverable] == [run_id]
    summary = recoverable[0]
    assert summary.status is RunStatusClass.INTERRUPTED and summary.header is not None

    res = read_journal(summary.journal_path)
    assert res.header is not None and not res.is_clean_finished and res.final_record is None
    rows = res.rows()
    assert len(rows) >= 25
    assert [r.row_id for r in rows] == list(range(1, len(rows) + 1))

    last_wall_ns = res.records[-1].wall_ns
    t_kill_mid = (t_kill_before + t_kill_after) // 2
    loss_s = (t_kill_mid - last_wall_ns) / 1_000_000_000.0
    last_t = num(rows[-1].values, "t_series")
    last_a = num(rows[-1].values, "a_series")
    assert abs(last_t - 25.0) <= 1.0 and last_t != 1.0
    assert abs(last_a - model_absorbance(last_t)) <= MODEL_NOISE_BOUND
    assert last_wall_ns >= ready_wall_ns - 50_000_000
    assert -0.05 <= loss_s <= 1.0, loss_s

    bundle = export_run(summary)
    assert bundle.clean_finished is False and bundle.row_count == len(rows)
    with open(bundle.rows_csv, encoding="utf-8", newline="") as f:
        csv_rows = list(csv.reader(f))
    assert len(csv_rows) - 1 == len(rows)
    with open(bundle.long_csv, encoding="utf-8", newline="") as f:
        long_rows = list(csv.reader(f))
    assert tuple(long_rows[0]) == LONG_CSV_HEADER
    raw_export = bundle.journal_jsonl.read_bytes()
    assert raw_export.endswith(b"\n")
    for line in raw_export.splitlines(keepends=True):
        decode_record_line(line)

    emit_evidence(
        "T13",
        {
            "simulated_s": round(rows[-1].t_run_ns / 1e9, 4),
            "wall_s": round(wall_s, 4),
            "journal_recovery_gap_s": round(loss_s, 6),
            "max_allowed_gap_s": 1.0,
            "durable_rows": len(rows),
            "child_returncode": proc.returncode,
            "export_row_count": bundle.row_count,
        },
    )
