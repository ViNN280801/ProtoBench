"""Full-profile property oracles for W30 world physics, wire frames and dry runs."""

from __future__ import annotations

import math
from functools import partial

from hypothesis import example, given, strategies as st

from protobench.application.ports import TransactionHandle
from protobench.application.simulator_world import (
    VirtualWorldRig,
    WorldTxHandle,
    dry_run_on_world,
)
from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import WorldDeviceFaults
from protobench.domain.simulator.world_protocol import (
    PH_PROTOCOL_ID,
    TH_PROTOCOL_ID,
    model_absorbance,
)
from protobench.domain.transport import TxStatus
from protobench.infrastructure.formats import ExperimentCodec
import importlib

from protobench.domain.program.runner import RunOutcome

NS = 1_000_000_000


def _load(tree: dict[str, object]) -> ExperimentDocument:
    return ExperimentCodec(importlib.import_module).validate(tree).experiment


def _wtx(tx: TransactionHandle) -> WorldTxHandle:
    assert isinstance(tx, WorldTxHandle)
    return tx


def _tx_done(tx: WorldTxHandle) -> bool:
    return tx.done


def _f(v: object) -> float:
    assert isinstance(v, (int, float)) and not isinstance(v, bool), v
    return float(v)


@given(
    seed=st.integers(0, 100_000),
    start_c=st.floats(5.0, 40.0, allow_nan=False, allow_infinity=False),
    target_c=st.floats(30.0, 80.0, allow_nan=False, allow_infinity=False),
    tau_s=st.floats(0.2, 5.0, allow_nan=False, allow_infinity=False),
    overshoot_c=st.floats(0.0, 5.0, allow_nan=False, allow_infinity=False),
    dt_ms=st.integers(10, 500),
    steps=st.integers(1, 25),
)
@example(
    seed=0,
    start_c=20.0,
    target_c=60.0,
    tau_s=1.0,
    overshoot_c=0.0,
    dt_ms=100,
    steps=5,
)
@example(
    seed=42,
    start_c=40.0,
    target_c=10.0,
    tau_s=2.0,
    overshoot_c=3.0,
    dt_ms=50,
    steps=10,
)
def test_thermostat_envelope_and_noise_free_direction(
    seed: int,
    start_c: float,
    target_c: float,
    tau_s: float,
    overshoot_c: float,
    dt_ms: int,
    steps: int,
) -> None:
    # Noise-free first-order model approaches target monotonically without overshoot.
    w = SimulatorWorld(
        WorldConfig(
            start_temp_c=start_c,
            tau_s=tau_s,
            thermostat_noise_c=0.0,
            overshoot_c=0.0,
            seed=seed,
        )
    )
    w.advance_to(NS)
    w.set_setpoint(target_c, at_ns=NS)
    prev_err = abs(w.temp_c - target_c)
    for k in range(1, steps + 1):
        t = NS + k * dt_ms * 1_000_000
        temp = w.advance_to(t)
        assert math.isfinite(temp)
        err = abs(temp - target_c)
        assert err <= prev_err + 1e-9, (k, err, prev_err)
        prev_err = err
        # Pure preview at next step never mutates world state and matches formula bounds.
        preview = w.temperature_at(t + 1_000_000)
        assert w.now_ns == t
        assert preview <= max(temp, target_c) + 1e-9 and preview >= min(temp, target_c) - 1e-9

    # Overshoot variant stays bounded and converges back toward setpoint.
    w2 = SimulatorWorld(
        WorldConfig(
            start_temp_c=start_c,
            tau_s=tau_s,
            thermostat_noise_c=0.0,
            overshoot_c=overshoot_c,
            overshoot_tau_s=max(tau_s * 4.0, 5.0),
            seed=seed,
        )
    )
    w2.advance_to(NS)
    w2.set_setpoint(target_c, at_ns=NS)
    bound = abs(target_c - start_c) + overshoot_c + 1e-6
    for k in range(1, steps + 1):
        t = NS + k * dt_ms * 1_000_000
        val = w2.advance_to(t)
        assert abs(val - target_c) <= bound, (k, val, target_c, bound)


