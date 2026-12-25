"""Regression tests for W30 review fixes W30-R1..R3 (late correlation, physics)."""

from __future__ import annotations

import math
from dataclasses import replace
from functools import partial

import pytest

from protobench.application.frame_engine import build_frame
from protobench.application.ports import TransactionHandle
from protobench.application.simulator_world import (
    VirtualWorldRig,
    WorldBackend,
    WorldTxHandle,
)
from protobench.application.transport.ports import Backend
from protobench.domain.receive import ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator.device import Link
from protobench.domain.simulator.scheduler import Scheduler
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import WorldDevice, WorldDeviceFaults
from protobench.domain.simulator.world_protocol import (
    model_absorbance,
    photometer_protocol,
    thermostat_protocol,
)
from protobench.domain.transport import LateResponse, TxStatus

pytestmark = pytest.mark.unit

NS = 1_000_000_000
MS = 1_000_000


def _wtx(tx: TransactionHandle) -> WorldTxHandle:
    assert isinstance(tx, WorldTxHandle)
    return tx


def _done(t: WorldTxHandle) -> bool:
    return t.done


def _f(v: object) -> float:
    assert isinstance(v, (int, float)) and not isinstance(v, bool)
    return float(v)


def _th_cfg() -> WorldConfig:
    return WorldConfig(
        start_temp_c=20.0,
        tau_s=0.2,
        thermostat_noise_c=0.0,
        photometer_noise=0.0,
        thermostat_reply_delay_ms=1,
    )


def test_r1_late_reply_already_queued_before_next_send() -> None:
    rig = VirtualWorldRig(config=_th_cfg())
    th = rig.add_thermostat("s_th", faults=WorldDeviceFaults(late_reply_ns=300 * MS))
    frames_seen: list[object] = []
    th.subscribe_frames(frames_seen.append)
    t0 = rig.clock.now_ns

    tx1 = _wtx(th.send("read_t", {}, timeout_ms=50))
    assert rig.pump_until(lambda: tx1.done, timeout_ms=200)
    assert tx1.status is TxStatus.TIMEOUT
    assert rig.clock.now_ns - t0 == 50 * MS

    # Bath set point changes to 85 C after #1 timed out; #1 reply still holds stale 20 C.
    sp_at_ns = rig.clock.now_ns
    rig.world.set_setpoint(85.0, at_ns=sp_at_ns)
    rig.advance_ms(10)
    tx2 = _wtx(th.send("read_t", {}, timeout_ms=600))
    expected2_at_send = rig.world.temperature_at(tx2.sent_at_ns or rig.clock.now_ns)
    assert rig.pump_until(lambda: tx2.done, timeout_ms=2000)
    assert tx2.status is TxStatus.ANSWERED
    t2 = _f(tx2.values["T"])
    assert abs(t2 - expected2_at_send) < 0.01, (t2, expected2_at_send)
    assert abs(t2 - 20.0) > 1.0, t2

    # Third exchange must not inherit #2's reply either (bath much warmer by then).
    rig.advance_ms(120)
    tx3 = _wtx(th.send("read_t", {}, timeout_ms=600))
    expected3_at_send = rig.world.temperature_at(tx3.sent_at_ns or rig.clock.now_ns)
    assert rig.pump_until(lambda: tx3.done, timeout_ms=2000)
    assert tx3.status is TxStatus.ANSWERED
    t3 = _f(tx3.values["T"])
    assert abs(t3 - expected3_at_send) < 0.01, (t3, expected3_at_send)
    assert t3 > 50.0 and abs(t3 - t2) > 10.0

    # Late frames were emitted as LateResponse (never swallowed into active exchanges).
    late_events = list(th.late_responses)
    assert th.late_count >= 1 and len(late_events) >= 1
    assert any(isinstance(e, LateResponse) for e in frames_seen)
    assert th.device.queued_frames <= 8
    assert rig.pump_until(lambda: th.device.queued_frames == 0, timeout_ms=1000)
    assert th.device.queued_frames == 0
    rig.close()


