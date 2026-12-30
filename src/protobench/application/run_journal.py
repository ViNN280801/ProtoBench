"""Adapt live program sessions to the independent run journal."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast

from protobench.application.i18n.translator import Translator
from protobench.application.ports import Clock, SessionHandle, Timer, TimerHandle, TransactionHandle
from protobench.application.programs import ProgramService
from protobench.application.series_store import SampleSink, SeriesStore
from protobench.domain.sample_block import SampleWindow
from protobench.domain.expr import Value
from protobench.domain.model.experiment import ExperimentDocument, RoleBinding
from protobench.domain.model.experiment import Series as ExperimentSeries, SeriesSource
from protobench.domain.model.protocol import Overrides
from protobench.domain.program.runner import (
    Action,
    Done,
    HoldDecisionEvent,
    Log,
    Prompt,
    PromptAnswerEvent,
    Record,
    RunEvent,
    RunState,
    SendAt,
    StopCommand,
    TimerEvent,
    ProgramRunner,
    normalize_bindings,
    pin_from_snapshot,
)
from protobench.domain.transport import TxStatus
from protobench.domain.validation import Issue
from protobench_storage.atomic import atomic_write_bytes, fsync_directory
from protobench_storage.journal import (
    CSV_DELIMITERS,
    DEFAULT_FLUSH_INTERVAL_S,
    JOURNAL_ISSUE_CODES,
    BindingSnapshot,
    JournalHeader,
    SeriesKey,
    SeriesMeta,
    experiment_digest,
    make_row_record,
    to_series_float,
    validate_run_id,
)
from protobench_storage.journal_writer import (
    JournalStats,
    RunJournalWriter,
    enum_text as _enum_text,
    error_code_text as error_code_text,
    error_errno as error_errno,
    new_run_id,
)

__all__ = [
    "CSV_DELIMITERS",
    "DEFAULT_FLUSH_INTERVAL_S",
    "JOURNAL_ISSUE_CODES",
    "RunJournalWriter",
    "JournalStats",
    "atomic_write_bytes",
    "fsync_directory",
    "new_run_id",
    "build_header",
    "JournaledProgramService",
    "format_journal_issue",
]


def format_journal_issue(translator: Translator, problem: Issue) -> str:
    """Render a journal ``Issue`` through the runtime translator."""
    return translator.t(problem.code, **problem.arguments())


def _channel_summary(h: SessionHandle | None, sid: str, overrides: Mapping[str, str]) -> str:
    if sid in overrides:
        return overrides[sid]
    if h is None:
        return sid
    fn = getattr(h, "title", None)
    if callable(fn):
        try:
            val: object = fn()
        except Exception:
            val = None
        if isinstance(val, str) and val:
            return val
    return sid


def build_header(
    run_id: str,
    document: ExperimentDocument,
    bindings: Mapping[str, str] | Iterable[RoleBinding],
    handles: Mapping[str, SessionHandle],
    *,
    clock: Clock,
    wall_clock_ns: Callable[[], int] = time.time_ns,
    channel_summaries: Mapping[str, str] | None = None,
) -> JournalHeader:
    """Build the journal header: snapshot+digest, bindings, clock anchor, series."""
    validate_run_id(run_id)
    snapshots = snapshot_bindings(document, bindings, handles, channel_summaries)
    return header_from_snapshots(
        run_id, document, snapshots, clock=clock, wall_clock_ns=wall_clock_ns
    )


def snapshot_bindings(
    document: ExperimentDocument,
    bindings: Mapping[str, str] | Iterable[RoleBinding],
    handles: Mapping[str, SessionHandle],
    channel_summaries: Mapping[str, str] | None = None,
) -> dict[str, BindingSnapshot]:
    """Read session handles on their owning thread before dispatching file work."""
    bmap = normalize_bindings(bindings)
    summaries = dict(channel_summaries or {})
    bsnaps: dict[str, BindingSnapshot] = {}
    for rid, sid in sorted(bmap.items()):
        role_obj = document.role(rid)
        profile = role_obj.profile if role_obj is not None else ""
        pref = role_obj.protocol if role_obj is not None else None
        pid = pref.id if pref is not None else ""
        pver_ref = pref.version if pref is not None else ""
        pdig_ref = pref.digest if pref is not None else ""
        h = handles.get(sid)
        pver, pdig = pver_ref, pdig_ref
        if h is not None:
            pin = pin_from_snapshot(h.protocol())
            if not pver:
                pver = str(pin.version)
            if not pdig:
                pdig = pin.digest
        bsnaps[rid] = BindingSnapshot(
            session_id=sid,
            profile=profile,
            channel_summary=_channel_summary(h, sid, summaries),
            protocol_id=pid,
            protocol_version=pver,
            protocol_digest=pdig,
        )
    return bsnaps


def header_from_snapshots(
    run_id: str,
    document: ExperimentDocument,
    bsnaps: Mapping[str, BindingSnapshot],
    *,
    clock: Clock,
    wall_clock_ns: Callable[[], int] = time.time_ns,
) -> JournalHeader:
    """Serialize and digest a document without touching live sessions."""
    t0 = clock.monotonic_ns()
    wall = wall_clock_ns()
    snap = cast("dict[str, object]", document.to_tree())
    smetas = tuple(
        SeriesMeta(
            id=s.id,
            title=s.title,
            unit=s.unit,
            source_role=s.source.role if s.source is not None else "",
            source_command=s.source.command if s.source is not None else "",
            source_field=s.source.field if s.source is not None else "",
        )
        for s in document.series
    )
    method = document.alignment.method
    align = method.value if method is not None else ""
    return JournalHeader(
        run_id=run_id,
        t0_mono_ns=t0,
        started_wall_ns=wall,
        experiment_snapshot=snap,
        experiment_digest=experiment_digest(snap),
        bindings=bsnaps,
        series=smetas,
        clock_name="perf_counter_ns",
        alignment_method=align,
        time_scale=1.0,
    )


@dataclass(frozen=True, slots=True)
class _SendHint:
    role: str
    step_id: str
    command_id: str
    at_ns: int | None


def _event_at_ns(event: object) -> int | None:
    val: object = getattr(event, "at_ns", None)
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _channel_time(
    tx: TransactionHandle, name: str, earliest: int, latest: int, fallback: int
) -> int:
    """Accept timestamps in the same monotonic interval as the transaction."""
    raw = getattr(tx, name, None)
    if callable(raw):
        raw = raw()
    if isinstance(raw, int) and not isinstance(raw, bool) and earliest <= raw <= latest:
        return raw
    return fallback


class _JournaledTransactionHandle:
    """Wraps a ``TransactionHandle`` to journal outcomes without touching runner."""

    def __init__(
        self,
        inner: TransactionHandle,
        *,
        session_id: str,
        command_id: str,
        hint: _SendHint,
        t_tx_ns: int,
        on_complete: Callable[["_JournaledTransactionHandle", _SendHint, int, int], None],
    ) -> None:
        self._inner = inner
        self.session_id = session_id
        self.command_id = command_id
        self.hint = hint
        self.response_times: tuple[int, int] | None = None
        self._t_tx_ns = t_tx_ns
        self._on_complete = on_complete
        self._reg_lock = threading.Lock()
        self._cbs: list[Callable[[TransactionHandle], None]] = []
        self._registered = False
        self._completed = False

    @property
    def tx_id(self) -> int:
        return self._inner.tx_id

    @property
    def status(self) -> TxStatus:
        return self._inner.status

    @property
    def values(self) -> Mapping[str, Value]:
        return self._inner.values

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        with self._reg_lock:
            if self._completed:
                already_done = True
            else:
                already_done = False
                self._cbs.append(cb)
                if self._registered:
                    return
                self._registered = True
        if already_done:
            cb(self)
            return
        self._inner.on_done(self._on_inner_done)

    def _on_inner_done(self, _done: TransactionHandle) -> None:
        with self._reg_lock:
            if self._completed:
                return
            self._completed = True
            cbs = list(self._cbs)
        self._on_complete(self, self.hint, self._t_tx_ns, 0)
        for cb in cbs:
            cb(self)

    def cancel(self) -> None:
        self._inner.cancel()

    def __getattr__(self, name: str) -> Any:
        try:
            inner = self.__dict__["_inner"]
        except KeyError:
            raise AttributeError(name) from None
        return getattr(inner, name)


class _JournaledSessionHandle:
    def __init__(
        self,
        inner: SessionHandle,
        *,
        clock: Clock,
        pop_hint: Callable[[str, str, int | None], _SendHint],
        on_complete: Callable[["_JournaledTransactionHandle", _SendHint, int, int], None],
    ) -> None:
        self.session_id = inner.session_id
        self._inner = inner
        self._clock = clock
        self._pop_hint = pop_hint
        self._on_complete_cb = on_complete

    def protocol(self) -> object:
        return self._inner.protocol()

    def release(self) -> None:
        self._inner.release()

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
        hint = self._pop_hint(self.session_id, command_id, at_ns)
        t_tx_ns = self._clock.monotonic_ns()
        inner_tx = self._inner.send(
            command_id,
            params,
            at_ns=at_ns,
            timeout_ms=timeout_ms,
            expect_response=expect_response,
            override=override,
            snapshot=snapshot,
        )
        return _JournaledTransactionHandle(
            inner_tx,
            session_id=self.session_id,
            command_id=command_id,
            hint=hint,
            t_tx_ns=t_tx_ns,
            on_complete=self._on_complete_cb,
        )

    def subscribe_state(self, listener: Callable[[str], None]) -> Callable[[], None]:
        sub = getattr(self._inner, "subscribe_state", None)
        if not callable(sub):
            return lambda: None
        return cast("Callable[[], None]", sub(listener))

    def subscribe_frames(self, listener: Callable[[object], None]) -> Callable[[], None]:
        sub = getattr(self._inner, "subscribe_frames", None)
        if not callable(sub):
            return lambda: None
        return cast("Callable[[], None]", sub(listener))

    def __getattr__(self, name: str) -> Any:
        try:
            inner = self.__dict__["_inner"]
        except KeyError:
            raise AttributeError(name) from None
        return getattr(inner, name)


class _TimerHook:
    def __init__(self, inner: Timer, after_turn: Callable[[], None]) -> None:
        self._inner = inner
        self._after_turn = after_turn

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        def _wrapped() -> None:
            try:
                cb()
            finally:
                self._after_turn()

        return self._inner.call_at(t_ns, _wrapped)


_RUNNER_SKIP_KINDS = frozenset({"tx", "record", "done", "log"})


class SampleRecorder(Protocol):
    """Nonblocking long-format sample writer with per-sample metadata."""

    def record_sample(
        self,
        key: SeriesKey,
        t_ns: int,
        value: float,
        *,
        unit: str,
        role: str,
        row_id: int | None,
        step_id: str,
        t_tx_ns: int | None,
        t_rx_ns: int | None,
    ) -> bool: ...

    def set_error_handler(self, cb: Callable[[], None] | None) -> None: ...


class JournaledProgramService:
    """Record actions emitted by the program service.

    Public surface mirrors ``ProgramService.start`` / ``on_event`` / ``close`` and
    ``state`` / ``done`` / ``runner`` / ``preflight_issues``. Runner callbacks run on the
    driving thread. Worker callbacks log exchanges. Only replies accepted by the
    runner contribute samples, before the driver processes Record and Done actions.
    ``finish_timeout_s`` (default 0.5 s) caps how long ``Done``
    handling can wait for journal final fsync + manifest commit on the driving thread.
    """

    def __init__(
        self,
        clock: Clock,
        timer: Timer,
        journal: RunJournalWriter,
        *,
        series_store: SeriesStore | None = None,
        sample_sink: SampleSink | None = None,
        recorder: SampleRecorder | None = None,
        listener: Callable[[Action], None] | None = None,
        close_journal_on_done: bool = True,
        finish_timeout_s: float = 0.5,
    ) -> None:
        self._clock = clock
        self._journal = journal
        self._series_store = series_store
        self._sample_sink = sample_sink
        self._recorder = recorder
        self._listener = listener
        self._close_journal = close_journal_on_done
        self._finish_timeout_s = finish_timeout_s
        self._lock = threading.Lock()
        self._sample_times: dict[str, int] = {}
        self._send_hints: dict[str, deque[_SendHint]] = {}
        self._series_by_id: dict[str, ExperimentSeries] = {}
        self._windows: dict[str, SampleWindow] = {}
        self._field_series: dict[tuple[str, str], list[ExperimentSeries]] = {}
        self._last_runner_seq = -1
        self._stop_on_error_sent = False
        self._timer = timer
        self._timer_hook = _TimerHook(timer, self._after_driver_turn)
        self._service = ProgramService(
            clock, self._timer_hook, listener=self._on_action, on_answer=self._on_answer
        )
        self._service.session_handle_wrapper = self.wrap_session_handle
        journal.set_error_handler(self._on_journal_error)
        if recorder is not None:
            recorder.set_error_handler(self._on_journal_error)

    @property
    def journal(self) -> RunJournalWriter:
        return self._journal

    @property
    def service(self) -> ProgramService:
        return self._service

    def update_pending_params(self, document: ExperimentDocument) -> bool:
        """Delegate paused pending-parameter updates to the wrapped service."""
        return self._service.update_pending_params(document)

    @property
    def state(self) -> RunState:
        return self._service.state

    @property
    def done(self) -> Done | None:
        return self._service.done

    @property
    def runner(self) -> ProgramRunner | None:
        return self._service.runner

    @property
    def preflight_issues(self) -> tuple[Issue, ...]:
        return self._service.preflight_issues

    @property
    def journal_failed(self) -> bool:
        return self._journal.stats.error is not None

    def start(
        self,
        document: ExperimentDocument,
        bindings: Mapping[str, str] | Iterable[RoleBinding],
        handles: Mapping[str, SessionHandle],
    ) -> None:
        if self._service.runner is not None and self._service.state is not RunState.FINISHED:
            raise RuntimeError("a program run is already active")
        bmap = normalize_bindings(bindings)
        field_map: dict[tuple[str, str], list[ExperimentSeries]] = {}
        for s in document.series:
            if s.source is not None and not s.expression:
                field_map.setdefault((s.source.role, s.source.command), []).append(s)
        with self._lock:
            prev = (
                self._series_by_id,
                self._field_series,
                self._windows,
                self._send_hints,
                self._sample_times,
                self._last_runner_seq,
                self._stop_on_error_sent,
            )
            self._series_by_id = {s.id: s for s in document.series}
            self._field_series = field_map
            self._windows = {
                s.id: SampleWindow(s.source.counted_csv, self._journal.header.t0_mono_ns)
                for s in document.series
                if s.source is not None and s.source.counted_csv
            }
            self._send_hints = {}
            self._sample_times = {}
            self._last_runner_seq = -1
            self._stop_on_error_sent = False
        wrapped = {sid: self.wrap_session_handle(h) for sid, h in handles.items()}
        try:
            self._service.start(document, bmap, wrapped)
        except BaseException:
            with self._lock:
                (
                    self._series_by_id,
                    self._field_series,
                    self._windows,
                    self._send_hints,
                    self._sample_times,
                    self._last_runner_seq,
                    self._stop_on_error_sent,
                ) = prev
            raise
        self._after_driver_turn()

    def wrap_session_handle(self, handle: SessionHandle) -> SessionHandle:
        if isinstance(handle, _JournaledSessionHandle):
            return handle
        return _JournaledSessionHandle(
            handle,
            clock=self._clock,
            pop_hint=self._pop_send_hint,
            on_complete=self._on_tx_complete,
        )

    def rebind_role(
        self,
        role_id: str,
        session_id: str,
        handle: SessionHandle,
        *,
        retry: bool = True,
    ) -> tuple[bool, list[Issue]]:
        wrapped = self.wrap_session_handle(handle)
        ok, issues = self._service.rebind_role(role_id, session_id, wrapped, retry=retry)
        self._after_driver_turn()
        return ok, issues

    def pump(self) -> None:
        try:
            self._service.pump()
        finally:
            self._after_driver_turn()

    def reconnect_session_for_role(self, role_id: str) -> bool:
        try:
            return self._service.reconnect_session_for_role(role_id)
        finally:
            self._after_driver_turn()

    def __getattr__(self, name: str) -> Any:
        service = self.__dict__.get("_service")
        if service is None:
            raise AttributeError(name)
        attr = getattr(service, name)
        if not callable(attr):
            return attr

        def _delegated(*args: Any, **kwargs: Any) -> Any:
            try:
                return attr(*args, **kwargs)
            finally:
                self._after_driver_turn()

        return _delegated

    def on_event(self, event: RunEvent) -> None:
        self._record_operator_event(event)
        try:
            self._service.on_event(event)
        finally:
            self._after_driver_turn()

    def close(self) -> None:
        """Bounded non-blocking stop request via ``ProgramService.close``."""
        try:
            self._service.close()
        finally:
            self._after_driver_turn()

    def _record_operator_event(self, event: RunEvent) -> None:
        name = type(event).__name__
        data: dict[str, object] = {"action": name}
        if isinstance(event, HoldDecisionEvent):
            data["choice"] = _enum_text(event.choice)
        elif isinstance(event, PromptAnswerEvent):
            data["prompt_id"] = event.prompt_id
            data["value"] = event.value
        elif isinstance(event, TimerEvent):
            return
        self._journal.record_event("operator", data, t_mono_ns=_event_at_ns(event))

    def _after_driver_turn(self) -> None:
        self._sync_runner()

    def _sync_runner(self) -> None:
        runner = self._service.runner
        if runner is None:
            return
        entries = runner.journal
        header_t0 = self._journal.header.t0_mono_ns
        runner_t0_raw: object = getattr(runner, "_t0_ns", header_t0)
        runner_t0 = (
            runner_t0_raw
            if isinstance(runner_t0_raw, int) and not isinstance(runner_t0_raw, bool)
            else header_t0
        )
        origin_shift = runner_t0 - header_t0
        for entry in entries:
            if entry.seq <= self._last_runner_seq:
                continue
            self._last_runner_seq = entry.seq
            kind = entry.kind
            if kind in _RUNNER_SKIP_KINDS:
                continue
            r_ns = entry.run_ns + origin_shift
            data = {
                "runner_kind": kind,
                "detail": entry.detail,
                "step_id": entry.step_id,
                "role": entry.role,
                "runner_seq": entry.seq,
            }
            if kind == "state":
                self._journal.record_event("state", {**data, "state": entry.detail}, run_ns=r_ns)
            elif kind == "step":
                self._journal.record_event("step", data, run_ns=r_ns)
            elif kind == "overrun":
                self._journal.record_event("overrun", data, run_ns=r_ns)
            elif kind == "skew":
                self._journal.record_event("skew", data, run_ns=r_ns)
            elif kind in ("answer", "prompt"):
                self._journal.record_event("operator", data, run_ns=r_ns)
            elif kind.startswith("cleanup") or "clean" in kind:
                self._journal.record_event("cleanup", data, run_ns=r_ns)
            else:
                self._journal.record_event("event", data, run_ns=r_ns)
        ack = getattr(runner, "acknowledge_journal", None)
        if callable(ack):
            ack(self._last_runner_seq)

    def _pop_send_hint(self, session_id: str, command_id: str, at_ns: int | None) -> _SendHint:
        with self._lock:
            dq = self._send_hints.get(session_id)
            if dq:
                hint = dq.popleft()
                if not dq:
                    self._send_hints.pop(session_id, None)
                return hint
        return _SendHint("", "", command_id, at_ns)

    def _on_action(self, action: Action) -> None:
        if isinstance(action, SendAt):
            hint = _SendHint(action.role, action.step_id, action.command_id, action.at_ns)
            with self._lock:
                self._send_hints.setdefault(action.session_id, deque()).append(hint)
            if action.is_cleanup:
                self._journal.record_event(
                    "cleanup",
                    {
                        "phase": "send",
                        "role": action.role,
                        "step_id": action.step_id,
                        "command_id": action.command_id,
                        "session_id": action.session_id,
                    },
                    t_mono_ns=self._clock.monotonic_ns(),
                )
        elif isinstance(action, Record):
            self._handle_record(action)
        elif isinstance(action, Log):
            self._journal.record_event(
                "log",
                {
                    "message": action.message,
                    "step_id": action.step_id,
                    "issue_code": action.issue.code if action.issue is not None else "",
                    "level": _enum_text(action.issue.level) if action.issue is not None else "",
                    "args": dict(action.issue.args) if action.issue is not None else {},
                },
                t_mono_ns=action.at_ns,
            )
        elif isinstance(action, Prompt):
            self._journal.record_event(
                "operator",
                {
                    "action": "prompt",
                    "prompt_id": action.prompt_id,
                    "step_id": action.step_id,
                    "message": action.message,
                    "mode": _enum_text(action.mode),
                    "variable": action.variable,
                    "timeout_ms": action.timeout_ms,
                },
                t_mono_ns=self._clock.monotonic_ns(),
            )
        elif isinstance(action, Done):
            self._handle_done(action)
        if self._listener is not None:
            self._listener(action)

    def _sample_time_for(self, sid: str, default: int) -> int:
        with self._lock:
            return self._sample_times.get(sid, default)

    def _handle_record(self, action: Record) -> None:
        row_id = self._journal.next_row_id()
        t0 = self._journal.header.t0_mono_ns
        times: dict[str, int | None] = {}
        for sid in action.series:
            times[sid] = self._sample_time_for(sid, action.at_ns)
        row = make_row_record(row_id, action.at_ns, action.step_id, action.values, times, t0)
        self._journal.record_row(row)
        with self._lock:
            series_map = dict(self._series_by_id)
        for sid in action.series:
            smeta = series_map.get(sid)
            is_field = smeta is not None and smeta.source is not None and not smeta.expression
            fv = to_series_float(action.values.get(sid))
            if not is_field and fv is not None:
                key = (self._journal.run_id, sid)
                unit = smeta.unit if smeta is not None else ""
                self._emit_sample(
                    key,
                    action.at_ns,
                    fv,
                    unit=unit,
                    role="",
                    row_id=row_id,
                    step_id=action.step_id,
                    t_tx_ns=action.at_ns,
                    t_rx_ns=action.at_ns,
                )

    def _handle_done(self, action: Done) -> None:
        self._sync_runner()
        with self._lock:
            self._send_hints.clear()
        if self._close_journal:
            self._journal.finish(
                action.outcome.value,
                verdicts={k: _enum_text(v) for k, v in action.verdicts.items()},
                error_code=action.error.code if action.error is not None else "",
                at_ns=action.at_ns,
                timeout_s=self._finish_timeout_s,
            )

    def _emit_sample(
        self,
        key: SeriesKey,
        t_ns: int,
        value: float,
        *,
        unit: str,
        role: str,
        session_id: str = "",
        tx_id: int | None = None,
        t_tx_ns: int | None = None,
        t_rx_ns: int | None = None,
        row_id: int | None = None,
        step_id: str = "",
    ) -> None:
        if self._series_store is not None:
            self._series_store.append(key, t_ns, value)
        elif self._sample_sink is not None:
            self._sample_sink.append(key, t_ns, value)
        if self._recorder is not None:
            self._recorder.record_sample(
                key,
                t_ns,
                value,
                unit=unit,
                role=role,
                row_id=row_id,
                step_id=step_id,
                t_tx_ns=t_tx_ns,
                t_rx_ns=t_rx_ns,
            )
        self._journal.record_sample(
            key,
            t_ns,
            value,
            unit=unit,
            role=role,
            session_id=session_id,
            tx_id=tx_id,
            t_tx_ns=t_tx_ns,
            t_rx_ns=t_rx_ns,
            row_id=row_id,
            step_id=step_id,
        )

    def incomplete_window(self) -> tuple[str, int, int] | None:
        with self._lock:
            for name, window in self._windows.items():
                if window.received != window.spec.samples:
                    return name, window.received, window.spec.samples
        return None

    def _on_tx_complete(
        self, tx: _JournaledTransactionHandle, hint: _SendHint, t_tx_ns: int, _unused: int
    ) -> None:
        """Runs on inner callback thread: NO file I/O and NO runner access."""
        callback_ns = self._clock.monotonic_ns()
        t_tx_ns = _channel_time(tx, "sent_at_ns", t_tx_ns, callback_ns, t_tx_ns)
        t_rx_ns = _channel_time(tx, "received_at_ns", t_tx_ns, callback_ns, callback_ns)
        tx.response_times = (t_tx_ns, t_rx_ns)
        status = _enum_text(tx.status)
        values = dict(tx.values)
        self._journal.record_tx(
            session_id=tx.session_id,
            tx_id=tx.tx_id,
            status=status,
            t_tx_ns=t_tx_ns,
            t_rx_ns=t_rx_ns,
            role=hint.role,
            step_id=hint.step_id,
            values=values,
            command_id=tx.command_id,
            planned_at_ns=hint.at_ns,
        )

    def _on_answer(self, tx: TransactionHandle, values: Mapping[str, Value]) -> None:
        """Commit only accepted values, retaining the original channel timestamps."""
        if not isinstance(tx, _JournaledTransactionHandle) or tx.response_times is None:
            return
        hint = tx.hint
        t_tx_ns, t_rx_ns = tx.response_times
        with self._lock:
            targets = list(self._field_series.get((hint.role, tx.command_id), ()))
        for smeta in targets:
            src = cast("SeriesSource", smeta.source)
            raw = values.get(src.field)
            if src.counted_csv is not None:
                with self._lock:
                    points = self._windows[smeta.id].read(raw, t_rx_ns)
            else:
                value = to_series_float(raw)
                points = () if value is None else ((t_rx_ns, value),)
            for sample_ns, fv in points:
                with self._lock:
                    self._sample_times[smeta.id] = sample_ns
                self._emit_sample(
                    (self._journal.run_id, smeta.id),
                    sample_ns,
                    fv,
                    unit=smeta.unit,
                    role=hint.role,
                    session_id=tx.session_id,
                    tx_id=tx.tx_id,
                    t_tx_ns=t_tx_ns,
                    t_rx_ns=t_rx_ns,
                    step_id=hint.step_id,
                )

    def _on_journal_error(self) -> None:
        """Called on writer thread on I/O failure: marshal stop request to driver timer."""
        try:
            self._timer.call_at(self._clock.monotonic_ns(), self._stop_after_journal_error)
        except Exception:
            pass

    def _stop_after_journal_error(self) -> None:
        if (
            self._stop_on_error_sent
            or self._service.runner is None
            or self._service.state is RunState.FINISHED
        ):
            return
        self._stop_on_error_sent = True
        self.on_event(StopCommand(self._clock.monotonic_ns()))
