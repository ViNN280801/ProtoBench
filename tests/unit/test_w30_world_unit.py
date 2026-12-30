"""Unit properties for W30 world physics, protocols, fault knobs and D10 link faults."""

from __future__ import annotations

import importlib
from dataclasses import replace

import pytest

from protobench.domain.receive import ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator.device import Faults, Link
from protobench.domain.transport import ControlKind, ControlOp
from protobench.domain.simulator.scheduler import Scheduler
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import WorldDevice, WorldDeviceFaults
from protobench.domain.simulator.world_protocol import (
    PH_PROTOCOL_ID,
    model_absorbance,
    photometer_protocol,
    photometer_protocol_tree,
    spectro_protocol_tree,
    thermostat_protocol,
    thermostat_protocol_tree,
)
from protobench.domain.simulator.world_scenarios import (
    s5_experiment_tree,
    t1_experiment_tree,
)
from protobench.infrastructure.formats import Codec, ExperimentCodec

pytestmark = pytest.mark.unit


def test_protocol_trees_validate_and_roundtrip() -> None:
    from protobench_storage.simulator import world_protocol

    assert photometer_protocol is world_protocol.photometer_protocol
    codec = Codec(importlib.import_module)
    th = codec.validate(thermostat_protocol_tree("custom_th")).protocol
    ph = codec.validate(photometer_protocol_tree("custom_ph")).protocol
    sp = codec.validate(spectro_protocol_tree("custom_sp")).protocol
    assert th.settings is not None and len(th.commands) == 4
    assert len(ph.commands) == 4 and len(sp.commands) == 5
    inc = photometer_protocol(PH_PROTOCOL_ID, compatible=False)
    assert {c.id for c in inc.commands} != {c.id for c in photometer_protocol().commands}
    assert model_absorbance(40.0) == pytest.approx(0.66)
    assert model_absorbance(25.0) == pytest.approx(0.5025)
    exp_codec = ExperimentCodec(importlib.import_module)
    assert exp_codec.validate(t1_experiment_tree([30.0])).experiment.roles
    assert exp_codec.validate(s5_experiment_tree(period_ms=None)).experiment.roles


def test_world_config_validation_and_named_variables() -> None:
    with pytest.raises(ValueError):
        WorldConfig(tau_s=0)
    with pytest.raises(ValueError):
        WorldConfig(overshoot_tau_s=0)
    with pytest.raises(ValueError):
        WorldConfig(thermostat_noise_c=-1)
    with pytest.raises(ValueError):
        WorldConfig(photometer_noise=-0.1)
    with pytest.raises(ValueError):
        WorldConfig(measurement_delay_ms=-1)
    with pytest.raises(ValueError):
        WorldConfig(runaway_ramp_s=0)

    w = SimulatorWorld(
        WorldConfig(start_temp_c=20.0, thermostat_noise_c=0.0, photometer_noise=0.0),
        seed=7,
    )
    assert w.last_absorbance == pytest.approx(model_absorbance(20.0))
    w.set_variable("reagent", "A")
    w.write_variable("dose", 2.5)
    assert w.get_variable("reagent") == "A"
    assert w.read_variable("dose") == 2.5 and w.get_variable("absent", 99) == 99
    snap = dict(w.variables)
    snap["reagent"] = "changed"
    assert w.get_variable("reagent") == "A"
    with pytest.raises(ValueError):
        w.advance_to(-1)
    with pytest.raises(ValueError):
        w.temperature_at(-1)


class _ManualClock:
    def __init__(self, now: int) -> None:
        self.now = now

    def monotonic_ns(self) -> int:
        return self.now


