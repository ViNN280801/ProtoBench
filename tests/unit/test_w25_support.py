"""Shared fake clock, timer, transactions, handles and document builders for W25 tests."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from protobench.application.ports import TimerHandle, TransactionHandle
from protobench.domain.model.experiment import CleanupBlock
from protobench.domain.expr import Value
from protobench.domain.model.experiment import (
    ExperimentDocument,
    IfStep,
    LoopStep,
    FaultPolicy,
    Role,
    Step,
    Variable,
)
from protobench.domain.model.protocol import Overrides
from protobench.domain.transport import TxStatus


class FakeClock:
    def __init__(self, now_ns: int = 0) -> None:
        self.now_ns = now_ns

    def monotonic_ns(self) -> int:
        return self.now_ns


class FakeTimerHandle:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeTimer:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.entries: list[tuple[int, int, Callable[[], None], FakeTimerHandle]] = []
        self.calls_on_thread: list[int] = []
        self._seq = 0

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        import threading

        self.calls_on_thread.append(threading.get_ident())
        handle = FakeTimerHandle()
        self.entries.append((t_ns, self._seq, cb, handle))
        self._seq += 1
        return handle

    def pending_ns(self) -> list[int]:
        return sorted(t for t, _s, _cb, h in self.entries if not h.cancelled)

    def advance_to(self, t_ns: int, max_calls: int = 10_000) -> None:
        if t_ns < self.clock.now_ns:
            raise AssertionError("fake timer clock cannot move backwards")
        self.clock.now_ns = t_ns
        calls = 0
        while True:
            due = [e for e in self.entries if not e[3].cancelled and e[0] <= t_ns]
            if not due:
                return
            entry = min(due, key=lambda e: (e[0], e[1]))
            self.entries.remove(entry)
            entry[3].cancelled = True
            entry[2]()
            calls += 1
            if calls > max_calls:
                raise AssertionError("timer loop did not quiesce")


@dataclass
class SentCall:
    command_id: str
    params: dict[str, Value]
    at_ns: int | None
    timeout_ms: int | None
    expect_response: bool
    override: Overrides | None
    snapshot: object | None
    tx: FakeTx


class FakeTx:
    def __init__(self, tx_id: int, finish_on_cancel: bool = False) -> None:
        self.tx_id = tx_id
        self.status = TxStatus.QUEUED
        self.values: Mapping[str, Value] = {}
        self._callbacks: list[Callable[[TransactionHandle], None]] = []
        self._done = False
        self.cancel_calls = 0
        self.finish_on_cancel = finish_on_cancel

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        if self._done:
            cb(self)
        else:
            self._callbacks.append(cb)

    def cancel(self) -> None:
        self.cancel_calls += 1
        if self.finish_on_cancel and not self._done:
            self.finish(TxStatus.CANCELLED)

    def finish(self, status: TxStatus, values: Mapping[str, Value] | None = None) -> None:
        if self._done:
            return
        self.status = status
        self.values = dict(values or {})
        self._done = True
        callbacks, self._callbacks = self._callbacks, []
        for cb in callbacks:
            cb(self)


@dataclass
class FakeSnapshot:
    version: int = 1
    digest: str = "digest-a"
    default_timeout_ms: int | None = 500
    tag: str = "proto-a"


@dataclass
class FakeHandle:
    session_id: str
    snap: FakeSnapshot = field(default_factory=FakeSnapshot)
    auto_status: TxStatus | None = None
    auto_values: Mapping[str, Value] = field(default_factory=dict)
    fail_send: bool = False
    finish_on_cancel: bool = False
    current_snap: object | None = None
    sent: list[SentCall] = field(default_factory=list)
    txs: list[FakeTx] = field(default_factory=list)
    release_calls: int = 0

    def __post_init__(self) -> None:
        if self.current_snap is None:
            self.current_snap = self.snap

    def protocol(self) -> object:
        return self.current_snap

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
    ) -> FakeTx:
        if self.fail_send:
            raise RuntimeError("simulated send failure")
        tx = FakeTx(len(self.txs) + 1, finish_on_cancel=self.finish_on_cancel)
        call = SentCall(
            command_id=command_id,
            params=dict(params),
            at_ns=at_ns,
            timeout_ms=timeout_ms,
            expect_response=expect_response,
            override=override,
            snapshot=snapshot,
            tx=tx,
        )
        self.sent.append(call)
        self.txs.append(tx)
        if self.auto_status is not None:
            tx.finish(self.auto_status, self.auto_values or {"ok": 1})
        return tx

    def release(self) -> None:
        self.release_calls += 1

    def pending_txs(self) -> list[FakeTx]:
        return [t for t in self.txs if t.status in (TxStatus.QUEUED, TxStatus.SENT)]


def make_doc(
    steps: tuple[Step, ...],
    *,
    role_ids: tuple[str, ...] = ("r1",),
    variables: tuple[Variable, ...] = (),
    cleanups: Mapping[str, CleanupBlock] | None = None,
    fault_policy: FaultPolicy | None = None,
) -> ExperimentDocument:
    assert isinstance(steps, tuple), "steps must be a tuple"
    roles: list[Role] = []
    for rid in role_ids:
        block = cleanups.get(rid) if cleanups else None
        roles.append(Role(id=rid, response_timeout_ms=500, cleanup=block))
    program = _unique_step_ids(steps, set())
    return ExperimentDocument(
        id="exp-1",
        name="Test experiment",
        app_version="0.1.0.0",
        roles=tuple(roles),
        variables=variables,
        program=program,
        fault_policy=fault_policy or FaultPolicy(),
    )


def _unique_step_ids(steps: tuple[Step, ...], used: set[str]) -> tuple[Step, ...]:
    out: list[Step] = []
    for st in steps:
        sid = st.id or f"auto{len(used)}"
        while sid in used:
            sid = f"{sid}_{len(used)}"
        used.add(sid)
        changes: dict[str, Any] = {}
        if st.id != sid:
            changes["id"] = sid
        if isinstance(st, LoopStep):
            changes["steps"] = _unique_step_ids(st.steps, used)
        elif isinstance(st, IfStep):
            changes["then_steps"] = _unique_step_ids(st.then_steps, used)
            changes["else_steps"] = _unique_step_ids(st.else_steps, used)
        out.append(replace(st, **changes) if changes else st)
    return tuple(out)


def bindings_for(*role_ids: str) -> dict[str, str]:
    ids = role_ids or ("r1",)
    return {rid: f"s-{rid}" for rid in ids}
