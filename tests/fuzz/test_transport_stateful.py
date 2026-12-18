"""Stateful open/close/reconnect model of a channel session and its worker lifetime."""

from __future__ import annotations

import pytest
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession, SessionStateError
from protobench.domain.transport import (
    ChannelState,
    ControlOp,
    ErrorKey,
    SendRequest,
    SessionClosed,
    StateChanged,
    TransactionDone,
    TxStatus,
)


class ModelClock:
    def __init__(self) -> None:
        self.now = 0

    def monotonic_ns(self) -> int:
        return self.now


class ModelWorker:
    def __init__(self) -> None:
        self.delivery: SessionDelivery | None = None
        self.alive = False
        self.reconnects = 0
        self.reconnect_flags: list[bool] = []
        self.requests: list[SendRequest] = []

    def start(self) -> None:
        self.alive = True

    def submit(self, request: SendRequest) -> None:
        self.requests.append(request)

    def cancel(self, tx_id: int) -> None:
        assert self.delivery is not None
        self.delivery.put(TransactionDone(tx_id, TxStatus.CANCELLED, error=ErrorKey.CANCELLED))

    def control(self, op: ControlOp) -> None:
        del op

    def reconnect(self) -> None:
        self.reconnects += 1

    def set_reconnect_enabled(self, enabled: bool) -> None:
        self.reconnect_flags.append(enabled)

    def close(self) -> None:
        return

    def is_alive(self) -> bool:
        return self.alive


class ChannelMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.worker = ModelWorker()
        self.clock = ModelClock()
        self.session = ChannelSession("fuzz", self.attach, self.clock)
        self.model = ChannelState.CLOSED
        self.transactions: list[int] = []
        self.created: list[int] = []
        self.finished: list[int] = []
        self.experiment = False
        self.lease = self.session.acquire("fuzz")

    def attach(self, delivery: SessionDelivery) -> ModelWorker:
        self.worker.delivery = delivery
        return self.worker

    def emit(self, state: ChannelState) -> None:
        assert self.worker.delivery is not None
        self.worker.delivery.put(StateChanged(state))
        self.session.drain_control()
        self.model = state

    @precondition(
        lambda self: (
            self.model in (ChannelState.CLOSED, ChannelState.FAILED)
            or (self.model is ChannelState.STUCK and not self.worker.alive)
        )
    )
    @rule()
    def open(self) -> None:
        self.session.open()
        self.model = ChannelState.OPENING
        assert self.worker.reconnect_flags[-1] is self.experiment

    @precondition(lambda self: self.model in (ChannelState.OPENING, ChannelState.RECONNECTING))
    @rule()
    def open_succeeds(self) -> None:
        self.emit(ChannelState.OPEN)

    @precondition(lambda self: self.model is ChannelState.OPEN)
    @rule()
    def reconnect(self) -> None:
        self.session.reconnect()
        self.model = ChannelState.RECONNECTING

    @precondition(
        lambda self: (
            self.model in (ChannelState.OPENING, ChannelState.OPEN, ChannelState.RECONNECTING)
        )
    )
    @rule()
    def fail(self) -> None:
        self.emit(ChannelState.FAILED)

    @precondition(
        lambda self: (
            self.model
            in (
                ChannelState.OPENING,
                ChannelState.OPEN,
                ChannelState.RECONNECTING,
                ChannelState.FAILED,
            )
        )
    )
    @rule()
    def close(self) -> None:
        self.session.close()
        self.model = ChannelState.CLOSING

    @precondition(lambda self: self.model is ChannelState.CLOSING)
    @rule(advance=st.integers(0, 3_000_000_000))
    def close_deadline(self, advance: int) -> None:
        self.clock.now += advance
        self.session.check_close_timeout()
        self.model = self.session.state

    @precondition(lambda self: self.model in (ChannelState.CLOSING, ChannelState.STUCK))
    @rule()
    def worker_finishes(self) -> None:
        self.worker.alive = False
        assert self.worker.delivery is not None
        self.worker.delivery.put(SessionClosed())
        self.session.drain_control()
        self.model = ChannelState.CLOSED

    @precondition(lambda self: self.model is ChannelState.STUCK and self.worker.alive)
    @rule()
    def reopen_while_stuck_is_refused(self) -> None:
        with pytest.raises(SessionStateError):
            self.session.open()
        assert self.session.state is ChannelState.STUCK

    @precondition(lambda self: self.model is ChannelState.OPEN)
    @rule(payload=st.binary(max_size=16))
    def send(self, payload: bytes) -> None:
        tx = self.session.send_raw(self.lease, payload)
        self.transactions.append(tx.tx_id)
        self.created.append(tx.tx_id)
        tx.on_done(lambda found: self.finished.append(found.tx_id))

    @precondition(lambda self: bool(self.transactions))
    @rule()
    def cancel_oldest(self) -> None:
        tx_id = self.transactions.pop(0)
        assert self.worker.delivery is not None
        self.worker.delivery.put(TransactionDone(tx_id, TxStatus.CANCELLED))
        self.session.drain_control()

    @rule(enabled=st.booleans())
    def experiment_hook(self, enabled: bool) -> None:
        self.experiment = enabled
        self.session.set_experiment_running(enabled)
        if self.worker.reconnect_flags:
            assert self.worker.reconnect_flags[-1] is enabled
        else:
            assert self.model is ChannelState.CLOSED

    @invariant()
    def state_and_transactions_are_consistent(self) -> None:
        assert self.session.state is self.model
        assert len(self.finished) == len(set(self.finished))
        assert set(self.finished).issubset(set(self.created))


TestChannelSession = ChannelMachine.TestCase
