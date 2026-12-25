"""Real TCP regressions for W28 R1, R3, R4 and R5 (review fix round)."""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.programs import ChannelSessionHandle, PerfCounterClock, ProgramService
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import read_journal
from protobench.application.transport.session import SessionStateError
from protobench.domain.program.runner import (
    RunOutcome,
    RunState,
    RunEvent,
    StopCommand,
    TxDoneEvent,
    TxOutcome,
)
from protobench.domain.program.runner import HoldCommand

from integration.w28_fixtures import (
    NS,
    PH_PROTOCOL_ID,
    TH_PROTOCOL_ID,
    MainTimer,
    PhotometerSim,
    ThermostatSim,
    TcpSimRig,
    base_tree,
    emergency_tree,
    load_experiment,
    photometer_protocol,
    t9_tree,
    thermostat_protocol,
)

pytestmark = pytest.mark.integration


def _st(obj: Any) -> str:
    return str(obj.state.value)


def _mk_rig(
    reg: list[TcpSimRig], dev: Any, proto: Any, sid: str, owner: str = "w28-fix"
) -> TcpSimRig:
    r = TcpSimRig(dev, proto, sid, owner=owner)
    reg.append(r)
    r.open()
    return r


def _pump_for(rigs: list[TcpSimRig], timer: MainTimer, svc: ProgramService, seconds: float) -> None:
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        for r in rigs:
            r.pump()
        timer.run_due()
        svc.pump()
        time.sleep(0.002)


def _pump_until(
    rigs: list[TcpSimRig],
    timer: MainTimer,
    svc: ProgramService,
    pred: Any,
    timeout_s: float = 5.0,
) -> bool:
    end = time.perf_counter() + timeout_s
    while time.perf_counter() < end:
        for r in rigs:
            r.pump()
        timer.run_due()
        svc.pump()
        if pred():
            return True
        time.sleep(0.002)
    return bool(pred())


def _clean_role(rid: str, pid: str, to_ms: int, dl_ms: int, clean_to_ms: int) -> dict[str, Any]:
    return {
        "id": rid,
        "protocol": {"id": pid},
        "response_timeout_ms": to_ms,
        "cleanup": {
            "stage": 1,
            "deadline_ms": dl_ms,
            "steps": [
                {
                    "id": f"co_{rid}",
                    "kind": "send",
                    "send": {"role": rid, "command": "lamp_off", "timeout_ms": clean_to_ms},
                }
            ],
        },
    }


