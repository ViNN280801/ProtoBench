"""One blocking worker thread per open channel, with bounded close and reconnect."""

from __future__ import annotations

import math
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import (
    Backend,
    Clock,
    DatagramBackend,
    EndpointBackend,
    LineStateBackend,
    PeerBackend,
    PeerWriteBackend,
    ReplyPeerBackend,
    TcpServerStatus,
    TlsInfoBackend,
    WireBackend,
    ImmediateReplyBackend,
    ReconnectGuard,
    PartialWrite,
    InterruptibleWriteBackend,
    UncertainWrite,
    WriteNotStarted,
)
from protobench.domain.model.layout import MAX_FRAME
from protobench.domain.network import NetworkError, RequestError, TlsNegotiated
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Chunk,
    ControlOp,
    ErrorKey,
    Frame,
    LateResponse,
    LineStates,
    LineStatesChanged,
    PeersChanged,
    Rx,
    SendRequest,
    SessionClosed,
    StateChanged,
    TlsNegotiatedChanged,
    TransactionDone,
    TransactionSent,
    Tx,
    TxStatus,
)

from protobench.infrastructure.transports.timing import scheduled_wait

if TYPE_CHECKING:
    from protobench.domain.receive import Received, ResponsePlan
    from protobench.domain.receive.stream import Framer

READ_MAX_BYTES = 65536
# Limit timer requests to the last 50 ms of a scheduled send.
_PRECISE_WAIT_NS = 50_000_000
_CANCEL_DRAIN_NS = 20_000_000
# Group UDP has no connection limit. At most 8 MiB of pending frame bytes
# across senders (64 times 64 KiB each for wire and logical data).
MAX_GROUP_INPUTS = 64
# One Ethernet peer, at most 18 bytes per trailing header. Do not let a
# sender hold unbounded metadata while a previous reply awaits an idle gap.
MAX_IDLE_HEADERS = 4096
# At most 64 peers hold partial frame bytes and at most 16 max_frame buffers
# of payload are retained in total across multi-peer backends (AD 10).
MAX_PARTIAL_PEERS = 64
MAX_PARTIAL_BUDGET_FRAMES = 16


@dataclass(frozen=True, slots=True)
class ReconnectPolicy:
    initial_delay_ns: int = 500_000_000
    max_delay_ns: int = 30_000_000_000

    def __post_init__(self) -> None:
        if not 0 < self.initial_delay_ns <= self.max_delay_ns:
            raise ValueError("invalid reconnect delays")

    def delay_ns(self, attempt: int) -> int:
        if attempt < 1:
            raise ValueError("attempt starts at one")
        shift = min(attempt - 1, 63)
        return min(self.max_delay_ns, self.initial_delay_ns * (1 << shift))


@dataclass(slots=True)
class _Input:
    reader: Framer
    peer: str
    local: str
    physical: bool = False
    pending_rx: Rx | None = None
    headers: list[Rx] = field(default_factory=list[Rx])
    rx_chunk_id: int = 0


@dataclass(slots=True)
class _Active:
    request: SendRequest
    sent_at_ns: int
    deadline_ns: int
    attempts_left: int
    attempt: int
    inputs: dict[str, _Input] = field(default_factory=dict[str, _Input])
    recipients: set[str] | None = None
    datagram: bool = False
    cancelled: bool = False
    # A token per attempt avoids retaining an entire request in an unfinished fragment.
    token: object = field(default_factory=object)


@dataclass(slots=True)
class _Partial:
    token: object | None
    data: bytearray = field(default_factory=bytearray)


class PartialAction(StrEnum):
    BUFFERED = "buffered"
    IGNORED = "ignored"
    REFUSED = "refused"


class PartialFramePool:
    """Bounded partial-frame reassembly with O(1) discard-until-boundary state."""

    def __init__(
        self,
        max_frame: int = MAX_FRAME,
        max_peers: int = MAX_PARTIAL_PEERS,
        max_total: int | None = None,
    ) -> None:
        if max_frame < 1 or max_peers < 1:
            raise ValueError("invalid partial frame limits")
        budget = max_frame * MAX_PARTIAL_BUDGET_FRAMES if max_total is None else max_total
        if budget < 1:
            raise ValueError("invalid partial total budget")
        self.max_frame = max_frame
        self.max_peers = max_peers
        self.max_total = budget
        self.max_discard = max_peers * 4
        self.parts: dict[str, _Partial] = {}
        self.discarding: dict[str, None] = {}
        self.refusals = 0

    def is_discarding(self, peer: str) -> bool:
        return peer in self.discarding

    def clear_peer(self, peer: str) -> None:
        self.parts.pop(peer, None)
        self.discarding.pop(peer, None)

    def clear(self) -> None:
        self.parts.clear()
        self.discarding.clear()

    def retain_peers(self, peers: Iterable[str]) -> None:
        alive = set(peers)
        for peer in self.parts.keys() - alive:
            del self.parts[peer]
        for peer in self.discarding.keys() - alive:
            del self.discarding[peer]

    def _refuse(self, peer: str) -> PartialAction:
        self.parts.pop(peer, None)
        self.discarding[peer] = None
        while len(self.discarding) > self.max_discard:
            self.discarding.pop(next(iter(self.discarding)))
        self.refusals += 1
        return PartialAction.REFUSED

    def append_partial(self, peer: str, token: object | None, data: bytes) -> PartialAction:
        if peer in self.discarding:
            return PartialAction.IGNORED
        part = self.parts.get(peer)
        size = len(part.data) if part is not None else 0
        over_peers = part is None and len(self.parts) >= self.max_peers
        over_peer_cap = size + len(data) > self.max_frame
        over_total = (
            sum(len(item.data) for item in self.parts.values()) + len(data) > self.max_total
        )
        if over_peers or over_peer_cap or over_total:
            return self._refuse(peer)
        if part is None:
            part = self.parts[peer] = _Partial(token)
        part.data.extend(data)
        return PartialAction.BUFFERED

    def complete(self, peer: str, data: bytes) -> bytes | None:
        part = self.parts.pop(peer, None)
        base = len(part.data) if part is not None else 0
        if base + len(data) > self.max_frame:
            self.refusals += 1
            return None
        return (bytes(part.data) if part is not None else b"") + data