def test_thermostat_monotonic_overshoot_and_clock_port() -> None:
    clk = _ManualClock(1_000_000_000)
    w = SimulatorWorld(
        WorldConfig(start_temp_c=20.0, tau_s=2.0, thermostat_noise_c=0.0, overshoot_c=0.0),
        clock=clk,
    )
    w.set_setpoint(80.0)
    errs = []
    for _ in range(20):
        clk.now += 500_000_000
        w.advance_to(clk.now)
        assert w.now_ns == clk.now
        errs.append(abs(w.temp_c - 80.0))
    assert all(b <= a + 1e-12 for a, b in zip(errs, errs[1:], strict=False)), errs

    # Optional overshoot produces a bounded transient that decays toward target.
    w2 = SimulatorWorld(
        WorldConfig(
            start_temp_c=20.0,
            tau_s=2.0,
            overshoot_c=4.0,
            overshoot_tau_s=6.0,
            thermostat_noise_c=0.0,
        )
    )
    w2.advance_to(1_000_000_000)
    w2.set_setpoint(30.0, at_ns=1_000_000_000)
    peak = max(w2.advance_to(1_000_000_000 + k * 100_000_000) for k in range(1, 60))
    assert 30.0 < peak <= 34.0
    prev = w2.temperature_at(w2.now_ns + 1_000_000_000)
    assert prev > 29.0

    w2.set_never_settle(False)
    with pytest.raises(ValueError):
        w2.set_never_settle(True, -0.1)
    with pytest.raises(ValueError):
        w2.start_runaway(ramp_s=0)


def test_runaway_reaches_target_and_absorbance_exact() -> None:
    w = SimulatorWorld(WorldConfig(start_temp_c=10.0, thermostat_noise_c=0.0, photometer_noise=0.0))
    w.advance_to(1_000_000_000)
    w.set_setpoint(30.0, at_ns=1_000_000_000)
    preview = w.temperature_at(2_000_000_000)
    assert 10.0 < preview < 30.0 and w.temp_c < 20.0
    w.start_runaway(target_c=96.0, ramp_s=1.0, at_ns=1_000_000_000)
    rp = w.temperature_at(1_500_000_000)
    assert 10.0 < rp < 96.0
    w.advance_to(1_600_000_000)
    assert w.temp_c < 96.0
    w.advance_to(2_000_000_000)
    assert w.temp_c == 96.0 and w.runaway_reached_ns == 2_000_000_000
    assert w.read_absorbance() == pytest.approx(model_absorbance(96.0))
    w.set_setpoint(25.0, at_ns=2_100_000_000)
    assert not w.runaway_active and w.setpoint_c == 25.0


def test_device_faults_mapping_and_protocol_errors() -> None:
    faults = WorldDeviceFaults(
        stall_until_ns=10,
        trickle_chunk_size=3,
        trickle_gap_ns=20,
        late_reply_ns=5,
        flap_up_ns=7,
        flap_down_ns=8,
    )
    lf = faults.link_faults()
    assert lf == Faults(
        stall_until_ns=10,
        late_ns=5,
        chunk_size=3,
        gap_ns=20,
        up_ns=7,
        down_ns=8,
    )
    w = SimulatorWorld()
    w.advance_to(1_000_000_000)
    ph = WorldDevice(w, photometer_protocol(), kind="photometer")
    ph.faults.gone = True
    with pytest.raises(ConnectionError):
        ph.check(0)
    assert ph.simulate_exchange("measure", {}, 1_000_000_000) is None
    ph.faults.gone = False
    ph.faults.cable_pulled = True
    assert ph.simulate_exchange("measure", {}, 1_000_000_000) is None
    ph.faults.cable_pulled = False

    # Bad parameter fails request build -> None; invalid reply encoding raises ValueError.
    assert ph.simulate_exchange("unknown_cmd", {}, 1_000_000_000) is None
    th = WorldDevice(w, thermostat_protocol(), kind="thermostat")
    assert th.simulate_exchange("set_t", {"target": -5}, 1_000_000_000) is None

    ph_no_cmd = replace(photometer_protocol(), commands=())
    with pytest.raises(ValueError):
        WorldDevice(w, ph_no_cmd, kind="photometer")

    # Protocol containing an unbuildable default-parameter command still builds others.
    tree = thermostat_protocol_tree("partial_th")
    tree["commands"].append(
        {
            "id": "needs_param",
            "name": "Needs param",
            "code": "44",
            "params": [{"id": "v", "type": "u16"}],
            "payload": [{"id": "vb", "kind": "field", "param": "v", "type": "u16"}],
            "response": thermostat_protocol_tree()["commands"][0]["response"],
        }
    )
    from protobench.domain.formats.project import Projection

    part_proto = Projection().project(tree)
    pdev = WorldDevice(w, part_proto, kind="thermostat")
    assert "needs_param" not in pdev._resolved

    ph.reset()
    assert ph.outstanding == 0
    ph.consume(b"\xff\x99", 0)
    ph.consume(b"\x20", 0)  # partial request frame buffered
    ph.consume(b"", 0)
    th.simulate_exchange("read_t", {}, 1_000_000_000)
    th.simulate_wire_exchange(b"\x20", 0)


