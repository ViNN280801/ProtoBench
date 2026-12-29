"""Crash-safe run journal writer/reader integration ports (W29, ES 6.3, E19, D17).

Layering: Qt-free ``application`` module (stdlib + domain + application only).
- ``RunJournalWriter.create`` creates ``<data_root>/<run_id>/`` with exclusive ``mkdir``
  (never reuses a run path), writes and fsyncs header record seq=0 and ``run.json``
  (``state="running"``) plus POSIX directory fsync before starting the writer thread.
- All post-start file I/O (JSONL encoding, writes, ``flush``, ``os.fsync``, final
  ``run.json`` atomic ``os.replace``, close) runs ONLY on the dedicated writer thread.
  Public ``record_*`` methods only enqueue under a lock and return immediately (never
  block on disk). Lifecycle/state/fault/cleanup/final records are critical and never
  silently dropped (a bounded hard queue ceiling of 8x ``max_pending_records`` guards
  runaway producers and is counted if ever hit). Non-critical ``sample`` records are
  bounded by ``max_pending_sample_records`` and dropped oldest-not (refused on full
  queue) with exact ``dropped_samples`` counters.
- Flush policy (ES 6.3 line 600): writer flushes Python buffer on every batch write and
  runs ``os.fsync`` at least every ``flush_interval_s`` (default 0.25 s, validated
  <= 1.0 s spec maximum) whenever dirty, and immediately after state/step/fault/cleanup
  boundary records and non-OK transaction outcomes (coalesced per batch).
- Caller-thread pre-encoding: ``record_*`` strictly validates JSON finiteness/serializability
  and pre-encodes the exact line bytes before consuming a ``seq`` or enqueueing. Refused
  oversize/unserializable/non-finite payloads return ``-1`` with exact counters and consume
  no sequence number, so accepted seqs are contiguous and ``_queue_bytes`` is exact.
- ``finish`` writes an explicit ``final`` record, fsyncs journal, then atomically replaces
  ``run.json`` with ``state="finished"`` and fsyncs the directory; ``_clean_exit`` is set only
  after both succeed. Scanner marks CLEAN only when journal final and ``run.json`` state
  agree (a crash between the two leaves ``state="running"`` and classifies INTERRUPTED for
  safe operator recovery, never false CLEAN). ``close`` flushes and closes WITHOUT a final
  record (simulated abrupt driver close). GUI/driver ``finish`` default wait is 0.5 s.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from secrets import token_hex
from typing import Any, BinaryIO, Protocol, Self, cast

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
from protobench.domain.program.journal import (
    CSV_DELIMITERS,
    DEFAULT_FLUSH_INTERVAL_S,
    IMMEDIATE_FLUSH_TYPES,
    JOURNAL_FORMAT,
    JOURNAL_ISSUE_CODES,
    JOURNAL_VERSION,
    MAX_FLUSH_INTERVAL_S,
    MAX_LINE_BYTES,
    JournalHeader,
    JournalRecord,
    KnownType,
    RowRecord,
    RunFolderLayout,
    SeriesKey,
    encode_record,
    folder_layout,
    is_valid_run_id,
    make_row_record,
    resolve_run_dir,
    to_series_float,
    validate_run_id,
    SeriesMeta,
    BindingSnapshot,
    experiment_digest,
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

_SAFE_ROLE_VERDICTS = frozenset({"done", "not needed", "safe"})


def fsync_directory(path: Path, platform: str = sys.platform) -> None:
    """Best-effort directory fsync; skipped on Windows, OSError tolerated (portable)."""
    if platform.startswith("win"):
        return
    flags = os.O_RDONLY | int(getattr(os, "O_DIRECTORY", 0))
    fd: int | None = None
    try:
        fd = os.open(str(path), flags)
        os.fsync(fd)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def atomic_write_bytes(path: Path, data: bytes, *, platform: str = sys.platform) -> None:
    """Write temp file in target dir, fsync, close handle, then ``os.replace`` + dir fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    fsync_directory(path.parent, platform)


