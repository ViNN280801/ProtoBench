"""The GUI-side source of truth for one channel and its transactions."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from enum import StrEnum
from typing import TYPE_CHECKING

from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.lease import Lease
from protobench.application.transport.ports import (
    ChannelWorkerPort,
    Clock,
    WorkerBinding,
    WorkerFactory,
)
from protobench.domain.transport import (
    BulkEvent,
    ChannelError,
    ChannelState,
    ControlEvent,
    ControlOp,
    ErrorKey,
    Frame,
    LateResponse,
    LineStatesChanged,
    PeersChanged,
    RecordedValue,
    Rx,
    SendRequest,
    SessionClosed,
    StateChanged,
    Stats,
    TlsNegotiatedChanged,
    TransactionDone,
    TransactionSent,
    Tx,
    TxStatus,
)

if TYPE_CHECKING:
    from protobench.domain.receive import ReceivePlan

CLOSE_TIMEOUT_NS = 2_000_000_000


class EventKind(StrEnum):
    RX = "rx"
    TX = "tx"
    FRAME = "frame"
    RECORDED_VALUE = "recorded_value"
    STATS = "stats"
    STATE = "state"
    ERROR = "error"
    TRANSACTION = "transaction"
    LATE_RESPONSE = "late_response"
    LINES = "lines"
    PEERS = "peers"
    TLS = "tls"
    CLOSED = "closed"


_EVENT_KINDS: tuple[tuple[tuple[type[object], ...], EventKind], ...] = (
    ((Rx,), EventKind.RX),
    ((Tx,), EventKind.TX),
    ((Frame,), EventKind.FRAME),
    ((RecordedValue,), EventKind.RECORDED_VALUE),
    ((Stats,), EventKind.STATS),
    ((StateChanged,), EventKind.STATE),
    ((ChannelError,), EventKind.ERROR),
    ((TransactionSent, TransactionDone), EventKind.TRANSACTION),
    ((LateResponse,), EventKind.LATE_RESPONSE),
    ((LineStatesChanged,), EventKind.LINES),
    ((PeersChanged,), EventKind.PEERS),
    ((TlsNegotiatedChanged,), EventKind.TLS),
    ((SessionClosed,), EventKind.CLOSED),
)


def event_kind(event: ControlEvent | BulkEvent) -> EventKind:
    for types, kind in _EVENT_KINDS:
        if isinstance(event, types):
            return kind
    raise TypeError(type(event))


class SessionStateError(RuntimeError):
    def __init__(self, message_key: str) -> None:
        super().__init__(message_key)
        self.message_key = message_key


type DoneCallback = Callable[[Transaction], None]
type EventListener = Callable[[ControlEvent | BulkEvent], None]


class Transaction:
    """One request; its public snapshot changes only while the GUI drains events."""

    def __init__(
        self, tx_id: int, session_id: str, lease: Lease, cancel: Callable[[int], None]
    ) -> None:
        self.tx_id = tx_id
        self.session_id = session_id
        self.lease = lease
        self.command_id: str | None = None
        self._status = TxStatus.QUEUED
        self._sent_at_ns: int | None = None
        self._received_at_ns: int | None = None
        self._response: bytes | None = None
        self._error: ErrorKey | None = None
        self._cancel = cancel
        self._callbacks: list[DoneCallback] = []
        self._done = False

    @property
    def status(self) -> TxStatus:
        return self._status

    @property
    def sent_at_ns(self) -> int | None:
        return self._sent_at_ns

    @property
    def received_at_ns(self) -> int | None:
        return self._received_at_ns

    @property
    def response(self) -> bytes | None:
        return self._response

    @property
    def error(self) -> ErrorKey | None:
        return self._error

    def on_done(self, callback: DoneCallback) -> None:
        if self._done:
            callback(self)
        else:
            self._callbacks.append(callback)

    def cancel(self) -> None:
        if not self._done:
            self._cancel(self.tx_id)

    def apply_sent(self, event: TransactionSent) -> None:
        self._status = TxStatus.SENT
        self._sent_at_ns = event.sent_at_ns

    def apply_done(self, event: TransactionDone) -> None:
        if self._done:
            return
        self._status = event.status
        self._sent_at_ns = event.sent_at_ns
        self._received_at_ns = event.received_at_ns
        self._response = event.response
        self._error = event.error
        self._done = True
        callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            callback(self)


_ALLOWED: dict[ChannelState, frozenset[ChannelState]] = {
    ChannelState.CLOSED: frozenset({ChannelState.OPENING}),
    ChannelState.OPENING: frozenset(
        {
            ChannelState.OPEN,
            ChannelState.RECONNECTING,
            ChannelState.CLOSING,
            ChannelState.FAILED,
            ChannelState.CLOSED,
        }
    ),
    ChannelState.OPEN: frozenset(
        {ChannelState.RECONNECTING, ChannelState.CLOSING, ChannelState.FAILED, ChannelState.CLOSED}
    ),
    ChannelState.RECONNECTING: frozenset(
        {ChannelState.OPEN, ChannelState.CLOSING, ChannelState.FAILED, ChannelState.CLOSED}
    ),
    ChannelState.CLOSING: frozenset({ChannelState.CLOSED, ChannelState.STUCK}),
    ChannelState.STUCK: frozenset({ChannelState.CLOSED, ChannelState.OPENING}),
    ChannelState.FAILED: frozenset(
        {ChannelState.OPENING, ChannelState.CLOSING, ChannelState.CLOSED}
    ),
}


class ChannelSession:
    """Session state and subscriptions; all methods except delivery ``put`` run on the GUI."""

    def __init__(
        self,
        session_id: str,
        worker_factory: WorkerFactory,
        clock: Clock,
        *,
        close_timeout_ns: int = CLOSE_TIMEOUT_NS,
    ) -> None:
        self.session_id = session_id
        self._worker_factory = worker_factory
        self._clock = clock
        self._close_timeout_ns = close_timeout_ns
        self.delivery = SessionDelivery(lambda _lane: None)
        self._worker: ChannelWorkerPort | None = None
        self._state = ChannelState.CLOSED
        self._close_deadline_ns: int | None = None
        self._transactions: dict[int, Transaction] = {}
        self._tx_ids = itertools.count(1)
        self._listeners: list[tuple[frozenset[EventKind], EventListener]] = []
        self._experiment_running = False
        self._auto_reconnect = False
        self._target_required = False
        self._active_lease: Lease | None = None

    @property
    def state(self) -> ChannelState:
        return self._state

    @property
    def clock(self) -> Clock:
        return self._clock

    def open(self) -> None:
        if self._state is ChannelState.STUCK and self._worker is not None:
            if self._worker.is_alive():
                raise SessionStateError("channel.error.still_closing")
            self.drain_control()
            if self._state is ChannelState.STUCK:
                self._set_state(ChannelState.CLOSED)
        if self._state not in (ChannelState.CLOSED, ChannelState.FAILED):
            raise SessionStateError("channel.error.invalid_state")
        self._transactions.clear()
        created = self._worker_factory(self.delivery)
        binding = created if isinstance(created, WorkerBinding) else WorkerBinding(created)
        self._worker = binding.worker
        self._auto_reconnect = binding.auto_reconnect
        self._target_required = binding.target_required
        self._close_deadline_ns = None
        self._set_state(ChannelState.OPENING)
        self._worker.set_reconnect_enabled(self._auto_reconnect or self._experiment_running)
        self._worker.start()

    def close(self) -> None:
        if self._state in (ChannelState.CLOSED, ChannelState.STUCK):
            return
        if self._worker is None:
            self._set_state(ChannelState.CLOSED)
            return
        self._set_state(ChannelState.CLOSING)
        self._close_deadline_ns = self._clock.monotonic_ns() + self._close_timeout_ns
        self._worker.close()

    def device_lost(self, reason: str) -> None:
        """A successful scan no longer identifies the open physical device."""
        if self._state is not ChannelState.OPEN:
            return
        self.delivery.put(ChannelError(reason))
        if self._auto_reconnect or self._experiment_running:
            self.reconnect()
        else:
            self.close()

    def reconnect(self) -> None:
        if self._state in (ChannelState.CLOSED, ChannelState.FAILED):
            self.open()
            return
        if self._state is not ChannelState.OPEN or self._worker is None:
            raise SessionStateError("channel.error.invalid_state")
        self._set_state(ChannelState.RECONNECTING)
        self._worker.reconnect()

    def set_experiment_running(self, running: bool) -> None:
        """Force reconnect throughout an experiment and then restore the user's policy."""
        self._experiment_running = running
        if self._worker is not None:
            self._worker.set_reconnect_enabled(self._auto_reconnect or running)

    def acquire(self, owner: str) -> Lease:
        if self._active_lease is not None and not self._active_lease.released:
            raise SessionStateError("channel.error.session_busy")
        lease = Lease(self, owner)
        self._active_lease = lease
        return lease

    @property
    def target_required(self) -> bool:
        return self._target_required

    @property
    def manual_allowed(self) -> bool:
        return self._active_lease is None and not self._experiment_running

    def send_manual(self, data: bytes, target: str | None = None) -> Transaction:
        if not self.manual_allowed:
            raise SessionStateError("channel.error.session_busy")
        lease = self.acquire("terminal")
        try:
            transaction = self.send_raw(lease, data, target=target)
        except SessionStateError:
            lease.release()
            raise
        transaction.on_done(lambda _: lease.release())
        return transaction

    def send_raw(
        self,
        lease: Lease,
        data: bytes,
        *,
        at_ns: int | None = None,
        target: str | None = None,
        receive: ReceivePlan | None = None,
    ) -> Transaction:
        if self._state is not ChannelState.OPEN or self._worker is None:
            raise SessionStateError("channel.error.not_open")
        if lease is not self._active_lease or lease.released:
            raise SessionStateError("channel.error.lease_released")
        if not lease.manual_open:
            raise SessionStateError("channel.error.manual_gate_closed")
        if self._target_required and target is None:
            raise SessionStateError("network.error.peer_required")
        tx_id = next(self._tx_ids)
        timing = receive.settings.timing if receive else None
        request = SendRequest(
            tx_id,
            data,
            at_ns=at_ns,
            target=target,
            receive=receive,
            expect_response=receive is not None,
            timeout_ms=(timing.response_timeout_ms or 500) if timing else None,
            retries=(timing.retries or 0) if timing else 0,
        )
        transaction = Transaction(tx_id, self.session_id, lease, self._worker.cancel)
        self._transactions[tx_id] = transaction
        self._worker.submit(request)
        return transaction

    def cancel_lease(self, lease: Lease) -> None:
        if lease is not self._active_lease:
            return
        for transaction in self._transactions.values():
            if transaction.lease is lease:
                transaction.cancel()

    def release_lease(self, lease: Lease) -> None:
        if lease is self._active_lease:
            self._active_lease = None

    def control(self, op: ControlOp) -> None:
        if self._state is not ChannelState.OPEN or self._worker is None:
            raise SessionStateError("channel.error.not_open")
        self._worker.control(op)

    def check_close_timeout(self) -> None:
        if (
            self._state is ChannelState.CLOSING
            and self._close_deadline_ns is not None
            and self._clock.monotonic_ns() >= self._close_deadline_ns
            and self._worker is not None
            and self._worker.is_alive()
        ):
            self._set_state(ChannelState.STUCK)
            self._notify(ChannelError("channel.error.close_stuck"))

    def drain_control(self) -> tuple[ControlEvent, ...]:
        events = self.delivery.drain_control()
        for event in events:
            self._apply(event)
        return events

    def drain_bulk(self, now_ns: int, *, force: bool = False) -> tuple[BulkEvent, ...]:
        events = self.delivery.drain_bulk(now_ns, force=force)
        for event in events:
            self._notify(event)
        return events

    def subscribe(self, kinds: frozenset[EventKind], listener: EventListener) -> Callable[[], None]:
        entry = (kinds, listener)
        self._listeners.append(entry)

        def unsubscribe() -> None:
            if entry in self._listeners:
                self._listeners.remove(entry)

        return unsubscribe

    def _apply(self, event: ControlEvent) -> None:
        if isinstance(event, StateChanged):
            # Reconnect may already have queued a result when the GUI requests close.
            if (
                self._state in (ChannelState.CLOSING, ChannelState.STUCK)
                and event.state is not ChannelState.CLOSED
            ):
                return
            self._set_state(event.state)
            if event.state is ChannelState.CLOSED:
                self._close_deadline_ns = None
        elif isinstance(event, TransactionSent):
            transaction = self._transactions.get(event.tx_id)
            if transaction is not None:
                transaction.apply_sent(event)
        elif isinstance(event, TransactionDone):
            transaction = self._transactions.pop(event.tx_id, None)
            if transaction is not None:
                transaction.apply_done(event)
        elif isinstance(event, SessionClosed):
            self._set_state(ChannelState.CLOSED)
            self._close_deadline_ns = None
        self._notify(event)

    def _set_state(self, state: ChannelState) -> None:
        if state is self._state:
            return
        if state not in _ALLOWED[self._state]:
            raise SessionStateError("channel.error.invalid_state")
        self._state = state
        self._notify(StateChanged(state))

    def _notify(self, event: ControlEvent | BulkEvent) -> None:
        kind = event_kind(event)
        for kinds, listener in tuple(self._listeners):
            if kind in kinds:
                listener(event)
