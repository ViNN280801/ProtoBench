"""S9: A(T) topology with thermostat on real TCP and photometer on real Serial PTY."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import read_journal
from protobench.domain.program.runner import CleanupVerdict, RunOutcome, RunState
from protobench.domain.simulator.world_protocol import model_absorbance
from protobench.domain.simulator.world_scenarios import (
    DEFAULT_SETPOINTS,
    t1_experiment_tree,
)
from protobench.infrastructure.simulator_world_net import WorldTcpPtyRig

from integration.w30_helpers import MODEL_NOISE_BOUND, emit_evidence, load_doc, num
from support import needs_pty


def _fd_count() -> int:
    fd_dir = Path("/proc/self/fd")
    return len(list(fd_dir.iterdir())) if fd_dir.is_dir() else -1


@needs_pty
def test_w30_s9_thermostat_tcp_photometer_serial_pty_shared_world(tmp_path: Path) -> None:
    doc = load_doc(t1_experiment_tree(), tmp_path)
    base_threads = {t.name for t in threading.enumerate() if t.is_alive()}
    fds_before = _fd_count()

    rig = WorldTcpPtyRig(scale=150.0)
    writer = None
    jps = None
    wall_s = 0.0
    sim_s = 0.0
    port_path_seen = ""
    try:
        rig.open()
        port_path_seen = rig.serial_path
        assert rig.tcp_port > 0
        assert rig.serial_path.startswith("/dev/pts/") and os.path.exists(rig.serial_path)
        assert rig.th_device.world is rig.ph_device.world is rig.world

        bindings = {"thermostat": "w30s9_th", "photometer": "w30s9_ph"}
        handles = {"w30s9_th": rig.th_handle, "w30s9_ph": rig.ph_handle}
        assert all(h is not None for h in handles.values())
        header = build_header(
            "run_w30_s9",
            doc,
            bindings,
            {k: v for k, v in handles.items() if v is not None},
            clock=rig.clock,
            channel_summaries={
                "thermostat": f"TCP 127.0.0.1:{rig.tcp_port}",
                "photometer": f"Serial {rig.serial_path}",
            },
        )
        writer = RunJournalWriter.create(
            tmp_path, header=header, clock=rig.clock, flush_interval_s=0.05
        )
        jps = JournaledProgramService(rig.clock, rig.timer, writer, finish_timeout_s=3.0)
        start_sim = rig.clock.monotonic_ns()
        wall0 = time.perf_counter()
        jps.start(doc, bindings, {k: v for k, v in handles.items() if v is not None})
        deadline = time.perf_counter() + 45.0
        waiter = threading.Event()
        while jps.done is None and time.perf_counter() < deadline:
            rig.pump()
            waiter.wait(0.001)
        for _ in range(20):
            rig.pump()
            waiter.wait(0.001)
        wall_s = time.perf_counter() - wall0
        sim_s = (rig.clock.monotonic_ns() - start_sim) / 1e9
        assert jps.done is not None, (
            jps.preflight_issues,
            jps.runner.last_error if jps.runner else None,
        )
        assert jps.done.outcome is RunOutcome.COMPLETED and jps.state is RunState.FINISHED
        assert jps.done.verdicts == {
            "thermostat": CleanupVerdict.DONE,
            "photometer": CleanupVerdict.DONE,
        }
        assert not writer.is_alive

        res = read_journal(writer.layout.journal)
        assert res.header is not None and res.is_clean_finished
        rows = res.rows()
        assert len(rows) == 5
        max_t_err = 0.0
        max_a_err = 0.0
        for row, sp in zip(rows, DEFAULT_SETPOINTS, strict=True):
            t_val = num(row.values, "t_series")
            a_val = num(row.values, "a_series")
            max_t_err = max(max_t_err, abs(t_val - sp))
            max_a_err = max(max_a_err, abs(a_val - model_absorbance(t_val)))
            assert abs(t_val - sp) <= 0.1
            assert abs(a_val - model_absorbance(t_val)) <= MODEL_NOISE_BOUND
        assert rig.world.heater_on is False and rig.ph_device.lamp_on is False
    finally:
        if writer is not None and writer.is_alive:
            writer.close(timeout_s=3.0)
        rig.close()

    assert rig.tcp_port > 0 and port_path_seen.startswith("/dev/pts/")
    assert all(loop.joined for loop in rig._loops)
    new_threads = {
        t.name
        for t in threading.enumerate()
        if t.is_alive() and t.name not in base_threads and t.name.startswith("w30")
    }
    assert not new_threads
    fds_after = _fd_count()
    if fds_before >= 0 and fds_after >= 0:
        assert fds_after <= fds_before, (fds_before, fds_after)

    emit_evidence(
        "S9",
        {
            "simulated_s": round(sim_s, 4),
            "wall_s": round(wall_s, 4),
            "speed_ratio": round(sim_s / max(wall_s, 1e-9), 2),
            "rows": 5,
            "serial_port": port_path_seen,
            "tcp_port": rig.tcp_port,
            "tcp_device_commands": len(rig.th_device.command_log),
            "serial_device_commands": len(rig.ph_device.command_log),
            "fds_before": fds_before,
            "fds_after": fds_after,
            "journal_clean": True,
        },
    )