@given(
    seed=st.integers(0, 100_000),
    setpoint=st.integers(20, 70),
    delay_ms=st.integers(2, 80),
    noise=st.floats(0.0, 0.001, allow_nan=False, allow_infinity=False),
    ph_noise=st.floats(0.0, 0.002, allow_nan=False, allow_infinity=False),
)
@example(seed=1, setpoint=25, delay_ms=2, noise=0.0, ph_noise=0.0)
@example(seed=99, setpoint=60, delay_ms=45, noise=0.004, ph_noise=0.001)
def test_photometer_model_delay_and_seed_determinism(
    seed: int,
    setpoint: int,
    delay_ms: int,
    noise: float,
    ph_noise: float,
) -> None:
    cfg = WorldConfig(
        start_temp_c=25.0,
        tau_s=1.5,
        thermostat_noise_c=noise,
        photometer_noise=ph_noise,
        measurement_delay_ms=delay_ms,
        thermostat_reply_delay_ms=2,
        seed=seed,
    )
    traces: list[list[tuple[object, ...]]] = []
    frame_logs: list[list[bytes]] = []
    for _ in range(2):
        rig = VirtualWorldRig(config=cfg)
        th = rig.add_thermostat("s_th")
        ph = rig.add_photometer("s_ph")
        set_tx = _wtx(th.send("set_t", {"target": setpoint}, timeout_ms=1000))
        rig.advance_ms(100)
        t_rx = _wtx(ph.send("measure", {}, timeout_ms=1000))
        assert rig.pump_until(partial(_tx_done, t_rx), timeout_ms=2000)
        r_tx = _wtx(th.send("read_t", {}, timeout_ms=1000))
        assert rig.pump_until(partial(_tx_done, r_tx), timeout_ms=2000)
        assert set_tx.sent_at_ns is not None
        assert t_rx.status is TxStatus.ANSWERED and r_tx.status is TxStatus.ANSWERED
        t_val = _f(r_tx.values["T"])
        a_val = _f(t_rx.values["A"])
        assert r_tx.sent_at_ns is not None and t_rx.sent_at_ns is not None
        dt_read_s = (r_tx.sent_at_ns - set_tx.sent_at_ns) / 1e9
        t_expected = setpoint + (25.0 - setpoint) * math.exp(-dt_read_s / cfg.tau_s)
        assert abs(t_val - t_expected) <= noise + 0.01, (t_val, t_expected)
        dt_meas_s = (t_rx.sent_at_ns - set_tx.sent_at_ns) / 1e9
        t_at_meas = setpoint + (25.0 - setpoint) * math.exp(-dt_meas_s / cfg.tau_s)
        assert abs(a_val - model_absorbance(t_at_meas)) <= ph_noise + 1e-4
        assert t_rx.received_at_ns is not None
        min_delay = delay_ms * 1_000_000
        assert t_rx.received_at_ns - t_rx.sent_at_ns >= min_delay
        traces.append([tuple(sorted(t_rx.values.items())), tuple(sorted(r_tx.values.items()))])
        frame_logs.append(list(ph.device.wire_frames) + list(th.device.wire_frames))
        rig.close()

    assert traces[0] == traces[1], (traces[0], traces[1])
    assert frame_logs[0] == frame_logs[1]


