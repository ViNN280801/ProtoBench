"""Unit regressions for W28 R2/R5 and journaled handle wrapper attribute delegation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.programs import (
    ChannelSessionHandle,
    PerfCounterClock,
    ProgramService,
)
from protobench.application.run_journal import (
    _JournaledSessionHandle,
    _JournaledTransactionHandle,
    _SendHint,
)
from protobench.application.transport.session import ChannelSession
from protobench.domain.expr import Value
from protobench.domain.model.protocol import Overrides
from protobench.domain.program.runner import HoldCommand, RunState
from protobench.domain.transport import TxStatus

from integration.w28_fixtures import (
    MainTimer,
    PH_PROTOCOL_ID,
    PhotometerSim,
    VirtualRig,
    base_tree,
    load_experiment,
    photometer_protocol,
)

pytestmark = pytest.mark.unit


def _two_role_doc() -> Any:
    tree = base_tree("w28_r2_unit")
    tree["roles"] = [
        {
            "id": "r1",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": 200,
        },
        {
            "id": "r2",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": 200,
        },
    ]
    tree["program"] = [
        {
            "id": "s1",
            "kind": "send",
            "send": {"role": "r1", "command": "measure", "timeout_ms": 200},
        }
    ]
    return load_experiment(tree)


def test_r2_busy_session_start_refused_cleanly_with_lease_rollback() -> None:
    clock = PerfCounterClock()
    timer = MainTimer(clock)
    proto = photometer_protocol()

    def factory(_delivery: Any) -> Any:
        raise AssertionError("worker must not be opened")

    s1 = ChannelSession("s_r2_a", factory, clock)
    s2 = ChannelSession("s_r2_b", factory, clock)
    h1 = ChannelSessionHandle(s1, "w28-run", proto)
    h2 = ChannelSessionHandle(s2, "w28-run", proto)
    ext = s2.acquire("external-terminal")
    try:
        doc = _two_role_doc()
        svc = ProgramService(clock, timer)
        svc.start(doc, {"r1": "s_r2_a", "r2": "s_r2_b"}, {"s_r2_a": h1, "s_r2_b": h2})
        assert svc.runner is None
        assert svc.state is RunState.IDLE
        assert [i.code for i in svc.preflight_issues] == ["channel.error.session_busy"]
        assert not ext.released and s2._active_lease is ext
        assert s1._active_lease is None and not s1._experiment_running
        probe1 = s1.acquire("probe")
        probe1.release()

        ctl = ProgramRunController(clock, timer)
        ok = ctl.start(doc, {"r1": "s_r2_a", "r2": "s_r2_b"}, {"s_r2_a": h1, "s_r2_b": h2})
        assert ok is False
        assert ctl.state is RunState.IDLE
        assert [i.code for i in ctl.preflight_issues] == ["channel.error.session_busy"]
        assert not ext.released and s2._active_lease is ext
        assert s1._active_lease is None
        ext.release()
        h1.release()
        h2.release()
    finally:
        if not ext.released:
            ext.release()
        h1.release()
        h2.release()


def test_r5_can_send_manual_false_while_link_down_and_true_when_open_in_hold() -> None:
    rig = VirtualRig()
    dev = PhotometerSim()
    h = rig.add_handle("s_r5_v", photometer_protocol(), dev)
    tree = base_tree("w28_r5_unit")
    tree["roles"] = [
        {
            "id": "ph",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": 200,
        }
    ]
    tree["program"] = [{"id": "w", "kind": "wait", "duration_ms": 20000}]
    doc = load_experiment(tree)
    svc = ProgramService(rig.clock, rig.timer)
    svc.start(doc, {"ph": "s_r5_v"}, {"s_r5_v": h})
    try:
        rig.advance_ms(5)
        svc.on_event(HoldCommand(rig.clock.monotonic_ns()))
        rig.pump_until(lambda: svc.state is RunState.HOLD, timeout_ms=500)
        assert svc.state is RunState.HOLD
        assert svc.can_send_manual("ph") is True
        for bad_state in ("reconnecting", "failed", "closed"):
            h.set_link_state(bad_state)
            rig.advance_ms(1)
            assert svc.can_send_manual("ph") is False
        h.set_link_state("open")
        rig.advance_ms(1)
        assert svc.state is RunState.HOLD
        assert svc.can_send_manual("ph") is True
    finally:
        svc.close()
        for _ in range(20):
            rig.advance_ms(50)
            svc.pump()


class _InnerSessionStub:
    def __init__(self) -> None:
        self.session_id = "s_stub"
        self.called: list[str] = []

    def protocol(self) -> object:
        return photometer_protocol()

    def release(self) -> None:
        self.called.append("release")

    def send(
        self,
        command_id: str,
        params: Mapping[str, Value],
        *,
        at_ns: int | None = None,
        timeout_ms: int | None = None,
        expect_response: bool = True,
        override: Overrides | None = None,
        snapshot: object | None = None,
    ) -> Any:
        return None

    def reconnect(self) -> bool:
        self.called.append("reconnect")
        return True

    def subscribe_state(self, cb: Any) -> Any:
        self.called.append("subscribe_state")
        return lambda: None

    def subscribe_frames(self, cb: Any) -> Any:
        self.called.append("subscribe_frames")
        return lambda: None

    def begin_run(self) -> None:
        self.called.append("begin_run")


class _InnerTxStub:
    def __init__(self) -> None:
        self.tx_id = 7
        self.status = TxStatus.ERROR
        self.values: Mapping[str, Value] = {}
        self.error = "disconnected"
        self.sent_at_ns = 11
        self.received_at_ns = 22

    def on_done(self, cb: Any) -> None:
        return None

    def cancel(self) -> None:
        return None


def _pop_hint(sid: str, cid: str, at_ns: int | None) -> _SendHint:
    return _SendHint("", "", cid, at_ns)


def _on_tx_done(tx: _JournaledTransactionHandle, hint: _SendHint, t_tx_ns: int, u: int) -> None:
    return None


def test_journaled_wrappers_delegate_duck_typed_capabilities() -> None:
    inner_s = _InnerSessionStub()
    ws = _JournaledSessionHandle(
        inner_s,
        clock=PerfCounterClock(),
        pop_hint=_pop_hint,
        on_complete=_on_tx_done,
    )
    assert ws.reconnect() is True
    assert ws.begin_run() is None
    assert callable(ws.subscribe_state)
    assert callable(ws.subscribe_frames)
    assert "reconnect" in inner_s.called and "begin_run" in inner_s.called

    inner_t = _InnerTxStub()
    wt = _JournaledTransactionHandle(
        inner_t,
        session_id="s_stub",
        command_id="measure",
        hint=_SendHint("", "", "measure", None),
        t_tx_ns=1,
        on_complete=_on_tx_done,
    )
    assert wt.error == "disconnected"
    assert wt.sent_at_ns == 11
    assert wt.received_at_ns == 22
    assert wt.tx_id == 7 and wt.status is TxStatus.ERROR