@pytest.mark.parametrize(
    "case",
    ("single_1500", "parallel_1500", "normal_monitor_800", "silent_read_2000"),
)
def test_w28_r1_tcp_cleanup_lamp_off_reaches_wire(case: str) -> None:
    reg: list[TcpSimRig] = []
    try:
        th_d, ph_d = ThermostatSim(), PhotometerSim()
        r1 = _mk_rig(reg, th_d, thermostat_protocol(), f"s_r1_th_{case[:10]}")
        r2 = _mk_rig(reg, ph_d, photometer_protocol(), f"s_r1_ph_{case[:10]}")
        tree = base_tree(f"r1_tcp_{case}")
        handles: dict[str, ChannelSessionHandle] = {r1.session.session_id: r1.handle}
        bindings = {"th": r1.session.session_id}
        stop_mode = True
        if case == "single_1500":
            th_d.reply_delay_ns = 30 * NS
            tree["roles"] = [_clean_role("th", TH_PROTOCOL_ID, 1500, 500, 300)]
            tree["program"] = [
                {
                    "id": "s",
                    "kind": "send",
                    "send": {"role": "th", "command": "read_t", "timeout_ms": 1500},
                }
            ]
        elif case == "parallel_1500":
            em = emergency_tree()
            ph_d.reply_delay_ns = 12 * NS
            tree["program"] = em["program"]
            tree["roles"] = [
                _clean_role("th", TH_PROTOCOL_ID, 1500, 1000, 400),
                _clean_role("ph", PH_PROTOCOL_ID, 1500, 1000, 400),
            ]
            handles[r2.session.session_id] = r2.handle
            bindings["ph"] = r2.session.session_id
        elif case == "normal_monitor_800":
            stop_mode = False
            th_d.reply_delay_ns = 120 * NS
            tree["roles"] = [_clean_role("th", TH_PROTOCOL_ID, 800, 500, 300)]
            tree["monitors"] = [
                {
                    "id": "m_slow",
                    "send": {"role": "th", "command": "read_t", "timeout_ms": 800},
                    "period_ms": 15,
                    "during_pause": True,
                    "max_misses": 50,
                }
            ]
            tree["program"] = [
                {
                    "id": "p",
                    "kind": "send",
                    "send": {
                        "role": "th",
                        "command": "set_t",
                        "params": {"target": 33},
                        "timeout_ms": 300,
                    },
                }
            ]
        else:
            th_d.drop_cmd = "read_t"
            tree["roles"] = [_clean_role("th", TH_PROTOCOL_ID, 2000, 500, 300)]
            tree["program"] = [
                {
                    "id": "s",
                    "kind": "send",
                    "send": {"role": "th", "command": "read_t", "timeout_ms": 2000},
                }
            ]
        doc = load_experiment(tree)
        clk = PerfCounterClock()
        tm = MainTimer(clk)
        svc = ProgramService(clk, tm)
        svc.start(doc, bindings, handles)
        t0 = time.perf_counter_ns()
        if stop_mode:
            ok_start = _pump_until(
                [r1, r2],
                tm,
                svc,
                lambda: (
                    "read_t" in th_d.commands
                    and (case != "parallel_1500" or len(ph_d.commands) > 0)
                ),
                3.0,
            )
            assert ok_start
            _pump_for([r1, r2], tm, svc, 0.01)
            assert svc.state is RunState.RUNNING and len(svc._active_txs) >= 1
            svc.on_event(StopCommand(clk.monotonic_ns(), emergency=True))
            t0 = time.perf_counter_ns()
        fin = _pump_until([r1, r2], tm, svc, lambda: _st(svc) == "finished", 4.0)
        _pump_for([r1, r2], tm, svc, 0.1)
        stop_to_fin_ms = (svc.done.at_ns - t0) / 1_000_000 if (svc.done and stop_mode) else 0.0
        assert fin and svc.done is not None
        assert th_d.lamp_on is False and "lamp_off" in th_d.commands
        assert all(v.value == "done" for v in svc.done.verdicts.values()), svc.done.verdicts
        if case == "parallel_1500":
            assert ph_d.lamp_on is False and "lamp_off" in ph_d.commands
            assert svc.done.outcome is RunOutcome.STOPPED
        elif case == "normal_monitor_800":
            assert svc.done.outcome is RunOutcome.COMPLETED
        else:
            assert svc.done.outcome is RunOutcome.STOPPED
            assert stop_to_fin_ms < 480.0
        if case == "silent_read_2000":
            assert th_d.commands.count("read_t") >= 1
    finally:
        for r in reversed(reg):
            r.close()