@given(
    seed=st.integers(0, 100_000),
    osc_amp=st.floats(0.15, 0.8, allow_nan=False, allow_infinity=False),
    runaway_target=st.floats(85.0, 105.0, allow_nan=False, allow_infinity=False),
    ramp_s=st.floats(0.2, 3.0, allow_nan=False, allow_infinity=False),
    pull_first=st.booleans(),
)
@example(seed=3, osc_amp=0.3, runaway_target=96.0, ramp_s=1.0, pull_first=True)
@example(seed=4, osc_amp=0.15, runaway_target=90.0, ramp_s=0.2, pull_first=False)
def test_fault_injection_and_recovery_oracles(
    seed: int,
    osc_amp: float,
    runaway_target: float,
    ramp_s: float,
    pull_first: bool,
) -> None:
    noise = 0.001
    rig = VirtualWorldRig(
        config=WorldConfig(thermostat_noise_c=noise, photometer_noise=0.001, seed=seed)
    )
    th = rig.add_thermostat("s_th")
    ph = rig.add_photometer("s_ph")
    t0 = rig.clock.now_ns

    rig.faults.never_settle(True, osc_amp)
    vals = []
    for _ in range(4):
        tx = _wtx(th.send("read_t", {}, timeout_ms=500))
        assert rig.pump_until(partial(_tx_done, tx), timeout_ms=500)
        vals.append(_f(tx.values["T"]))
    setp = rig.world.setpoint_c
    for v in vals:
        assert osc_amp - noise - 1e-9 <= abs(v - setp) <= osc_amp + noise + 1e-9, (v, setp)
    rig.faults.never_settle(False)

    # Runaway reaches and clamps at target, and lamp_off safe_off halts runaway.
    rig.faults.runaway(target_c=runaway_target, ramp_s=ramp_s, at_ns=rig.clock.now_ns)
    rig.advance_ms(ramp_s * 1000.0)
    assert rig.world.temp_c == runaway_target
    tx_off = _wtx(th.send("lamp_off", {}, timeout_ms=500))
    assert rig.pump_until(lambda: tx_off.done, timeout_ms=500)
    assert not rig.world.runaway_active and rig.world.heater_on is False

    if pull_first:
        rig.faults.pull_photometer_cable("s_ph")
    else:
        rig.faults.photometer_gone("s_ph")
    assert not ph.reconnect()
    rig.faults.clear_photometer_faults("s_ph")
    assert ph.reconnect()
    tx_a = _wtx(ph.send("measure", {}, timeout_ms=500))
    assert rig.pump_until(lambda: tx_a.done, timeout_ms=500)
    a = _f(tx_a.values["A"])
    t_model = rig.world.temp_c
    assert abs(a - model_absorbance(t_model)) <= 0.001 + 0.002
    assert rig.clock.now_ns >= t0 and math.isfinite(rig.world.temp_c)
    rig.close()


@given(
    chunk_size=st.integers(1, 6),
    gap_ns=st.integers(0, 1_000_000),
    target=st.integers(20, 60),
    seed=st.integers(0, 10_000),
    trickle_late_ratio=st.floats(0.0, 0.2, allow_nan=False, allow_infinity=False),
)
@example(chunk_size=1, gap_ns=500_000, target=25, seed=7, trickle_late_ratio=0.0)
@example(chunk_size=6, gap_ns=0, target=40, seed=8, trickle_late_ratio=0.2)
def test_d10_trickle_frame_reassembly_and_named_variables(
    chunk_size: int,
    gap_ns: int,
    target: int,
    seed: int,
    trickle_late_ratio: float,
) -> None:
    timeout_ms = 2000
    rig = VirtualWorldRig(
        config=WorldConfig(start_temp_c=float(target), thermostat_noise_c=0.0, seed=seed)
    )
    faults = WorldDeviceFaults(
        trickle_chunk_size=chunk_size,
        trickle_gap_ns=gap_ns,
        late_reply_ns=int(round(timeout_ms * trickle_late_ratio * 1_000_000)),
    )
    th = rig.add_thermostat("s_th", faults=faults)
    for i in range(8):
        name = f"user_var_{i}"
        value = seed + i * 3
        rig.world.set_variable(name, value)
        assert rig.world.read_variable(name) == value

    t_a = _wtx(th.send("read_t", {}, timeout_ms=timeout_ms))
    t_b = _wtx(th.send("read_t", {}, timeout_ms=timeout_ms))
    assert rig.pump_until(lambda: t_a.done and t_b.done, timeout_ms=5000)
    assert t_a.status is TxStatus.ANSWERED and t_b.status is TxStatus.ANSWERED
    assert _f(t_a.values["T"]) == float(target)
    assert _f(t_b.values["T"]) == float(target)
    assert rig.world.get_variable("bath_temp_c") == float(target)
    # User variables isolated from physics variable sync.
    for i in range(8):
        assert rig.world.get_variable(f"user_var_{i}") == seed + i * 3
    rig.close()