def new_run_id(wall_ns: int | None = None) -> str:
    """Collision-resistant run id safe on Windows/Linux/macOS (never path chars)."""
    ns = time.time_ns() if wall_ns is None else wall_ns
    stamp = datetime.fromtimestamp(ns / 1_000_000_000.0, UTC).strftime("%Y%m%dT%H%M%S%fZ")
    candidate = f"run-{stamp}-{token_hex(4)}"
    return candidate if is_valid_run_id(candidate) else f"run-{token_hex(12)}"


def _tx_value(value: object) -> object:
    if isinstance(value, (int, float, bool)):
        return to_series_float(value)
    # Match the journal codec before strict JSON validation of the event.
    return value.hex() if isinstance(value, bytes) else value


def _enum_text(value: object) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


@dataclass(frozen=True, slots=True)
class JournalStats:
    enqueued: int
    durable_records: int
    dropped_samples: int
    dropped_events: int
    oversize_dropped: int
    rate_limited_faults: int
    last_durable_seq: int
    last_durable_wall_ns: int
    last_durable_run_ns: int
    last_fsync_monotonic: float
    error: str | None


@dataclass(frozen=True, slots=True)
class _Item:
    seq: int
    type: str
    run_ns: int
    wall_ns: int
    data: Mapping[str, object]
    droppable: bool
    line: bytes = b""

    def as_record(self) -> JournalRecord:
        return JournalRecord(self.seq, self.type, self.run_ns, self.wall_ns, self.data)


def error_code_text(exc: BaseException) -> str:
    """Stable machine/log error label without raw OS-locale English text."""
    if isinstance(exc, OSError) and exc.errno is not None:
        return f"errno:{exc.errno}"
    return "journal.error.writer_failed"


def error_errno(exc: BaseException) -> int:
    """Integer errno for ``journal.error.writer_failed`` (0 when unavailable)."""
    return exc.errno if isinstance(exc, OSError) and exc.errno is not None else 0