def test_w28_r3_journaled_disconnect_hold_d16_reconnect_and_journal_tcp() -> None:
    reg: list[TcpSimRig] = []
    writer = None
    try:
        dev = PhotometerSim()
        dev.drop_cmd = "measure"
        r = _mk_rig(reg, dev, photometer_protocol(), "s_r3_jour")
        sid = r.session.session_id
        tree = base_tree("r3_jour")
        tree["roles"] = [_clean_role("ph", PH_PROTOCOL_ID, 200, 1000, 300)]
        tree["program"] = [
            {
                "id": "first",
                "kind": "send",
                "send": {"role": "ph", "command": "start", "timeout_ms": 200},
            },
            {
                "id": "m",
                "kind": "send",
                "send": {"role": "ph", "command": "measure", "timeout_ms": 1500, "retries": 3},
            },
        ]
        doc = load_experiment(tree)
        clk = PerfCounterClock()
        tm = MainTimer(clk)
        root = Path(tempfile.mkdtemp(prefix="r3_jour_", dir="build"))
        header = build_header("run-r3-jour", doc, {"ph": sid}, {sid: r.handle}, clock=clk)
        writer = RunJournalWriter.create(root, header=header, clock=clk)
        jps = JournaledProgramService(clk, tm, writer)
        svc = jps.service
        jps.start(doc, {"ph": sid}, {sid: r.handle})

        ok_inf = _pump_until([r], tm, svc, lambda: dev.commands.count("measure") >= 1, 3.0)
        assert ok_inf
        errors_seen: list[tuple[str, str]] = []

        def spy_on_event(ev: RunEvent) -> None:
            if isinstance(ev, TxDoneEvent) and ev.status is TxOutcome.ERROR:
                errors_seen.append((ev.status.value, ev.error))
            orig_oe(ev)

        runner = jps.runner
        assert runner is not None
        orig_oe = runner.on_event
        dev.link_lost = True
        with patch.object(runner, "on_event", side_effect=spy_on_event):
            hold_ok = _pump_until([r], tm, svc, lambda: svc.state is RunState.HOLD, 4.0)
        assert hold_ok, (svc.state, dev.commands)
        disc = set(runner.disconnected_sessions)
        assert sid in disc
        assert "disconnected" in [e for _s, e in errors_seen]
        assert all(e != "" for _s, e in errors_seen)

        dev.link_lost = False
        rec_ok = jps.reconnect_session_for_role("ph")
        assert rec_ok is True
        assert _pump_until([r], tm, svc, lambda: r.session.state.value == "open", 4.0)
        m_after_open = dev.commands.count("measure")
        _pump_for([r], tm, svc, 0.4)
        assert dev.commands.count("measure") == m_after_open
        assert svc.state is RunState.HOLD

        assert jps.can_send_manual("ph") is True
        mtx = jps.send_manual("ph", "start", {})
        assert mtx is not None
        assert _pump_until([r], tm, svc, lambda: mtx.status.value == "answered", 2.0)

        jps.on_event(StopCommand(clk.monotonic_ns(), emergency=True))
        fin = _pump_until([r], tm, svc, lambda: _st(jps) == "finished", 5.0)
        _pump_for([r], tm, svc, 0.1)
        assert fin
        if writer.is_alive:
            writer.close(timeout_s=3.0)
        res = read_journal(writer.layout.journal)
        assert not res.issues
        tx_recs = [r_.data for r_ in res.records if r_.type == "tx"]
        assert any(
            d.get("session_id") == sid and d.get("command_id") == "lamp_off" for d in tx_recs
        )
    finally:
        for r in reversed(reg):
            r.close()