@dataclass(frozen=True, slots=True)
class _Submit:
    request: SendRequest


@dataclass(frozen=True, slots=True)
class _Cancel:
    tx_id: int


@dataclass(frozen=True, slots=True)
class _Control:
    op: ControlOp


@dataclass(frozen=True, slots=True)
class _Close:
    pass


@dataclass(frozen=True, slots=True)
class _Reconnect:
    pass


@dataclass(frozen=True, slots=True)
class _ReconnectEnabled:
    enabled: bool


@dataclass(frozen=True, slots=True)
class _Inbound:
    plan: ResponsePlan | None


type _Command = _Submit | _Cancel | _Control | _Close | _Reconnect | _ReconnectEnabled | _Inbound


@dataclass(frozen=True, slots=True)
class _RunResult:
    error: Exception | None = None
    manual_reconnect: bool = False


class _InterruptedFrame(NetworkError):
    """The next command could complete a partially transmitted frame."""

    def __init__(self, *, cancelled: bool) -> None:
        super().__init__("channel.error.interrupted_frame", permanent=True)
        self.cancelled = cancelled


class _WriteFailure(Exception):
    def __init__(self, original: Exception) -> None:
        super().__init__(str(original))
        self.original = original


def _message_key(exc: BaseException) -> str | None:
    """The translation key an exception carries (a refused capability or network setting)."""
    key = getattr(exc, "message_key", None)
    return key if isinstance(key, str) and key else None


def _is_permanent(exc: BaseException) -> bool:
    """True when reconnecting cannot help until the settings change (credentials, files)."""
    return bool(getattr(exc, "permanent", False))