def test_d10_stall_trickle_late_and_flap_over_real_link() -> None:
    w = SimulatorWorld(WorldConfig(thermostat_noise_c=0.0))
    proto = thermostat_protocol()
    sched = Scheduler()

    # Trickle + late reply via Link: reassemble using real ResponseFramer.
    dev = WorldDevice(
        w,
        proto,
        kind="thermostat",
        reply_delay_ns=1_000_000,
        faults=WorldDeviceFaults(
            trickle_chunk_size=2, trickle_gap_ns=1_000_000, late_reply_ns=3_000_000
        ),
    )
    from protobench.infrastructure.transports.loopback import LoopbackBackend

    lb = LoopbackBackend(dev, sched, dev.link_faults())
    lb.open()
    req = resolve(proto, "read_t")
    from protobench.application.frame_engine import build_frame

    wire = build_frame(req).wire
    lb.write(wire, 0)
    framer = ResponsePlan.for_command(req).create_framer(False)
    got = []
    for _ in range(200):
        ch = lb.read(64, 0.01)
        if ch is not None:
            got.extend(framer.feed(ch.data, sched.monotonic_ns(), complete=ch.frame_complete))
        if got:
            break
    assert got and got[0].matches and got[0].problem is None
    vals = {bv.id: bv.value for bv in got[0].values if bv.field}
    assert abs(float(vals["T"]) - 25.0) < 0.1

    # Stall link: non-blocking WorldBackend.read returns None before stall deadline.
    from protobench.application.simulator_world import WorldBackend

    sdev = WorldDevice(
        w,
        proto,
        kind="thermostat",
        faults=WorldDeviceFaults(stall_until_ns=50_000_000),
    )
    wb = WorldBackend(sdev, sched)
    wb.open()
    wb.write(wire, 0)
    assert wb.read(64, 0.0) is None
    sched.advance_to(sched.monotonic_ns() + 60_000_000)
    # Link ready deadline holds read until stall_until_ns; later polls deliver bytes.
    sched.advance_to(sched.monotonic_ns() + 50_000_000)
    chunk = wb.read(64, 0.0)
    assert chunk is not None
    wb.control(ControlOp(ControlKind.DTR, True))
    assert wb.last_control is not None
    wb.cancel()
    with pytest.raises(InterruptedError):
        wb.read(64, 0.0)
    wb.close()
    with pytest.raises(ConnectionError):
        wb.read(64, 0.0)
    wb.open()
    with pytest.raises(ValueError):
        wb.read(0, 0.0)
    with pytest.raises(ValueError):
        wb.write(wire, -1.0)

    # Flapping link opens and drops on schedule through domain Link.
    fdev = WorldDevice(
        w, proto, kind="thermostat", faults=WorldDeviceFaults(flap_up_ns=10, flap_down_ns=20)
    )
    link = Link(fdev, fdev.link_faults())
    link.open(0)
    with pytest.raises(ConnectionError):
        link.open(15)
    link.open(0)
    with pytest.raises(ConnectionError):
        for t in range(15, 40, 5):
            link.check_link(t)