@given(
    setpoints=st.lists(st.integers(20, 70), min_size=1, max_size=3, unique=True),
    wait_ms=st.integers(3000, 10_000),
    scale=st.floats(2.0, 200.0, allow_nan=False, allow_infinity=False),
    seed=st.integers(0, 100_000),
    with_prompt=st.booleans(),
)
@example(setpoints=[25], wait_ms=5000, scale=150.0, seed=42, with_prompt=False)
@example(setpoints=[20, 60, 30], wait_ms=3000, scale=150.0, seed=0, with_prompt=True)
def test_dry_run_scaled_journal_and_physics_invariance(
    setpoints: list[int],
    wait_ms: int,
    scale: float,
    seed: int,
    with_prompt: bool,
) -> None:
    program: list[dict[str, object]] = []
    if with_prompt:
        program.append({"id": "ask", "kind": "prompt", "message": "Ready?", "mode": "confirm"})
    for i, sp in enumerate(setpoints):
        program.extend(
            [
                {
                    "id": f"set_{i}",
                    "kind": "send",
                    "send": {
                        "role": "th",
                        "command": "set_t",
                        "params": {"target": sp},
                        "timeout_ms": 2000,
                    },
                },
                {"id": f"wait_{i}", "kind": "wait", "duration_ms": wait_ms},
                {
                    "id": f"read_{i}",
                    "kind": "send",
                    "send": {"role": "th", "command": "read_t", "timeout_ms": 2000},
                },
                {
                    "id": f"meas_{i}",
                    "kind": "send",
                    "send": {"role": "ph", "command": "measure", "timeout_ms": 2000},
                },
                {"id": f"rec_{i}", "kind": "record", "series": ["ts", "as"]},
            ]
        )
    tree: dict[str, object] = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "w30_fuzz_dry",
        "name": "w30 fuzz dry",
        "roles": [
            {
                "id": "th",
                "protocol": {"id": TH_PROTOCOL_ID},
                "response_timeout_ms": 2000,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 2000,
                    "steps": [
                        {
                            "id": "c_th",
                            "kind": "send",
                            "send": {"role": "th", "command": "lamp_off", "timeout_ms": 500},
                        }
                    ],
                },
            },
            {
                "id": "ph",
                "protocol": {"id": PH_PROTOCOL_ID},
                "response_timeout_ms": 2000,
            },
        ],
        "series": [
            {"id": "ts", "source": {"role": "th", "command": "read_t", "field": "T"}},
            {"id": "as", "source": {"role": "ph", "command": "measure", "field": "A"}},
        ],
        "program": program,
    }
    doc = _load(tree)
    cfg = WorldConfig(tau_s=1.0, seed=seed)
    u = dry_run_on_world(doc, config=cfg, time_scale=1.0)
    s = dry_run_on_world(doc, config=cfg, time_scale=scale)

    assert u.outcome is RunOutcome.COMPLETED and s.outcome is RunOutcome.COMPLETED
    assert u.journal == s.journal
    assert u.rows == s.rows and len(u.rows) == len(setpoints)
    assert u.verdicts == s.verdicts

    lo = hi = cfg.start_temp_c
    decay = math.exp(-(wait_ms / 1000.0) / cfg.tau_s)
    for row, sp in zip(u.rows, setpoints, strict=True):
        lo = sp + (lo - sp) * decay
        hi = sp + (hi - sp) * decay
        t_val = _f(row["ts"])
        a_val = _f(row["as"])
        # Exact interval arithmetic on the linear first-order step response.
        assert lo - cfg.thermostat_noise_c - 0.2 <= t_val <= hi + cfg.thermostat_noise_c + 0.2, (
            lo,
            t_val,
            hi,
        )
        assert abs(a_val - model_absorbance(t_val)) <= cfg.photometer_noise + 0.01
        assert t_val != 1.0 and a_val != 1.0

    wall_ratio = s.virtual_elapsed_ns / max(1, s.wall_elapsed_ns)
    assert abs(wall_ratio - scale) / scale < 0.05, (wall_ratio, scale)


