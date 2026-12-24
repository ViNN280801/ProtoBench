"""``ProgramService``: GUI-thread driver of the pure experiment runner (AD 7.2, AD 7.4, E8).

Qt-free application service:
- Owns one :class:`~protobench.domain.program.runner.ProgramRunner` and drives it only
  inside ``start``, operator ``on_event`` calls, and ``Timer`` callbacks. All timer and
  transaction callbacks execute on the GUI driving thread.
- Worker ``on_done`` callbacks (if a backend invokes them off the GUI thread) only push
  ``(request_id, tx)`` onto a ``SimpleQueue`` and schedule a ``Timer.call_at`` drain on
  the GUI thread; the runner is never touched on a worker thread. Reentrant ``on_done``
  (an already-finished transaction invoking callbacks synchronously inside ``send``)
  is marshalled the same way and never re-enters the state machine.
- Captures ``SessionHandle.protocol()`` once per session at ``start`` (A44, D7) and
  passes that exact pinned object on every ``send`` of the run.
- Hands timed sends to ``SessionHandle.send(..., at_ns=action.at_ns)`` so the send
  instant is honoured by the session worker (AD 7.2, A72), never by GUI sleeping.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from queue import Empty, SimpleQueue
from time import perf_counter_ns
from typing import Protocol, cast, runtime_checkable

from protobench.application.ports import (
    Clock,
    SessionHandle,
    Timer,
    TimerHandle,
    TransactionHandle,
)
from protobench.application.transport.lease import Lease
from protobench.application.transport.session import (
    ChannelSession,
    EventKind,
)
from protobench.application.transport.session import (
    Transaction as ChannelTx,
)
from protobench.domain.expr import Value
from protobench.domain.formats.project import Projection
from protobench.domain.model.experiment import ExperimentDocument, RoleBinding, SendStep
from protobench.domain.model.experiment_preflight import validate_static
from protobench.domain.model.protocol import Overrides
from protobench.domain.model.protocol import Protocol as ProtocolSpec
from protobench.domain.program.runner import (
    Action,
    Cancel,
    Done,
    FrameEvent,
    ProgramRunner,
    RunEvent,
    RunnerPreflightError,
    RunState,
    SendAt,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
    normalize_bindings,
    pin_from_snapshot,
)
from protobench.domain.program.runner import (
    preflight as runner_preflight,
)
from protobench.domain.transport import Frame, TxStatus
from protobench.domain.validation import Issue, Level


class PerfCounterClock:
    """D1 process clock: ``time.perf_counter_ns()`` (never ``monotonic_ns`` on py3.12)."""

    def monotonic_ns(self) -> int:
        return perf_counter_ns()


class _OverridesProjection(Projection):
    """Reuses the canonical format override tree parser for one-send overrides."""

    def parse_override(self, tree: Mapping[str, object]) -> Overrides:
        return self._overrides({"overrides": dict(tree)}, "override")


def overrides_from_tree(tree: Mapping[str, object]) -> Overrides | None:
    """Convert ``SendSpec.override_tree()`` dict to ``Overrides`` (``None`` if empty)."""
    if not tree:
        return None
    return _OverridesProjection().parse_override(tree)


class _ChannelTxHandle:
    """Adapts ``application.transport.session.Transaction`` to ``TransactionHandle``."""

    def __init__(self, tx: ChannelTx) -> None:
        self._tx = tx

    @property
    def tx_id(self) -> int:
        return int(self._tx.tx_id)

    @property
    def status(self) -> TxStatus:
        return self._tx.status

    @property
    def values(self) -> Mapping[str, Value]:
        return {v.id: v.value for v in self._tx.decoded if v.field}

    @property
    def sent_at_ns(self) -> int | None:
        return self._tx.sent_at_ns

    @property
    def received_at_ns(self) -> int | None:
        return self._tx.received_at_ns

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        def _forward(_done: ChannelTx) -> None:
            cb(self)

        self._tx.on_done(_forward)

    def cancel(self) -> None:
        self._tx.cancel()


class ChannelSessionHandle:
    """``SessionHandle`` adapter over ``ChannelSession`` (A44 snapshot pinning).

    ``protocol`` passed to ``__init__`` is the protocol document used by default;
    ``send`` passes the run-pinned ``snapshot`` straight to ``ChannelSession.send_command``
    so ``resolve`` and ``build_frame`` use the start-time protocol, and ``send_command``
    stages counters atomically under the session lock (F7). ``at_ns`` goes to the session
    worker queue, never to a GUI sleep.
    """

    def __init__(self, session: ChannelSession, owner: str, protocol: ProtocolSpec) -> None:
        self.session_id = session.session_id
        self._session = session
        self._owner = owner
        self._default_protocol = protocol
        self._lease: Lease | None = None
        self._exp_flag_set = False

    def protocol(self) -> object:
        return self._default_protocol

    def _lease_for_run(self) -> Lease:
        lease = self._lease
        if lease is None or lease.released:
            lease = self._session.acquire(self._owner)
            lease.set_manual_gate(True)
            self._lease = lease
            self._session.set_experiment_running(True)
            self._exp_flag_set = True
        return lease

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
    ) -> TransactionHandle:
        proto = cast("ProtocolSpec", snapshot if snapshot is not None else self._default_protocol)
        tx = self._session.send_command(
            self._lease_for_run(),
            proto,
            command_id,
            params,
            at_ns=at_ns,
            send=override,
            timeout_ms=timeout_ms,
            expect_response=expect_response,
            retries=0,
        )
        return _ChannelTxHandle(tx)

    def subscribe_frames(self, listener: Callable[[object], None]) -> Callable[[], None]:
        """Subscribe to session ``Frame`` events (GUI thread when session is drained).

        Returns an idempotent unsubscribe callable. Used by ``ProgramService`` to feed
        D15 spontaneous frames into ``wait_frame`` without touching ``ports.py``.
        """
        sub = getattr(self._session, "subscribe", None)
        if not callable(sub):
            return lambda: None
        return cast("Callable[[], None]", sub(frozenset({EventKind.FRAME}), listener))

    def release(self) -> None:
        lease, self._lease = self._lease, None
        if self._exp_flag_set:
            self._exp_flag_set = False
            self._session.set_experiment_running(False)
        if lease is not None and not lease.released:
            lease.release()


def _to_outcome(status: TxStatus) -> TxOutcome:
    if status is TxStatus.ANSWERED:
        return TxOutcome.ANSWERED
    if status is TxStatus.TIMEOUT:
        return TxOutcome.TIMEOUT
    if status is TxStatus.CANCELLED:
        return TxOutcome.CANCELLED
    return TxOutcome.ERROR


def _preflight_step_key(path: str) -> str:
    if "[" in path and "]" in path:
        inner = path.split("[", 1)[1].split("]", 1)[0]
        return inner or path
    return path


def _merge_service_preflight_issues(issues: list[Issue]) -> tuple[Issue, ...]:
    static_expr_codes = {i.code for i in issues if i.code.startswith("expr.error")}
    seen: set[tuple[object, ...]] = set()
    out: list[Issue] = []
    for item in issues:
        skey = _preflight_step_key(item.path)
        if item.code == "program.error.expression":
            reason = str(dict(item.args).get("reason", ""))
            if reason.startswith("expr.error") and reason in static_expr_codes:
                continue
        if item.code == "experiment.value_range":
            marker: tuple[object, ...] = (
                item.code,
                skey,
                str(dict(item.args).get("field", "")),
            )
        else:
            marker = (item.code, skey, tuple(item.args))
        if marker not in seen:
            seen.add(marker)
            out.append(item)
    return tuple(out)


@runtime_checkable
class _FrameSubscribable(Protocol):
    def subscribe_frames(self, listener: Callable[[object], None]) -> Callable[[], None]: ...


class ProgramService:
    """Drives one run on the GUI thread through ``Clock``/``Timer``/``SessionHandle``."""

    def __init__(
        self,
        clock: Clock,
        timer: Timer,
        *,
        listener: Callable[[Action], None] | None = None,
    ) -> None:
        self._clock = clock
        self._timer = timer
        self._listener = listener
        self._runner: ProgramRunner | None = None
        self._handles: dict[str, SessionHandle] = {}
        self._pin_objs: dict[str, object] = {}
        self._inbox: SimpleQueue[tuple[int, TransactionHandle]] = SimpleQueue()
        self._active_txs: dict[int, tuple[str, TransactionHandle]] = {}
        self._period_timer: TimerHandle | None = None
        self._done_action: Done | None = None
        self._bmap: dict[str, str] = {}
        self._frame_inbox: SimpleQueue[FrameEvent] = SimpleQueue()
        self._unsubscribes: list[Callable[[], None]] = []
        self.preflight_issues: tuple[Issue, ...] = ()
        self._released_handle_ids: set[int] = set()

    @property
    def runner(self) -> ProgramRunner | None:
        return self._runner

    @property
    def state(self) -> RunState:
        return self._runner.state if self._runner is not None else RunState.IDLE

    @property
    def done(self) -> Done | None:
        return self._done_action

    def start(
        self,
        document: ExperimentDocument,
        bindings: Mapping[str, str] | Iterable[RoleBinding],
        handles: Mapping[str, SessionHandle],
    ) -> None:
        """Pin protocol snapshots once, start the runner on GUI thread, arm timers."""
        if self._runner is not None and self._runner.state is not RunState.FINISHED:
            raise RuntimeError("a program run is already active")
        bmap = normalize_bindings(bindings)
        self._bmap = dict(bmap)
        self._handles = self._normalize_handles(handles, bmap)
        self._released_handle_ids = set()
        self._drain_frame_queue_only()
        self._clear_unsubscribes()
        pin_objs = {sid: h.protocol() for sid, h in self._handles.items()}
        pins = {sid: pin_from_snapshot(obj) for sid, obj in pin_objs.items()}
        now = self._clock.monotonic_ns()
        issues: list[Issue] = list(runner_preflight(document, bmap, pins))
        proto_timeouts: dict[str, int | None] = {}
        for rid, sid in bmap.items():
            p = pins.get(sid)
            if p is not None:
                proto_timeouts[rid] = p.default_timeout_ms
        for item in validate_static(document, protocol_timeouts=proto_timeouts):
            if item.level is not Level.ERROR:
                continue
            # Programmatic drafts have app_version="" (file docs carry writer app.version).
            if (
                not document.app_version
                and item.path == "app.version"
                and dict(item.args).get("kind") == "app_version"
            ):
                continue
            issues.append(item)
        combined = list(_merge_service_preflight_issues(issues))
        if combined:
            self.preflight_issues = tuple(combined)
            self._release_handles()
            raise RunnerPreflightError(tuple(combined))
        try:
            runner = ProgramRunner.start(document, pins, now, bindings=bmap)
            self._pin_objs = pin_objs
            self._runner = runner
            self._done_action = None
            self.preflight_issues = ()
            self._subscribe_frames()
            self._flush()
        except Exception:
            self._release_handles()
            raise

    def update_pending_params(self, document: ExperimentDocument) -> bool:
        """Apply updated ``Send`` parameter values to pending steps of a paused run.

        Validation runs on the whole candidate document before any runner state is
        mutated; on failure ``preflight_issues`` carries the errors and run stays paused.
        """
        runner = self._runner
        if runner is None or runner.state is not RunState.PAUSED:
            return False
        pins = self._pin_objs
        pin_models = {sid: pin_from_snapshot(obj) for sid, obj in pins.items()}
        proto_timeouts: dict[str, int | None] = {}
        for rid, sid in self._bmap.items():
            p = pin_models.get(sid)
            if p is not None:
                proto_timeouts[rid] = p.default_timeout_ms
        issues: list[Issue] = list(runner_preflight(document, self._bmap, pin_models))
        for item in validate_static(document, protocol_timeouts=proto_timeouts):
            if item.level is not Level.ERROR:
                continue
            if (
                not document.app_version
                and item.path == "app.version"
                and dict(item.args).get("kind") == "app_version"
            ):
                continue
            issues.append(item)
        combined = list(_merge_service_preflight_issues(issues))
        if combined:
            self.preflight_issues = tuple(combined)
            return False
        specs = {s.id: s.send for s in document.all_steps() if isinstance(s, SendStep)}
        if specs and not runner.update_pending_params(specs):
            return False
        self.preflight_issues = ()
        return True

    def on_event(self, event: RunEvent) -> None:
        """Deliver an operator/run event on the GUI thread (pause, stop, prompt, hold...)."""
        runner = self._require_runner()
        runner.on_event(event)
        self._flush()

    def _local_stop_command(self) -> RunEvent:
        from protobench.domain.program.runner import StopCommand

        return StopCommand(self._clock.monotonic_ns())

    def close(self) -> None:
        """Bounded non-blocking close: request stop with cleanup; abandon active timers.

        Never blocks or sleeps. If still running program steps, initiates a graceful
        stop (emergency cancel of pending program transactions via runner actions) and
        runs cleanup via timers; a finished run simply releases its timer handle.
        """
        if self._runner is not None and self._runner.state is not RunState.FINISHED:
            self.on_event(self._local_stop_command())
        self._cancel_period_timer()
        if self._runner is None or self._runner.state is RunState.FINISHED:
            self._release_handles()

    def _require_runner(self) -> ProgramRunner:
        if self._runner is None:
            raise RuntimeError("program service has not been started")
        return self._runner

    @staticmethod
    def _normalize_handles(
        handles: Mapping[str, SessionHandle], bmap: Mapping[str, str]
    ) -> dict[str, SessionHandle]:
        """Map ``session_id -> SessionHandle`` from session-keyed or role-keyed input.

        Two roles sharing one session resolve to the same handle under one session key,
        so the handle is never clobbered and is released once at run end.
        """
        out: dict[str, SessionHandle] = {}
        for rid, sid in bmap.items():
            handle = handles.get(sid)
            if handle is None:
                handle = handles.get(rid)
            if handle is not None:
                out.setdefault(sid, handle)
        for key, handle in handles.items():
            if key in bmap.values():
                out.setdefault(key, handle)
        return out

    def _clear_unsubscribes(self) -> None:
        subs, self._unsubscribes = self._unsubscribes, []
        for unsub in subs:
            with suppress(Exception):
                unsub()

    def _subscribe_frames(self) -> None:
        self._clear_unsubscribes()
        seen: set[int] = set()
        for handle in self._handles.values():
            if id(handle) in seen:
                continue
            seen.add(id(handle))
            if isinstance(handle, _FrameSubscribable):
                sid = handle.session_id

                def _on_frame(ev: object, _sid: str = sid) -> None:
                    self._on_raw_frame(_sid, ev)

                self._unsubscribes.append(handle.subscribe_frames(_on_frame))

    def _on_raw_frame(self, session_id: str, ev: object) -> None:
        """Session ``Frame`` listener (may be called from session drain thread): enqueue only."""
        if not isinstance(ev, Frame) or ev.matched_tx_id is not None:
            return
        recv = ev.received
        command = ""
        if recv is not None and isinstance(recv.command_id, str) and recv.command_id:
            command = recv.command_id
        else:
            command = self._match_command_id_by_code(session_id, ev.data)
        if not command:
            return
        values: dict[str, Value] = {}
        if recv is not None:
            values = {bv.id: bv.value for bv in recv.values if bv.field}
        t_ns = ev.t_ns
        if recv is not None and recv.t_ns > 0:
            t_ns = recv.t_ns
        if t_ns <= 0:
            t_ns = self._clock.monotonic_ns()
        roles = sorted(r for r, sid in self._bmap.items() if sid == session_id)
        role = roles[0] if len(roles) == 1 else ""
        self._frame_inbox.put(
            FrameEvent(
                session_id=session_id,
                command=command,
                values=values,
                at_ns=t_ns,
                role=role,
            )
        )
        self._timer.call_at(self._clock.monotonic_ns(), self._on_drain_timer)

    def _match_command_id_by_code(self, session_id: str, data: bytes) -> str:
        proto = self._pin_objs.get(session_id)
        if not isinstance(proto, ProtocolSpec) or not data:
            return ""
        matches = [c for c in proto.commands if c.code and data.startswith(c.code)]
        if not matches:
            return ""
        non_request = [c for c in matches if c.direction != "request"]
        return (non_request[0] if non_request else matches[0]).id

    def _drain_frame_queue_only(self) -> None:
        while True:
            try:
                self._frame_inbox.get_nowait()
            except Empty:
                return

    def _drain_frames_into_runner(self, runner: ProgramRunner) -> None:
        while True:
            try:
                fe = self._frame_inbox.get_nowait()
            except Empty:
                break
            if runner.state is RunState.FINISHED:
                continue
            runner.on_event(fe)

    def _release_handles(self) -> None:
        self._clear_unsubscribes()
        for handle in list(self._handles.values()):
            key = id(handle)
            if key in self._released_handle_ids:
                continue
            self._released_handle_ids.add(key)
            handle.release()

    def _cancel_period_timer(self) -> None:
        handle = self._period_timer
        if handle is not None:
            handle.cancel()
            self._period_timer = None

    def _arm_timer(self) -> None:
        self._cancel_period_timer()
        runner = self._runner
        if runner is None or runner.state in (RunState.FINISHED, RunState.IDLE):
            return
        target = runner.next_timer_ns()
        if target is not None:
            self._period_timer = self._timer.call_at(target, self._on_period_timer)

    def _on_period_timer(self) -> None:
        self._period_timer = None
        self._drain_inbox_events()
        runner = self._runner
        if runner is not None and runner.state is not RunState.FINISHED:
            runner.on_event(TimerEvent(self._clock.monotonic_ns()))
            self._flush()

    def _on_drain_timer(self) -> None:
        self._drain_inbox_events()
        if self._runner is not None:
            self._flush()

    def _drain_inbox_events(self) -> None:
        runner = self._runner
        if runner is None:
            return
        while True:
            try:
                request_id, tx = self._inbox.get_nowait()
            except Empty:
                break
            self._active_txs.pop(request_id, None)
            if runner.state is RunState.FINISHED:
                continue
            runner.on_event(
                TxDoneEvent(
                    request_id,
                    _to_outcome(tx.status),
                    at_ns=self._clock.monotonic_ns(),
                    values=dict(tx.values),
                    error="",
                    sent_at_ns=self._stamp_of(tx, "sent_at_ns"),
                    received_at_ns=self._stamp_of(tx, "received_at_ns"),
                )
            )
        self._drain_frames_into_runner(runner)

    @staticmethod
    def _stamp_of(tx: TransactionHandle, name: str) -> int | None:
        raw = getattr(tx, name, None)
        if callable(raw):
            raw = raw()
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        return None

    def _enqueue_tx(self, request_id: int, tx: TransactionHandle) -> None:
        """Called by ``tx.on_done`` (GUI or worker thread); never touches the runner."""
        self._inbox.put((request_id, tx))
        self._timer.call_at(self._clock.monotonic_ns(), self._on_drain_timer)

    def _flush(self) -> None:
        """Execute runner actions and arm the next program timer (GUI thread only)."""
        runner = self._require_runner()
        deferred: list[TxDoneEvent] = []
        guard = 0
        while True:
            actions = runner.next_actions()
            if not actions and not deferred:
                break
            guard += 1
            if guard > 10_000:
                raise RuntimeError("program action drain did not quiesce")
            for action in actions:
                if self._listener is not None:
                    self._listener(action)
                self._execute_action(action, deferred)
            for event in deferred:
                runner.on_event(event)
            deferred.clear()
        self._arm_timer()

    def _execute_action(self, action: Action, deferred: list[TxDoneEvent]) -> None:
        if isinstance(action, SendAt):
            self._execute_send(action, deferred)
        elif isinstance(action, Cancel):
            self._execute_cancel(action)
        elif isinstance(action, Done):
            self._done_action = action
            for _sid, tx in list(self._active_txs.values()):
                tx.cancel()
            self._active_txs.clear()
            self._cancel_period_timer()
            self._release_handles()

    def _execute_cancel(self, action: Cancel) -> None:
        for request_id, (sid, tx) in list(self._active_txs.items()):
            if sid != action.session_id:
                continue
            if action.request_id is None or action.request_id == request_id:
                self._active_txs.pop(request_id, None)
                tx.cancel()

    def _make_done_cb(
        self, request_id: int, tx: TransactionHandle
    ) -> Callable[[TransactionHandle], None]:
        def _done_cb(_done: TransactionHandle) -> None:
            self._enqueue_tx(request_id, tx)

        return _done_cb

    def _execute_send(self, action: SendAt, deferred: list[TxDoneEvent]) -> None:
        handle = self._handles.get(action.session_id)
        now = self._clock.monotonic_ns()
        if handle is None:
            deferred.append(
                TxDoneEvent(action.request_id, TxOutcome.ERROR, at_ns=now, error="missing_session")
            )
            return
        try:
            override = overrides_from_tree(action.override)
            tx = handle.send(
                action.command_id,
                action.params,
                at_ns=action.at_ns,
                timeout_ms=action.timeout_ms,
                expect_response=action.expect_response,
                override=override,
                snapshot=self._pin_objs.get(action.session_id),
            )
        except Exception as exc:
            deferred.append(
                TxDoneEvent(action.request_id, TxOutcome.ERROR, at_ns=now, error=str(exc))
            )
            return
        self._active_txs[action.request_id] = (action.session_id, tx)
        tx.on_done(self._make_done_cb(action.request_id, tx))