@pytest.mark.parametrize("mode", ("jps", "inner_service", "controller"))
def test_w28_r4_journaled_rebind_new_session_journals_tx_no_hint_leak(mode: str) -> None:
    reg: list[TcpSimRig] = []
    writer = None
    try:
        old_sid = f"sess_r4_old_{mode}"
        new_sid = f"sess_r4_new_{mode}"
        p1, p2 = PhotometerSim(), PhotometerSim(bath_temp_c=28.0)
        p1.drop_measure_from = 1
        r1 = _mk_rig(reg, p1, photometer_protocol(), old_sid)
        r2 = _mk_rig(reg, p2, photometer_protocol(), new_sid)
        doc = load_experiment(t9_tree(measure_timeout_ms=250))
        clk = PerfCounterClock()
        tm = MainTimer(clk)
        root = Path(tempfile.mkdtemp(prefix=f"r4_{mode}_", dir="build"))
        header = build_header(
            f"run-r4-{mode}", doc, {"ph": old_sid}, {old_sid: r1.handle}, clock=clk
        )
        writer = RunJournalWriter.create(root, header=header, clock=clk)
        jps = JournaledProgramService(clk, tm, writer)
        svc = jps.service
        ctl = None
        if mode == "controller":

            def factory(c: Any, t: Any, listener: Any) -> ProgramService:
                return cast("ProgramService", jps)

            ctl = ProgramRunController(clk, tm, service_factory=factory)
            ok_start = ctl.start(doc, {"ph": old_sid}, {old_sid: r1.handle})
            assert ok_start is True
        else:
            jps.start(doc, {"ph": old_sid}, {old_sid: r1.handle})
        assert _pump_until([r1, r2], tm, svc, lambda: svc.state is RunState.HOLD, 4.0)
        old_m_before = p1.commands.count("measure")

        if mode == "jps":
            ok, _iss = jps.rebind_role("ph", new_sid, r2.handle, retry=True)
        elif mode == "inner_service":
            ok, _iss = svc.rebind_role("ph", new_sid, r2.handle, retry=True)
        else:
            assert ctl is not None
            ok = ctl.rebind_role("ph", new_sid, r2.handle, retry=True)
        assert ok is True
        fin_ok = _pump_until([r1, r2], tm, svc, lambda: _st(svc) == "finished", 6.0)
        _pump_for([r1, r2], tm, svc, 0.2)
        assert fin_ok and jps.done is not None
        assert jps.done.outcome is RunOutcome.COMPLETED
        if writer.is_alive:
            writer.close(timeout_s=3.0)

        raw_jsonl = Path(writer.layout.journal).read_text(encoding="utf-8")
        res = read_journal(writer.layout.journal)
        assert not res.issues
        tx_recs = [dict(r_.data) for r_ in res.records if r_.type == "tx"]
        new_txs = [d for d in tx_recs if d.get("session_id") == new_sid]
        old_txs = [d for d in tx_recs if d.get("session_id") == old_sid]
        new_cmds = [d.get("command_id") for d in new_txs]
        assert "measure" in new_cmds and "lamp_off" in new_cmds, new_txs
        assert all(
            d.get("status") == "answered" for d in new_txs if d.get("command_id") == "lamp_off"
        )
        assert old_txs and old_sid in raw_jsonl and new_sid in raw_jsonl
        assert "measure" in p2.commands and "lamp_off" in p2.commands
        assert p1.commands.count("measure") == old_m_before
        new_bound = svc._handles.get(new_sid)
        assert type(new_bound).__name__ == "_JournaledSessionHandle"
        assert getattr(new_bound, "_inner", None) is r2.handle
        leftovers = {k: len(v) for k, v in jps._send_hints.items() if len(v)}
        assert leftovers == {}
    finally:
        for r in reversed(reg):
            r.close()


def test_w28_r5_tcp_can_send_manual_tracks_link_state_in_hold() -> None:
    reg: list[TcpSimRig] = []
    try:
        dev = PhotometerSim()
        r = _mk_rig(reg, dev, photometer_protocol(), "s_r5_tcp")
        tree = base_tree("r5_tcp")
        tree["roles"] = [_clean_role("ph", PH_PROTOCOL_ID, 200, 500, 200)]
        tree["program"] = [{"id": "w", "kind": "wait", "duration_ms": 20000}]
        doc = load_experiment(tree)
        clk = PerfCounterClock()
        tm = MainTimer(clk)
        svc = ProgramService(clk, tm)
        svc.start(doc, {"ph": r.session.session_id}, {r.session.session_id: r.handle})
        assert _pump_until([r], tm, svc, lambda: svc.state is RunState.RUNNING, 2.0)
        svc.on_event(HoldCommand(clk.monotonic_ns()))
        assert _pump_until([r], tm, svc, lambda: svc.state is RunState.HOLD, 2.0)
        assert svc.can_send_manual("ph") is True

        dev.link_lost = True
        assert _pump_until([r], tm, svc, lambda: r.session.state.value != "open", 2.0)
        assert svc.can_send_manual("ph") is False
        m_before = dev.commands.count("measure")
        with pytest.raises(SessionStateError):
            svc.send_manual("ph", "measure", {})
        assert dev.commands.count("measure") == m_before

        dev.link_lost = False
        assert _pump_until([r], tm, svc, lambda: r.session.state.value == "open", 4.0)
        _pump_for([r], tm, svc, 0.05)
        assert _st(svc) == "hold"
        assert svc.can_send_manual("ph") is True
        svc.on_event(StopCommand(clk.monotonic_ns(), emergency=True))
        assert _pump_until([r], tm, svc, lambda: _st(svc) == "finished", 4.0)
    finally:
        for r in reversed(reg):
            r.close()