class RunJournalWriter:
    """Append-only JSONL run journal with background thread and fsync boundaries."""

    def __init__(
        self,
        data_root: Path,
        *,
        header: JournalHeader,
        clock: Clock,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
        max_pending_records: int = 100_000,
        max_pending_sample_records: int = 50_000,
        max_queue_bytes: int = 64 * 1024 * 1024,
        max_line_bytes: int = MAX_LINE_BYTES,
        wall_clock_ns: Callable[[], int] = time.time_ns,
        platform: str = sys.platform,
        fault_limit_per_window: int = 64,
        fault_window_s: float = 10.0,
        time_mono: Callable[[], float] = time.monotonic,
    ) -> None:
        if not (0.0 < flush_interval_s <= MAX_FLUSH_INTERVAL_S):
            raise ValueError("flush_interval_s must be in (0, 1.0]")
        if max_pending_records < 16 or max_pending_sample_records < 1 or max_line_bytes < 1024:
            raise ValueError("journal limits out of range")
        validate_run_id(header.run_id)
        root = Path(data_root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        run_dir = resolve_run_dir(root, header.run_id)
        os.mkdir(run_dir, 0o700)  # exclusive creation; FileExistsError if path ever reused
        self.run_dir = run_dir
        self.run_id = header.run_id
        self.layout: RunFolderLayout = folder_layout(run_dir)
        self.header = header
        self._clock = clock
        self._wall_clock_ns = wall_clock_ns
        self._platform = platform
        self._flush_interval = float(flush_interval_s)
        self._max_pending_records = max_pending_records
        self._hard_pending_cap = max_pending_records * 8
        self._max_pending_samples = max_pending_sample_records
        self._max_queue_bytes = max_queue_bytes
        self._max_line_bytes = max_line_bytes
        self._fault_limit = max(1, fault_limit_per_window)
        self._fault_window_s = fault_window_s
        self._time_mono = time_mono

        self._cond = threading.Condition()
        self._queue: deque[_Item] = deque()
        self._queue_bytes = 0
        self._queued_samples = 0
        self._next_seq = 1
        self._next_row_id = 1
        self._closing = False
        self._finished = False
        self._closed = False
        self._clean_exit = False
        self._force_flush = False
        self._error: str | None = None
        self._error_handler: Callable[[], None] | None = None
        self._finalize: tuple[str, dict[str, str], str, dict[str, object]] | None = None
        self._durable_seq = 0
        self._durable_wall_ns = header.started_wall_ns
        self._durable_run_ns = 0
        self._durable_count = 1  # header record is fsynced before thread start
        self._enqueued = 0
        self._dropped_samples = 0
        self._dropped_events = 0
        self._oversize_dropped = 0
        self._rate_limited_faults = 0
        self._last_fsync_mono = self._time_mono()
        self._fault_window_start = self._time_mono()
        self._fault_counts: dict[tuple[str, str], int] = {}

        stream: BinaryIO | None = None
        try:
            stream = open(self.layout.journal, "xb")
            line = encode_record(
                JournalRecord(
                    0, KnownType.HEADER.value, 0, header.started_wall_ns, header.to_data()
                ),
                max_line_bytes,
            )
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
            atomic_write_bytes(
                self.layout.manifest, self._running_manifest_bytes(), platform=platform
            )
            fsync_directory(run_dir, platform)
            fsync_directory(root, platform)
        except BaseException:
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
            for partial in (self.layout.journal, self.layout.manifest):
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                run_dir.rmdir()
            except OSError:
                pass
            raise
        self._stream: BinaryIO = stream
        self._thread = threading.Thread(
            target=self._run, name=f"journal-writer-{header.run_id}", daemon=True
        )
        self._thread.start()

    @classmethod
    def create(
        cls,
        data_root: Path,
        *,
        header: JournalHeader,
        clock: Clock,
        flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S,
        max_pending_records: int = 100_000,
        max_pending_sample_records: int = 50_000,
        max_queue_bytes: int = 64 * 1024 * 1024,
        max_line_bytes: int = MAX_LINE_BYTES,
        wall_clock_ns: Callable[[], int] = time.time_ns,
        platform: str = sys.platform,
        fault_limit_per_window: int = 64,
        fault_window_s: float = 10.0,
        time_mono: Callable[[], float] = time.monotonic,
    ) -> Self:
        return cls(
            data_root,
            header=header,
            clock=clock,
            flush_interval_s=flush_interval_s,
            max_pending_records=max_pending_records,
            max_pending_sample_records=max_pending_sample_records,
            max_queue_bytes=max_queue_bytes,
            max_line_bytes=max_line_bytes,
            wall_clock_ns=wall_clock_ns,
            platform=platform,
            fault_limit_per_window=fault_limit_per_window,
            fault_window_s=fault_window_s,
            time_mono=time_mono,
        )

    def set_error_handler(self, cb: Callable[[], None] | None) -> None:
        """Register callback invoked (on writer thread) when journal I/O fails."""
        with self._cond:
            self._error_handler = cb

    def _running_manifest_bytes(self) -> bytes:
        payload = {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "run_id": self.header.run_id,
            "state": "running",
            "t0_mono_ns": self.header.t0_mono_ns,
            "started_wall_ns": self.header.started_wall_ns,
            "dropped_samples": self._dropped_samples,
        }
        return (json.dumps(payload, sort_keys=True, ensure_ascii=True) + "\n").encode("utf-8")

    def _finished_manifest_bytes(
        self,
        outcome: str,
        verdicts: Mapping[str, str],
        error_code: str,
        extra: Mapping[str, object],
    ) -> bytes:
        unsafe = sorted(k for k, v in verdicts.items() if v not in _SAFE_ROLE_VERDICTS)
        payload = {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "run_id": self.header.run_id,
            "state": "finished",
            "outcome": outcome,
            "t0_mono_ns": self.header.t0_mono_ns,
            "started_wall_ns": self.header.started_wall_ns,
            "finished_wall_ns": self._wall_clock_ns(),
            "dropped_samples": self._dropped_samples,
            "dropped_events": self._dropped_events,
            "oversize_dropped": self._oversize_dropped,
            "rate_limited_faults": self._rate_limited_faults,
            "durable_records": self._durable_count,
            "verdicts": dict(verdicts),
            "unsafe_roles": unsafe,
            "cleanup": {"verdicts": dict(verdicts), "unsafe_roles": unsafe},
            "error_code": error_code,
            "extra": dict(extra),
        }
        return (
            json.dumps(payload, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n"
        ).encode("utf-8")

    def _rate_limited_locked(self, data: Mapping[str, object]) -> bool:
        now = self._time_mono()
        if now - self._fault_window_start > self._fault_window_s:
            self._fault_window_start = now
            self._fault_counts.clear()
        key = (str(data.get("code", "")), str(data.get("step_id", "")))
        count = self._fault_counts.get(key, 0)
        if count >= self._fault_limit:
            self._rate_limited_faults += 1
            return True
        self._fault_counts[key] = count + 1
        return False

    def _note_drop_locked(self, is_sample: bool, *, oversize: bool = False) -> int:
        if oversize:
            self._oversize_dropped += 1
        if is_sample:
            self._dropped_samples += 1
        else:
            self._dropped_events += 1
        return -1

    def _enqueue_locked(
        self,
        rtype: str,
        data: Mapping[str, object],
        run_ns: int | None,
        t_mono_ns: int | None,
        *,
        droppable: bool,
        force: bool,
        bypass_closing: bool = False,
    ) -> int:
        if (
            self._error is not None
            or self._closed
            or (not bypass_closing and (self._closing or self._finished))
        ):
            return -1
        if rtype == KnownType.FAULT.value and self._rate_limited_locked(data):
            return -1
        is_sample = rtype == KnownType.SAMPLE.value
        seq = self._next_seq
        mono = self._clock.monotonic_ns() if t_mono_ns is None else t_mono_ns
        r_ns = mono - self.header.t0_mono_ns if run_ns is None else run_ns
        wall = self._wall_clock_ns()
        data_dict = dict(data)
        try:
            json.dumps(data_dict, allow_nan=False)
            line = encode_record(
                JournalRecord(seq, rtype, r_ns, wall, data_dict), self._max_line_bytes
            )
        except (TypeError, ValueError, OverflowError, RecursionError):
            return self._note_drop_locked(is_sample, oversize=True)
        cost = len(line)
        over_bounds = (
            len(self._queue) >= self._max_pending_records
            or self._queue_bytes + cost > self._max_queue_bytes
            or (is_sample and droppable and self._queued_samples >= self._max_pending_samples)
        )
        if over_bounds and (droppable or len(self._queue) >= self._hard_pending_cap):
            return self._note_drop_locked(is_sample)
        self._next_seq = seq + 1
        item = _Item(seq, rtype, r_ns, wall, data_dict, droppable, line)
        self._queue.append(item)
        self._queue_bytes += cost
        if is_sample and droppable:
            self._queued_samples += 1
        self._enqueued += 1
        if force or rtype in IMMEDIATE_FLUSH_TYPES:
            self._force_flush = True
        self._cond.notify_all()
        return seq

    def record_event(
        self,
        kind: str,
        data: Mapping[str, object] | None = None,
        *,
        t_mono_ns: int | None = None,
        run_ns: int | None = None,
        flush: bool = False,
        critical: bool = True,
    ) -> int:
        """Non-blocking thread-safe event append; returns journal seq or -1 if refused."""
        with self._cond:
            return self._enqueue_locked(
                kind, dict(data or {}), run_ns, t_mono_ns, droppable=not critical, force=flush
            )

    def mark_state(self, state: str, *, t_mono_ns: int | None = None) -> int:
        with self._cond:
            return self._enqueue_locked(
                KnownType.STATE.value,
                {"state": state},
                None,
                t_mono_ns,
                droppable=False,
                force=True,
            )

    def next_row_id(self) -> int:
        with self._cond:
            row_id = self._next_row_id
            self._next_row_id += 1
            return row_id

    def record_row(
        self,
        row: RowRecord | None = None,
        *,
        values: Mapping[str, object] | None = None,
        value_times_ns: Mapping[str, int | None] | None = None,
        t_mono_ns: int | None = None,
        step_id: str = "",
        row_id: int | None = None,
    ) -> int:
        mono = self._clock.monotonic_ns() if t_mono_ns is None else t_mono_ns
        if row is None:
            rid = self.next_row_id() if row_id is None else row_id
            row = make_row_record(
                rid, mono, step_id, values or {}, value_times_ns or {}, self.header.t0_mono_ns
            )
        with self._cond:
            return self._enqueue_locked(
                KnownType.ROW.value, row.to_data(), None, mono, droppable=False, force=False
            )

    def record_tx(
        self,
        *,
        session_id: str,
        tx_id: int | str,
        status: str,
        t_tx_ns: int | None = None,
        t_rx_ns: int | None = None,
        role: str = "",
        step_id: str = "",
        values: Mapping[str, object] | None = None,
        error: str = "",
        command_id: str = "",
        planned_at_ns: int | None = None,
    ) -> int:
        clean_values = {k: _tx_value(v) for k, v in (values or {}).items()}
        data: dict[str, object] = {
            "session_id": session_id,
            "tx_id": tx_id,
            "status": status,
            "t_tx_ns": t_tx_ns,
            "t_rx_ns": t_rx_ns,
            "role": role,
            "step_id": step_id,
            "values": clean_values,
            "error": error,
            "command_id": command_id,
            "planned_at_ns": planned_at_ns,
        }
        mono = t_rx_ns if t_rx_ns is not None else self._clock.monotonic_ns()
        with self._cond:
            return self._enqueue_locked(
                KnownType.TX.value,
                data,
                None,
                mono,
                droppable=False,
                force=status != "answered",
            )

    def record_sample(
        self,
        key: SeriesKey,
        t_ns: int,
        value: float,
        *,
        unit: str = "",
        role: str = "",
        session_id: str = "",
        tx_id: int | None = None,
        t_tx_ns: int | None = None,
        t_rx_ns: int | None = None,
        row_id: int | None = None,
        step_id: str = "",
        critical: bool = False,
    ) -> int:
        val = to_series_float(value)
        if val is None or isinstance(t_ns, bool) or abs(t_ns) > (1 << 62):
            with self._cond:
                self._dropped_samples += 1
            return -1
        data = {
            "source": key[0],
            "series": key[1],
            "t_mono_ns": t_ns,
            "value": val,
            "unit": unit,
            "role": role,
            "session_id": session_id,
            "tx_id": tx_id,
            "t_tx_ns": t_tx_ns,
            "t_rx_ns": t_rx_ns,
            "row_id": row_id,
            "step_id": step_id,
        }
        with self._cond:
            return self._enqueue_locked(
                KnownType.SAMPLE.value,
                data,
                t_ns - self.header.t0_mono_ns,
                t_ns,
                droppable=not critical,
                force=False,
            )

    @property
    def stats(self) -> JournalStats:
        with self._cond:
            return JournalStats(
                enqueued=self._enqueued,
                durable_records=self._durable_count,
                dropped_samples=self._dropped_samples,
                dropped_events=self._dropped_events,
                oversize_dropped=self._oversize_dropped,
                rate_limited_faults=self._rate_limited_faults,
                last_durable_seq=self._durable_seq,
                last_durable_wall_ns=self._durable_wall_ns,
                last_durable_run_ns=self._durable_run_ns,
                last_fsync_monotonic=self._last_fsync_mono,
                error=self._error,
            )

    @property
    def thread_id(self) -> int | None:
        return self._thread.ident

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _is_writer_thread(self) -> bool:
        return self._thread.ident is not None and threading.get_ident() == self._thread.ident

    def wait_for_durable(self, seq: int, timeout_s: float = 2.0) -> bool:
        """Wait (without caller file I/O) until writer fsynced up to ``seq`` without error."""
        if seq < 1:
            return False
        if self._is_writer_thread():
            with self._cond:
                return self._durable_seq >= seq and self._error is None
        with self._cond:
            self._cond.wait_for(
                lambda: self._durable_seq >= seq or self._closed or self._error is not None,
                timeout=max(0.0, timeout_s),
            )
            return self._durable_seq >= seq and self._error is None

    def flush_now(self, timeout_s: float = 2.0) -> bool:
        if self._is_writer_thread():
            try:
                self._stream.flush()
                os.fsync(self._stream.fileno())
            except OSError:
                return False
            return self._error is None
        with self._cond:
            if self._closed:
                return self._error is None and self._clean_exit
            target = self._next_seq - 1
            self._force_flush = True
            self._cond.notify_all()
            self._cond.wait_for(
                lambda: self._durable_seq >= target or self._closed or self._error is not None,
                timeout=max(0.0, timeout_s),
            )
            return self._durable_seq >= target and self._error is None

    def _write_batch(self, batch: list[_Item], stream: BinaryIO) -> tuple[int, _Item | None]:
        buf = bytearray()
        last_item: _Item | None = None
        for item in batch:
            line = item.line or encode_record(item.as_record(), self._max_line_bytes)
            buf.extend(line)
            last_item = item
        if last_item is not None:
            stream.write(bytes(buf))
            stream.flush()  # push Python buffer to OS page cache every batch
        return len(batch), last_item

    def _fsync_batch(self, stream: BinaryIO, last_item: _Item, count_added: int) -> None:
        stream.flush()
        os.fsync(stream.fileno())
        now = self._time_mono()
        with self._cond:
            if last_item.seq > self._durable_seq:
                self._durable_seq = last_item.seq
                self._durable_wall_ns = last_item.wall_ns
                self._durable_run_ns = last_item.run_ns
            self._durable_count += count_added
            self._last_fsync_mono = now
            self._cond.notify_all()

    def _pop_batch_locked(self) -> list[_Item]:
        batch = list(self._queue)
        self._queue.clear()
        self._queue_bytes = 0
        for item in batch:
            if item.type == KnownType.SAMPLE.value and item.droppable:
                self._queued_samples -= 1
        return batch

    def _notify_error_handler(self) -> None:
        with self._cond:
            handler = self._error_handler
        if handler is not None:
            try:
                handler()
            except Exception:
                pass

    def _run(self) -> None:
        stream = self._stream
        last_fsync = self._time_mono()
        unsynced_last: _Item | None = None
        unsynced_count = 0
        try:
            while True:
                with self._cond:
                    self._cond.wait_for(
                        lambda: bool(self._queue) or self._closing or self._force_flush,
                        timeout=self._flush_interval,
                    )
                    batch = self._pop_batch_locked()
                    force_now = self._force_flush
                    self._force_flush = False
                    closing_now = self._closing
                if batch:
                    _n, unsynced_last = self._write_batch(batch, stream)
                    unsynced_count += _n
                due = self._time_mono() - last_fsync >= self._flush_interval
                if unsynced_last is not None and (force_now or due or closing_now):
                    self._fsync_batch(stream, unsynced_last, unsynced_count)
                    unsynced_last = None
                    unsynced_count = 0
                    last_fsync = self._time_mono()
                if closing_now and not self._queue and unsynced_last is None:
                    break
            with self._cond:
                fin = self._finalize
            if fin is not None:
                atomic_write_bytes(
                    self.layout.manifest,
                    self._finished_manifest_bytes(*fin),
                    platform=self._platform,
                )
            with self._cond:
                self._clean_exit = True
        except Exception as exc:
            with self._cond:
                if self._error is None:
                    self._error = error_code_text(exc)
                self._clean_exit = False
            self._notify_error_handler()
        finally:
            try:
                stream.close()
            except OSError:
                pass
            fsync_directory(self.run_dir, self._platform)
            with self._cond:
                self._closed = True
                self._cond.notify_all()

    def finish(
        self,
        outcome: str,
        *,
        verdicts: Mapping[str, object] | None = None,
        error_code: str = "",
        extra: Mapping[str, object] | None = None,
        at_ns: int | None = None,
        timeout_s: float = 5.0,
    ) -> bool:
        """Enqueue final record and complete cleanly; bounded wait on writer thread.

        Non-JSON-serializable, non-finite or oversize ``extra`` raises ``TypeError`` or
        ``ValueError`` synchronously on the caller BEFORE any state change or enqueue.
        """
        vmap = {k: _enum_text(v) for k, v in (verdicts or {}).items()}
        extra_map = dict(extra or {})
        data: dict[str, object] = {
            "outcome": str(outcome),
            "verdicts": dict(vmap),
            "unsafe_roles": sorted(k for k, v in vmap.items() if v not in _SAFE_ROLE_VERDICTS),
            "error_code": str(error_code),
            "dropped_samples": self._dropped_samples,
            "rate_limited_faults": self._rate_limited_faults,
            "extra": extra_map,
        }
        json.dumps(data, sort_keys=True, ensure_ascii=True, allow_nan=False)
        encode_record(
            JournalRecord(self._next_seq, KnownType.FINAL.value, 0, self._wall_clock_ns(), data),
            self._max_line_bytes,
        )
        with self._cond:
            if self._finished:
                done = self._thread
            else:
                if self._closing or self._closed or self._error is not None:
                    return False
                seq = self._enqueue_locked(
                    KnownType.FINAL.value,
                    data,
                    None,
                    at_ns,
                    droppable=False,
                    force=True,
                    bypass_closing=True,
                )
                if seq < 0:
                    return False
                self._finalize = (str(outcome), vmap, str(error_code), extra_map)
                self._finished = True
                self._closing = True
                self._force_flush = True
                self._cond.notify_all()
                done = self._thread
        if threading.get_ident() == done.ident:
            return False
        done.join(max(0.0, timeout_s))
        return not done.is_alive() and self._error is None and self._closed and self._clean_exit

    def close(self, timeout_s: float = 5.0) -> bool:
        """Flush and close WITHOUT writing a final record (leaves run recoverable)."""
        with self._cond:
            if not self._closed:
                self._closing = True
                self._force_flush = True
                self._cond.notify_all()
            t = self._thread
        if threading.get_ident() == t.ident:
            return self._error is None
        t.join(max(0.0, timeout_s))
        return not t.is_alive() and self._closed and self._error is None and self._clean_exit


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
    """Build ES 6.3 journal header: snapshot+digest, bindings, clock anchor, series."""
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
    """Wraps a W25 ``TransactionHandle`` to journal outcomes without touching runner."""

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
    """Composition adapter over W25 ``ProgramService`` (never edits W25 modules).

    Public surface mirrors ``ProgramService.start`` / ``on_event`` / ``close`` and
    ``state`` / ``done`` / ``runner`` / ``preflight_issues``. Runner callbacks run on the
    driving thread. Worker callbacks log exchanges. Only replies accepted by the
    runner contribute samples, before the driver processes Record and Done actions.
    ``finish_timeout_s`` (default 0.5 s, QG 7 bounded UI turn) caps how long ``Done``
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