@given(
    seed=st.integers(0, 100_000),
    timeout_ms=st.integers(30, 120),
    late_ratio=st.one_of(
        st.just(0.0),
        st.floats(0.1, 4.0, allow_nan=False, allow_infinity=False),
    ),
    sp_up=st.integers(45, 90),
    sp_down=st.integers(15, 30),
    gap_ms=st.integers(0, 50),
    chunk_size=st.integers(1, 6),
)
@example(
    seed=1,
    timeout_ms=50,
    late_ratio=6.0,  # 50 ms timeout, 300 ms late_reply_ns shifted-read repro
    sp_up=85,
    sp_down=20,
    gap_ms=10,
    chunk_size=6,
)
@example(
    seed=7,
    timeout_ms=50,
    late_ratio=0.0,
    sp_up=70,
    sp_down=25,
    gap_ms=15,
    chunk_size=3,
)
def test_d10_late_reply_never_cross_attributed(
    seed: int,
    timeout_ms: int,
    late_ratio: float,
    sp_up: int,
    sp_down: int,
    gap_ms: int,
    chunk_size: int,
) -> None:
    late_reply_ns = int(round(timeout_ms * late_ratio * 1_000_000))
    cfg = WorldConfig(
        start_temp_c=20.0,
        tau_s=0.2,
        thermostat_noise_c=0.0,
        photometer_noise=0.0,
        thermostat_reply_delay_ms=1,
        seed=seed,
    )
    rig = VirtualWorldRig(config=cfg)
    th = rig.add_thermostat(
        "s_th",
        faults=WorldDeviceFaults(
            late_reply_ns=late_reply_ns,
            trickle_chunk_size=chunk_size,
            trickle_gap_ns=200_000 if chunk_size < 6 else 0,
        ),
    )
    ref = SimulatorWorld(
        WorldConfig(
            start_temp_c=cfg.start_temp_c,
            tau_s=cfg.tau_s,
            thermostat_noise_c=0.0,
            photometer_noise=0.0,
            seed=seed,
        )
    )
    ref.advance_to(rig.clock.now_ns)

    completed_expected: dict[int, float] = {}
    timeouts: list[WorldTxHandle] = []
    txs: list[WorldTxHandle] = []
    for idx, sp in enumerate([sp_up, sp_down, sp_up]):
        now = rig.clock.now_ns
        rig.world.set_setpoint(float(sp), at_ns=now)
        ref.set_setpoint(float(sp), at_ns=now)
        target_t = now + gap_ms * 1_000_000
        rig.advance_to(target_t)
        ref.advance_to(target_t)
        cmd = "read_t" if idx != 1 else "set_t"
        params = {} if cmd == "read_t" else {"target": sp}
        tx = _wtx(th.send(cmd, params, timeout_ms=timeout_ms))
        assert tx.sent_at_ns is not None
        expected_at_sent = ref.temperature_at(tx.sent_at_ns)
        completed_expected[tx.tx_id] = expected_at_sent
        txs.append(tx)
        assert rig.pump_until(partial(_tx_done, tx), timeout_ms=max(2000, timeout_ms * 20))
        assert tx.done
        if tx.status is TxStatus.TIMEOUT:
            timeouts.append(tx)
        else:
            assert tx.status is TxStatus.ANSWERED
            t_val = _f(tx.values["T"])
            assert abs(t_val - expected_at_sent) < 0.02, (
                idx,
                t_val,
                expected_at_sent,
                timeout_ms,
                late_reply_ns,
            )

    assert rig.pump_until(
        lambda: th.device.queued_frames == 0 and not th.raw_backend.has_late_buffered,
        timeout_ms=10_000,
    )
    assert th.device.queued_frames == 0
    timed_out_ids = {t.tx_id for t in timeouts}
    assert {ev.tx_id for ev in th.late_responses} == timed_out_ids
    assert len(th.late_responses) == len(timeouts)
    for tx in txs:
        if tx.status is TxStatus.ANSWERED:
            assert abs(_f(tx.values["T"]) - completed_expected[tx.tx_id]) < 0.02
        else:
            assert tx.values == {}
    rig.close()