@pytest.mark.parametrize("via_controller", (False, True))
def test_w28_r3_journaled_20s_wait_link_drop_enters_hold_and_reconnects(
    via_controller: bool,
) -> None:
    reg: list[TcpSimRig] = []
    writer = None
    try:
        dev = PhotometerSim()
        dev.reply_delay_ns = 5 * NS
        r = _mk_rig(reg, dev, photometer_protocol(), f"s_r3_wait_{int(via_controller)}")
        sid = r.session.session_id
        tree = base_tree(f"r3_wait_{int(via_controller)}")
        tree["roles"] = [_clean_role("ph", PH_PROTOCOL_ID, 200, 1000, 300)]
        tree["program"] = [
            {
                "id": "first",
                "kind": "send",
                "send": {"role": "ph", "command": "start", "timeout_ms": 200},
            },
            {"id": "longwait", "kind": "wait", "duration_ms": 20000},
        ]
        doc = load_experiment(tree)
        clk = PerfCounterClock()
        tm = MainTimer(clk)
        root = Path(tempfile.mkdtemp(prefix=f"r3wait_{int(via_controller)}_", dir="build"))
        header = build_header(
            f"run-r3-wait-{int(via_controller)}",
            doc,
            {"ph": sid},
            {sid: r.handle},
            clock=clk,
        )
        writer = RunJournalWriter.create(root, header=header, clock=clk)
        jps = JournaledProgramService(clk, tm, writer)
        svc = jps.service
        ctl: ProgramRunController | None = None
        if via_controller:

            def factory(c: Any, t: Any, listener: Any) -> ProgramService:
                return cast("ProgramService", jps)

            ctl = ProgramRunController(clk, tm, service_factory=factory)
            assert ctl.start(doc, {"ph": sid}, {sid: r.handle}) is True
        else:
            jps.start(doc, {"ph": sid}, {sid: r.handle})
        assert _pump_until(
            [r],
            tm,
            svc,
            lambda: svc.state is RunState.RUNNING and dev.commands.count("start") >= 1,
            3.0,
        )
        _pump_for([r], tm, svc, 0.05)
        dev.link_lost = True
        assert _pump_until([r], tm, svc, lambda: svc.state is RunState.HOLD, 3.0)
        assert sid in set(svc.runner.disconnected_sessions) if svc.runner else False
        dev.link_lost = False
        if ctl is not None:
            rec_ok = ctl.reconnect_role("ph")
        else:
            rec_ok = jps.reconnect_session_for_role("ph")
        assert rec_ok is True
        assert _pump_until([r], tm, svc, lambda: r.session.state.value == "open", 4.0)
        assert _st(svc) == "hold"
        if ctl is not None:
            assert ctl.stop(emergency=True)
        else:
            jps.on_event(StopCommand(clk.monotonic_ns(), emergency=True))
        assert _pump_until([r], tm, svc, lambda: _st(svc) == "finished", 5.0)
        _pump_for([r], tm, svc, 0.1)
        if writer.is_alive:
            writer.close(timeout_s=3.0)
        res = read_journal(writer.layout.journal)
        assert not res.issues
    finally:
        for r in reversed(reg):
            r.close()