@pytest.mark.parametrize(
    ("cmd1", "cmd2"),
    [("read_t", "read_t"), ("read_t", "set_t")],
)
def test_r1_late_reply_arrives_while_second_exchange_in_flight(cmd1: str, cmd2: str) -> None:
    rig = VirtualWorldRig(config=_th_cfg())
    origin_abs = rig.clock.now_ns
    th = rig.add_thermostat("s_th", faults=WorldDeviceFaults(late_reply_ns=300 * MS))

    params1 = {"target": 40} if cmd1 == "set_t" else {}
    tx1 = _wtx(th.send(cmd1, params1, timeout_ms=50))
    assert rig.pump_until(lambda: tx1.done, timeout_ms=200)
    assert tx1.status is TxStatus.TIMEOUT

    # Turn off link late delay for #2 but hold device reply delay so #2 stays in flight
    # past ~301 ms (when #1's late frame becomes ready).
    th.device.faults.late_reply_ns = 0
    th.device.reply_delay_ns = 420 * MS
    th.raw_backend.refresh_faults()
    params2 = {"target": 70} if cmd2 == "set_t" else {}
    tx2 = _wtx(th.send(cmd2, params2, timeout_ms=900))
    assert tx2.sent_at_ns is not None
    expected2_at_send = rig.world.temperature_at(tx2.sent_at_ns)

    # Advance to 305 ms after link origin (when #1 late reply becomes ready) while #2 open.
    rig.advance_to(origin_abs + 305 * MS)
    assert not tx2.done

    assert rig.pump_until(lambda: tx2.done, timeout_ms=2000)
    assert tx2.status is TxStatus.ANSWERED
    t2 = _f(tx2.values["T"])
    assert abs(t2 - expected2_at_send) < 0.01, (t2, expected2_at_send)
    assert th.late_count >= 1
    assert rig.pump_until(lambda: th.device.queued_frames == 0, timeout_ms=1000)
    assert th.device.queued_frames == 0
    rig.close()


def test_r1_three_successive_timeouts_late_frames_drained() -> None:
    rig = VirtualWorldRig(config=_th_cfg())
    th = rig.add_thermostat("s_th", faults=WorldDeviceFaults(late_reply_ns=200 * MS))

    late_txs = []
    for _ in range(3):
        tx = _wtx(th.send("read_t", {}, timeout_ms=50))
        assert rig.pump_until(partial(_done, tx), timeout_ms=200)
        assert tx.status is TxStatus.TIMEOUT
        late_txs.append(tx)
        # Next request starts before previous late reply becomes ready (200 ms + reply delay).
    # Three timed-out requests within 150 ms; their replies become ready at 201, 251, 301 ms.
    rig.world.set_setpoint(90.0, at_ns=rig.clock.now_ns)
    sp_at = rig.clock.now_ns
    th.device.faults.late_reply_ns = 0
    th.device.reply_delay_ns = 260 * MS
    th.raw_backend.refresh_faults()

    # Let the third late reply arrive during #4 (sent now, reply ready at +260 ms).
    # The third reply was sent at sp_at - ~50 ms, ready ~200 ms after that.
    tx4 = _wtx(th.send("read_t", {}, timeout_ms=900))
    assert tx4.sent_at_ns is not None
    expected4_at_send = rig.world.temperature_at(tx4.sent_at_ns)
    assert rig.pump_until(lambda: tx4.done, timeout_ms=2000)
    assert tx4.status is TxStatus.ANSWERED
    t4 = _f(tx4.values["T"])
    assert abs(t4 - expected4_at_send) < 0.01, (t4, expected4_at_send)
    assert th.late_count >= 3, th.late_count
    assert len(th.late_responses) >= 3
    assert all(ev.tx_id in {t.tx_id for t in late_txs} for ev in th.late_responses)
    assert rig.pump_until(lambda: th.device.queued_frames == 0, timeout_ms=1000)
    assert th.device.queued_frames == 0
    _ = sp_at
    rig.close()


