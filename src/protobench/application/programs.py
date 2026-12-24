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
from queue import Empty, SimpleQueue
from time import perf_counter_ns
from typing import cast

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
from protobench.domain.transport import TxStatus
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
        self._handles = dict(handles)
        self._released_handle_ids = set()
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
        seen: set[tuple[str, tuple[tuple[str, str], ...], str]] = set()
        combined: list[Issue] = []
        for item in issues:
            marker = (item.code, item.args, item.path)
            if marker not in seen:
                seen.add(marker)
                combined.append(item)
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
        seen: set[tuple[str, tuple[tuple[str, str], ...], str]] = set()
        combined: list[Issue] = []
        for item in issues:
            marker = (item.code, item.args, item.path)
            if marker not in seen:
                seen.add(marker)
                combined.append(item)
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

    def _release_handles(self) -> None:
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
                )
            )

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
