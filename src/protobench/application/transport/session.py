"""The GUI-side source of truth for one channel and its transactions."""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast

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
    from protobench.domain.devices import ChannelKind
    from protobench.domain.expr import Value
    from protobench.domain.frame.values import Context
    from protobench.domain.model.protocol import Overrides
    from protobench.domain.model.protocol import Protocol as ProtocolSpec
    from protobench.domain.receive import BlockValue, Received, ReceivePlan, ResponsePlan
    from protobench.domain.receive.settings import Compiler


CLOSE_TIMEOUT_NS = 2_000_000_000


def _is_valid_send_overrides(value: object) -> bool:
    from protobench.domain.model.protocol import Overrides, Settings
    from protobench.domain.model.rules import InsertBytes, RemoveBytes, SetByte

    if not isinstance(value, Overrides):
        return False
    settings: object = object.__getattribute__(value, "settings")
    rules: object = object.__getattribute__(value, "rules")
    disabled: object = object.__getattribute__(value, "disable_rules")
    if (
        not isinstance(settings, Settings)
        or not isinstance(rules, tuple)
        or not isinstance(disabled, tuple)
    ):
        return False
    rule_items = cast("tuple[object, ...]", rules)
    dis_items = cast("tuple[object, ...]", disabled)
    return all(isinstance(r, (SetByte, InsertBytes, RemoveBytes)) for r in rule_items) and all(
        isinstance(rid, str) for rid in dis_items
    )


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
        self._decoded: tuple[BlockValue, ...] = ()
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

    @property
    def decoded(self) -> tuple[BlockValue, ...]:
        return self._decoded

    def apply_decoded(self, received: Received) -> None:
        if received.command_id is not None:
            self.command_id = received.command_id
        self._decoded = received.values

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
        self._inbound_ambient: ResponsePlan | None = None
        self._inbound_rules: tuple[ResponsePlan, ...] = ()
        self._matched_received: dict[int, Received] = {}
        from protobench.domain.expr import StepCounter

        self._send_counter = StepCounter(0)
        self._send_counter_lock = threading.RLock()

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
        self._matched_received.clear()
        created = self._worker_factory(self.delivery)
        binding = created if isinstance(created, WorkerBinding) else WorkerBinding(created)
        self._worker = binding.worker
        self._forward_inbound(self._inbound_ambient)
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
        self.delivery.device_lost(reason)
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
        return self._manual(lambda lease: self.send_raw(lease, data, target=target))

    def send_manual_command(
        self,
        protocol: ProtocolSpec,
        command_id: str,
        params: Mapping[str, Value],
        *,
        channel: ChannelKind,
        target: str | None = None,
        compiler: Compiler | None = None,
    ) -> Transaction:
        return self._manual(
            lambda lease: self.send_command(
                lease,
                protocol,
                command_id,
                params,
                channel=channel,
                target=target,
                compiler=compiler,
            )
        )

    def _manual(self, send: Callable[[Lease], Transaction]) -> Transaction:
        if not self.manual_allowed:
            raise SessionStateError("channel.error.session_busy")
        lease = self.acquire("terminal")
        try:
            transaction = send(lease)
        except Exception:
            lease.release()
            raise
        transaction.on_done(lambda _: lease.release())
        return transaction

    def set_inbound(self, plan: ResponsePlan | None) -> None:
        self._inbound_ambient = plan
        self._inbound_rules = plan.inbound if plan is not None else ()
        self._forward_inbound(plan)

    def _forward_inbound(self, plan: ResponsePlan | None) -> None:
        callback = cast(
            "Callable[[ResponsePlan | None], None] | None",
            getattr(self._worker, "set_inbound", None),
        )
        if callback is not None:
            callback(plan)

    def send_command(
        self,
        lease: Lease,
        protocol: ProtocolSpec,
        command_id: str,
        params: Mapping[str, Value] | None = None,
        *,
        channel: ChannelKind | None = None,
        variant: str | None = None,
        compiler: Compiler | None = None,
        at_ns: int | None = None,
        target: str | None = None,
        context: Context | None = None,
        send: Overrides | None = None,
        timeout_ms: int | None = None,
        expect_response: bool | None = None,
        retries: int | None = None,
    ) -> Transaction:
        from protobench.application import frame_engine
        from protobench.domain.expr import Mode
        from protobench.domain.frame.values import Context
        from protobench.domain.model.types import Invalid
        from protobench.domain.receive import ResponsePlan
        from protobench.domain.resolve.resolver import NO_OVERRIDES, resolve
        from protobench.domain.validation import issue

        class _Clock:
            def now_ms(self) -> int:
                return int(session_clock.monotonic_ns() // 1_000_000)

        session_clock = self._clock
        base = context or Context()
        send_ctx = Context(
            address=base.address,
            counter=base.counter if base.counter is not None else self._send_counter,
            now_ms=base.now_ms,
            mode=Mode.SEND,
            clock=base.clock if base.clock is not None else _Clock(),
        )
        command = next((c for c in protocol.commands if c.id == command_id), None)
        if command is None or not command.opens_request:
            raise Invalid(issue("frame.error.reference", command_id))
        if send is not None and not _is_valid_send_overrides(send):
            raise Invalid(issue("frame.error.rule", "send"))
        with self._send_counter_lock:
            resolved = resolve(
                protocol, command_id, send or NO_OVERRIDES, channel=channel, variant=variant
            )
            if resolved.issues:
                raise Invalid(resolved.issues[0])
            built = frame_engine.build_frame(resolved, params or {}, send_ctx)
            if built.issues:
                raise Invalid(built.issues[0])
            plan = ResponsePlan.for_command(
                resolved,
                params=params,
                compiler=compiler,
                inbound=self._inbound_rules,
            )
            raw_extra: dict[str, Any] = {}
            if timeout_ms is not None:
                raw_extra["timeout_ms"] = timeout_ms
            if expect_response is not None:
                raw_extra["expect_response"] = expect_response
            if retries is not None:
                raw_extra["retries"] = retries
            tx = self.send_raw(
                lease, built.wire, at_ns=at_ns, target=target, receive=plan, **raw_extra
            )
            built.commit_counter()
        return tx

    def send_raw(
        self,
        lease: Lease,
        data: bytes,
        *,
        at_ns: int | None = None,
        target: str | None = None,
        receive: ReceivePlan | ResponsePlan | None = None,
        timeout_ms: int | None = None,
        expect_response: bool | None = None,
        retries: int | None = None,
    ) -> Transaction:
        from protobench.domain.receive import ResponsePlan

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
        effective_receive = receive
        expect = receive is not None
        if isinstance(receive, ResponsePlan) and not receive.await_response:
            effective_receive = None
            expect = False
        if expect_response is False:
            effective_receive = None
            expect = False
        effective_timeout = (
            timeout_ms
            if timeout_ms is not None
            else ((timing.response_timeout_ms or 500) if timing else None)
        )
        effective_retries = (
            retries if retries is not None else ((timing.retries or 0) if timing else 0)
        )
        request = SendRequest(
            tx_id,
            data,
            at_ns=at_ns,
            target=target,
            receive=effective_receive if expect else None,
            expect_response=expect,
            timeout_ms=effective_timeout if expect else None,
            retries=effective_retries if expect else 0,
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
            self._on_done(event)
        elif isinstance(event, Frame):
            self._on_frame(event)
        elif isinstance(event, SessionClosed):
            self._matched_received.clear()
            self._set_state(ChannelState.CLOSED)
            self._close_deadline_ns = None
        self._notify(event)

    def _on_done(self, event: TransactionDone) -> None:
        transaction = self._transactions.pop(event.tx_id, None)
        received = self._matched_received.pop(event.tx_id, None)
        if transaction is not None:
            if received is not None:
                transaction.apply_decoded(received)
            transaction.apply_done(event)

    def _on_frame(self, event: Frame) -> None:
        if (
            event.matched_tx_id is not None
            and event.received is not None
            and event.matched_tx_id in self._transactions
        ):
            if len(self._matched_received) >= 1024:
                self._matched_received.pop(next(iter(self._matched_received)))
            self._matched_received[event.matched_tx_id] = event.received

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
