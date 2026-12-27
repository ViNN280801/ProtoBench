"""Unit branches for W30 virtual sessions, dry run bridge and net harness teardown."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from support import needs_pty

from protobench.application.ports import TransactionHandle
from protobench.application.simulator_world import (
    SchedulerClock,
    SchedulerTimer,
    VirtualWorldRig,
    WorldBackend,
    WorldFaultController,
    WorldTxHandle,
    dry_run_on_world,
)
from protobench.application.transport.session import SessionStateError
from protobench.domain.model.experiment import RoleBinding
from protobench.domain.program.runner import (
    DryRunDriver,
    DryRunReply,
    RunOutcome,
)
from protobench.domain.simulator.scheduler import Scheduler
from protobench.domain.simulator.world import SimulatorWorld
from protobench.domain.simulator.world_devices import WorldDevice, WorldDeviceFaults
from protobench.domain.simulator.world_protocol import (
    PH_PROTOCOL_ID,
    SPECTRO_PROTOCOL_ID,
    TH_PROTOCOL_ID,
    photometer_protocol,
    thermostat_protocol,
)
from protobench.domain.simulator.world_scenarios import s5_experiment_tree
from protobench.domain.transport import TxStatus

from integration.w30_helpers import load_doc, to_float

pytestmark = pytest.mark.unit


def _wtx(tx: TransactionHandle) -> WorldTxHandle:
    assert isinstance(tx, WorldTxHandle)
    return tx


def test_timer_cancel_and_scheduler_clock() -> None:
    sched = Scheduler()
    clock = SchedulerClock(sched)
    timer = SchedulerTimer(sched)
    fired: list[str] = []
    t1 = timer.call_at(10, lambda: fired.append("a"))
    timer.call_at(20, lambda: fired.append("b"))
    assert timer.pending_count() == 2
    t1.cancel()
    t1.cancel()
    assert timer.pending_count() == 1
    sched.advance_to(25)
    assert fired == ["b"] and clock.now_ns == 25 and clock.monotonic_ns() == 25


def test_backend_protocol_and_error_branches() -> None:
    from protobench.application.transport.ports import Backend

    sched = Scheduler()
    w = SimulatorWorld()
    dev = WorldDevice(w, thermostat_protocol(), kind="thermostat")
    wb: Backend = WorldBackend(dev, sched)
    wb.open()
    with pytest.raises(ValueError):
        wb.write(b"\x20", -0.5)
    with pytest.raises(ValueError):
        wb.read(0, 0.0)
    wb.cancel()
    with pytest.raises(InterruptedError):
        wb.read(64, 0.0)
    wb.open()
    wb.close()
    with pytest.raises(ConnectionError):
        wb.write(b"\x20", 0.1)


def test_session_lifecycle_cancel_timeout_trickle_and_expect_none() -> None:
    rig = VirtualWorldRig()
    # Fast trickle device with 2-byte chunks and gaps.
    f = WorldDeviceFaults(trickle_chunk_size=2, trickle_gap_ns=1_000_000)
    h = rig.add_thermostat("s_th", faults=f)
    assert h.link_state == "open"

    # Future-dated queued send cancelled before wire delivery never reaches device.
    fut = _wtx(h.send("set_t", {"target": 55}, at_ns=rig.clock.now_ns + 50_000_000))
    fut.cancel()
    assert fut.status is TxStatus.CANCELLED
    rig.advance_ms(60)
    assert "set_t" not in h.device.command_log

    # expect_response=False completes without waiting for reply.
    tx_no = _wtx(h.send("read_t", {}, expect_response=False))
    assert tx_no.status is TxStatus.ANSWERED

    # Trickle exchange decodes through ResponseFramer.
    tx_tr = _wtx(h.send("read_t", {}, timeout_ms=500))
    assert rig.pump_until(lambda: tx_tr.done)
    assert tx_tr.status is TxStatus.ANSWERED and "T" in tx_tr.values

    # Active cancel drops queued reply and allows next send cleanly.
    slow = WorldDevice(
        rig.world,
        photometer_protocol(),
        kind="photometer",
        clock=rig.clock,
        faults=WorldDeviceFaults(mute=True),
    )
    hp = rig.add_session("s_mute", photometer_protocol(), slow)
    tx_m = _wtx(hp.send("measure", {}, timeout_ms=100))
    assert rig.pump_until(lambda: tx_m.status is TxStatus.TIMEOUT, timeout_ms=500)
    tx_m2 = _wtx(hp.send("measure", {}, timeout_ms=100))
    tx_m2.cancel()
    assert tx_m2.status is TxStatus.CANCELLED and tx_m2.error == "cancelled"

    # Simulate unexpected wire frame that fails decode/match: inject raw noise into read queue.
    bad_dev = WorldDevice(
        rig.world,
        photometer_protocol(),
        kind="photometer",
        clock=rig.clock,
        faults=WorldDeviceFaults(mute=True),
    )
    hb = rig.add_session("s_bad", photometer_protocol(), bad_dev)
    tx_b = _wtx(hb.send("measure", {}, timeout_ms=50))
    bad_dev.add_response(b"\xff\xff\xff\xff\xff\xff", 0)
    assert rig.pump_until(lambda: tx_b.status is TxStatus.TIMEOUT, timeout_ms=200)
    assert hb.decode_errors >= 1

    # Error on invalid command/params and closed/released session.
    with pytest.raises(ValueError):
        h.send("nonexistent", {})
    with pytest.raises(ValueError):
        h.send("set_t", {"target": -1})
    assert h.released is False
    h.open()
    h.release()
    h.release()
    with pytest.raises(SessionStateError):
        h.send("read_t", {})
    with pytest.raises(SessionStateError):
        h.open()
    assert not h.reconnect()


def test_session_link_states_reconnect_and_drop_before_open() -> None:
    rig = VirtualWorldRig()
    ph = rig.add_photometer("s_ph")
    states: list[str] = []
    unsub = ph.subscribe_state(states.append)
    unsub_frames = ph.subscribe_frames(lambda ev: None)
    unsub_frames()

    fut = _wtx(ph.send("measure", {}, at_ns=rig.clock.now_ns + 100_000_000))
    ph.set_link_state("reconnecting")
    assert fut.status is TxStatus.ERROR and fut.error == "disconnected"
    ph.set_link_state("open")
    assert ph.link_state == "open"

    rig.faults.pull_photometer_cable("s_ph")
    assert not ph.reconnect() and ph.link_state == "failed"
    rig.faults.replug_photometer_cable("s_ph")
    assert ph.reconnect() and ph.link_state == "open"
    assert "open" in states

    # Cable pull during an in-flight measurement finishes poll with disconnected error.
    ph.device.measurement_delay_ns = 50_000_000
    tx = _wtx(ph.send("measure", {}, timeout_ms=200))
    rig.advance_ms(2)
    rig.faults.pull_photometer_cable("s_ph")
    assert rig.pump_until(lambda: tx.done, timeout_ms=100)
    assert tx.status is TxStatus.ERROR and tx.error == "disconnected"
    assert ph.link_state == "closed" and ph.outstanding == 0

    # Queued frame drained while session link_state marked closed.
    rig.faults.replug_photometer_cable("s_ph")
    ph.reconnect()
    tx2 = _wtx(ph.send("measure", {}, at_ns=rig.clock.now_ns + 10_000_000))
    ph.link_state = "closed"
    rig.advance_ms(20)
    assert tx2.status is TxStatus.ERROR

    ph.link_state = "open"
    ph.set_link_state("open")
    assert ph.link_state == "open"
    unsub()


def test_fault_controller_edges() -> None:
    w = SimulatorWorld()
    fc = WorldFaultController(w)
    with pytest.raises(KeyError):
        fc.pull_photometer_cable()
    with pytest.raises(ValueError):
        fc.thermostat_mute()

    th_dev = WorldDevice(w, thermostat_protocol(), kind="thermostat")
    p1 = WorldDevice(w, photometer_protocol(), kind="photometer")
    p2 = WorldDevice(w, photometer_protocol(), kind="photometer")
    fc = WorldFaultController(w, thermostat=th_dev, photometers={"p1": p1, "p2": p2})
    fc.thermostat_mute(True, cleanup_only=True)
    assert "lamp_off" in th_dev.faults.drop_commands
    fc.thermostat_mute(False, cleanup_only=True)
    assert "lamp_off" not in th_dev.faults.drop_commands
    fc.thermostat_mute(True, cleanup_only=False)
    assert th_dev.faults.mute and w.thermostat_muted
    fc.thermostat_mute(False, cleanup_only=False)

    fc.pull_photometer_cable("p2")
    assert bool(p2.faults.cable_pulled)
    fc.photometer_gone("p2")
    fc.replug_photometer_cable("p2")
    assert bool(p2.faults.cable_pulled)  # gone devices never replug
    fc.clear_photometer_faults("p2")
    assert not p2.faults.gone and not p2.faults.cable_pulled
    fc.pull_photometer_cable()  # default first photometer
    p1_cable = p1.faults.cable_pulled
    assert p1_cable
    fc.clear_photometer_faults()
    assert not p1.faults.cable_pulled
    fc.never_settle(False)


def test_legacy_dry_run_and_world_bridge_variants() -> None:
    s_tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "leg1",
        "name": "leg1",
        "roles": [{"id": "r", "protocol": {"id": TH_PROTOCOL_ID}, "response_timeout_ms": 200}],
        "series": [{"id": "ts", "source": {"role": "r", "command": "read_t", "field": "T"}}],
        "program": [
            {
                "id": "s",
                "kind": "send",
                "send": {"role": "r", "command": "read_t", "timeout_ms": 100},
            },
            {"id": "rec", "kind": "record", "series": ["ts"]},
        ],
    }
    sdoc = load_doc(s_tree)
    from protobench.domain.program.runner import ProgramRunner, ProtocolPin

    runner = ProgramRunner.start(sdoc, {"r": ProtocolPin()}, 1_000_000_000, bindings={"r": "r"})
    drv = DryRunDriver(runner, 1_000_000_000)
    leg_res = drv.run()
    assert leg_res.outcome is RunOutcome.COMPLETED
    assert drv.records[0].values["ts"] == 1  # legacy dummy value preserved

    direct = DryRunDriver.run_document(
        sdoc,
        time_scale=5.0,
        responder=lambda role, cmd, params, at: DryRunReply({"T": 31.5}, 1_000_000),
    )
    assert direct.outcome is RunOutcome.COMPLETED

    sp_tree = s5_experiment_tree(count=2, period_ms=50)
    sp_doc = load_doc(sp_tree)
    res_sp = dry_run_on_world(
        sp_doc,
        bindings=[RoleBinding("meter", "custom_sess")],
        role_kinds={"meter": "spectro"},
        time_scale=3.0,
    )
    assert res_sp.outcome is RunOutcome.COMPLETED and len(res_sp.rows) == 2
    assert all(to_float(row["i_series"]) > 0 for row in res_sp.rows)

    mix_tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "mix",
        "name": "mix",
        "roles": [
            {"id": "th", "protocol": {"id": TH_PROTOCOL_ID}, "response_timeout_ms": 200},
            {
                "id": "optics_spectro",
                "protocol": {"id": SPECTRO_PROTOCOL_ID},
                "response_timeout_ms": 2000,
            },
            {"id": "other_optics", "protocol": {"id": PH_PROTOCOL_ID}, "response_timeout_ms": 200},
        ],
        "program": [
            {
                "id": "a",
                "kind": "send",
                "send": {"role": "th", "command": "read_t", "timeout_ms": 100},
            },
            {
                "id": "b",
                "kind": "send",
                "send": {"role": "optics_spectro", "command": "read", "timeout_ms": 500},
            },
            {
                "id": "c",
                "kind": "send",
                "send": {"role": "other_optics", "command": "measure", "timeout_ms": 500},
            },
        ],
    }
    mix_doc = load_doc(mix_tree)
    mixed = dry_run_on_world(
        mix_doc, bindings={"th": "x", "optics_spectro": "y", "other_optics": "z"}
    )
    assert mixed.outcome is RunOutcome.COMPLETED

    pr_tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "pr",
        "name": "pr",
        "roles": [{"id": "th", "protocol": {"id": TH_PROTOCOL_ID}, "response_timeout_ms": 200}],
        "program": [
            {"id": "p", "kind": "prompt", "message": "ok?", "mode": "confirm"},
            {
                "id": "s",
                "kind": "send",
                "send": {"role": "th", "command": "read_t", "timeout_ms": 100},
            },
        ],
    }
    pr_doc = load_doc(pr_tree)
    pr_res = dry_run_on_world(pr_doc, prompt_answer=True)
    assert pr_res.outcome is RunOutcome.COMPLETED

    with pytest.raises(ValueError):
        dry_run_on_world(sdoc, time_scale=0.0)

    # Bridge responder None branch for unmapped role.
    from protobench.application.simulator_world import _DryRunWorldBridge

    bridge = _DryRunWorldBridge(SimulatorWorld(), sdoc)
    assert bridge.respond("unmapped_role", "read_t", {}, 1_000_000_000) is None


def test_net_harness_timer_loop_and_failure_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    import threading
    from protobench.infrastructure import simulator_world_net as net

    with pytest.raises(ValueError):
        net.ScaledClock(0.0)

    sc = net.ScaledClock(10.0)
    mt = net.MainTimer(sc)
    hits: list[int] = []
    mt.call_at(sc.monotonic_ns() - 1, lambda: hits.append(1))
    t2 = mt.call_at(sc.monotonic_ns() + 10**12, lambda: hits.append(2))
    assert mt.pending() == 2
    t2.cancel()
    assert mt.pending() == 1
    assert mt.run_due() == 1 and hits == [1] and mt.pending() == 0

    class _FakeSrv:
        def poll(self, timeout: float) -> None:
            time.sleep(0.001)
            raise ValueError("boom")

    with net.WorldServerLoop(_FakeSrv(), "w30-unit-loop") as loop:  # type: ignore[arg-type]
        threading.Event().wait(0.01)
    assert loop.joined

    class _FakeSession:
        session_id = "fake_s"
        state = SimpleNamespace(value="opening")

        def open(self) -> None:
            pass

        def close(self) -> None:
            raise RuntimeError("close fail")

        def drain_control(self) -> None:
            pass

        def drain_bulk(self, now_ns: int, force: bool = False) -> None:
            pass

    clock = net.ScaledClock(1.0)
    ch = net._RealChannel("fake_s", thermostat_protocol(), lambda d: None, clock, "u")  # type: ignore[arg-type, return-value]
    ch.session = _FakeSession()  # type: ignore[assignment]
    with pytest.raises(TimeoutError):
        ch.open(timeout_s=0.01)
    ch.close()

    def bad_open(self: Any, timeout_s: float = 5.0) -> None:
        raise RuntimeError("open failed")

    monkeypatch.setattr(net._RealChannel, "open", bad_open)
    wrig = net.WorldTcpRig(scale=1.0)
    from protobench.domain.simulator.device import Echo

    wrig.add_session("s_fail", Echo(), thermostat_protocol())
    with pytest.raises(RuntimeError):
        wrig.open()
    assert wrig.closed


@needs_pty
def test_net_harness_pty_cleanup() -> None:
    from protobench.infrastructure import simulator_world_net as net

    with net.WorldTcpPtyRig(scale=50.0) as rig:
        assert rig.serial_path.startswith("/dev/pts/")
        assert rig.th_handle is not None
    rig.close()