def test_r1_real_backend_paths_demultiplex_late_bytes() -> None:
    sched = Scheduler()
    sched.advance_to(NS)
    w = SimulatorWorld(_th_cfg())
    dev = WorldDevice(
        w,
        thermostat_protocol(),
        kind="thermostat",
        reply_delay_ns=1 * MS,
        faults=WorldDeviceFaults(late_reply_ns=200 * MS),
    )
    wb = WorldBackend(dev, sched)
    backend: Backend = wb
    backend.open()
    proto = thermostat_protocol()
    wire = build_frame(resolve(proto, "read_t")).wire

    # Manual advance coupling for standalone Backend: device world time uses link elapsed.
    backend.write(wire, 0.05)
    seq1 = wb.last_write_seq
    assert seq1 >= 1
    sched.advance_to(sched.monotonic_ns() + 50 * MS)
    wb.expire_request(seq1)

    # Shift bath via shared variable so #2 reply differs measurably from #1's T=20.
    w.set_variable("bath_temp_c", 78.0)
    backend.write(wire, 0.6)
    seq2 = wb.last_write_seq
    assert seq2 != seq1

    framer = ResponsePlan.for_command(resolve(proto, "read_t")).create_framer(False)
    got: list[dict[str, object]] = []
    for _ in range(3000):
        now = sched.monotonic_ns()
        chunk = backend.read(4096, 0.0)
        if chunk is not None:
            for rec in framer.feed(chunk.data, now, complete=chunk.frame_complete):
                if rec.problem is None and rec.matches:
                    got.append({bv.id: bv.value for bv in rec.values if bv.field})
        if got:
            break
        sched.advance_to(now + MS)
    assert got, "active Backend read never delivered #2 reply"
    t2 = _f(got[0]["T"])
    # Bath relaxes from 78 toward setpoint 20 (tau=0.2 s), but #2 reply is computed
    # immediately at #2 request time (~60 ms link elapsed), far above #1's stale 20 C.
    assert 40.0 < t2 <= 78.0, t2
    assert wb.late_events and wb.late_events[0].tx_id == seq1
    backend.close()


def test_r1_wire_bytes_unchanged_and_link_late_fault_mode() -> None:
    faults = WorldDeviceFaults(late_reply_ns=300 * MS)
    w = SimulatorWorld(_th_cfg())
    dev = WorldDevice(w, thermostat_protocol(), kind="thermostat", faults=faults)
    assert dev.link_faults().late_ns == 300 * MS

    # Direct domain Link late_reply fault: no bytes before late deadline.
    link = Link(dev, dev.link_faults())
    link.open(0)
    assert link.write(b"\x20", 0) == 1
    assert link.read(64, 10 * MS) is None
    link.close()

    rig2 = VirtualWorldRig(config=_th_cfg())
    th = rig2.add_thermostat("s_th", faults=faults)
    writes: list[bytes] = []
    orig_write = th.backend.write

    def spy_write(data: bytes, timeout_s: float) -> int:
        writes.append(data)
        return orig_write(data, timeout_s)

    th.backend.write = spy_write  # type: ignore[method-assign]
    t1 = _wtx(th.send("read_t", {}, timeout_ms=50))
    assert rig2.pump_until(lambda: t1.done, timeout_ms=200)
    assert t1.status is TxStatus.TIMEOUT
    assert writes == [b"\x20"]
    rig2.close()


def test_r2_overshoot_closed_form_dt_invariant_and_consistent() -> None:
    cfg = WorldConfig(
        start_temp_c=20.0,
        tau_s=2.0,
        overshoot_c=4.0,
        overshoot_tau_s=6.0,
        thermostat_noise_c=0.0,
        photometer_noise=0.0,
    )
    w1 = SimulatorWorld(cfg)
    w1.set_setpoint(30.0, at_ns=0)
    assert w1.read_temperature(0) == pytest.approx(20.0, abs=1e-12)
    assert w1.temp_c == pytest.approx(20.0, abs=1e-12)

    w2 = SimulatorWorld(cfg)
    w2.set_setpoint(30.0, at_ns=0)
    one_step_preview = w1.temperature_at(NS)
    t_one = w1.advance_to(NS)
    for k in range(1, 11):
        w2.advance_to(k * 100 * MS)
    t_fine = w2.temp_c
    assert abs(t_one - t_fine) < 1e-9, (t_one, t_fine)
    assert abs(one_step_preview - t_one) < 1e-12
    assert w1.temperature_at(NS) == pytest.approx(t_one, abs=1e-12)
    assert w1.read_temperature(NS) == pytest.approx(t_one, abs=1e-12)
    assert w1.get_variable("bath_temp_c") == pytest.approx(t_one, abs=1e-12)

    # Genuine overshoot peak above setpoint then decay back near setpoint.
    w_peak = SimulatorWorld(cfg)
    w_peak.set_setpoint(30.0, at_ns=0)
    vals = [w_peak.advance_to(k * 100 * MS) for k in range(1, 201)]
    peak = max(vals)
    assert 30.5 < peak <= 34.0, peak
    assert abs(w_peak.advance_to(40 * NS) - 30.0) < 0.01

    # Zero overshoot stays monotonic exponential.
    w_mono = SimulatorWorld(replace(cfg, overshoot_c=0.0))
    w_mono.set_setpoint(30.0, at_ns=0)
    mvals = [w_mono.advance_to(k * 200 * MS) for k in range(1, 20)]
    assert all(b >= a - 1e-12 for a, b in zip(mvals, mvals[1:], strict=False))
    assert all(v < 30.0 for v in mvals)