class ChannelWorker:
    """Owns one backend and all of its I/O on one daemon thread.

    ``close`` only flags, queues and calls the backend's thread-safe cancellation. Joining is a
    separate test/shutdown operation, so a backend that ignores cancellation cannot freeze the
    caller. The session applies the two-second stuck deadline without blocking its GUI thread.
    """

    def __init__(
        self,
        backend_factory: Callable[[], Backend],
        delivery: SessionDelivery,
        clock: Clock,
        *,
        read_quantum_s: float = 0.050,
        schedule_margin_ns: int = 1_000_000,
        reconnect: ReconnectPolicy = ReconnectPolicy(),
        sleep: Callable[[float], None] = time.sleep,
        max_frame: int = MAX_FRAME,
    ) -> None:
        if not 0 < read_quantum_s <= 1.0 or schedule_margin_ns < 0:
            raise ValueError("invalid worker timing")
        if not 1 <= max_frame <= MAX_FRAME:
            raise ValueError("invalid max_frame")
        self._backend_factory = backend_factory
        self._delivery = delivery
        self._clock = clock
        self._read_quantum_s = read_quantum_s
        self._schedule_margin_ns = schedule_margin_ns
        self._reconnect = reconnect
        self._sleep = sleep
        self._commands: queue.SimpleQueue[_Command] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._backend: Backend | None = None
        self._cancellations: set[int] = set()
        self._closing = False
        self._accepting = True
        self._reconnect_enabled = False
        self._manual_reconnect = False
        self._pending: deque[SendRequest] = deque()
        self._active: _Active | None = None
        self._partials = PartialFramePool(max_frame)
        self._rx_parts: dict[str, _Partial] = self._partials.parts
        self._partial_refusals = 0
        self._ambient_plan: ResponsePlan | None = None
        self._ambient_inputs: dict[str, _Input] = {}
        self._server_failures: dict[str, int] = {}
        self._next_server_warning_ns: dict[str, int] = {}
        self._reconnect_attempt = 0
        self._last_lines: LineStates | None = None
        self._last_peers: tuple[str, ...] | None = None
        self._last_tls: TlsNegotiated | None = None
        self._chunk_counter = 0

    def _next_chunk_id(self) -> int:
        self._chunk_counter += 1
        return self._chunk_counter

    @property
    def daemon(self) -> bool:
        return True if self._thread is None else self._thread.daemon

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("worker already started")
        self._thread = threading.Thread(target=self._run, name="protobench-channel", daemon=True)
        self._thread.start()

    def join(self, timeout: float) -> bool:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        return not self.is_alive()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def partial_refusals(self) -> int:
        return self._partial_refusals

    def submit(self, request: SendRequest) -> None:
        with self._lock:
            if self._accepting and not self._closing:
                self._commands.put(_Submit(request))
                return
        self._delivery.put(
            TransactionDone(request.tx_id, TxStatus.ERROR, error=ErrorKey.DISCONNECTED)
        )

    def cancel(self, tx_id: int) -> None:
        with self._lock:
            # Publish immediately, even between dequeue and the first write,
            # or while a read is about to trigger a retry. Only the worker
            # removes the flag, when it handles the corresponding FIFO command.
            if not self._closing and tx_id not in self._cancellations:
                self._cancellations.add(tx_id)
                self._commands.put(_Cancel(tx_id))

    def control(self, op: ControlOp) -> None:
        self._commands.put(_Control(op))

    def reconnect(self) -> None:
        self._commands.put(_Reconnect())
        self._cancel_backend()

    def set_reconnect_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._reconnect_enabled = enabled
        self._commands.put(_ReconnectEnabled(enabled))

    def set_inbound(self, plan: ResponsePlan | None) -> None:
        with self._lock:
            if self._closing:
                return
            self._commands.put(_Inbound(plan))

    def close(self) -> None:
        with self._lock:
            if self._closing:
                return
            self._closing = True
            self._accepting = False
        self._commands.put(_Close())
        self._cancel_backend()

    def _cancel_backend(self) -> None:
        with self._lock:
            backend = self._backend
        if backend is not None:
            try:
                backend.cancel()
            except Exception:
                pass

    def _register_backend(self, backend: Backend) -> bool:
        with self._lock:
            if self._closing:
                return False
            self._backend = backend
            return True

    def _run(self) -> None:
        backend: Backend | None = None
        try:
            self._delivery.put(StateChanged(ChannelState.OPENING))
            while not self._is_closing():
                try:
                    backend = self._backend_factory()
                    if not self._register_backend(backend):
                        break
                    backend.open()
                except Exception as exc:
                    self._error("channel.error.open_failed", exc)
                    retry_safe = True
                    if backend is not None:
                        retry_safe = self._close_backend(backend)
                        with self._lock:
                            self._backend = None
                        backend = None
                    self._fail_all(ErrorKey.DISCONNECTED)
                    if (
                        retry_safe
                        and self._can_reconnect()
                        and not _is_permanent(exc)
                        and self._wait_reconnect()
                    ):
                        continue
                    if not self._is_closing():
                        self._delivery.put(StateChanged(ChannelState.FAILED))
                    break
                self._reconnect_attempt = 0
                self._last_lines = None
                self._last_peers = None
                self._last_tls = None
                self._server_failures.clear()
                with self._lock:
                    if self._closing:
                        break
                    self._accepting = True
                self._delivery.put(StateChanged(ChannelState.OPEN))
                result = self._io_loop(backend)
                retry_safe = self._close_backend(backend)
                with self._lock:
                    self._backend = None
                backend = None
                if self._is_closing():
                    break
                self._fail_all(ErrorKey.DISCONNECTED)
                if (
                    retry_safe
                    and (result.manual_reconnect or self._can_reconnect())
                    and not (result.error is not None and _is_permanent(result.error))
                    and self._wait_reconnect()
                ):
                    continue
                if result.error is not None and not self._is_closing():
                    self._delivery.put(StateChanged(ChannelState.FAILED))
                break
        finally:
            if backend is not None:
                self._close_backend(backend)
            with self._lock:
                self._backend = None
                self._accepting = False
            self._fail_all(ErrorKey.CLOSED, cancelled=True)
            self._delivery.put(StateChanged(ChannelState.CLOSED))
            self._delivery.put(SessionClosed())

    def _io_loop(self, backend: Backend) -> _RunResult:
        while not self._is_closing() and not self._manual_reconnect:
            self._drain_commands(backend)
            if self._is_closing() or self._manual_reconnect:
                break
            try:
                if self._active is None and self._pending:
                    self._start_next(backend)
                    if self._active is None and self._pending:
                        continue
                self._expire_active(backend)
                self._poll_ambient(self._clock.monotonic_ns())
                if self._active is None and not self._pending and self._is_closing():
                    break
                timeout_s = self._read_timeout_s()
                chunk = backend.read(READ_MAX_BYTES, timeout_s)
                if self._active is not None:
                    self._apply_cancellation(self._active.request.tx_id)
                self._poll_lines(backend)
                self._poll_peers(backend)
                self._poll_tls(backend)
                self._expire_active(backend, chunk)
            except _WriteFailure as exc:
                self._error("channel.error.write_failed", exc.original)
                if isinstance(exc.original, RequestError):
                    continue
                return _RunResult(error=exc.original)
            except Exception as exc:
                self._finish_pending()
                self._error("channel.error.read_failed", exc)
                return _RunResult(error=exc)
        return _RunResult(manual_reconnect=self._manual_reconnect)

    def _start_next(self, backend: Backend) -> None:
        request = self._pending[0]
        if request.at_ns is not None and not self._wait_at(request):
            return
        if not self._pending or self._pending[0] is not request:
            return
        self._pending.popleft()
        self._ambient_inputs.clear()
        self._send_attempt(backend, request, request.retries, 1)

    def _send_attempt(
        self, backend: Backend, request: SendRequest, attempts_left: int, attempt: int
    ) -> None:
        sent_at_ns = self._clock.monotonic_ns()
        deadline_ns = (
            sent_at_ns + request.timeout_ms * 1_000_000 if request.timeout_ms is not None else None
        )
        self._delivery.put(TransactionSent(request.tx_id, sent_at_ns, attempt))
        try:
            if isinstance(backend, PeerBackend):
                backend.set_target(request.target)
            elif request.target is not None:
                raise RequestError("network.error.peer_not_connected")
            self._write(backend, request, sent_at_ns, attempt, deadline_ns)
        except Exception as exc:
            status, error = TxStatus.ERROR, ErrorKey.WRITE_FAILED
            if isinstance(exc, (UncertainWrite, WriteNotStarted, _InterruptedFrame)):
                status, error = (
                    (TxStatus.CANCELLED, ErrorKey.CANCELLED)
                    if exc.cancelled
                    else (TxStatus.TIMEOUT, ErrorKey.TIMEOUT)
                )
            self._delivery.put(
                TransactionDone(
                    request.tx_id,
                    status,
                    sent_at_ns=sent_at_ns,
                    error=error,
                )
            )
            if isinstance(exc, WriteNotStarted):
                return
            raise _WriteFailure(exc) from exc
        reply = backend.take_reply() if isinstance(backend, ImmediateReplyBackend) else None
        if not request.expect_response:
            if reply is not None:
                now = self._clock.monotonic_ns()
                self._delivery.put(Rx(now, reply.data, matched_tx_id=request.tx_id))
                self._delivery.put(Frame(now, reply.data, request.tx_id))
            self._delivery.put(TransactionDone(request.tx_id, TxStatus.SENT, sent_at_ns=sent_at_ns))
            return
        assert deadline_ns is not None
        self._start_match(
            backend, _Active(request, sent_at_ns, deadline_ns, attempts_left, attempt), reply
        )

    def _apply_cancellation(self, tx_id: int) -> None:
        # A cancel published during blocking I/O must precede the returned reply.
        # The queued command still owns removal of the flag.
        with self._lock:
            cancelled = tx_id in self._cancellations
        if cancelled:
            self._cancel_request(tx_id)

    def _start_match(self, backend: Backend, active: _Active, reply: Chunk | None) -> None:
        request = active.request
        self._active = active
        self._apply_cancellation(request.tx_id)
        if request.receive is not None:
            active.datagram = isinstance(backend, DatagramBackend) and backend.datagram
            if isinstance(backend, PeerBackend):
                active.recipients = set(backend.peers())
            elif isinstance(backend, ReplyPeerBackend) and (peer := backend.reply_peer()):
                active.recipients = {peer}
        if reply is not None:
            now = self._clock.monotonic_ns()
            self._receive(reply, now, active if now < active.deadline_ns else None)

    def _write_budget(self, deadline_ns: int | None, cancelled: Callable[[], bool]) -> float:
        remaining = (
            math.inf
            if deadline_ns is None
            else (deadline_ns - self._clock.monotonic_ns()) / 1_000_000_000
        )
        stopped = cancelled()
        if stopped or remaining <= 0:
            raise WriteNotStarted(cancelled=stopped)
        return remaining

    def _write(
        self,
        backend: Backend,
        request: SendRequest,
        sent_at_ns: int,
        attempt: int,
        deadline_ns: int | None,
    ) -> None:
        def cancelled() -> bool:
            with self._lock:
                return self._closing or request.tx_id in self._cancellations

        if isinstance(backend, PeerWriteBackend):
            self._write_to_peers(
                backend, request, sent_at_ns, attempt, self._write_budget(deadline_ns, cancelled)
            )
            return

        remaining = request.data
        try:
            datagram = isinstance(backend, DatagramBackend) and backend.datagram
            if not remaining and not datagram:
                # Even an empty stream request must honor cancellation.
                self._write_budget(deadline_ns, cancelled)
            while remaining or datagram:
                if isinstance(backend, InterruptibleWriteBackend):
                    written = backend.write_interruptible(
                        remaining, self._write_budget(deadline_ns, cancelled), cancelled
                    )
                else:
                    written = backend.write(remaining, self._write_budget(deadline_ns, cancelled))
                if datagram and written == len(remaining):
                    break
                if datagram or written <= 0 or written > len(remaining):
                    raise OSError("backend made no write progress")
                remaining = remaining[written:]
        except Exception as exc:
            accepted = len(request.data) - len(remaining)
            if isinstance(exc, PartialWrite) and (prefix := exc.accepted_prefix()):
                self._delivery.put(Tx(sent_at_ns, prefix, request.tx_id, attempt))
            elif accepted:
                self._publish_tx(backend, request, sent_at_ns, attempt, request.data[:accepted])
                if isinstance(exc, WriteNotStarted):
                    # Only the suffix was withheld. The stream is no longer at a frame boundary.
                    raise _InterruptedFrame(cancelled=exc.cancelled) from exc
            raise
        self._publish_tx(backend, request, sent_at_ns, attempt, request.data)

    def _write_to_peers(
        self,
        backend: PeerWriteBackend,
        request: SendRequest,
        sent_at_ns: int,
        attempt: int,
        budget: float,
    ) -> None:
        def report(peer: str, accepted: int) -> None:
            self._delivery.put(
                Tx(sent_at_ns, request.data[:accepted], request.tx_id, attempt, peer)
            )

        backend.write_to_peers(request.data, budget, report)

    def _publish_tx(
        self, backend: Backend, request: SendRequest, sent_at_ns: int, attempt: int, data: bytes
    ) -> None:
        local, peer = "", ""
        if isinstance(backend, EndpointBackend):
            try:
                local, peer = backend.endpoints()
            except (OSError, RuntimeError):
                # A broken connection can lose endpoint metadata after a successful write.
                pass
        if isinstance(backend, WireBackend):
            data = backend.transmitted_frame()
        self._delivery.put(
            Tx(sent_at_ns, data, request.tx_id, attempt, request.target or peer, local)
        )

    def _poll_lines(self, backend: Backend) -> None:
        if not isinstance(backend, LineStateBackend):
            return
        states = backend.line_states()
        if states != self._last_lines:
            self._last_lines = states
            self._delivery.put(LineStatesChanged(states))

    def _poll_peers(self, backend: Backend) -> None:
        if not isinstance(backend, PeerBackend):
            return
        peers = backend.peers()
        if peers != self._last_peers:
            self._last_peers = peers
            self._partials.retain_peers(peers)
            active = self._active
            if active and active.recipients is not None:
                active.recipients.intersection_update(peers)
                for peer in active.inputs.keys() - active.recipients:
                    self._finish_reader(active, active.inputs.pop(peer), self._clock.monotonic_ns())
            self._delivery.put(PeersChanged(peers))

        if isinstance(backend, TcpServerStatus):
            self._server_warning("network.error.tcp_setup_failed", backend.setup_failures)
            self._server_warning("network.error.tls_handshake_failed", backend.handshake_failures)

    def _server_warning(self, key: str, failures: int) -> None:
        """An option failure must not hide a TLS failure in the same second."""
        if failures == self._server_failures.get(key, 0):
            return
        self._server_failures[key] = failures
        now = self._clock.monotonic_ns()
        if now >= self._next_server_warning_ns.get(key, 0):
            self._delivery.put(ChannelError(key))
            self._next_server_warning_ns[key] = now + 1_000_000_000

    def _poll_tls(self, backend: Backend) -> None:
        if not isinstance(backend, TlsInfoBackend):
            return
        info = backend.tls_info()
        if info == self._last_tls:
            return
        self._last_tls = info
        if info is not None:
            self._delivery.put(TlsNegotiatedChanged(info))

    def _receive(
        self, chunk: Chunk, now_ns: int, owner: _Active | None, local: str = "", peer: str = ""
    ) -> None:
        local = chunk.local or local
        if self._partials.is_discarding(chunk.peer):
            if chunk.frame_complete:
                self._partials.clear_peer(chunk.peer)
            return
        active = self._active
        if active is not owner or (
            active is not None and active.request.target not in (None, chunk.peer)
        ):
            active = None
        token = active.token if active is not None else None
        part = self._rx_parts.get(chunk.peer)
        if active and active.request.receive and (part is None or part.token is token):
            sender = chunk.peer or peer
            if active.recipients is None or sender in active.recipients:
                # Explicitly fragmented backend messages retain the attempt token until
                # their last fragment, even when the request expired in the meantime.
                if not chunk.frame_complete:
                    if (
                        chunk.peer not in self._rx_parts
                        and len(self._rx_parts) >= MAX_PARTIAL_PEERS
                    ):
                        self._rx_parts.pop(next(iter(self._rx_parts)))
                    self._rx_parts[chunk.peer] = _Partial(token)
                elif part is not None:
                    del self._rx_parts[chunk.peer]
                self._protocol(active, chunk, now_ns, sender, local)
                return
            active = None
            token = None
        if self._ambient_handle(chunk, now_ns, local, part):
            return
        self._raw_receive(chunk, now_ns, active, part, token, local, peer)

    def _raw_receive(
        self,
        chunk: Chunk,
        now_ns: int,
        active: _Active | None,
        part: _Partial | None,
        token: object | None,
        local: str,
        peer: str,
    ) -> None:
        if not chunk.frame_complete:
            if (
                self._partials.append_partial(chunk.peer, token, chunk.data)
                is PartialAction.REFUSED
            ):
                self._partial_refusals += 1
                self._delivery.put(ChannelError("receive.error.limit", t_ns=now_ns))
            return
        previous_token = part.token if part is not None else None
        data = self._partials.complete(chunk.peer, chunk.data)
        if data is None:
            self._partial_refusals += 1
            self._delivery.put(ChannelError("receive.error.limit", t_ns=now_ns))
            return
        if part is not None and previous_token is not token:
            active = None
        matched = active.request.tx_id if active is not None else None
        cid = self._next_chunk_id()
        self._delivery.put(
            Rx(
                now_ns,
                chunk.wire if chunk.wire is not None else data,
                chunk.peer or peer,
                local,
                matched,
                chunk_id=cid,
            )
        )
        self._delivery.put(Frame(now_ns, data, matched, chunk.peer, chunk_id=cid))
        if active is None:
            return
        self._active = None
        if active.cancelled:
            self._delivery.put(LateResponse(active.request.tx_id, now_ns, data))
        else:
            self._delivery.put(
                TransactionDone(
                    active.request.tx_id,
                    TxStatus.ANSWERED,
                    sent_at_ns=active.sent_at_ns,
                    received_at_ns=now_ns,
                    response=data,
                )
            )

    def _protocol(
        self, active: _Active, chunk: Chunk, now_ns: int, sender: str, local: str
    ) -> None:
        from protobench.domain.receive import Deframer, ResponsePlan

        source = active.inputs.get(sender)
        if source is None:
            plan = active.request.receive
            assert plan is not None
            reader = (
                plan.create_framer(active.datagram)
                if isinstance(plan, ResponsePlan)
                else Deframer(plan, datagram=active.datagram)
            )
            source = _Input(reader, sender, local)
            active.inputs[sender] = source
        frames = self._feed(active, source, chunk, now_ns, local)
        for frame in frames:
            self._publish(active, source, frame)
        if active is not self._active:
            self._finish_inputs(active, now_ns)
            self._ambient_inputs.clear()
        elif active.recipients is None:
            if not active.datagram:
                active.recipients = {sender}
            elif source.reader.at_boundary:
                del active.inputs[sender]
            elif len(active.inputs) > MAX_GROUP_INPUTS:
                self._finish_reader(active, active.inputs.pop(sender), now_ns)
                # Once we lose a prefix, a tail from that sender can look like
                # a complete reply. Freeze membership for this attempt instead
                # of keeping an unbounded list of dropped senders.
                active.recipients = set(active.inputs)

    def _feed(
        self, active: _Active | None, source: _Input, chunk: Chunk, now_ns: int, local: str
    ) -> list[Received]:
        # Lower-layer datagrams belong to the exchange exactly once, even if
        # the application protocol yields multiple frames or no matches.
        if chunk.wire is not None:
            source.physical = True
            if source.pending_rx is not None:
                source.rx_chunk_id = source.pending_rx.chunk_id
            # An idle gap before this packet belongs to the preceding packet.
            for previous in source.reader.poll(now_ns):
                self._dispatch_frame(active, source, previous)
            if source.pending_rx is not None and chunk.data:
                self._flush_rx(source)
        frames = source.reader.feed(chunk.data, now_ns, complete=chunk.frame_complete)
        if chunk.wire is not None:
            match = (
                active is not None
                and active is self._active
                and any(frame.matches and frame.t_ns < active.deadline_ns for frame in frames)
            )
            packet = Rx(
                now_ns,
                chunk.wire,
                source.peer,
                local,
                active.request.tx_id if (match and active is not None) else None,
                chunk_id=self._next_chunk_id(),
            )
            source.rx_chunk_id = packet.chunk_id
            if not chunk.data and source.pending_rx is not None:
                self._hold_header(source, packet)
            elif chunk.data and source.reader.due_ns is not None and not match:
                # Only the most recent datagram can complete an idle-delimited
                # response. Keep its arrival stamp until the idle decision.
                source.pending_rx = packet
            else:
                self._delivery.put(packet)
        return frames

    def _hold_header(self, source: _Input, packet: Rx) -> None:
        # An empty datagram neither contributes a byte nor resets the gap.
        # On overflow fail closed instead of inventing an early idle boundary.
        if len(source.headers) >= MAX_IDLE_HEADERS:
            self._flush_rx(source)
            self._delivery.put(packet)
            raise NetworkError("ethernet.error.idle_overflow", permanent=True)
        source.headers.append(packet)

    def _flush_rx(self, source: _Input, tx: int | None = None) -> None:
        packet, source.pending_rx = source.pending_rx, None
        if packet is not None:
            source.rx_chunk_id = packet.chunk_id
            self._delivery.put(replace(packet, matched_tx_id=tx))
            for header in source.headers:
                self._delivery.put(header)
            source.headers.clear()

    def _ambient_handle(self, chunk: Chunk, now_ns: int, local: str, part: _Partial | None) -> bool:
        if self._active is None and self._ambient_plan is not None and part is None:
            self._ambient_receive(chunk, now_ns, local)
            return True
        return False

    def _ambient_receive(self, chunk: Chunk, now_ns: int, local: str) -> None:
        plan = self._ambient_plan
        if plan is None:
            return
        backend = self._backend
        datagram = bool(backend is not None and getattr(backend, "datagram", False))
        source = self._ambient_inputs.get(chunk.peer)
        if source is None:
            if len(self._ambient_inputs) >= MAX_GROUP_INPUTS:
                self._ambient_inputs.pop(next(iter(self._ambient_inputs)))
            source = _Input(plan.create_framer(datagram), chunk.peer, local)
            self._ambient_inputs[chunk.peer] = source
        for frame in self._feed(None, source, chunk, now_ns, local):
            self._dispatch_frame(None, source, frame)

    def _dispatch_frame(self, active: _Active | None, source: _Input, frame: Received) -> None:
        if active is None:
            self._publish_ambient(source, frame)
        else:
            self._publish(active, source, frame)

    def _publish_ambient(self, source: _Input, frame: Received) -> None:
        received_at = frame.t_ns
        if source.pending_rx is not None:
            received_at = source.pending_rx.t_ns
            self._flush_rx(source, None)
        cid = source.rx_chunk_id
        if not source.physical:
            cid = self._next_chunk_id()
            self._delivery.put(
                Rx(frame.t_ns, frame.wire, source.peer, source.local, None, chunk_id=cid)
            )
        self._delivery.put(Frame(received_at, frame.wire, None, source.peer, frame, chunk_id=cid))
        if frame.problem:
            self._delivery.put(ChannelError(frame.problem.code, frame.problem.args, received_at))

    def _poll_ambient(self, now: int) -> None:
        if self._active is not None or self._ambient_plan is None:
            return
        for peer, source in list(self._ambient_inputs.items()):
            for frame in source.reader.poll(now):
                self._publish_ambient(source, frame)
            if (
                source.reader.at_boundary
                and source.reader.due_ns is None
                and not source.headers
                and source.pending_rx is None
            ):
                self._ambient_inputs.pop(peer, None)

    def _apply_inbound(self, plan: ResponsePlan | None) -> None:
        self._ambient_plan = plan
        self._ambient_inputs.clear()
        self._partials.clear()

    def _publish(self, active: _Active, source: _Input, frame: Received) -> None:
        # A read can contain more frames after the one that completed the request.
        matches = frame.matches and active is self._active and frame.t_ns < active.deadline_ns
        tx = active.request.tx_id if matches else None
        # A deferred diagnostic belongs at the idle boundary or deadline.
        # Wall-clock publication can follow the arrival of the next packet.
        decision_ns = frame.t_ns
        received_at = frame.t_ns
        if source.pending_rx is not None:
            received_at = source.pending_rx.t_ns
            frame = replace(frame, t_ns=received_at)
            self._flush_rx(source, tx)
        cid = source.rx_chunk_id
        if not source.physical:
            cid = self._next_chunk_id()
            self._delivery.put(
                Rx(frame.t_ns, frame.wire, source.peer, source.local, tx, chunk_id=cid)
            )
        self._delivery.put(Frame(received_at, frame.wire, tx, source.peer, frame, chunk_id=cid))
        if frame.problem:
            self._delivery.put(ChannelError(frame.problem.code, frame.problem.args, decision_ns))
        if tx is None:
            return
        if active.cancelled:
            self._delivery.put(LateResponse(tx, received_at, frame.wire))
            return
        self._active = None
        self._delivery.put(
            TransactionDone(
                tx,
                TxStatus.ANSWERED,
                sent_at_ns=active.sent_at_ns,
                received_at_ns=received_at,
                response=frame.wire,
            )
        )

    def _finish_reader(self, active: _Active, source: _Input, t_ns: int) -> None:
        for frame in source.reader.finish(t_ns):
            self._publish(active, source, frame)
        self._flush_rx(source)

    def _finish_inputs(self, active: _Active, t_ns: int) -> None:
        for source in active.inputs.values():
            self._finish_reader(active, source, t_ns)
        active.inputs.clear()

    @staticmethod
    def _same_recipients(backend: Backend, active: _Active) -> bool:
        """Never redirect a retry to a new connection or the latest UDP sender."""
        if not active.request.receive or active.recipients is None:
            return True
        if isinstance(backend, PeerBackend):
            target = active.request.target
            if target is not None:
                return target in active.recipients
            return set(backend.peers()) == active.recipients
        if isinstance(backend, ReplyPeerBackend) and (peer := backend.reply_peer()):
            return peer in active.recipients
        return True

    def _settle_attempt(self, active: _Active, now: int) -> _Active | None:
        """Flush earlier evidence and return only an expired, unanswered attempt."""
        until = min(now, active.deadline_ns - 1)
        for source in sorted(active.inputs.values(), key=lambda s: s.reader.due_ns or 0):
            for frame in source.reader.poll(until):
                self._publish(active, source, frame)
            if active.recipients is None and source.reader.at_boundary:
                self._flush_rx(source)
                del active.inputs[source.peer]
        if active is not self._active:
            self._finish_inputs(active, until)
            return None
        if now < active.deadline_ns:
            return None
        self._finish_inputs(active, active.deadline_ns)
        self._active = None
        self._ambient_inputs.clear()
        return active

    def _expire_active(self, backend: Backend, chunk: Chunk | None = None) -> None:
        owner = self._active
        if owner is None and chunk is None:
            return
        now = self._clock.monotonic_ns()
        expired = None
        if owner is not None and (chunk is None or now >= owner.deadline_ns):
            expired = self._settle_attempt(owner, now)
        # A completed read belongs before any retry, even if the next write fails.
        # An expired attempt has already released its matcher.
        if chunk is not None:
            endpoints = backend.endpoints() if isinstance(backend, EndpointBackend) else ("", "")
            self._receive(chunk, now, self._active, *endpoints)
        if expired is None or expired.cancelled:
            return
        if expired.attempts_left and self._same_recipients(backend, expired):
            self._send_attempt(
                backend, expired.request, expired.attempts_left - 1, expired.attempt + 1
            )
            return
        self._delivery.put(
            TransactionDone(
                expired.request.tx_id,
                TxStatus.TIMEOUT,
                sent_at_ns=expired.sent_at_ns,
                error=ErrorKey.TIMEOUT,
            )
        )

    def _read_timeout_s(self) -> float:
        if self._active is None:
            due = [
                s.reader.due_ns
                for s in self._ambient_inputs.values()
                if s.reader.due_ns is not None
            ]
            if not due:
                return self._read_quantum_s
            remaining = min(due) - self._clock.monotonic_ns()
            return max(0.0, min(self._read_quantum_s, remaining / 1_000_000_000))
        until = self._active.deadline_ns
        for source in self._active.inputs.values():
            if source.reader.due_ns is not None:
                until = min(until, source.reader.due_ns)
        remaining_ns = until - self._clock.monotonic_ns()
        return max(0.0, min(self._read_quantum_s, remaining_ns / 1_000_000_000))

    def _wait_at(self, request: SendRequest) -> bool:
        assert request.at_ns is not None
        with ExitStack() as waits:
            precise = False
            while not self._is_closing() and not self._manual_reconnect:
                if not self._pending or self._pending[0] is not request:
                    return False
                remaining_ns = request.at_ns - self._clock.monotonic_ns()
                if remaining_ns <= 0:
                    return True
                if not precise and remaining_ns <= _PRECISE_WAIT_NS:
                    waits.enter_context(scheduled_wait())
                    precise = True
                    continue  # Recheck the deadline after loading the timer API.
                if remaining_ns <= self._schedule_margin_ns:
                    self._sleep(remaining_ns / 1_000_000_000)
                    return True
                wait_s = min(
                    self._read_quantum_s,
                    (remaining_ns - self._schedule_margin_ns) / 1_000_000_000,
                )
                try:
                    command = self._commands.get(timeout=wait_s)
                except queue.Empty:
                    continue
                self._handle(command, None)
        return False

    def _wait_reconnect(self) -> bool:
        self._reconnect_attempt += 1
        self._delivery.put(StateChanged(ChannelState.RECONNECTING))
        deadline = self._clock.monotonic_ns() + self._reconnect.delay_ns(self._reconnect_attempt)
        while not self._is_closing():
            if self._manual_reconnect:
                self._manual_reconnect = False
                return True
            if not self._can_reconnect():
                return False
            remaining_ns = deadline - self._clock.monotonic_ns()
            if remaining_ns <= 0:
                return True
            try:
                command = self._commands.get(timeout=remaining_ns / 1_000_000_000)
            except queue.Empty:
                continue
            self._handle(command, None)
        return False

    def _drain_commands(self, backend: Backend | None) -> None:
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            self._handle(command, backend)

    def _handle(self, command: _Command, backend: Backend | None) -> None:
        if isinstance(command, _Submit):
            if self._accepting and not self._is_closing():
                self._pending.append(command.request)
            else:
                self._delivery.put(
                    TransactionDone(
                        command.request.tx_id, TxStatus.ERROR, error=ErrorKey.DISCONNECTED
                    )
                )
        elif isinstance(command, _Cancel):
            self._cancel_request(command.tx_id)
            with self._lock:
                self._cancellations.discard(command.tx_id)
        elif isinstance(command, _Control):
            if backend is not None:
                backend.control(command.op)
        elif isinstance(command, _Reconnect):
            self._manual_reconnect = True
        elif isinstance(command, _ReconnectEnabled):
            with self._lock:
                self._reconnect_enabled = command.enabled
        elif isinstance(command, _Inbound):
            self._apply_inbound(command.plan)
        else:
            pass

    def _cancel_request(self, tx_id: int) -> None:
        for index, request in enumerate(self._pending):
            if request.tx_id == tx_id:
                del self._pending[index]
                self._delivery.put(
                    TransactionDone(tx_id, TxStatus.CANCELLED, error=ErrorKey.CANCELLED)
                )
                return
        active = self._active
        if active is not None and active.request.tx_id == tx_id and not active.cancelled:
            active.cancelled = True
            active.attempts_left = 0
            active.deadline_ns = min(
                active.deadline_ns, self._clock.monotonic_ns() + _CANCEL_DRAIN_NS
            )
            self._delivery.put(
                TransactionDone(
                    tx_id,
                    TxStatus.CANCELLED,
                    sent_at_ns=active.sent_at_ns,
                    error=ErrorKey.CANCELLED,
                )
            )

    def _fail_all(self, error: ErrorKey, *, cancelled: bool = False) -> None:
        with self._lock:
            self._accepting = False
        status = TxStatus.CANCELLED if cancelled else TxStatus.ERROR
        while self._pending:
            request = self._pending.popleft()
            self._delivery.put(TransactionDone(request.tx_id, status, error=error))
        active, self._active = self._active, None
        if active is not None and not active.cancelled:
            self._delivery.put(
                TransactionDone(
                    active.request.tx_id,
                    status,
                    sent_at_ns=active.sent_at_ns,
                    error=error,
                )
            )

        self._ambient_inputs.clear()
        self._partials.clear()
        # Submissions accepted during blocking I/O have not reached _pending yet.
        # Reject them before reconnect or shutdown can strand or replay them.
        self._drain_commands(None)

    def _error(self, code: str, exc: Exception) -> None:
        key = _message_key(exc)
        if key is not None:
            self._delivery.put(ChannelError(key))
            return
        detail = " ".join(str(exc).split())[:512] or type(exc).__name__
        self._delivery.put(ChannelError(code, (("detail", detail),)))

    def _can_reconnect(self) -> bool:
        with self._lock:
            return self._reconnect_enabled and not self._closing

    def _is_closing(self) -> bool:
        with self._lock:
            return self._closing

    def _finish_pending(self) -> None:
        """Close readers without retrying a failed or cancelled backend."""
        if self._active and self._active.inputs:
            self._finish_inputs(self._active, self._clock.monotonic_ns())

    def _close_backend(self, backend: Backend) -> bool:
        self._finish_pending()
        self._delivery.finish_io()
        self._partials.clear()
        self._ambient_inputs.clear()
        try:
            backend.close()
        except Exception as exc:
            if key := _message_key(exc):
                self._delivery.put(ChannelError(key))
                return False
        return not isinstance(backend, ReconnectGuard) or backend.allow_reconnect()
