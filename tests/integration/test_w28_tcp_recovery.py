"""W28 real TCP simulator integration: T3, T9 journal, P10/D16 reconnect, D5 FIFO, E25 stop.

All runs use real ``ChannelSession`` + ``ChannelWorker`` threads over loopback TCP
sockets against ``simulator_net.tcp_server`` model devices. Clock is real
``PerfCounterClock`` (wall monotonic ns) and ``MainTimer`` runs on the test thread.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from protobench.application.programs import PerfCounterClock, ProgramService
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import read_journal
from protobench.application.transport.session import SessionStateError
from protobench.domain.model.experiment_preflight import check_compatibility
from protobench.domain.program.runner import (
    HoldChoice,
    HoldCommand,
    HoldDecisionEvent,
    Log,
    PauseCommand,
    Record,
    ResumeCommand,
    RunOutcome,
    SendAt,
    StopCommand,
    TimerEvent,
)
from protobench.domain.transport import ErrorKey, TxStatus
from protobench.domain.validation import Level

from integration.w28_fixtures import (
    BAD_PROTOCOL_ID,
    NS,
    PH_PROTOCOL_ID,
    MainTimer,
    PhotometerSim,
    TcpSimRig,
    ThermostatSim,
    base_tree,
    emergency_tree,
    load_experiment,
    model_absorbance,
    photometer_protocol,
    t3_tree,
    t9_tree,
    thermostat_protocol,
)


@pytest.fixture
def rigs() -> Iterator[Callable[..., TcpSimRig]]:
    created: list[TcpSimRig] = []

    def make(
        device: Any,
        proto: Any,
        session_id: str,
        *,
        owner: str = "w28-tcp",
    ) -> TcpSimRig:
        r = TcpSimRig(device, proto, session_id, owner=owner)
        created.append(r)
        r.open()
        return r

    yield make
    for r in reversed(created):
        r.close()


def _pump_until(
    rigs: list[TcpSimRig],
    timer: MainTimer,
    service: ProgramService,
    predicate: Callable[[], bool],
    timeout_s: float = 8.0,
) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        for r in rigs:
            r.pump()
        timer.run_due()
        service.pump()
        if predicate():
            return True
        time.sleep(0.002)
    for r in rigs:
        r.pump()
    timer.run_due()
    service.pump()
    return predicate()


def _pump_for(
    rigs: list[TcpSimRig], timer: MainTimer, service: ProgramService, seconds: float
) -> None:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        for r in rigs:
            r.pump()
        timer.run_due()
        service.pump()
        time.sleep(0.002)


def _manual_is(session: Any, expected: bool) -> bool:
    return bool(session.manual_allowed) is expected


def test_w28_es_t3_tcp_parallel_join_fails_monitor_in_hold_reconnect_retry_row(rigs: Any) -> None:
    th_dev, ph_dev = ThermostatSim(), PhotometerSim(bath_temp_c=30.0)
    th_tcp = rigs(th_dev, thermostat_protocol(), "sess_th")
    ph_tcp = rigs(ph_dev, photometer_protocol(), "sess_ph")
    ph_dev.drop_measure_from = 1

    records: list[Record] = []
    clock = PerfCounterClock()
    timer = MainTimer(clock)
    svc = ProgramService(
        clock,
        timer,
        listener=lambda a: records.append(a) if isinstance(a, Record) else None,
    )
    doc = load_experiment(t3_tree(parallel_timeout_ms=1500, measure_timeout_ms=400))
    svc.start(
        doc,
        {"th": "sess_th", "ph": "sess_ph"},
        {"sess_th": th_tcp.handle, "sess_ph": ph_tcp.handle},
    )

    assert _pump_until([th_tcp, ph_tcp], timer, svc, lambda: svc.state.value == "hold", 5.0)
    runner = svc.runner
    assert runner is not None
    hold_entry = next(e for e in runner.journal if e.kind == "state" and e.detail == "hold")
    assert hold_entry.run_ns <= 1500 * NS, "parallel join failed within its step timeout"

    rc0 = th_dev.read_count
    _pump_for([th_tcp, ph_tcp], timer, svc, 0.35)
    assert th_dev.read_count - rc0 >= 3, "thermostat monitor keeps polling during Hold"
    assert svc.state.value == "hold"

    ph_dev.drop_measure_from = None
    svc.on_event(HoldDecisionEvent(HoldChoice.RETRY, clock.monotonic_ns()))
    assert _pump_until([th_tcp, ph_tcp], timer, svc, lambda: svc.state.value == "finished", 8.0)
    assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
    assert svc.done.verdicts["th"] is svc.done.verdicts["ph"]
    assert svc.done.verdicts["th"].value == "done"
    assert records, "record step produced row after retry"
    row_a = records[-1].values["a_series"]
    assert isinstance(row_a, (int, float)) and not isinstance(row_a, bool)
    assert abs(float(row_a) - model_absorbance(30.0)) <= 0.001
    assert ph_dev.lamp_on is False and th_dev.lamp_on is False


class _StubProtoHandle:
    def __init__(self, session_id: str, proto: Any) -> None:
        self.session_id = session_id
        self._proto = proto
        self.release_calls = 0
        self.sent_calls = 0

    def protocol(self) -> object:
        return self._proto

    def send(self, *args: Any, **kwargs: Any) -> Any:
        self.sent_calls += 1
        raise AssertionError("refused session must never receive program commands")

    def release(self) -> None:
        self.release_calls += 1


def test_w28_es_t9_rebind_hold_compatibility_retry_new_session_and_both_in_journal(
    rigs: Any, tmp_path: Path
) -> None:
    p1, p2 = PhotometerSim(), PhotometerSim(bath_temp_c=28.0)
    r1 = rigs(p1, photometer_protocol(), "sess_ph_old", owner="t9-old")
    r2 = rigs(p2, photometer_protocol(), "sess_ph_new", owner="t9-new")
    p1.drop_measure_from = 1

    doc = load_experiment(t9_tree(measure_timeout_ms=500))
    clock = PerfCounterClock()
    timer = MainTimer(clock)
    header = build_header(
        "run-w28-t9",
        doc,
        {"ph": "sess_ph_old"},
        {"sess_ph_old": r1.handle},
        clock=clock,
    )
    writer = RunJournalWriter.create(tmp_path, header=header, clock=clock)
    jps = JournaledProgramService(clock, timer, writer)
    svc = jps.service
    try:
        jps.start(
            doc,
            {"ph": "sess_ph_old"},
            {"sess_ph_old": r1.handle, "sess_ph_new": r2.handle},
        )
        assert _pump_until([r1, r2], timer, svc, lambda: jps.state.value == "hold", 5.0)

        compat_ok = check_compatibility(doc, {"ph": photometer_protocol()})
        assert [i for i in compat_ok if i.level is Level.ERROR] == []

        old_wire_measures = p1.commands.count("measure")
        assert old_wire_measures >= 1

        bad_proto = photometer_protocol(BAD_PROTOCOL_ID, compatible=False)
        bad_compat_errors = [
            i for i in check_compatibility(doc, {"ph": bad_proto}) if i.level is Level.ERROR
        ]
        assert bad_compat_errors
        bad_handle = _StubProtoHandle("sess_bad", bad_proto)
        ok_bad, issues_bad = svc.rebind_role("ph", "sess_bad", bad_handle, retry=True)
        assert not ok_bad and issues_bad and jps.state.value == "hold"
        assert bad_handle.sent_calls == 0 and bad_handle.release_calls == 0
        runner = svc.runner
        assert runner is not None and runner.bindings["ph"] == "sess_ph_old"
        assert any(e.kind == "rebind_refused" for e in runner.journal)

        ok_good, _ = svc.rebind_role("ph", "sess_ph_new", r2.handle, retry=True)
        assert ok_good and svc.runner is not None
        assert svc.runner.bindings["ph"] == "sess_ph_new"
        assert _pump_until([r1, r2], timer, svc, lambda: jps.state.value == "finished", 8.0)
        assert jps.done is not None and jps.done.outcome is RunOutcome.COMPLETED
        assert p1.commands.count("measure") == old_wire_measures, (
            "old session got no retried command"
        )
        assert p1.commands.count("lamp_off") == 0, "cleanup ran on new binding, not old session"
        assert p2.commands.count("measure") >= 1 and p2.commands.count("lamp_off") == 1
        assert p2.lamp_on is False
        assert _manual_is(r1.session, True)
    finally:
        jps.on_event(TimerEvent(clock.monotonic_ns()))
        if writer.is_alive:
            writer.close(timeout_s=3.0)

    res = read_journal(writer.layout.journal)
    assert res.header is not None and not res.issues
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
    assert log_hits and event_hits, "public journal log/event records name both bindings"


def test_w28_d16_real_inflight_and_queued_tx_disconnected_not_cancelled_no_resend(
    rigs: Any,
) -> None:
    d16_dev = PhotometerSim()
    d16_dev.reply_delay_ns = 300 * NS
    d16 = rigs(d16_dev, photometer_protocol(), "sess_d16")
    proto = photometer_protocol()
    lease = d16.session.acquire("d16-probe")
    lease.set_manual_gate(True)
    tx_active = d16.session.send_command(lease, proto, "measure", {}, timeout_ms=1000, retries=0)
    tx_queued = d16.session.send_command(lease, proto, "start", {}, timeout_ms=1000, retries=0)
    deadline = time.perf_counter() + 2.0
    while time.perf_counter() < deadline and tx_active.status is not TxStatus.SENT:
        d16.pump()
        time.sleep(0.002)
    st_a0 = tx_active.status
    st_q0 = tx_queued.status
    assert st_a0 is TxStatus.SENT and st_q0 is TxStatus.QUEUED
    d16_dev.link_lost = True
    deadline = time.perf_counter() + 3.0
    while time.perf_counter() < deadline:
        st_a = tx_active.status
        st_q = tx_queued.status
        if st_a.terminal and st_q.terminal:
            break
        d16.pump()
        time.sleep(0.002)
    d16.pump()
    for tx in (tx_active, tx_queued):
        st_t = tx.status
        assert st_t is TxStatus.ERROR
        assert st_t.value != "cancelled"
        assert getattr(tx.error, "value", tx.error) == "disconnected"
        assert tx.error == ErrorKey.DISCONNECTED
    wire_before = len(d16_dev.commands)
    d16_dev.link_lost = False
    if d16.session.state.value in ("closed", "failed"):
        d16.session.open()
    deadline = time.perf_counter() + 3.0
    while time.perf_counter() < deadline and d16.session.state.value != "open":
        d16.pump()
        time.sleep(0.005)
    d16.pump()
    time.sleep(0.15)
    d16.pump()
    assert len(d16_dev.commands) == wire_before, "no transaction replayed after reconnect"
    lease.release()


def test_w28_p10_bound_session_autoreconnect_run_only_and_default_off_elsewhere(rigs: Any) -> None:
    unb = rigs(PhotometerSim(), photometer_protocol(), "sess_unbound")
    unb.device.link_lost = True
    deadline = time.perf_counter() + 3.0
    while time.perf_counter() < deadline and unb.session.state.value not in ("failed", "closed"):
        unb.pump()
        time.sleep(0.005)
    assert unb.session.state.value in ("failed", "closed")
    time.sleep(0.15)
    unb.pump()
    assert unb.session.state.value in ("failed", "closed")
    assert _manual_is(unb.session, True)
    unb.device.link_lost = False

    ph_b = rigs(PhotometerSim(), photometer_protocol(), "sess_bound")
    loop_tree = t3_tree(2000, 500)
    loop_tree["monitors"] = []
    loop_tree["roles"] = [r for r in loop_tree["roles"] if r["id"] == "ph"]
    loop_tree["fault_policy"]["reconnect_wait_ms"] = 3000
    loop_tree["program"] = [
        {
            "id": "lp",
            "kind": "loop",
            "count": 100,
            "period_ms": 120,
            "on_overrun": "skip",
            "steps": [
                {
                    "id": "lp_m",
                    "kind": "send",
                    "send": {"role": "ph", "command": "measure", "timeout_ms": 400},
                }
            ],
        }
    ]
    loop_tree["series"] = []
    doc_loop = load_experiment(loop_tree)
    clock_b = PerfCounterClock()
    timer_b = MainTimer(clock_b)
    svc = ProgramService(clock_b, timer_b)
    svc.start(doc_loop, {"ph": "sess_bound"}, {"sess_bound": ph_b.handle})
    assert _pump_until([ph_b], timer_b, svc, lambda: ph_b.device.measure_count >= 2, 4.0)
    assert _manual_is(ph_b.session, False)
    assert ph_b.session.session_id == "sess_bound"

    ph_b.device.link_lost = True
    assert _pump_until([ph_b], timer_b, svc, lambda: svc.state.value == "hold", 3.0)
    ph_b.device.link_lost = False
    assert _pump_until(
        [ph_b], timer_b, svc, lambda: ph_b.session.state.value == "open", timeout_s=3.0
    ), "bound session auto-reconnected without manual call"
    assert svc.state.value == "hold" and ph_b.session.session_id == "sess_bound"
    assert _manual_is(ph_b.session, False), "lease survived reconnecting (D16)"

    m_after_open = ph_b.device.commands.count("measure")
    _pump_for([ph_b], timer_b, svc, 0.4)
    assert ph_b.device.commands.count("measure") == m_after_open, "no auto re-send after reconnect"

    svc.on_event(HoldDecisionEvent(HoldChoice.RETRY, clock_b.monotonic_ns()))
    assert _pump_until(
        [ph_b], timer_b, svc, lambda: ph_b.device.commands.count("measure") > m_after_open + 1, 3.0
    )
    svc.on_event(StopCommand(clock_b.monotonic_ns(), emergency=True))
    assert _pump_until([ph_b], timer_b, svc, lambda: svc.state.value == "finished", 5.0)
    assert _manual_is(ph_b.session, True) and ph_b.device.lamp_on is False

    ph_b.device.link_lost = True
    deadline = time.perf_counter() + 3.0
    while time.perf_counter() < deadline and ph_b.session.state.value not in ("failed", "closed"):
        ph_b.pump()
        time.sleep(0.005)
    time.sleep(0.2)
    ph_b.pump()
    assert ph_b.session.state.value in ("failed", "closed"), "profile default restored"
    ph_b.device.link_lost = False


def test_w28_d5_manual_sends_tcp_fifo_shared_with_monitors_one_outstanding(rigs: Any) -> None:
    dev = PhotometerSim()
    tcp = rigs(dev, photometer_protocol(), "sess_ph_manual")
    tree = base_tree("manual_d5")
    tree["roles"] = [
        {
            "id": "ph",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": 300,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 1000,
                "steps": [
                    {
                        "id": "coff",
                        "kind": "send",
                        "send": {"role": "ph", "command": "lamp_off", "timeout_ms": 300},
                    }
                ],
            },
        }
    ]
    tree["monitors"] = [
        {
            "id": "m_mon",
            "send": {"role": "ph", "command": "measure", "timeout_ms": 200},
            "period_ms": 40,
            "during_pause": True,
            "max_misses": 10,
        }
    ]
    tree["program"] = [
        {
            "id": "lp",
            "kind": "loop",
            "count": 100,
            "period_ms": 150,
            "on_overrun": "skip",
            "steps": [
                {
                    "id": "s1",
                    "kind": "send",
                    "send": {"role": "ph", "command": "start", "timeout_ms": 200},
                }
            ],
        }
    ]
    doc = load_experiment(tree)
    clock = PerfCounterClock()
    timer = MainTimer(clock)
    logs: list[Log] = []
    svc = ProgramService(
        clock, timer, listener=lambda a: logs.append(a) if isinstance(a, Log) else None
    )
    svc.start(doc, {"ph": "sess_ph_manual"}, {"sess_ph_manual": tcp.handle})

    _pump_for([tcp], timer, svc, 0.2)
    with pytest.raises(SessionStateError):
        svc.send_manual("ph", "lamp_off")
    assert not svc.can_send_manual("ph")

    svc.on_event(PauseCommand(clock.monotonic_ns()))
    assert svc.state.value == "paused"
    paused_txs = [svc.send_manual("ph", "lamp_off") for _ in range(4)]
    _pump_for([tcp], timer, svc, 0.25)
    for t in paused_txs:
        st_m = t.status
        assert st_m is TxStatus.ANSWERED
    assert dev.lamp_on is False and dev.max_outstanding <= 1

    svc.on_event(ResumeCommand(clock.monotonic_ns()))
    _pump_for([tcp], timer, svc, 0.08)
    svc.on_event(HoldCommand(clock.monotonic_ns()))
    assert svc.state.value == "hold"
    assert svc.can_send_manual("ph")
    hold_tx = svc.send_manual("ph", "lamp_off")
    _pump_for([tcp], timer, svc, 0.15)
    st_ht = hold_tx.status
    assert st_ht is TxStatus.ANSWERED and dev.max_outstanding <= 1
    manual_logs = [
        a for a in logs if a.issue is not None and a.issue.code == "program.hold.manual_send"
    ]
    assert len(manual_logs) == 5

    svc.on_event(StopCommand(clock.monotonic_ns(), emergency=True))
    assert _pump_until([tcp], timer, svc, lambda: svc.state.value == "finished", 5.0)
    assert _manual_is(tcp.session, True) and dev.max_outstanding <= 1


def test_w28_emergency_stop_real_tcp_wire_trace_parallel_and_hold(rigs: Any) -> None:
    th_dev, ph_dev = ThermostatSim(), PhotometerSim()
    th_dev.reply_delay_ns = 300 * NS
    ph_dev.reply_delay_ns = 300 * NS
    th_tcp = rigs(th_dev, thermostat_protocol(), "s_th_em")
    ph_tcp = rigs(ph_dev, photometer_protocol(), "s_ph_em")
    sent: list[SendAt] = []
    clock = PerfCounterClock()
    timer = MainTimer(clock)
    svc = ProgramService(
        clock, timer, listener=lambda a: sent.append(a) if isinstance(a, SendAt) else None
    )
    em_tree = emergency_tree()
    for branch in em_tree["program"][0]["branches"]:
        branch["steps"][0]["send"]["timeout_ms"] = 150
    doc = load_experiment(em_tree)
    svc.start(
        doc,
        {"th": "s_th_em", "ph": "s_ph_em"},
        {"s_th_em": th_tcp.handle, "s_ph_em": ph_tcp.handle},
    )
    assert _pump_until(
        [th_tcp, ph_tcp],
        timer,
        svc,
        lambda: len(th_dev.commands) >= 1 and len(ph_dev.commands) >= 1,
        3.0,
    )
    t_stop = time.perf_counter_ns()
    svc.on_event(StopCommand(clock.monotonic_ns(), emergency=True))
    idx_after_stop = len(sent)
    assert _pump_until([th_tcp, ph_tcp], timer, svc, lambda: svc.state.value == "finished", 6.0)
    for dev in (th_dev, ph_dev):
        after = [c for c, w in zip(dev.commands, dev.wire_wall_ns, strict=True) if w >= t_stop]
        assert after and all(c == "lamp_off" for c in after), (after, dev.commands)
        assert after[0] == "lamp_off"
        assert (dev.wire_wall_ns[-1] - t_stop) / NS < 500.0
        assert dev.lamp_on is False
    assert all(a.is_cleanup for a in sent[idx_after_stop:]), [
        a.command_id for a in sent[idx_after_stop:]
    ]
    assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED

    th2_dev, ph2_dev = ThermostatSim(), PhotometerSim()
    th2 = rigs(th2_dev, thermostat_protocol(), "s_th_em2")
    ph2 = rigs(ph2_dev, photometer_protocol(), "s_ph_em2")
    ph2_dev.drop_measure_from = 1
    th2_doc_tree = emergency_tree()
    th2_doc_tree["program"] = [
        {
            "id": "s_ph_only",
            "kind": "send",
            "send": {"role": "ph", "command": "measure", "timeout_ms": 250},
        }
    ]
    doc2 = load_experiment(th2_doc_tree)
    clock2 = PerfCounterClock()
    timer2 = MainTimer(clock2)
    svc2 = ProgramService(clock2, timer2)
    svc2.start(
        doc2,
        {"th": "s_th_em2", "ph": "s_ph_em2"},
        {"s_th_em2": th2.handle, "s_ph_em2": ph2.handle},
    )
    assert _pump_until([th2, ph2], timer2, svc2, lambda: svc2.state.value == "hold", 4.0)
    t_stop2 = time.perf_counter_ns()
    svc2.on_event(StopCommand(clock2.monotonic_ns(), emergency=True))
    assert _pump_until([th2, ph2], timer2, svc2, lambda: svc2.state.value == "finished", 6.0)
    for dev in (th2_dev, ph2_dev):
        after = [c for c, w in zip(dev.commands, dev.wire_wall_ns, strict=True) if w >= t_stop2]
        assert after and all(c == "lamp_off" for c in after)
    assert th2_dev.lamp_on is False and ph2_dev.lamp_on is False
    assert svc2.done is not None and svc2.done.verdicts["th"] is svc2.done.verdicts["ph"]