def test_r2_temperature_at_pure_without_rng_consumption() -> None:
    cfg = WorldConfig(
        start_temp_c=20.0,
        tau_s=2.0,
        overshoot_c=4.0,
        overshoot_tau_s=6.0,
        thermostat_noise_c=0.01,
        seed=99,
    )
    a = SimulatorWorld(cfg)
    b = SimulatorWorld(cfg)
    a.set_setpoint(30.0, at_ns=0)
    b.set_setpoint(30.0, at_ns=0)
    now_before = a.now_ns
    for k in range(1, 10):
        a.temperature_at(NS * k)
    assert a.now_ns == now_before
    seq_a = [a.read_temperature(k * 100 * MS) for k in range(1, 20)]
    seq_b = [b.read_temperature(k * 100 * MS) for k in range(1, 20)]
    assert seq_a == seq_b


def test_r3_set_bath_temp_variable_syncs_physics_and_photometer() -> None:
    cfg = WorldConfig(
        start_temp_c=20.0,
        tau_s=10.0,
        thermostat_noise_c=0.0,
        photometer_noise=0.0,
    )
    w = SimulatorWorld(cfg)
    w.set_setpoint(30.0, at_ns=0)
    w.advance_to(2 * NS)
    t_old = w.temp_c
    assert 20.0 < t_old < 30.0

    w.set_variable("bath_temp_c", 88.0)
    assert w.get_variable("bath_temp_c") == 88.0
    assert w.temp_c == pytest.approx(88.0, abs=1e-12)
    assert w.read_temperature(2 * NS) == pytest.approx(88.0, abs=1e-12)
    assert w.read_absorbance(2 * NS) == pytest.approx(model_absorbance(88.0), abs=1e-12)

    # Photometer device measures A from shared bath temperature variable at fixed time.
    ph = WorldDevice(w, photometer_protocol(), kind="photometer", reply_delay_ns=0)
    meas = ph.simulate_exchange("measure", {}, 2 * NS)
    assert meas is not None
    vals, _delay = meas
    assert _f(vals["A"]) == pytest.approx(model_absorbance(88.0), abs=1e-4)

    # Subsequent advance relaxes from 88 toward setpoint 30 (does NOT snap back to t_old).
    t_after = w.advance_to(7 * NS)
    expected_after = 30.0 + (88.0 - 30.0) * math.exp(-0.5)
    assert t_after == pytest.approx(expected_after, abs=1e-9), (t_after, expected_after)
    assert abs(t_after - t_old) > 10.0
    assert w.get_variable("bath_temp_c") == pytest.approx(t_after)

    # Noisy worlds stay within noise bound of 88 at fixed instant.
    wn = SimulatorWorld(replace(cfg, thermostat_noise_c=0.004, photometer_noise=0.001))
    wn.advance_to(2 * NS)
    wn.set_variable("bath_temp_c", 88.0)
    assert abs(wn.read_temperature(2 * NS) - 88.0) <= 0.004
    assert abs(wn.read_absorbance(2 * NS) - model_absorbance(88.0)) <= 0.001

    # Canonical setpoint variable write updates world setpoint coherently.
    w.set_variable("thermostat_setpoint_c", 50.0)
    assert w.setpoint_c == 50.0
